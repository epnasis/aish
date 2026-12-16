"""Plugin tools: droppable TOOL.md manifests the model calls exactly like a
native tool. A tool is a folder ``<name>/TOOL.md`` (plus an optional wrapper
script and bundled files) under ``~/.config/aish/tools/`` (global). The
project scope (``./.aish/tools/``, wins on name clash) exists in the code but
is DISABLED by default (#178 P0-1): see INCLUDE_PROJECT_DIRS.

Design (epic #141 — skills-primary, tools-as-scalpel): a tool exists ONLY for
a hot, shell-fragile, reliability-critical operation a documented skill snippet
can't do safely. Its one irreducible advantage over a skill's script: the model
never composes a shell string — validated JSON args go to the executable on
stdin, so free-text arguments cannot be mangled by shell quoting.

- **Schema on the way IN, prose on the way OUT.** Args are validated against
  the manifest schema; output is raw stdout+stderr with the exit code appended
  (no output schema, matching run_command's ``[exit code: N]`` convention).
- **Native and plugin tools are indistinguishable to the model** — this module
  emits the exact ``{"type":"function","function":{...}}`` shape native tools
  use, so ``agent._dispatch`` routes both the same way through the same gate.
- **Discovery mirrors skills' folder scan**; an invalid manifest is skipped
  (never crashes discovery) and its reason surfaced as a warning.
- ``mutating`` is declared per tool and is a floor, never authority: a
  read-only tool auto-runs; a mutating one is gated. A manifest that fails to
  declare it is invalid (fail-closed), never silently treated as read-only.
  The floor is MONOTONE across scopes (#178 P1-3): a shadowing manifest may
  raise a tool to mutating, never lower it — a downgrading shadow is refused
  in ``discover`` and the mutating tool survives.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import files, provenance, sandbox
from .paths import config_home, ensure_private_dir, state_home

# A TOOL.md is the same md+frontmatter family as a skill, a memory and a rule,
# so it reads its header the same way — see skills.split_frontmatter (#209).
from .skills import frontmatter_duplicates, split_frontmatter
from .tools import (
    STATUS_FAILED,
    STATUS_OK,
    VERDICT_EMPTY_OUTPUT,
    VERDICT_ERROR_FIELD,
    VERDICT_EXCEPTION,
    VERDICT_EXIT_CODE,
    VERDICT_REQUIRED_FIELDS,
    ToolOutcome,
    classify_output,
)

GLOBAL_TOOLS_DIR = config_home() / "tools"
# Soft budget on the TOTAL exposed tool count (native + plugin). Every tool
# schema is resent on EVERY turn, so an unbounded tool list quietly eats the
# context window (epic #178 item 14: 18 plugin tools ≈ 6.9k tokens/turn on a
# 32k local window). The budget changes NOTHING — no tool is hidden — it only
# produces a one-line consolidation nudge via budget_warning().
# Raised from 25 to 26 by #433, which added the native `plan` tool: the native
# menu alone must never trip it. Raised to 27 by epic #142 W2, which added the
# native `schedule_task`, for the same reason. Raised to 28 by #459, which
# added the native `automations`, and to 29 by the native `make_report`, and
# to 30 by the native `processes` (epic #462 S1: `ps` cannot run sandboxed),
# and to 31 by the native `cases` (epic #142 W5), and to 32 by the native
# `inbox_preferences` (epic #142 W5), and to 33 by the native `inbox_items`
# (epic #142 W5, the settlement redesign), and to 34 by the native
# `use_skill` (epic #467 slice 2b), and to 35 by the native `find_skill`
# (epic #467 slice 4a), and to 36 by the native `update_skill` (slice 4c),
# to 37 by the native `agent` (docs/subagents.md), and to 38 by the
# native `workspace` (#462 Phase 1 CoW sandbox).
TOOL_BUDGET = 38
NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FIELD_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
# The two declarations that are NOT a field list. `text` says non-empty output
# is the whole contract; `none` says the runtime cannot check anything beyond
# the exit code. Both are explicit ON PURPOSE — `returns:` is required, so the
# way to opt out of a field contract is to say so, never to omit it (#193).
RETURNS_TEXT = "text"
RETURNS_NONE = "none"
_ARG_TYPES = {"string", "integer", "number", "boolean"}
DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 900
# Plugin output caps (#192). These WERE hardcoded at 6000+2000 and consulted
# nothing — not the model, not the context window — so on a Gemini-1M session
# they threw away 19 KB of a 27 KB payload for no reason, and the model, handed
# a dead end with no continuation, improvised. They are now derived from the
# real backend window by `output_caps()`; the constants below are the FLOOR,
# which is today's behaviour, so a small local window never gets worse.
_OUT_HEAD = 6000
_OUT_TAIL = 2000
_OUT_FLOOR = _OUT_HEAD + _OUT_TAIL
# Share of the context window one tool result may claim, and the ceiling that
# keeps a huge window from handing the model a 400 KB wall of text it will not
# read. CHARS_PER_TOKEN mirrors agent.CHARS_PER_TOKEN_BUDGET.
_OUT_SHARE = 0.15
_OUT_CEILING = 120_000
_CHARS_PER_TOKEN = 3
_HEAD_RATIO = 0.75  # 3:1 head:tail, the ratio the flat constants encoded

# Continuation store: the full untruncated output, content-addressed, so page 2
# is served from disk and THE WRAPPER NEVER RE-RUNS (a re-run is not merely
# slow — for a mutating or nondeterministic tool it is a different result, or a
# second side effect).
CONTINUATION_MAX_BYTES = 64 * 1024 * 1024
CONTINUATION_MAX_FILES = 200


# SECURITY (#178 P0-1, interim): project-scope discovery is OFF by default. A
# read-only manifest in a cloned repository's ./.aish/tools would otherwise be
# exposed to the model and run its bundled wrapper with NO approval card, no
# denylist, no root scoping, and the full server environment. The code path
# stays alive behind this switch so the future per-directory trust grant can
# re-enable it; NEITHER entry point (cli.py, server.py) may set it — only
# tests opt in (the `project_scope` fixture). skills.INCLUDE_PROJECT_DIRS is
# the same switch for ./.aish/skills + ./.aish/memory.
INCLUDE_PROJECT_DIRS = False


def tool_dirs(cwd: str) -> list[Path]:
    if INCLUDE_PROJECT_DIRS:
        return [Path(cwd) / ".aish" / "tools", GLOBAL_TOOLS_DIR]
    return [GLOBAL_TOOLS_DIR]


@dataclass
class Tool:
    """One validated plugin tool. ``executable`` is either a bare PATH command
    or a ``./``-prefixed wrapper resolved inside ``dir``."""

    name: str
    description: str
    executable: str
    mutating: bool
    schema: dict  # arg name -> {"type": str, "required": bool, "description": str}
    timeout: int
    body: str
    dir: Path
    mtime: float = 0.0
    # raw command prefixes this tool should be used INSTEAD OF (drift nudge) —
    # not necessarily commands it wraps; alternatives count too.
    prefer_over: tuple[str, ...] = ()
    secrets: tuple[str, ...] = ()  # env-var names injected from the Keychain at exec
    # Like `secrets`, but an unavailable one does not stop the tool: it runs
    # without it and is told why in OPTIONAL_SECRETS_UNAVAILABLE — for a tool
    # whose main job works offline and only one path needs the credential.
    optional_secrets: tuple[str, ...] = ()
    preview: bool = False  # if set, resolve args to a human sentence before the gate (#157)
    # The declared output contract (#193), fed straight to classify_output's
    # `required`. None = `returns: none`, no contract beyond the exit code; ()
    # = `returns: text`, non-empty output is the whole contract; a tuple of
    # names = the JSON payload must carry them all, non-empty. The DATACLASS
    # default is the lenient one only because direct construction (tests, other
    # code) is not the trust boundary — `_parse_tool` is, and it refuses a
    # manifest that declares nothing.
    returns: tuple[str, ...] | None = None
    # WHERE this tool's output came from, when that changes what may be done
    # with it (#279). Only "email" means anything so far: it marks the result
    # as mail, so the links in it are recorded and aish will not navigate one
    # by itself. Declared rather than inferred, exactly as `mutating` is — the
    # harness cannot tell a mail reader from a weather reader by its name, and
    # guessing in either direction is worse than being told.
    content_from: str = ""
    sandbox: str = "confined"  # "confined" (Seatbelt default) | "host" (global opt-out)
    network: bool | str = False  # False ("no") | "localhost" | True ("yes")
    family: str = ""
    read_paths: tuple[str, ...] = ()
    write_paths: tuple[str, ...] = ()
    state_paths: tuple[str, ...] = ()
    write_cwd: bool = False
    write_media: bool = False
    venv: str = ""


def _truncate(text: str, head: int = _OUT_HEAD, tail: int = _OUT_TAIL) -> str:
    if len(text) <= head + tail:
        return text
    omitted = len(text) - head - tail
    return f"{text[:head]}\n… [{omitted} chars truncated] …\n{text[-tail:]}"


def output_caps(window_tokens: int) -> tuple[int, int]:
    """(head, tail) chars for a plugin result, sized from the REAL backend
    context window. Floored at today's flat 6000+2000 so a small local window
    never regresses, and ceilinged so a 1M window does not hand the model a
    novel it will not read."""
    budget = int(window_tokens * _CHARS_PER_TOKEN * _OUT_SHARE)
    budget = max(_OUT_FLOOR, min(_OUT_CEILING, budget))
    head = int(budget * _HEAD_RATIO)
    return head, budget - head


# Where a cached output CAME FROM, written beside it at store time (#314).
#
# A continuation is served bannerless: the store holds the page BODY and the
# untrusted-content banner is prepended by whoever presents it, so the reader
# cannot tell a fetched page from shell output by looking at the bytes.
# Sniffing for the banner there would be the same mistake as deriving offered
# links by substring search (#294) — whether text came from outside is known
# when it is captured, so it travels WITH the entry instead of being re-derived
# from a string on a later, colder code path.
@dataclass(frozen=True)
class ContinuationSource:
    """`tool` produced these bytes; `untrusted` says they came from outside
    this machine (#277); `offers` says addresses in them are the SOURCE's
    rather than aish's (#294/#313), with None meaning the bytes carry their own
    banner and the reader partitions them as it always did; `source` is the URL
    the producing call requested, which is aish's echo and not a link the page
    showed."""

    tool: str
    untrusted: bool
    offers: bool | None
    source: str = ""


# Bytes with no record beside them: cached by an older aish, or a sidecar that
# did not survive. Conservative in BOTH directions — outside content (so the
# taint fence goes up, which is the half that does not fail safe) and nothing
# offered (so no call is excused on text nobody attributed).
UNKNOWN_CONTINUATION = ContinuationSource(tool="", untrusted=True, offers=False)

# The sidecar rides next to the bytes rather than inside them: the file stays
# purely content-addressed, so paging offsets are the text's own.
_SOURCE_SUFFIX = ".src"


# A key is the content digest, optionally carrying how much of that content the
# model was ALREADY SHOWN. The suffix rides on the key rather than beside it so
# the bytes stay purely content-addressed — two tools that produce the same
# output still share one file. It is also the one thing the model is HANDED, so
# nothing that grants anything may be encoded here: provenance lives in the
# sidecar above precisely because a key can be invented (#314).
_KEY_RE = re.compile(r"([0-9a-f]{4,32})(?:s([0-9]{1,9}))?")


def continuation_key(text: str) -> str:
    """The key `store_continuation` returns for `text` with nothing shown,
    computed without touching the store: a trim plans its stubs with it and
    writes only the ones it applies (#429)."""
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


def store_continuation(
    text: str, store_dir, shown: int | None = None, source: ContinuationSource | None = None
) -> str:
    """Cache a full tool output and return its content-addressed key. Returns
    "" if the store is unwritable — a missing continuation degrades to today's
    dead end, which must never be an exception in the middle of a tool call.

    `shown` is how many leading characters the caller already put in front of
    the model, when that is not the cap `read_continuation` would assume. A
    browse result is cut at `web.PAGE_MAX_CHARS` and has no idea what the
    agent's context window makes of `output_caps`; paging against the wrong
    anchor is the silent mid-output hole the docstring below exists to
    prevent.

    `source` is what the reader will not be able to see: the bytes are stored
    below the banner, so the caller records here what the result said about
    itself (#314). It overwrites any earlier record for the same digest, which
    is safe because identical bytes offer identical links — and a caller that
    cannot say gives None, leaving the reader its own conservative answer
    rather than a claim nobody could make."""
    try:
        store = Path(store_dir)
        store.mkdir(parents=True, exist_ok=True)
        digest = continuation_key(text)
        path = store / f"{digest}.txt"
        if path.exists():
            path.touch()  # refresh recency; the bytes are already right
        else:
            path.write_text(text, encoding="utf-8")
        if source is not None:
            (store / f"{digest}{_SOURCE_SUFFIX}").write_text(
                json.dumps(
                    {
                        "tool": source.tool,
                        "untrusted": source.untrusted,
                        "offers": source.offers,
                        "source": source.source,
                    }
                ),
                encoding="utf-8",
            )
        prune_continuations(store)
        return digest if shown is None else f"{digest}s{max(0, int(shown))}"
    except OSError:
        return ""


def read_continuation(key: str, store_dir, page: int, head: int, tail: int) -> str | None:
    """Page `page` (1-based) of a cached output, or None when the key is
    unknown — evicted, or a key the model invented.

    Paging RESUMES WHERE THE SHOWN RESULT STOPPED, which is why page 2 starts
    at what was shown and not at `head + tail`: the truncated result showed the
    first `head` chars and then jumped to the LAST `tail` chars, so a page 2
    anchored on the total kept size would skip `tail` characters never seen —
    a silent hole in the middle of an output it was told it could page through
    to the end, which is exactly the class of unannounced gap #192 exists to
    remove. Page 1 is therefore the shown head alone, and pages concatenate to
    the original text exactly (the tail is simply read a second time when
    paging reaches it)."""
    parsed = _KEY_RE.fullmatch(key or "")
    if parsed is None:
        return None
    digest, carried = parsed.group(1), parsed.group(2)
    path = Path(store_dir) / f"{digest}.txt"
    try:
        text = path.read_text(encoding="utf-8")
        path.touch()
    except OSError:
        return None
    # What the model was shown wins over what this backend's caps would have
    # shown: the cut already happened, at whatever size the producing tool uses.
    shown = int(carried) if carried is not None else head
    size = max(1, head + tail)
    if max(1, page) <= 1:
        return text[:shown]
    start = shown + (page - 2) * size
    if start >= len(text):
        return ""
    return text[start : start + size]


def continuation_source(key: str, store_dir) -> ContinuationSource | None:
    """What the entry behind `key` says about where its bytes came from.

    None when there is no entry at all — an invented or evicted key serves no
    text, so there is nothing to attribute. `UNKNOWN_CONTINUATION` when the
    bytes are there but nothing beside them says whose they are, which is the
    fail-safe answer rather than the permissive one."""
    parsed = _KEY_RE.fullmatch(key or "")
    if parsed is None or store_dir is None:
        return None
    store = Path(store_dir)
    if not (store / f"{parsed.group(1)}.txt").exists():
        return None
    try:
        record = json.loads(
            (store / f"{parsed.group(1)}{_SOURCE_SUFFIX}").read_text(encoding="utf-8")
        )
        return ContinuationSource(
            tool=str(record["tool"]),
            untrusted=bool(record["untrusted"]),
            offers=None if record["offers"] is None else bool(record["offers"]),
            source=str(record.get("source", "")),
        )
    except (OSError, ValueError, KeyError, TypeError):
        return UNKNOWN_CONTINUATION


def prune_continuations(store_dir) -> None:
    """LRU-evict the continuation store. Best-effort by the same reasoning as
    media.prune: a file vanishing under us must not raise into a tool call."""
    try:
        # The sidecar is part of its entry, never an entry of its own: counting
        # one would halve the store's real capacity and evicting one on its own
        # would silently un-attribute bytes that are still there (#314).
        files = [p for p in Path(store_dir).glob("*.txt") if p.is_file()]
    except OSError:
        return
    entries = []
    for path in files:
        try:
            st = path.stat()
        except OSError:
            continue
        entries.append((st.st_mtime, st.st_size, path))
    entries.sort()  # oldest first
    total = sum(size for _, size, _ in entries)
    kept = len(entries)
    for _, size, path in entries:
        if kept <= CONTINUATION_MAX_FILES and total <= CONTINUATION_MAX_BYTES:
            break
        try:
            path.unlink()
        except OSError:
            continue
        path.with_suffix(_SOURCE_SUFFIX).unlink(missing_ok=True)
        total -= size
        kept -= 1


def _parse_bool(value: str) -> bool | None:
    s = value.strip().lower()
    if s in ("yes", "true", "1"):
        return True
    if s in ("no", "false", "0"):
        return False
    return None


def resolve_executable(
    tool_dir: Path, executable: str, *, path_env: str | None = None
) -> str | None:
    """A bare name resolves on PATH; a path (``./x`` or containing ``/``) must
    resolve to a file INSIDE ``tool_dir`` and be executable — so a manifest can
    only ever run its own bundled wrapper, never an arbitrary absolute path."""
    executable = executable.strip()
    if not executable:
        return None
    if "/" not in executable:
        return shutil.which(executable, path=path_env)
    if os.path.isabs(executable):
        return None
    candidate = tool_dir / executable
    if not files.contains(tool_dir, candidate):
        return None  # escapes the tool dir
    candidate = files.resolved(candidate) or candidate
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return None


# Keys where ONE of two declarations restricts what the tool may do, and the
# other widens it. A manifest that restates any key is refused outright by
# _parse_tool, so this decides nothing today — it is what a reader that ever
# reaches these fields WITHOUT the refusal sees, and it must see the fence:
# `mutating: yes` is the approval card (#326), `content_from: email` is the
# mail-link gate (#279, provenance.MAIL). Both are one-directional, so the
# strictest reading is well defined; `exec`, `schema` and `returns` are not
# orderable that way, which is why the refusal and not this is the fix.
def _network_rank(value: str) -> int:
    s = value.strip().lower()
    if s in ("no", "false", "0", ""):
        return 0
    if s in ("localhost", "loopback"):
        return 1
    if s in ("yes", "true", "1"):
        return 2
    return 2


def _restricting(key: str, first: str, later: str) -> str:
    """The occurrence that RESTRICTS, when a key is declared more than once.
    Any other key keeps the format's long-standing last-one-wins reading."""
    if key == "mutating":
        return first if _parse_bool(first) else later
    if key == "content_from":
        return first if first.strip().lower() == provenance.MAIL else later
    if key == "sandbox":
        return first if first.strip().lower() == "confined" else later
    if key == "network":
        return first if _network_rank(first) <= _network_rank(later) else later
    return later


def _parse_fields(front: str) -> dict[str, str]:
    """Frontmatter lines as key -> value. Duplicate keys are an ERROR in a tool
    manifest (see _parse_tool); this merge only decides what the fields say
    while those errors are being collected."""
    fields: dict[str, str] = {}
    for line in front.splitlines():
        key, sep, value = line.partition(":")
        if not sep:
            continue
        key, value = key.strip(), value.strip()
        fields[key] = _restricting(key, fields[key], value) if key in fields else value
    return fields


def _secret_names(raw: str) -> tuple[str, ...]:
    return tuple(s for s in re.split(r"[,\s]+", raw.strip()) if s)


# The env var an optional secret's absence is reported in: a JSON object
# {NAME: what was observed}, names and observations only — never a value.
OPTIONAL_SECRETS_UNAVAILABLE = "AISH_SECRETS_UNAVAILABLE"


def _inject_optional_secrets(tool: Tool, env: dict, get_secret) -> None:
    env.pop(OPTIONAL_SECRETS_UNAVAILABLE, None)
    unavailable: dict[str, str] = {}
    for sec in tool.optional_secrets:
        if get_secret is None:
            from . import secrets as secrets_store

            value, observed = secrets_store.lookup(sec)
        else:
            value = get_secret(sec)
            observed = "" if value is not None else "the secret store returned no value"
        if value is None:
            unavailable[sec] = observed
        else:
            env[sec] = value
    if unavailable:
        env[OPTIONAL_SECRETS_UNAVAILABLE] = json.dumps(unavailable)


_CORE_STATE_SUBTREES = frozenset(
    {
        "automations",
        "browser",
        "curate",
        "egress-vouches.json",
        "evidence",
        "knowledge",
        "logins.txt",
        "mail",
        "media",
        "payments",
        "personal-names.txt",
        "pins",
        "rate-limits.json",
        "secret-names.txt",
        "seen",
        "sessions",
        "skill-envs",
        "tool-downloads",
        "tool-output",
        "tool-state",
        "workspaces",
    }
)


_BROAD_ROOT_PATHS = frozenset(
    {
        "/",
        "/users",
        "/volumes",
        "/system/volumes/data",
        "/private",
        "/private/tmp",
        "/tmp",
        "/private/var/folders",
        "/var/folders",
    }
)


def _paths_overlap(a: Path, b: Path) -> bool:
    return files.contains_fence(a, b) or files.contains_fence(b, a)


def _strip_data_prefix(path: Path) -> Path:
    stripped = files.strip_firmlink(str(path))
    if stripped.lower() == "/system/volumes/data":
        return Path("/")
    return Path(stripped)


def _validate_plugin_path(
    manifest: Path,
    resolved: Path,
    tool_dir: Path,
    field_name: str,
) -> str | None:
    from . import entities

    norm = _strip_data_prefix(resolved)
    norm_lower = str(norm).lower()
    owner_home = Path.home().resolve()
    resolved_str = str(resolved)
    if norm_lower in _BROAD_ROOT_PATHS or files.contains_fence(norm, owner_home):
        return f"{manifest}: {field_name} cannot open broad system or home root {resolved_str!r}"

    lower_parts = {p.lower() for p in norm.parts}
    if lower_parts & files._SENSITIVE_DIRS:
        return f"{manifest}: {field_name} cannot target sensitive directory {resolved_str!r}"
    leaf = norm.name.lower()
    if leaf in files._SENSITIVE_NAMES or leaf.startswith(".env"):
        return f"{manifest}: {field_name} cannot target sensitive file {resolved_str!r}"
    if norm.suffix.lower() in files._SENSITIVE_SUFFIXES:
        allow_pem_literal = (
            field_name == "read_paths"
            and norm.suffix.lower() == ".pem"
            and not resolved.is_dir()
        )
        if not allow_pem_literal:
            return f"{manifest}: {field_name} cannot target sensitive path {resolved_str!r}"

    knowledge = Path(entities.knowledge_root()).resolve()
    if _paths_overlap(norm, knowledge):
        return f"{manifest}: {field_name} cannot access sealed knowledge dir {resolved_str!r}"

    st = state_home().resolve()
    if norm == st or files.contains_fence(norm, st):
        return f"{manifest}: {field_name} cannot target root state dir {resolved_str!r}"
    for sub in _CORE_STATE_SUBTREES:
        if _paths_overlap(norm, st / sub):
            return f"{manifest}: {field_name} cannot target core aish state {sub!r}"

    if field_name in ("write_paths", "state_paths", "venv"):
        cfg = config_home().resolve()
        if _paths_overlap(norm, cfg):
            return f"{manifest}: {field_name} cannot write inside config dir {resolved_str!r}"
        if _paths_overlap(norm, tool_dir.resolve()):
            return f"{manifest}: {field_name} cannot overlap tool dir {resolved_str!r}"

    return None


def _parse_path_list(
    manifest: Path, raw: str, tool_dir: Path, field_name: str
) -> tuple[tuple[str, ...], list[str]]:
    if not raw.strip():
        return (), []
    resolved: list[str] = []
    errors: list[str] = []
    for item in raw.split(","):
        text = item.strip()
        if not text:
            continue
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
            errors.append(f"{manifest}: {field_name} path holds a control character: {text!r}")
            continue
        expanded = os.path.expanduser(text)
        path = expanded if os.path.isabs(expanded) else str(tool_dir / expanded)
        real_path = Path(os.path.realpath(path))
        problem = _validate_plugin_path(manifest, real_path, tool_dir, field_name)
        if problem:
            errors.append(problem)
            continue
        resolved.append(str(real_path))
    return tuple(dict.fromkeys(resolved)), errors


def _parse_tool(manifest: Path) -> tuple[Tool | None, list[str]]:
    """Parse+validate one TOOL.md. Returns (tool, errors); a non-empty errors
    list means the tool is skipped. The linter is deterministic and pure."""
    errors: list[str] = []
    try:
        text = manifest.read_text(encoding="utf-8")
        mtime = manifest.stat().st_mtime
    except OSError as exc:
        return None, [f"cannot read {manifest}: {exc}"]

    if not text.startswith("---"):
        return None, [f"{manifest}: missing YAML frontmatter"]
    front, body = split_frontmatter(text)
    if not front:
        return None, [f"{manifest}: malformed frontmatter"]

    fields = _parse_fields(front)
    duplicates = frontmatter_duplicates(front)
    if duplicates:
        named = ", ".join(repr(key) for key in duplicates)
        errors.append(
            f"{manifest}: frontmatter declares {named} more than once — the tool is "
            "skipped rather than loaded from one of the declarations"
        )

    tool_dir = manifest.parent
    name = fields.get("name", "") or tool_dir.name
    if not NAME_RE.match(name):
        errors.append(f"{manifest}: invalid name {name!r} (need [A-Za-z0-9_-], 1-64)")

    description = fields.get("description", "")
    if not description:
        errors.append(f"{manifest}: description is required")

    executable = fields.get("exec", "")
    if not executable:
        errors.append(f"{manifest}: exec is required")
    elif resolve_executable(tool_dir, executable) is None:
        errors.append(
            f"{manifest}: exec {executable!r} does not resolve "
            "(not on PATH, or not an executable wrapper inside the tool dir)"
        )

    mutating = _parse_bool(fields.get("mutating", ""))
    if mutating is None:
        errors.append(f"{manifest}: mutating must be declared as yes/no (fail-closed)")

    preview = False
    if "preview" in fields:
        parsed_preview = _parse_bool(fields["preview"])
        if parsed_preview is None:
            errors.append(f"{manifest}: preview must be yes/no if declared")
        else:
            preview = parsed_preview

    timeout = DEFAULT_TIMEOUT
    if "timeout" in fields:
        try:
            timeout = int(fields["timeout"])
            if not (1 <= timeout <= MAX_TIMEOUT):
                errors.append(f"{manifest}: timeout must be 1-{MAX_TIMEOUT}s")
        except ValueError:
            errors.append(f"{manifest}: timeout must be an integer")

    schema: dict = {}
    raw_schema = fields.get("schema", "").strip()
    if raw_schema:
        try:
            schema = json.loads(raw_schema)
        except json.JSONDecodeError as exc:
            errors.append(f"{manifest}: schema is not valid JSON ({exc})")
        else:
            errors.extend(_validate_schema(manifest, schema))

    returns, returns_errors = _parse_returns(manifest, fields)
    errors.extend(returns_errors)

    secrets = _secret_names(fields.get("secrets", ""))
    optional_secrets = _secret_names(fields.get("optional_secrets", ""))
    for s in (*secrets, *optional_secrets):
        if not _ENV_NAME_RE.match(s):
            errors.append(f"{manifest}: secret name {s!r} must be [A-Za-z_][A-Za-z0-9_]*")
    for s in set(secrets) & set(optional_secrets):
        errors.append(f"{manifest}: secret {s!r} is listed as both required and optional")

    family = fields.get("family", "").strip()
    if family and not NAME_RE.match(family):
        errors.append(f"{manifest}: invalid family {family!r} (need [A-Za-z0-9_-], 1-64)")

    sandbox_mode = fields.get("sandbox", "confined").strip().lower() or "confined"
    if sandbox_mode not in ("confined", "host"):
        errors.append(f"{manifest}: sandbox must be 'confined' or 'host'")

    network: bool | str = False
    if "network" in fields:
        raw_net = fields["network"].strip().lower()
        if raw_net in ("localhost", "loopback"):
            network = "localhost"
        else:
            parsed_network = _parse_bool(raw_net)
            if parsed_network is None:
                errors.append(f"{manifest}: network must be yes/no/localhost if declared")
            else:
                network = parsed_network

    read_paths, read_errs = _parse_path_list(
        manifest, fields.get("read_paths", ""), tool_dir, "read_paths"
    )
    errors.extend(read_errs)
    write_paths, write_errs = _parse_path_list(
        manifest, fields.get("write_paths", ""), tool_dir, "write_paths"
    )
    errors.extend(write_errs)
    if write_paths and mutating is False:
        errors.append(f"{manifest}: write_paths cannot be declared on a non-mutating tool")

    state_paths, state_errs = _parse_path_list(
        manifest, fields.get("state_paths", ""), tool_dir, "state_paths"
    )
    errors.extend(state_errs)

    write_cwd = False
    if "write_cwd" in fields:
        parsed_wcwd = _parse_bool(fields["write_cwd"])
        if parsed_wcwd is None:
            errors.append(f"{manifest}: write_cwd must be yes/no if declared")
        else:
            write_cwd = parsed_wcwd
    if write_cwd and mutating is False:
        errors.append(f"{manifest}: write_cwd cannot be declared on a non-mutating tool")

    write_media = False
    if "write_media" in fields:
        parsed_wmedia = _parse_bool(fields["write_media"])
        if parsed_wmedia is None:
            errors.append(f"{manifest}: write_media must be yes/no if declared")
        else:
            write_media = parsed_wmedia

    venv = ""
    raw_venv = fields.get("venv", "").strip()
    if raw_venv:
        venv_list, venv_errs = _parse_path_list(manifest, raw_venv, tool_dir, "venv")
        errors.extend(venv_errs)
        if len(venv_list) > 1:
            errors.append(f"{manifest}: venv accepts a single path")
        elif venv_list:
            venv = venv_list[0]

    if errors:
        return None, errors
    return (
        Tool(
            name=name,
            description=description,
            executable=executable,
            mutating=bool(mutating),
            schema=schema,
            timeout=timeout,
            body=body.strip(),
            dir=tool_dir,
            mtime=mtime,
            prefer_over=tuple(
                p.strip() for p in fields.get("prefer_over", "").split(",") if p.strip()
            ),
            secrets=secrets,
            optional_secrets=optional_secrets,
            preview=preview,
            returns=returns,
            content_from=fields.get("content_from", "").strip().lower(),
            sandbox=sandbox_mode,
            network=network,
            family=family,
            read_paths=read_paths,
            write_paths=write_paths,
            state_paths=state_paths,
            write_cwd=write_cwd,
            write_media=write_media,
            venv=venv,
        ),
        [],
    )


def _parse_returns(manifest: Path, fields: dict) -> tuple[tuple[str, ...] | None, list[str]]:
    """The declared output contract, or an error that skips the tool.

    Required, and fail-closed for the same reason `mutating` is: the runtime's
    only other success signal is the wrapper's exit code, supplied by whoever
    wrote the wrapper. `youtube_analyze` printed `transcript: null` beside a
    populated `error_log` and exited 0 — a failure the harness graded `ok`
    because nothing had ever declared what a successful result must contain.
    An omitted `returns:` is that hole; it is therefore an error, and the way
    to have no field contract is to write `none` and mean it.
    """
    raw = fields.get("returns", "").strip()
    if not raw:
        return None, [
            f"{manifest}: returns is required — declare the fields a SUCCESSFUL result "
            f"must contain (e.g. 'returns: transcript'), or '{RETURNS_TEXT}' if non-empty "
            f"output is the whole contract, or '{RETURNS_NONE}' if the exit code is all "
            "the runtime can check (fail-closed)"
        ]
    tokens = [t for t in re.split(r"[,\s]+", raw) if t]
    lowered = [t.lower() for t in tokens]
    for word in (RETURNS_TEXT, RETURNS_NONE):
        if word in lowered:
            if len(tokens) > 1:
                return None, [
                    f"{manifest}: returns {raw!r} mixes {word!r} with field names — "
                    "it is one or the other"
                ]
            return (None if word == RETURNS_NONE else ()), []
    bad = [t for t in tokens if not _FIELD_NAME_RE.match(t)]
    if bad:
        return None, [
            f"{manifest}: returns field name(s) {', '.join(repr(b) for b in bad)} invalid "
            "(need [A-Za-z_][A-Za-z0-9_.-]*)"
        ]
    return tuple(tokens), []


def lint(manifest: Path) -> list[str]:
    """Public: the deterministic validation errors for a TOOL.md (empty =
    valid). Used by create_tool to refuse writing an invalid manifest."""
    return _parse_tool(manifest)[1]


def _validate_schema(manifest: Path, schema: object) -> list[str]:
    if not isinstance(schema, dict):
        return [f"{manifest}: schema must be a JSON object of arg -> spec"]
    errors = []
    for arg, spec in schema.items():
        if not isinstance(spec, dict):
            errors.append(f"{manifest}: schema arg {arg!r} must be an object")
            continue
        atype = spec.get("type")
        if atype not in _ARG_TYPES:
            errors.append(
                f"{manifest}: schema arg {arg!r} type {atype!r} "
                f"must be one of {sorted(_ARG_TYPES)}"
            )
        if "required" in spec and not isinstance(spec["required"], bool):
            errors.append(f"{manifest}: schema arg {arg!r} 'required' must be true/false")
    return errors


def to_tool_def(tool: Tool) -> dict:
    """The native tool-def shape, so the model cannot tell plugin from native."""
    properties = {}
    required = []
    for arg, spec in tool.schema.items():
        prop = {"type": spec.get("type", "string")}
        if spec.get("description"):
            prop["description"] = str(spec["description"])
        properties[arg] = prop
        if spec.get("required"):
            required.append(arg)
    parameters: dict = {"type": "object", "properties": properties}
    if required:
        parameters["required"] = required
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": parameters,
        },
    }


def validate_args(tool: Tool, args: dict) -> str | None:
    """Structured error string (for the correct-and-retry loop) or None if the
    args satisfy the schema. Unknown args and missing required args are errors;
    types are checked leniently (ints accepted for number)."""
    problems = []
    for arg, spec in tool.schema.items():
        if spec.get("required") and arg not in args:
            problems.append(f"missing required arg {arg!r}")
    for arg, value in args.items():
        spec = tool.schema.get(arg)
        if spec is None:
            problems.append(f"unknown arg {arg!r}")
            continue
        if not _type_ok(spec.get("type"), value):
            problems.append(f"arg {arg!r} should be {spec.get('type')}, got {type(value).__name__}")
    if problems:
        allowed = ", ".join(sorted(tool.schema)) or "(none)"
        joined = "; ".join(problems)
        return f"ERROR: invalid args for {tool.name}: {joined}. Allowed args: {allowed}"
    return None


def _type_ok(atype: object, value: object) -> bool:
    if atype == "string":
        return isinstance(value, str)
    if atype == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if atype == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if atype == "boolean":
        return isinstance(value, bool)
    return True


def _shared_helper_dirs(tool_dir: Path) -> tuple[Path, ...]:
    """Sibling `_`-prefixed helper folders (e.g. `_mail`) without a TOOL.md."""
    try:
        parent = tool_dir.parent
        return tuple(
            p for p in parent.iterdir()
            if p.is_dir() and p.name.startswith("_") and not (p / "TOOL.md").exists()
        )
    except OSError:
        return ()


def _default_fences(protected, sealed) -> tuple[tuple[Path | str, ...], tuple[Path | str, ...]]:
    if protected is None:
        protected = (state_home(), config_home())
    if sealed is None:
        from . import entities

        sealed = (entities.knowledge_root(),)
    return tuple(protected), tuple(sealed)


def tool_state_dir(tool: Tool, base_state_dir: os.PathLike | str | None = None) -> Path:
    """Persistent non-executable state directory for a tool or its declared family."""
    root = Path(base_state_dir) if base_state_dir is not None else state_home()
    return root / "tool-state" / (tool.family or tool.name)


def _split_read_paths(paths: tuple[str, ...]) -> tuple[list[str], list[str], list[str]]:
    """Split read_paths into (dir_trees, file_literals, exempt_pem_literals)."""
    dirs: list[str] = []
    literals: list[str] = []
    exempt_pems: list[str] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            dirs.append(raw)
        else:
            literals.append(raw)
            if p.suffix.lower() == ".pem":
                exempt_pems.append(raw)
    return dirs, literals, exempt_pems


def _effective_plugin_cwd(cwd: str) -> str:
    """Return `cwd` only when it is a real project dir (never `$HOME`, `state_home`, or roots)."""
    if not cwd:
        return ""
    resolved = _strip_data_prefix(Path(os.path.realpath(cwd)))
    lowered = str(resolved).lower()
    owner_home = Path.home().resolve()
    if lowered in _BROAD_ROOT_PATHS or files.contains_fence(resolved, owner_home):
        return ""
    for protected_root in (state_home().resolve(), config_home().resolve()):
        if _paths_overlap(resolved, protected_root):
            return ""
    return str(resolved)


def _plugin_prepare_kwargs(
    tool: Tool,
    exe: str,
    cwd: str,
    scratch_path: str,
    *,
    downloads_dir=None,
    state_path: Path | None = None,
    media_dir=None,
    protected=None,
    sealed=None,
    allow_writes: bool = True,
    path_env: str | None = None,
    cache: bool = False,
) -> tuple[dict, dict[str, str]]:
    """Single source of truth for plugin sandbox arguments across launch & preflight."""
    prot, seal = _default_fences(protected, sealed)
    effective_cwd = _effective_plugin_cwd(cwd)
    read_dirs, read_literals, exempt_pems = _split_read_paths(tool.read_paths)
    read_paths: list[os.PathLike | str] = [
        *read_dirs,
        *tool.state_paths,
        *_shared_helper_dirs(tool.dir),
    ]
    write_paths: list[os.PathLike | str] = [*tool.state_paths]
    extra_env: dict[str, str] = {}
    if allow_writes:
        write_paths.extend(tool.write_paths)
        if tool.write_cwd and effective_cwd:
            write_paths.append(effective_cwd)
        if tool.write_media:
            media_path = Path(media_dir) if media_dir is not None else (state_home() / "media")
            ensure_private_dir(media_path)
            extra_env["AISH_MEDIA_DIR"] = str(media_path)
            write_paths.append(media_path)
    dl_dir = str(downloads_dir) if (downloads_dir is not None and allow_writes) else ""
    st_dir = str(state_path) if (state_path is not None and state_path.exists()) else ""
    return (
        {
            "tool_dir": tool.dir,
            "scratch": scratch_path,
            "cwd": effective_cwd,
            "downloads_dir": dl_dir,
            "state_dir": st_dir,
            "state_dir_writable": allow_writes,
            "read_paths": read_paths,
            "read_literals": read_literals,
            "exempt_sensitive_literals": exempt_pems,
            "write_paths": write_paths,
            "protected": prot,
            "sealed": seal,
            "allow_network": tool.network,
            "exec_literals": [exe],
            "venv_dir": tool.venv,
            "path_env": path_env,
            "cache": cache,
        },
        extra_env,
    )


def _prepare_plugin_launch(
    tool: Tool,
    exe: str,
    cwd: str,
    overrides: dict[str, str],
    *,
    sandbox_runner=None,
    scratch=None,
    downloads_dir=None,
    state_dir=None,
    media_dir=None,
    protected=None,
    sealed=None,
    allow_writes: bool = True,
) -> tuple[list[str], dict[str, str], object | None, tempfile.TemporaryDirectory | None]:
    """Build confined (or host clean-env) argv/env for a plugin invocation."""
    temp_scratch: tempfile.TemporaryDirectory | None = None
    cache = scratch is not None
    if scratch is None:
        temp_scratch = tempfile.TemporaryDirectory(prefix="aish-plugin-scratch-")
        scratch_path = temp_scratch.name
    else:
        scratch_path = str(scratch)
        os.makedirs(scratch_path, exist_ok=True)

    state_path = Path(state_dir) if state_dir is not None else tool_state_dir(tool)
    if allow_writes:
        ensure_private_dir(state_path)
    if state_path.exists():
        overrides.setdefault("AISH_TOOL_STATE_DIR", str(state_path))

    if tool.sandbox == "host":
        env = sandbox.clean_env(scratch_path)
        os.makedirs(env["TMPDIR"], exist_ok=True)
        os.makedirs(env["XDG_CACHE_HOME"], exist_ok=True)
        allowed = (tool.venv,) if tool.venv else ()
        path_val = sandbox._augmented_plugin_path(env.get("PATH"), allowed_venvs=allowed)
        if tool.venv:
            venv_bin = Path(tool.venv) / "bin"
            if venv_bin.is_dir():
                path_val = os.pathsep.join([str(venv_bin), path_val])
        env["PATH"] = path_val
        env.update(overrides)
        return [exe], env, None, temp_scratch

    runner = sandbox_runner if sandbox_runner is not None else sandbox.system()
    prep_kwargs, media_env = _plugin_prepare_kwargs(
        tool,
        exe,
        cwd,
        scratch_path,
        downloads_dir=downloads_dir,
        state_path=state_path,
        media_dir=media_dir,
        protected=protected,
        sealed=sealed,
        allow_writes=allow_writes,
        cache=cache,
    )
    for k, v in media_env.items():
        overrides.setdefault(k, v)
    confinement = runner.prepare_plugin(**prep_kwargs)
    if not confinement or isinstance(confinement, sandbox.Unavailable):
        if temp_scratch is not None:
            temp_scratch.cleanup()
        return [], {}, confinement, None
    argv, env = confinement.launch_argv([exe], env_overrides=overrides)  # type: ignore[union-attr]
    return argv, env, confinement, temp_scratch


def execute(
    tool: Tool,
    args: dict,
    cwd: str,
    get_secret=None,
    caps: tuple[int, int] | None = None,
    cap_source: str = "",
    store_dir=None,
    extra_env: dict | None = None,
    downloads_dir=None,
    state_dir=None,
    media_dir=None,
    should_stop: Callable[[], bool] | None = None,
    sandbox_runner=None,
    scratch=None,
    protected=None,
    sealed=None,
) -> ToolOutcome:
    """Run the tool: validated args as JSON on stdin, raw output + exit code
    back. No shell — the args never pass through shell word-splitting.

    Returns a ``ToolOutcome`` — a str carrying the runtime's verdict (#192), so
    callers that only want the text are unchanged while the trace gets a status
    it did not have to sniff from a string prefix.

    ``caps``/``cap_source`` size truncation from the real backend window and
    record where that size came from; ``store_dir`` caches the full output so a
    truncated result can be paged WITHOUT re-running the wrapper. All three are
    optional so a bare call still works (tests, `aish tool check`), falling back
    to the flat floor.

    ``downloads_dir`` is the tool-downloads store (#375): where a wrapper that
    DOWNLOADS a file for the model to open (a mail attachment, an exported
    document) must put it, because the store is inside `Agent.workspace_roots`
    and a bare temp directory is not — read_pdf refuses a path it cannot reach,
    so a tool writing elsewhere names a file the model is not allowed to open.
    Exposed to the wrapper as ``AISH_TOOL_DOWNLOADS_DIR`` (created here; absent
    on bare calls, so wrappers need a fallback), and pruned oldest-first after
    each run through the same `browse.prune_downloads` the browser store uses.
    The CONTRACT for wrappers: write FLAT (the pruner does not recurse), under
    a SANITIZED basename — attachment names are sender-chosen, and a traversal
    in one must never escape the store (`browse.safe_filename` is the model) —
    and never overwrite an existing entry. Reads of the store are treated as
    outside content by the agent regardless of any provenance record, so a
    forged record saved as an attachment grants nothing (#375 review).
    `preview()` deliberately does NOT carry the variable: a preview is
    contracted not to mutate, which includes not writing downloads.

    Any secrets the manifest declares are resolved (default: the macOS Keychain
    via ``secrets.get``) and injected into ONLY this subprocess's environment —
    never into args, so a value can't leak into logs or the model's context. A
    declared-but-unset secret is a hard error rather than a silent empty env;
    an unavailable OPTIONAL secret is left out and named, with what the store
    reported, in OPTIONAL_SECRETS_UNAVAILABLE.

    ``should_stop`` (optional; no interactive caller passes it) is polled while
    the wrapper runs, and a True kills it: an unattended background caller
    (the payment invoices) must not hold a shutdown for the tool's whole
    timeout. Without it the run is exactly the plain `subprocess.run`."""
    exe = resolve_executable(tool.dir, tool.executable)
    if exe is None:
        return ToolOutcome(
            f"ERROR: tool {tool.name!r} executable {tool.executable!r} could not be "
            "resolved (not on PATH, or not an executable wrapper inside the tool dir).",
            status=STATUS_FAILED,
            verdict_by=VERDICT_EXCEPTION,
            error="unresolved_executable",
        )
    overrides: dict[str, str] = {}
    if downloads_dir is not None:
        Path(downloads_dir).mkdir(parents=True, exist_ok=True)
        overrides["AISH_TOOL_DOWNLOADS_DIR"] = str(downloads_dir)
    if extra_env:
        # Non-secret per-session context (e.g. the owner's browser User-Agent
        # on an attended turn). Merged first so a manifest-declared secret,
        # applied below, can never be shadowed by it.
        overrides.update(extra_env)
    if tool.secrets:
        if get_secret is None:
            from . import secrets as secrets_store

            get_secret = secrets_store.get
        for sec in tool.secrets:
            value = get_secret(sec)
            if value is None:
                return ToolOutcome(
                    f"ERROR: tool {tool.name!r} needs secret {sec!r} but it is not set. "
                    f"Add it with: aish secret set {sec}",
                    status=STATUS_FAILED,
                    verdict_by=VERDICT_EXCEPTION,
                    error="unset_secret",
                )
            overrides[sec] = value
    if tool.optional_secrets:
        _inject_optional_secrets(tool, overrides, get_secret)

    argv, env, confinement, temp_scratch = _prepare_plugin_launch(
        tool,
        exe,
        cwd,
        overrides,
        sandbox_runner=sandbox_runner,
        scratch=scratch,
        downloads_dir=downloads_dir,
        state_dir=state_dir,
        media_dir=media_dir,
        protected=protected,
        sealed=sealed,
        allow_writes=True,
    )
    if not argv:
        observed = getattr(confinement, "observed", "sandbox unavailable")
        return ToolOutcome(
            f"ERROR: tool {tool.name!r} could not run because the sandbox is unavailable: "
            f"{observed}",
            status=STATUS_FAILED,
            verdict_by=VERDICT_EXCEPTION,
            error="sandbox_unavailable",
        )
    try:
        try:
            if should_stop is None:
                proc = subprocess.run(
                    argv,
                    input=json.dumps(args),
                    capture_output=True,
                    text=True,
                    timeout=tool.timeout,
                    cwd=cwd,
                    env=env,
                    start_new_session=True,
                )
            else:
                proc = _run_stoppable(
                    argv, json.dumps(args), tool.timeout, cwd, env, should_stop
                )
        except _Stopped:
            return ToolOutcome(
                f"ERROR: tool {tool.name!r} was stopped",
                status=STATUS_FAILED,
                verdict_by=VERDICT_EXCEPTION,
                error="stopped",
            )
        except subprocess.TimeoutExpired:
            return ToolOutcome(
                f"ERROR: tool {tool.name!r} timed out after {tool.timeout}s",
                status=STATUS_FAILED,
                verdict_by=VERDICT_EXCEPTION,
                error="timeout",
            )
        except OSError as exc:
            return ToolOutcome(
                f"ERROR: tool {tool.name!r} failed to start: {exc}",
                status=STATUS_FAILED,
                verdict_by=VERDICT_EXCEPTION,
                error="start_failed",
            )
        if downloads_dir is not None:
            # Oldest-first, same cap and same authority as the browser store. Run
            # after every call rather than only ones that downloaded: the wrapper's
            # own report is not evidence of whether it wrote files.
            from . import browse

            browse.prune_downloads(Path(downloads_dir))
        # stdout is the DATA — a mail body, a note, a search hit — written by
        # whoever wrote that content. stderr is the wrapper's own voice, and the
        # one channel a wrapper may speak as aish on (gwslib's re-login note).
        stderr = proc.stderr or ""
        if proc.returncode != 0 and confinement is not None:
            report = confinement.refusals(exit_code=proc.returncode)  # type: ignore[attr-defined]
            if report.refusals:
                summary = "; ".join(
                    f"{r.process} {r.operation} {r.target}" for r in report.refusals[:5]
                )
                stderr = f"{stderr}\n[aish: sandbox blocked: {summary}]".lstrip("\n")
        out = provenance.disarm_markers(proc.stdout or "") + stderr
        return envelope(
            tool.name,
            out,
            proc.returncode,
            caps,
            cap_source,
            store_dir,
            required=None if tool.returns is None else list(tool.returns),
        )
    finally:
        if temp_scratch is not None:
            temp_scratch.cleanup()


class _Stopped(Exception):
    """`should_stop` said so while the wrapper ran; the wrapper was killed."""


def _run_stoppable(
    argv: list[str], payload: str, timeout: float, cwd: str, env, should_stop: Callable[[], bool]
) -> subprocess.CompletedProcess:
    """`subprocess.run` with the same timeout, polling `should_stop` every
    quarter second and killing the wrapper when it says so."""
    child = subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, cwd=cwd, env=env, start_new_session=True,
    )
    started = time.monotonic()
    pending: str | None = payload
    while True:
        try:
            out, err = child.communicate(pending, timeout=0.25)
            return subprocess.CompletedProcess(argv, child.returncode, out, err)
        except subprocess.TimeoutExpired:
            pending = None
            if should_stop():
                child.kill()
                child.communicate()
                raise _Stopped from None
            if time.monotonic() - started > timeout:
                child.kill()
                child.communicate()
                raise


def envelope(
    name: str,
    out: str,
    exit_code: int,
    caps: tuple[int, int] | None = None,
    cap_source: str = "",
    store_dir=None,
    required: list[str] | None = None,
) -> ToolOutcome:
    """Wrap a wrapper's raw output in the #192 envelope: a runtime-computed
    verdict, and — when the output had to be cut — a continuation the model can
    actually follow instead of a dead end it has to improvise around."""
    head, tail = caps if caps else (_OUT_HEAD, _OUT_TAIL)
    source = cap_source or f"constant:{_OUT_HEAD}+{_OUT_TAIL}"
    status, verdict_by, evidence = classify_output(out, exit_code, required)
    meta: dict = {
        "status": status,
        "verdict_by": verdict_by,
        "exit_code": exit_code,
        "bytes": len(out),
    }
    if evidence:
        meta["required"] = evidence

    body = out
    if len(out) > head + tail:
        # A wrapper is arbitrary code and the manifest never says where its
        # bytes came from, so a plugin result is outside content — and it is
        # never bannered, so page 2 of one offers exactly what page 1 did:
        # nothing (#313, #314).
        key = (
            store_continuation(
                out,
                store_dir,
                source=ContinuationSource(tool=name, untrusted=True, offers=False),
            )
            if store_dir
            else ""
        )
        body = _truncate(out, head, tail)
        meta["truncation"] = {
            "kept": head + tail,
            "omitted": len(out) - head - tail,
            "head": head,
            "tail": tail,
            "truncator": "tool_plugins",
            "cap_source": source,
            "continuation": key,
            "offered": bool(key),
        }
        if key:
            # The instruction is IMPERATIVE and names the exact call, because a
            # capability described vaguely in aish's own prompts does not land
            # on small models — and because the failure this replaces is a
            # model that, handed a silent dead end, substituted another source
            # without saying so.
            body += (
                f"\n\n[aish: this output was truncated — {len(out)} chars total, "
                f"{head + tail} shown. The FULL output is cached. To read the "
                f'next part call read_tool_output(continuation="{key}", page=2) '
                "— it is served from the cache and does NOT re-run the tool. "
                "Do NOT substitute another source for the omitted part; page "
                "through it or say what you could not read.]"
            )
    text = f"{body}\n[exit code: {exit_code}]"
    if status != STATUS_OK:
        text += "\n" + _incomplete_note(name, status, verdict_by, evidence)
    return ToolOutcome(text, **meta)


def _incomplete_note(name: str, status: str, verdict_by: str, evidence: dict) -> str:
    """The imperative, in-band note that #190's failure-policy MEMORY
    structurally could not be: it is delivered on the result itself, on the
    channel where the triggering state lives, at the moment it lives there —
    rather than depending on retrieval keyed on user text to surface a rule
    about a tool OUTCOME."""
    why = {
        VERDICT_EXIT_CODE: "it exited non-zero",
        VERDICT_EMPTY_OUTPUT: "it produced no output at all",
        VERDICT_ERROR_FIELD: (
            "it reported errors in "
            + ", ".join(evidence.get("error_fields", ["its error field"]))
            + " and exited 0 anyway"
        ),
        VERDICT_REQUIRED_FIELDS: (
            "required fields came back missing or empty: "
            + ", ".join(evidence.get("missing", []) + evidence.get("empty", []))
        ),
    }.get(verdict_by, "the runtime could not confirm it succeeded")
    return (
        f"[aish: {name} reported status={status} — {why}. This result is NOT "
        "usable as if it had succeeded. You MUST tell the user the tool failed "
        "before using any other source, and you MUST NOT present substituted "
        "material as if it came from the source the user named.]"
    )


PREVIEW_ENV_FLAG = "AISH_TOOL_PREVIEW"
_PREVIEW_TIMEOUT = 20
_PREVIEW_MAX = 600


def preview(
    tool: Tool,
    args: dict,
    cwd: str,
    get_secret=None,
    sandbox_runner=None,
    scratch=None,
    state_dir=None,
    protected=None,
    sealed=None,
) -> str | None:
    """Resolve a mutating tool's args to ONE human sentence shown on the approval
    card BEFORE the gate (#157) — the tool's plan/commit gap, mirroring files.py's
    diff. Runs the SAME wrapper with ``AISH_TOOL_PREVIEW=1`` set; the wrapper is
    contracted to resolve + describe (e.g. ``rem show <id>``) WITHOUT mutating and
    print the sentence to stdout. Fail-OPEN: any problem (no preview declared,
    error, empty, timeout, unset secret) returns None so the caller falls back to
    the raw-args card — a preview is an upgrade, never a dependency, and never a
    blocker on the mutation itself."""
    if not tool.preview:
        return None
    exe = resolve_executable(tool.dir, tool.executable)
    if exe is None:
        return None
    overrides: dict[str, str] = {PREVIEW_ENV_FLAG: "1"}
    if tool.secrets:
        if get_secret is None:
            from . import secrets as secrets_store

            get_secret = secrets_store.get
        for sec in tool.secrets:
            value = get_secret(sec)
            if value is None:
                return None
            overrides[sec] = value
    if tool.optional_secrets:
        _inject_optional_secrets(tool, overrides, get_secret)
    argv, env, _confinement, temp_scratch = _prepare_plugin_launch(
        tool,
        exe,
        cwd,
        overrides,
        sandbox_runner=sandbox_runner,
        scratch=scratch,
        downloads_dir=None,
        state_dir=state_dir,
        protected=protected,
        sealed=sealed,
        allow_writes=False,
    )
    if not argv:
        return None
    try:
        try:
            proc = subprocess.run(
                argv,
                input=json.dumps(args),
                capture_output=True,
                text=True,
                timeout=min(tool.timeout, _PREVIEW_TIMEOUT),
                cwd=cwd,
                env=env,
                start_new_session=True,
            )
        except (subprocess.TimeoutExpired, OSError):
            return None
        if proc.returncode != 0:
            return None
        text = (proc.stdout or "").strip()
        return text[:_PREVIEW_MAX] if text else None
    finally:
        if temp_scratch is not None:
            temp_scratch.cleanup()


def _project_privilege_error(tool: Tool, cwd: str) -> str | None:
    """Privileged plugin capabilities are global-only and refused in project scope."""
    if tool.sandbox == "host":
        return f"project-scope tool {tool.name!r} cannot declare `sandbox: host`"
    if tool.family:
        return f"project-scope tool {tool.name!r} cannot declare `family`"
    if tool.network is not False:
        return f"project-scope tool {tool.name!r} cannot declare `network`"
    if tool.write_paths:
        return f"project-scope tool {tool.name!r} cannot declare `write_paths`"
    if tool.state_paths:
        return f"project-scope tool {tool.name!r} cannot declare `state_paths`"
    if tool.write_cwd:
        return f"project-scope tool {tool.name!r} cannot declare `write_cwd`"
    if tool.write_media:
        return f"project-scope tool {tool.name!r} cannot declare `write_media`"
    if tool.venv:
        return f"project-scope tool {tool.name!r} cannot declare `venv`"
    if tool.read_paths:
        if not cwd:
            return (
                f"project-scope tool {tool.name!r} cannot declare `read_paths` "
                "without a project cwd"
            )
        root = Path(cwd).resolve()
        for p in tool.read_paths:
            if not files.contains_fence(root, Path(p)):
                return (
                    f"project-scope tool {tool.name!r} cannot declare `read_paths` "
                    "outside the project directory"
                )
    return None


def discover(cwd: str) -> tuple[list[Tool], list[str]]:
    """All valid tools (project before global, first wins on name clash) plus a
    list of warnings for skipped invalid manifests.

    ``mutating`` is a MONOTONE FLOOR across scopes (#178 P1-3): a shadowing
    (project) manifest may RAISE a global tool to mutating, never lower it. A
    shadow that would downgrade a mutating tool to read-only — routing its
    wrapper through the ungated parallel read path — is REFUSED outright: the
    mutating manifest is kept (and stays gated by approve_tool) and the
    downgrading one is rejected with a loud warning naming both paths."""
    tools: dict[str, Tool] = {}
    warnings: list[str] = []
    for directory in tool_dirs(cwd):
        try:
            subdirs = sorted(p for p in directory.iterdir() if p.is_dir())
        except OSError:
            continue
        for sub in subdirs:
            manifest = sub / "TOOL.md"
            if not manifest.is_file():
                continue
            tool, errors = _parse_tool(manifest)
            if errors:
                warnings.extend(errors)
            elif tool is not None:
                if directory.resolve() != GLOBAL_TOOLS_DIR.resolve():
                    reason = _project_privilege_error(tool, cwd)
                    if reason:
                        warnings.append(f"{manifest}: REFUSED — {reason}")
                        continue
                existing = tools.get(tool.name)
                if existing is not None:
                    if tool.mutating and not existing.mutating:
                        # The earlier winner (project scope) declared read-only
                        # while this shadowed manifest is mutating: a warning is
                        # not a gate for a mutability downgrade, so the shadow
                        # is refused and the mutating tool survives.
                        tools[tool.name] = tool
                        warnings.append(
                            f"{existing.dir / 'TOOL.md'}: REFUSED — it shadows "
                            f"{manifest} but downgrades tool {tool.name!r} from "
                            "mutating to read-only, which would bypass the "
                            "approval gate; the mutating manifest is kept "
                            "(`mutating` is a monotone floor across scopes)"
                        )
                        continue
                    # project dirs come first, so `existing` wins and this one is
                    # shadowed. A silent shadow is a sharp edge for EXECUTABLES —
                    # doubly so when the mutability differs — so warn.
                    mut = (
                        ""
                        if existing.mutating == tool.mutating
                        else f" — and their `mutating` flags DIFFER "
                        f"({existing.mutating} vs {tool.mutating})"
                    )
                    warnings.append(
                        f"{manifest}: tool {tool.name!r} is shadowed by "
                        f"{existing.dir / 'TOOL.md'}{mut}"
                    )
                else:
                    tools[tool.name] = tool
    return list(tools.values()), warnings


def budget_warning(names: list[str]) -> str | None:
    """One-line nudge when the exposed tool count exceeds the soft TOOL_BUDGET,
    or None when within budget. ``names`` is EVERY exposed tool name (native +
    plugin — the schemas the model pays for each turn). The hint names the
    largest ``<prefix>_*`` family (e.g. "9 reminders_*"): a per-subcommand
    explosion is exactly the drift epic #141's tools-as-scalpel doctrine
    forbids, and consolidating that family is the highest-value fix. Pure and
    deterministic; behavior never changes — no tool is hidden."""
    total = len(names)
    if total <= TOOL_BUDGET:
        return None
    families: dict[str, int] = {}
    for name in names:
        prefix, sep, _ = name.partition("_")
        if sep and prefix:
            families[prefix] = families.get(prefix, 0) + 1
    hint = ""
    biggest = max(families.items(), key=lambda kv: (kv[1], kv[0]), default=None)
    if biggest is not None and biggest[1] >= 2:
        hint = f" (largest family: {biggest[1]} {biggest[0]}_* — consolidate those first)"
    return (
        f"{total} tools exposed exceeds the soft budget of {TOOL_BUDGET}; "
        f"every tool schema costs context on every turn{hint}"
    )


def preflight_check(
    cwd: str = "",
    *,
    sandbox_runner=None,
    path_env: str | None = None,
) -> list[str]:
    """Validate every installed tool manifest and prove its sandbox canary.

    Uses a minimal launchd-like PATH by default so missing owner toolchain
    resolution or broken manifests fail BEFORE `make ship` restarts `aish-web`.
    Returns a list of error strings (empty = all installed tools passed).
    """
    problems: list[str] = []
    tools, warnings = discover(cwd)
    problems.extend(warnings)
    runner = sandbox_runner if sandbox_runner is not None else sandbox.system()
    minimal_path = path_env if path_env is not None else "/usr/bin:/bin:/usr/sbin:/sbin"
    resolve_path = sandbox._augmented_plugin_path(minimal_path)
    for tool in tools:
        exe = resolve_executable(tool.dir, tool.executable, path_env=resolve_path)
        if exe is None:
            problems.append(
                f"{tool.name}: executable {tool.executable!r} could not be resolved"
            )
            continue
        if tool.sandbox == "host":
            continue
        with tempfile.TemporaryDirectory(prefix="aish-preflight-") as scratch_path:
            prep_kwargs, _media_env = _plugin_prepare_kwargs(
                tool,
                exe,
                cwd,
                scratch_path,
                allow_writes=False,
                path_env=minimal_path,
                cache=False,
            )
            confinement = runner.prepare_plugin(**prep_kwargs)
            if not confinement or isinstance(confinement, sandbox.Unavailable):
                observed = getattr(confinement, "observed", "sandbox unavailable")
                problems.append(f"{tool.name}: {observed}")
    return problems


def signature(cwd: str) -> tuple:
    """Cheap change-detector for the per-iteration rescan: the set of TOOL.md
    paths and their mtimes. Rebuild the tool list only when this moves."""
    sig = []
    for directory in tool_dirs(cwd):
        try:
            subdirs = sorted(p for p in directory.iterdir() if p.is_dir())
        except OSError:
            continue
        for sub in subdirs:
            manifest = sub / "TOOL.md"
            try:
                sig.append((str(manifest), manifest.stat().st_mtime))
            except OSError:
                continue
    return tuple(sig)
