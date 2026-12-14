"""Isolated Copy-on-Write workspace sandbox for autonomous project edits and tests (#462).

Creates an ephemeral isolated copy of the project directory under
`<state_dir>/workspaces/<chat>/<id>/` (`base/` + `work/`), confines edits and
shell/toolchain execution inside `work/` under macOS Seatbelt with no network
and no secret access, and computes one consolidated multi-file diff + test
summary for a single owner approval card before touching the real directory.
"""

from __future__ import annotations

import difflib
import os
import shutil
import stat
import subprocess
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import atomic_write, files, paths

#: Directories omitted from diffing and direct merge-back (preventing `.git/hooks`
#: or cache poisoning when applying verified clone changes to the real folder).
DIFF_SKIP_NAMES = frozenset({
    ".git",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "__pycache__",
    ".venv",
})
_DIFF_SKIP_FOLDED = frozenset(n.casefold() for n in DIFF_SKIP_NAMES)
_EPHEMERAL_CACHE_NAMES = frozenset({".pytest_cache", ".ruff_cache", ".mypy_cache", "__pycache__"})

#: Maximum lines in the combined diff preview shown on the apply approval card.
MAX_CARD_DIFF_CHARS = 32_000


def _ignore_ephemeral(dirpath: str, names: list[str]) -> set[str]:
    """Skip cache dirs plus sockets, FIFOs, and device nodes during copytree fallback."""
    ignored = {n for n in names if n.casefold() in _EPHEMERAL_CACHE_NAMES}
    base = Path(dirpath)
    for n in names:
        if n in ignored:
            continue
        try:
            mode = (base / n).lstat().st_mode
        except OSError:
            ignored.add(n)
            continue
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode)):
            ignored.add(n)
    return ignored


def clone_tree(src: Path, dst: Path) -> str:
    """Clone `src` into `dst`, preferring APFS Copy-on-Write on macOS.

    Returns the strategy used ("apfs_cow" or "copytree"). Falls back cleanly on
    non-APFS volumes, Linux, or empty directories so the isolation seam stays portable.
    """
    dst.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin" and shutil.which("/bin/cp"):
        try:
            items = list(src.iterdir())
        except OSError:
            items = []
        if not items:
            return "apfs_cow"
        # `cp -cR <src>/. <dst>` clones regular file extents via clonefile(2) on APFS.
        done = subprocess.run(
            ["/bin/cp", "-cR", f"{src}{os.sep}.", str(dst)],
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode == 0:
            return "apfs_cow"
        shutil.rmtree(dst, ignore_errors=True)
        dst.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        src,
        dst,
        dirs_exist_ok=True,
        symlinks=True,
        ignore=_ignore_ephemeral,
    )
    return "copytree"


@dataclass(frozen=True)
class FileChange:
    """One relative path that differs between `base` and `work`."""

    rel: str
    kind: str  # "add" | "modify" | "delete"
    diff: str
    added: int
    removed: int
    new_bytes: bytes = b""
    mode: int = 0o644
    drift: bool = False


@dataclass
class WorkspaceSession:
    """Lifecycle state for one active isolated workspace clone."""

    root: Path
    root_str: str
    run_dir: Path
    base: Path
    work: Path
    scratch: Path
    strategy: str = "copytree"
    confinement: Any = None
    commands: list[tuple[str, int | None]] = field(default_factory=list)
    active: bool = True
    applied: bool = False

    def record_command(self, command: str, code: int | None) -> None:
        self.commands.append((command, code))

    def cleanup(self) -> None:
        self.active = False
        shutil.rmtree(self.run_dir, ignore_errors=True)


@dataclass
class WorkspaceApplyPlan:
    """Approval-card plan compatible with `approve_write(plan)` in CLI and web UI."""

    session: WorkspaceSession
    target: Path
    changes: tuple[FileChange, ...]
    diff: str
    added: int
    removed: int
    note: str
    is_new: bool = False
    remove: bool = False
    rule: str = ""
    rule_verb: str = ""
    errors: tuple[str, ...] = ()


def _walk_regular_files(tree: Path) -> tuple[dict[str, Path], dict[str, Path], list[str]]:
    """Collect non-sensitive regular files, sensitive regular files, and blocked escapes."""
    found: dict[str, Path] = {}
    sensitive: dict[str, Path] = {}
    blocked: list[str] = []
    if not tree.is_dir():
        return found, sensitive, blocked
    root_real = tree.resolve()
    for dirpath, dirnames, filenames in os.walk(tree, followlinks=False):
        rel_dir = os.path.relpath(dirpath, tree)
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            dp = Path(dirpath) / d
            if d.casefold() in _DIFF_SKIP_FOLDED:
                continue
            if dp.is_symlink():
                rel_d = (d if rel_dir == "." else os.path.join(rel_dir, d)).replace(os.sep, "/")
                try:
                    if not files.contains(root_real, dp.resolve()):
                        blocked.append(f"escaping symlink dir skipped: {rel_d}")
                except OSError:
                    blocked.append(f"broken symlink dir skipped: {rel_d}")
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fname in sorted(filenames):
            rel = fname if rel_dir == "." else os.path.join(rel_dir, fname)
            rel_posix = rel.replace(os.sep, "/")
            full = Path(dirpath) / fname
            if full.is_symlink():
                try:
                    resolved = full.resolve()
                    if not files.contains(root_real, resolved):
                        blocked.append(f"escaping symlink skipped: {rel_posix}")
                except OSError:
                    blocked.append(f"broken symlink skipped: {rel_posix}")
                continue
            if not stat.S_ISREG(full.lstat().st_mode):
                continue
            if files.is_sensitive_path(rel_posix, str(tree)):
                sensitive[rel_posix] = full
                continue
            found[rel_posix] = full
    return found, sensitive, blocked


def _decode_text(data: bytes) -> tuple[str, bool]:
    if b"\x00" in data[:8192]:
        return "", True
    try:
        return data.decode("utf-8"), False
    except UnicodeDecodeError:
        return "", True


def _diff_entry(
    rel: str, old_bytes: bytes | None, new_bytes: bytes | None, mode: int, drift: bool
) -> FileChange:
    if old_bytes is None and new_bytes is not None:
        kind = "add"
        old_text, old_bin = "", False
        new_text, new_bin = _decode_text(new_bytes)
    elif old_bytes is not None and new_bytes is None:
        kind = "delete"
        old_text, old_bin = _decode_text(old_bytes)
        new_text, new_bin = "", False
    else:
        assert old_bytes is not None and new_bytes is not None
        kind = "modify"
        old_text, old_bin = _decode_text(old_bytes)
        new_text, new_bin = _decode_text(new_bytes)

    if old_bin or new_bin:
        diff_str = f"--- a/{rel}\n+++ b/{rel}\n[binary file changed]\n"
        return FileChange(
            rel=rel,
            kind=kind,
            diff=diff_str,
            added=0,
            removed=0,
            new_bytes=new_bytes or b"",
            mode=mode,
            drift=drift,
        )

    diff_lines = list(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{rel}",
            tofile=f"b/{rel}",
        )
    )
    diff_str = "".join(diff_lines)
    added = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))
    return FileChange(
        rel=rel,
        kind=kind,
        diff=diff_str,
        added=added,
        removed=removed,
        new_bytes=new_bytes or b"",
        mode=mode,
        drift=drift,
    )


def _has_symlink_component(root: Path, rel: str) -> bool:
    """True if `rel` or any intermediate ancestor under `root` is a symlink."""
    cur = root
    for part in Path(rel).parts:
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


def _validate_target_path(root: Path, rel: str) -> tuple[Path | None, str | None]:
    """Verify `rel` under `root` crosses no symlink, fence, `.git`, or sensitive path."""
    if _has_symlink_component(root, rel):
        return None, f"refusing symlink path in real project: {rel}"
    dest = files.resolved(rel, root)
    if dest is None or not files.contains(root, dest):
        return None, f"refusing path outside workspace root: {rel}"
    if files.contains_fence(root / ".git", dest):
        return None, f"refusing .git path: {rel}"
    if files.is_sensitive_path(rel, str(root)) or files.is_sensitive_path(str(dest), str(root)):
        return None, f"refusing sensitive path: {rel}"
    return dest, None


def create_workspace(root: str | Path, workspaces_dir: Path) -> WorkspaceSession:
    """Create a fresh isolated Copy-on-Write workspace clone of `root`."""
    root_path = Path(root).resolve()
    ws_parent = Path(workspaces_dir).resolve()
    owner_home = Path.home().resolve()
    if root_path in (Path("/"), owner_home, Path("/Users"), Path("/Volumes")):
        raise ValueError(
            f"refusing to clone broad root directory ({root_path}); cd into a project first."
        )
    if files.contains(root_path, ws_parent):
        raise ValueError(
            f"refusing recursive workspace clone: {workspaces_dir} lies inside {root_path}."
        )
    run_id = uuid.uuid4().hex[:12]
    run_dir = ws_parent / run_id
    base = run_dir / "base"
    work = run_dir / "work"
    scratch = run_dir / "scratch"
    paths.ensure_private_dir(ws_parent)
    paths.ensure_private_dir(run_dir)
    paths.ensure_private_dir(base)
    paths.ensure_private_dir(work)
    paths.ensure_private_dir(scratch)
    strategy = clone_tree(root_path, base)
    clone_tree(base, work)
    return WorkspaceSession(
        root=root_path,
        root_str=str(root),
        run_dir=run_dir,
        base=base,
        work=work,
        scratch=scratch,
        strategy=strategy,
    )


def build_apply_plan(ws: WorkspaceSession, summary: str = "") -> WorkspaceApplyPlan:
    """Compute one consolidated multi-file diff + test summary from `ws.base` -> `ws.work`."""
    base_files, base_sens, _ = _walk_regular_files(ws.base)
    work_files, work_sens, blocked = _walk_regular_files(ws.work)
    for rel in sorted(set(base_sens) | set(work_sens)):
        b_s = base_sens.get(rel)
        w_s = work_sens.get(rel)
        if (b_s.read_bytes() if b_s else None) != (w_s.read_bytes() if w_s else None):
            blocked.append(f"sensitive path cannot be applied from workspace: {rel}")
    all_rels = sorted(set(base_files) | set(work_files))
    changes: list[FileChange] = []
    drift_files: list[str] = []

    for rel in all_rels:
        b_path = base_files.get(rel)
        w_path = work_files.get(rel)
        b_bytes = b_path.read_bytes() if b_path is not None else None
        w_bytes = w_path.read_bytes() if w_path is not None else None
        if b_bytes == w_bytes:
            continue
        _, err = _validate_target_path(ws.root, rel)
        if err is not None:
            blocked.append(err)
            continue
        live_path = ws.root / rel
        live_bytes: bytes | None = None
        if live_path.is_file() and not live_path.is_symlink():
            live_bytes = live_path.read_bytes()
        elif live_path.exists() or live_path.is_symlink():
            live_bytes = b"__non_regular__"
        drift = live_bytes != b_bytes
        if drift:
            drift_files.append(rel)
        mode = stat.S_IMODE(w_path.stat().st_mode) if w_path is not None else 0o644
        changes.append(_diff_entry(rel, b_bytes, w_bytes, mode, drift))

    diffs = [c.diff for c in changes if c.diff]
    full_diff = "\n".join(diffs)
    if len(full_diff) > MAX_CARD_DIFF_CHARS:
        full_diff = (
            full_diff[:MAX_CARD_DIFF_CHARS]
            + f"\n... [diff truncated at {MAX_CARD_DIFF_CHARS} chars; "
            f"{len(changes)} file(s) changed]"
        )

    note_parts: list[str] = []
    if summary.strip():
        note_parts.append(summary.strip())
    if changes:
        listed = ", ".join(f"{c.kind}:{c.rel}" for c in changes[:12])
        if len(changes) > 12:
            listed += f", +{len(changes) - 12} more"
        note_parts.append(f"Files ({len(changes)}): {listed}")
    if ws.commands:
        tail = ws.commands[-5:]
        cmds = "; ".join(f"{cmd} -> exit {code}" for cmd, code in tail)
        note_parts.append(f"Workspace commands ({len(ws.commands)}): {cmds}")
    if drift_files:
        note_parts.append(
            "WARNING — modified in real project since clone started: "
            + ", ".join(drift_files[:8])
        )
    if blocked:
        note_parts.append("Skipped/blocked entries: " + "; ".join(blocked[:5]))

    return WorkspaceApplyPlan(
        session=ws,
        target=Path(ws.root_str),
        changes=tuple(changes),
        diff=full_diff,
        added=sum(c.added for c in changes),
        removed=sum(c.removed for c in changes),
        note="\n".join(note_parts),
        errors=tuple(blocked),
    )


def commit_apply(plan: WorkspaceApplyPlan) -> str:
    """Apply verified workspace changes atomically into the real project root."""
    ws = plan.session
    root = ws.root
    if not plan.changes:
        return "[workspace had no changes to apply]"
    validated: list[tuple[FileChange, Path]] = []
    for change in plan.changes:
        dest, err = _validate_target_path(root, change.rel)
        if err is not None or dest is None:
            raise ValueError(err or f"invalid destination: {change.rel}")
        validated.append((change, dest))
    applied = 0
    for change, dest in validated:
        if change.kind == "delete":
            if dest.exists() and not dest.is_symlink():
                dest.unlink()
                applied += 1
        else:
            existing_mode = stat.S_IMODE(dest.stat().st_mode) if dest.exists() else change.mode
            atomic_write.publish(dest, change.new_bytes, private=False)
            os.chmod(dest, existing_mode)
            applied += 1
    ws.applied = True
    ws.cleanup()
    return f"Applied {applied} file(s) (+{plan.added} -{plan.removed}) from isolated workspace."
