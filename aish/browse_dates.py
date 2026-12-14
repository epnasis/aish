"""Date parsing, picker navigation, form summaries, snapshot diffs, and option matching.

Extracted from `browse.py` so calendar-walk logic, form-value notes,
additive `Delta` reporting, and strict option matching live in a focused module
while vocabulary declarations (`_MONTH_STEMS`, `_FORWARD`, `_BACKWARD`) stay
pinned in `browse.py`.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from . import vocab

if TYPE_CHECKING:
    from .browse import Control, Snapshot

Months = tuple[tuple[str, ...], ...] | None

STEM_MIN = 3
STEM_MAX = 12


def month_stems(names: list[str]) -> Months:
    """Twelve month names in one language -> shortest distinct prefix stems."""
    folded = [fold(one) for one in names]
    if len(folded) != 12 or not all(folded):
        return None
    for length in range(STEM_MIN, STEM_MAX + 1):
        cut = [one[:length] for one in folded]
        if len(set(cut)) == 12:
            return tuple((one,) for one in cut)
    return None


def month_table(said: dict) -> Months:
    """Every language the page offered, merged into one stem table."""
    if not isinstance(said, dict):
        return None
    merged: list[set[str]] = [set() for _ in range(12)]
    for names in said.values():
        stems = month_stems(list(names or []))
        if stems is None:
            continue
        for number, one in enumerate(stems):
            merged[number].update(one)
    if not any(merged):
        return None
    return tuple(tuple(sorted(one)) for one in merged)


def _month_by(text: str, table: tuple[tuple[str, ...], ...]) -> int | None:
    words = fold(text).replace(",", " ").split()
    for number, stems in enumerate(table, start=1):
        if any(word.startswith(stem) for word in words for stem in stems if stem):
            return number
    return None


def month_of(text: str, months: Months = None) -> int | None:
    """Which month this text names using Polish/English stems and optional page stems."""
    from . import browse as _browse

    mine = _month_by(text, _browse._MONTH_STEMS)
    if months is None:
        return mine
    theirs = _month_by(text, months)
    if mine and theirs and mine != theirs:
        return None
    return mine or theirs


@dataclass(frozen=True)
class Day:
    day: int
    month: int | None = None
    year: int | None = None

    def matches(self, other: Day) -> bool:
        """Same day, and same everything BOTH of us know."""
        if self.day != other.day:
            return False
        if self.month and other.month and self.month != other.month:
            return False
        return not (self.year and other.year and self.year != other.year)

    def complete(self) -> bool:
        return bool(self.month and self.year)


_ISO = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_DMY = re.compile(r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\b")
_YEAR = re.compile(r"\b(20\d{2})\b")
_DAY = re.compile(r"\b(\d{1,2})\b")


def read_date(text: str, months: Months = None) -> Day | None:
    """Read a full or partial date from page/model text without guessing missing fields."""
    text = (text or "").strip()
    if not text:
        return None
    iso = _ISO.search(text)
    if iso:
        return Day(int(iso.group(3)), int(iso.group(2)), int(iso.group(1)))
    named = month_of(text, months)
    if named:
        day = _DAY.search(text)
        year = _YEAR.search(text)
        if day:
            return Day(int(day.group(1)), named, int(year.group(1)) if year else None)
        return None
    dmy = _DMY.search(text)
    if dmy:
        said_year = dmy.group(3) or ""
        if len(said_year) == 2:
            said_year = f"20{said_year}"
        return Day(
            int(dmy.group(1)), int(dmy.group(2)), int(said_year) if said_year else None
        )
    bare = _DAY.fullmatch(text)
    if bare:
        return Day(int(bare.group(1)))
    return None


def months_on_show(
    cells: list[Cell], heading: str = "", months: Months = None
) -> list[tuple[int, int]]:
    """Sorted (year, month) pairs currently visible in the date picker."""
    seen = set()
    for cell in cells:
        found = cell.day(heading, months)
        if found and found.month and found.year:
            seen.add((found.year, found.month))
    if seen:
        return sorted(seen)
    month, year = read_month(heading, months)
    if month and year:
        return [(year, month)]
    return []


def read_month(text: str, months: Months = None) -> tuple[int | None, int | None]:
    """Month and year named by a picker heading."""
    text = (text or "").strip()
    if not text:
        return (None, None)
    year = _YEAR.search(text)
    month = month_of(text, months)
    if month is None:
        numeric = re.search(r"\b(20\d{2})[-/.](\d{1,2})\b", text)
        if numeric:
            return (int(numeric.group(2)), int(numeric.group(1)))
    return (month, int(year.group(1)) if year else None)


@dataclass
class Cell:
    """One day in an open picker, as the page describes it."""

    tag: int
    text: str = ""
    label: str = ""
    stamp: str = ""
    disabled: bool = False
    onscreen: bool = False

    def day(self, heading: str = "", months: Months = None) -> Day | None:
        for said in (self.stamp, self.label, self.text):
            found = read_date(said, months)
            if found is None:
                continue
            if found.complete() or not heading:
                return found
            month, year = read_month(heading, months)
            return Day(found.day, found.month or month, found.year or year)
        return None


@dataclass
class Pick:
    """Which cell to press, or why none may be."""

    tag: int | None = None
    label: str = ""
    problem: str = ""


def pick_day(cells: list[Cell], wanted: Day, heading: str = "", months: Months = None) -> Pick:
    """Select the cell matching `wanted`, refusing ambiguous mute pickers."""
    if not cells:
        return Pick(problem="no day cells were found in the picker that opened")
    hits = []
    vague = 0
    dated = 0
    for cell in cells:
        found = cell.day(heading, months)
        if found is None:
            continue
        if not found.month:
            vague += 1
            continue
        dated += 1
        if found.matches(wanted):
            hits.append(cell)
    if not hits and vague and not dated:
        return Pick(
            problem=(
                f"this picker's days say only their number ({vague} of them) and "
                "nothing says which month is shown, so pressing one would be a "
                "guess. Open the month you want and press the day yourself"
            )
        )
    if not hits:
        return Pick(problem="that date is not in the month this picker is showing")
    if len(hits) > 1:
        hits = [c for c in hits if c.onscreen][:1] or hits[:1]
    chosen = hits[0]
    if chosen.disabled:
        return Pick(
            problem=f"{chosen.label or chosen.text!r} cannot be chosen on this page"
        )
    return Pick(tag=chosen.tag, label=chosen.label or chosen.text)


MONTH_HOPS = 14


def month_step(name: str, *, forward: bool) -> bool:
    """True when `name` matches one of the picker's declared month-step labels."""
    from . import browse as _browse

    folded = fold(name)
    words = _browse._FORWARD if forward else _browse._BACKWARD
    exact = any(fold(word) == folded for word in words)
    vocab.note("browse._FORWARD" if forward else "browse._BACKWARD", matched=exact)
    if exact:
        return True
    phrases = ("next month", "nastepny miesiac") if forward else (
        "previous month", "poprzedni miesiac"
    )
    return any(folded.startswith(fold(phrase)) for phrase in phrases)


def month_arrow(name: str, months: Months = None) -> tuple[int, int] | None:
    """(year, month) an arrow goes to when its full label is a month and year."""
    from . import browse as _browse

    words = fold(name).split()
    if len(words) != 2:
        return None
    month = month_of(name, months)
    year = _YEAR.search(name)
    if month is None or year is None:
        return None
    stems = tuple(_browse._MONTH_STEMS[month - 1]) + tuple(
        months[month - 1] if months else ()
    )
    named = [word for word in words if word.startswith(stems)]
    yearly = [word for word in words if word == year.group(1)]
    if len(named) != 1 or len(yearly) != 1:
        return None
    return (int(year.group(1)), month)


def choose_arrow(
    nav: list[dict], on_show: list[tuple[int, int]], *, forward: bool,
    months: Months = None,
) -> dict | None:
    """Choose the picker navigation control moving in `forward` direction."""
    for one in nav:
        if month_step(str(one.get("name") or ""), forward=forward):
            return one
    if not on_show:
        return None
    edge = on_show[-1] if forward else on_show[0]
    beyond = []
    for one in nav:
        goes = month_arrow(str(one.get("name") or ""), months)
        if goes is None:
            continue
        if (goes > edge) if forward else (goes < edge):
            beyond.append((goes, one))
    if not beyond:
        return None
    beyond.sort(key=lambda pair: pair[0], reverse=not forward)
    return beyond[0][1]


FORM_FIELDS_MAX = 12
FORM_VALUE_CHARS = 48

HELD = "currently: "
NOT_TYPED = "(not typed by aish)"


def form_values(controls: list[Control], target: Control) -> list[tuple[str, str]]:
    """Field (name, value) pairs held in the same form as `target`."""
    from . import browse as _browse

    if not target.form:
        return []
    held: list[tuple[str, str]] = []
    for control in controls:
        if control.form != target.form or control is target:
            continue
        if control.kind == _browse.PASSWORD:
            held.append((control.name or control.address, NOT_TYPED))
        elif control.kind == _browse.FIELD:
            said = control.detail[len(HELD):] if control.detail.startswith(HELD) else ""
            held.append((control.name or control.address, said or "(empty)"))
        elif control.kind == _browse.CHECK:
            held.append((control.name or control.address, control.detail or "unchecked"))
        elif control.kind == _browse.CHOICE and "selected: " in control.detail:
            held.append(
                (control.name or control.address,
                 control.detail.split("selected: ", 1)[1].strip("'"))
            )
    return held


def form_note(
    held: list[tuple[str, str]], header: str = "this form currently holds:"
) -> str:
    """Format held form values for a submit card with bounded masking."""
    from . import browse as _browse

    if not held:
        return ""
    lines = []
    for name, value in held[:FORM_FIELDS_MAX]:
        value = _browse.masked(value)
        shown = value if len(value) <= FORM_VALUE_CHARS else (
            f"{value[:FORM_VALUE_CHARS]}… (+{len(value) - FORM_VALUE_CHARS})"
        )
        lines.append(f"  {name}: {shown}")
    left = len(held) - FORM_FIELDS_MAX
    if left > 0:
        lines.append(f"  and {left} more field(s)")
    return header + "\n" + "\n".join(lines)


DELTA_MAX_CHARS = 1500
DELTA_CONTROLS_MAX = 40
DELTA_CONTEXT_LINES = 1


@dataclass
class Delta:
    """Additive diff of what appeared or changed state between snapshots (#361)."""

    added: list[Control] = field(default_factory=list)
    removed: list[Control] = field(default_factory=list)
    changed: list[tuple[Control, Control]] = field(default_factory=list)
    text: list[str] = field(default_factory=list)
    more_text: int = 0
    removed_text: int = 0
    reach_grew: int = 0

    def empty(self) -> bool:
        return not (
            self.added
            or self.removed
            or self.changed
            or self.text
            or self.removed_text
            or self.reach_grew
        )

    def render(self) -> str:
        from . import browse as _browse

        if self.empty():
            return "nothing on the page changed"
        parts = []
        if self.text:
            body = "\n".join(self.text)
            if self.more_text:
                body += (
                    f"\n[{self.more_text} more new line(s) not shown — "
                    'use action="read" to see the whole page]'
                )
            parts.append("page text:\n" + body)
        added = self.added
        options = [c for c in added if c.option]
        summary = ""
        if len(options) > _browse.CHOICE_INLINE_MAX:
            added = [c for c in added if not c.option]
            sample = ", ".join(repr(c.name) for c in options[:3])
            summary = (
                f"[a list of {len(options)} options appeared, e.g. {sample} — "
                'press the one you want by name with browse_act(target="…"); '
                'action="read" shows the full list]'
            )
        control_lines = [f"+ {c.line()}" for c in added] + [
            f"~ {new.line()}" for _, new in self.changed
        ]
        if summary:
            control_lines.insert(0, summary)
        if control_lines:
            shown = control_lines[:DELTA_CONTROLS_MAX]
            left = len(control_lines) - len(shown)
            if left > 0:
                shown.append(
                    f"[{left} more new/changed control(s) not shown — "
                    'use action="read" to see the whole page]'
                )
            parts.append("controls:\n" + "\n".join(shown))
        if not parts:
            if self.reach_grew > 0:
                return (
                    f"{self.reach_grew} control(s) appeared but are out of "
                    'reach (off-screen, in an overlay, or past the list cap). '
                    'Use action="read" to see the whole page.'
                )
            return "nothing new appeared on the page"
        return "\n".join(parts)


def diff_snapshots(before: Snapshot, after: Snapshot) -> Delta:
    """Compute additive delta between two Snapshots."""
    delta = Delta()
    was = {c.address: c for c in before.controls}
    now = {c.address: c for c in after.controls}
    delta.added = [c for a, c in now.items() if a not in was]
    delta.removed = [c for a, c in was.items() if a not in now]
    delta.changed = [
        (was[a], c)
        for a, c in now.items()
        if a in was and _control_state(was[a]) != _control_state(c)
    ]
    delta.text, delta.more_text, delta.removed_text = _text_delta(
        before.text, after.text
    )
    before_reach = before.hidden + before.unreachable
    after_reach = after.hidden + after.unreachable
    delta.reach_grew = max(0, after_reach - before_reach)
    return delta


def _control_state(control: Control) -> tuple:
    return (control.kind, control.detail, control.disabled, control.mutating)


_HUNK_START_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def _text_delta(before: str, after: str) -> tuple[list[str], int, int]:
    """New text lines with context, dropped count past cap, and vanished-line count."""
    from . import browse as _browse

    lines: list[str] = []
    spent = 0
    dropped = 0
    vanished = 0
    hunk: list[str] = []

    def flush() -> None:
        nonlocal spent, dropped
        if not any(line.startswith("+") for line in hunk):
            return
        for line in ["…"] + [line for line in hunk if not line.startswith("-")]:
            if spent + len(line) > DELTA_MAX_CHARS:
                dropped += int(line.startswith("+"))
                continue
            spent += len(line) + 1
            lines.append(line)

    after_lines = (after or "").splitlines()
    at = 0
    for line in difflib.unified_diff(
        [_browse._plain_of(one) for one in (before or "").splitlines()],
        [_browse._plain_of(one) for one in after_lines],
        n=DELTA_CONTEXT_LINES,
        lineterm="",
    ):
        if line.startswith(("---", "+++")):
            continue
        if line.startswith("@@"):
            flush()
            hunk = []
            header = _HUNK_START_RE.match(line)
            at = int(header.group(1)) - 1 if header else 0
            continue
        if line.startswith("-"):
            vanished += 1
            hunk.append(line)
            continue
        hunk.append(line[0] + after_lines[at])
        at += 1
    flush()
    while lines and lines[-1] == "…":
        lines.pop()
    return lines, dropped, vanished


CANDIDATES_SHOWN = 12


def fold(text: str) -> str:
    """Case, whitespace and Polish/diacritic folding for label matching."""
    text = unicodedata.normalize("NFKD", (text or "").strip().casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(text.replace("ł", "l").split())


@dataclass
class Choice:
    """What `choose` should do: pick one, or explain instead of guessing."""

    value: str = ""
    label: str = ""
    problem: str = ""


def match_option(
    options: list[tuple[str, str]], asked: str, *, strict: bool = False
) -> Choice:
    """Resolve an option via exact -> folded -> value -> optional substring ladder."""
    if not options:
        return Choice(problem="this control has no options to choose from")
    if not asked:
        return Choice(problem="say which option to choose")
    wanted = fold(asked)
    rungs = [
        [(lab, val) for lab, val in options if lab == asked],
        [(lab, val) for lab, val in options if fold(lab) == wanted],
        [(lab, val) for lab, val in options if val == asked],
    ]
    if not strict:
        rungs.append(
            [(lab, val) for lab, val in options if wanted and wanted in fold(lab)]
        )
    for hits in rungs:
        if len(hits) == 1:
            return Choice(value=hits[0][1], label=hits[0][0])
        if len(hits) > 1:
            return Choice(
                problem=f"{asked!r} matches {len(hits)} options — "
                f"{_candidates(hits)}. Say which one."
            )
    return Choice(
        problem=f"no option matches {asked!r}. This control offers: "
        f"{_candidates(options)}."
    )


def _candidates(options: list[tuple[str, str]]) -> str:
    shown = ", ".join(repr(lab) for lab, _ in options[:CANDIDATES_SHOWN])
    left = len(options) - CANDIDATES_SHOWN
    return shown if left <= 0 else f"{shown}, and {left} more"


_LOADING = re.compile(
    r"^\s*(wczytywanie|ładowanie|ladowanie|loading|proszę czekać|prosze czekac|"
    r"please wait|one moment)\b",
    re.I | re.M,
)

LOADING_LOOK_CHARS = 400


def still_loading(text: str) -> bool:
    """True when the top of `text` looks like an active loading placeholder."""
    return bool(_LOADING.search((text or "")[:LOADING_LOOK_CHARS]))
