"""A census of approval cards: which gate asked, what, how often, and how fast.

A pure scan over the session logs: no model call, no live state, nothing
re-derived from the gates as they are TODAY. Same shape as `tooluse.scan` and
`vocab.scan` — a `scan_*` pass over recorded evidence, which
`docs/trace-contract.md` §7 sanctions.

The source is the `kind:"command"` record (`SessionLog.command`). Each one is
a decision some gate recorded; it is a CARD when the owner was asked — its
decision is `approved…` or `denied…` — and not a card when aish decided alone
(`auto…`), the denylist refused it (`blocked…`) or the owner typed it himself
(`user-direct`). Per gate (`asked_by`): cards, approved, denied, the median
time the card was on screen, how many cards repeated a question already asked
in the same chat, and the questions asked most.

What it CANNOT say: why a gate decided a card was needed — the record names
the gate, not its reasoning — and whether a card was necessary. `shown_ms` is
absent whenever the client did not report it, and absent is never counted as
0. A record with no `asked_by` predates the field; it is its own row and is
never attributed to a gate.
"""

from __future__ import annotations

import json
import statistics
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

#: The row for `command` records written before `asked_by` existed (#295 M3).
#: An absent value means *this log predates the field*, never *no gate asked*.
PREDATES_FIELD = "(no asked_by: predates the field)"

CARD, AUTO, BLOCKED, OWNER_TYPED = "card", "auto", "blocked", "owner-typed"

#: The shell gate's `preview` is the reason the card was drawn (the sandbox
#: note, `server.py`'s `card_record`), not the question; its question is the
#: command itself. Every other gate's `preview` is the sentence he was shown.
_QUESTION_IS_THE_COMMAND = "shell"

TOP_QUESTIONS = 3
_QUESTION_WIDTH = 72


def classify(decision: str) -> str:
    """Which of the four things a recorded decision is.

    The spellings are the writers' own: `auto` / `auto (<policy>)`,
    `user-direct`, `blocked: <reason>`, and every other value is the answer to
    a card (`approved`, `approved+trusted:<dir>`, `approved+session`,
    `approved (feedback: …)`, `denied`, `denied (feedback: …)`)."""
    if decision.startswith("auto"):
        return AUTO
    if decision.startswith("user-direct"):
        return OWNER_TYPED
    if decision.startswith("blocked"):
        return BLOCKED
    return CARD


@dataclass
class GateCounters:
    gate: str
    cards: int = 0
    approved: int = 0
    denied: int = 0
    #: A card whose answer is neither `approved…` nor `denied…`. No writer
    #: produces one today; counted so a new spelling shows up instead of
    #: vanishing from both columns.
    other: int = 0
    #: Records of this gate that drew no card, by the gate's own decision.
    auto: int = 0
    blocked: int = 0
    shown_ms: list[int] = field(default_factory=list)
    shown_absent: int = 0
    asked_again: int = 0
    questions: Counter[str] = field(default_factory=Counter)

    @property
    def approved_pct(self) -> float | None:
        return 100.0 * self.approved / self.cards if self.cards else None

    @property
    def median_shown_ms(self) -> float | None:
        return statistics.median(self.shown_ms) if self.shown_ms else None


@dataclass
class Report:
    gates: dict[str, GateCounters] = field(default_factory=dict)
    chats: int = 0
    chats_with_cards: int = 0
    owner_typed: int = 0
    logs_unreadable: int = 0
    lines_unparseable: int = 0

    @property
    def cards(self) -> int:
        return sum(g.cards for g in self.gates.values())


def question_of(record: dict, gate: str) -> str:
    """The exact question a card asked: what he was shown when it was recorded
    (`preview`), else the command string."""
    command = str(record.get("command") or "")
    if gate == _QUESTION_IS_THE_COMMAND:
        return command
    return str(record.get("preview") or "") or command


def program_of(command: str) -> str:
    """The leading program of a shell command: `cd x && git push` is `git`,
    `FOO=1 /usr/bin/make` is `make`."""
    if command.startswith("cd ") and "&&" in command:
        command = command.split("&&", 1)[1]
    for token in command.split():
        if token == "\\" or "=" in token.split("/", 1)[0]:
            continue  # a line continuation, or an environment assignment
        return token.rsplit("/", 1)[-1] or token
    return "(empty)"


def tally_chat(records: Iterable[dict], report: Report) -> None:
    """One chat's `command` records into `report`. Repeats are per chat: a
    (gate, question) is "asked again" from its second card in the same log."""
    seen: set[tuple[str, str]] = set()
    had_card = False
    for record in records:
        if record.get("kind") != "command":
            continue
        kind = classify(str(record.get("decision") or ""))
        if kind == OWNER_TYPED:
            report.owner_typed += 1
            continue
        gate = str(record.get("asked_by") or "") or PREDATES_FIELD
        counters = report.gates.setdefault(gate, GateCounters(gate=gate))
        if kind == AUTO:
            counters.auto += 1
            continue
        if kind == BLOCKED:
            counters.blocked += 1
            continue
        had_card = True
        _count_card(counters, record, gate, seen)
    report.chats += 1
    report.chats_with_cards += had_card


def _count_card(
    counters: GateCounters, record: dict, gate: str, seen: set[tuple[str, str]]
) -> None:
    decision = str(record.get("decision") or "")
    counters.cards += 1
    if decision.startswith("approved"):
        counters.approved += 1
    elif decision.startswith("denied"):
        counters.denied += 1
    else:
        counters.other += 1
    shown = record.get("shown_ms")
    if isinstance(shown, int) and not isinstance(shown, bool):
        counters.shown_ms.append(shown)
    else:
        counters.shown_absent += 1
    question = question_of(record, gate)
    if (gate, question) in seen:
        counters.asked_again += 1
    seen.add((gate, question))
    shown_as = program_of(question) if gate == _QUESTION_IS_THE_COMMAND else question
    counters.questions[shown_as] += 1


def read_log(path: Path) -> tuple[list[dict], int]:
    """Every parseable record of one log, and how many lines were not one.
    Raises OSError when the file cannot be read at all."""
    records: list[dict] = []
    torn = 0
    for line in path.read_text(errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            torn += 1
            continue
        if isinstance(record, dict):
            records.append(record)
        else:
            torn += 1
    return records, torn


def scan(root: Path | str | None = None, days: int | None = 30) -> Report:
    """Every chat log in the window. One unreadable file is counted and
    skipped; it never takes the report down with it."""
    from .paths import state_home
    from .usage import _within

    directory = Path(root) if root is not None else state_home()
    report = Report()
    if not directory.is_dir():
        return report
    for path in sorted(directory.glob("session-*.jsonl")):
        if days is not None and not _within(path.stem, days):
            continue
        try:
            records, torn = read_log(path)
        except OSError:
            report.logs_unreadable += 1
            continue
        report.lines_unparseable += torn
        tally_chat(records, report)
    return report


# ----------------------------------------------------------------- the report

BOLD, DIM, RESET = "\033[1m", "\033[2m", "\033[0m"

_CANNOT_KNOW = (
    "Counts are as RECORDED. The log names which gate asked, not why it decided"
    " a card was needed, and nothing here says whether a card was necessary."
    " shown_ms is absent when the client did not report it and is never counted"
    " as 0."
)


def _printable(text: str) -> str:
    """A recorded question goes to a terminal: nothing in it may act on one."""
    flat = "".join(c if c.isprintable() else " " for c in text)
    flat = " ".join(flat.split())
    if len(flat) > _QUESTION_WIDTH:
        flat = flat[: _QUESTION_WIDTH - 1] + "…"
    return flat


def _ranked(report: Report) -> list[GateCounters]:
    """Gates by card count; the predates-the-field row always last, apart."""
    gates = [g for name, g in report.gates.items() if name != PREDATES_FIELD]
    gates.sort(key=lambda g: (-g.cards, -g.auto, g.gate))
    if PREDATES_FIELD in report.gates:
        gates.append(report.gates[PREDATES_FIELD])
    return gates


def _number(value: float | None, suffix: str = "") -> str:
    return "—" if value is None else f"{value:,.0f}{suffix}"


def render(report: Report, days: int | None) -> str:
    window = "all recorded chats" if days is None else f"the last {days} days"
    lines = [f"{BOLD}approval cards{RESET}  {DIM}{window}{RESET}", ""]
    lines.append(
        f"  {report.cards} cards in {report.chats_with_cards} of {report.chats} chats;"
        f" {report.owner_typed} commands the owner typed himself (no gate)."
    )
    if report.logs_unreadable:
        lines.append(f"  {report.logs_unreadable} logs could not be read and are not counted.")
    if report.lines_unparseable:
        lines.append(
            f"  {report.lines_unparseable} log lines could not be parsed and were skipped."
        )
    lines.append("")
    if not report.gates:
        lines.append("  no chat in this window recorded a gate's decision.")
    else:
        width = max(20, *(len(name) for name in report.gates))
        lines.append(
            f"  {'gate':<{width}} {'cards':>6} {'appr':>6} {'denied':>7} {'appr%':>6}"
            f" {'med shown':>10} {'no shown':>9} {'again':>6} {'no card':>8} {'blocked':>8}"
        )
        for g in _ranked(report):
            median = g.median_shown_ms
            lines.append(
                f"  {g.gate:<{width}} {g.cards:>6} {g.approved:>6} {g.denied:>7}"
                f" {_number(g.approved_pct, '%'):>6}"
                f" {_number(median / 1000 if median is not None else None, 's'):>10}"
                f" {g.shown_absent:>9} {g.asked_again:>6} {g.auto:>8} {g.blocked:>8}"
            )
            if g.other:
                lines.append(f"  {DIM}    {g.other} answered neither approved nor denied{RESET}")
            for question, count in g.questions.most_common(TOP_QUESTIONS):
                lines.append(f"  {DIM}    {count:>4}× {_printable(question)}{RESET}")
        lines.append(
            f"{DIM}  med shown = median seconds the card was on screen, over cards that"
            f" recorded it; no shown = cards that did not. again = cards repeating a"
            f" question already carded in the same chat. no card = this gate decided"
            f" alone (auto).{RESET}"
        )
    lines += ["", f"{DIM}  {_CANNOT_KNOW}{RESET}"]
    return "\n".join(lines)


def _gate_json(g: GateCounters) -> dict:
    median = g.median_shown_ms
    return {
        "cards": g.cards,
        "approved": g.approved,
        "denied": g.denied,
        "other": g.other,
        **({"approved_pct": round(g.approved_pct, 1)} if g.approved_pct is not None else {}),
        # Absent, never 0, when no card recorded it.
        **({"median_shown_ms": median} if median is not None else {}),
        "shown_ms_recorded": len(g.shown_ms),
        "shown_ms_absent": g.shown_absent,
        "asked_again": g.asked_again,
        "no_card": g.auto,
        "blocked": g.blocked,
        "top_questions": [
            {"question": q, "cards": n} for q, n in g.questions.most_common(TOP_QUESTIONS)
        ],
    }


def json_report(report: Report, days: int | None) -> dict:
    return {
        "days": days,
        "chats": report.chats,
        "chats_with_cards": report.chats_with_cards,
        "cards": report.cards,
        "owner_typed": report.owner_typed,
        "logs_unreadable": report.logs_unreadable,
        "lines_unparseable": report.lines_unparseable,
        "gates": {
            g.gate: _gate_json(g) for g in _ranked(report) if g.gate != PREDATES_FIELD
        },
        # Its own key, so no consumer can mistake it for a gate.
        **(
            {"predates_asked_by": _gate_json(report.gates[PREDATES_FIELD])}
            if PREDATES_FIELD in report.gates else {}
        ),
        "cannot_know": _CANNOT_KNOW,
    }
