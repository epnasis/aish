"""`aish verifier --cases` / `--case <id>`: every checked answer as a case.

`aish verifier` counts. This module lays ONE checked answer out as a case a
person — or a later, separate judging step — can read: the owner's message,
the draft the check withheld, what was flagged, the ask, what the rework did,
the answer that was delivered, and what the owner did next. The pieces were
all recorded and scattered: the draft's text in the evidence store under the
`role` record's `draft.digest`, the findings on that record's output, the ask
on the `gate{gate:"evidence.verify"}` record and on aish's note in the log,
the rework's calls as `call` records, the delivered answer as the log's final
assistant message, and the per-task facts on `evidence_check` (docs/verifier.md,
trace contract §3.29, §6.18).

**A pure scan** in the family of `aish explain` and `aish usage`: no model
call, no network, no write, nothing that reports how aish behaves TODAY. It
says what was recorded and, where nothing was, which reader state applies —
never an empty text standing in for a missing one. It does not judge whether
the rework made an answer better, and it reads nothing into the wording of the
owner's next message: that is for whoever reads the case.

**Secrets.** As `aish explain`: recorded text is printed as recorded, with no
read-time scrub. Scrubbing reads the live Keychain, which a reader of the past
may not consult; what the writer scrubbed (tool results, streamed output) is
already scrubbed in the log, and the verifier's own inputs in the evidence
store are deliberately unscrubbed (docs/verifier.md, "Secrets"). The terminal
render goes through the CLI's live-output sanitiser, as `explain`'s does.

**One damaged log costs that log.** A file that cannot be read is counted and
skipped; a line that does not parse is counted and skipped; a file whose
records trip this reader is counted as unreadable, never a crash of the report.
"""

from __future__ import annotations

import datetime
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import evidence, verifier
from .session import synthetic_kind

# The reader states for a text (docs/diagnostics.md, "Three states, never
# two", and the per-chat store's six). The shared evidence store has no
# eviction and holds no media, so `evicted` and `never_stored` cannot arise
# for the draft; `absent` is explain's `purged` said with the doubt it carries.
RECORDED = "recorded"
EMPTY = "empty"
NOT_RECORDED = "not_recorded"
ABSENT = "absent_from_store"
UNREADABLE = "unreadable"

STATE_WORDS = {
    EMPTY: "recorded, and empty",
    NOT_RECORDED: "not recorded",
    ABSENT: "the record names a digest; the evidence store has no blob under it "
            "(purged, or never written there — the reader cannot tell which)",
    UNREADABLE: "a blob is stored under the digest, but it does not read back as the "
                "recorded bytes (it does not hash to its name, or is not text)",
}

ARGS_SHORT_CHARS = 120
DIGEST = re.compile(r"[0-9a-f]{64}")  # `evidence.digest_of`: sha256 hex

CANNOT_SAY = (
    "What this cannot say: whether the rework made the answer better. A flagged claim "
    "gone from the delivered answer may have been corrected, reworded or dropped; one "
    "still present may have been checked with a tool or ignored. His next message is "
    "shown as recorded and is not interpreted."
)
NO_EDIT_RECORD = (
    "aish records no edit of an answer (no such action writes to the log); a /fork "
    "copies the chat into a new log and writes nothing here"
)


@dataclass
class Scan:
    cases: list[dict] = field(default_factory=list)
    files: int = 0
    unreadable_files: int = 0
    damaged_files: int = 0  # read, but some lines did not parse
    skipped_lines: int = 0


# ---------------------------------------------------------------- reading


def _read(path: Path) -> tuple[list[dict], int]:
    """(records, lines that did not parse). A torn line is skipped and
    counted, never fatal — the same tolerance `explain._records` has, plus the
    count, because "a log was damaged" is a fact the report owes."""
    records: list[dict] = []
    skipped = 0
    for line in path.read_bytes().decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            skipped += 1
            continue
        if isinstance(record, dict):
            records.append(record)
        else:
            skipped += 1
    return records, skipped


def _step(record: dict) -> dict:
    step = record.get("step") if record.get("kind") == "trace" else None
    return step if isinstance(step, dict) else {}


def _user_text(record: dict) -> str | None:
    if record.get("kind") != "message" or record.get("role") != "user":
        return None
    content = record.get("content")
    return content if isinstance(content, str) else str(content or "")


def _typed(record: dict) -> bool:
    """A user message the owner wrote — not one of aish's notes, not a resume."""
    text = _user_text(record)
    return text is not None and synthetic_kind(text) == ""


def _brackets(records: list[dict]) -> list[tuple[int, int]]:
    """Turn brackets as `aish explain` draws them: at each `task_start` when
    the file has any, else at each user message aish did not write. Chosen
    per FILE (docs/diagnostics.md, turn bracketing)."""
    if any(r.get("kind") == "task_start" for r in records):
        starts = [i for i, r in enumerate(records) if r.get("kind") == "task_start"]
    else:
        starts = [i for i, r in enumerate(records) if _typed(r)]
    return [(s, starts[n + 1] if n + 1 < len(starts) else len(records))
            for n, s in enumerate(starts)]


def _record_day(record: dict) -> datetime.date | None:
    try:
        return datetime.date.fromisoformat(str(record.get("ts") or "")[:10])
    except ValueError:
        return None


def _chat_name(path: Path) -> str:
    stem = path.stem
    return stem[len("session-"):] if stem.startswith("session-") else stem


def _opening_turn_id(records: list[dict], start: int, end: int) -> str:
    """The string id of the first user message in the bracket — the turn a
    rating names and a redaction removes (`session._turn_id`)."""
    for i in range(start, end):
        if _user_text(records[i]) is not None:
            turn = records[i].get("turn")
            return turn if isinstance(turn, str) and turn else ""
    return ""


def _cases_in(records: list[dict], chat: str, since: datetime.date | None) -> list[dict]:
    """(summary, locator) for every check that RAN in one file."""
    out: list[dict] = []
    used: Counter = Counter()
    for ordinal, (start, end) in enumerate(_brackets(records), 1):
        opener = _opening_turn_id(records, start, end)
        for i in range(start, end):
            step = _step(records[i])
            if step.get("kind") != "evidence_check" or not step.get("ran"):
                continue
            key = opener or f"t{ordinal}"
            used[key] += 1
            # Stable: a recorded id, or the bracket's place in the file, and a
            # second check under one key (never expected: one per task end)
            # numbered rather than collapsed.
            case_id = f"{chat}:{key}" + (f"-{used[key]}" if used[key] > 1 else "")
            day = _record_day(records[i])
            if since is not None and (day is None or day < since):
                continue
            out.append(_summary(case_id, chat, opener, step, records[i], (start, end, i)))
    return out


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _int(value: Any) -> int | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (ValueError, OverflowError):  # NaN and infinity parse as JSON numbers
        return None


def _secs(ms: Any) -> float | None:
    value = _int(ms)
    return round(value / 1000, 1) if value is not None else None


def _summary(case_id: str, chat: str, opener: str, step: dict, record: dict,
             where: tuple[int, int, int]) -> dict:
    check = _dict(step.get("check"))
    rework = step.get("rework") if isinstance(step.get("rework"), dict) else None
    return {
        "id": case_id,
        "chat": chat,
        "opening_turn": opener or None,
        "turn": step.get("turn") if isinstance(step.get("turn"), int) else None,
        "at": str(record.get("ts") or ""),
        "model": str(step.get("model") or ""),
        "outcome": str(step.get("outcome") or ""),
        "kept": {str(k): _int(v) or 0 for k, v in _dict(check.get("kept")).items()},
        # Findings kept per owner rule marked `judged: true` — present only on
        # a check that was handed one, so an older record reads as it did.
        **({"kept_rules": {str(k): _int(v) or 0
                           for k, v in _dict(check.get("kept_rules")).items()}}
           if "kept_rules" in check else {}),
        "check_s": _secs(check.get("ms")),
        "delay_s": _secs(step.get("delay_ms")),
        "rework_model_calls": _int(rework.get("model_calls")) if rework else None,
        "rework_tool_calls": _int(rework.get("tool_calls")) if rework else None,
        # Marked by a Retry that discarded this attempt: still evidence.
        "discarded_by_retry": bool(record.get("superseded")),
        # His messages arrived during the check: the answer is to a changed question.
        "superseded_by_messages": bool(step.get("superseded")),
        "_where": where,
    }


# ---------------------------------------------------------------- the scan


def scan(root: Path | str | None = None, since: datetime.date | None = None) -> Scan:
    """Every check that ran, newest first. One unreadable file costs that file."""
    from .explain import state_dir

    directory = Path(root) if root is not None else state_dir()
    result = Scan()
    if not directory.is_dir():
        return result
    floor = datetime.datetime.combine(since, datetime.time()).timestamp() if since else None
    for path in sorted(directory.glob("session-*.jsonl")):
        try:
            if floor is not None and path.stat().st_mtime < floor:
                continue  # nothing in a file last written before the window
            records, skipped = _read(path)
            found = _cases_in(records, _chat_name(path), since)
        except Exception:  # noqa: BLE001 — a reader of many files fails per file
            result.unreadable_files += 1
            continue
        result.files += 1
        if skipped:
            result.damaged_files += 1
            result.skipped_lines += skipped
        result.cases += found
    # A /fork copies a chat's log into a new file, ids and all, so one checked
    # answer can sit in two logs. Said, not deduplicated: which copy is "the"
    # case is not the reader's to decide.
    by_opener: dict[str, list[dict]] = {}
    for case in result.cases:
        if case["opening_turn"]:
            by_opener.setdefault(case["opening_turn"], []).append(case)
    for case in result.cases:
        case["also_in"] = [c["id"] for c in by_opener.get(case["opening_turn"] or "", [])
                           if c["chat"] != case["chat"]]
    result.cases.sort(key=lambda c: (c["at"], c["id"]), reverse=True)
    return result


def public(case: dict) -> dict:
    return {k: v for k, v in case.items() if not k.startswith("_")}


def cases_json(result: Scan, since: datetime.date | None) -> dict[str, Any]:
    return {
        "since": str(since) if since else None,
        "files": result.files,
        "unreadable_files": result.unreadable_files,
        "damaged_files": result.damaged_files,
        "skipped_lines": result.skipped_lines,
        "cases": [public(c) for c in result.cases],
        "cannot_say": CANNOT_SAY,
    }


# ---------------------------------------------------------------- one case


def _draft(role: dict | None, root: Path) -> dict:
    draft = role.get("draft") if role else None
    digest = str(draft.get("digest") or "") if isinstance(draft, dict) else ""
    chars = draft.get("chars") if isinstance(draft, dict) else None
    out: dict[str, Any] = {"digest": digest or None,
                           "chars": chars if isinstance(chars, int) else None, "text": None}
    if not digest:
        return {**out, "state": NOT_RECORDED}
    if not DIGEST.fullmatch(digest):
        # Not a content address, so not a path this reader will open.
        return {**out, "state": UNREADABLE}
    text = evidence.get(digest, root)
    if text is None:
        on_disk = evidence.store_dir(root) / digest[:2] / digest
        return {**out, "state": UNREADABLE if on_disk.exists() else ABSENT}
    return {**out, "state": RECORDED if text else EMPTY, "text": text}


def _findings(role: dict | None, step: dict) -> tuple[str, list[dict], list[dict]]:
    output = role.get("output") if role else None
    if not isinstance(output, dict):
        return NOT_RECORDED, [], []
    raw = [f for f in output.get("findings") or () if isinstance(f, dict)]
    present = [c for c in _dict(step.get("rework")).get("claims") or ()
               if isinstance(c, dict)]
    # `rework.claims` is written in the same order as the findings it checks
    # (`verifier.still_present(ev.findings, …)`); paired only when the counts
    # agree, so a mismatch reads as unknown rather than as a wrong pairing.
    paired = len(present) == len(raw)
    findings = []
    for n, item in enumerate(raw):
        finding: dict[str, Any] = {"claim": str(item.get("claim") or ""),
                                   "kind": str(item.get("kind") or "")}
        if item.get("evidence"):
            finding["evidence"] = str(item["evidence"])
        if item.get("rule"):
            # The owner's rule the finding is about (a `judged: true` rule).
            finding["rule"] = str(item["rule"])
        # `present: null` is a finding with no claim to look for (a rule broken
        # by what the answer left out): unknown, never "gone".
        recorded = present[n].get("present") if paired and present else None
        finding["still_present"] = recorded if isinstance(recorded, bool) else None
        findings.append(finding)
    dropped = [{"kind": str(d.get("kind") or ""), "reason": str(d.get("reason") or "")}
               for d in output.get("dropped") or () if isinstance(d, dict)]
    return (RECORDED if findings else EMPTY), findings, dropped


def _short(args: Any) -> str:
    text = " ".join(json.dumps(args, ensure_ascii=False, sort_keys=True).split())
    return text if len(text) <= ARGS_SHORT_CHARS else text[: ARGS_SHORT_CHARS - 1] + "…"


def _owner_message(records: list[dict], start: int, end: int) -> dict:
    """The message that started the task, verbatim. When aish's own note
    opened it (a continuation, a resume), his last typed message before it."""
    first = next((i for i in range(start, end) if _user_text(records[i]) is not None), None)
    found: int | None
    if first is not None and _typed(records[first]):
        found, by = first, "owner"
    else:
        found = next((i for i in range(start - 1, -1, -1) if _typed(records[i])), None)
        by = "aish"
    if found is None:
        return {"state": NOT_RECORDED, "text": None,
                "opened_by": by if first is not None else None}
    record = records[found]
    return {"state": RECORDED, "text": _user_text(record), "at": str(record.get("ts") or ""),
            "turn": record.get("turn"), "opened_by": by,
            "discarded_by_retry": bool(record.get("superseded"))}


def _assistant_text(record: dict) -> str | None:
    if record.get("kind") != "message" or record.get("role") != "assistant":
        return None
    if record.get("interim"):
        return None  # a turn that called tools, not an answer
    content = record.get("content")
    return content if isinstance(content, str) else None


def detail(result: Scan, case_id: str, root: Path | str | None = None) -> dict | None:
    """Everything recorded about one case, in reading order; None if no
    checked answer has that id."""
    from .explain import state_dir

    directory = Path(root) if root is not None else state_dir()
    summary = next((c for c in result.cases if c["id"] == case_id), None)
    if summary is None:
        return None
    path = directory / f"session-{summary['chat']}.jsonl"
    records, _skipped = _read(path)
    # Re-located by id, not by the scan's index: the file may have grown since.
    again = {c["id"]: c for c in _cases_in(records, summary["chat"], None)}.get(case_id)
    if again is None:
        return None
    start, end, at = again["_where"]
    step = _step(records[at])
    role = None
    gates: list[tuple[int, dict]] = []
    for i in range(start, at):
        s = _step(records[i])
        if s.get("kind") == "role" and s.get("charter") == verifier.VERIFIER:
            if not (isinstance(s.get("turn"), int) and isinstance(step.get("turn"), int)
                    and s["turn"] != step["turn"]):
                role = s
        elif s.get("kind") == "gate" and s.get("gate") == "evidence.verify":
            gates.append((i, s))
    refused = next(((i, g) for i, g in gates if g.get("verdict") == "refused"), None)

    findings_state, findings, dropped = _findings(role, step)
    ask: dict[str, Any] = {"state": NOT_RECORDED, "text": None, "from": None}
    rework_calls: list[dict] = []
    if refused is not None:
        gate_at, gate = refused
        note = next((records[i] for i in range(gate_at, at)
                     if verifier.ASK_HEAD in (_user_text(records[i]) or "")), None)
        if note is not None:
            ask = {"state": RECORDED, "text": _user_text(note), "from": "note"}
        elif gate.get("message"):
            # The gate keeps only the opening `rules.GATE_MESSAGE_CHARS`.
            ask = {"state": RECORDED, "text": str(gate["message"]), "from": "gate"}
        results = {}
        for i in range(gate_at, at):
            s = _step(records[i])
            if s.get("kind") == "tool" and isinstance(s.get("call"), int):
                results[s["call"]] = s
        for i in range(gate_at, at):
            s = _step(records[i])
            if s.get("kind") != "call":
                continue
            done = results.get(s.get("call")) if isinstance(s.get("call"), int) else None
            rework_calls.append({
                "name": str(s.get("name") or ""),
                "args": s.get("args"),
                "args_short": _short(s.get("args")),
                "status": str(done.get("status") or "") if done else None,
            })

    delivered_record = None
    for i in range(start, at):
        if _assistant_text(records[i]) is not None:
            delivered_record = records[i]
    if delivered_record is None:
        delivered: dict[str, Any] = {"state": NOT_RECORDED, "text": None}
    else:
        text = _assistant_text(delivered_record) or ""
        delivered = {"state": RECORDED if text else EMPTY, "text": text,
                     "turn": delivered_record.get("turn")}
    delivered["chars_recorded"] = step.get("answer_chars")

    rework = step.get("rework") if isinstance(step.get("rework"), dict) else None
    return {
        **public(again),
        "also_in": summary.get("also_in", []),
        "log": path.name,
        "ended": step.get("ended"),
        "check": step.get("check") if isinstance(step.get("check"), dict) else {},
        "owner_message": _owner_message(records, start, end),
        "draft": _draft(role, directory),
        "findings_state": findings_state,
        "findings": findings,
        "findings_dropped": dropped,
        "gate_verdicts": [str(g.get("verdict") or "") for _i, g in gates],
        "sent_back": step.get("outcome") == verifier.OUTCOME_SENT_BACK,
        "ask": ask,
        "rework": None if rework is None else {
            "model_calls": rework.get("model_calls"),
            "answered": rework.get("answered"),
            "note": rework.get("note"),
            "usage": rework.get("usage"),
            "tool_calls": rework_calls,
            "tool_calls_recorded": rework.get("tool_calls"),
        },
        "delivered": delivered,
        "next": _next(records, end, at, again["opening_turn"], delivered),
    }


def _next(records: list[dict], end: int, at: int, opener: str | None,
          delivered: dict) -> dict:
    """What the owner did next, as recorded: a Retry of this attempt, his
    rating of this answer (the last record wins; `none` withdraws), and his
    next typed message. Nothing inferred from any of it."""
    retries = []
    for i in range(at + 1, end):
        s = _step(records[i])
        if s.get("kind") == "retry":
            retries.append({"at": str(records[i].get("ts") or ""),
                            "continued": bool(s.get("continued")),
                            "attempt": s.get("attempt")})
    keys = {k for k in (opener, delivered.get("turn")) if isinstance(k, str) and k}
    rating = None
    for record in records:
        if record.get("kind") == "rating" and str(record.get("turn") or "") in keys:
            rating = {"rating": str(record.get("rating") or ""),
                      "comment": str(record.get("comment") or ""),
                      "at": str(record.get("ts") or "")}
    message = None
    # From the check's own record on: a message he typed while the task ran
    # comes before it (and is the check's `superseded`), not after the answer.
    for i in range(at + 1, len(records)):
        if _typed(records[i]):
            message = {"text": _user_text(records[i]), "at": str(records[i].get("ts") or ""),
                       "turn": records[i].get("turn"),
                       # A Retry re-runs the question as a new task, which logs
                       # the question again — so after one, this is that copy.
                       "after_retry": bool(retries)}
            break
    return {"retry": retries, "rating": rating, "next_message": message,
            "edit": NO_EDIT_RECORD}


# ---------------------------------------------------------------- text


def _fmt_s(value: float | None) -> str:
    return f"{value:.1f} s" if value is not None else "—"


def render_cases(result: Scan, since: datetime.date | None) -> str:
    window = f"since {since}" if since else "all recorded"
    lines = [f"verifier cases — {window}: {len(result.cases)} checked answer(s) in "
             f"{result.files} chat log(s), newest first"]
    if result.unreadable_files:
        lines.append(f"  {result.unreadable_files} log file(s) could not be read")
    if result.skipped_lines:
        lines.append(f"  {result.skipped_lines} line(s) in {result.damaged_files} log(s) "
                     "did not parse and were skipped")
    if not result.cases:
        lines.append("  no check ran in what was read — nothing to list "
                     "(absence is not a result)")
        return "\n".join(lines)
    lines.append("")
    for case in result.cases:
        kept = ", ".join(f"{k} {v}" for k, v in case["kept"].items()) or "none kept"
        if case.get("kept_rules"):
            kept += "; your rules: " + ", ".join(
                f"{k} {v}" for k, v in case["kept_rules"].items())
        rework = ("—" if case["rework_model_calls"] is None else
                  f"rework {case['rework_model_calls']} call(s), "
                  f"{case['rework_tool_calls']} tool call(s)")
        flags = []
        if case["discarded_by_retry"]:
            flags.append("discarded by Retry")
        if case["superseded_by_messages"]:
            flags.append("his messages arrived during it")
        if case["also_in"]:
            flags.append("also in " + ", ".join(case["also_in"]))
        lines.append(f"  {case['id']}")
        lines.append(f"    {case['at']}  {case['model']}  {case['outcome']}  [{kept}]  "
                     f"check {_fmt_s(case['check_s'])}  delay {_fmt_s(case['delay_s'])}  "
                     f"{rework}" + (f"  ({'; '.join(flags)})" if flags else ""))
    lines += ["", "  aish verifier --case <id> shows one in full.", "  " + CANNOT_SAY]
    return "\n".join(lines)


def _block(text: str) -> list[str]:
    return ["    │ " + line for line in (text.splitlines() or [""])]


def _text_or_state(item: dict) -> list[str]:
    if item.get("state") == RECORDED and item.get("text") is not None:
        return _block(str(item["text"]))
    return [f"    ({STATE_WORDS.get(str(item.get('state')), item.get('state'))})"]


def render_case(case: dict) -> str:
    lines = [f"verifier case {case['id']}",
             f"  log {case['log']} · task ended {case['at']} ({case.get('ended') or '?'}) · "
             f"model {case['model']}",
             f"  outcome {case['outcome']} · check {_fmt_s(case['check_s'])} · "
             f"added delay {_fmt_s(case['delay_s'])}"]
    if case["discarded_by_retry"]:
        lines.append("  this attempt was discarded by a Retry (its records are marked "
                     "superseded in the log)")
    if case["superseded_by_messages"]:
        lines.append("  his messages arrived during the check: the answer is to a changed "
                     "question")
    if case["also_in"]:
        lines.append("  the same records are also in: " + ", ".join(case["also_in"]))

    owner = case["owner_message"]
    lines += ["", "HIS MESSAGE" + (" (the task was opened by aish's own note; his last "
                                   "typed message before it)"
                                   if owner.get("opened_by") == "aish" else "")]
    lines += _text_or_state(owner)

    draft = case["draft"]
    lines += ["", f"THE DRAFT THE CHECK HELD ({draft.get('chars') or '?'} chars recorded)"]
    lines += _text_or_state(draft)

    lines += ["", "WHAT THE CHECK FLAGGED"]
    if case["findings_state"] == NOT_RECORDED:
        lines.append("    (not recorded: no verifier role record with an output in this task)")
    elif not case["findings"]:
        lines.append("    nothing kept")
    for n, finding in enumerate(case["findings"], 1):
        present = finding["still_present"]
        rule = f" your rule \"{finding['rule']}\"" if finding.get("rule") else ""
        lines.append(f"  {n}. [{finding['kind']}]{rule} "
                     + ("" if present is None else
                        "still present verbatim in the delivered answer" if present else
                        "not present verbatim in the delivered answer"))
        if finding["claim"]:
            lines += _block(finding["claim"])
        else:
            lines.append("    (no statement quoted: the finding is about what the answer "
                         "leaves out)")
        if finding.get("evidence"):
            lines.append("     evidence the checker quoted from the record:")
            lines += _block(finding["evidence"])
    if case["findings_dropped"]:
        lines.append("  dropped by code: " + ", ".join(
            f"{d['kind']} ({d['reason']})" for d in case["findings_dropped"]))

    lines += ["", "SENT BACK" if case["sent_back"] else "NOT SENT BACK"]
    if case["sent_back"]:
        ask = case["ask"]
        lines.append("  the ask, as recorded"
                     + (" (the gate record keeps only its opening)"
                        if ask.get("from") == "gate" else "") + ":")
        lines += _text_or_state(ask)
        rework = case["rework"] or {}
        lines.append(f"  the rework: {rework.get('model_calls')} model call(s), "
                     f"answered with text: {rework.get('answered')}, "
                     f"aish's note written: {rework.get('note')}")
        calls = rework.get("tool_calls") or []
        if not calls:
            lines.append("    no tool call after the ask")
        for call in calls:
            status = f" → {call['status']}" if call.get("status") else ""
            lines.append(f"    {call['name']} {call['args_short']}{status}")

    delivered = case["delivered"]
    lines += ["", f"THE DELIVERED ANSWER ({delivered.get('chars_recorded') or '?'} chars "
                  "recorded)"]
    lines += _text_or_state(delivered)

    nxt = case["next"]
    lines += ["", "WHAT HE DID NEXT (as recorded)"]
    for retry in nxt["retry"]:
        lines.append(f"  Retry at {retry['at']} ("
                     + ("continue" if retry["continued"] else "regenerate") + ")")
    rating = nxt["rating"]
    if rating:
        word = {"up": "👍", "down": "👎", "none": "rating withdrawn"}.get(
            rating["rating"], rating["rating"])
        lines.append(f"  rating: {word} at {rating['at']}")
        if rating["comment"]:
            lines += _block(rating["comment"])
    else:
        lines.append("  no rating recorded on this answer")
    message = nxt["next_message"]
    if message:
        lines.append(f"  his next message, at {message['at']}"
                     + (" (logged after the Retry above)" if message["after_retry"] else "")
                     + ":")
        lines += _block(str(message["text"]))
    else:
        lines.append("  no later message from him in this chat")
    lines.append(f"  edits: {nxt['edit']}")
    lines += ["", CANNOT_SAY]
    return "\n".join(lines)
