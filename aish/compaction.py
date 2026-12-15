"""Compact & Continue (#427): distill a long conversation into a linked new chat.

The original log stays completely untouched on disk. A fresh linked `SessionLog`
is seeded with the active Objective, open Plan tasks, and the newest verbatim
task prompts + final answers that fit within `history_budget // 4`, while
dropping intermediate tool results, thinking traces, and synthetic reminders.
Both logs record bidirectional `compact` links (`from` / `to`).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import objective as obj_module
from . import web
from .session import SessionLog, _is_superseded, _record_or_none, synthetic_kind

DEFAULT_COMPACT_MAX_CHARS = 16_000
MIN_COMPACT_CHARS = 1_500
_BANG_RE = re.compile(r"^\[I ran `([^`]+)` myself")


class CompactionError(ValueError):
    """Raised when a chat cannot be compacted cleanly (nothing to compact or over budget)."""


@dataclass(frozen=True)
class CompactSeed:
    title: str
    origin: str
    model: str
    cwd: str
    trusted: tuple[str, ...]
    objective: dict[str, Any] | None
    plan: dict[str, Any] | None
    turns: tuple[tuple[str, str], ...]  # (user_prompt, assistant_answer)
    dropped_turns: int
    seed_chars: int
    has_outside: bool = False


@dataclass(frozen=True)
class CompactResult:
    source_path: Path
    new_path: Path
    title: str
    kept_turns: int
    dropped_turns: int
    seed_chars: int


def _extract_state(
    src_path: Path,
) -> tuple[str, str, str, str, list[str], dict | None, dict | None, list[tuple[str, str]]]:
    lines = src_path.read_text(encoding="utf-8").splitlines()
    origin = "user"
    model = ""
    cwd = ""
    title = ""
    trusted: list[str] = []
    latest_objective: dict | None = None
    latest_plan: dict | None = None
    turns: list[tuple[str, str]] = []
    pending_user: str | None = None
    pending_answer = ""

    for raw in lines:
        rec = _record_or_none(raw)
        if rec is None or _is_superseded(rec):
            continue
        kind = rec.get("kind")
        if kind == "origin" and rec.get("origin"):
            origin = str(rec["origin"])
        elif kind == "model" and rec.get("model"):
            model = str(rec["model"])
        elif kind == "cwd" and rec.get("cwd"):
            cwd = str(rec["cwd"])
        elif kind == "trust_dir" and rec.get("path"):
            p = str(rec["path"])
            if p not in trusted:
                trusted.append(p)
        elif kind == "title" and rec.get("title"):
            title = str(rec["title"])
        elif kind == "trace":
            step = rec.get("step")
            if isinstance(step, dict):
                sk = step.get("kind")
                if sk == obj_module.TRACKER or sk == "objective":
                    latest_objective = dict(step)
                elif sk == "plan" and isinstance(step.get("tasks"), list):
                    latest_plan = dict(step)
        elif kind == "message":
            role = rec.get("role")
            content = str(rec.get("content") or "")
            if role == "user":
                if synthetic_kind(content) or _BANG_RE.match(content):
                    continue
                if pending_user is not None:
                    turns.append((pending_user, pending_answer))
                pending_user = content
                pending_answer = ""
            elif role == "assistant" and pending_user is not None and content.strip():
                pending_answer = content

    if pending_user is not None:
        turns.append((pending_user, pending_answer))
    if not title and turns:
        stripped = turns[0][0].strip()
        if stripped:
            first_line = stripped.splitlines()[0]
            title = first_line[:60] + ("…" if len(first_line) > 60 else "")
    return origin, model, cwd, title, trusted, latest_objective, latest_plan, turns


def build_compact_seed(
    src_path: Path, *, max_chars: int = DEFAULT_COMPACT_MAX_CHARS
) -> CompactSeed:
    """Select active Objective, Plan, and newest verbatim conclusions fitting `max_chars`."""
    if not src_path.is_file():
        raise CompactionError(f"session log does not exist: {src_path.name}")
    budget = max(1, max_chars)
    origin, model, cwd, title, trusted, obj_step, plan_step, turns = _extract_state(src_path)
    if not turns and obj_step is None and plan_step is None:
        raise CompactionError("nothing to compact yet — start a conversation first.")

    meta_chars = 0
    if obj_step is not None:
        meta_chars += len(json.dumps(obj_step, ensure_ascii=False))
    if plan_step is not None:
        meta_chars += len(json.dumps(plan_step, ensure_ascii=False))
    if meta_chars > budget:
        raise CompactionError(
            f"active Objective + Plan alone use {meta_chars} chars, "
            f"exceeding the {budget}-char compaction cap."
        )

    kept_rev: list[tuple[str, str]] = []
    used = meta_chars
    for user_text, ans_text in reversed(turns):
        cost = len(user_text) + len(ans_text)
        if kept_rev and used + cost > budget:
            break
        if not kept_rev and used + cost > budget:
            # Keep at most one truncated conclusion only if the prompt itself fits;
            # never silently discard the entire active goal when over budget.
            room = budget - used - len(user_text)
            if room < 200:
                raise CompactionError(
                    f"active goal and newest exchange ({used + cost} chars) exceed the "
                    f"{budget}-char compaction cap."
                )
            ans_text = ans_text[: room - 1] + "…"
            cost = len(user_text) + len(ans_text)
        kept_rev.append((user_text, ans_text))
        used += cost

    kept = tuple(reversed(kept_rev))
    dropped = max(0, len(turns) - len(kept))
    return CompactSeed(
        title=title or src_path.stem,
        origin=origin,
        model=model,
        cwd=cwd,
        trusted=tuple(trusted),
        objective=obj_step,
        plan=plan_step,
        turns=kept,
        dropped_turns=dropped,
        seed_chars=used,
        has_outside=SessionLog.session_has_outside_content(src_path),
    )


def compact_chat(
    state_dir: Path,
    src_path: Path,
    *,
    max_chars: int = DEFAULT_COMPACT_MAX_CHARS,
) -> CompactResult:
    """Create a fresh linked session holding `build_compact_seed` without altering `src_path`."""
    seed = build_compact_seed(src_path, max_chars=max_chars)
    new_log = SessionLog.new(state_dir)
    if seed.origin != "user":
        new_log._write_line("origin", origin=seed.origin)
    if seed.model:
        new_log.model(seed.model)
    if seed.cwd:
        new_log._write_line("cwd", cwd=seed.cwd)
    for root in seed.trusted:
        new_log._write_line("trust_dir", path=root)
    if seed.has_outside:
        new_log._write_line("outside_content", outside=True, source=src_path.name)
        kept_note = (
            f"[aish: outside content kept in this chat — compacted from {src_path.name}]\n"
            f"{web.UNTRUSTED_NOTE}"
            "Earlier turns in this compacted chat came from a session that read outside content."
        )
        new_log._write_line("message", role="user", content=kept_note, source="compaction")
    new_title = f"Compact: {seed.title}"[:80]
    new_log._write_line("title", title=new_title, auto=True)
    new_log._write_line(
        "compact",
        direction="from",
        session=src_path.name,
        title=seed.title,
        dropped_turns=seed.dropped_turns,
    )
    if seed.objective is not None:
        carried_obj = dict(seed.objective)
        cites = []
        for c in carried_obj.get("cites") or ():
            if isinstance(c, dict):
                entry = dict(c)
                entry.setdefault("session", src_path.name)
                cites.append(entry)
        if cites:
            carried_obj["cites"] = cites
        new_log.step(carried_obj)
    if seed.plan is not None:
        new_log.step(dict(seed.plan))
    for user_text, ans_text in seed.turns:
        new_log._write_line("message", role="user", content=user_text)
        if ans_text.strip():
            new_log._write_line("message", role="assistant", content=ans_text)
    new_log.close()

    if src_path.is_file():
        src_writer = SessionLog(src_path)
        src_writer._write_line(
            "compact",
            direction="to",
            session=new_log.path.name,
            title=new_title,
            dropped_turns=seed.dropped_turns,
        )
        src_writer.close()

    return CompactResult(
        source_path=src_path,
        new_path=new_log.path,
        title=new_title,
        kept_turns=len(seed.turns),
        dropped_turns=seed.dropped_turns,
        seed_chars=seed.seed_chars,
    )
