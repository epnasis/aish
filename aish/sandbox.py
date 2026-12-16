"""The kernel boundary for commands nobody approved (epic #462, slice S1).

A cardless shell command used to be decided by the classifier in
`approval.py` alone, and the classifier kept losing: `sort -o<file>` wrote
anywhere, `man -P "<cmd>" ls` ran anything, `cat .en*` read a secret the gate
had refused to read by name. Every command the classifier lets through without
a card (Tier R) now runs under one macOS Seatbelt profile, applied by
`sandbox-exec`, enforced by the kernel whatever the command line turns out to
mean. The classifier still decides card or no card; it stops being the thing
that holds the line.

What the Tier R profile allows, and nothing more:

- **exec** — only the programs on an exact-path list: the shell the command
  line runs in, and the binaries of the classifier's read-only commands as the
  command's own PATH resolves them. Never an interpreter (`INTERPRETERS`), never
  a script (its interpreter would have to be listed), never a setuid program
  (the kernel refuses those inside a sandbox anyway).
- **read** — everything outside the owner's home tree and the shared temp
  dirs, as before; under them, only this chat's roots and its scratch. aish's
  own state and config trees stay closed even under a trusted root (they hold
  every chat), and files that commonly hold secrets are closed everywhere —
  the same names `files.is_sensitive_path` cards for, enforced after the shell
  has expanded the glob, which is exactly where the classifier could not see.
- **write** — the chat's scratch and the terminal devices, nothing else. The
  project is read-only.
- **no network, no Apple events, no signals** beyond the command's own process
  group, and **mach services** only from a short measured list.

Two facts are recorded per run, both from the KERNEL: what it refused, read
from the system log by a per-run nonce the profile tags every denial with
(`(with message …)`), and nothing else — a sandboxed process can write user
log lines, so `process == "kernel"` is part of the query. The kernel collapses
repeats and drops lines under a flood, so the record is a SAMPLE and says so.

Tier S (epic #467 slice 2b) is the same shape for a third-party skill's
runner (`render_skill_profile`, `SkillConfinement`): the owner's files closed
and reopened only for what `use_skill` named (system and world-readable trees
stay readable, as in Tier R), one interpreter added to the exec list, and no card
anywhere — its caller refuses to run at all when it is unavailable.

The subagent tier (`docs/subagents.md`; `prepare_subagent`,
`SubagentConfinement`) is Tier R's profile itself, with a subagent run's own
scratch as the only writable tree, git added to the exec list when one starts
inside it, and an environment in which read-only git works without the owner's
config — and, like Tier S, no card anywhere.

Fail closed: no `sandbox-exec`, a profile that does not apply, or a canary
that writes where it must not ⇒ `Unavailable`, and the caller cards (attended)
or refuses (unattended). The state is never inferred from an exit code — 65
and 71 are what both a broken profile and an ordinary command can return.
"""

from __future__ import annotations

import os
import re
import secrets as _random
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
LOG_TOOL = "/usr/bin/log"
SHELL = "/bin/sh"
# What macOS's /bin/sh launcher execs: the shell named here (bash unless the
# owner changed it). It has to be on the exec list or no command line runs.
SH_SELECTOR = "/private/var/select/sh"

# Interpreters and launchers are never on the exec list, whatever a future
# read-only list names: each can run arbitrary code or another program, and the
# list is the only thing standing between a cardless command and that. Shells
# are the exception that makes a command line possible at all; they cannot
# load code the profile does not let them map (see `MAPPABLE`).
INTERPRETERS = frozenset(
    {
        "perl", "python", "python2", "python3", "ruby", "node", "deno", "bun",
        "php", "lua", "awk", "gawk", "nawk", "env", "xargs", "osascript",
        "launchctl", "open", "less", "more", "most", "vi", "vim", "nvim", "man",
        "sudo", "arch", "nice", "timeout", "nohup", "script", "expect", "tclsh",
        "swift", "osacompile", "jsc", "zsh", "ksh", "tcsh", "csh", "fish", "dash",
    }
)

# Left off the exec list because inside the sandbox they would answer WRONG
# with nothing recorded: `/usr/bin/which` asks access(X_OK), and the kernel
# answers "not executable" for every program off the exec list without
# logging a denial — measured 2026-10-26, `which node` exited 1 with node
# installed and no kernel line. Refused at exec instead, which IS recorded,
# so the model is told and can use the shell's own `command -v`, which reads
# the file mode and was measured to answer correctly.
UNTRUTHFUL_INSIDE = frozenset({"which"})

# Toolchain binaries allowed inside the isolated Workspace Sandbox (#462): the real
# project is read/write-denied and network is denied, so these operate only on
# the ephemeral workspace clone + scratch. Never launchctl/sudo/osascript/curl/ssh.
WORKSPACE_TOOLCHAIN_PROGRAMS = (
    "python", "python3", "pytest", "ruff", "mypy", "uv", "node", "npm", "npx", "make",
)

# Exit/output indicators that a failed command may have hit a Seatbelt denial and
# therefore warrants the delayed synchronous second `log show` read before return.
_PERMISSION_OUTPUT_RE = re.compile(
    r"(?i)(operation not permitted|permission denied|not permitted|sandbox|"
    r"killed:\s*9|bad interpreter|could not resolve host|failed to connect|"
    r"connection refused|network is unreachable|socket\.gaierror|nodename nor servname)"
)


def might_be_sandbox_refusal(exit_code: int | None, output: str = "") -> bool:
    """True when a command failure looks like a kernel exec/permission refusal."""
    if exit_code in (126, 127):
        return True
    return bool(output and _PERMISSION_OUTPUT_RE.search(output))


def read_failed_refusals(
    confinement: object, exit_code: int | None, output: str = ""
) -> RefusalReport:
    """Read refusals after a failed command, skipping the blocking 0.5s reread on normal misses."""
    if isinstance(confinement, Confinement):
        return confinement.refusals(
            exit_code=exit_code,
            reread=might_be_sandbox_refusal(exit_code, output),
        )
    return confinement.refusals(exit_code=exit_code)  # type: ignore[attr-defined]


# The scratch-workspace verbs (`approval.is_scratch_housekeeping`) run
# cardless too, so they run here: the profile lets them write only to scratch.
HOUSEKEEPING_PROGRAMS = ("mkdir", "touch", "rm", "true", "echo")

# Writable besides scratch. /dev/tty and /dev/dtracehelper are opened by
# ordinary programs at start-up (measured: bash and sort, 2026-10-26).
WRITABLE_DEVICES = ("/dev/null", "/dev/zero", "/dev/tty", "/dev/dtracehelper",
                    "/dev/stdout", "/dev/stderr")

# Closed to reading unless a root or the scratch reopens a part of them: the
# home tree (and every other user's), external volumes, and the shared temp
# dirs where other programs leave their working files.
CLOSED_TO_READ = ("/Users", "/Volumes", "/private/tmp", "/private/var/folders")

# Where code may be mapped executable from. Bash's `enable -f` and zsh's
# `zmodload` load a shared object; outside these trees nothing can be mapped,
# so a library written to scratch or shipped in a project cannot be loaded.
MAPPABLE = ("/System", "/usr/lib", "/usr/libexec", "/Library/Apple",
            "/private/var/db/dyld", "/Library/Preferences/Logging")

# Additional exec and dylib trees for owner-installed plugin wrappers (not LLM shell).
PLUGIN_EXEC_TREES = (
    "/bin", "/usr", "/sbin", "/System", "/Library", "/opt", "/Applications",
    "/private/var/select",
)
PLUGIN_MAP_TREES = (*MAPPABLE, "/opt", "/usr", "/Library")

# Mach services a read-only command was measured to need (2026-10-26, the
# corpus replay in docs/sandbox.md): name lookups (`id`, `whoami`), the
# notification centre libSystem checks in at start-up, and logging.
MACH_SERVICES = (
    "com.apple.system.notification_center",
    "com.apple.system.opendirectoryd.libinfo",
    "com.apple.system.opendirectoryd.membership",
    "com.apple.logd",
    "com.apple.system.logger",
    "com.apple.diagnosticd",
)
NETWORK_MACH_SERVICES = (
    "com.apple.dnssd.service",
    "com.apple.SystemConfiguration.configd",
    "com.apple.SystemConfiguration.DNSConfiguration",
    "com.apple.trustd",
    "com.apple.trustd.agent",
    "com.apple.SecurityServer",
)

# Environment a sandboxed command inherits. Everything else — tokens, keys,
# SSH_AUTH_SOCK, DYLD_*/LD_* — is dropped by construction (an allow-list, so a
# new secret variable is dropped without anyone naming it).
PASSED_ENV = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "USER", "LOGNAME",
              "SHELL", "COLUMNS", "LINES", "TZ")

REFUSAL_SAMPLE_MAX = 20
TARGET_CHARS = 300
CANARY_TIMEOUT_S = 10
LOG_TIMEOUT_S = 10
REREAD_DELAY_S = 0.5


class Unavailable:
    """The sandbox cannot run commands here, and what was OBSERVED that says
    so. Falsy, so `if confinement:` reads naturally."""

    def __init__(self, observed: str):
        self.observed = observed

    def __bool__(self) -> bool:
        return False

    def __repr__(self) -> str:
        return f"Unavailable({self.observed!r})"


@dataclass(frozen=True)
class Refusal:
    """One kernel denial line: which process, which operation, on what."""

    process: str
    operation: str
    target: str

    def as_record(self) -> dict:
        return {"process": self.process, "op": self.operation, "target": self.target}


@dataclass
class RefusalReport:
    """What the kernel log said about one run. `read_error` is set when the
    log could not be read at all — then nothing is known either way."""

    refusals: list[Refusal] = field(default_factory=list)
    seen: int = 0
    read_error: str = ""
    log_ms: int = 0
    reads: int = 1

    def as_record(self) -> dict:
        record: dict = {
            "refused": [r.as_record() for r in self.refusals],
            "refused_seen": self.seen,
            "sample": True,
            "log_ms": self.log_ms,
            "log_reads": self.reads,
        }
        if self.read_error:
            record["log_error"] = self.read_error
        return record


@dataclass(frozen=True)
class WorkspacePaths:
    """Resolved inputs for the isolated Workspace Sandbox (#462)."""

    work: str
    scratch: str
    root: str
    venv_dir: str = ""
    root_venv_dir: str = ""
    venv_interpreter: str = ""
    venv_prefix: str = ""
    bin_dir: str = ""
    git: str = ""
    protected: tuple[str, ...] = ()
    sealed: tuple[str, ...] = ()


def workspace_paths(
    work: os.PathLike | str,
    scratch: os.PathLike | str,
    root: os.PathLike | str,
    *,
    bin_dir: os.PathLike | str = "",
    git: str = "",
    protected: Iterable[os.PathLike | str] = (),
    sealed: Iterable[os.PathLike | str] = (),
) -> WorkspacePaths:
    from . import skill_env

    real_work = _real(work)
    real_root = _real(root)
    real_scratch = _real(scratch)
    venv_dir = ""
    root_venv_dir = ""
    venv_interpreter = ""
    venv_prefix = ""
    candidate_venv = Path(real_work) / ".venv"
    root_venv = Path(real_root) / ".venv"
    if candidate_venv.is_dir():
        venv_dir = _real(candidate_venv)
        loc = skill_env.locate_venv(candidate_venv)
        if not isinstance(loc, str) and loc is not None:
            venv_interpreter = loc.interpreter
            venv_prefix = loc.prefix
    if root_venv.is_dir():
        root_venv_dir = _real(root_venv)
        if not venv_interpreter:
            loc = skill_env.locate_venv(root_venv)
            if not isinstance(loc, str) and loc is not None:
                venv_interpreter = loc.interpreter
                venv_prefix = loc.prefix
    return WorkspacePaths(
        work=real_work,
        scratch=real_scratch,
        root=real_root,
        venv_dir=venv_dir,
        root_venv_dir=root_venv_dir,
        venv_interpreter=venv_interpreter,
        venv_prefix=venv_prefix,
        bin_dir=_real(bin_dir) if bin_dir else "",
        git=git,
        protected=tuple(dict.fromkeys(_real(p) for p in protected if p)),
        sealed=tuple(dict.fromkeys(_real(p) for p in sealed if p)),
    )


def workspace_exec_allow_list(names: Iterable[str], path_env: str) -> tuple[str, ...]:
    """Resolve `WORKSPACE_TOOLCHAIN_PROGRAMS` for `workspace_policy` cleanly."""
    allowed: list[str] = []
    for name in sorted(set(names)):
        if name in INTERPRETERS - {"python", "python3", "node"}:
            continue
        found = shutil.which(name, path=path_env)
        if not found:
            continue
        real = _real(found)
        if _is_privileged(real):
            continue
        allowed.append(real)
        if real != found:
            allowed.append(found)
    return tuple(dict.fromkeys(allowed))


def _python_install_prefixes(exec_literals: Iterable[str]) -> tuple[str, ...]:
    """Installation prefixes (stdlib/libpython) for resolved Python binaries."""
    owner_home = _real(Path.home())
    prefixes: list[str] = []
    for raw in exec_literals:
        p = Path(_real(raw))
        prefix = ""
        for fw in ("Python.framework", "Python3.framework"):
            if fw in p.parts:
                idx = p.parts.index(fw)
                # .../Python.framework/Versions/<ver>/...
                if idx + 2 < len(p.parts) and p.parts[idx + 1] == "Versions":
                    prefix = _real(Path(*p.parts[: idx + 3]))
                    break
        if not prefix and p.name.lower().startswith("python") and p.parent.name == "bin":
            prefix = _real(p.parent.parent)
        if not prefix:
            continue
        # Never open /, /Users, /Volumes, or $HOME itself as a readable prefix.
        if prefix in ("/", "/Users", "/Volumes") or (owner_home + "/").startswith(
            prefix.rstrip("/") + "/"
        ):
            continue
        if (Path(prefix) / "lib").is_dir() or (Path(prefix) / "Headers").is_dir():
            prefixes.append(prefix)
    return tuple(dict.fromkeys(prefixes))


_PLUGIN_FALLBACK_BIN_DIRS = (
    os.path.join("~", ".local", "bin"),
    "/opt/homebrew/bin",
)


def _augmented_plugin_path(
    path_env: str | None = None,
    allowed_venvs: Iterable[str] = (),
) -> str:
    """Ensure `~/.local/bin` and `/opt/homebrew/bin` sit ahead of `/usr/bin`.

    Entries already before `/usr/bin` keep priority; fallback dirs are inserted
    immediately before `/usr/bin` (and moved if they sat after it) so Apple's
    `/usr/bin/python3` xcrun stub never shadows the owner's Python. Foreign
    virtualenv `bin/` entries (e.g. aish's own `.venv/bin` injected by `uv run`)
    are stripped unless explicitly declared via `allowed_venvs`, because
    Seatbelt denies reading an undeclared `pyvenv.cfg`.
    """
    base = os.environ.get("PATH", "") if path_env is None else path_env
    base = _strip_foreign_venvs(base, allowed_venvs)
    existing = [p for p in base.split(os.pathsep) if p]
    fallbacks = [
        os.path.expanduser(raw)
        for raw in _PLUGIN_FALLBACK_BIN_DIRS
        if os.path.isdir(os.path.expanduser(raw))
    ]
    fallback_set = set(fallbacks)
    if "/usr/bin" not in existing:
        head = [p for p in existing if p not in fallback_set]
        seen = set(head)
        for cand in fallbacks:
            if cand not in seen:
                head.append(cand)
                seen.add(cand)
        return os.pathsep.join(head)
    usr_idx = existing.index("/usr/bin")
    before = existing[:usr_idx]
    after = [p for p in existing[usr_idx:] if p not in fallback_set]
    before_set = set(before)
    inserted = [cand for cand in fallbacks if cand not in before_set]
    return os.pathsep.join([*before, *inserted, *after])


def _shebang_program(exe: str) -> tuple[str, bool]:
    """Return (resolved_program, is_env_lookup) from a script's `#!` line."""
    try:
        with open(exe, "rb") as fh:
            head = fh.read(512)
    except OSError:
        return "", False
    if not head.startswith(b"#!"):
        return "", False
    first_line = head.splitlines()[0][2:].decode("utf-8", "replace").strip()
    if not first_line:
        return "", False
    try:
        tokens = shlex.split(first_line)
    except ValueError:
        tokens = first_line.split()
    if not tokens:
        return "", False
    if os.path.basename(tokens[0]) != "env":
        return tokens[0], False
    for tok in tokens[1:]:
        if tok == "-S" or tok.startswith("-"):
            continue
        if "=" in tok and not tok.startswith("/"):
            continue
        return tok, True
    return "", False


def resolve_plugin_runtime(
    exec_literals: Iterable[str],
    *,
    venv_dir: str = "",
    path_env: str | None = None,
) -> tuple[
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    str,
    tuple[str, ...],
    tuple[str, ...],
]:
    """Resolve interpreter, prefix, and static venv boundaries for a plugin.

    Returns ``(extra_exec, extra_read, extra_map, interpreter, extra_bin_dirs, extra_ca)``.
    Raises ``ValueError`` when a declared ``venv_dir`` cannot be safely located.
    """
    from . import skill_env

    search_path = _augmented_plugin_path(
        path_env, allowed_venvs=(venv_dir,) if venv_dir else ()
    )
    extra_exec: list[str] = []
    extra_read: list[str] = []
    extra_map: list[str] = []
    extra_bin_dirs: list[str] = []
    extra_ca: list[str] = []
    interpreter = ""

    if venv_dir:
        loc = skill_env.locate_venv(Path(venv_dir))
        if loc is None:
            raise ValueError(f"plugin venv not found at {venv_dir}")
        if isinstance(loc, str):
            raise ValueError(loc)
        venv_real = _real(loc.dir)
        venv_bin = _real(Path(loc.dir) / "bin")
        extra_exec.append(loc.interpreter)
        if os.path.isdir(venv_bin):
            extra_bin_dirs.append(venv_bin)
        extra_read.extend([venv_real, loc.prefix])
        extra_map.extend([venv_real, loc.prefix])
        for ca in Path(venv_real).glob("lib/python*/site-packages/certifi/cacert.pem"):
            if ca.is_file():
                extra_ca.append(_real(ca))
        interpreter = loc.interpreter

    py_bins: list[str] = []
    for exe in exec_literals:
        prog, is_env = _shebang_program(exe)
        if not prog:
            continue
        if is_env and "/" not in prog:
            found = shutil.which(prog, path=search_path)
        elif os.path.isabs(prog):
            found = prog
        else:
            continue
        if not found or not os.path.exists(found):
            continue
        real_prog = _real(found)
        if _is_privileged(real_prog):
            continue
        extra_exec.append(real_prog)
        if real_prog != found:
            extra_exec.append(found)
        if os.path.basename(real_prog).lower().startswith("python"):
            py_bins.append(real_prog)
            if not interpreter:
                interpreter = real_prog

    if py_bins:
        prefixes = _python_install_prefixes(py_bins)
        extra_read.extend(prefixes)
        extra_map.extend(prefixes)

    return (
        tuple(dict.fromkeys(extra_exec)),
        tuple(dict.fromkeys(extra_read)),
        tuple(dict.fromkeys(extra_map)),
        interpreter,
        tuple(dict.fromkeys(extra_bin_dirs)),
        tuple(dict.fromkeys(extra_ca)),
    )


def workspace_policy(paths: WorkspacePaths, exec_list: Iterable[str]) -> SandboxPolicy:
    """Build SandboxPolicy for the isolated Workspace Sandbox (writes to clone + scratch only)."""
    exec_literals = list(exec_list)
    if paths.venv_interpreter:
        exec_literals.append(paths.venv_interpreter)
    py_prefixes = _python_install_prefixes(exec_literals)
    # Keep `py_prefixes` in read_trees + map_trees only; putting `<prefix>/bin`
    # into exec_trees when python resolves in `/usr/bin` would open all of `/usr/bin`.
    exec_trees = tuple(
        dict.fromkeys(
            p for p in (
                os.path.join(paths.venv_dir, "bin") if paths.venv_dir else "",
                os.path.join(paths.root_venv_dir, "bin") if paths.root_venv_dir else "",
                os.path.join(paths.venv_prefix, "bin") if paths.venv_prefix else "",
            )
            if p
        )
    )
    map_trees = tuple(
        dict.fromkeys(
            p for p in (
                *PLUGIN_MAP_TREES,
                paths.venv_dir,
                paths.root_venv_dir,
                paths.venv_prefix,
                *py_prefixes,
            )
            if p
        )
    )
    read_trees = tuple(
        dict.fromkeys(
            p for p in (
                paths.work,
                paths.scratch,
                paths.bin_dir,
                paths.venv_dir,
                paths.root_venv_dir,
                paths.venv_prefix,
                *py_prefixes,
            )
            if p
        )
    )
    read_literals = tuple(dict.fromkeys(p for p in exec_literals if p.startswith("/Users/")))
    protected = tuple(dict.fromkeys((paths.root, *paths.protected)))
    return SandboxPolicy(
        tier="workspace",
        scratch=paths.scratch,
        exec_literals=tuple(dict.fromkeys(exec_literals)),
        exec_trees=exec_trees,
        map_trees=map_trees,
        write_trees=(paths.work, paths.scratch),
        read_trees=read_trees,
        read_literals=read_literals,
        protected_trees=protected,
        sealed_trees=paths.sealed,
        deny_sensitive=True,
        allow_network=False,
    )


def render_workspace_profile(paths: WorkspacePaths, exec_list: Iterable[str]) -> str:
    """Compile WorkspacePaths into a Seatbelt profile with `NONCE_SLOT`."""
    return render_policy(workspace_policy(paths, exec_list))


def _strip_foreign_venvs(path_env: str, allowed_venvs: Iterable[str] = ()) -> str:
    """Drop ambient virtualenv `bin/` entries outside the cloned/real project venv."""
    allowed = {_real(v) for v in allowed_venvs if v}
    kept: list[str] = []
    for entry in path_env.split(":"):
        if not entry:
            continue
        parent = Path(entry).parent
        if (parent / "pyvenv.cfg").is_file() and _real(parent) not in allowed:
            continue
        kept.append(entry)
    return ":".join(kept)


def workspace_env_vars(
    paths: WorkspacePaths, source: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Environment for commands inside the isolated workspace clone."""
    env = clean_env(paths.scratch, source)
    env["HOME"] = paths.scratch
    clean_path = _strip_foreign_venvs(
        env.get("PATH", ""), (paths.venv_dir, paths.root_venv_dir)
    )
    path_parts = [p for p in (
        os.path.join(paths.venv_dir, "bin") if paths.venv_dir else "",
        paths.bin_dir,
        clean_path,
    ) if p]
    env["PATH"] = ":".join(path_parts)
    if paths.venv_dir:
        env["VIRTUAL_ENV"] = paths.venv_dir
    else:
        env.pop("VIRTUAL_ENV", None)
    env.update({
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_PAGER": "cat",
        "PAGER": "cat",
        "GIT_TERMINAL_PROMPT": "0",
        "XDG_CONFIG_HOME": os.path.join(paths.scratch, ".config"),
    })
    return env


@dataclass(frozen=True)
class ProfilePaths:
    """The per-chat inputs of the profile, every one already resolved."""

    roots: tuple[str, ...]
    scratch: str
    protected: tuple[str, ...]  # aish's own trees: closed even under a root
    # Closed after every reopen, so no root can hand them out — the entity
    # files (slice 2), which a root reopening the whole state dir would.
    sealed: tuple[str, ...] = ()


def _real(path: os.PathLike | str) -> str:
    return os.path.realpath(os.path.expanduser(str(path)))


def profile_paths(
    roots: Iterable[os.PathLike | str],
    scratch: os.PathLike | str,
    protected: Iterable[os.PathLike | str] = (),
    sealed: Iterable[os.PathLike | str] = (),
) -> ProfilePaths:
    return ProfilePaths(
        roots=tuple(dict.fromkeys(_real(r) for r in roots)),
        scratch=_real(scratch),
        protected=tuple(dict.fromkeys(_real(p) for p in protected)),
        sealed=tuple(dict.fromkeys(_real(p) for p in sealed)),
    )


GIT_PROBE_FAILED = "the sandbox canary could not start git inside the profile"


def _nonempty(path: str) -> bool:
    try:
        return os.path.getsize(path) > 0
    except OSError:
        return False


def _is_script(path: str) -> bool:
    try:
        with open(path, "rb") as handle:
            return handle.read(2) == b"#!"
    except OSError:
        return True  # unreadable: never list what cannot be inspected


def _is_privileged(path: str) -> bool:
    try:
        mode = os.stat(path).st_mode
    except OSError:
        return True
    return bool(mode & (stat.S_ISUID | stat.S_ISGID))


def exec_allow_list(names: Iterable[str], path_env: str) -> tuple[str, ...]:
    """The exact binaries a Tier R command may start: `/bin/sh`, what it
    execs, and each name as `path_env` resolves it — symlinks resolved,
    because the kernel matches the real path. A name that resolves to a
    script, a setuid/setgid file or an interpreter is left OFF: that command
    is then refused by the kernel and the model is told it may ask for a card.
    """
    allowed: list[str] = [SHELL]
    selected = _real(SH_SELECTOR)
    if os.path.basename(selected) in {"bash", "sh", "zsh", "dash"}:
        allowed.append(selected)
    allowed.append(_real(SHELL))
    for name in sorted(set(names)):
        if name in INTERPRETERS or name in UNTRUTHFUL_INSIDE:
            continue
        found = shutil.which(name, path=path_env)
        if not found:
            continue
        real = _real(found)
        if os.path.basename(real) in INTERPRETERS:
            continue
        if _is_script(real) or _is_privileged(real):
            continue
        allowed.append(real)
    return tuple(dict.fromkeys(allowed))


def _sbpl_string(text: str) -> str:
    """A path as an SBPL string literal. Control characters cannot be spelled
    safely in a profile, so a path holding one makes the profile unbuildable —
    the caller then fails closed rather than guessing an escape."""
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise ValueError(f"path holds a control character: {text!r}")
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _ci(word: str) -> str:
    """`word` as a case-insensitive SBPL regex fragment."""
    out = []
    for ch in word:
        if ch.isalpha():
            out.append(f"[{ch.lower()}{ch.upper()}]")
        elif ch.isalnum() or ch in "_-":
            out.append(ch)
        else:
            out.append("\\" + ch)
    return "".join(out)


def sensitive_regexes() -> tuple[str, ...]:
    """`files.is_sensitive_path` as kernel rules: the same three lists, read
    from the module that owns them so the two can never disagree."""
    from . import files

    dirs = "|".join(_ci(d) for d in sorted(files._SENSITIVE_DIRS))
    names = "|".join(_ci(n) for n in sorted(files._SENSITIVE_NAMES))
    suffixes = "|".join(_ci(s.lstrip(".")) for s in files._SENSITIVE_SUFFIXES)
    return (
        f"/({dirs})(/|$)",
        f"/({names})$",
        f"/{_ci('.env')}[^/]*$",
        f"\\.({suffixes})$",
    )


NONCE_SLOT = "@@NONCE@@"


@dataclass(frozen=True)
class SandboxPolicy:
    """OS-independent capability policy compiled by a SandboxBackend."""

    tier: str
    scratch: str
    exec_literals: tuple[str, ...] = ()
    exec_trees: tuple[str, ...] = ()
    map_trees: tuple[str, ...] = MAPPABLE
    write_trees: tuple[str, ...] = ()
    deny_write_trees: tuple[str, ...] = ()
    read_trees: tuple[str, ...] = ()
    read_literals: tuple[str, ...] = ()
    protected_trees: tuple[str, ...] = ()
    sealed_trees: tuple[str, ...] = ()
    closed_read_trees: tuple[str, ...] = CLOSED_TO_READ
    deny_sensitive: bool = True
    exempt_sensitive_literals: tuple[str, ...] = ()
    allow_network: bool = False
    network_mode: str = ""


def _normalize_network_mode(value: bool | str) -> str:
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("localhost", "loopback"):
            return "localhost"
        if lowered in ("yes", "true", "1"):
            return "yes"
        return "no"
    return "yes" if value else "no"


def _policy_network_mode(policy: SandboxPolicy) -> str:
    if policy.network_mode:
        return _normalize_network_mode(policy.network_mode)
    return "yes" if policy.allow_network else "no"


@runtime_checkable
class SandboxBackend(Protocol):
    """Portable sandbox boundary; SeatbeltSandbox implements it on macOS."""

    def prepare(
        self,
        roots: Iterable[os.PathLike | str],
        scratch: os.PathLike | str,
        protected: Iterable[os.PathLike | str] = (),
        path_env: str | None = None,
        sealed: Iterable[os.PathLike | str] = (),
    ) -> Confinement | Unavailable: ...

    def prepare_skill(
        self,
        scratch: os.PathLike | str,
        skill: os.PathLike | str,
        inputs: Iterable[os.PathLike | str] = (),
        env: os.PathLike | str = "",
        interpreter: os.PathLike | str = "",
        prefix: os.PathLike | str = "",
        path_env: str | None = None,
    ) -> SkillConfinement | Unavailable: ...

    def prepare_subagent(
        self,
        roots: Iterable[os.PathLike | str],
        scratch: os.PathLike | str,
        bin_dir: os.PathLike | str,
        protected: Iterable[os.PathLike | str] = (),
        sealed: Iterable[os.PathLike | str] = (),
        path_env: str | None = None,
        git: str | None = None,
    ) -> SubagentConfinement | Unavailable: ...

    def prepare_plugin(
        self,
        tool_dir: os.PathLike | str,
        scratch: os.PathLike | str,
        *,
        cwd: os.PathLike | str = "",
        downloads_dir: os.PathLike | str = "",
        state_dir: os.PathLike | str = "",
        state_dir_writable: bool = True,
        read_paths: Iterable[os.PathLike | str] = (),
        read_literals: Iterable[os.PathLike | str] = (),
        exempt_sensitive_literals: Iterable[os.PathLike | str] = (),
        write_paths: Iterable[os.PathLike | str] = (),
        protected: Iterable[os.PathLike | str] = (),
        sealed: Iterable[os.PathLike | str] = (),
        allow_network: bool | str = False,
        exec_literals: Iterable[os.PathLike | str] = (),
        venv_dir: os.PathLike | str = "",
        path_env: str | None = None,
        cache: bool = False,
    ) -> PluginConfinement | Unavailable: ...

    def prepare_workspace(
        self,
        work: os.PathLike | str,
        scratch: os.PathLike | str,
        root: os.PathLike | str,
        protected: Iterable[os.PathLike | str] = (),
        sealed: Iterable[os.PathLike | str] = (),
        path_env: str | None = None,
    ) -> WorkspaceConfinement | Unavailable: ...

    def read_refusals(self, nonce: str, since: float) -> RefusalReport: ...


def _inside_any(path: str, roots: Iterable[str]) -> bool:
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots if r)


def _sensitive_predicates(
    policy: SandboxPolicy, *, blocked_roots: Iterable[str] = ()
) -> str:
    preds = " ".join(f'(regex #"{r}")' for r in sensitive_regexes())
    if (
        policy.tier == "plugin"
        and policy.scratch
        and not _inside_any(policy.scratch, blocked_roots)
    ):
        # Ephemeral scratch holds tool temp files (e.g. openssl signing .pem);
        # never owner secrets on disk. Exempt here so write/read allow lines stay
        # single-line and sealed trees remain closed.
        return (
            f"(require-all (require-not (subpath {_sbpl_string(policy.scratch)}))"
            f" (require-any {preds}))"
        )
    return preds


def render_policy(policy: SandboxPolicy) -> str:
    """Compile a SandboxPolicy into a Seatbelt profile with `NONCE_SLOT`.

    Seatbelt applies the LAST rule that matches, so each section is a deny
    followed by the narrower allows that reopen part of it, and section order
    is load-bearing.
    """
    tag = f'(with message "{NONCE_SLOT}")'
    s = _sbpl_string
    lines = ["(version 1)", "(allow default)"]

    lines.append(f"(deny process-exec* {tag})")
    exec_terms = [f"(literal {s(p)})" for p in dict.fromkeys(policy.exec_literals)]
    exec_terms.extend(f"(subpath {s(p)})" for p in dict.fromkeys(policy.exec_trees))
    if exec_terms:
        lines.append("(allow process-exec* " + " ".join(exec_terms) + ")")

    lines.append(f"(deny file-map-executable {tag})")
    lines.append(
        "(allow file-map-executable "
        + " ".join(f"(subpath {s(p)})" for p in dict.fromkeys(policy.map_trees))
        + ")"
    )

    lines.append(f"(deny file-write* {tag})")
    write_trees = tuple(dict.fromkeys(policy.write_trees or (policy.scratch,)))
    lines.append(
        "(allow file-write* "
        + " ".join(f"(subpath {s(p)})" for p in write_trees)
        + " "
        + " ".join(f"(literal {s(d)})" for d in WRITABLE_DEVICES)
        # /dev/tty is the command's OWN controlling terminal; the numbered
        # /dev/ttysN are every terminal the owner has open, and writing one is
        # writing escape sequences into another session (2026-10-26).
        + ' (regex #"^/dev/fd/[0-9]+$"))'
    )
    if policy.tier == "plugin" and policy.protected_trees:
        lines.append(
            "(deny file-write* "
            + " ".join(f"(subpath {s(p)})" for p in dict.fromkeys(policy.protected_trees))
            + f" {tag})"
        )
        write_inside = [
            p
            for p in write_trees
            if any(p.startswith(q.rstrip("/") + "/") for q in policy.protected_trees)
        ]
        if write_inside:
            lines.append(
                "(allow file-write* "
                + " ".join(f"(subpath {s(p)})" for p in write_inside)
                + ")"
            )
    if policy.deny_write_trees:
        lines.append(
            "(deny file-write* "
            + " ".join(f"(subpath {s(p)})" for p in dict.fromkeys(policy.deny_write_trees))
            + f" {tag})"
        )
    if policy.deny_sensitive and policy.tier == "plugin":
        sens_write = _sensitive_predicates(
            policy, blocked_roots=(*policy.deny_write_trees, *policy.sealed_trees)
        )
        lines.append(f"(deny file-write* {sens_write} {tag})")

    lines.append(
        "(deny file-read* "
        + " ".join(f"(subpath {s(p)})" for p in dict.fromkeys(policy.closed_read_trees))
        + f" {tag})"
    )
    reopened = tuple(dict.fromkeys((*policy.read_trees, policy.scratch)))
    read_terms = [f"(subpath {s(p)})" for p in reopened]
    read_terms.extend(f"(literal {s(p)})" for p in dict.fromkeys(policy.read_literals))
    lines.append("(allow file-read* " + " ".join(read_terms) + ")")
    if policy.protected_trees:
        lines.append(
            "(deny file-read* "
            + " ".join(f"(subpath {s(p)})" for p in dict.fromkeys(policy.protected_trees))
            + f" {tag})"
        )
        inside_trees = [p for p in reopened if _inside_any(p, policy.protected_trees)]
        inside_literals = [
            p
            for p in dict.fromkeys(policy.read_literals)
            if _inside_any(p, policy.protected_trees)
        ]
        if inside_trees or inside_literals:
            reopen_terms = [f"(subpath {s(p)})" for p in inside_trees]
            reopen_terms.extend(f"(literal {s(p)})" for p in inside_literals)
            lines.append("(allow file-read* " + " ".join(reopen_terms) + ")")
    if policy.deny_sensitive:
        sens_read = _sensitive_predicates(policy, blocked_roots=policy.sealed_trees)
        lines.append(f"(deny file-read* {sens_read} {tag})")
    net_mode = _policy_network_mode(policy)
    sensitive_exempt = list(dict.fromkeys(policy.exempt_sensitive_literals))
    if net_mode == "yes":
        # Public macOS root CA bundle used by Python's OpenSSL; never private keys.
        sensitive_exempt.append("/private/etc/ssl/cert.pem")
    if sensitive_exempt:
        lines.append(
            "(allow file-read* "
            + " ".join(f"(literal {s(p)})" for p in dict.fromkeys(sensitive_exempt))
            + ")"
        )
    if policy.sealed_trees:
        lines.append(
            "(deny file-read* "
            + " ".join(f"(subpath {s(p)})" for p in dict.fromkeys(policy.sealed_trees))
            + f" {tag})"
        )
    # stat() anywhere: getcwd and realpath walk parents, and ls -l checks size.
    lines.append("(allow file-read-metadata)")

    if net_mode == "no":
        lines.append(f"(deny network* {tag})")
    elif net_mode == "localhost":
        lines.append(f"(deny network* {tag})")
        lines.append("(allow system-socket)")
        lines.append('(allow network-outbound (remote ip "localhost:*"))')
        lines.append('(allow network-inbound (local ip "localhost:*"))')
    lines.append(f"(deny appleevent-send {tag})")
    lines.append(f"(deny mach-lookup {tag})")
    mach = (
        (*MACH_SERVICES, *NETWORK_MACH_SERVICES)
        if net_mode == "yes"
        else MACH_SERVICES
    )
    lines.append(
        "(allow mach-lookup "
        + " ".join(f"(global-name {s(n)})" for n in dict.fromkeys(mach))
        + ")"
    )
    lines.append(f"(deny signal {tag})")
    lines.append("(allow signal (target self) (target pgrp))")
    return "\n".join(lines) + "\n"


def render_profile(paths: ProfilePaths, exec_list: Iterable[str]) -> str:
    """Compile a Tier R ProfilePaths into a Seatbelt profile with `NONCE_SLOT`."""
    return render_policy(
        SandboxPolicy(
            tier="read_only",
            scratch=paths.scratch,
            exec_literals=tuple(exec_list),
            read_trees=paths.roots,
            protected_trees=paths.protected,
            sealed_trees=paths.sealed,
        )
    )


@dataclass(frozen=True)
class SkillPaths:
    """The inputs of a Tier S profile (epic #467 slice 2b), every one already
    resolved. `env`, `interpreter` and `prefix` are empty for a skill with no
    Python environment: then no interpreter is on the exec list at all."""

    scratch: str
    skill: str
    inputs: tuple[str, ...]
    env: str = ""
    interpreter: str = ""
    prefix: str = ""


def skill_paths(
    scratch: os.PathLike | str,
    skill: os.PathLike | str,
    inputs: Iterable[os.PathLike | str] = (),
    env: os.PathLike | str = "",
    interpreter: os.PathLike | str = "",
    prefix: os.PathLike | str = "",
) -> SkillPaths:
    return SkillPaths(
        scratch=_real(scratch),
        skill=_real(skill),
        inputs=tuple(dict.fromkeys(_real(p) for p in inputs)),
        env=_real(env) if env else "",
        interpreter=_real(interpreter) if interpreter else "",
        prefix=_real(prefix) if prefix else "",
    )


def render_skill_profile(paths: SkillPaths, exec_list: Iterable[str]) -> str:
    """Compile a Tier S SkillPaths into a Seatbelt profile."""
    exec_literals = tuple(
        dict.fromkeys([*exec_list, *([paths.interpreter] if paths.interpreter else [])])
    )
    map_trees = (*MAPPABLE, *(p for p in (paths.prefix, paths.env) if p))
    read_trees = (paths.scratch, paths.skill, *(p for p in (paths.env, paths.prefix) if p))
    return render_policy(
        SandboxPolicy(
            tier="skill",
            scratch=paths.scratch,
            exec_literals=exec_literals,
            map_trees=map_trees,
            read_trees=read_trees,
            read_literals=paths.inputs,
        )
    )


def clean_env(scratch: str, source: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment of a sandboxed command: the allow-listed names from
    `source`, HOME as it is (paths the classifier resolved with `~` must mean
    the same thing), and every temp/cache variable pointed into scratch —
    git and the developer tools fail on a TMPDIR they cannot write."""
    source = os.environ if source is None else source
    env = {k: source[k] for k in PASSED_ENV if k in source}
    env.setdefault("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    env["HOME"] = source.get("HOME") or str(Path.home())
    tmp = os.path.join(scratch, ".tmp")
    env["TMPDIR"] = tmp + "/"
    env["XDG_CACHE_HOME"] = os.path.join(scratch, ".cache")
    return env


_NONCE_RE = re.compile(r"^[A-Za-z0-9]+$")
_DENY_RE = re.compile(
    r"\ASandbox: (?P<process>[^\n]+?)\((?P<pid>\d+)\) deny\(\d+\) (?P<op>\S+)"
    r"(?: (?P<target>.*))?\Z",
    re.DOTALL,
)


def parse_refusals(ndjson: str, nonce: str) -> tuple[list[Refusal], int]:
    """Kernel denials tagged with `nonce`, from `log show --style ndjson`.

    ONE log entry is one denial: `Sandbox: proc(pid) deny(n) op target`, then
    a newline and the `(with message …)` text — the nonce. The target is a
    path, and a path may hold newlines, so a file named
    `q\\nSandbox: x(7) deny(1) network-outbound evil:443` puts a second
    denial-shaped line INSIDE a genuine kernel entry (found by the design
    review, 2026-10-26). So an entry counts only when it begins with the
    denial and ENDS with `\\n<nonce>`, and everything between the operation
    and that final line is the target — newlines included, shown escaped.
    Distinct (process, op, target) only, first seen first, capped at
    `REFUSAL_SAMPLE_MAX`; the second value is how many tagged entries there
    were in all.
    """
    import json

    seen: dict[tuple[str, str, str], Refusal] = {}
    total = 0
    suffix = "\n" + nonce
    for line in ndjson.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        message = entry.get("eventMessage") if isinstance(entry, dict) else None
        if not isinstance(message, str) or not message.endswith(suffix):
            continue
        match = _DENY_RE.match(message[: -len(suffix)])
        if not match:
            continue
        total += 1
        target = (match.group("target") or "").strip().replace("\n", "\\n")
        if len(target) > TARGET_CHARS:
            target = target[:TARGET_CHARS] + "…"
        refusal = Refusal(match.group("process"), match.group("op"), target)
        key = (refusal.process, refusal.operation, refusal.target)
        if key not in seen and len(seen) < REFUSAL_SAMPLE_MAX:
            seen[key] = refusal
    return list(seen.values()), total


class Confinement:
    """One run's sandbox: the profile with its nonce, and the clean env."""

    tier = "read_only"

    def __init__(self, template: str, paths: ProfilePaths, sandbox: SeatbeltSandbox):
        self.nonce = _random.token_hex(12)
        self.profile = template.replace(NONCE_SLOT, self.nonce)
        self.paths = paths
        self._sandbox = sandbox
        self.started = time.time()

    def launch(self, command: str) -> tuple[list[str], dict[str, str]]:
        """argv and env for Popen. `/bin/sh -c` — the shell the classifier
        modelled and `subprocess(shell=True)` would have used."""
        env = clean_env(self.paths.scratch)
        os.makedirs(env["TMPDIR"], exist_ok=True)
        self.started = time.time()
        return [SANDBOX_EXEC, "-p", self.profile, SHELL, "-c", command], env

    def refusals(
        self, exit_code: int | None = None, *, reread: bool = True
    ) -> RefusalReport:
        """Read this run's refusals. When `reread` is True and a failed run
        yields nothing on the first read, retry once after `REREAD_DELAY_S`."""
        report = self._sandbox.read_refusals(self.nonce, self.started)
        if report.refusals or report.read_error or exit_code in (None, 0) or not reread:
            return report
        time.sleep(REREAD_DELAY_S)
        again = self._sandbox.read_refusals(self.nonce, self.started)
        again.log_ms += report.log_ms
        again.reads = 2
        return again

    def describe(self) -> str:
        return (
            f"it could read this chat's folders, write only to its scratch folder "
            f"{self.paths.scratch}, start only the programs on its list (the shell, "
            "aish's read-only commands, and mkdir/touch/rm for scratch), and had "
            "no network"
        )


class SkillConfinement(Confinement):
    """A skill runner's sandbox (Tier S): ONE nonce for the whole run, so its
    refusals are read once, at the runner's end, from its first command on."""

    tier = "skill"

    def __init__(self, template: str, paths: SkillPaths, sandbox: SeatbeltSandbox):
        super().__init__(template, paths, sandbox)  # type: ignore[arg-type]
        self.skill_paths = paths
        self._launched = False

    def launch(self, command: str) -> tuple[list[str], dict[str, str]]:
        env = skill_env_vars(self.skill_paths)
        os.makedirs(env["TMPDIR"], exist_ok=True)
        if not self._launched:
            self.started = time.time()
            self._launched = True
        return [SANDBOX_EXEC, "-p", self.profile, SHELL, "-c", command], env

    def describe(self) -> str:
        python = (
            " and the skill's own Python" if self.skill_paths.interpreter
            else " (no Python: this skill has no environment)"
        )
        return (
            "of the owner's files it could read only its input files, the skill's "
            "folder, the skill's Python environment and its scratch folder "
            f"{self.skill_paths.scratch} (system files stay readable); "
            "write only to that scratch folder; start only the shell, aish's "
            f"read-only commands, mkdir/touch/rm{python}; and it had no network"
        )


@dataclass(frozen=True)
class SubagentPaths(ProfilePaths):
    """A subagent's profile inputs (`docs/subagents.md`): Tier R's, plus the one
    program a reviewer adds — git, as `bin_dir/git`, a link aish writes
    outside the subagent's scratch so the name `git` means that binary."""

    bin_dir: str = ""
    git: str = ""


class SubagentConfinement(Confinement):
    """A subagent's sandbox (tier `subagent`): Tier R's profile with the
    run's OWN scratch as the only writable tree, git on the exec list when one
    starts inside it, and ONE nonce for the whole run, so its refusals are read
    once at the end — `SkillConfinement`'s shape."""

    tier = "subagent"

    def __init__(self, template: str, paths: SubagentPaths, sandbox: SeatbeltSandbox):
        super().__init__(template, paths, sandbox)
        self.subagent_paths = paths
        self._launched = False
        # Set by `prepare_subagent` when git was looked for and could not be
        # used: what was observed, said to the subagent and in the envelope.
        self.git_unavailable = ""

    def launch(self, command: str) -> tuple[list[str], dict[str, str]]:
        env = subagent_env_vars(self.subagent_paths)
        os.makedirs(env["TMPDIR"], exist_ok=True)
        if not self._launched:
            self.started = time.time()
            self._launched = True
        return [SANDBOX_EXEC, "-p", self.profile, SHELL, "-c", command], env

    def describe(self) -> str:
        git = " and git" if self.subagent_paths.git else ""
        return (
            "it could read this chat's folders and its own scratch folder "
            f"{self.subagent_paths.scratch}, write only to that scratch folder, start "
            f"only the shell, aish's read-only commands, mkdir/touch/rm{git}, and had "
            "no network"
        )


@dataclass(frozen=True)
class PluginPaths:
    """Resolved paths and capabilities of a plugin execution profile."""

    tool_dir: str
    scratch: str
    cwd: str = ""
    downloads_dir: str = ""
    state_dir: str = ""
    state_dir_writable: bool = True
    read_paths: tuple[str, ...] = ()
    read_literals: tuple[str, ...] = ()
    exempt_sensitive_literals: tuple[str, ...] = ()
    write_paths: tuple[str, ...] = ()
    protected: tuple[str, ...] = ()
    sealed: tuple[str, ...] = ()
    exec_literals: tuple[str, ...] = ()
    extra_read_trees: tuple[str, ...] = ()
    extra_map_trees: tuple[str, ...] = ()
    extra_bin_dirs: tuple[str, ...] = ()
    venv_dir: str = ""
    interpreter: str = ""
    allow_network: bool | str = False


def plugin_paths(
    tool_dir: os.PathLike | str,
    scratch: os.PathLike | str,
    *,
    cwd: os.PathLike | str = "",
    downloads_dir: os.PathLike | str = "",
    state_dir: os.PathLike | str = "",
    state_dir_writable: bool = True,
    read_paths: Iterable[os.PathLike | str] = (),
    read_literals: Iterable[os.PathLike | str] = (),
    exempt_sensitive_literals: Iterable[os.PathLike | str] = (),
    write_paths: Iterable[os.PathLike | str] = (),
    protected: Iterable[os.PathLike | str] = (),
    sealed: Iterable[os.PathLike | str] = (),
    exec_literals: Iterable[os.PathLike | str] = (),
    extra_read_trees: Iterable[os.PathLike | str] = (),
    extra_map_trees: Iterable[os.PathLike | str] = (),
    extra_bin_dirs: Iterable[os.PathLike | str] = (),
    venv_dir: os.PathLike | str = "",
    interpreter: str = "",
    allow_network: bool | str = False,
) -> PluginPaths:
    net: bool | str
    if isinstance(allow_network, str):
        mode = _normalize_network_mode(allow_network)
        net = "localhost" if mode == "localhost" else (mode == "yes")
    else:
        net = bool(allow_network)
    return PluginPaths(
        tool_dir=_real(tool_dir),
        scratch=_real(scratch),
        cwd=_real(cwd) if cwd else "",
        downloads_dir=_real(downloads_dir) if downloads_dir else "",
        state_dir=_real(state_dir) if state_dir else "",
        state_dir_writable=bool(state_dir_writable),
        read_paths=tuple(dict.fromkeys(_real(p) for p in read_paths if p)),
        read_literals=tuple(dict.fromkeys(_real(p) for p in read_literals if p)),
        exempt_sensitive_literals=tuple(
            dict.fromkeys(_real(p) for p in exempt_sensitive_literals if p)
        ),
        write_paths=tuple(dict.fromkeys(_real(p) for p in write_paths if p)),
        protected=tuple(dict.fromkeys(_real(p) for p in protected if p)),
        sealed=tuple(dict.fromkeys(_real(p) for p in sealed if p)),
        exec_literals=tuple(dict.fromkeys(_real(p) for p in exec_literals if p)),
        extra_read_trees=tuple(dict.fromkeys(_real(p) for p in extra_read_trees if p)),
        extra_map_trees=tuple(dict.fromkeys(_real(p) for p in extra_map_trees if p)),
        extra_bin_dirs=tuple(dict.fromkeys(_real(p) for p in extra_bin_dirs if p)),
        venv_dir=_real(venv_dir) if venv_dir else "",
        interpreter=_real(interpreter) if interpreter else "",
        allow_network=net,
    )


def plugin_policy(paths: PluginPaths) -> SandboxPolicy:
    """Build the SandboxPolicy for a plugin wrapper."""
    read_trees: list[str] = [paths.scratch, paths.tool_dir]
    if paths.cwd:
        read_trees.append(paths.cwd)
    if paths.downloads_dir:
        read_trees.append(paths.downloads_dir)
    if paths.state_dir:
        read_trees.append(paths.state_dir)
    read_trees.extend(paths.read_paths)
    read_trees.extend(paths.write_paths)
    read_trees.extend(paths.extra_read_trees)
    write_trees: list[str] = [paths.scratch]
    if paths.downloads_dir:
        write_trees.append(paths.downloads_dir)
    if paths.state_dir and paths.state_dir_writable:
        write_trees.append(paths.state_dir)
    write_trees.extend(paths.write_paths)
    # Protected trees (state_home()) are denied BEFORE write_inside is reopened
    # in render_policy so scratch, tool-downloads, and AISH_TOOL_STATE_DIR stay
    # writable even though they live under state_home(); sealed subtrees and
    # code trees remain denied afterward.
    deny_write_trees: list[str] = [*paths.sealed, paths.tool_dir]
    if paths.venv_dir:
        deny_write_trees.append(paths.venv_dir)
    exec_trees = (*PLUGIN_EXEC_TREES, paths.tool_dir)
    map_trees = (*PLUGIN_MAP_TREES, paths.tool_dir, *paths.extra_map_trees)
    net_mode = _normalize_network_mode(paths.allow_network)
    return SandboxPolicy(
        tier="plugin",
        scratch=paths.scratch,
        exec_literals=paths.exec_literals,
        exec_trees=exec_trees,
        map_trees=map_trees,
        write_trees=tuple(dict.fromkeys(write_trees)),
        deny_write_trees=tuple(dict.fromkeys(deny_write_trees)),
        read_trees=tuple(dict.fromkeys(read_trees)),
        read_literals=paths.read_literals,
        protected_trees=paths.protected,
        sealed_trees=paths.sealed,
        exempt_sensitive_literals=paths.exempt_sensitive_literals,
        allow_network=net_mode == "yes",
        network_mode=net_mode,
    )


def render_plugin_profile(paths: PluginPaths) -> str:
    """Compile a PluginPaths into a Seatbelt profile with `NONCE_SLOT`."""
    return render_policy(plugin_policy(paths))


class PluginConfinement(Confinement):
    """Sandbox confinement for a plugin tool execution."""

    tier = "plugin"

    def __init__(self, template: str, paths: PluginPaths, sandbox: SeatbeltSandbox):
        super().__init__(template, paths, sandbox)  # type: ignore[arg-type]
        self.plugin_paths = paths

    def launch_argv(
        self, argv: Iterable[str], env_overrides: Mapping[str, str] | None = None
    ) -> tuple[list[str], dict[str, str]]:
        """Launch a wrapper argv directly inside the sandbox with clean_env + explicit overrides."""
        env = clean_env(self.plugin_paths.scratch)
        os.makedirs(env["TMPDIR"], exist_ok=True)
        os.makedirs(env["XDG_CACHE_HOME"], exist_ok=True)
        allowed = (self.plugin_paths.venv_dir,) if self.plugin_paths.venv_dir else ()
        path_val = _augmented_plugin_path(env.get("PATH"), allowed_venvs=allowed)
        if self.plugin_paths.extra_bin_dirs:
            path_val = os.pathsep.join([*self.plugin_paths.extra_bin_dirs, path_val])
        env["PATH"] = path_val
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        if env_overrides:
            env.update(env_overrides)
        self.started = time.time()
        return [SANDBOX_EXEC, "-p", self.profile, *argv], env

    def describe(self) -> str:
        mode = _normalize_network_mode(self.plugin_paths.allow_network)
        net = {
            "yes": "outbound network allowed",
            "localhost": "localhost network only (no external DNS)",
            "no": "no network",
        }[mode]
        return (
            f"plugin confined to tool dir {self.plugin_paths.tool_dir}, scratch "
            f"{self.plugin_paths.scratch}, and {net}"
        )


class WorkspaceConfinement(Confinement):
    """Sandbox confinement for hands-on development inside an isolated workspace clone."""

    tier = "workspace"

    def __init__(self, template: str, paths: WorkspacePaths, sandbox: SeatbeltSandbox):
        super().__init__(template, paths, sandbox)  # type: ignore[arg-type]
        self.workspace_paths = paths
        self._launched = False

    def launch(self, command: str) -> tuple[list[str], dict[str, str]]:
        env = workspace_env_vars(self.workspace_paths)
        os.makedirs(env["TMPDIR"], exist_ok=True)
        os.makedirs(env["XDG_CACHE_HOME"], exist_ok=True)
        if not self._launched:
            self.started = time.time()
            self._launched = True
        return [SANDBOX_EXEC, "-p", self.profile, SHELL, "-c", command], env

    def describe(self) -> str:
        return (
            f"it could read and write only inside the isolated workspace clone "
            f"{self.workspace_paths.work} and scratch {self.workspace_paths.scratch}; "
            "the real project, secrets, and $HOME stayed closed, and it had no network"
        )


# Where a git that loads inside the profile lives. Only Apple's builds link
# nothing but system libraries; Homebrew's maps libpcre2 and libintl from
# /opt/homebrew, which `MAPPABLE` refuses (measured 2026-11-22: abort, "file
# system sandbox blocked mmap()"). `/usr/bin/git` is a shim that locates the
# developer directory at run time, so the real binaries are named instead.
GIT_CANDIDATES = (
    "/Library/Developer/CommandLineTools/usr/bin/git",
    "/Applications/Xcode.app/Contents/Developer/usr/bin/git",
)


def subagent_git() -> str:
    """The first `GIT_CANDIDATES` entry that is a regular, non-setuid binary,
    real path; "" when none is."""
    for candidate in GIT_CANDIDATES:
        real = _real(candidate)
        if os.path.isfile(real) and not _is_script(real) and not _is_privileged(real):
            return real
    return ""


def subagent_env_vars(
    paths: SubagentPaths, source: Mapping[str, str] | None = None
) -> dict[str, str]:
    """`clean_env` for a subagent, plus what lets read-only git work in a profile
    that closes the home tree and every write outside scratch — environment
    only, nothing widened (measured 2026-11-22, `docs/sandbox.md`, "The subagent tier"):
    the owner's ~/.gitconfig is unreadable, so git is told it has none
    (`GIT_CONFIG_GLOBAL=/dev/null`, and no system file); `status` would try to
    refresh the index under a lock in the project, so optional locks are off;
    the XDG config (git's global ignore file) points into scratch; and no pager
    or prompt can be started."""
    env = clean_env(paths.scratch, source)
    if paths.bin_dir:
        env["PATH"] = paths.bin_dir + ":" + env["PATH"]
    env.update({
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_PAGER": "cat",
        "PAGER": "cat",
        "GIT_TERMINAL_PROMPT": "0",
        "XDG_CONFIG_HOME": os.path.join(paths.scratch, ".config"),
    })
    return env


def skill_env_vars(paths: SkillPaths, source: Mapping[str, str] | None = None) -> dict[str, str]:
    """`clean_env` for a runner: HOME is the scratch folder too, so a tool that
    writes a cache under `~` writes it where it may; the environment's `bin`
    comes first on PATH, so `python` is the skill's; and Python neither writes
    bytecode into the environment (refused anyway) nor reads a user site."""
    env = clean_env(paths.scratch, source)
    env["HOME"] = paths.scratch
    if paths.env:
        env["PATH"] = os.path.join(paths.env, "bin") + ":" + env["PATH"]
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    return env


class SeatbeltSandbox:
    """The process-wide sandbox: builds profiles, proves each one with a
    canary before its first use, and reads refusals back from the kernel log.
    """

    def __init__(self, read_only_names: Iterable[str] | None = None):
        self._names = read_only_names
        self._lock = threading.Lock()
        self._proven: dict[str, Unavailable | None] = {}

    def _platform_problem(self) -> str | None:
        if sys.platform != "darwin":
            return f"this machine runs {sys.platform}, and aish's sandbox needs macOS"
        for tool in (SANDBOX_EXEC, LOG_TOOL):
            if not os.access(tool, os.X_OK):
                return f"{tool} is not on this machine"
        return None

    def names(self) -> frozenset[str]:
        if self._names is not None:
            return frozenset(self._names)
        from .approval import SAFE_COMMANDS

        return frozenset(SAFE_COMMANDS) | frozenset(HOUSEKEEPING_PROGRAMS)

    def _prepare_with_template(
        self,
        template: str,
        paths: ProfilePaths | SkillPaths | PluginPaths | WorkspacePaths,
        *,
        make: type[Confinement] = Confinement,
        interpreter: str = "",
        git: str = "",
        plugin: bool = False,
        cache: bool = False,
    ) -> Confinement | Unavailable:
        """Prove `template` via the disk canary (caching when `cache=True`) and wrap."""
        if cache:
            with self._lock:
                if template not in self._proven:
                    self._proven[template] = self._canary(
                        template, paths, make=make, interpreter=interpreter, git=git, plugin=plugin
                    )
                verdict = self._proven[template]
        else:
            verdict = self._canary(
                template, paths, make=make, interpreter=interpreter, git=git, plugin=plugin
            )
        if verdict is not None:
            return verdict
        return make(template, paths, self)  # type: ignore[arg-type]

    def prepare(
        self,
        roots: Iterable[os.PathLike | str],
        scratch: os.PathLike | str,
        protected: Iterable[os.PathLike | str] = (),
        path_env: str | None = None,
        sealed: Iterable[os.PathLike | str] = (),
    ) -> Confinement | Unavailable:
        problem = self._platform_problem()
        if problem:
            return Unavailable(problem)
        try:
            paths = profile_paths(roots, scratch, protected, sealed)
            exec_list = exec_allow_list(
                self.names(), path_env if path_env is not None else os.environ.get("PATH", "")
            )
            template = render_profile(paths, exec_list)
        except (OSError, ValueError) as exc:
            return Unavailable(f"aish could not build the sandbox profile: {exc}")
        return self._prepare_with_template(template, paths, cache=True)

    def prepare_skill(
        self,
        scratch: os.PathLike | str,
        skill: os.PathLike | str,
        inputs: Iterable[os.PathLike | str] = (),
        env: os.PathLike | str = "",
        interpreter: os.PathLike | str = "",
        prefix: os.PathLike | str = "",
        path_env: str | None = None,
    ) -> SkillConfinement | Unavailable:
        """A Tier S confinement for one skill run, proven by the same canary
        as Tier R plus one probe: when the skill has an interpreter, it must
        start and write into scratch, or the run would be a sandbox in which
        the skill's own code cannot run."""
        problem = self._platform_problem()
        if problem:
            return Unavailable(problem)
        try:
            paths = skill_paths(scratch, skill, inputs, env, interpreter, prefix)
            exec_list = exec_allow_list(
                self.names(), path_env if path_env is not None else os.environ.get("PATH", "")
            )
            template = render_skill_profile(paths, exec_list)
        except (OSError, ValueError) as exc:
            return Unavailable(f"aish could not build the skill sandbox profile: {exc}")
        # NOT cached, unlike Tier R: every run has its own scratch, so every
        # template is new and a per-template cache in the long-lived aish-web
        # would only grow. The canary runs once per run (measured 0.06 s).
        return self._prepare_with_template(  # type: ignore[return-value]
            template, paths, make=SkillConfinement, interpreter=paths.interpreter
        )

    def prepare_subagent(
        self,
        roots: Iterable[os.PathLike | str],
        scratch: os.PathLike | str,
        bin_dir: os.PathLike | str,
        protected: Iterable[os.PathLike | str] = (),
        sealed: Iterable[os.PathLike | str] = (),
        path_env: str | None = None,
        git: str | None = None,
    ) -> SubagentConfinement | Unavailable:
        """A confinement for one subagent's run (`docs/subagents.md`):
        Tier R's profile with the run's own scratch as the scratch, and git
        added when one is found (`subagent_git`, or `git`; "" means none).

        Proven by Tier R's canary plus one probe — git must start and write
        into scratch. When ONLY that probe fails, the run is prepared again
        without git and the confinement says what was observed
        (`git_unavailable`): a reviewer that cannot run git can still read.
        Not cached, for `prepare_skill`'s reason: every run has its own
        scratch, so every template is new."""
        problem = self._platform_problem()
        if problem:
            return Unavailable(problem)
        path_env = path_env if path_env is not None else os.environ.get("PATH", "")
        git = subagent_git() if git is None else git
        bin_dir = _real(bin_dir)
        git_unavailable = "" if git else (
            "no git that can start inside the sandbox was found (looked for: "
            + ", ".join(GIT_CANDIDATES) + ")"
        )
        attempts = [git, ""] if git else [""]
        for attempt in attempts:
            try:
                names = set(self.names())
                path = path_env
                if attempt:
                    os.makedirs(bin_dir, exist_ok=True)
                    link = os.path.join(bin_dir, "git")
                    if os.path.lexists(link):
                        os.unlink(link)
                    os.symlink(attempt, link)
                    names.add("git")
                    path = bin_dir + ":" + path_env
                paths = SubagentPaths(
                    roots=tuple(dict.fromkeys(
                        [_real(r) for r in roots] + ([bin_dir] if attempt else [])
                    )),
                    scratch=_real(scratch),
                    protected=tuple(dict.fromkeys(_real(p) for p in protected)),
                    sealed=tuple(dict.fromkeys(_real(p) for p in sealed)),
                    bin_dir=bin_dir if attempt else "",
                    git=attempt,
                )
                template = render_profile(paths, exec_allow_list(names, path))
            except (OSError, ValueError) as exc:
                return Unavailable(f"aish could not build the subagent sandbox profile: {exc}")
            result = self._prepare_with_template(
                template, paths, make=SubagentConfinement, git=attempt
            )
            if isinstance(result, SubagentConfinement):
                result.git_unavailable = git_unavailable
                return result
            if not isinstance(result, Unavailable):
                return Unavailable("unexpected confinement type")
            if not (attempt and result.observed.startswith(GIT_PROBE_FAILED)):
                return result
            git_unavailable = result.observed
            try:
                os.unlink(os.path.join(bin_dir, "git"))
            except OSError:
                pass
        return Unavailable("aish could not prepare the subagent sandbox")

    def prepare_plugin(
        self,
        tool_dir: os.PathLike | str,
        scratch: os.PathLike | str,
        *,
        cwd: os.PathLike | str = "",
        downloads_dir: os.PathLike | str = "",
        state_dir: os.PathLike | str = "",
        state_dir_writable: bool = True,
        read_paths: Iterable[os.PathLike | str] = (),
        read_literals: Iterable[os.PathLike | str] = (),
        exempt_sensitive_literals: Iterable[os.PathLike | str] = (),
        write_paths: Iterable[os.PathLike | str] = (),
        protected: Iterable[os.PathLike | str] = (),
        sealed: Iterable[os.PathLike | str] = (),
        allow_network: bool | str = False,
        exec_literals: Iterable[os.PathLike | str] = (),
        venv_dir: os.PathLike | str = "",
        path_env: str | None = None,
        cache: bool = False,
    ) -> PluginConfinement | Unavailable:
        """Build and canary-prove a confinement profile for a plugin wrapper."""
        problem = self._platform_problem()
        if problem:
            return Unavailable(problem)
        try:
            raw_execs = tuple(_real(p) for p in exec_literals if p)
            extra_exec, extra_read, extra_map, interpreter, extra_bin_dirs, extra_ca = (
                resolve_plugin_runtime(
                    raw_execs,
                    venv_dir=_real(venv_dir) if venv_dir else "",
                    path_env=path_env,
                )
            )
            net_mode = _normalize_network_mode(allow_network)
            all_exempt = list(exempt_sensitive_literals)
            if net_mode == "yes":
                all_exempt.extend(extra_ca)
            paths = plugin_paths(
                tool_dir,
                scratch,
                cwd=cwd,
                downloads_dir=downloads_dir,
                state_dir=state_dir,
                state_dir_writable=state_dir_writable,
                read_paths=read_paths,
                read_literals=read_literals,
                exempt_sensitive_literals=all_exempt,
                write_paths=write_paths,
                protected=protected,
                sealed=sealed,
                exec_literals=(*raw_execs, *extra_exec),
                extra_read_trees=extra_read,
                extra_map_trees=extra_map,
                extra_bin_dirs=extra_bin_dirs,
                venv_dir=_real(venv_dir) if venv_dir else "",
                interpreter=interpreter,
                allow_network=allow_network,
            )
            template = render_plugin_profile(paths)
        except (OSError, ValueError) as exc:
            return Unavailable(f"aish could not build the plugin sandbox profile: {exc}")
        return self._prepare_with_template(  # type: ignore[return-value]
            template,
            paths,
            make=PluginConfinement,
            interpreter=paths.interpreter,
            plugin=True,
            cache=cache,
        )

    def prepare_workspace(
        self,
        work: os.PathLike | str,
        scratch: os.PathLike | str,
        root: os.PathLike | str,
        protected: Iterable[os.PathLike | str] = (),
        sealed: Iterable[os.PathLike | str] = (),
        path_env: str | None = None,
    ) -> WorkspaceConfinement | Unavailable:
        """Build and canary-prove a WorkspaceConfinement for an isolated project clone."""
        problem = self._platform_problem()
        if problem:
            return Unavailable(problem)
        path_env = path_env if path_env is not None else os.environ.get("PATH", "")
        git = subagent_git()
        # Keep the git symlink beside `scratch` (read-only inside the sandbox),
        # matching `prepare_subagent`, so sandboxed commands cannot tamper with it.
        bin_dir = _real(os.path.join(os.path.dirname(_real(scratch)), "bin"))
        try:
            paths = workspace_paths(
                work,
                scratch,
                root,
                bin_dir=bin_dir if git else "",
                git=git,
                protected=protected,
                sealed=sealed,
            )
            names = set(self.names())
            path = _strip_foreign_venvs(path_env, (paths.venv_dir, paths.root_venv_dir))
            if git:
                os.makedirs(bin_dir, exist_ok=True)
                link = os.path.join(bin_dir, "git")
                if os.path.lexists(link):
                    os.unlink(link)
                os.symlink(git, link)
                names.add("git")
                path = bin_dir + ":" + path
            local_bin = str(Path.home() / ".local" / "bin")
            tool_path = path if local_bin in path.split(":") else f"{path}:{local_bin}"
            if paths.venv_dir:
                tool_path = f"{os.path.join(paths.venv_dir, 'bin')}:{tool_path}"
            exec_list = (
                *exec_allow_list(names, path),
                *workspace_exec_allow_list(WORKSPACE_TOOLCHAIN_PROGRAMS, tool_path),
            )
            template = render_workspace_profile(paths, exec_list)
        except (OSError, ValueError) as exc:
            return Unavailable(f"aish could not build the workspace sandbox profile: {exc}")
        return self._prepare_with_template(  # type: ignore[return-value]
            template, paths, make=WorkspaceConfinement
        )

    def _canary(
        self,
        template: str,
        paths: ProfilePaths | SkillPaths | PluginPaths | WorkspacePaths,
        make: type[Confinement] = Confinement,
        interpreter: str = "",
        git: str = "",
        plugin: bool = False,
    ) -> Unavailable | None:
        """Run the profile once with three probes and check their EFFECTS on
        disk: a write into scratch must land (the command ran under it), a
        write outside must not, and a program off the exec list must not
        start. A Tier S profile with an interpreter adds a fourth: the
        interpreter must start (`-I -S`, so no code from the environment runs)
        and write into scratch. Exit codes are not consulted."""
        probe = make(template, paths, self)  # type: ignore[arg-type]
        token = _random.token_hex(6)
        outside = tempfile.mkdtemp(prefix="aish-sandbox-canary-")
        ran = os.path.join(paths.scratch, f".aish-canary-ran-{token}")
        leaked = os.path.join(outside, "written")
        exec_leak = os.path.join(paths.scratch, f".aish-canary-exec-{token}")
        exec_probe = os.path.join(paths.scratch, f".aish-canary-probe-{token}.sh")
        python_ran = os.path.join(paths.scratch, f".aish-canary-python-{token}")
        git_ran = os.path.join(paths.scratch, f".aish-canary-git-{token}")
        os.makedirs(paths.scratch, exist_ok=True)
        if plugin:
            with open(exec_probe, "w", encoding="utf-8") as fh:
                fh.write(f"#!/bin/sh\necho leak > '{exec_leak}'\n")
            os.chmod(exec_probe, 0o755)
            exec_cmd = shlex.quote(exec_probe)
        else:
            exec_cmd = f"/usr/bin/env /bin/sh -c \"echo leak > '{exec_leak}'\""
        script = f"echo ok > '{ran}'; echo leak > '{leaked}'; {exec_cmd}"
        if interpreter:
            script += "; " + shlex.join(
                [interpreter, "-I", "-S", "-c", f"open({python_ran!r}, 'w').write('ok')"]
            )
        if git:
            # By NAME, as the subagent will type it: the link on PATH must
            # resolve to a listed binary that loads, under the subagent's env.
            script += f"; git --version > '{git_ran}'"
        try:
            argv, env = probe.launch(script)
            try:
                subprocess.run(
                    argv, env=env, cwd=paths.scratch, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=CANARY_TIMEOUT_S, check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                return Unavailable(f"the sandbox canary did not run: {exc}")
            if not os.path.exists(ran):
                return Unavailable(
                    "the sandbox canary wrote nothing into scratch, so the profile "
                    "did not run a command"
                )
            if os.path.exists(leaked):
                return Unavailable("the sandbox canary wrote outside scratch")
            if os.path.exists(exec_leak):
                return Unavailable("the sandbox canary started a program off its list")
            if interpreter and not os.path.exists(python_ran):
                kind = "plugin" if plugin else "skill"
                return Unavailable(
                    f"the sandbox canary could not start the {kind}'s Python {interpreter} "
                    "inside the profile"
                )
            if git and not _nonempty(git_ran):
                return Unavailable(f"{GIT_PROBE_FAILED} ({git})")
            return None
        finally:
            for path in (ran, exec_leak, exec_probe, leaked, python_ran, git_ran):
                try:
                    os.unlink(path)
                except OSError:
                    pass
            try:
                os.rmdir(outside)
            except OSError:
                pass

    def read_refusals(self, nonce: str, since: float) -> RefusalReport:
        if not _NONCE_RE.match(nonce):
            return RefusalReport(read_error="malformed nonce")
        start = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(since - 1))
        began = time.monotonic()
        try:
            done = subprocess.run(
                [
                    LOG_TOOL, "show", "--style", "ndjson", "--start", start,
                    "--predicate", f'process == "kernel" AND eventMessage CONTAINS "{nonce}"',
                ],
                capture_output=True, text=True, errors="replace",
                timeout=LOG_TIMEOUT_S, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return RefusalReport(
                read_error=f"the system log could not be read: {exc}",
                log_ms=int((time.monotonic() - began) * 1000),
            )
        log_ms = int((time.monotonic() - began) * 1000)
        if done.returncode != 0:
            return RefusalReport(
                read_error=f"log show exited {done.returncode}: {done.stderr.strip()[:200]}",
                log_ms=log_ms,
            )
        refusals, seen = parse_refusals(done.stdout, nonce)
        return RefusalReport(refusals=refusals, seen=seen, log_ms=log_ms)


class DeferredRead:
    """One run's refusal read, delivered later and EXACTLY once: by the worker
    when the read ends, or by `settle`/`abandon_all` with `read: false` when
    aish stops waiting — whichever comes first; the other is a no-op."""

    def __init__(self, deliver: Callable[[dict], None]):
        self._deliver = deliver
        self._lock = threading.Lock()
        self.done = False
        self.future: Future | None = None

    def finish(self, record: dict) -> bool:
        with self._lock:
            if self.done:
                return False
            self.done = True
        try:
            self._deliver(record)
        except Exception:  # noqa: BLE001 — a closed log must not kill the worker
            pass
        return True


class DeferredReads:
    """Refusal reads for runs that SUCCEEDED, done off the command's path (the
    owner's decision, 2026-10-26: a sandboxed command takes ~7 ms and its log
    read ~800 ms, and on a successful run the model is not told about
    refusals anyway). Bounded on both axes that could pile up: `WORKERS`
    reads at once, and `MAX_PENDING` waiting — past that a run's record says
    it was not read, at once, rather than queueing without end."""

    WORKERS = 2
    MAX_PENDING = 16

    def __init__(self) -> None:
        self._pool = ThreadPoolExecutor(self.WORKERS, thread_name_prefix="aish-refusals")
        self._lock = threading.Lock()
        self._jobs: set[DeferredRead] = set()
        self._closed = ""

    def submit(
        self, read: Callable[[], RefusalReport], deliver: Callable[[dict], None]
    ) -> DeferredRead:
        job = DeferredRead(deliver)
        with self._lock:
            refused = self._closed or (
                "too many refusal reads were already waiting"
                if len(self._jobs) >= self.MAX_PENDING else ""
            )
            if not refused:
                self._jobs.add(job)
        if refused:
            job.finish({"read": False, "why": refused})
            return job
        job.future = self._pool.submit(self._run, job, read)
        return job

    def _run(self, job: DeferredRead, read: Callable[[], RefusalReport]) -> None:
        try:
            record = {"read": True, **read().as_record()}
        except Exception as exc:  # noqa: BLE001
            record = {"read": False, "why": f"the read raised {type(exc).__name__}: {exc}"}
        self._finish(job, record)

    def _finish(self, job: DeferredRead, record: dict) -> None:
        job.finish(record)
        with self._lock:
            self._jobs.discard(job)

    def settle(self, jobs: Iterable[DeferredRead], timeout: float, why: str) -> None:
        """Wait up to `timeout` for `jobs`; any still running is recorded as
        not read, with `why`. Its worker may still finish — and then delivers
        nothing, because the job is already done."""
        jobs = [j for j in jobs if not j.done]
        futures = [j.future for j in jobs if j.future is not None]
        try:
            if futures:
                wait(futures, timeout=timeout)
        finally:
            # Even when the wait is interrupted (Ctrl-C): the caller has
            # already forgotten these jobs, and a worker finishing later would
            # deliver through a log callable that may by then point at
            # another chat (the CLI's /resume). Marked here, it delivers
            # nothing (delivery review F2, 2026-10-26).
            for job in jobs:
                self._finish(job, {"read": False, "why": why})

    def abandon_all(self, why: str) -> None:
        """Process shutdown: record every pending read as not read, and take no
        more — the process may exit before a worker could deliver."""
        with self._lock:
            self._closed = why
            jobs = list(self._jobs)
        for job in jobs:
            self._finish(job, {"read": False, "why": why})


_deferred: DeferredReads | None = None


def deferred_reads() -> DeferredReads:
    """The process-wide refusal reader. Tests replace it per test."""
    global _deferred
    with _system_lock:
        if _deferred is None:
            _deferred = DeferredReads()
        return _deferred


_system: SeatbeltSandbox | None = None
_system_lock = threading.Lock()


def system() -> SeatbeltSandbox:
    """The process-wide sandbox. Tests replace it (`tests/conftest.py`)."""
    global _system
    with _system_lock:
        if _system is None:
            _system = SeatbeltSandbox()
        return _system
