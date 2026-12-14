"""Workspace paths, chat scratch/run-dir lifecycles, and shell path pattern checks.

Extracted from `agent.py` so workspace boundary helpers can be read, reasoned
about, and tested independently of the conversation loop.
"""

from __future__ import annotations

import fnmatch
import itertools
import os
import re
import shutil
import tempfile
import unicodedata
from collections.abc import Callable
from pathlib import Path

from . import entities, files, provenance

# Path-shape matchers shared across store/fence checks (not user-facing vocab).
_PATHISH = re.compile(r"[^\s;|&<>()\"'`]+")
_SUBSTITUTION = re.compile(
    r"\$\{[^}]*\}"
    r"|\$\([^)]*\)"
    r"|`[^`]*`"
    r"|\$[A-Za-z_][A-Za-z0-9_]*"
    r"|~[A-Za-z0-9_.-]+"
    r"|\{[^{}]*\}"
)
_GLOB_CHARS = "*?["
_REDIRECT = re.compile(r">")
_CD_TARGET = re.compile(r"(?<![A-Za-z0-9_])cd\s+([^\s;|&<>]+)")
_FILE_URL = re.compile(r"(?i)file://")
_DASH_C_TARGET = re.compile(r"(?<!\S)-C\s*([^\s;|&<>]+)")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_TILDE_SLASH = re.compile(r"(?<![A-Za-z0-9_~])~(?=/)")

_AT_MENTION_RE = re.compile(r"(?<![\w@])@([^\s@]+)")
_AT_MENTION_TRAILING = ".,;:!?)]}'\""
AT_MENTION_NOTE = (
    "THE USER'S MESSAGE MENTIONS FILES WITH @ (paths relative to the project "
    "directory): {items}. When a file's contents matter to the task, read it with "
    "read_file before answering."
)


def _is_dynamic(text: str) -> bool:
    """Would the shell change this text before anything sees it as a path?"""
    return bool(_SUBSTITUTION.search(text)) or any(c in text for c in _GLOB_CHARS)


def _as_pattern(token: str) -> str:
    """`token` as an fnmatch pattern over what the shell COULD expand it to."""
    pattern = _SUBSTITUTION.sub("*", token)
    return os.path.normpath(pattern) if pattern else pattern


def _has_a_literal(segment: str) -> bool:
    """Does this path segment name anything at all?"""
    return any(c not in _GLOB_CHARS for c in segment)


def _writes(command: str, write_verbs: frozenset[str] | None = None) -> bool:
    """Could this command put bytes somewhere?"""
    if _REDIRECT.search(command):
        return True
    if write_verbs is None:
        from . import agent as agent_module

        write_verbs = agent_module._WRITE_VERBS
    words = re.findall(r"[A-Za-z0-9_./-]+", command)
    return any(w.rsplit("/", 1)[-1] in write_verbs for w in words)


def _entity_source(name: str, args: dict, cwd: str) -> str | None:
    """The `source` of a local-file tool when it lands in the entity tree."""
    if name not in ("show_image", "read_pdf", "read_media"):
        return None
    source = str(args.get("source", "") or "")
    if not source or source.lower().startswith(("http://", "https://")):
        return None
    return source if entities.in_entity_tree(source, cwd) else None


def _shell_spelling_collapsed(command: str) -> str:
    """Collapse quotes, backslash escapes, and the macOS firmlink prefix."""
    collapsed = re.sub(r"\\(.)", r"\1", command)
    collapsed = collapsed.replace("'", "").replace('"', "")
    return re.sub(r"(?i)(?<![^\s=:])/System/Volumes/Data(?=/)", "", collapsed)


def _cd_bases(command: str, cwd: str) -> list[str]:
    """Every directory a relative path in this command might be relative to."""
    bases = [cwd]
    for target in _CD_TARGET.findall(command):
        target = target.strip("\"'")
        if not target:
            continue
        bases.append(target if os.path.isabs(target) else os.path.join(cwd, target))
    return bases


def _could_expand_into(pattern: str, store: Path, bases: list[str], loose: bool) -> bool:
    """Could the shell expand `pattern` to a path inside `store`?"""
    if not any(_has_a_literal(part) for part in pattern.split(os.sep)):
        return False
    try:
        target = str(store.resolve())
    except OSError:
        target = str(store)
    forms = [pattern]
    if not os.path.isabs(pattern):
        forms += [os.path.normpath(os.path.join(base, pattern)) for base in bases]
    for form in forms:
        segments = form.split(os.sep)
        literal_seen = False
        for cut in range(1, len(segments) + 1):
            here = segments[cut - 1]
            literal_seen = literal_seen or _has_a_literal(here)
            if not _has_a_literal(here) and not (loose and literal_seen):
                continue
            prefix = os.sep.join(segments[:cut])
            if prefix and fnmatch.fnmatchcase(target.lower(), prefix.lower()):
                return True
    return False


def _after_assignment(text: str) -> str:
    """`DIR=/a/b` -> `/a/b`."""
    return _ASSIGNMENT.sub("", text)


def _expand_home(text: str) -> str:
    """Expand `~/` and `$HOME` / `${HOME}` only."""
    home = str(Path.home())
    text = _TILDE_SLASH.sub(home, text)
    return text.replace("${HOME}", home).replace("$HOME", home)


def _comparable(path: os.PathLike | str) -> str:
    """A path as the case-insensitive disk sees it, lowered."""
    try:
        return str(Path(path).resolve()).lower()
    except OSError:
        return os.path.normpath(str(path)).lower()


def _same_path(a: os.PathLike | str, b: os.PathLike | str) -> bool:
    return _comparable(a) == _comparable(b)


def _same_or_under(path: os.PathLike | str, root: os.PathLike | str) -> bool:
    here, top = _comparable(path), _comparable(root)
    return here == top or here.startswith(top.rstrip(os.sep) + os.sep)


def _containers_of(stores: list[Path], top: Path) -> list[Path]:
    """Ancestor directories containing any store under `top`, deepest first."""
    found: list[Path] = []
    for store in stores:
        if not _same_or_under(store, top) or _same_path(store, top):
            continue
        parent = store.parent
        while True:
            if not any(_same_path(parent, seen) for seen in found):
                found.append(parent)
            if _same_path(parent, top) or parent == parent.parent:
                break
            parent = parent.parent
    found.sort(key=lambda p: -len(_comparable(p)))
    return found


def _display_path(path: Path) -> str:
    """Abbreviate $HOME to ~ for human-facing path messages."""
    try:
        return "~/" + str(path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def mentioned_files(task: str, cwd: str) -> list[tuple[str, str]]:
    """`(as written, absolute path)` for each `@<path>` naming a file inside `cwd`."""
    root = Path(cwd).resolve()
    found: dict[str, str] = {}
    for raw in _AT_MENTION_RE.findall(task or ""):
        for written in dict.fromkeys((raw, raw.rstrip(_AT_MENTION_TRAILING))):
            try:
                path = (root / written).resolve()
                if path.is_file() and files.contains(root, path):
                    found.setdefault(written, str(path))
                    break
            except (OSError, ValueError):
                continue
    return list(found.items())


def at_mention_note(task: str, cwd: str) -> str:
    """Build reminder note for @mentioned workspace files, or empty string."""
    items = mentioned_files(task, cwd)
    if not items:
        return ""
    return AT_MENTION_NOTE.format(
        items=provenance.disarm_markers(
            "; ".join(f"@{written} = {path}" for written, path in items)
        )
    )


def _report_path(scratch_dir: Path, title: str, data: bytes) -> Path:
    """Unique PDF report path inside `scratch_dir/reports`."""
    stem = re.sub(r"[^\w]+", "-", unicodedata.normalize("NFC", title)).strip("-_")[:60]
    stem = stem.strip("-_") or "report"
    folder = scratch_dir / "reports"
    for n in itertools.count(1):
        path = folder / (f"{stem}.pdf" if n == 1 else f"{stem}-{n}.pdf")
        try:
            if not path.exists() or path.read_bytes() == data:
                return path
        except OSError:
            continue
    raise AssertionError("unreachable")


def _remove_scratch(path: Path) -> None:
    """Delete a scratch workspace, ignoring errors."""
    shutil.rmtree(path, ignore_errors=True)


def chat_scratch_dir(state_dir: os.PathLike | str, session_path: os.PathLike | str) -> Path:
    """Directory holding one chat's scratch workspace."""
    return Path(state_dir) / "scratch" / Path(session_path).stem


def _open_scratch(
    state_dir: os.PathLike | str | None, current_session: Callable[[], Path] | None
) -> tuple[Path, bool]:
    """Return `(workspace, ephemeral)` for a chat session."""
    if state_dir is not None and current_session is not None:
        try:
            target = chat_scratch_dir(state_dir, current_session())
            target.mkdir(parents=True, exist_ok=True)
            return target.resolve(), False
        except OSError:
            pass
    return Path(tempfile.mkdtemp(prefix="aish-scratch-")).resolve(), True


def remove_chat_scratch(state_dir: os.PathLike | str, session_path: os.PathLike | str) -> None:
    """Collect one chat's scratch workspace."""
    _remove_scratch(chat_scratch_dir(state_dir, session_path))


def prune_chat_scratch(state_dir: os.PathLike | str) -> list[Path]:
    """Delete orphan chat scratch workspaces whose session log is gone."""
    return _prune_orphans(state_dir, Path(state_dir) / "scratch")


def chat_skill_runs_dir(state_dir: os.PathLike | str, session_path: os.PathLike | str) -> Path:
    """Directory holding one chat's third-party skill runs."""
    return Path(state_dir) / "skill-runs" / Path(session_path).stem


def remove_chat_skill_runs(
    state_dir: os.PathLike | str, session_path: os.PathLike | str
) -> None:
    """Destroy one chat's skill runs with the chat."""
    _remove_scratch(chat_skill_runs_dir(state_dir, session_path))


def prune_chat_skill_runs(state_dir: os.PathLike | str) -> list[Path]:
    """Delete orphan skill-runs folders whose session log is gone."""
    return _prune_orphans(state_dir, Path(state_dir) / "skill-runs")


def chat_subagent_runs_dir(
    state_dir: os.PathLike | str, session_path: os.PathLike | str
) -> Path:
    """Directory holding one chat's subagent runs."""
    return Path(state_dir) / "subagent-runs" / Path(session_path).stem


def remove_chat_subagent_runs(
    state_dir: os.PathLike | str, session_path: os.PathLike | str
) -> None:
    """Destroy one chat's subagent runs with the chat."""
    _remove_scratch(chat_subagent_runs_dir(state_dir, session_path))


def prune_chat_subagent_runs(state_dir: os.PathLike | str) -> list[Path]:
    """Delete orphan subagent-runs folders whose session log is gone."""
    return _prune_orphans(state_dir, Path(state_dir) / "subagent-runs")


def chat_workspaces_dir(state_dir: os.PathLike | str, session_path: os.PathLike | str) -> Path:
    """Directory holding one chat's isolated CoW workspace clones."""
    return Path(state_dir) / "workspaces" / Path(session_path).stem


def remove_chat_workspaces(state_dir: os.PathLike | str, session_path: os.PathLike | str) -> None:
    """Destroy one chat's isolated workspace clones with the chat."""
    _remove_scratch(chat_workspaces_dir(state_dir, session_path))


def prune_chat_workspaces(state_dir: os.PathLike | str) -> list[Path]:
    """Delete orphan workspace folders whose session log is gone."""
    return _prune_orphans(state_dir, Path(state_dir) / "workspaces")


def _prune_orphans(state_dir: os.PathLike | str, root: Path) -> list[Path]:
    """Delete each subdirectory under `root` whose `<state_dir>/<name>.jsonl` is gone."""
    removed: list[Path] = []
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return removed
    for entry in entries:
        if entry.is_dir() and not (Path(state_dir) / f"{entry.name}.jsonl").exists():
            _remove_scratch(entry)
            removed.append(entry)
    return removed
