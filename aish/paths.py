"""Where the owner's config tree and aish's state tree live — one knob each.

`~/.config/aish/` holds four directories the running agent READS on every task
(rules, skills, memory, tools) plus `config.toml`. They are one thing: the
owner's own corpus. `AISH_CONFIG_HOME` moves all of it at once.

One knob rather than one per directory, because the failure this exists for
(#254) is a run that BELIEVED it was isolated: the verify harness gave itself
its own state dir, allowlist and cwd, then read the owner's 24 live rules and
kept `remember` / `create_skill` pointed at the owner's real store. Four env
vars is four chances to isolate three of them and share the fourth, and the
fourth is the one that writes.

`~/.local/state/aish/` is the machine-wide STATE tree — sessions, the evidence
store, the browser profile, the vouches, the learned rate ceilings, the job
logs. `AISH_STATE_DIR` moves all of it at once, through `state_home()`, and
the default is what the tree resolves to when nothing sets it. Before #389 the
default was spelled at each of a dozen call sites and one of them
(`ratelimit._path`) had none, so learned ceilings were persisted only when the
variable happened to be set — never under launchd, where the plist sets it
for nothing. Persistence is a property of the STATE TREE, not of a variable;
one function is what keeps a site from opting out by omission. The last three
sites that spelled their own default — the sign-in replay store, the skill
quarantine and the curate pass — joined under #399; before that a run which
believed it was isolated still read the owner's real recorded sign-ins.
`tests/test_paths.py::TestEveryConsumerAnswersTheSame` is the roll-call.

The four directory constants are resolved at import: set the variable before
importing aish (the verify harness runs a launcher script, so it does), or
monkeypatch the derived constants (the pytest suite does). The three FILES
beside them — `allow.txt`, `deny.txt`, `lessons.md` — resolve through
`config_home()` at CALL time instead (#390): an import-bound `Path.home()`
there was reachable by any test that drove the approval flow without naming a
path, and an append is the one write the suite's corpus guard cannot see.

`state_home()` resolves at CALL time for the same reason, and for one more:
`server.create_app` exports `AISH_STATE_DIR` at startup so that everything
resolving the state dir below it — the browser profile, the secrets index, the
vouches — agrees with the argument it was built with (#290). A value frozen at
import would be the one thing that did not.
"""

import os
import stat
from pathlib import Path

DEFAULT_CONFIG_HOME = Path.home() / ".config" / "aish"
DEFAULT_STATE_HOME = Path.home() / ".local" / "state" / "aish"


def config_home() -> Path:
    return Path(os.environ.get("AISH_CONFIG_HOME") or DEFAULT_CONFIG_HOME)


def state_home() -> Path:
    return Path(os.environ.get("AISH_STATE_DIR") or DEFAULT_STATE_HOME)


def ensure_private_dir(path: Path) -> Path:
    """Create `path` and any missing parent dirs inside `state_home`/`config_home`
    with owner-only mode `0o700` (#455)."""
    from . import files

    roots = (state_home(), config_home())
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    for candidate in (path, *path.parents):
        try:
            in_managed = any(files.contains_fence(root, candidate) for root in roots)
            mode = stat.S_IMODE(candidate.stat(follow_symlinks=False).st_mode)
            if candidate == path or in_managed:
                if mode != 0o700:
                    os.chmod(candidate, 0o700)
            resolved = candidate.resolve()
            if any(resolved == r.resolve() for r in roots):
                break
        except OSError:
            break
    return path


def tighten_private_tree(root: Path) -> tuple[int, int]:
    """Strip group/other permissions from an existing private tree (#455).

    Skips symlinks (`follow_symlinks=False`) and preserves owner execute bits on
    regular files so helper binaries/scripts keep running. Best-effort per
    entry so an unreadable foreign file never blocks startup."""
    if not root.exists() or root.is_symlink():
        return (0, 0)
    dirs_fixed = files_fixed = 0
    try:
        root_mode = stat.S_IMODE(root.stat(follow_symlinks=False).st_mode)
        if root_mode & 0o077:
            os.chmod(root, 0o700)
            dirs_fixed += 1
    except OSError:
        return (0, 0)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        for name in dirnames:
            p = base / name
            try:
                if p.is_symlink():
                    continue
                mode = stat.S_IMODE(p.stat(follow_symlinks=False).st_mode)
                if mode & 0o077:
                    os.chmod(p, 0o700)
                    dirs_fixed += 1
            except OSError:
                continue
        for name in filenames:
            p = base / name
            try:
                if p.is_symlink():
                    continue
                mode = stat.S_IMODE(p.stat(follow_symlinks=False).st_mode)
                if mode & 0o077:
                    os.chmod(p, mode & ~0o077)
                    files_fixed += 1
            except OSError:
                continue
    return (dirs_fixed, files_fixed)
