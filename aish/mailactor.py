"""Zone C mail actuation: shadow-gated labeling, archiving, trashing, and drafts (#142, #162).

Every destructive or mutating mailbox act stays strictly in **shadow mode** by
default (`actuation_enabled() == False`): `run_actuation` records what would run
into `mail.db`'s `shadow_actions` ledger (and `shadow-actions.jsonl`) without
touching Gmail or Tuta. Live Gmail actuation requires an explicit opt-in switch
(`AISH_MAIL_ACTUATE=1` or `[mail] actuate = true` in `config.toml`), and NEVER
includes sending email (`messages.send` / `drafts.send`) or permanent deletion
(`messages.delete` — only reversible `messages.trash`).
"""

from __future__ import annotations

import base64
import email.message
import json
import os
import re
import subprocess
import time
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import (
    mailcases,
    mailcasetool,
    maildb,
    mailindex,
    mailitems,
    mailprefs,
    mailreader,
    mailverdicts,
    paths,
)

ENV_SWITCH = "AISH_MAIL_ACTUATE"
AUTOCLOSE_ENV_SWITCH = "AISH_MAIL_AUTOCLOSE_STALE"

TRASH_MIN_AGE_DAYS = 7
STALE_CASE_DAYS = 30
ACT_TIMEOUT_S = 30
SHADOW_JSONL_NAME = maildb.SHADOW_JSONL_NAME

LABEL_NEWSLETTER = "aish/newsletter"
LABEL_RECEIPT = "aish/receipt"
LABEL_BILL = "aish/bill"

ACTION_VERBS = ("label", "archive", "trash", "draft_reply")

#: Closed allowlist of Gmail API methods reachable here. Notice neither
#: `send` nor permanent `delete` exists in this tuple by construction.
ACTION_CALLS = frozenset({
    ("gmail", "users", "labels", "list"),
    ("gmail", "users", "labels", "create"),
    ("gmail", "users", "messages", "get"),
    ("gmail", "users", "messages", "modify"),
    ("gmail", "users", "messages", "trash"),
    ("gmail", "users", "drafts", "create"),
})

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_SAFE_MSGID_RE = re.compile(r"^[<A-Za-z0-9_.@+=-]{3,256}>?$")


class ActionNotAllowed(RuntimeError):
    """Raised when code attempts a `gws` call outside `ACTION_CALLS`."""


def _sanitize_header_text(value: str) -> str:
    return mailcasetool._UNSAFE.sub(" ", str(value or "")).replace("\r", " ").replace("\n", " ")


def _validate_id(value: str, label: str = "provider_id") -> str:
    pid = str(value or "").strip()
    if not _SAFE_ID_RE.fullmatch(pid):
        raise ValueError(f"invalid Gmail {label}: {value!r}")
    return pid


def _read_mail_config() -> dict[str, Any]:
    cfg_path = paths.config_home() / "config.toml"
    try:
        raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    mail_cfg = raw.get("mail")
    return dict(mail_cfg) if isinstance(mail_cfg, dict) else {}


def resolve_gmail_account(state_dir: os.PathLike | str) -> str:
    """Resolve the Gmail account without guessing when multiple accounts exist.

    Order: `AISH_MAIL_ACCOUNT`, `[mail].account` in `config.toml`,
    `watch_health.json` (`sources.gmail.account`), or single directory fallback
    under `~/.config/gws-accounts`.
    """
    env_acct = os.environ.get("AISH_MAIL_ACCOUNT", "").strip()
    if env_acct:
        return env_acct
    cfg_acct = str(_read_mail_config().get("account") or "").strip()
    if cfg_acct:
        return cfg_acct
    health_file = mailindex.mail_dir(state_dir) / "watch_health.json"
    try:
        health = json.loads(health_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        health = {}
    if isinstance(health, dict):
        sources = health.get("sources")
        gmail = sources.get("gmail") if isinstance(sources, dict) else None
        if isinstance(gmail, dict):
            acct = str(gmail.get("account") or "").strip()
            if acct:
                return acct
    root = Path(os.environ.get("GWS_ACCOUNTS_ROOT") or Path.home() / ".config" / "gws-accounts")
    if root.is_dir():
        candidates = [
            p.name for p in sorted(root.iterdir())
            if p.is_dir() and "@" in p.name
        ]
        if len(candidates) == 1:
            return candidates[0]
    return ""


def actuation_enabled() -> bool:
    """Return True only when owner explicitly opts into Zone C mailbox writes."""
    raw = os.environ.get(ENV_SWITCH)
    if raw is not None:
        return raw.strip() == "1"
    return _read_mail_config().get("actuate") is True


def stale_autoclose_enabled() -> bool:
    """Return True when both actuation AND stale case auto-closure are enabled."""
    if not actuation_enabled():
        return False
    raw = os.environ.get(AUTOCLOSE_ENV_SWITCH)
    if raw is not None:
        return raw.strip() == "1"
    return _read_mail_config().get("autoclose_stale") is True


@dataclass(frozen=True)
class PlannedAction:
    digest: str
    provider_id: str
    mailbox: str
    action: str
    label_name: str = ""
    reason: str = ""
    confidence: float = 0.0
    from_addr: str = ""
    subject: str = ""


@dataclass
class ActuationRun:
    enabled: bool
    planned: int = 0
    executed: int = 0
    shadow: int = 0
    skipped: int = 0
    errors: int = 0
    stale_closed: int = 0
    stale_shadow: int = 0
    actions: list[dict[str, Any]] = field(default_factory=list)


GwsRunner = Callable[[list[str], dict[str, str]], dict[str, Any] | list[Any] | None]


def _default_gws_actor(args: list[str], env: dict[str, str]) -> dict[str, Any] | None:
    done = subprocess.run(
        ["gws", *args],
        capture_output=True,
        text=True,
        timeout=ACT_TIMEOUT_S,
        env=env,
    )
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip() or done.stdout.strip() or f"exit {done.returncode}")
    if not done.stdout.strip():
        return {}
    parsed = json.loads(done.stdout)
    return parsed if isinstance(parsed, dict) else {"value": parsed}


class GwsActor:
    """Restricted Gmail mutator: labels, archive (`removeLabelIds=['INBOX']`),
    30-day Trash (`messages.trash`), and Drafts only (`drafts.create`)."""

    def __init__(
        self,
        env: dict[str, str],
        runner: GwsRunner = _default_gws_actor,
    ) -> None:
        self.env = env
        self.runner = runner
        self._label_ids: dict[str, str] | None = None

    def _call(self, args: list[str]) -> dict[str, Any]:
        if tuple(args[:4]) not in ACTION_CALLS:
            raise ActionNotAllowed(f"refused: gws {' '.join(args[:4])} is not allowlisted")
        raw = self.runner(args, self.env)
        return raw if isinstance(raw, dict) else {}

    def live_labels(self, provider_id: str) -> set[str] | None:
        """Fetch live Gmail labelIds (`format=minimal`) before destructive acts."""
        pid = _validate_id(provider_id)
        res = self._call([
            "gmail", "users", "messages", "get",
            "--params", json.dumps({"userId": "me", "id": pid, "format": "minimal"}),
        ])
        raw_labels = res.get("labelIds")
        if not isinstance(raw_labels, list):
            return None
        return {str(lbl) for lbl in raw_labels if lbl}

    def ensure_label(self, name: str) -> str:
        clean_name = _sanitize_header_text(name).strip()
        if not clean_name or len(clean_name) > 80:
            raise ValueError(f"invalid Gmail label name: {name!r}")
        if self._label_ids is None:
            res = self._call(["gmail", "users", "labels", "list", "--params", '{"userId":"me"}'])
            mapping: dict[str, str] = {}
            for item in res.get("labels") or ():
                if isinstance(item, dict) and item.get("name") and item.get("id"):
                    mapping[str(item["name"])] = str(item["id"])
            self._label_ids = mapping
        if clean_name in self._label_ids:
            return self._label_ids[clean_name]
        payload = json.dumps({
            "name": clean_name,
            "labelListVisibility": "labelShow",
            "messageListVisibility": "show",
        })
        created = self._call([
            "gmail", "users", "labels", "create",
            "--params", '{"userId":"me"}',
            "--json", payload,
        ])
        lid = str(created.get("id") or "").strip()
        if not lid:
            raise RuntimeError(f"labels.create returned no id for {clean_name!r}")
        self._label_ids[clean_name] = lid
        return lid

    def add_label(self, provider_id: str, label_name: str) -> None:
        pid = _validate_id(provider_id)
        lid = self.ensure_label(label_name)
        body = json.dumps({"addLabelIds": [lid]})
        self._call([
            "gmail", "users", "messages", "modify",
            "--params", json.dumps({"userId": "me", "id": pid}),
            "--json", body,
        ])

    def archive(self, provider_id: str) -> None:
        pid = _validate_id(provider_id)
        body = json.dumps({"removeLabelIds": ["INBOX"]})
        self._call([
            "gmail", "users", "messages", "modify",
            "--params", json.dumps({"userId": "me", "id": pid}),
            "--json", body,
        ])

    def trash(self, provider_id: str) -> None:
        pid = _validate_id(provider_id)
        self._call([
            "gmail", "users", "messages", "trash",
            "--params", json.dumps({"userId": "me", "id": pid}),
        ])

    def create_draft(
        self,
        *,
        to_addr: str,
        subject: str,
        body_text: str,
        in_reply_to: str = "",
        thread_id: str = "",
    ) -> str:
        if re.search(r"[\r\n\x00]", to_addr or "") or mailcasetool._UNSAFE.search(to_addr or ""):
            raise ValueError("recipient address must not contain control characters")
        validated_to = mailcases.trust_address((to_addr or "").strip())
        clean_subj = _sanitize_header_text(subject).strip()
        msg = email.message.EmailMessage()
        msg["To"] = validated_to
        msg["Subject"] = clean_subj
        if in_reply_to:
            clean_irt = _sanitize_header_text(in_reply_to).strip()
            if not _SAFE_MSGID_RE.fullmatch(clean_irt):
                raise ValueError(f"invalid In-Reply-To header: {in_reply_to!r}")
            msg["In-Reply-To"] = clean_irt
            msg["References"] = clean_irt
        msg.set_content(body_text or "")
        raw_b64 = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
        draft_obj: dict[str, Any] = {"message": {"raw": raw_b64}}
        if thread_id:
            draft_obj["message"]["threadId"] = _validate_id(thread_id, label="threadId")
        created = self._call([
            "gmail", "users", "drafts", "create",
            "--params", '{"userId":"me"}',
            "--json", json.dumps(draft_obj),
        ])
        return str(created.get("id") or "")


def _newest_verdict(verdicts: mailverdicts.VerdictStore, digest: str) -> dict[str, Any] | None:
    raw = verdicts.read(digest) or {}
    by_model = raw.get("by_model") if isinstance(raw, dict) else None
    if not isinstance(by_model, dict) or not by_model:
        return None
    recs = [r for r in by_model.values() if isinstance(r, dict)]
    if not recs:
        return None
    return max(recs, key=lambda r: float(r.get("recorded_at") or 0))


def _label_for_mail(record: dict[str, Any], header: mailindex.Header) -> str:
    gate = record.get("gate") if isinstance(record.get("gate"), dict) else {}
    nl = gate.get("newsletter") if isinstance(gate, dict) else {}
    if isinstance(nl, dict) and nl.get("gated"):
        return LABEL_NEWSLETTER
    verdict = record.get("verdict")
    if not isinstance(verdict, dict):
        return ""
    wanted = str(verdict.get("wanted") or "")
    kind = str(verdict.get("kind") or "").casefold()
    if wanted == "pay" or "invoice" in kind or "bill" in kind or "faktura" in kind:
        return LABEL_BILL
    if "receipt" in kind or "order" in kind or "delivery" in kind or "shipping" in kind:
        return LABEL_RECEIPT
    return ""


def _is_cautioned(record: dict[str, Any]) -> bool:
    gate_raw = record.get("gate")
    gate: dict[str, Any] = gate_raw if isinstance(gate_raw, dict) else {}
    flags = gate.get("flags") if isinstance(gate.get("flags"), list) else ()
    cf_raw = record.get("case_flags")
    case_flags: dict[str, Any] = cf_raw if isinstance(cf_raw, dict) else {}
    v_raw = record.get("verdict")
    verdict: dict[str, Any] = v_raw if isinstance(v_raw, dict) else {}
    suspicion = str(verdict.get("suspicion") or "none")
    sender_case = str(verdict.get("sender_case") or "consistent")
    return (
        bool(flags)
        or any(bool(v) for v in case_flags.values())
        or suspicion not in ("none", "")
        or sender_case not in ("consistent", mailreader.CANNOT_TELL, "")
    )


def is_cautioned(record: Mapping[str, Any] | None) -> bool:
    """Public alias for checking whether a verdict record carries a caution flag."""
    if not isinstance(record, Mapping):
        return False
    return _is_cautioned(dict(record))


def plan_actions(
    state_dir: os.PathLike | str,
    *,
    index: mailindex.MailIndex | None = None,
    store: mailcases.CaseStore | None = None,
    now: float | None = None,
    digests: Iterable[str] | None = None,
    labels_by_digest: Mapping[str, Iterable[str]] | None = None,
    sync: bool = True,
    holds_lock: bool = False,
) -> list[PlannedAction]:
    """Compute feedback-aware Zone C actions without executing anything."""
    ts = time.time() if now is None else float(now)
    idx = index if index is not None else mailindex.MailIndex(state_dir)
    case_store = store if store is not None else mailcases.CaseStore(state_dir)
    verdicts = mailverdicts.VerdictStore(state_dir)
    db = maildb.MailDB(state_dir)
    if sync:
        db.sync(
            index=idx,
            store=case_store,
            labels_by_digest=labels_by_digest,
            now=ts,
            holds_lock=holds_lock,
        )
    known_labels = db.labels_map()

    stale_closed_ids = {
        str(a.get("case") or "")
        for a in mailcases.read_acts(state_dir)
        if a.get("verb") == mailcases.CLOSE and a.get("by") == "stale_auto"
    }
    closure = mailitems.trusted_closure(state_dir)
    ctx = mailitems.Context(state_dir, index=idx, store=case_store, now=ts)
    derived = ctx.derive(needs_since=0.0)
    active_items = [
        item for item in derived.items() if ctx.state_of(item).state != mailitems.SETTLED
    ]
    open_digests = {item.anchor for item in active_items}
    convo_groups = idx.conversations()
    convo_by_digest: dict[str, list[mailindex.Header]] = {
        h.digest: grp for grp in convo_groups for h in grp
    }
    open_convos = {
        h.digest
        for item in active_items
        if item.kind in (mailitems.NEEDS, mailitems.YOURS)
        for h in convo_by_digest.get(item.anchor, ())
    }
    cases_by_digest: dict[str, list[mailcases.Case]] = {}
    for case in case_store.cases.values():
        for _at, d in case.mails:
            cases_by_digest.setdefault(d, []).append(case)
    corrections = mailprefs.corrections(state_dir)

    target_digests = (
        [d for d in digests if d in idx.by_digest]
        if digests is not None
        else sorted(idx.by_digest.keys(), key=lambda d: idx.by_digest[d].position)
    )
    planned: list[PlannedAction] = []
    min_trash_age_s = TRASH_MIN_AGE_DAYS * 86_400

    for digest in target_digests:
        header = idx.by_digest[digest]
        if header.mailbox != "gmail" or header.direction != "in" or not header.provider_id:
            continue
        labels = (
            {str(x) for x in labels_by_digest[digest]}
            if labels_by_digest is not None and digest in labels_by_digest
            else set(known_labels.get(digest, ()))
        )
        if "TRASH" in labels or "SPAM" in labels:
            continue
        record = _newest_verdict(verdicts, digest)
        if record is None:
            continue
        ending = str(record.get("ending") or "")
        if ending not in mailverdicts.FINAL_ENDINGS:
            continue

        gate_raw = record.get("gate")
        gate_d: dict[str, Any] = gate_raw if isinstance(gate_raw, dict) else {}
        auth_raw = gate_d.get("auth")
        auth = bool(auth_raw.get("authenticated")) if isinstance(auth_raw, dict) else False
        gated_nl = ending == mailreader.GATED
        cautioned = _is_cautioned(record)

        # 1. Reversible label suggestion only when un-cautioned & authenticated (or gated NL).
        if not cautioned and (auth or gated_nl):
            suggested_label = _label_for_mail(record, header)
            if suggested_label and suggested_label not in labels:
                planned.append(PlannedAction(
                    digest=digest,
                    provider_id=header.provider_id,
                    mailbox=header.mailbox,
                    action="label",
                    label_name=suggested_label,
                    reason=f"classified as {suggested_label}",
                    confidence=0.9,
                    from_addr=header.from_addr,
                    subject=header.subject,
                ))

        if "INBOX" not in labels or "STARRED" in labels:
            continue
        if digest in open_digests or digest in open_convos:
            continue
        if cautioned:
            continue

        feedback = db.sender_feedback(header.from_addr)
        correction = corrections.get(digest, "")
        if correction == "needed_action" or feedback.protected:
            continue

        verdict = record.get("verdict") if isinstance(record.get("verdict"), dict) else None
        wanted = str((verdict or {}).get("wanted") or "")
        if wanted in ("pay", "reply", "decide", "wait", mailreader.CANNOT_TELL):
            if correction != "junk":
                continue

        msg_cases = cases_by_digest.get(digest, ())
        has_open_or_auto_case = any(
            c.status != mailcases.CLOSED or c.id in stale_closed_ids for c in msg_cases
        )
        if has_open_or_auto_case and correction != "junk":
            continue

        keeper_clamped = mailverdicts.keeper_clamp_of(record)
        if keeper_clamped is not None:
            released = mailverdicts.keeper_released(record, closure=closure)
            touched_auto = any(c.id in stale_closed_ids for c in msg_cases)
            if not released or touched_auto:
                continue

        # Require authentication for ANY destructive or inbox-removing mutation.
        if not auth:
            continue

        eff = mailverdicts.effective_disposition(record, closure=closure)
        # Non-provider clocks (e.g. Tuta's sender-written Date header) can be
        # backdated before arrival, so clamp up to aish's first-read clock.
        header_at = float(header.at or ts)
        if header.at_source == "provider":
            received_at = header_at
        else:
            first_seen = ctx.first_read(digest)
            if first_seen == float("inf"):
                first_seen = ts
            received_at = max(header_at, first_seen)
        age_s = max(0.0, ts - received_at)
        att_raw = record.get("attachments")
        att_d: dict[str, Any] = att_raw if isinstance(att_raw, dict) else {}
        attach_count = int(att_d.get("count") or 0)
        on_case = bool(msg_cases)
        owner_in_thread = any(
            h.direction == "out" for h in convo_by_digest.get(digest, ())
        )

        # 2. High-confidence 30-day Gmail Trash (`messages.trash`) only.
        explicit_junk = correction == "junk" and (eff == "expire_after_grace" or gated_nl)
        clean_expired = (
            eff == "expire_after_grace"
            and age_s >= min_trash_age_s
            and attach_count == 0
            and not on_case
        )
        if (explicit_junk or clean_expired) and not owner_in_thread:
            planned.append(PlannedAction(
                digest=digest,
                provider_id=header.provider_id,
                mailbox=header.mailbox,
                action="trash",
                reason="owner junk correction" if explicit_junk
                       else f"expired past {TRASH_MIN_AGE_DAYS}d grace window",
                confidence=0.95 if explicit_junk else 0.9,
                from_addr=header.from_addr,
                subject=header.subject,
            ))
            continue

        # 3. Safe reversible Inbox Archive (`removeLabelIds=["INBOX"]`).
        safe_gated = gated_nl and attach_count == 0 and not on_case and not owner_in_thread
        if eff == "archive" or safe_gated or (correction == "junk" and not on_case):
            planned.append(PlannedAction(
                digest=digest,
                provider_id=header.provider_id,
                mailbox=header.mailbox,
                action="archive",
                reason="clean archive verdict" if eff == "archive"
                       else ("newsletter gated out of inbox" if gated_nl else "owner junk archive"),
                confidence=0.85,
                from_addr=header.from_addr,
                subject=header.subject,
            ))
    return planned


def plan_stale_case_closures(
    state_dir: os.PathLike | str,
    *,
    index: mailindex.MailIndex | None = None,
    store: mailcases.CaseStore | None = None,
    now: float | None = None,
    stale_days: int = STALE_CASE_DAYS,
) -> list[dict[str, Any]]:
    """Identify open cases inactive past `stale_days` with zero open obligations."""
    ts = time.time() if now is None else float(now)
    idx = index if index is not None else mailindex.MailIndex(state_dir)
    case_store = store if store is not None else mailcases.CaseStore(state_dir)
    ctx = mailitems.Context(state_dir, index=idx, store=case_store, now=ts)
    derived = ctx.derive(needs_since=0.0)
    busy_digests = {
        item.anchor
        for item in derived.items()
        if ctx.state_of(item).state != mailitems.SETTLED
    }
    pref_store = mailprefs.Store.load(state_dir)
    reminded_cases = {
        str(p.fields.get("case") or "")
        for p in pref_store.of(mailprefs.REMIND)
        if p.fields.get("case")
    }
    cutoff = ts - max(1, stale_days) * 86_400

    candidates: list[dict[str, Any]] = []
    for cid, case in sorted(case_store.cases.items()):
        if case.status != mailcases.OPEN or case.dismissed:
            continue
        if cid in reminded_cases:
            continue
        last_at = max((float(m[0]) for m in case.mails), default=float(case.created[0] or 0.0))
        if last_at > cutoff:
            continue
        if any(d in busy_digests for _at, d in case.mails):
            continue
        # Never auto-close a case with recorded amounts OR a pay-wanted mail unless
        # all derived items resolved.
        case_digests = {d for _a, d in case.mails}
        has_pay_mail = any(
            (r := ctx.readings.get(d)) is not None
            and str(r.verdict.get("wanted") or "") == "pay"
            for d in case_digests
        )
        if case.amounts or has_pay_mail:
            case_items = [item for item in derived.items() if item.anchor in case_digests]
            if not case_items or not all(
                ctx.state_of(item).state == mailitems.SETTLED for item in case_items
            ):
                continue
        if any(isinstance(r, dict) and (r.get("due") or r.get("text")) for r in case.reminders):
            continue
        candidates.append({
            "case": cid,
            "title": case.title,
            "last_mail_at": last_at,
            "age_days": round((ts - last_at) / 86_400, 1),
        })
    return candidates


def close_stale_cases(
    state_dir: os.PathLike | str,
    *,
    now: float | None = None,
    stale_days: int = STALE_CASE_DAYS,
    apply: bool = False,
    holds_lock: bool = False,
) -> tuple[int, list[dict[str, Any]]]:
    """Close (when `apply=True`) or shadow-report stale cases with no open items."""
    ts = time.time() if now is None else float(now)

    def _run_inside_lock() -> tuple[int, list[dict[str, Any]]]:
        cands = plan_stale_case_closures(state_dir, now=ts, stale_days=stale_days)
        if not cands or not apply:
            return 0, cands
        closed = 0
        store = mailcases.CaseStore(state_dir)
        for cand in cands:
            try:
                store.act(mailcases.CLOSE, {"case": cand["case"]}, by="stale_auto", now=ts)
                closed += 1
            except ValueError:
                continue
        return closed, cands

    if holds_lock:
        return _run_inside_lock()
    with mailcases.store_lock(state_dir) as held:
        if not held:
            return 0, []
        return _run_inside_lock()


def _append_shadow_jsonl(state_dir: os.PathLike | str, entries: list[dict[str, Any]]) -> None:
    if not entries:
        return
    path = mailindex.mail_dir(state_dir) / SHADOW_JSONL_NAME
    paths.ensure_private_dir(path.parent)
    payload = "".join(json.dumps(e, sort_keys=True, ensure_ascii=False) + "\n" for e in entries)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, payload.encode("utf-8"))
    finally:
        os.close(fd)


def _persist_action_record(
    state_dir: os.PathLike | str,
    db: maildb.MailDB,
    rec: dict[str, Any],
) -> None:
    _append_shadow_jsonl(state_dir, [rec])
    try:
        db.record_actions([rec])
    except Exception:  # noqa: BLE001 — JSONL ledger still recorded the mutation
        pass


def run_actuation(
    state_dir: os.PathLike | str,
    *,
    actor: GwsActor | None = None,
    index: mailindex.MailIndex | None = None,
    store: mailcases.CaseStore | None = None,
    now: float | None = None,
    digests: Iterable[str] | None = None,
    labels_by_digest: Mapping[str, Iterable[str]] | None = None,
    execute: bool | None = None,
    holds_lock: bool = False,
) -> ActuationRun:
    """Evaluate Zone C mail actions in shadow mode (default) or live when opted in."""
    ts = time.time() if now is None else float(now)
    live = actuation_enabled() if execute is None else bool(execute)
    db = maildb.MailDB(state_dir)
    planned = plan_actions(
        state_dir,
        index=index,
        store=store,
        now=ts,
        digests=digests,
        labels_by_digest=labels_by_digest,
        holds_lock=holds_lock,
    )
    known_labels = db.labels_map()
    result = ActuationRun(enabled=live, planned=len(planned))

    for act in planned:
        if db.already_acted(act.digest, act.action, act.label_name):
            result.skipped += 1
            continue
        if not live or actor is None:
            if db.already_shadowed(act.digest, act.action, act.label_name):
                result.skipped += 1
                continue
            rec = {
                **asdict(act),
                "created_at": ts,
                "executed": False,
                "dry_run": True,
                "status": "shadow",
                "detail": "",
            }
            _persist_action_record(state_dir, db, rec)
            result.shadow += 1
            result.actions.append(rec)
            continue

        # Refresh live Gmail labels immediately prior to destructive Inbox/Trash acts.
        cur_labels = set(known_labels.get(act.digest, ()))
        rec = {
            **asdict(act),
            "created_at": ts,
            "executed": False,
            "dry_run": False,
            "status": "error",
            "detail": "",
        }
        try:
            if act.action in ("archive", "trash"):
                live_lbls = actor.live_labels(act.provider_id)
                if live_lbls is not None:
                    cur_labels = live_lbls
                    db.update_labels(act.digest, cur_labels, checked_at=ts)
                    if "STARRED" in cur_labels or "INBOX" not in cur_labels:
                        result.skipped += 1
                        result.actions.append({
                            **asdict(act),
                            "created_at": ts,
                            "executed": False,
                            "dry_run": False,
                            "status": "aborted_live_guard",
                            "detail": "live Gmail labels changed (STARRED or removed from INBOX)",
                        })
                        continue
            if act.action == "label":
                actor.add_label(act.provider_id, act.label_name)
                cur_labels.add(act.label_name)
            elif act.action == "archive":
                actor.archive(act.provider_id)
                cur_labels.discard("INBOX")
            elif act.action == "trash":
                actor.trash(act.provider_id)
                cur_labels.discard("INBOX")
                cur_labels.add("TRASH")
            else:
                raise ValueError(f"unsupported batch action {act.action!r}")
            db.update_labels(act.digest, cur_labels, checked_at=ts)
            known_labels[act.digest] = tuple(sorted(cur_labels))
            rec["executed"] = True
            rec["status"] = "executed"
            result.executed += 1
        except Exception as exc:  # noqa: BLE001 — one mail action's failure stays recorded
            rec["detail"] = f"{type(exc).__name__}: {exc}"[:240]
            result.errors += 1
        _persist_action_record(state_dir, db, rec)
        result.actions.append(rec)

    if digests is None:
        stale_closed, stale_cands = close_stale_cases(
            state_dir,
            now=ts,
            apply=live and stale_autoclose_enabled(),
            holds_lock=holds_lock,
        )
        result.stale_closed = stale_closed
        result.stale_shadow = 0 if stale_closed else len(stale_cands)
    return result
