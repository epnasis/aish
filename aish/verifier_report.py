"""`aish verifier`: what the verifier did, from the logs alone.

A pure scan over the session logs in the family of `aish usage` and
`aish explain` — no model call, no live state — reading the `evidence_check`
record each task end writes (docs/verifier.md, trace contract §3.29). It prints
RAW COUNTS and distributions, never a verdict: the owner wants to decide from
recorded facts which answers need the check, and a verdict here would be this
module deciding for him.

What it CANNOT say, and says so: whether an answer got better or worse. A claim
that is gone from the delivered answer may have been corrected, hedged in other
words, or dropped; one still present may have been verified with a tool or
simply ignored. The record holds what was observed and nothing more.

Owner signals are joined only where a recorded field joins them: his 👍/👎
(`rating`, keyed by the turn id of the user message that opened the task) and
a Retry (`retry`, carrying the discarded attempt's own `turn`).
"""

from __future__ import annotations

import datetime
import json
import statistics
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import verifier, verifier_cases

KIND = "evidence_check"


@dataclass
class Report:
    records: list[dict] = field(default_factory=list)
    files: int = 0
    unreadable: int = 0


def _record_day(record: dict) -> datetime.date | None:
    stamp = str(record.get("ts") or "")[:10]
    try:
        return datetime.date.fromisoformat(stamp)
    except ValueError:
        return None


def scan(root: Path | str | None = None, since: datetime.date | None = None) -> Report:
    """Every `evidence_check` record in the logs, with the owner's recorded
    rating and Retry joined to it. One unreadable file costs that file only."""
    from .explain import _records, state_dir

    directory = Path(root) if root is not None else state_dir()
    report = Report()
    if not directory.is_dir():
        return report
    floor = (
        datetime.datetime.combine(since, datetime.time()).timestamp() if since else None
    )
    for path in sorted(directory.glob("session-*.jsonl")):
        try:
            if floor is not None and path.stat().st_mtime < floor:
                continue  # nothing in a file last written before the window
            records = _records(path)
        except OSError:
            report.unreadable += 1
            continue
        report.files += 1
        report.records += _from_file(records, path.stem, since)
    return report


def _from_file(records: list[dict], chat: str, since: datetime.date | None) -> list[dict]:
    found: list[dict] = []
    ratings: dict[str, str] = {}
    opener: str | None = None
    for record in records:
        kind = record.get("kind")
        if kind == "task_start":
            opener = None
        elif kind == "message" and record.get("role") == "user" and opener is None:
            turn = record.get("turn")
            opener = turn if isinstance(turn, str) and turn else None
        elif kind == "rating":
            # The last record per turn counts: a later "none" withdraws it.
            ratings[str(record.get("turn") or "")] = str(record.get("rating") or "")
        elif kind == "trace":
            step = record.get("step")
            if not isinstance(step, dict):
                continue
            if step.get("kind") == KIND:
                day = _record_day(record)
                if since is not None and (day is None or day < since):
                    continue
                found.append({**step, "_chat": chat, "_opener": opener, "_day": str(day or "")})
            elif step.get("kind") == "retry":
                turn = step.get("turn")
                for earlier in reversed(found):
                    if turn is not None and earlier.get("turn") == turn:
                        earlier["_retried"] = True
                        break
    for item in found:
        rating = ratings.get(str(item.get("_opener") or ""), "")
        if rating in ("up", "down"):
            item["_rating"] = rating
    return found


# ---------------------------------------------------------------- figures


def _stats(values: list[int]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "median": None, "p90": None, "max": None}
    ordered = sorted(values)
    p90 = ordered[min(len(ordered) - 1, int(round(0.9 * (len(ordered) - 1))))]
    return {"n": len(ordered), "median": statistics.median(ordered), "p90": p90,
            "max": ordered[-1]}


def _band(value: int, bands) -> str:
    for low, high, name in bands:
        if value >= low and (high is None or value <= high):
            return name
    return "?"


def _usage(item: dict) -> tuple[int, int]:
    usage = (item.get("check") or {}).get("usage") or {}
    return int(usage.get("input") or 0), int(usage.get("output") or 0)


def figures(report: Report) -> dict[str, Any]:
    """The whole report as data — what `--json` prints and `render` reads."""
    items = report.records
    ran = [i for i in items if i.get("ran")]
    skipped = Counter(str(i.get("skip") or "?") for i in items if not i.get("ran"))
    sent = [i for i in ran if i.get("outcome") == verifier.OUTCOME_SENT_BACK]
    kept: Counter = Counter()
    dropped: Counter = Counter()
    for item in ran:
        check = item.get("check") or {}
        kept.update({str(k): int(v) for k, v in (check.get("kept") or {}).items()})
        dropped.update({str(k): int(v) for k, v in (check.get("dropped") or {}).items()})
    claims_gone = claims_present = claims_not_applicable = 0
    rework_tools: Counter = Counter()
    for item in sent:
        rework = item.get("rework") or {}
        for claim in rework.get("claims") or ():
            present = claim.get("present") if isinstance(claim, dict) else None
            if present is True:
                claims_present += 1
            elif present is False:
                claims_gone += 1
            else:
                # A finding about what the answer LEFT OUT has no claim to look
                # for (`present: null`) — neither gone nor still there.
                claims_not_applicable += 1
        rework_tools.update(str(t) for t in rework.get("tools") or ())

    # Per owner rule marked `judged: true`: how many checks were handed it, how
    # many of those kept a finding about it, and how many were sent back.
    by_rule: dict[str, dict[str, int]] = {}
    for item in ran:
        check = item.get("check") or {}
        kept_rules = check.get("kept_rules") or {}
        for name in check.get("judged_rules") or ():
            row = by_rule.setdefault(str(name), {"judged": 0, "flagged": 0, "sent_back": 0})
            row["judged"] += 1
            if int(kept_rules.get(name) or 0):
                row["flagged"] += 1
                if item.get("outcome") == verifier.OUTCOME_SENT_BACK:
                    row["sent_back"] += 1
        for name in check.get("rules_left_out") or ():
            row = by_rule.setdefault(str(name), {"judged": 0, "flagged": 0, "sent_back": 0})
            row["left_out"] = row.get("left_out", 0) + 1

    def shape_rows(key: str, bands) -> dict[str, dict[str, Any]]:
        rows: dict[str, dict[str, Any]] = {name: {} for _l, _h, name in bands}
        for _low, _high, name in bands:
            group = [i for i in items
                     if (i.get("shape") or {}).get(key) is not None
                     and _band(int((i.get("shape") or {})[key]), bands) == name]
            group_ran = [i for i in group if i.get("ran")]
            rows[name] = {
                "tasks": len(group),
                "ran": len(group_ran),
                "sent_back": sum(1 for i in group_ran
                                 if i.get("outcome") == verifier.OUTCOME_SENT_BACK),
                "findings_kept": sum(sum((i.get("check") or {}).get("kept", {}).values())
                                     for i in group_ran),
                "delay_ms": _stats([int(i["delay_ms"]) for i in group_ran
                                    if "delay_ms" in i and not i.get("superseded")]),
            }
        return rows

    signals: dict[str, dict[str, int]] = {}
    for item in items:
        bucket = signals.setdefault(
            str(item.get("outcome") or ("skipped:" + str(item.get("skip") or "?"))),
            {"up": 0, "down": 0, "retried": 0},
        )
        if item.get("_rating") in ("up", "down"):
            bucket[item["_rating"]] += 1
        if item.get("_retried"):
            bucket["retried"] += 1

    return {
        "files": report.files,
        "unreadable_files": report.unreadable,
        "tasks": len(items),
        "ran": len(ran),
        "skipped": dict(skipped.most_common()),
        "held_not_checked": sum(1 for i in items if i.get("held") and not i.get("ran")),
        "check_ms": _stats([int((i.get("check") or {}).get("ms") or 0) for i in ran]),
        # A superseded task's delay includes answering a changed question, so
        # it is counted apart rather than folded into the check's delay.
        "delay_ms": _stats([int(i["delay_ms"]) for i in ran
                            if "delay_ms" in i and not i.get("superseded")]),
        "superseded": sum(1 for i in ran if i.get("superseded")),
        "outcomes": dict(Counter(str(i.get("outcome") or "?") for i in ran).most_common()),
        "verdicts": dict(Counter(str((i.get("check") or {}).get("verdict") or "none")
                                 for i in ran).most_common()),
        "attempts_2": sum(1 for i in ran if int((i.get("check") or {}).get("attempts") or 0) > 1),
        "record_partial": sum(1 for i in ran if (i.get("check") or {}).get("cut")),
        "findings_kept": dict(kept.most_common()),
        "findings_dropped": dict(dropped.most_common()),
        "verifier_tokens": {
            "input": sum(_usage(i)[0] for i in ran),
            "output": sum(_usage(i)[1] for i in ran),
            "input_per_check": _stats([_usage(i)[0] for i in ran if _usage(i)[0]]),
        },
        "rework": {
            "tasks": len(sent),
            "answered": sum(1 for i in sent if (i.get("rework") or {}).get("answered")),
            "silent_note": sum(1 for i in sent if (i.get("rework") or {}).get("note")),
            "model_calls": sum(int((i.get("rework") or {}).get("model_calls") or 0)
                               for i in sent),
            "tokens": {
                "input": sum(int(((i.get("rework") or {}).get("usage") or {}).get("input") or 0)
                             for i in sent),
                "output": sum(int(((i.get("rework") or {}).get("usage") or {}).get("output")
                                  or 0) for i in sent),
            },
            "tool_calls": sum(int((i.get("rework") or {}).get("tool_calls") or 0) for i in sent),
            "tools": dict(rework_tools.most_common()),
            "claims_gone": claims_gone,
            "claims_present": claims_present,
            "claims_not_applicable": claims_not_applicable,
            "draft_chars": _stats([int((i.get("rework") or {}).get("draft_chars") or 0)
                                   for i in sent]),
            "delivered_chars": _stats([int((i.get("rework") or {}).get("delivered_chars") or 0)
                                       for i in sent]),
        },
        "by_rule": dict(sorted(by_rule.items())),
        "by_outside_reads": shape_rows("outside_reads", verifier.OUTSIDE_BANDS),
        "by_draft_chars": shape_rows("draft_chars", verifier.DRAFT_BANDS),
        "owner_signals": signals,
    }


def json_report(report: Report, since: datetime.date | None) -> dict[str, Any]:
    return {"since": str(since) if since else None, **figures(report)}


# ---------------------------------------------------------------- text


def _fmt_ms(stats: dict[str, Any]) -> str:
    if not stats["n"]:
        return "none recorded"
    return (f"median {stats['median'] / 1000:.1f} s · p90 {stats['p90'] / 1000:.1f} s · "
            f"max {stats['max'] / 1000:.1f} s  (n={stats['n']})")


def _counts(mapping: dict[str, int]) -> str:
    return ", ".join(f"{k} {v}" for k, v in mapping.items()) or "none"


def render(report: Report, since: datetime.date | None) -> str:
    data = figures(report)
    window = f"since {since}" if since else "all recorded"
    lines = [
        f"verifier — {window}: {data['tasks']} task end(s) recorded in {data['files']} chat log(s)",
    ]
    if data["unreadable_files"]:
        lines.append(f"  {data['unreadable_files']} log file(s) could not be read")
    if not data["tasks"]:
        lines.append("  no evidence_check records — nothing to report (absence is not a result)")
        return "\n".join(lines)
    rework = data["rework"]
    lines += [
        "",
        f"  checks run       {data['ran']}",
        f"  not run, by reason  {_counts(data['skipped'])}",
        f"  held but not checked  {data['held_not_checked']} (the answer did not stream, "
        "and no check ran)",
        "",
        f"  check duration   {_fmt_ms(data['check_ms'])}",
        f"  added delay      {_fmt_ms(data['delay_ms'])}  (draft complete → answer delivered, "
        f"rework included; {data['superseded']} superseded by his messages, not counted)",
        f"  outcomes         {_counts(data['outcomes'])}",
        f"  verdicts         {_counts(data['verdicts'])}",
        f"  findings kept    {_counts(data['findings_kept'])}",
        f"  findings dropped {_counts(data['findings_dropped'])}",
        f"  retried once     {data['attempts_2']}   partial record {data['record_partial']}",
        f"  verifier tokens  ↑{data['verifier_tokens']['input']} ↓"
        f"{data['verifier_tokens']['output']}",
        "",
        f"  sent back        {rework['tasks']}: model answered again in {rework['answered']}, "
        f"replied with no text in {rework['tasks'] - rework['answered']} "
        f"(note written {rework['silent_note']})",
        f"    rework         {rework['model_calls']} model call(s), ↑{rework['tokens']['input']} "
        f"↓{rework['tokens']['output']}, {rework['tool_calls']} tool call(s): "
        f"{_counts(rework['tools'])}",
        f"    flagged claims gone from the delivered answer {rework['claims_gone']}, "
        f"still present verbatim {rework['claims_present']}"
        + (f", no claim to look for {rework['claims_not_applicable']} (a rule broken by "
           "what the answer left out)" if rework["claims_not_applicable"] else ""),
        "",
    ]
    if data["by_rule"]:
        lines.append("  by your rules marked judged (checks handed the rule · kept a finding "
                     "about it · of those, sent back):")
        for name, row in data["by_rule"].items():
            left = f"  left out {row['left_out']}" if row.get("left_out") else ""
            lines.append(f"    {name:<28} judged {row['judged']:<5} flagged {row['flagged']:<5} "
                         f"sent back {row['sent_back']}{left}")
        lines.append("")
    lines += [
        "  by outside reads (web, browsing, mail) before the answer:",
    ]
    for name, row in data["by_outside_reads"].items():
        lines.append(f"    {name:<10} tasks {row['tasks']:<5} ran {row['ran']:<5} "
                     f"sent back {row['sent_back']:<5} findings {row['findings_kept']}")
    lines.append("  by answer length (characters):")
    for name, row in data["by_draft_chars"].items():
        lines.append(f"    {name:<10} tasks {row['tasks']:<5} ran {row['ran']:<5} "
                     f"sent back {row['sent_back']:<5} findings {row['findings_kept']}")
    lines.append("  owner signals recorded on these answers (👍 / 👎 / Retry):")
    for name, row in data["owner_signals"].items():
        if row["up"] or row["down"] or row["retried"]:
            lines.append(f"    {name:<28} up {row['up']}  down {row['down']}  "
                         f"retried {row['retried']}")
    lines += [
        "",
        "  What this cannot say: whether an answer got better. A flagged claim gone from",
        "  the delivered answer may have been corrected, reworded or dropped; one still",
        "  present may have been checked with a tool or ignored. Counts, not verdicts.",
    ]
    return "\n".join(lines)


USAGE = (
    "usage: aish verifier [--since YYYY-MM-DD] [--json]\n"
    "       aish verifier --cases [--since YYYY-MM-DD] [--json]\n"
    "       aish verifier --case <id> [--json]"
)


def _parse(args: list[str]) -> dict[str, Any] | None:
    """The flags, or None for anything this command does not take — an
    unknown or repeated flag is refused, never ignored."""
    parsed: dict[str, Any] = {"json": False, "cases": False, "case": None, "since": None}
    rest = list(args)
    while rest:
        flag = rest.pop(0)
        if flag == "--json" and not parsed["json"]:
            parsed["json"] = True
        elif flag == "--cases" and not parsed["cases"]:
            parsed["cases"] = True
        elif flag == "--case" and parsed["case"] is None and rest:
            parsed["case"] = rest.pop(0)
        elif flag == "--since" and parsed["since"] is None and rest:
            try:
                parsed["since"] = datetime.date.fromisoformat(rest.pop(0))
            except ValueError:
                return None
        else:
            return None
    if parsed["case"] is not None and (parsed["cases"] or parsed["since"] is not None):
        return None
    if parsed["case"] is not None and not parsed["case"]:
        return None
    return parsed


def main(args: list[str], clean: Callable[[str], str] = lambda text: text) -> int:
    """`clean` is the terminal sanitiser the CLI hands in for the text
    renders, which quote recorded text (an answer can carry a page's escape
    sequences). JSON for cases is ASCII-escaped instead: lossless for a later
    reader, and inert in a terminal."""
    parsed = _parse(args)
    if parsed is None:
        print(USAGE)
        return 2
    since = parsed["since"]
    if parsed["case"] is not None:
        result = verifier_cases.scan()
        try:
            case = verifier_cases.detail(result, parsed["case"])
        except OSError as exc:
            print(f"the log holding {parsed['case']!r} could not be read: {exc}")
            return 1
        if case is None:
            print(f"no checked answer with id {parsed['case']!r} "
                  f"({len(result.cases)} found in {result.files} chat log(s); "
                  "aish verifier --cases lists them)")
            return 1
        if parsed["json"]:
            print(json.dumps(case, indent=2, ensure_ascii=True))
        else:
            print(clean(verifier_cases.render_case(case)))
        return 0
    if parsed["cases"]:
        result = verifier_cases.scan(since=since)
        if parsed["json"]:
            print(json.dumps(verifier_cases.cases_json(result, since), indent=2,
                             ensure_ascii=True))
        else:
            print(clean(verifier_cases.render_cases(result, since)))
        return 0
    report = scan(since=since)
    if parsed["json"]:
        print(json.dumps(json_report(report, since), indent=2, ensure_ascii=False))
    else:
        print(render(report, since))
    return 0
