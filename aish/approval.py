"""Conservative read-only command classification for auto-approval.

Philosophy: prompting on a safe command costs one keystroke; auto-approving
an unsafe one costs data. So this parser only approves what it positively
understands — anything ambiguous (unusual metacharacters, unknown binaries,
quoting it can't parse) falls through to the interactive prompt. False
negatives are fine; false positives are not.

Understanding is quote-aware, because `/bin/sh -c` is what runs the command:
a metacharacter inside a single-quoted argument is inert text the shell will
never act on, so refusing it buys no safety and costs every tool whose
argument is a quoted mini-language (jq, awk, find -name).

Chained commands (a | b, a && b, a || b) are split and every segment is
evaluated independently: ALL segments must be read-only or user-allowlisted
for the whole command to auto-approve.
"""

import os
import re
import shlex
import shutil
from collections.abc import Collection
from pathlib import Path

from . import paths, vocab
from .files import contains, is_sensitive_path, resolved, within_roots
from .paths import config_home


def default_allowlist() -> Path:
    """Where `a` (always allow) appends, when nothing named a path.

    Resolved at CALL time and through the one config-home knob, not bound at
    import (#390). `save_prefix` mkdir's and appends, and an append is the one
    write the suite's corpus guard cannot see — so an import-bound
    `Path.home()` made the owner's real `allow.txt` reachable from a test that
    merely drove the approval flow without naming a path.
    """
    return config_home() / "allow.txt"


def default_denylist() -> Path:
    return config_home() / "deny.txt"


# Admin-owned system bin directories. A binary invoked by absolute path from
# one of these is trusted to be the tool its bare name denotes, so it may be
# reduced to that basename for SAFE_COMMANDS / allowlist matching even when the
# directory isn't on the current PATH (issues #16, #28). Writable/untrusted dirs
# and relative paths (./gh) are deliberately excluded — they must still prompt.
# Resolved once so a symlinked trusted dir still compares equal.
_TRUSTED_BIN_DIRS = frozenset(
    os.path.realpath(d)
    for d in ("/usr/bin", "/bin", "/usr/local/bin", "/opt/homebrew/bin", "/usr/sbin", "/sbin")
)


class Blocked:
    """Approver verdict for denylisted commands: not executable through the
    model at all — only the user can run these, via the ! prefix."""

    def __init__(self, reason: str):
        self.reason = reason


class Denied:
    """Approver verdict for a refusal that carries the user's explanation
    (typed into the approval card): the action did NOT run, and the comment
    goes back to the model as direct guidance on what to do instead."""

    def __init__(self, comment: str):
        self.comment = comment


class Approved:
    """Approver verdict for an approval that carries feedback typed into the
    card: the action DID run (as `command` if the user edited it), and the
    comment goes to the model as guidance to apply now and going forward."""

    def __init__(self, comment: str, command: str | None = None):
        self.comment = comment
        self.command = command


class AlwaysForSkill:
    """Tool-card verdict for "Always for this skill" on a `use_skill` card
    (#467 slice 2c): the owner approved THIS run and asked that later runs of
    the same reviewed skill draw no card.

    Its own class rather than a flag on `Approved`, because the two must never
    be confused: `Approved` with a comment HOLDS the action, and an "Always"
    that carried a comment is answered as exactly that hold, with nothing
    recorded (#346: no grant for a run that never ran). It carries no content
    of its own — only which surface the owner answered on. What is granted is
    the offer the AGENT composed for the card (`skill_grants.Offer`), so a
    client can choose an offer and never author one."""

    def __init__(self, how: str):
        self.how = how


class Licensed:
    """Approver verdict for a tool call that ran with NO card, because a named
    policy licensed it (#377, #379). Truthy, so every gate that proceeds on an
    approval proceeds on this too; distinct from `True` so the agent knows no
    human saw the action and can tell the owner it happened — the answer the
    model writes is not a reliable channel for that."""

    def __init__(self, policy: str):
        self.policy = policy


class AutoApproved:
    """Shell approver verdict for a command that runs with NO card: the
    classifier, or a saved prefix rule, let it through (epic #462).

    Distinct from the bare string a click returns, because nobody saw this
    command, and a command nobody saw runs in aish's sandbox. `by_rule` says a
    saved prefix rule (allow.txt, or one granted for this chat) was needed —
    the one cardless case slice S1 leaves unsandboxed (Tier T, sandboxed from
    S2). It defaults to False, so a verdict that does not say otherwise is
    sandboxed: the polarity fails closed."""

    def __init__(self, command: str, by_rule: bool = False):
        self.command = command
        self.by_rule = by_rule

    def __repr__(self) -> str:
        return f"AutoApproved({self.command!r}, by_rule={self.by_rule})"

SAFE_COMMANDS = vocab.declare(
    "approval.SAFE_COMMANDS",
    languages="program names — locale-invariant",
    on_miss=vocab.FRICTION,
    structural="the root scoping and `UNSAFE_FLAGS` beside it — being ON this "
    "list is necessary and never sufficient",
    note="The one list here that is safe by CONSTRUCTION rather than by "
    "judgement: it is an allowlist, so a miss can only ever put a card in front "
    "of the owner. `approval.py`'s standing doctrine — err toward prompting — "
    "is the same statement. Its counter is therefore a use-rate and not a "
    "health check, and it is the highest-volume list in the tree.",
    entries=frozenset(
    {
        "basename",
        "cat",
        # cd is subshell-scoped (execution is stateless — a bare model cd is
        # rejected before it gets here) and its path argument still goes
        # through root scoping, so `cd <in-root-or-trusted> && ...` may
        # auto-approve when the other segments do.
        "cd",
        "column",
        "cut",
        "date",
        "df",
        "dirname",
        "du",
        "echo",
        "file",
        "find",
        "grep",
        "head",
        "id",
        "ls",
        "man",
        "md5",
        "md5sum",
        "printf",
        # `ps` is NOT here (epic #462 S1): it is setuid, the kernel refuses
        # it inside every sandbox, and a cardless command runs in one — so it
        # could only ever fail. aish's own `processes` tool answers "is X
        # running", and `ps` itself cards like any other unlisted command.
        "pwd",
        "sha256sum",
        "shasum",
        "sort",
        "stat",
        "tail",
        "tr",
        "type",
        "uname",
        "uptime",
        "wc",
        "which",
        "whoami",
    }
    ),
)

# Otherwise-safe commands with flags that write or execute.
UNSAFE_FLAGS = {
    "find": ("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprintf", "-fls"),
    "sort": ("-o", "--output"),
    "curl": (
        "-d", "--data", "--data-raw", "--data-binary", "--data-urlencode",
        "--json", "-F", "--form", "-T", "--upload-file",
        "-o", "--output", "-O", "--remote-name", "-K", "--config", "-X", "--request",
    ),
    "wget": ("-O", "--output-document", "--post-data", "--post-file", "-i", "--input-file"),
    "git": (
        "-c", "--config-env", "--exec-path", "--git-dir", "--work-tree",
        "--upload-pack", "--receive-pack", "-o", "--output",
    ),
    "sed": ("-i", "--in-place", "-f", "--file"),
    "yq": ("-i", "--inplace"),
    "qrencode": ("-o", "--output"),
    "tar": ("-C", "--directory"),
}

# Multi-subcommand CLIs that must never auto-approve on a bare 1-token prefix
# (`git`, `uv`, `gh`, …); only an explicit subcommand prefix (`git status`) is
# valid (#443).
MULTI_SUBCOMMAND_CLIS = frozenset(
    {
        "git", "gh", "uv", "uvx", "docker", "podman", "kubectl", "aws", "az",
        "gcloud", "npm", "pnpm", "yarn", "brew", "cargo", "pip", "pip3",
        "pipx", "poetry",
    }
)

# Bare tools whose arbitrary flags can read/write/upload anywhere; never grant
# a bare 1-token prefix (#443).
BARE_PREFIX_FORBIDDEN = frozenset({"sed", "curl", "wget", "yq", "qrencode", "tar"})

# Package/task runners whose prefix (`uv run`, `npx`, …) must never silently
# grant inline shell/code execution (`-c`, `-e`, or launching a bare shell/interp).
_RUNNER_PREFIXES = frozenset({"uv", "uvx", "pipx", "poetry", "npx"})

# Commands whose arguments are arbitrary code or another command. A bare-binary
# allowlist prefix on any of these would silently grant arbitrary execution, so
# such a prefix never auto-approves — only an explicitly narrower saved prefix
# (e.g. `python manage.py`, not `python`) may.
EXEC_WRAPPERS = frozenset(
    {
        "python", "python2", "python3", "bash", "sh", "zsh", "fish", "dash", "ksh",
        "perl", "ruby", "node", "deno", "bun", "php", "lua", "awk", "gawk",
        "xargs", "env", "eval", "exec", "nice", "timeout", "watch", "ssh", "make",
        "arch",
    }
)

# `arch` runs its argument under another CPU architecture, and the owner's
# `brew` alias expands to `arch -arm64 brew` before the gate. A saved bare
# `arch` prefix therefore approved every brew command — `brew install` ran with
# no card. The launched command is what gets judged; only the flags that pick
# an architecture are seen through. `-c`/`-d`/`-e` rewrite the launched
# program's environment (DYLD_INSERT_LIBRARIES), so an `arch` carrying them is
# never seen through and always prompts.
# Commands whose arguments are ANOTHER command, never a subcommand of their
# own. A rule starting with one cannot be scoped by its next word —
# `timeout 5`, `nice arch` and `sudo arch` each grant everything after them —
# so no such rule ever approves; the launch prompts (an `arch` launch is first
# reduced to what it launches, see `_canonical_tokens`).
_LAUNCHERS = frozenset(
    {"env", "xargs", "nice", "timeout", "watch", "nohup", "time", "command", "sudo",
     "stdbuf", "exec", "eval", "arch"}
)

_ARCH_SELECTORS = frozenset(
    {"-32", "-64", "-arm64", "-arm64e", "-x86_64", "-x86_64h", "-i386"}
)

# Anything enabling redirection, substitution, expansion, or sequencing we
# don't model — judged PER QUOTING CONTEXT, never on the raw string. What runs
# the command is `/bin/sh -c` (tools.run_command), so the shell's own rules are
# the only ones that decide whether a character does anything: inside single
# quotes every character is inert, inside double quotes only $ and ` still
# expand, and a backslash-escaped character is literal text — except a
# newline, which sh deletes with its backslash (split_chain refuses that pair). '&' and '|' are
# handled by the chain splitter, ';' stays forbidden unquoted. A bare '#' is
# a comment to sh but text to shlex, so `ls && echo # '<newline>rm x<newline>#'`
# read as one echo while sh ran `rm x` on its own line (2026-10-17 review); it
# fails closed wherever it stands, at the price of a card for `foo#bar`.
FORBIDDEN_CHARS = frozenset(";<>`$(){}\n#")
FORBIDDEN_IN_DOUBLE_QUOTES = frozenset("`$")

# Bytes a terminal reads as an instruction rather than as text, judged on the
# RAW string before any parsing (#382): C0 controls other than tab and newline
# (a bare newline is already in FORBIDDEN_CHARS; a quoted one is inert text the
# card shows as-is), DEL and the C1 range (0x9b is the one-byte CSI), the bidi
# controls, and the two Unicode line separators. The same set the approval
# card marks with a replacement character (#327, `cli._CARD_UNSAFE`) — an
# auto-approved command prints no card, so this is the only place the marker
# can be "seen". The only reasons such a byte exists in a command are a model
# quoting page text verbatim or an attempt to make the printed card differ
# from the recorded command; the classifier must not find out which, so it
# prompts on any of them without looking further.
_CONTROL_BYTES = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\u2028\u2029]"
)

# How the shell will treat one character.
_BARE, _ESCAPED, _SINGLE, _DOUBLE = "bare", "escaped", "single", "double"

# Inside double quotes a backslash escapes only these; before anything else it
# is a literal backslash. Matching the shell here rather than guessing keeps
# the token values identical to what the command will actually receive.
_DOUBLE_QUOTE_ESCAPES = '$`"\\\n'


class _MalformedCommand(ValueError):
    """A quote or a backslash that never closes. Everything after it means
    something different depending on how it would have closed, so callers fail
    closed rather than guess."""


def _shell_marks(command: str):
    """Yield (position, character, context) for every character the shell will
    see, where context says how it will be treated. The position indexes the
    ORIGINAL string, so a caller can slice raw text back out with its quoting
    intact."""
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if ch == "\\":
            if i + 1 >= n:
                raise _MalformedCommand("trailing backslash")
            yield i, command[i + 1], _ESCAPED
            i += 2
        elif ch == "'":
            end = command.find("'", i + 1)
            if end < 0:
                raise _MalformedCommand("unterminated single quote")
            for offset in range(i + 1, end):
                yield offset, command[offset], _SINGLE
            i = end + 1
        elif ch == '"':
            i += 1
            while True:
                if i >= n:
                    raise _MalformedCommand("unterminated double quote")
                if command[i] == '"':
                    i += 1
                    break
                if command[i] == "\\" and i + 1 < n and command[i + 1] in _DOUBLE_QUOTE_ESCAPES:
                    yield i, command[i + 1], _ESCAPED
                    i += 2
                    continue
                yield i, command[i], _DOUBLE
                i += 1
        else:
            yield i, ch, _BARE
            i += 1


def split_chain(command: str) -> list[str] | None:
    """Split on | , && , || into independently-evaluated segments.
    None means the command uses constructs we don't model — fail closed.

    Quote-aware (#265): an operator separates segments only where the shell
    would treat it as one, so the pipe inside `jq '.listings[0] | keys'` stays
    part of the argument instead of cutting the command into two fragments that
    match nothing.
    """
    try:
        marks = list(_shell_marks(command))
    except _MalformedCommand:
        return None
    segments: list[str] = []
    start = index = 0
    while index < len(marks):
        position, ch, context = marks[index]
        if context == _ESCAPED and ch == "\n":
            # A line continuation: sh deletes backslash-newline outright, bare
            # or in double quotes, while shlex keeps the newline in the word.
            # `find sub \<newline>-delete` was read as an operand `\n-delete`
            # and auto-approved; sh ran `find sub -delete` (2026-10-17 review).
            return None
        if context == _DOUBLE and ch in FORBIDDEN_IN_DOUBLE_QUOTES:
            return None
        if context != _BARE:
            index += 1
            continue
        if ch in FORBIDDEN_CHARS:
            return None
        if ch in "|&":
            doubled = index + 1 < len(marks) and marks[index + 1] == (position + 1, ch, _BARE)
            if ch == "&" and not doubled:  # stray single & = backgrounding
                return None
            segments.append(command[start:position])
            width = 2 if doubled else 1
            start = position + width
            index += width
            continue
        index += 1
    segments.append(command[start:])
    segments = [s.strip() for s in segments]
    if not segments or any(not s for s in segments):
        return None
    return segments


def _tokens_with_quoting(segment: str) -> list[tuple[str, bool]] | None:
    """(token, was_quoted) pairs. A quoted word is an ARGUMENT however
    word-shaped it looks — the distinction `suggest_prefix` needs and the one
    shlex throws away. None when the quoting doesn't parse."""
    try:
        marks = list(_shell_marks(segment))
    except _MalformedCommand:
        return None
    tokens: list[tuple[str, bool]] = []
    chars: list[str] = []
    quoted = started = False
    for _position, ch, context in marks:
        if context == _BARE and ch.isspace():
            if started:
                tokens.append(("".join(chars), quoted))
                chars, quoted, started = [], False, False
            continue
        started = True
        chars.append(ch)
        quoted = quoted or context != _BARE
    if started:
        tokens.append(("".join(chars), quoted))
    return tokens


def _has_unsafe_flag(name: str, tokens: list[str]) -> bool:
    """A write/exec flag in any spelling the program accepts. A one-letter
    flag also takes its value GLUED (`sort -o/Users/x/.zshrc`) and rides in a
    bundle (`sort -ro<path>`); both slipped past the exact-token match and
    auto-approved an overwrite of any file (epic #462). So for a one-letter
    flag, any single-dash token carrying that letter counts — a few harmless
    spellings card as well, which is the direction L3 errs in."""
    args = tokens[1:]
    for flag in UNSAFE_FLAGS.get(name, ()):
        one_letter = len(flag) == 2 and flag[0] == "-" and flag[1] != "-"
        for idx, tok in enumerate(args):
            # qrencode -o - / --output=- writes to stdout, never disk (#443).
            if name == "qrencode" and flag in ("-o", "--output"):
                if tok == "-o" and idx + 1 < len(args) and args[idx + 1] == "-":
                    continue
                if tok in ("-o-", "--output=-"):
                    continue
            if tok == flag or tok.startswith(flag + "="):
                return True
            if one_letter and tok.startswith("-") and not tok.startswith("--"):
                if flag[1] in tok[1:]:
                    return True
    return False


def _runner_exec_escape(name: str, tokens: list[str], match: str) -> bool:
    """True when a package-runner prefix (`uv run`, `npx`, …) attempts inline
    code (`-c`/`-e`) or spawns an interpreter/shell not named in `match` (#443)."""
    if name not in _RUNNER_PREFIXES:
        return False
    match_parts = match.split()
    after_prefix = tokens[len(match_parts) :]
    for tok in after_prefix:
        if tok in ("-c", "-e", "--command") or tok.startswith(("-c", "-e")):
            if tok in ("-c", "-e", "--command") or (len(tok) >= 2 and tok[:2] in ("-c", "-e")):
                return True
    if after_prefix:
        launched = after_prefix[0].rsplit("/", 1)[-1]
        if launched in EXEC_WRAPPERS and launched not in match_parts:
            return True
    return False


def _git_destructive_subcommand(tokens: list[str]) -> bool:
    """Reject destructive flags on `git branch` / `git tag` / `git push` / `git reset` /
    `git clean` even when a read/branch rule matched (#443)."""
    if len(tokens) < 2 or tokens[0] != "git":
        return False
    sub = tokens[1]
    rest = tokens[2:]
    if sub == "push" and any(t in ("-f", "--force") for t in rest):
        return True
    if sub in ("branch", "tag") and any(
        t in ("-D", "-d", "--delete", "-m", "-M", "--move", "-f", "--force") for t in rest
    ):
        return True
    if sub in ("reset", "clean") and any(
        t in ("--hard", "-f", "--force", "-x", "-d", "-fd", "-fdx") for t in rest
    ):
        return True
    return False


def prefix_rejection_reason(prefix: str) -> str:
    """Why `prefix` is too broad to store as an allowlist/profile rule, or ''."""
    words = prefix.strip().split()
    if not words:
        return "empty command prefix"
    head = words[0].rsplit("/", 1)[-1]
    if head in _LAUNCHERS:
        return f"allow prefix {prefix!r} names a launcher; name the target command instead"
    if len(words) < 2:
        if head in EXEC_WRAPPERS:
            return (
                f"allow prefix {prefix!r} is a bare interpreter; aish never "
                "auto-approves one — name the subcommand, e.g. 'python3 scripts/x.py'"
            )
        if head in (MULTI_SUBCOMMAND_CLIS | BARE_PREFIX_FORBIDDEN):
            return (
                f"allow prefix {prefix!r} is too broad; name the subcommand, e.g. "
                f"'{head} status'"
            )
    return ""


def _in_trusted_bindir(abs_path: str) -> bool:
    """True when abs_path names a binary living directly in a trusted system bin
    directory. The directory is symlink-resolved (also defusing '..'), but the
    binary itself is not, so a trusted-dir → Cellar Homebrew symlink still
    qualifies while '/opt/homebrew/bin/../../tmp/gh' does not."""
    try:
        return os.path.realpath(os.path.dirname(abs_path)) in _TRUSTED_BIN_DIRS
    except OSError:
        return False


def _resolves_to_path_binary(abs_path: str, name: str) -> bool:
    """True when abs_path is the very same file its bare `name` finds on PATH —
    so a full-path invocation of an on-PATH tool counts as the bare name."""
    on_path = shutil.which(name)
    if not on_path:
        return False
    try:
        return os.path.realpath(abs_path) == os.path.realpath(on_path)
    except OSError:
        return False


def _canonical_tokens(tokens: list[str]) -> list[str]:
    """The command as the gate judges it: an absolute path back to its bare
    name (`_bare_name`), and an `arch` launch reduced to what it launches."""
    tokens = _bare_name(tokens)
    while len(tokens) > 1 and tokens[0] == "arch":
        launched = _arch_launched(tokens[1:])
        if not launched:
            return tokens
        tokens = _bare_name(launched)
    return tokens


def _arch_launched(args: list[str]) -> list[str] | None:
    """What `arch <args>` runs, or None when a flag beyond architecture
    selection is present (or nothing is launched)."""
    i = 0
    while i < len(args):
        if args[i] in _ARCH_SELECTORS:
            i += 1
        elif args[i] == "-arch" and i + 1 < len(args):
            i += 2
        elif args[i].startswith("-"):
            return None
        else:
            break
    return args[i:] or None


def _bare_name(tokens: list[str]) -> list[str]:
    """Rewrite an absolute-path command back to its bare name so SAFE_COMMANDS
    and saved allowlist prefixes match either spelling — but only when the path
    can be trusted to name the expected binary: it lives in a trusted system bin
    directory, OR it resolves to the very same file its bare name finds on PATH.
    A path in a writable/untrusted dir, one that shadows the PATH binary, or a
    relative path (./gh) stays untouched, so it still fails closed everywhere a
    bare name is required."""
    head = os.path.expanduser(tokens[0])
    if not os.path.isabs(head):
        return tokens
    name = head.rsplit("/", 1)[-1]
    if _in_trusted_bindir(head) or _resolves_to_path_binary(head, name):
        return [name, *tokens[1:]]
    return tokens


def _segment_is_safe(segment: str) -> bool:
    try:
        tokens = shlex.split(segment)
    except ValueError:
        return False
    if not tokens:
        return False
    tokens = _canonical_tokens(tokens)
    name = tokens[0]
    # Counted here rather than at `is_read_only`, because THIS is the question
    # the list answers: one segment, one verdict. The candidate count is the
    # segment's own token count — what the classifier had in front of it.
    known = name in SAFE_COMMANDS
    vocab.note("approval.SAFE_COMMANDS", matched=known, candidates=len(tokens))
    if not known:
        return False
    return not _has_unsafe_flag(name, tokens)


def _matched_prefix(segment: str, prefixes: Collection[str]) -> str | None:
    return next((p for p in prefixes if segment == p or segment.startswith(p + " ")), None)


def _matches_prefix(segment: str, prefixes: Collection[str]) -> bool:
    return _matched_prefix(segment, prefixes) is not None


def _prefix_approves(segment: str, prefixes: Collection[str]) -> bool:
    """A user allowlist prefix auto-approves a segment only if it does not smuggle
    in a write/exec flag or resolve to an interpreter that the bare prefix would
    otherwise wave through. Fixes the hole where allow-listing a benign `find`
    (or `python`) silently granted `find -delete` / arbitrary code."""
    try:
        tokens = shlex.split(segment)
    except ValueError:
        return False
    if not tokens:
        return False
    launcher = tokens[0].rsplit("/", 1)[-1] == "arch"
    tokens = _canonical_tokens(tokens)
    # Match the raw segment first (preserves exact-string rules), then the
    # canonical spelling, so '/opt/homebrew/bin/gh pr list' still matches a
    # saved 'gh pr list' — but only because _canonical_tokens proved the path
    # is the same binary PATH would run. An `arch` launch is matched ONLY as
    # what it launches: a rule naming `arch` would grant every command.
    match = (None if launcher else _matched_prefix(segment, prefixes)) or _matched_prefix(
        shlex.join(tokens), prefixes
    )
    if match is None:
        return False
    name = tokens[0].rsplit("/", 1)[-1]
    if name in _LAUNCHERS or match.split()[0].rsplit("/", 1)[-1] in _LAUNCHERS:
        return False
    if _has_unsafe_flag(name, tokens) or _has_unsafe_flag(tokens[0], tokens):
        return False
    if _git_destructive_subcommand(tokens) or _runner_exec_escape(name, tokens, match):
        return False
    # A bare-binary prefix cannot authorize an interpreter, multi-subcommand CLI,
    # or arbitrary flag-driven tool; require at least two tokens (#443).
    if (
        name in (EXEC_WRAPPERS | MULTI_SUBCOMMAND_CLIS | BARE_PREFIX_FORBIDDEN)
        and len(match.split()) < 2
    ):
        return False
    return True


def is_read_only(command: str) -> bool:
    """True only if every chained segment is a positively-known safe command."""
    segments = split_chain(command)
    return segments is not None and all(_segment_is_safe(s) for s in segments)


def _path_candidate(token: str) -> str | None:
    """The path-like part of a token: the value of a --flag=value token, the
    token itself otherwise, None for bare flags (never paths)."""
    if token.startswith("-"):
        return token.split("=", 1)[1] if "=" in token else None
    return token


def _token_escape(token: str, cwd: str, resolved_roots: list[Path]) -> tuple[bool, Path | None]:
    """Whether a token resolves — symlinks and '..' defused — outside every
    session root. A relative token with no '~'/'..'/absolute anchor can only
    escape via a symlink, so it is resolved only when it names something on
    disk: a token naming nothing (grep patterns, command words, files yet to
    be created) can't leak anything and keeps auto-approving un-stat'ed.
    Returns (escapes, resolved target) — target is provided whenever
    resolution succeeded, also for in-root tokens, so callers can run further
    checks on it (sensitivity); it is None when the token isn't path-like or
    the escape can't be resolved (fail closed, but nothing to offer trust on)."""
    candidate = _path_candidate(token)
    if candidate is None:
        return False, None
    expanded = os.path.expanduser(candidate)
    if (
        not os.path.isabs(expanded)
        and ".." not in Path(candidate).parts
        and not os.path.lexists(os.path.join(cwd, expanded))
    ):
        return False, None
    target = resolved(candidate, cwd)
    if target is None:
        return True, None
    return not within_roots(resolved_roots, target), target


def _token_needs_prompt(token: str, cwd: str, resolved_roots: list[Path]) -> bool:
    """Escaping the roots forces a prompt; so does resolving to a path that
    commonly holds credentials (mirrors the read_file sensitivity prompt —
    `cat link-to-ssh-key` must not slip a secret through the shell path)."""
    escaped, target = _token_escape(token, cwd, resolved_roots)
    if escaped:
        return True
    return target is not None and is_sensitive_path(str(target), cwd)


def _segment_escapes_roots(segment: str, cwd: str, resolved_roots: list[Path]) -> bool:
    try:
        tokens = shlex.split(segment)
    except ValueError:
        return True
    return any(_token_needs_prompt(t, cwd, resolved_roots) for t in tokens[1:])


def paths_escape_roots(command: str, cwd: str, roots) -> bool:
    """True when the command's cwd or any path-like argument resolves outside
    every session root (symlinks defused) or onto a sensitive path — such
    commands prompt instead of auto-approving, so a read-only verb can't
    quietly pull files (or credentials) from elsewhere on the machine."""
    try:
        resolved_roots = [Path(r).resolve() for r in roots]
    except OSError:
        return True
    if not within_roots(resolved_roots, cwd):
        return True
    segments = split_chain(command)
    if segments is None:
        return True
    return any(_segment_escapes_roots(s, cwd, resolved_roots) for s in segments)


def escaping_dirs(command: str, cwd: str, roots) -> list[str]:
    """Best-effort list of directories outside every session root that the
    command's cwd or path-like arguments resolve into — what a
    'trust this directory for this session' prompt should offer. Unlike
    paths_escape_roots this is advisory display data, never a gate: escapes
    that can't be resolved to a concrete path are simply omitted."""
    dirs: list[str] = []

    def offer(target: Path) -> None:
        try:
            directory = target if target.is_dir() else target.parent
        except OSError:
            return
        if str(directory) not in dirs:
            dirs.append(str(directory))

    try:
        resolved_roots = [Path(r).resolve() for r in roots]
    except OSError:
        return []
    resolved_cwd = resolved(cwd)
    if resolved_cwd is not None and not within_roots(resolved_roots, resolved_cwd):
        offer(resolved_cwd)
    for segment in split_chain(command) or []:
        try:
            tokens = shlex.split(segment)
        except ValueError:
            continue
        for token in tokens[1:]:
            escaped, target = _token_escape(token, cwd, resolved_roots)
            if escaped and target is not None:
                offer(target)
    return dirs


def path_within(path: str, cwd: str, scratch_dir: Path) -> bool:
    """True iff `path` resolves to a location STRICTLY inside scratch_dir
    (symlinks and '..' defused). Backs auto-approval of writes into the
    ephemeral scratch workspace; the scratch dir itself and anything that
    escapes it (or can't be resolved) return False — fail closed."""
    return contains(scratch_dir, path, cwd, strict=True)


# The verbs whose every operand is a path the command creates or removes, so
# "all operands strictly inside scratch" is the whole of what they touch. A
# verb whose output path depends on its own syntax (convert, tesseract, cp)
# cannot be judged this way and stays carded.
_SCRATCH_VERBS = frozenset({"rm", "mkdir", "touch"})

# The only segments allowed to ride along with a scratch verb. They read and
# write nothing, so skipping the approver (and with it --ask-all and deny.txt)
# costs nothing. A read-only verb such as cat or grep would carry that skip to
# reads anywhere in the roots, so it stays with the approver.
_INERT_VERBS = frozenset({"echo", "true"})

# The shell, not this check, decides what a glob names: `touch <scratch>/lin*`
# resolves nothing here and then follows a symlink in scratch to wherever it
# points. Quoted or not, a glob character fails closed.
_GLOB_CHARS = frozenset("*?[")


# The flags each scratch verb may carry, every one a switch that takes no
# value. Anything else fails closed: `touch -r<path>` reads a file outside
# scratch through an attached value the operand check never sees.
_SCRATCH_FLAGS = {
    "rm": frozenset("rRidvfI"),
    "mkdir": frozenset("pv"),
    "touch": frozenset("acm"),
}
_SCRATCH_LONG_FLAGS = {
    "rm": frozenset({"--recursive", "--force", "--verbose", "--dir"}),
    "mkdir": frozenset({"--parents", "--verbose"}),
    "touch": frozenset(),
}


def _scratch_tokens(segment: str) -> list[str] | None:
    """shlex tokens, or None when a token would be read differently by the
    shell than by this check: a glob, or a leading `~` (the check expands a
    QUOTED one, which sh leaves as a literal directory under the cwd)."""
    try:
        tokens = shlex.split(segment)
    except ValueError:
        return None
    if not tokens:
        return None
    if any(_GLOB_CHARS & set(token) or token.startswith("~") for token in tokens):
        return None
    return tokens


def _is_scratch_segment(tokens: list[str], cwd: str, scratch_dir: Path) -> bool:
    """One `rm`/`mkdir`/`touch` named BARE (a path such as `./mkdir` could be
    any executable), carrying only the value-less flags in `_SCRATCH_FLAGS`,
    whose every operand resolves STRICTLY inside scratch_dir. No wrappers
    (sudo) are stripped."""
    verb = tokens[0]
    if verb not in _SCRATCH_VERBS:
        return False
    operands: list[str] = []
    flags: set[str] = set()
    longs: set[str] = set()
    after_ddash = False
    for tok in tokens[1:]:
        if not after_ddash and tok == "--":
            after_ddash = True
            continue
        if not after_ddash and tok != "-" and tok.startswith("-"):
            if tok.startswith("--"):
                longs.add(tok)
            else:
                flags.update(tok[1:])
            continue
        operands.append(tok)
    if not flags <= _SCRATCH_FLAGS[verb] or not longs <= _SCRATCH_LONG_FLAGS[verb]:
        return False
    if verb == "rm":
        recursive = bool({"r", "R"} & flags) or "--recursive" in longs
        force = "f" in flags or "--force" in longs
        if recursive and force:  # rm -rf stays denylisted, even inside scratch
            return False
    if not operands:
        return False
    return all(path_within(operand, cwd, scratch_dir) for operand in operands)


def is_scratch_housekeeping(command: str, cwd: str, scratch_dir: Path) -> bool:
    """True iff `command` is a chain of bare `rm`/`mkdir`/`touch` (at least
    one) whose every operand resolves STRICTLY inside the scratch workspace,
    optionally with `echo`/`true` segments. Fail closed on ANY ambiguity, so
    the command otherwise drops through to the normal denylist + prompt path:
    anything `split_chain` does not model (redirects, subshells, `;`, `$`,
    `#` …), control bytes, a glob character, a leading `~`, a verb given as a
    path, a flag outside `_SCRATCH_FLAGS`, `rm -rf`, a missing operand, or any
    operand resolving onto or outside the scratch dir. Operands resolve through
    every symlink (`files.resolved`), and no allowed verb can create one
    between the check and the run."""
    if _CONTROL_BYTES.search(command):
        return False
    segments = split_chain(command)
    if not segments:
        return False
    found = False
    for segment in segments:
        tokens = _scratch_tokens(segment)
        if tokens is None:
            return False
        if _is_scratch_segment(tokens, cwd, scratch_dir):
            found = True
        elif tokens[0] not in _INERT_VERBS:
            return False
    return found


def is_auto_approvable(
    command: str, prefixes: Collection[str], cwd: str | None = None, roots=None
) -> bool:
    """True if EVERY chained segment is independently read-only or matches a
    user-persisted prefix. One unvetted segment means the whole command prompts.
    When cwd/roots are given, path arguments escaping the roots also force a
    prompt — and the user allowlist never bypasses that check."""
    if _CONTROL_BYTES.search(command):
        return False
    segments = split_chain(command)
    if segments is None:
        return False
    if cwd is not None and roots and paths_escape_roots(command, cwd, roots):
        return False
    return all(_segment_is_safe(s) or _prefix_approves(s, prefixes) for s in segments)


def unvetted_segments(command: str, prefixes: Collection[str]) -> list[str]:
    """The segments that would still need a prompt — what the 'always allow'
    flow should ask about, one by one."""
    segments = split_chain(command)
    if segments is None:
        return []
    return [s for s in segments if not (_segment_is_safe(s) or _prefix_approves(s, prefixes))]


# Wrappers that don't change what the underlying command does.
_WRAPPERS = ("sudo", "nohup", "time", "command")

# The two Keychain services aish keeps. Matched as whole argv tokens, so a file
# that merely mentions one is untouched.
_KEYCHAIN_SERVICES = frozenset({"aish", "aish-signin"})

_DISKUTIL_DESTRUCTIVE = {
    "erasedisk",
    "erasevolume",
    "zerodisk",
    "reformat",
    "partitiondisk",
    "secureerase",
}

# rm with recursive+force in either order, even inside strings we can't
# fully parse (unquoted ;, subshells, ...). Fail closed on the worst one.
_RAW_RM_RF_RE = re.compile(
    r"(?:^|[;&|`$(]\s*)(?:sudo\s+)?rm\s+(?:-[a-zA-Z]*[rR][a-zA-Z]*[fF]|-[a-zA-Z]*[fF][a-zA-Z]*[rR])"
)


def _strip_wrappers(tokens: list[str]) -> list[str]:
    while tokens and tokens[0].rsplit("/", 1)[-1] in _WRAPPERS:
        tokens = tokens[1:]
    return tokens


def _flag_letters(tokens: list[str]) -> set[str]:
    letters: set[str] = set()
    for token in tokens[1:]:
        if token.startswith("-") and not token.startswith("--"):
            letters.update(token[1:])
    return letters


def _segment_deny_reason(segment: str) -> str | None:
    """Built-in denylist: command classes whose effects are not recoverable."""
    try:
        tokens = _strip_wrappers(shlex.split(segment))
    except ValueError:
        return None  # unparseable → the raw regex scan is the safety net
    if not tokens:
        return None
    name = tokens[0].rsplit("/", 1)[-1]
    flags = _flag_letters(tokens)
    longs = {t for t in tokens[1:] if t.startswith("--")}

    if name == "rm":
        recursive = bool({"r", "R"} & flags) or "--recursive" in longs
        force = "f" in flags or "--force" in longs
        if recursive and force:
            return "rm -rf: recursive force delete is unrecoverable"
    if name in ("shred", "srm"):
        return f"{name}: secure deletion is unrecoverable"
    if name == "security" and any(t.strip() in _KEYCHAIN_SERVICES for t in tokens[1:]):
        # aish's own Keychain namespaces (#142, #280). Everything else in this
        # denylist is here for being UNRECOVERABLE; this one is here for the
        # other reason a command may have no yes — reading it hands the model
        # the owner's stored passwords, which every other fence in the browser
        # exists to keep out of its context. A card would not help: the owner
        # has said he will not read one, and this is precisely the request that
        # looks reasonable in passing.
        return (
            "aish's own Keychain: reading it would put the owner's stored "
            "passwords into the model's context"
        )
    if name.startswith("mkfs"):
        return "mkfs: formatting a filesystem is unrecoverable"
    if name == "dd" and any(t.startswith("of=/dev/") for t in tokens[1:]):
        return "dd writing to a raw device is unrecoverable"
    if name == "diskutil" and len(tokens) > 1 and tokens[1].lower() in _DISKUTIL_DESTRUCTIVE:
        return "diskutil erase/partition is unrecoverable"
    if name == "git" and len(tokens) > 1:
        subcommand = next((t for t in tokens[1:] if not t.startswith("-")), "")
        if subcommand == "clean" and ("f" in flags or "--force" in longs):
            return "git clean -f deletes untracked files unrecoverably"
        if subcommand == "push" and ("--force" in longs or "f" in flags):
            if "--force-with-lease" not in longs:
                return "git push --force can destroy remote history"
    return None


# Shell sequencing/pipe operators. Unlike split_chain's FORBIDDEN_CHARS, this
# splits even when redirects or subshells are present — the denylist must
# inspect every verb, not fail open the moment it sees a metacharacter.
_DENY_SPLIT = re.compile(r"[;\n]|\|\|?|&&?")
_SHELL_NAMES = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_CMD_WRAPPERS = frozenset(
    {"env", "xargs", "nohup", "time", "command", "nice", "timeout", "sudo", "stdbuf"}
)
_FIND_EXEC_FLAGS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})


def _find_exec_commands(tokens: list[str]) -> list[str]:
    """The command(s) `find ... -exec <cmd> ... {} ;/+` would run."""
    out: list[str] = []
    i = 0
    while i < len(tokens):
        if tokens[i] in _FIND_EXEC_FLAGS:
            cmd, j = [], i + 1
            while j < len(tokens) and tokens[j] not in (";", "+"):
                if tokens[j] != "{}":
                    cmd.append(tokens[j])
                j += 1
            if cmd:
                out.append(shlex.join(cmd))
            i = j
        i += 1
    return out


def _unwrap_exec(segment: str) -> list[str]:
    """Command string(s) embedded inside an exec wrapper, so the denylist can
    see through `sh -c '...'`, `xargs rm`, `env VAR=x cmd`, `find -exec ...`."""
    try:
        tokens = shlex.split(segment)
    except ValueError:
        return []
    if not tokens:
        return []
    name = tokens[0].rsplit("/", 1)[-1]
    if name in _SHELL_NAMES and "-c" in tokens:
        idx = tokens.index("-c")
        return [tokens[idx + 1]] if idx + 1 < len(tokens) else []
    if name == "find":
        return _find_exec_commands(tokens)
    if name == "arch":  # every flag skipped, so -e/-d cannot hide the verb
        rest = tokens[1:]
        while rest and rest[0].startswith("-"):
            rest = rest[2:] if rest[0] in ("-arch", "-e", "-d") else rest[1:]
        return [shlex.join(rest)] if rest else []
    if name in _CMD_WRAPPERS:
        rest = tokens[1:]
        while rest and (rest[0].startswith("-") or (name == "env" and "=" in rest[0])):
            rest = rest[1:]
        return [shlex.join(rest)] if rest else []
    return []


def _collect_deny_segments(command: str, out: list[str], depth: int) -> None:
    if depth > 6:  # bound recursion through nested wrappers
        return
    for piece in _DENY_SPLIT.split(command):
        piece = piece.strip()
        if not piece:
            continue
        out.append(piece)
        for inner in _unwrap_exec(piece):
            _collect_deny_segments(inner, out, depth + 1)


def _deny_segments(command: str) -> list[str]:
    out: list[str] = []
    _collect_deny_segments(command, out, 0)
    return out


def check_denied(command: str, extra_prefixes: list[str] | None = None) -> str | None:
    """Reason string if the command hits the denylist, else None.
    User prefixes from deny.txt match segments the same way allow.txt does."""
    for segment in _deny_segments(command):
        reason = _segment_deny_reason(segment)
        if reason:
            return reason
        for prefix in extra_prefixes or ():
            if segment == prefix or segment.startswith(prefix + " "):
                return f"matches your denylist entry '{prefix}'"
    # Last-resort net for rm -rf hidden in forms we couldn't segment cleanly
    # (unbalanced quoting, exotic substitution).
    if _RAW_RM_RF_RE.search(command):
        return "rm -rf inside a compound command"
    return None


_DESTRUCTIVE_COMMANDS = vocab.declare(
    "approval._DESTRUCTIVE_COMMANDS",
    demanded=False,  # one ask per command, and most commands are not
    # destructive — `sudo`/`--force` mark one without this list matching
    languages="program names — locale-invariant",
    on_miss=vocab.BREAKS,
    structural="none, and none is needed — the GATE is `check_denied` and the "
    "approval card itself, neither of which consults this list",
    note="ADVISORY ONLY: it decides whether the prompt carries a red "
    "'destructive' marker, never whether the command runs. So a miss removes a "
    "warning from a card the owner still has to approve — it permits nothing, "
    "and it costs no friction either. The counter is the only thing that would "
    "say it had stopped firing.",
    entries={
    "chmod",
    "chown",
    "dd",
    "kill",
    "killall",
    "launchctl",
    "mv",
    "pkill",
    "reboot",
    "rm",
    "shutdown",
    "truncate",
    },
)


def looks_destructive(command: str) -> bool:
    """Whether to show the red warning at the prompt — advisory only, never a
    substitute for the gate. Keyed on command VERBS (rm, mv, kill, sudo, …),
    NOT on redirects: `2>/dev/null` and a `>` inside a quoted awk/sed program
    are not destructive, and flagging them just breeds approval fatigue."""
    verdict, by_list, verbs = _destructive_verdict(command)
    # One consultation per COMMAND, not per segment, so a pipeline does not read
    # as ten questions; `verbs` is how many command verbs the scan actually got
    # to look at. `by_list` and not `verdict`: `sudo` and `--force` mark a
    # command destructive without this list matching anything, and folding them
    # in would credit the list with catches it did not make.
    vocab.note("approval._DESTRUCTIVE_COMMANDS", matched=by_list, candidates=verbs)
    return verdict


def _destructive_verdict(command: str) -> tuple[bool, bool, int]:
    """(destructive, the LIST said so, how many verbs were examined).

    Split out from `looks_destructive` so the counter can tell the list's own
    catches apart from the two tests beside it, without a flag threaded through
    the loop."""
    verbs = 0
    for segment in _deny_segments(command):
        try:
            tokens = shlex.split(segment)
        except ValueError:
            continue  # can't parse → don't cry wolf
        if tokens and tokens[0].rsplit("/", 1)[-1] == "sudo":
            return True, False, verbs
        tokens = _strip_wrappers(tokens)
        if not tokens:
            continue
        verbs += 1
        name = tokens[0].rsplit("/", 1)[-1]
        if name in _DESTRUCTIVE_COMMANDS:
            return True, True, verbs
        if "--force" in tokens[1:]:  # explicit only; bare -f means "file" too often
            return True, False, verbs
    return False, False, verbs


# CLIs whose static command path nests deeper than one subcommand level:
# how many tokens after the binary can belong to the path ('gh issue create'
# = 2). A ceiling, not a fill — collection still stops at the first flag or
# dynamic-looking argument. Unlisted tools keep one level ('git status').
SUBCOMMAND_DEPTH = {
    "aws": 2,       # aws s3 ls
    "az": 2,
    "docker": 2,    # docker compose up
    "gcloud": 3,    # gcloud compute instances list
    "gh": 2,        # gh issue create
    "kubectl": 2,   # kubectl get pods
    "npm": 2,       # npm run dev
    "pnpm": 2,
    "podman": 2,
    "uv": 2,        # uv pip install
    "yarn": 2,
}

# A token that can be part of a command path: word-ish, no '/', '=', or
# leading '-'/'.'  — flags, paths, and KEY=value assignments are dynamic
# arguments, not subcommands. Interior dots stay allowed so an exec-wrapper
# script name ('python manage.py') still scopes the rule.
_SUBCOMMAND_WORD = re.compile(r"^[A-Za-z0-9][\w.-]*$")


def suggest_prefix(segment: str) -> str:
    """Default 'always allow' rule: the static command path — the binary's
    basename plus its subcommand words ('gh issue create'), stopping at the
    first flag or dynamic argument. Scopes the rule to a subcommand instead
    of a whole binary, so allowlisting 'gh issue create' never waves through
    'gh repo delete'.

    A QUOTED word is an argument however word-shaped it looks, so it never
    becomes part of the rule: `jq 'keys' data.json` suggests `jq`, not the
    per-invocation `jq keys` that would need re-approving on the next filter.
    """
    quoted_tokens = _tokens_with_quoting(segment)
    if quoted_tokens is None:  # unparseable quoting — best effort, still asked
        quoted_tokens = [(word, False) for word in segment.split()]
    if not quoted_tokens:
        return segment.strip()
    if quoted_tokens[0][0].rsplit("/", 1)[-1] == "arch":
        # Offer the launched command, the only spelling the gate matches.
        plain = [token for token, _ in quoted_tokens]
        launched = len(_canonical_tokens(plain))
        if launched < len(plain):
            quoted_tokens = quoted_tokens[len(plain) - launched :]
    binary = quoted_tokens[0][0].rsplit("/", 1)[-1]
    parts = [binary]
    for token, was_quoted in quoted_tokens[1 : 1 + SUBCOMMAND_DEPTH.get(binary, 1)]:
        if was_quoted or not _SUBCOMMAND_WORD.match(token):
            break
        parts.append(token)
    return " ".join(parts)


def prefix_suggestions(command: str, prefixes: Collection[str]) -> list[str]:
    """The 'always allow' / 'allow this session' rules to offer for a command
    that prompted — EMPTY when no rule could ever silence it.

    A command the parser cannot model is refused BEFORE the allowlist is
    consulted, and so is one whose paths escape the session roots. Offering
    'Always' there promises something the gate will not honour, and the prefix
    it derives from an unparsed command is junk that lands in allow.txt
    forever: `jq '.listings[0] | keys' f.json` was cut inside its own filter
    and saved a rule named `keys'` (#265). Both callers show the buttons only
    when this returns something.
    """
    if _CONTROL_BYTES.search(command) or split_chain(command) is None:
        return []
    suggestions = []
    for segment in unvetted_segments(command, prefixes):
        prefix = suggest_prefix(segment)
        if not prefix_rejection_reason(prefix):
            suggestions.append(prefix)
    return suggestions


def load_prefixes(path: Path) -> list[str]:
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return []
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def save_prefix(path: Path, prefix: str) -> None:
    prefix = prefix.strip()
    if not prefix or prefix in load_prefixes(path):
        return
    paths.ensure_private_dir(path.parent)
    with open(
        path, "a", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600)
    ) as fh:
        fh.write(prefix + "\n")
    try:
        if path.stat().st_mode & 0o077:
            os.chmod(path, 0o600)
    except OSError:
        pass
