"""`/mail` — what the shadow inbox pipeline recorded, for the owner (#142 W5 S1.5).

The pipeline writes verdicts, an index and a health file; until this surface
the owner could see none of it. `/mail` lists the recent shadow results
newest first — the mail (date, sender, subject), the Reader's reading (kind
and meaning), what it WOULD have done (disposition, what the mail wants of
him) and the Gate's facts — under the watcher's health line, so a watcher that
has stopped is visible where he looks (the email-poll outage lesson, #362).

**The join is by digest.** The verdict store holds no subject and no sender
(`mailverdicts.build_record` keeps digest, provider id, gate and verdict); the
mail's own fields come from the index file for that digest
(`mailindex.load_header`). A verdict whose index file is missing or
unreadable is shown as such, never dropped.

**Rendering is the caller's sanitiser, applied to every string.** Almost
everything shown here was written by a stranger (subject, display name,
attachment names, flag details) or by a model steered by one (meaning, kind,
and the closed words, which are validated at write time and NOT trusted at
read time). `lines` takes `clean` with no default, and every string from a
record or an index file passes through it with its cap — the terminal passes
`cli._plain`, which also removes C1, every ESC form, bidi controls and the
Unicode line separators. Nothing here strips anything itself, so there is one
sanitiser and no second opinion about it.

Reads only. `docs/mail-assistant.md` §The owner surface.
"""

from __future__ import annotations

import datetime
import json
import os
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from . import mailactor, mailcases, maildb, mailindex, mailprefs, mailverdicts, mailwatch

#: How many results `/mail` shows by default, and the most `/mail <n>` shows.
MAIL_SHOWN = 20
MAIL_LIMIT_MAX = 200

# Render-time caps. Subjects are stored uncapped; `[:120]` is the backtest
# report's precedent. Each cap is applied AFTER the sanitiser so a marker
# cannot be cut in half.
SUBJECT_CHARS = 120
ADDRESS_CHARS = 120
NAME_CHARS = 60
MEANING_CHARS = 300
KIND_CHARS = 40
WORD_CHARS = 24
WHY_CHARS = 200
FLAG_TEXT_CHARS = 80
ATTACHMENT_CHARS = 60
ATTACHMENTS_SHOWN = 5
FLAGS_SHOWN = 6

# The watcher is scheduled every 15 minutes (`scripts/install-mailwatch-service.sh`);
# three intervals with no pass is shown as a warning. It says what was
# observed — no pass recorded since — never why.
STALE_AFTER_S = 45 * 60

Clean = Callable[[str], str]


@dataclass
class Row:
    """One recorded reading of one mail by one model, joined to its index entry."""

    record: dict[str, Any]
    header: mailindex.Header | None
    sort_at: float = 0.0
    # The live store's closures (`mailcases.CaseStore.closure`): what releases
    # a keeper clamp. None reads as "no case closed".
    closure: mailcases.Closure | None = None


@dataclass
class View:
    rows: list[Row] = field(default_factory=list)
    total: int = 0
    unreadable: int = 0


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def collect(state_dir: os.PathLike | str, limit: int = MAIL_SHOWN) -> View:
    """The newest `limit` readings, by the mail's own time, each joined to its
    index entry by digest. One unreadable verdict file costs that file and is
    counted."""
    view = View()
    rows: list[Row] = []
    for path in sorted(mailverdicts.store_dir(state_dir).glob("*/*.json")):
        try:
            raw = json.loads(path.read_text())
            by_model = raw.get("by_model") if isinstance(raw, dict) else None
            if not isinstance(by_model, dict):
                raise ValueError("no by_model")
        except (OSError, ValueError, AttributeError):
            view.unreadable += 1
            continue
        for record in by_model.values():
            if isinstance(record, dict):
                rows.append(Row(record, None, _float(record.get("at"))))
    view.total = len(rows)
    rows.sort(key=lambda r: (r.sort_at, _float(r.record.get("recorded_at"))), reverse=True)
    view.rows = rows[: max(0, limit)]
    # The SAME closure the report reads: membership through the trusted
    # reader, so /mail, the CSV and the report render one fact.
    from . import mailitems  # mailitems reads this module through mailreport

    closure = mailitems.trusted_closure(state_dir)
    for row in view.rows:
        row.header = mailindex.load_header(state_dir, str(row.record.get("mail") or ""))
        row.closure = closure
    return view


def read_health(state_dir: os.PathLike | str) -> dict[str, Any] | None:
    try:
        raw = json.loads(mailwatch.health_path(state_dir).read_text())
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _when(ts: Any) -> str:
    value = _float(ts)
    if not value:
        return "never"
    return datetime.datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M")


def _age(ts: Any, now: float) -> str:
    seconds = max(0.0, now - _float(ts))
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 2 * 86400:
        return f"{seconds / 3600:.1f} h ago"
    return f"{seconds / 86400:.1f} days ago"


def health_lines(state: dict[str, Any] | None, now: float, clean: Clean) -> list[tuple[str, str]]:
    """(severity, text) pairs: "warn" for anything the owner should notice —
    no pass recorded, none recently, a failing listing on any inbox."""
    if state is None:
        return [("warn", "watcher: no pass recorded (no watch_health.json) — "
                         "aish-mailwatch has not run against this state tree")]
    out: list[tuple[str, str]] = []
    last_pass = state.get("last_pass_at")
    stale = now - _float(last_pass) > STALE_AFTER_S
    summary = _mapping(state.get("last_pass"))
    counts = (f"{int(_float(summary.get('listed')))} listed, "
              f"{int(_float(summary.get('assessed')))} assessed")
    line = f"watcher: last pass {_when(last_pass)} ({_age(last_pass, now)}); {counts}"
    if stale:
        line += " — no pass recorded since"
    out.append(("warn" if stale else "ok", line))
    sources = _mapping(state.get("sources"))
    if not sources and int(_float(state.get("failed_listings"))):
        # A health file from before per-inbox health: one streak for the pass.
        sources = {"mailbox": {"failed_listings": state.get("failed_listings"),
                               "last_ok_at": state.get("last_ok_at")}}
    for name, source in sorted(sources.items()):
        if not isinstance(source, dict):
            continue
        streak = int(_float(source.get("failed_listings")))
        label = clean(str(name))[:WORD_CHARS]
        ran = source.get("last_run_at")
        if ran is not None and _float(ran) != _float(last_pass):
            # Not read on the last pass: its streak and counts are history,
            # and are not shown as current.
            out.append(("warn", f"watcher: {label} was not read on the last pass; last read "
                                f"{_when(ran)}"))
            continue
        if streak:
            failure = clean(str(source.get("last_failure") or ""))[:WHY_CHARS]
            out.append(("warn", (
                f"watcher: {label} listing FAILED on the last {streak} pass(es); last good "
                f"listing {_when(source.get('last_ok_at'))}"
                + (f" — {failure}" if failure else "")
            )))
        else:
            out.append(("ok", f"watcher: {label} listing ok"))
        note = clean(str(source.get("note") or ""))[:WHY_CHARS]
        if note:
            out.append(("warn", f"watcher: {label}: {note}"))
        unparseable = int(_float(source.get("unparseable")))
        if unparseable:
            out.append(("warn", f"watcher: {label}: {unparseable} mail(s) on the last pass could "
                                "not be parsed and were not assessed"))
        pending = int(_float(source.get("unfetched")))
        if pending:
            out.append(("warn" if streak else "ok",
                        f"watcher: {label}: {pending} listed mail(s) not yet fetched — "
                        "the next pass tries them again"))
    return out


def _capped(clean: Clean, value: Any, cap: int) -> str:
    text = " ".join(clean(str(value if value is not None else "")).split())
    return text if len(text) <= cap else text[: cap - 1] + "…"


def gate_words(record: dict[str, Any], clean: Clean) -> list[str]:
    gate = _mapping(record.get("gate"))
    words: list[str] = []
    auth = _mapping(gate.get("auth"))
    if auth:
        if auth.get("authenticated") is True:
            words.append("authenticated")
        else:
            why = auth.get("why") or auth.get("verdict") or "no result"
            words.append(f"NOT authenticated ({_capped(clean, why, WHY_CHARS)})")
    grade = _mapping(gate.get("grade"))
    if grade.get("grade"):
        words.append(f"grade {_capped(clean, grade['grade'], WORD_CHARS)}")
    newsletter = _mapping(gate.get("newsletter"))
    if newsletter.get("gated"):
        by = "+".join(_capped(clean, b, WORD_CHARS) for b in newsletter.get("by") or ())
        words.append(f"newsletter-gated ({by or '?'})")
    flags = [f for f in gate.get("flags") or () if isinstance(f, dict)]
    if flags:
        shown = ", ".join(
            f"{_capped(clean, f.get('what'), WORD_CHARS)}"
            f"({_capped(clean, f.get('detail'), FLAG_TEXT_CHARS)})"
            for f in flags[:FLAGS_SHOWN]
        )
        more = f" +{len(flags) - FLAGS_SHOWN} more" if len(flags) > FLAGS_SHOWN else ""
        words.append(f"flags: {shown}{more}")
    case_flags = _mapping(record.get("case_flags"))
    raised = [_capped(clean, name, WORD_CHARS) for name, cases in sorted(case_flags.items())
              if cases]
    if raised:
        words.append("case flags: " + ", ".join(raised))
    return words


def row_lines(row: Row, clean: Clean) -> list[tuple[str, str]]:
    """The lines for one reading. EVERY string from the record or the index
    goes through `clean` — including the closed words, which were validated
    when written and are not trusted now."""
    record, header = row.record, row.header
    when = _when(row.sort_at)
    model = _capped(clean, record.get("model") or "(no model)", WORD_CHARS * 2)
    if header is not None:
        sender = _capped(clean, header.from_addr or "(no address)", ADDRESS_CHARS)
        name = _capped(clean, mailindex.display_name(header.from_value), NAME_CHARS)
        subject = _capped(clean, header.subject or "(no subject)", SUBJECT_CHARS)
        box = _capped(clean, getattr(header, "mailbox", "") or "", WORD_CHARS)
        head = f"{when}  {sender}" + (f" ({name})" if name else "") + f" — {subject}"
        if box:
            head += f"  [{box}]"
    else:
        pid = _capped(clean, record.get("provider_id") or "?", ADDRESS_CHARS)
        head = f"{when}  (not in the index: provider id {pid})"
    out = [("head", head)]
    verdict = record.get("verdict")
    verdict = verdict if isinstance(verdict, dict) else None
    ending = _capped(clean, record.get("ending") or "?", WORD_CHARS)
    if verdict is not None:
        kind = _capped(clean, verdict.get("kind") or "?", KIND_CHARS)
        meaning = _capped(clean, verdict.get("meaning") or "", MEANING_CHARS)
        out.append(("body", f"  reading: {kind} — {meaning}"))
        effective = mailverdicts.effective_disposition(record, closure=row.closure)
        would = f"  would: {_capped(clean, effective, WORD_CHARS)}"
        clamped = mailverdicts.clamp_of(record)
        if clamped:
            source = _capped(clean, clamped.get("from"), WORD_CHARS)
            days = _capped(clean, clamped.get("owner_wrote_days"), WORD_CHARS)
            limit = _capped(clean, clamped.get("limit"), WORD_CHARS)
            would += (f" [CLAMPED from {source}: you wrote in this conversation {days} days "
                      f"before it, within {limit}]")
        keeper = mailverdicts.keeper_clamp_of(record)
        if keeper:
            source = _capped(clean, keeper.get("from"), WORD_CHARS)
            signals = ", ".join(
                _capped(clean, s, WORD_CHARS).replace("_", " ")
                for s in _list(keeper.get("signals")) if isinstance(s, str)
            ) or "?"
            if mailverdicts.keeper_released(record, closure=row.closure):
                would += (f" [keeper clamp from {source} RELEASED: {signals} — you closed "
                          "its case]")
            else:
                would += (f" [KEEPER-CLAMPED from {source}: {signals} — kept visible until "
                          "its case closes]")
        would += f"; wants of you: {_capped(clean, verdict.get('wanted'), WORD_CHARS)}"
        deadline = _capped(clean, verdict.get("deadline") or "", WORD_CHARS)
        if deadline and deadline != "none":
            would += f" by {deadline}"
        for axis, quiet in (("suspicion", "none"), ("sender_case", "consistent")):
            value = _capped(clean, verdict.get(axis) or "", WORD_CHARS)
            if value and value != quiet:
                would += f"; {axis.replace('_', ' ')}: {value}"
        out.append(("body", would + f"  ({model})"))
    else:
        why = _capped(clean, record.get("why") or "", WHY_CHARS)
        out.append(("body", f"  ending: {ending}" + (f" — {why}" if why else "") + f"  ({model})"))
    gate = gate_words(record, clean)
    if gate:
        out.append(("gate", "  gate: " + " · ".join(gate)))
    attachments = _mapping(record.get("attachments"))
    names = [n for n in attachments.get("names") or () if isinstance(n, str)]
    if names:
        shown = ", ".join(_capped(clean, n, ATTACHMENT_CHARS) for n in names[:ATTACHMENTS_SHOWN])
        count = int(_float(attachments.get("count"))) or len(names)
        more = f" (+{count - ATTACHMENTS_SHOWN} more)" if count > ATTACHMENTS_SHOWN else ""
        out.append(("body", f"  attachments (names only, not read): {shown}{more}"))
    return out


def lines(
    state_dir: os.PathLike | str,
    *,
    clean: Clean,
    limit: int = MAIL_SHOWN,
    now: float | None = None,
) -> list[tuple[str, str]]:
    """Everything `/mail` prints, as (style, text). `clean` is REQUIRED: there
    is no unsanitised way to render this."""
    now = time.time() if now is None else now
    out = health_lines(read_health(state_dir), now, clean)
    # The daily report's own health (#142 W5): a failed delivery lands here,
    # where he already looks. Imported here: mailreport builds on this module.
    from . import mailreport

    out += mailreport.health_lines(state_dir, now, clean)
    view = collect(state_dir, limit)
    if view.unreadable:
        out.append(("warn", f"{view.unreadable} verdict file(s) could not be read"))
    if not view.rows:
        out.append(("body", "no shadow results recorded yet"))
        return out
    out.append(("body", f"newest {len(view.rows)} of {view.total} recorded reading(s) — "
                        "shadow mode: nothing was done to any of these mails"))
    for row in view.rows:
        out.extend(row_lines(row, clean))
    return out


def parse_limit(args: Iterable[str]) -> int | None:
    """`/mail` → MAIL_SHOWN, `/mail 50` → 50 (capped at MAIL_LIMIT_MAX); anything else None."""
    words = [a for a in args if a]
    if not words:
        return MAIL_SHOWN
    if len(words) == 1 and words[0].isdigit() and int(words[0]) > 0:
        return min(int(words[0]), MAIL_LIMIT_MAX)
    return None


def search_lines(
    state_dir: os.PathLike | str,
    query: str,
    *,
    clean: Clean,
    limit: int = MAIL_SHOWN,
) -> list[tuple[str, str]]:
    """FTS5 search across `<state>/mail/mail.db`, every string passed through `clean`."""
    db = maildb.MailDB(state_dir)
    if not db.path.is_file():
        return [("body", "mail.db has not been built yet — run aish-mailwatch --once first")]
    hits = db.search(query, limit=limit)
    if not hits:
        return [("body", f"no matching mail for {_capped(clean, query, WHY_CHARS)}")]
    out: list[tuple[str, str]] = [
        ("body", f"{len(hits)} match(es) in mail.db for {_capped(clean, query, WHY_CHARS)}:")
    ]
    for hit in hits:
        when = _when(hit.at_ts)
        sender = _capped(clean, hit.from_addr or "?", ADDRESS_CHARS)
        subj = _capped(clean, hit.subject or "(no subject)", SUBJECT_CHARS)
        box = _capped(clean, hit.mailbox or "?", WORD_CHARS)
        out.append(("head", f"{when}  {sender} — {subj}  [{box}]"))
        disp = _capped(clean, hit.effective_disposition or hit.disposition or "unread", WORD_CHARS)
        want = _capped(clean, hit.wanted or "?", WORD_CHARS)
        meaning = _capped(clean, hit.meaning or "", MEANING_CHARS)
        detail = f"  disposition: {disp}; wants: {want}"
        if meaning:
            detail += f" — {meaning}"
        out.append(("body", detail))
    return out


def action_lines(
    state_dir: os.PathLike | str,
    *,
    clean: Clean,
    limit: int = MAIL_SHOWN,
) -> list[tuple[str, str]]:
    """Zone C shadow/live actuation queue & recent records, through `clean`."""
    mode = "LIVE ACTUATION ENABLED" if mailactor.actuation_enabled() else "shadow mode (dry-run)"
    db = maildb.MailDB(state_dir)
    rows = db.recent_actions(limit=limit) if db.path.is_file() else []
    out: list[tuple[str, str]] = [("body", f"inbox actuation: {mode}")]
    if not rows:
        out.append(("body", "no shadow or executed mailbox actions recorded yet"))
        return out
    for row in rows:
        when = _when(row.get("created_at"))
        act = _capped(clean, str(row.get("action") or "?"), WORD_CHARS)
        status = _capped(clean, str(row.get("status") or "?"), WORD_CHARS)
        label = _capped(clean, str(row.get("label_name") or ""), WORD_CHARS)
        reason = _capped(clean, str(row.get("reason") or ""), WHY_CHARS)
        raw_digest = str(row.get("digest") or "")
        digest = _capped(clean, raw_digest, 12)
        header = mailindex.load_header(state_dir, raw_digest) if raw_digest else None
        if header is not None:
            sender = _capped(clean, header.from_addr or "(no address)", ADDRESS_CHARS)
            name = _capped(clean, mailindex.display_name(header.from_value), NAME_CHARS)
            subject = _capped(clean, header.subject or "(no subject)", SUBJECT_CHARS)
            head = f"{when}  {sender}" + (f" ({name})" if name else "") + f" — {subject}"
        else:
            head = f"{when}  (message {digest or '?'})"
        out.append(("head", head))
        line = f"  [{status}] {act}"
        if label:
            line += f" {label}"
        if reason:
            line += f" — {reason}"
        out.append(("body", line))
    return out


_DISPOSITION_LABELS = {
    "surface": "Keep visible",
    "hold": "Hold for review",
    "archive": "Archive",
    "expire_after_grace": "Expendable",
}

_STATUS_LABELS = {
    "shadow": "Dry-run preview",
    "executed": "Applied",
    "error": "Failed",
    "aborted_live_guard": "Skipped (labels changed)",
}


def human_action_label(action: str, label_name: str = "") -> str:
    act = (action or "").strip().lower()
    if act == "trash":
        return "Move to 30-day Trash"
    if act == "archive":
        return "Archive from Inbox"
    if act == "label":
        return f"Add label {label_name}".strip() if label_name else "Add label"
    return act.replace("_", " ").capitalize() or "Action"


def pending_action_items(
    state_dir: os.PathLike | str,
    *,
    clean: Clean,
    limit: int = MAIL_SHOWN,
) -> dict[str, Any]:
    """Structured pending Gmail cleanups + recent action history for interactive `/mail`."""
    planned = mailactor.plan_actions(state_dir, sync=False)
    db = maildb.MailDB(state_dir)
    has_db = db.path.is_file()
    pending: list[dict[str, Any]] = []
    for act in reversed(planned):
        if has_db and db.already_acted(act.digest, act.action, act.label_name):
            continue
        label_clean = _capped(clean, act.label_name, WORD_CHARS) if act.label_name else ""
        pending.append({
            "digest": act.digest,
            "sender": _capped(clean, act.from_addr or "(no address)", ADDRESS_CHARS),
            "subject": _capped(clean, act.subject or "(no subject)", SUBJECT_CHARS),
            "action": act.action,
            "label_name": label_clean,
            "action_label": human_action_label(act.action, label_clean),
            "reason": _capped(clean, act.reason, WHY_CHARS),
            "confidence": round(float(act.confidence or 0.0), 2),
        })
        if len(pending) >= limit:
            break

    recent_rows = db.recent_actions(limit=limit) if has_db else []
    recent: list[dict[str, Any]] = []
    for row in recent_rows:
        raw_digest = str(row.get("digest") or "")
        header = mailindex.load_header(state_dir, raw_digest) if raw_digest else None
        if header is not None:
            sender = _capped(clean, header.from_addr or "(no address)", ADDRESS_CHARS)
            subject = _capped(clean, header.subject or "(no subject)", SUBJECT_CHARS)
        else:
            sender = _capped(clean, raw_digest or "?", 16)
            subject = "(message unavailable)"
        act_name = str(row.get("action") or "")
        label_clean = _capped(clean, str(row.get("label_name") or ""), WORD_CHARS)
        status = str(row.get("status") or "")
        recent.append({
            "digest": raw_digest,
            "when": _when(row.get("created_at")),
            "sender": sender,
            "subject": subject,
            "action": _capped(clean, act_name, WORD_CHARS),
            "label_name": label_clean,
            "action_label": human_action_label(act_name, label_clean),
            "status": _capped(clean, status, WORD_CHARS),
            "status_label": _STATUS_LABELS.get(status, status or "Recorded"),
            "reason": _capped(clean, str(row.get("detail") or row.get("reason") or ""), WHY_CHARS),
        })

    return {
        "total_pending": len(pending),
        "pending": pending,
        "recent": recent,
    }


def inbox_triage_items(
    state_dir: os.PathLike | str,
    *,
    clean: Clean,
    limit: int = MAIL_SHOWN,
) -> list[dict[str, Any]]:
    """Structured inbox triage rows for `/mail` with safe capability flags."""
    from . import mailitems

    view = collect(state_dir, limit=limit)
    idx = mailindex.MailIndex(state_dir)
    ctx = mailitems.Context(state_dir, index=idx, now=time.time())
    derived = ctx.derive()
    open_by_anchor: dict[str, tuple[str, str]] = {}
    for item in derived.items():
        state = ctx.state_of(item)
        if state.state != mailitems.SETTLED and not state.by_owner:
            open_by_anchor.setdefault(item.anchor, (item.key, item.kind))
    corrections = mailprefs.corrections(state_dir)

    out: list[dict[str, Any]] = []
    for row in view.rows:
        record = row.record
        header = row.header
        digest = str(record.get("mail") or "")
        if header is not None:
            raw_sender = _capped(clean, header.from_addr or "", ADDRESS_CHARS)
            name = _capped(clean, mailindex.display_name(header.from_value), NAME_CHARS)
            sender = (raw_sender or "(no address)") + (f" ({name})" if name else "")
            subject = _capped(clean, header.subject or "(no subject)", SUBJECT_CHARS)
            mailbox = _capped(clean, getattr(header, "mailbox", "") or "", WORD_CHARS)
        else:
            raw_sender = ""
            pid = _capped(clean, record.get("provider_id") or "?", ADDRESS_CHARS)
            sender = f"(not in index: {pid})"
            subject = "(message unavailable)"
            mailbox = ""

        verdict = record.get("verdict") if isinstance(record.get("verdict"), dict) else None
        ending = _capped(clean, record.get("ending") or "?", WORD_CHARS)
        cautioned = mailactor.is_cautioned(record)
        raw_effective = (
            mailverdicts.effective_disposition(record, closure=row.closure)
            if verdict is not None
            else ""
        )
        effective = str(raw_effective or "")
        disp_label = (
            _DISPOSITION_LABELS.get(effective, effective.replace("_", " ").capitalize())
            if effective
            else ""
        )
        kind = _capped(clean, verdict.get("kind") or "?", KIND_CHARS) if verdict else ""
        meaning = _capped(clean, verdict.get("meaning") or "", MEANING_CHARS) if verdict else ""
        wanted = _capped(clean, verdict.get("wanted") or "", WORD_CHARS) if verdict else ""
        deadline = _capped(clean, verdict.get("deadline") or "", WORD_CHARS) if verdict else ""
        why = _capped(clean, record.get("why") or "", WHY_CHARS) if verdict is None else ""
        open_info = open_by_anchor.get(digest)
        correction = corrections.get(digest, "")
        has_valid_sender = bool(raw_sender and "@" in raw_sender)

        out.append({
            "digest": digest,
            "when": _when(row.sort_at),
            "sender": sender,
            "raw_sender": raw_sender,
            "subject": subject,
            "mailbox": mailbox,
            "kind": kind,
            "meaning": meaning,
            "ending": ending,
            "why": why,
            "wanted": wanted,
            "deadline": "" if deadline == "none" else deadline,
            "disposition": effective,
            "disposition_label": disp_label,
            "cautioned": cautioned,
            "checks": gate_words(record, clean),
            "open_item": open_info is not None,
            "open_item_kind": open_info[1] if open_info is not None else "",
            "item_ref": digest[:12] if digest else "",
            "correction": correction,
            "can_done": bool(open_info is not None and not cautioned and digest),
            "can_mark_needed": bool(digest and correction != "needed_action"),
            "can_mark_junk": bool(digest and correction != "junk"),
            "can_hide_sender": bool(has_valid_sender and not cautioned),
        })
    return out
