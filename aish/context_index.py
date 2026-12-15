"""Derived SQLite + FTS5 index and freshness engine over canonical Markdown memory (#423, #444).

Markdown files (`~/.config/aish/{memory,skills,entities,vendor-skills}`) stay the single
human-readable, Obsidian-compatible source of truth. `<state_dir>/context.db` is strictly
derived: safe to delete, rebuilt incrementally from `(path, mtime_ns, size)` signatures,
and tolerated cleanly on SQLite errors.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from . import entities, paths, skills

FRESHNESS_HALF_LIFE_DAYS = 90.0
STALE_AGE_DAYS = 90
EXPIRING_SOON_DAYS = 7

_WORD_RE = re.compile(r"\w+", re.UNICODE)

_FILTER_ALIAS = {
    "all": "all",
    "pinned": "pinned",
    "mem": "memory",
    "memory": "memory",
    "memories": "memory",
    "skill": "skills",
    "skills": "skills",
    "third_party": "third_party",
    "entity": "entities",
    "entities": "entities",
    "stale": "stale",
    "retired": "retired",
}


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _filter_where(filter_mode: str, *, prefix: str = "") -> list[str]:
    mode = _FILTER_ALIAS.get((filter_mode or "all").strip().casefold(), "all")
    p = f"{prefix}." if prefix else ""
    if mode == "pinned":
        return [f"{p}pinned = 1", f"{p}active = 1"]
    if mode == "memory":
        return [f"{p}kind = 'memory'", f"{p}active = 1"]
    if mode == "skills":
        return [f"{p}slot = 'skill'", f"{p}active = 1"]
    if mode == "third_party":
        return [f"{p}slot = 'third_party'", f"{p}active = 1"]
    if mode == "entities":
        return [f"{p}slot = 'entity'", f"{p}active = 1"]
    if mode == "stale":
        return [f"{p}active = 1", f"({p}stale = 1 OR {p}expiring_soon = 1)"]
    if mode == "retired":
        return [f"{p}active = 0"]
    return [f"{p}active = 1"]


def _is_corruption_error(exc: BaseException) -> bool:
    msg = str(exc).casefold()
    if "locked" in msg or "busy" in msg:
        return False
    return any(
        tok in msg
        for tok in ("malformed", "not a database", "corrupt", "file is encrypted", "disk image")
    )

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS entries (
    key TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    slot TEXT NOT NULL,
    slug TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    keywords TEXT NOT NULL,
    aliases TEXT NOT NULL,
    body TEXT NOT NULL,
    path TEXT NOT NULL,
    mtime_ns INTEGER NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    pinned INTEGER NOT NULL,
    active INTEGER NOT NULL,
    status TEXT NOT NULL,
    expires TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    verified_at TEXT NOT NULL,
    supersedes TEXT NOT NULL,
    superseded_by TEXT NOT NULL,
    tainted INTEGER NOT NULL,
    freshness REAL NOT NULL,
    stale INTEGER NOT NULL,
    expiring_soon INTEGER NOT NULL
);
"""

_FTS_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
    key UNINDEXED,
    name,
    description,
    keywords,
    aliases,
    body,
    tokenize='unicode61'
);
"""


@dataclass(frozen=True)
class IndexedEntry:
    """One indexed Markdown entry surfaced to search, preflight ranking, and the web viewer."""

    key: str
    kind: str
    slot: str
    slug: str
    name: str
    description: str
    keywords: tuple[str, ...]
    aliases: tuple[str, ...]
    path: str
    pinned: bool
    active: bool
    status: str
    expires: str
    updated_at: str
    verified_at: str
    supersedes: str
    superseded_by: str
    tainted: bool
    freshness: float
    stale: bool
    expiring_soon: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "kind": self.kind,
            "slot": self.slot,
            "slug": self.slug,
            "name": self.name,
            "description": self.description,
            "keywords": list(self.keywords),
            "aliases": list(self.aliases),
            "path": self.path,
            "pinned": self.pinned,
            "active": self.active,
            "status": self.status,
            "expires": self.expires,
            "updated_at": self.updated_at,
            "verified_at": self.verified_at,
            "supersedes": self.supersedes,
            "superseded_by": self.superseded_by,
            "tainted": self.tainted,
            "freshness": round(self.freshness, 3),
            "stale": self.stale,
            "expiring_soon": self.expiring_soon,
        }


@dataclass(frozen=True)
class SyncStats:
    total: int = 0
    updated: int = 0
    removed: int = 0


def freshness_score(
    *,
    active: bool,
    pinned: bool,
    verified: date | None = None,
    updated: date | None = None,
    mtime: float = 0.0,
    expires: date | None = None,
    today: date | None = None,
) -> tuple[float, bool, bool]:
    """Compute `(score_0_to_1, stale, expiring_soon)` purely from file metadata."""
    if not active:
        return 0.0, False, False
    ref_day = today or date.today()
    anchor = verified or updated
    if anchor is None and mtime > 0:
        anchor = datetime.fromtimestamp(mtime, tz=UTC).date()
    age_days = max(0, (ref_day - anchor).days) if anchor is not None else 0
    decay = math.exp(-math.log(2.0) * age_days / FRESHNESS_HALF_LIFE_DAYS)
    expiring_soon = (
        expires is not None and 0 <= (expires - ref_day).days <= EXPIRING_SOON_DAYS
    )
    if pinned:
        score = max(0.85, decay)
        stale = False
    else:
        score = max(0.1, min(1.0, decay))
        if expiring_soon:
            score = min(1.0, score + 0.1)
        stale = age_days >= STALE_AGE_DAYS
    return score, stale, expiring_soon


def _sha256_file(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:24]
    except OSError:
        return ""


def _gather_sources(cwd: str, *, today: date | None = None) -> list[dict[str, Any]]:
    """Collect every Markdown entry record across skills, third-party, memory, and entities."""
    ref_day = today or date.today()
    rows: list[dict[str, Any]] = []

    def add_knowledge(entry: skills.Entry, slot: str) -> None:
        if entry.path is None:
            return
        try:
            st = entry.path.stat()
            mtime_ns = st.st_mtime_ns
            size = st.st_size
            mtime = st.st_mtime
        except OSError:
            return
        active = skills.entry_active(entry, ref_day)
        score, stale, expiring_soon = freshness_score(
            active=active,
            pinned=entry.pinned,
            verified=entry.verified,
            updated=entry.updated,
            mtime=mtime,
            expires=entry.expires,
            today=ref_day,
        )
        rows.append(
            {
                "key": f"{slot}:{entry.name}",
                "kind": entry.kind,
                "slot": slot,
                "slug": entry.name,
                "name": entry.name,
                "description": entry.description,
                "keywords": ", ".join(entry.keywords),
                "aliases": "",
                "body": entry.body,
                "path": str(entry.path),
                "mtime_ns": mtime_ns,
                "size": size,
                "pinned": 1 if entry.pinned else 0,
                "active": 1 if active else 0,
                "status": entry.status,
                "expires": entry.expires.isoformat() if entry.expires else "",
                "updated_at": entry.updated.isoformat() if entry.updated else "",
                "verified_at": entry.verified.isoformat() if entry.verified else "",
                "supersedes": entry.supersedes,
                "superseded_by": entry.superseded_by,
                "tainted": 1 if slot == "third_party" else 0,
                "freshness": score,
                "stale": 1 if stale else 0,
                "expiring_soon": 1 if expiring_soon else 0,
            }
        )

    seen_skills: set[str] = set()
    for d in skills.skill_dirs(cwd):
        for entry in skills._dir_entries(d, "skill"):
            if entry.name in seen_skills:
                continue
            seen_skills.add(entry.name)
            add_knowledge(entry, "skill")

    for entry in skills._merged([skills.VENDOR_SKILLS_DIR], "skill"):
        if entry.name not in seen_skills:
            add_knowledge(entry, "third_party")

    for entry in skills._merged(skills.memory_dirs(cwd), "memory"):
        add_knowledge(entry, "pinned" if entry.pinned else "memory")

    for ent in entities.all_entities():
        try:
            st = ent.path.stat()
            mtime_ns = st.st_mtime_ns
            size = st.st_size
            mtime = st.st_mtime
        except OSError:
            continue
        active = skills.lifecycle_active(ent.status, ent.expires, ref_day)
        score, stale, expiring_soon = freshness_score(
            active=active,
            pinned=False,
            mtime=mtime,
            expires=ent.expires,
            today=ref_day,
        )
        body = "\n".join([*ent.from_him, *ent.read_somewhere])
        rows.append(
            {
                "key": ent.ref,
                "kind": ent.kind,
                "slot": "entity",
                "slug": ent.slug,
                "name": ent.label,
                "description": ent.description,
                "keywords": "",
                "aliases": ", ".join(ent.aliases),
                "body": body,
                "path": str(ent.path),
                "mtime_ns": mtime_ns,
                "size": size,
                "pinned": 0,
                "active": 1 if active else 0,
                "status": ent.status,
                "expires": ent.expires.isoformat() if ent.expires else "",
                "updated_at": "",
                "verified_at": "",
                "supersedes": "",
                "superseded_by": "",
                "tainted": 1 if ent.read_somewhere else 0,
                "freshness": score,
                "stale": 1 if stale else 0,
                "expiring_soon": 1 if expiring_soon else 0,
            }
        )
    return rows


def _row_to_entry(row: sqlite3.Row) -> IndexedEntry:
    kw = tuple(w.strip() for w in row["keywords"].split(",") if w.strip())
    aliases = tuple(w.strip() for w in row["aliases"].split(",") if w.strip())
    return IndexedEntry(
        key=row["key"],
        kind=row["kind"],
        slot=row["slot"],
        slug=row["slug"],
        name=row["name"],
        description=row["description"],
        keywords=kw,
        aliases=aliases,
        path=row["path"],
        pinned=bool(row["pinned"]),
        active=bool(row["active"]),
        status=row["status"],
        expires=row["expires"],
        updated_at=row["updated_at"],
        verified_at=row["verified_at"],
        supersedes=row["supersedes"],
        superseded_by=row["superseded_by"],
        tainted=bool(row["tainted"]),
        freshness=float(row["freshness"]),
        stale=bool(row["stale"]),
        expiring_soon=bool(row["expiring_soon"]),
    )


class ContextIndex:
    """Derived SQLite FTS5 + freshness index bound to one `<state_dir>/context.db` path."""

    SCHEMA_VERSION = "1"

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.fts_enabled = True
        self._schema_ready = False

    @contextmanager
    def _connect(self, *, write: bool = False):
        if write or not self.db_path.exists():
            paths.ensure_private_dir(self.db_path.parent)
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            need_init = write or not self._schema_ready
            if not need_init:
                has_tbl = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='entries'"
                ).fetchone()
                need_init = has_tbl is None
            if need_init:
                if not write:
                    has_tbl = conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='entries'"
                    ).fetchone()
                    has_fts = conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='entries_fts'"
                    ).fetchone()
                    if has_tbl is not None:
                        self.fts_enabled = has_fts is not None
                        self._schema_ready = True
                    else:
                        conn.executescript(_SCHEMA_SQL)
                        try:
                            conn.executescript(_FTS_SQL)
                            self.fts_enabled = True
                        except sqlite3.OperationalError:
                            self.fts_enabled = False
                        self._schema_ready = True
                else:
                    try:
                        conn.execute("PRAGMA journal_mode = WAL")
                    except sqlite3.OperationalError:
                        pass
                    conn.executescript(_SCHEMA_SQL)
                    try:
                        conn.executescript(_FTS_SQL)
                        self.fts_enabled = True
                    except sqlite3.OperationalError:
                        self.fts_enabled = False
                    try:
                        os.chmod(self.db_path, 0o600)
                    except OSError:
                        pass
                    self._schema_ready = True
            yield conn
            if write:
                conn.commit()
        finally:
            conn.close()

    def _reset_corrupt(self) -> None:
        self._schema_ready = False
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self.db_path) + suffix)
            try:
                p.unlink()
            except FileNotFoundError:
                pass

    def sync(self, cwd: str, *, today: date | None = None) -> SyncStats:
        """Incrementally sync `context.db` from canonical Markdown files on disk."""
        sources = _gather_sources(cwd, today=today)
        try:
            return self._sync_once(sources, today=today or date.today())
        except sqlite3.DatabaseError as exc:
            if not _is_corruption_error(exc):
                raise
            self._reset_corrupt()
            return self._sync_once(sources, today=today or date.today())

    def _sync_once(self, sources: list[dict[str, Any]], *, today: date) -> SyncStats:
        with self._connect(write=True) as conn:
            ver_row = conn.execute("SELECT v FROM meta WHERE k='version'").fetchone()
            day_row = conn.execute("SELECT v FROM meta WHERE k='today'").fetchone()
            if ver_row is None or ver_row["v"] != self.SCHEMA_VERSION:
                conn.execute("DELETE FROM entries")
                if self.fts_enabled:
                    conn.execute("DELETE FROM entries_fts")
                conn.execute(
                    "INSERT OR REPLACE INTO meta (k, v) VALUES ('version', ?)",
                    (self.SCHEMA_VERSION,),
                )
            day_changed = day_row is None or day_row["v"] != today.isoformat()
            existing = {
                r["key"]: (r["path"], r["mtime_ns"], r["size"])
                for r in conn.execute("SELECT key, path, mtime_ns, size FROM entries")
            }
            live_keys = {row["key"] for row in sources}
            removed_keys = [k for k in existing if k not in live_keys]
            for k in removed_keys:
                conn.execute("DELETE FROM entries WHERE key = ?", (k,))
                if self.fts_enabled:
                    conn.execute("DELETE FROM entries_fts WHERE key = ?", (k,))
            updated = 0
            for row in sources:
                prev = existing.get(row["key"])
                if not day_changed and prev == (row["path"], row["mtime_ns"], row["size"]):
                    continue
                sha = _sha256_file(Path(row["path"]))
                conn.execute(
                    """
                    INSERT OR REPLACE INTO entries (
                        key, kind, slot, slug, name, description, keywords, aliases, body,
                        path, mtime_ns, size, sha256, pinned, active, status, expires,
                        updated_at, verified_at, supersedes, superseded_by, tainted,
                        freshness, stale, expiring_soon
                    ) VALUES (
                        :key, :kind, :slot, :slug, :name, :description, :keywords, :aliases,
                        :body, :path, :mtime_ns, :size, :sha256, :pinned, :active, :status,
                        :expires, :updated_at, :verified_at, :supersedes, :superseded_by,
                        :tainted, :freshness, :stale, :expiring_soon
                    )
                    """,
                    {**row, "sha256": sha},
                )
                if self.fts_enabled:
                    conn.execute("DELETE FROM entries_fts WHERE key = ?", (row["key"],))
                    conn.execute(
                        """
                        INSERT INTO entries_fts (key, name, description, keywords, aliases, body)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            row["key"],
                            row["name"],
                            row["description"],
                            row["keywords"],
                            row["aliases"],
                            row["body"],
                        ),
                    )
                updated += 1
            conn.execute(
                "INSERT OR REPLACE INTO meta (k, v) VALUES ('today', ?)",
                (today.isoformat(),),
            )
            return SyncStats(total=len(sources), updated=updated, removed=len(removed_keys))

    def freshness_map(self, cwd: str, *, today: date | None = None) -> dict[str, float]:
        """Return `{slug: freshness}` for active owner skills & memories (fail-open `{}`)."""
        try:
            self.sync(cwd, today=today)
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT slug, freshness FROM entries "
                    "WHERE active = 1 AND slot IN ('skill', 'memory', 'pinned')"
                ).fetchall()
                return {r["slug"]: float(r["freshness"]) for r in rows}
        except sqlite3.Error:
            return {}

    def search(
        self,
        query: str,
        *,
        slot: str | None = None,
        filter_mode: str | None = None,
        include_inactive: bool = False,
        limit: int = 25,
    ) -> list[IndexedEntry]:
        """FTS5 BM25 search boosted by freshness; sanitizes arbitrary user query tokens."""
        mode = filter_mode or slot or "all"
        tokens = _WORD_RE.findall(query or "")
        if not tokens:
            return self.list_entries(filter_mode=mode, limit=limit)
        with self._connect() as conn:
            where = _filter_where(mode, prefix="e")
            if include_inactive:
                where = [w for w in where if w != "e.active = 1"]
            params: list[Any] = []
            if self.fts_enabled:
                fts_q = " OR ".join(f'"{t}"*' for t in tokens[:12])
                where.append("entries_fts MATCH ?")
                sql = (
                    "SELECT e.* FROM entries_fts "
                    "JOIN entries e ON e.key = entries_fts.key "
                    f"WHERE {' AND '.join(where)} "
                    "ORDER BY (bm25(entries_fts) - (e.freshness * 0.5)) ASC "
                    "LIMIT ?"
                )
                rows = conn.execute(sql, [*params, fts_q, limit]).fetchall()
                return [_row_to_entry(r) for r in rows]
            like_clauses = [
                "(e.name LIKE ? ESCAPE '\\' OR e.description LIKE ? ESCAPE '\\' "
                "OR e.keywords LIKE ? ESCAPE '\\' OR e.body LIKE ? ESCAPE '\\')"
                for _ in tokens[:6]
            ]
            where.extend(like_clauses)
            for tok in tokens[:6]:
                pat = f"%{_escape_like(tok)}%"
                params.extend([pat, pat, pat, pat])
            sql = (
                f"SELECT e.* FROM entries e WHERE {' AND '.join(where)} "
                "ORDER BY e.pinned DESC, e.freshness DESC LIMIT ?"
            )
            return [_row_to_entry(r) for r in conn.execute(sql, [*params, limit])]

    def list_entries(
        self,
        *,
        filter_mode: str = "all",
        query: str = "",
        limit: int = 200,
    ) -> list[IndexedEntry]:
        """Return entries for `/memory` inspection (filtered & ordered cleanly)."""
        with self._connect() as conn:
            where = _filter_where(filter_mode)
            params: list[Any] = []
            if query.strip():
                pat = f"%{_escape_like(query.strip())}%"
                where.append(
                    "(name LIKE ? ESCAPE '\\' OR slug LIKE ? ESCAPE '\\' "
                    "OR description LIKE ? ESCAPE '\\' OR keywords LIKE ? ESCAPE '\\' "
                    "OR aliases LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\')"
                )
                params.extend([pat, pat, pat, pat, pat, pat])
            sql = (
                "SELECT * FROM entries "
                f"WHERE {' AND '.join(where)} "
                "ORDER BY active DESC, pinned DESC, stale DESC, freshness DESC, name ASC "
                "LIMIT ?"
            )
            rows = conn.execute(sql, [*params, limit]).fetchall()
            return [_row_to_entry(r) for r in rows]

    def summary(self) -> dict[str, int]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN active = 1 THEN 1 ELSE 0 END) AS total_active,
                    SUM(CASE WHEN active = 1 AND kind = 'memory' THEN 1 ELSE 0 END) AS memory,
                    SUM(CASE WHEN active = 1 AND pinned = 1 THEN 1 ELSE 0 END) AS pinned,
                    SUM(CASE WHEN active = 1 AND slot = 'skill' THEN 1 ELSE 0 END) AS skills,
                    SUM(
                        CASE WHEN active = 1 AND slot = 'third_party' THEN 1 ELSE 0 END
                    ) AS third_party,
                    SUM(CASE WHEN active = 1 AND slot = 'entity' THEN 1 ELSE 0 END) AS entities,
                    SUM(
                        CASE WHEN active = 1 AND (stale = 1 OR expiring_soon = 1) THEN 1 ELSE 0 END
                    ) AS stale,
                    SUM(CASE WHEN active = 0 THEN 1 ELSE 0 END) AS retired
                FROM entries
                """
            ).fetchone()
            if row is None:
                return {
                    k: 0
                    for k in (
                        "total_active", "memory", "pinned", "skills",
                        "third_party", "entities", "stale", "retired",
                    )
                }
            return {k: int(row[k] or 0) for k in row.keys()}


def _allowed_markdown_roots(cwd: str) -> tuple[Path, ...]:
    candidates = [
        *skills.skill_dirs(cwd),
        *skills.memory_dirs(cwd),
        skills.VENDOR_SKILLS_DIR,
        entities.knowledge_root(),
        paths.config_home(),
        paths.state_home(),
    ]
    roots: list[Path] = []
    for cand in candidates:
        try:
            roots.append(cand.resolve())
        except OSError:
            pass
    return tuple(roots)


def read_entry_markdown(
    db_path: Path, cwd: str, *, key: str
) -> dict[str, Any] | None:
    """Resolve `key` through the indexed catalog and read its canonical Markdown source."""
    idx = ContextIndex(db_path)
    idx.sync(cwd)
    with idx._connect() as conn:
        row = conn.execute("SELECT * FROM entries WHERE key = ?", (key,)).fetchone()
    if row is None:
        return None
    entry = _row_to_entry(row)
    target = Path(entry.path)
    try:
        resolved = target.resolve(strict=True)
    except OSError:
        return None
    allowed_roots = _allowed_markdown_roots(cwd)
    if not any(resolved.is_relative_to(root) for root in allowed_roots):
        return None
    try:
        markdown = resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return {**entry.as_dict(), "markdown": markdown}
