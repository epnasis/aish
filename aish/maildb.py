"""Unified mail SQLite store (`<state>/mail/mail.db`) (#142, #158, #161, #162).

Consolidates indexed headers, observed Gmail labels, Reader verdicts, case
summaries, preferences, owner feedback events, single-leader background watch
leases, and Zone C shadow/executed action audit records into one private
(`0o600` in `0o700`) WAL SQLite + FTS5 database while keeping existing per-file
mail stores readable and `mailbacktest` scratch runs isolated.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import mailcases, mailindex, mailprefs, mailverdicts, paths

DB_NAME = "mail.db"
SCHEMA_VERSION = "2"
BODY_PREVIEW_CHARS = 4_000
LEASE_DEFAULT_TTL_S = 900.0
SHADOW_JSONL_NAME = "shadow-actions.jsonl"

_WORD_RE = re.compile(r"\w+", re.UNICODE)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    digest TEXT PRIMARY KEY,
    provider_id TEXT NOT NULL,
    mailbox TEXT NOT NULL,
    direction TEXT NOT NULL,
    at_ts REAL NOT NULL,
    first_read REAL NOT NULL,
    message_id TEXT NOT NULL,
    in_reply_to TEXT NOT NULL,
    from_addr TEXT NOT NULL,
    from_name TEXT NOT NULL,
    to_json TEXT NOT NULL,
    cc_json TEXT NOT NULL,
    labels_json TEXT NOT NULL,
    labels_checked_at REAL NOT NULL DEFAULT 0,
    subject TEXT NOT NULL,
    body_preview TEXT NOT NULL,
    authenticated INTEGER NOT NULL,
    disposition TEXT NOT NULL,
    effective_disposition TEXT NOT NULL,
    wanted TEXT NOT NULL,
    kind TEXT NOT NULL,
    meaning TEXT NOT NULL,
    keeper_clamped INTEGER NOT NULL,
    clamped INTEGER NOT NULL,
    has_caution INTEGER NOT NULL,
    case_ids_json TEXT NOT NULL,
    source_sig TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_at ON messages(at_ts DESC);
CREATE INDEX IF NOT EXISTS idx_messages_from ON messages(from_addr);
CREATE TABLE IF NOT EXISTS cases (
    case_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT NOT NULL,
    dismissed INTEGER NOT NULL,
    created_at REAL NOT NULL,
    last_mail_at REAL NOT NULL,
    closed_at REAL,
    mail_count INTEGER NOT NULL,
    key_count INTEGER NOT NULL,
    open_reminders INTEGER NOT NULL,
    has_amount INTEGER NOT NULL,
    summary_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS preferences (
    pref_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    target TEXT NOT NULL,
    label TEXT NOT NULL,
    created_at REAL NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feedback_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_key TEXT UNIQUE,
    recorded_at REAL NOT NULL,
    source TEXT NOT NULL,
    digest TEXT NOT NULL,
    sender_addr TEXT NOT NULL,
    sender_domain TEXT NOT NULL,
    action TEXT NOT NULL,
    label TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_feedback_sender ON feedback_events(sender_addr, sender_domain);
CREATE TABLE IF NOT EXISTS watch_leases (
    name TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    acquired_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS shadow_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    digest TEXT NOT NULL,
    provider_id TEXT NOT NULL,
    mailbox TEXT NOT NULL,
    action TEXT NOT NULL,
    label_name TEXT NOT NULL,
    reason TEXT NOT NULL,
    confidence REAL NOT NULL,
    executed INTEGER NOT NULL,
    dry_run INTEGER NOT NULL,
    status TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_shadow_actions_digest
    ON shadow_actions(digest, action, created_at DESC);
"""

_FTS_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS mail_fts USING fts5(
    digest UNINDEXED,
    from_addr,
    from_name,
    subject,
    body_preview,
    meaning,
    tokenize='unicode61'
);
"""


def db_path(state_dir: os.PathLike | str) -> Path:
    return mailindex.mail_dir(state_dir) / DB_NAME


def _is_corruption_error(exc: BaseException) -> bool:
    msg = str(exc).casefold()
    if "locked" in msg or "busy" in msg:
        return False
    return any(
        tok in msg
        for tok in ("malformed", "not a database", "corrupt", "file is encrypted", "disk image")
    )


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _domain_matches(target: str, dom: str) -> bool:
    """Match exact domain or subdomain (`mail.bank.example` matches `bank.example`)."""
    t = (target or "").strip().lower()
    d = (dom or "").strip().lower()
    return bool(t and d and (d == t or d.endswith("." + t)))


def _target_for_pref(pref: mailprefs.Preference) -> str:
    for key in ("sender", "domain", "counterparty", "recipient", "mail", "case", "subject"):
        val = pref.fields.get(key)
        if val:
            return str(val).strip().lower()
    return str(pref.fields.get("mail_kind") or "")


@dataclass(frozen=True)
class SearchHit:
    digest: str
    provider_id: str
    mailbox: str
    direction: str
    at_ts: float
    from_addr: str
    from_name: str
    subject: str
    disposition: str
    effective_disposition: str
    wanted: str
    meaning: str


@dataclass(frozen=True)
class SenderFeedback:
    needed_action: int = 0
    junk: int = 0
    resolved: int = 0
    restored: int = 0
    important: bool = False
    trusted_on_case: bool = False

    @property
    def protected(self) -> bool:
        """True when owner feedback forbids auto-archiving or trashing."""
        return self.needed_action > 0 or self.restored > 0 or self.important


@dataclass(frozen=True)
class SyncSummary:
    messages: int = 0
    cases: int = 0
    preferences: int = 0
    feedback_events: int = 0


class MailDB:
    """Thread-safe WAL SQLite index, feedback ledger, and lease coordinator."""

    def __init__(self, state_dir: os.PathLike | str) -> None:
        self.state_dir = Path(state_dir)
        self.path = db_path(self.state_dir)
        self.fts_enabled = True
        self._schema_ready = False

    @contextmanager
    def _connect(self, *, write: bool = False):
        if not write:
            if not self.path.exists():
                raise FileNotFoundError(self.path)
            conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=5.0)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA busy_timeout = 5000")
                has_fts = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mail_fts'"
                ).fetchone()
                self.fts_enabled = has_fts is not None
                yield conn
            finally:
                conn.close()
            return

        paths.ensure_private_dir(self.path.parent)
        conn = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            if not self._schema_ready:
                has_tbl = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'"
                ).fetchone()
                if has_tbl is None:
                    try:
                        conn.execute("PRAGMA journal_mode = WAL")
                    except sqlite3.OperationalError:
                        pass
                    self._init_schema(conn)
                    try:
                        os.chmod(self.path, 0o600)
                    except OSError:
                        pass
                else:
                    cols = {r[1] for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
                    if "labels_checked_at" not in cols:
                        conn.execute(
                            "ALTER TABLE messages "
                            "ADD COLUMN labels_checked_at REAL NOT NULL DEFAULT 0"
                        )
                    has_fts = conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mail_fts'"
                    ).fetchone()
                    self.fts_enabled = has_fts is not None
                    self._schema_ready = True
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        finally:
            conn.close()

    def _init_schema(self, conn: sqlite3.Connection) -> None:
        conn.executescript(_SCHEMA_SQL)
        try:
            conn.executescript(_FTS_SQL)
            self.fts_enabled = True
        except sqlite3.OperationalError:
            self.fts_enabled = False
        self._schema_ready = True

    def _replay_shadow_jsonl(self, conn: sqlite3.Connection) -> None:
        """Restore `shadow_actions` from `shadow-actions.jsonl` after DB rebuild."""
        jpath = mailindex.mail_dir(self.state_dir) / SHADOW_JSONL_NAME
        if not jpath.is_file():
            return
        rows: list[tuple[Any, ...]] = []
        try:
            text = jpath.read_text(encoding="utf-8")
        except OSError:
            return
        for raw in text.splitlines():
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(rec, dict):
                continue
            rows.append((
                float(rec.get("created_at") or 0.0),
                str(rec.get("digest") or ""),
                str(rec.get("provider_id") or ""),
                str(rec.get("mailbox") or "gmail"),
                str(rec.get("action") or ""),
                str(rec.get("label_name") or ""),
                str(rec.get("reason") or ""),
                float(rec.get("confidence") or 0.0),
                int(bool(rec.get("executed"))),
                int(bool(rec.get("dry_run", True))),
                str(rec.get("status") or "shadow"),
                str(rec.get("detail") or ""),
            ))
        if rows:
            conn.executemany(
                """
                INSERT INTO shadow_actions (
                    created_at, digest, provider_id, mailbox, action, label_name,
                    reason, confidence, executed, dry_run, status, detail
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                rows,
            )

    def _reset_corrupt(self, *, holds_lock: bool = False) -> None:
        self._schema_ready = False

        def _quarantine() -> None:
            stamp = int(time.time())
            for suffix in ("", "-wal", "-shm"):
                p = Path(str(self.path) + suffix)
                if not p.exists():
                    continue
                if suffix == "":
                    try:
                        p.rename(Path(f"{self.path}.corrupt.{stamp}"))
                        continue
                    except OSError:
                        pass
                p.unlink(missing_ok=True)

        if holds_lock:
            _quarantine()
            return
        with mailcases.store_lock(self.state_dir) as held:
            if held:
                _quarantine()

    # ---------------------------------------------------------------- sync

    def sync(
        self,
        *,
        index: mailindex.MailIndex | None = None,
        store: mailcases.CaseStore | None = None,
        labels_by_digest: Mapping[str, Iterable[str]] | None = None,
        now: float | None = None,
        holds_lock: bool = False,
    ) -> SyncSummary:
        """Idempotently mirror existing mail JSON stores into `mail.db`."""
        ts = time.time() if now is None else float(now)
        try:
            return self._sync_once(
                index=index,
                store=store,
                labels_by_digest=labels_by_digest,
                now=ts,
            )
        except sqlite3.DatabaseError as exc:
            if not _is_corruption_error(exc):
                raise
            self._reset_corrupt(holds_lock=holds_lock)
            return self._sync_once(
                index=index,
                store=store,
                labels_by_digest=labels_by_digest,
                now=ts,
            )

    def _sync_once(
        self,
        *,
        index: mailindex.MailIndex | None = None,
        store: mailcases.CaseStore | None = None,
        labels_by_digest: Mapping[str, Iterable[str]] | None = None,
        now: float,
    ) -> SyncSummary:
        from . import mailitems

        idx = index if index is not None else mailindex.MailIndex(self.state_dir)
        case_store = store if store is not None else mailcases.CaseStore(self.state_dir)
        verdicts = mailverdicts.VerdictStore(self.state_dir)
        closure = mailitems.trusted_closure(self.state_dir)
        pref_store = mailprefs.Store.load(self.state_dir)
        existing_labels: dict[str, tuple[list[str], float]] = {}
        if self.path.is_file():
            try:
                with self._connect() as conn:
                    cols = {r[1] for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
                    has_ts = "labels_checked_at" in cols
                    sel = (
                        "SELECT digest, labels_json, labels_checked_at FROM messages"
                        if has_ts
                        else "SELECT digest, labels_json, 0 AS labels_checked_at FROM messages"
                    )
                    for r in conn.execute(sel):
                        try:
                            parsed_l = json.loads(r["labels_json"] or "[]")
                            if isinstance(parsed_l, list):
                                existing_labels[r["digest"]] = (
                                    [str(x) for x in parsed_l],
                                    float(r["labels_checked_at"] or 0.0),
                                )
                        except ValueError:
                            pass
            except sqlite3.Error:
                pass

        cases_by_digest: dict[str, list[str]] = {}
        for case in case_store.cases.values():
            for _at, d in case.mails:
                cases_by_digest.setdefault(d, []).append(case.id)

        msg_rows: list[tuple[Any, ...]] = []
        for digest, header in idx.by_digest.items():
            raw_v = verdicts.read(digest) or {}
            by_model = raw_v.get("by_model") if isinstance(raw_v, dict) else None
            newest: dict[str, Any] | None = None
            if isinstance(by_model, dict) and by_model:
                recs = [r for r in by_model.values() if isinstance(r, dict)]
                if recs:
                    newest = max(recs, key=lambda r: float(r.get("recorded_at") or 0))
            verdict_raw = newest.get("verdict") if isinstance(newest, dict) else None
            verdict: dict[str, Any] = verdict_raw if isinstance(verdict_raw, dict) else {}
            eff = mailverdicts.effective_disposition(newest, closure=closure) if newest else ""
            disp = str(verdict.get("disposition") or "")
            wanted = str(verdict.get("wanted") or "")
            kind = str(verdict.get("kind") or "")
            meaning = str(verdict.get("meaning") or "")
            suspicion = str(verdict.get("suspicion") or "none")
            sender_case = str(verdict.get("sender_case") or "consistent")
            gate_raw = newest.get("gate") if isinstance(newest, dict) else None
            gate: dict[str, Any] = gate_raw if isinstance(gate_raw, dict) else {}
            flags = gate.get("flags") if isinstance(gate.get("flags"), list) else []
            cf_raw = newest.get("case_flags") if isinstance(newest, dict) else None
            case_flags: dict[str, Any] = cf_raw if isinstance(cf_raw, dict) else {}
            auth_raw = gate.get("auth")
            auth = bool(auth_raw.get("authenticated")) if isinstance(auth_raw, dict) else False
            has_caution = int(
                suspicion not in ("none", "")
                or sender_case not in ("consistent", "cannot_tell", "")
                or bool(flags)
                or any(bool(v) for v in case_flags.values())
            )
            keeper_clamped = int(
                newest is not None
                and mailverdicts.keeper_clamp_of(newest) is not None
                and not mailverdicts.keeper_released(newest, closure=closure)
            )
            clamped = int(newest is not None and mailverdicts.clamp_of(newest) is not None)
            body = (idx.body(digest) or "")[:BODY_PREVIEW_CHARS]
            case_ids = sorted(set(cases_by_digest.get(digest, ())))
            if labels_by_digest is not None and digest in labels_by_digest:
                labels_list = [str(x) for x in labels_by_digest[digest]]
                labels_checked_at = now
            else:
                labels_list, labels_checked_at = existing_labels.get(digest, ([], 0.0))
            from_name = mailindex.display_name(header.from_value)
            first_read = (
                float(newest.get("recorded_at") or header.at or 0.0)
                if newest is not None
                else float(header.at or 0.0)
            )
            in_reply_to = ", ".join(header.in_reply_to)
            sig_src = "|".join([
                digest,
                header.provider_id,
                str(header.at),
                header.from_addr,
                header.subject,
                header.body_digest,
                str(int(auth)),
                disp,
                eff or "",
                wanted,
                kind,
                meaning,
                ",".join(labels_list),
                ",".join(case_ids),
                str(keeper_clamped),
                str(clamped),
                str(has_caution),
            ])
            sig = hashlib.sha256(sig_src.encode("utf-8")).hexdigest()[:24]
            msg_rows.append((
                digest,
                header.provider_id,
                header.mailbox,
                header.direction,
                float(header.at or 0.0),
                first_read,
                header.message_id,
                in_reply_to,
                header.from_addr,
                from_name,
                json.dumps(list(header.to)),
                json.dumps(list(header.cc)),
                json.dumps(labels_list),
                float(labels_checked_at),
                header.subject,
                body,
                int(auth),
                disp,
                str(eff or ""),
                wanted,
                kind,
                meaning,
                keeper_clamped,
                clamped,
                has_caution,
                json.dumps(case_ids),
                sig,
            ))

        case_rows: list[tuple[Any, ...]] = []
        for cid, case in case_store.cases.items():
            last_mail_at = max((float(m[0]) for m in case.mails), default=float(case.created[0]))
            case_rows.append((
                cid,
                case.title,
                case.status,
                int(case.dismissed),
                float(case.created[0] or 0.0),
                last_mail_at,
                float(case.closed_at) if case.closed_at is not None else None,
                len(case.mails),
                len(case.keys),
                len(case.reminders),
                int(bool(case.amounts)),
                json.dumps(
                    {
                        "id": cid,
                        "title": case.title,
                        "keys": sorted(case.keys),
                        "domains": sorted(case.domains),
                        "reminders": list(case.reminders),
                    },
                    ensure_ascii=False,
                ),
            ))

        pref_rows: list[tuple[Any, ...]] = []
        for pid, pref in pref_store.entries.items():
            pref_rows.append((
                pid,
                pref.kind,
                _target_for_pref(pref),
                str(pref.fields.get("label") or ""),
                float(pref.created_at or 0.0),
                json.dumps(pref.as_json(), ensure_ascii=False),
            ))

        pref_fb_rows, act_fb_rows = self._collect_feedback_rows(idx, pref_store)

        with self._connect(write=True) as conn:
            ver_row = conn.execute("SELECT v FROM meta WHERE k='version'").fetchone()
            if ver_row is None or ver_row["v"] != SCHEMA_VERSION:
                conn.execute("DELETE FROM messages")
                if self.fts_enabled:
                    conn.execute("DELETE FROM mail_fts")
                conn.execute(
                    "INSERT OR REPLACE INTO meta (k, v) VALUES ('version', ?)",
                    (SCHEMA_VERSION,),
                )
            sa_count = conn.execute("SELECT COUNT(*) AS n FROM shadow_actions").fetchone()
            if sa_count is not None and int(sa_count["n"]) == 0:
                self._replay_shadow_jsonl(conn)

            existing_sigs = {
                r["digest"]: r["source_sig"]
                for r in conn.execute("SELECT digest, source_sig FROM messages")
            }
            seen_digests: set[str] = set()
            for row in msg_rows:
                digest = row[0]
                sig = row[-1]
                seen_digests.add(digest)
                if existing_sigs.get(digest) == sig:
                    continue
                conn.execute(
                    """
                    INSERT OR REPLACE INTO messages (
                        digest, provider_id, mailbox, direction, at_ts, first_read,
                        message_id, in_reply_to, from_addr, from_name, to_json, cc_json,
                        labels_json, labels_checked_at, subject, body_preview, authenticated,
                        disposition, effective_disposition, wanted, kind, meaning,
                        keeper_clamped, clamped, has_caution, case_ids_json, source_sig
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    row,
                )
                if self.fts_enabled:
                    conn.execute("DELETE FROM mail_fts WHERE digest = ?", (digest,))
                    conn.execute(
                        "INSERT INTO mail_fts "
                        "(digest, from_addr, from_name, subject, body_preview, meaning) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (digest, row[8], row[9], row[14], row[15], row[21]),
                    )

            stale_digests = set(existing_sigs) - seen_digests
            if stale_digests:
                conn.executemany(
                    "DELETE FROM messages WHERE digest = ?", [(d,) for d in stale_digests]
                )
                if self.fts_enabled:
                    conn.executemany(
                        "DELETE FROM mail_fts WHERE digest = ?", [(d,) for d in stale_digests]
                    )

            conn.execute("DELETE FROM cases")
            if case_rows:
                conn.executemany(
                    """
                    INSERT INTO cases (
                        case_id, title, status, dismissed, created_at, last_mail_at,
                        closed_at, mail_count, key_count, open_reminders, has_amount,
                        summary_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    case_rows,
                )

            conn.execute("DELETE FROM preferences")
            if pref_rows:
                conn.executemany(
                    """
                    INSERT INTO preferences (
                        pref_id, kind, target, label, created_at, payload_json
                    ) VALUES (?,?,?,?,?,?)
                    """,
                    pref_rows,
                )

            # Reconcile preference-derived feedback cleanly on every sync so
            # edited or deleted preferences take effect immediately.
            conn.execute("DELETE FROM feedback_events WHERE source = 'preference'")
            for ev in (*pref_fb_rows, *act_fb_rows):
                conn.execute(
                    """
                    INSERT OR IGNORE INTO feedback_events (
                        event_key, recorded_at, source, digest, sender_addr,
                        sender_domain, action, label, payload_json
                    ) VALUES (?,?,?,?,?,?,?,?,?)
                    """,
                    ev,
                )

            conn.execute(
                "INSERT OR REPLACE INTO meta (k, v) VALUES ('last_sync_at', ?)",
                (str(now),),
            )
            return SyncSummary(
                messages=len(msg_rows),
                cases=len(case_rows),
                preferences=len(pref_rows),
                feedback_events=len(pref_fb_rows) + len(act_fb_rows),
            )

    def _collect_feedback_rows(
        self,
        idx: mailindex.MailIndex,
        pref_store: mailprefs.Store,
    ) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
        from . import mailitems

        pref_rows: list[tuple[Any, ...]] = []
        for pref in pref_store.ordered():
            if pref.kind == mailprefs.CORRECTION:
                digest = str(pref.fields.get("mail") or "")
                label = str(pref.fields.get("label") or "")
                hdr = idx.get(digest) if digest else None
                addr = hdr.from_addr.lower() if hdr else ""
                dom = mailindex.domain_of(addr) if addr else ""
                pref_rows.append((
                    f"pref:{pref.id}:{digest}:{label}",
                    float(pref.updated_at or pref.created_at or 0.0),
                    "preference",
                    digest,
                    addr,
                    dom,
                    "correction",
                    label,
                    json.dumps(pref.fields, ensure_ascii=False),
                ))
            elif pref.kind in (mailprefs.IMPORTANT, mailprefs.HIDE):
                addr = str(pref.fields.get("sender") or "").lower()
                dom = str(pref.fields.get("domain") or "").lower() or (
                    mailindex.domain_of(addr) if addr else ""
                )
                pref_rows.append((
                    f"pref:{pref.id}:{pref.kind}:{addr}:{dom}",
                    float(pref.updated_at or pref.created_at or 0.0),
                    "preference",
                    "",
                    addr,
                    dom,
                    pref.kind,
                    str(pref.fields.get("meaning") or ""),
                    json.dumps(pref.fields, ensure_ascii=False),
                ))

        act_rows: list[tuple[Any, ...]] = []
        for act in mailitems.read_acts(self.state_dir):
            verb = str(act.get("verb") or "")
            digest = str(act.get("anchor") or "")
            at = float(act.get("at") or 0.0)
            hdr = idx.get(digest) if digest else None
            addr = hdr.from_addr.lower() if hdr else ""
            dom = mailindex.domain_of(addr) if addr else ""
            key = hashlib.sha256(
                f"item:{verb}:{digest}:{at}:{act.get('by', '')}".encode()
            ).hexdigest()[:24]
            act_rows.append((
                f"item:{key}",
                at,
                "item_act",
                digest,
                addr,
                dom,
                verb,
                verb,
                json.dumps(act, ensure_ascii=False),
            ))

        for act in mailcases.read_acts(self.state_dir):
            verb = str(act.get("verb") or "")
            if verb not in (mailcases.CLOSE, mailcases.REOPEN, mailcases.TRUST, mailcases.UNTRUST):
                continue
            at = float(act.get("at") or 0.0)
            addr = str(act.get("address") or "").lower()
            dom = mailindex.domain_of(addr) if addr else ""
            key = hashlib.sha256(
                f"case:{verb}:{act.get('case', '')}:{addr}:{at}".encode()
            ).hexdigest()[:24]
            act_rows.append((
                f"case:{key}",
                at,
                "case_act",
                str(act.get("mail") or ""),
                addr,
                dom,
                verb,
                verb,
                json.dumps(act, ensure_ascii=False),
            ))
        return pref_rows, act_rows

    # ---------------------------------------------------------------- query & feedback

    def search(
        self,
        query: str,
        *,
        direction: str | None = None,
        disposition: str | None = None,
        mailbox: str | None = None,
        limit: int = 30,
    ) -> list[SearchHit]:
        if not self.path.is_file():
            return []
        raw_q = (query or "").strip()
        tokens = _WORD_RE.findall(raw_q)
        if raw_q and not tokens:
            return []
        with self._connect() as conn:
            where: list[str] = []
            params: list[Any] = []
            if direction:
                where.append("m.direction = ?")
                params.append(direction)
            if disposition:
                where.append("(m.effective_disposition = ? OR m.disposition = ?)")
                params.extend([disposition, disposition])
            if mailbox:
                where.append("m.mailbox = ?")
                params.append(mailbox)

            if tokens and self.fts_enabled:
                fts_q = " OR ".join(f'"{t}"*' for t in tokens[:12])
                where.append("mail_fts MATCH ?")
                sql = (
                    "SELECT m.* FROM mail_fts "
                    "JOIN messages m ON m.digest = mail_fts.digest "
                    f"WHERE {' AND '.join(where)} "
                    "ORDER BY bm25(mail_fts) ASC, m.at_ts DESC LIMIT ?"
                )
                rows = conn.execute(sql, [*params, fts_q, limit]).fetchall()
            else:
                for tok in tokens[:6]:
                    pat = f"%{_escape_like(tok)}%"
                    where.append(
                        "(m.from_addr LIKE ? ESCAPE '\\' OR m.from_name LIKE ? ESCAPE '\\' "
                        "OR m.subject LIKE ? ESCAPE '\\' OR m.body_preview LIKE ? ESCAPE '\\' "
                        "OR m.meaning LIKE ? ESCAPE '\\')"
                    )
                    params.extend([pat, pat, pat, pat, pat])
                clause = f"WHERE {' AND '.join(where)}" if where else ""
                sql = f"SELECT m.* FROM messages m {clause} ORDER BY m.at_ts DESC LIMIT ?"
                rows = conn.execute(sql, [*params, limit]).fetchall()
            return [
                SearchHit(
                    digest=r["digest"],
                    provider_id=r["provider_id"],
                    mailbox=r["mailbox"],
                    direction=r["direction"],
                    at_ts=float(r["at_ts"] or 0.0),
                    from_addr=r["from_addr"],
                    from_name=r["from_name"],
                    subject=r["subject"],
                    disposition=r["disposition"],
                    effective_disposition=r["effective_disposition"],
                    wanted=r["wanted"],
                    meaning=r["meaning"],
                )
                for r in rows
            ]

    def record_feedback(
        self,
        *,
        source: str,
        digest: str = "",
        sender_addr: str = "",
        action: str,
        label: str = "",
        payload: dict[str, Any] | None = None,
        event_key: str | None = None,
        at: float | None = None,
    ) -> None:
        addr = (sender_addr or "").strip().lower()
        dom = mailindex.domain_of(addr) if addr else ""
        ts = time.time() if at is None else float(at)
        body = json.dumps(payload or {}, ensure_ascii=False, sort_keys=True)
        resolved_key = event_key or hashlib.sha256(
            f"{source}|{digest}|{addr}|{action}|{label}|{ts}|{body}".encode()
        ).hexdigest()[:24]
        with self._connect(write=True) as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO feedback_events (
                    event_key, recorded_at, source, digest, sender_addr,
                    sender_domain, action, label, payload_json
                ) VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (resolved_key, ts, source, digest, addr, dom, action, label, body),
            )

    def sender_feedback(self, sender_addr: str, domain: str = "") -> SenderFeedback:
        addr = (sender_addr or "").strip().lower()
        dom = (domain or mailindex.domain_of(addr)).strip().lower()
        if (not addr and not dom) or not self.path.is_file():
            return SenderFeedback()
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT action, label, sender_addr, sender_domain
                    FROM feedback_events
                    ORDER BY recorded_at ASC, id ASC
                    """
                ).fetchall()
                pref_rows = conn.execute(
                    """
                    SELECT kind, target, payload_json FROM preferences
                    WHERE kind = 'important'
                    """
                ).fetchall()
        except sqlite3.Error:
            return SenderFeedback()
        needed = junk = resolved = 0
        restored = 0
        trusted = False
        important = False
        for pr in pref_rows:
            try:
                pobj = json.loads(pr["payload_json"] or "{}")
                fields = pobj.get("fields") if isinstance(pobj, dict) else {}
            except ValueError:
                fields = {}
            psender = str((fields or {}).get("sender") or "").strip().lower()
            pdom = str((fields or {}).get("domain") or "").strip().lower()
            if (addr and psender == addr) or (dom and _domain_matches(pdom, dom)):
                important = True

        for row in rows:
            act = str(row["action"] or "")
            lbl = str(row["label"] or "")
            raddr = str(row["sender_addr"] or "").lower()
            rdom = str(row["sender_domain"] or "").lower()
            exact_addr = bool(addr and raddr == addr)
            dom_hit = bool(dom and _domain_matches(rdom, dom))
            if not exact_addr and not dom_hit:
                continue
            if act == "correction":
                if lbl == "needed_action":
                    needed += 1
                elif lbl == "junk":
                    junk += 1
            elif act == "resolve" and exact_addr:
                resolved += 1
                restored = max(0, restored - 1)
            elif act == "restore" and exact_addr:
                restored += 1
            elif act == "important":
                important = True
            elif act == "trust" and exact_addr:
                trusted = True
            elif act == "untrust" and exact_addr:
                trusted = False
        return SenderFeedback(
            needed_action=needed,
            junk=junk,
            resolved=resolved,
            restored=restored,
            important=important,
            trusted_on_case=trusted,
        )

    def labels_map(self) -> dict[str, tuple[str, ...]]:
        """Return `{digest: tuple_of_labels}` recorded in `mail.db`."""
        if not self.path.is_file():
            return {}
        out: dict[str, tuple[str, ...]] = {}
        try:
            with self._connect() as conn:
                for row in conn.execute("SELECT digest, labels_json FROM messages"):
                    try:
                        vals = json.loads(row["labels_json"] or "[]")
                        if isinstance(vals, list):
                            out[str(row["digest"])] = tuple(str(v) for v in vals)
                    except ValueError:
                        continue
        except sqlite3.Error:
            pass
        return out

    def update_labels(self, digest: str, labels: Iterable[str], *, checked_at: float) -> None:
        clean_labels = sorted({str(x) for x in labels if str(x)})
        with self._connect(write=True) as conn:
            conn.execute(
                "UPDATE messages SET labels_json = ?, labels_checked_at = ? WHERE digest = ?",
                (json.dumps(clean_labels), float(checked_at), digest),
            )

    def stale_cases(
        self, *, stale_days: int = 30, now: float | None = None
    ) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        cutoff = (time.time() if now is None else float(now)) - max(1, stale_days) * 86_400
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT case_id, title, last_mail_at, mail_count, open_reminders, has_amount
                    FROM cases
                    WHERE status = 'open' AND dismissed = 0 AND last_mail_at <= ?
                    ORDER BY last_mail_at ASC
                    """,
                    (cutoff,),
                ).fetchall()
            return [dict(r) for r in rows]
        except sqlite3.Error:
            return []

    # ---------------------------------------------------------------- leader lease

    def acquire_lease(
        self,
        name: str,
        owner_id: str,
        *,
        ttl_s: float = LEASE_DEFAULT_TTL_S,
        now: float | None = None,
    ) -> bool:
        """Acquire or renew an advisory single-leader lease if expired or already owned.

        Database corruption errors propagate instead of returning False, so callers
        heal or report `listing_ok=False` rather than writing green empty passes.
        """
        ts = time.time() if now is None else float(now)
        expires = ts + max(1.0, float(ttl_s))
        try:
            with self._connect(write=True) as conn:
                cur = conn.execute(
                    """
                    INSERT INTO watch_leases (name, owner_id, acquired_at, expires_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(name) DO UPDATE SET
                        owner_id = excluded.owner_id,
                        acquired_at = excluded.acquired_at,
                        expires_at = excluded.expires_at
                    WHERE watch_leases.owner_id = excluded.owner_id
                       OR watch_leases.expires_at <= ?
                    """,
                    (name, owner_id, ts, expires, ts),
                )
                return cur.rowcount > 0
        except sqlite3.DatabaseError as exc:
            if _is_corruption_error(exc):
                raise
            return False

    def release_lease(self, name: str, owner_id: str) -> None:
        if not self.path.is_file():
            return
        try:
            with self._connect(write=True) as conn:
                conn.execute(
                    "DELETE FROM watch_leases WHERE name = ? AND owner_id = ?",
                    (name, owner_id),
                )
        except sqlite3.Error:
            pass

    def active_lease(self, name: str, *, now: float | None = None) -> dict[str, Any] | None:
        if not self.path.is_file():
            return None
        ts = time.time() if now is None else float(now)
        try:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT name, owner_id, acquired_at, expires_at FROM watch_leases "
                    "WHERE name = ? AND expires_at > ?",
                    (name, ts),
                ).fetchone()
                return dict(row) if row is not None else None
        except sqlite3.Error:
            return None

    # ---------------------------------------------------------------- shadow / actuation ledger

    def already_acted(self, digest: str, action: str, label_name: str = "") -> bool:
        """Fail closed (`True`) on SQLite errors so live actions never re-run."""
        if not self.path.is_file():
            return False
        try:
            with self._connect() as conn:
                if action == "label":
                    row = conn.execute(
                        "SELECT 1 FROM shadow_actions "
                        "WHERE digest = ? AND action = ? AND label_name = ? AND executed = 1 "
                        "LIMIT 1",
                        (digest, action, label_name),
                    ).fetchone()
                else:
                    row = conn.execute(
                        "SELECT 1 FROM shadow_actions "
                        "WHERE digest = ? AND action = ? AND executed = 1 LIMIT 1",
                        (digest, action),
                    ).fetchone()
                return row is not None
        except sqlite3.Error:
            return True

    def already_shadowed(self, digest: str, action: str, label_name: str = "") -> bool:
        if not self.path.is_file():
            return False
        try:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT 1 FROM shadow_actions "
                    "WHERE digest = ? AND action = ? AND label_name = ? AND status = 'shadow' "
                    "LIMIT 1",
                    (digest, action, label_name),
                ).fetchone()
                return row is not None
        except sqlite3.Error:
            return True

    def record_actions(self, records: Iterable[dict[str, Any]]) -> int:
        items = list(records)
        if not items:
            return 0
        with self._connect(write=True) as conn:
            conn.executemany(
                """
                INSERT INTO shadow_actions (
                    created_at, digest, provider_id, mailbox, action, label_name,
                    reason, confidence, executed, dry_run, status, detail
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                [
                    (
                        float(r.get("created_at") or time.time()),
                        str(r.get("digest") or ""),
                        str(r.get("provider_id") or ""),
                        str(r.get("mailbox") or "gmail"),
                        str(r.get("action") or ""),
                        str(r.get("label_name") or ""),
                        str(r.get("reason") or ""),
                        float(r.get("confidence") or 0.0),
                        int(bool(r.get("executed"))),
                        int(bool(r.get("dry_run", True))),
                        str(r.get("status") or "shadow"),
                        str(r.get("detail") or ""),
                    )
                    for r in items
                ],
            )
            return len(items)

    def recent_actions(self, *, limit: int = 50) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM shadow_actions ORDER BY id DESC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
                return [dict(r) for r in rows]
        except sqlite3.Error:
            return []
