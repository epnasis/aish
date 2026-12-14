"""File read/write/edit primitives with unified diffs for the approval gate.

Pure functions: plan_* compute what would change (old, new, diff) without
touching disk; commit() performs the write. The agent shows the diff, gets
approval, then commits — so nothing is written unseen.
"""

import difflib
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .tools import truncate

READ_MAX_LINES = 2000


def resolve(path: str, cwd: str) -> Path:
    expanded = os.path.expanduser(path)
    p = Path(expanded)
    return p if p.is_absolute() else Path(cwd) / p


# Directories/files that commonly hold credentials. Reading these auto-approved
# would let an injected read_file exfiltrate secrets into context unseen, so
# they are routed through an explicit prompt instead.
_SENSITIVE_DIRS = frozenset({".ssh", ".aws", ".gnupg", ".kube", ".docker", "gcloud"})
_SENSITIVE_NAMES = frozenset(
    {
        "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".netrc", "credentials",
        ".pgpass", ".git-credentials", ".htpasswd", "secrets", ".npmrc",
    }
)
_SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".env")


def is_sensitive_path(path: str, cwd: str) -> bool:
    """True for paths that commonly hold secrets (SSH/AWS keys, .env, .pem …).
    Advisory: used to require a prompt before an auto-approved read_file
    touches them — never a hard block."""
    target = resolve(path, cwd)
    name = target.name.lower()
    if {p.lower() for p in target.parts} & _SENSITIVE_DIRS:
        return True
    if name in _SENSITIVE_NAMES or name.startswith(".env"):
        return True
    return name.endswith(_SENSITIVE_SUFFIXES)


def resolved(path: os.PathLike | str, cwd: os.PathLike | str | None = None) -> Path | None:
    """The real location `path` names — `~` expanded, a relative path anchored
    to `cwd`, `..` and every symlink defused — or None when it cannot be
    worked out.

    ONE resolver for the whole codebase (#309), because a containment check is
    only as good as the resolution under it: `approval.py`, `export.py`,
    `server.py`, `agent.py` and `term_image.py` each spelled this out for
    themselves, and the one that got it wrong (`approval._token_escape`, which
    short-circuited on relative tokens) let a symlink inside a session root
    point anywhere on the machine and still auto-approve (#178 P1-1).

    None rather than a raise, so every caller's fail-closed branch is the same
    branch. ValueError joins OSError because a path holding a NUL byte raises
    that instead, and a path aish cannot spell is a path aish must not trust.
    """
    try:
        return resolve(str(path), str(cwd) if cwd is not None else os.getcwd()).resolve()
    except (OSError, ValueError, RuntimeError):
        return None


_FIRMLINK = re.compile(r"(?i)^/System/Volumes/Data(?=/)")


def strip_firmlink(path: str) -> str:
    """Drop macOS's `/System/Volumes/Data` firmlink prefix (restrict-only)."""
    return _FIRMLINK.sub("", path)


def _casefold_under(root: Path | None, target: Path | None, *, strict: bool = False) -> bool:
    if root is None or target is None:
        return False
    r_parts = [p.casefold() for p in root.parts]
    t_parts = [p.casefold() for p in target.parts]
    if len(t_parts) < len(r_parts) or (strict and len(t_parts) == len(r_parts)):
        return False
    return t_parts[: len(r_parts)] == r_parts


def contains(
    root: os.PathLike | str,
    candidate: os.PathLike | str,
    cwd: os.PathLike | str | None = None,
    *,
    strict: bool = False,
) -> bool:
    """True when `candidate` lands inside `root`, both fully resolved (#309).

    THE containment test. Everything that asks "may this path be read / written
    / served / inlined?" asks it here, so the answer cannot differ by module.
    Five implementations is how you get four right ones and a wrong one, and
    the wrong one is never the one you are looking at.

    `strict=True` requires the candidate to be strictly BELOW the root — what
    the scratch workspace wants, where writing the directory itself is not the
    same permission as writing a file in it. That is a PARAMETER and not a
    second function for the same reason the size cap is a parameter of the one
    fetch (#308).

    Fail closed: anything that will not resolve is not contained. Symlinks are
    followed on BOTH sides, so a link inside the root pointing out of it is
    outside (that asymmetry was the bug) and a root reached through a symlink
    still matches the file under it (`/tmp` vs `/private/tmp` on macOS).
    """
    target = resolved(candidate, cwd)
    base = resolved(root, cwd)
    if target is None or base is None:
        return False
    if strict and target == base:
        return False
    return target.is_relative_to(base)


def contains_fence(
    root: os.PathLike | str,
    candidate: os.PathLike | str,
    cwd: os.PathLike | str | None = None,
    *,
    strict: bool = False,
) -> bool:
    """Restrict-only containment for protected-store fences (#470).

    Checks `contains` AND case-folded containment across both written and
    resolved paths (with macOS firmlink prefixes stripped). On case-insensitive
    APFS, `Path.resolve()` preserves caller case, so `contains()` alone misses
    case-varied spellings (`AUTOMATIONS/x.json`); checking written paths before
    symlinks also catches symlinks inside a fenced directory pointing out.
    """
    clean_root = strip_firmlink(os.fspath(root))
    clean_cand = strip_firmlink(os.fspath(candidate))
    if contains(clean_root, clean_cand, cwd, strict=strict):
        return True
    base_dir = os.getcwd() if cwd is None else os.fspath(cwd)
    try:
        written = Path(os.path.abspath(resolve(clean_cand, base_dir)))
    except (OSError, ValueError, RuntimeError):
        return False
    raw_root = Path(os.path.abspath(os.path.expanduser(clean_root)))
    res_root = resolved(clean_root)
    res_cand = resolved(clean_cand, cwd)
    return any(
        _casefold_under(r, t, strict=strict)
        for r in (raw_root, res_root)
        for t in (written, res_cand)
    )


def within_roots(
    roots,
    candidate: os.PathLike | str,
    cwd: os.PathLike | str | None = None,
    *,
    strict: bool = False,
) -> bool:
    """`contains` against a set of roots — inside ANY of them is inside.
    No roots means nothing is inside, which is the fail-closed reading."""
    return any(contains(root, candidate, cwd, strict=strict) for root in roots)


def is_outside_roots(path: str, cwd: str, roots) -> bool:
    """True when the resolved target (symlinks and .. defused) escapes every
    session root. Fail closed: unresolvable paths count as outside."""
    return not within_roots(roots, path, cwd)


# The files a `section=` read addresses by heading. Declared, not sniffed: an
# extension is the author saying what the file is, and content-sniffing would
# make the same call answer differently as a file is edited.
MARKDOWN_SUFFIXES = (".md", ".markdown")


def markdown_headings(lines: list[str]) -> list[tuple[int, int, str]]:
    """(1-based line, level, title) for every ATX heading — the file's own
    declared structure (#361 slice 6).

    Fenced code blocks are skipped: a `# comment` inside one is code quoting a
    heading, not the file declaring a section, and counting it would hand the
    model an index with phantom entries."""
    headings: list[tuple[int, int, str]] = []
    fence = ""
    for number, line in enumerate(lines, 1):
        stripped = line.lstrip()
        if fence:
            if stripped.startswith(fence):
                fence = ""
            continue
        if stripped.startswith(("```", "~~~")):
            fence = stripped[:3]
            continue
        if not line.startswith("#"):
            continue
        marks = len(line) - len(line.lstrip("#"))
        title = line[marks:].strip()
        if 1 <= marks <= 6 and title:
            headings.append((number, marks, title))
    return headings


def markdown_section(
    lines: list[str], asked: str
) -> "tuple[int, int] | list[tuple[int, int, str]]":
    """The (start, end) 1-based line range of the heading `asked` names — from
    its heading line to just before the next heading of the same or higher
    level — or the full heading index when it matches nothing or matches
    ambiguously: the miss ANSWER is the index the model needed.

    Matching mirrors `browse.find_section`: exact, then folded, then unique
    folded substring, never fuzzy."""
    from .browse import fold

    headings = markdown_headings(lines)
    hit = next((h for h in headings if h[2] == asked), None)
    if hit is None:
        wanted = fold(asked)
        exact = [h for h in headings if fold(h[2]) == wanted]
        if len(exact) == 1:
            hit = exact[0]
        elif not exact and wanted:
            loose = [h for h in headings if wanted in fold(h[2])]
            if len(loose) == 1:
                hit = loose[0]
    if hit is None:
        return headings
    start, level, _ = hit
    end = len(lines)
    for number, other_level, _title in headings:
        if number > start and other_level <= level:
            end = number - 1
            break
    return (start, end)


def read_file(
    path: str,
    cwd: str,
    offset: int = 1,
    limit: int = READ_MAX_LINES,
    section: str = "",
    text: str | None = None,
) -> str:
    """`text`, when given, is served in place of reading the file — the bytes
    a caller already read and checked, so nothing can change in between."""
    target = resolve(path, cwd)
    try:
        if text is None:
            text = target.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return f"ERROR: no such file: {target}"
    except IsADirectoryError:
        return f"ERROR: {target} is a directory"
    except OSError as exc:
        return f"ERROR: cannot read {target}: {exc}"

    lines = text.splitlines()
    if section:
        if target.suffix.lower() not in MARKDOWN_SUFFIXES:
            return (
                f"ERROR: section= addresses Markdown headings and {target.name} "
                "is not a Markdown file. Use offset/limit here — or read_pdf's "
                "own section= for a PDF."
            )
        found = markdown_section(lines, section)
        if isinstance(found, list):
            if not found:
                return (
                    f"ERROR: {target.name} declares no headings — read it with "
                    "offset/limit instead."
                )
            index = "\n".join(
                f"{'  ' * (level - 1)}{title!r} — line {number}"
                for number, level, title in found
            )
            return (
                f"no heading called {section!r} in {target.name} — its "
                f"headings:\n{index}"
            )
        start, end = found
        # Served through the same numbered window as any other read, with the
        # section's end as a second ceiling — so the line numbers, the limit
        # and the continuation offset all keep their ordinary meaning.
        offset = start
        limit = min(max(1, limit), end - start + 1)
    offset = max(1, offset)
    limit = max(1, min(limit, READ_MAX_LINES))
    if offset > len(lines) and lines:
        return f"ERROR: offset {offset} is past the end of the file ({len(lines)} lines)"
    window = lines[offset - 1 : offset - 1 + limit]
    numbered = "\n".join(f"{i:>5}  {line}" for i, line in enumerate(window, offset))
    remaining = len(lines) - (offset - 1 + len(window))
    if remaining > 0:
        numbered += (
            f"\n[... {remaining} more lines; call read_file again with "
            f"offset={offset + len(window)} to continue]"
        )
    return numbered or "(empty file)"


@dataclass
class WritePlan:
    target: Path
    display: str
    old: str
    new: str
    is_new: bool
    error: str | None = None
    # Free text shown ABOVE the diff at approval time. A rule's diff is YAML
    # the owner did not write; what he is agreeing to is the behaviour, so the
    # compiled meaning goes here and the diff stays available underneath.
    note: str = ""
    # Set when this write IS a rule. The card then stops calling itself a file
    # edit: the owner reported thinking aish had bypassed its own rule tools
    # and hand-written the file, because the card said "Create file" and showed
    # him YAML. The name and the verb are what he is actually deciding about.
    rule: str = ""
    rule_verb: str = ""
    # Set when approving this DELETES `target` (an automation, #459): every
    # card then says delete, never edit. `commit` refuses such a plan — the
    # one caller that deletes does it itself, so this is no general unlinker.
    remove: bool = False

    @property
    def diff(self) -> str:
        return make_diff(self.old, self.new, self.display)

    @property
    def added(self) -> int:
        lines = self.diff.splitlines()
        return sum(1 for ln in lines if ln.startswith("+") and ln[1:2] != "+")

    @property
    def removed(self) -> int:
        lines = self.diff.splitlines()
        return sum(1 for ln in lines if ln.startswith("-") and ln[1:2] != "-")


def make_diff(old: str, new: str, display: str) -> str:
    diff = difflib.unified_diff(
        old.splitlines(keepends=True),
        new.splitlines(keepends=True),
        fromfile=f"a/{display}",
        tofile=f"b/{display}",
        n=3,
    )
    text = "".join(diff)
    # difflib omits a trailing newline marker; keep the diff itself readable.
    return truncate(text, head=6000, tail=1000)


def plan_write(path: str, content: str, cwd: str) -> WritePlan:
    target = resolve(path, cwd)
    is_new = not target.exists()
    old = ""
    if not is_new:
        if target.is_dir():
            return WritePlan(target, path, "", "", False, error=f"{target} is a directory")
        try:
            old = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return WritePlan(target, path, "", "", False, error=f"cannot read {target}: {exc}")
    new = content if content.endswith("\n") or not content else content + "\n"
    return WritePlan(target, path, old, new, is_new)


_NUMBERED_LINE = re.compile(r"\s*\d+\s\s(.*)")


def _strip_read_numbers(s: str) -> str | None:
    """Undo read_file's ' NNN  ' prefixes, but only if EVERY line carries one —
    models routinely paste the numbered output back into old_str."""
    matches = [_NUMBERED_LINE.fullmatch(line) for line in s.splitlines()]
    if matches and all(matches):
        return "\n".join(m.group(1) for m in matches if m)
    return None


def _relaxed_match(text: str, old_str: str) -> str | None:
    """The file's own exact lines whose stripped content equals old_str's
    stripped lines — only when that occurs at exactly one place, so an edit
    with slightly-off indentation rescues instead of failing, never guesses."""
    wanted = [line.strip() for line in old_str.splitlines()]
    if not wanted:
        return None
    file_lines = text.splitlines()
    hits = [
        i
        for i in range(len(file_lines) - len(wanted) + 1)
        if all(file_lines[i + j].strip() == wanted[j] for j in range(len(wanted)))
    ]
    if len(hits) != 1:
        return None
    candidate = "\n".join(file_lines[hits[0] : hits[0] + len(wanted)])
    return candidate if text.count(candidate) == 1 else None


def plan_edit(path: str, old_str: str, new_str: str, cwd: str) -> WritePlan:
    target = resolve(path, cwd)
    if not target.exists():
        return WritePlan(
            target, path, "", "", True, error=f"no such file: {target} (use write_file)"
        )
    try:
        old = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return WritePlan(target, path, "", "", False, error=f"cannot read {target}: {exc}")

    if old.count(old_str) == 0:
        stripped = _strip_read_numbers(old_str)
        if stripped is not None and old.count(stripped) > 0:
            old_str = stripped
            new_str = _strip_read_numbers(new_str) or new_str
        else:
            relaxed = _relaxed_match(old, stripped if stripped is not None else old_str)
            if relaxed is not None:
                if stripped is not None:
                    new_str = _strip_read_numbers(new_str) or new_str
                old_str = relaxed

    count = old.count(old_str)
    if count == 0:
        return WritePlan(
            target, path, old, old, False,
            error=(
                "old_str not found in file. Copy the lines EXACTLY as they are "
                "in the file: do NOT include the 'NNN  ' line-number prefixes "
                "that read_file shows, and keep the original indentation — "
                "re-read the exact range first if unsure"
            ),
        )
    if count > 1:
        return WritePlan(
            target, path, old, old, False,
            error=f"old_str appears {count} times — add surrounding context so it is unique",
        )
    new = old.replace(old_str, new_str, 1)
    return WritePlan(target, path, old, new, False)


def commit(plan: WritePlan) -> str:
    if plan.error:
        return f"ERROR: {plan.error}"
    if plan.remove:
        return f"ERROR: {plan.target} is a deletion, which commit does not perform"
    try:
        plan.target.parent.mkdir(parents=True, exist_ok=True)
        plan.target.write_text(plan.new, encoding="utf-8")
    except OSError as exc:
        return f"ERROR: cannot write {plan.target}: {exc}"
    verb = "created" if plan.is_new else "updated"
    return f"{verb} {plan.target} (+{plan.added} -{plan.removed} lines)"
