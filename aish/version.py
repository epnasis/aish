"""Semantic versioning and build metadata for aish."""

from __future__ import annotations

import importlib.metadata
import importlib.resources
import json
import re
import subprocess
import tomllib
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

GITHUB_REPO = "epnasis/aish"
SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)

_REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class BuildInfo:
    """Running build identity combining SemVer, git commit, and GitHub links."""

    version: str
    tag: str
    commit: str
    commit_full: str
    dirty: bool
    built_at: str
    source: str  # "wheel" | "git" | "package"

    @property
    def display(self) -> str:
        dirty_suffix = "+dirty" if self.dirty else ""
        if self.commit:
            return f"v{self.version}{dirty_suffix} ({self.commit})"
        return f"v{self.version}{dirty_suffix}"

    @property
    def release_url(self) -> str:
        return f"https://github.com/{GITHUB_REPO}/releases/tag/{self.tag}"

    @property
    def commit_url(self) -> str:
        if not self.commit_full:
            return ""
        return f"https://github.com/{GITHUB_REPO}/commit/{self.commit_full}"

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["display"] = self.display
        data["release_url"] = self.release_url
        data["commit_url"] = self.commit_url
        return data


def parse_semver(raw: str) -> tuple[int, int, int, str, str]:
    """Validate and parse a SemVer 2.0 string into (major, minor, patch, pre, build)."""
    match = SEMVER_RE.match(raw.strip().lstrip("v"))
    if not match:
        raise ValueError(f"invalid semantic version: {raw!r}")
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    return major, minor, patch, match.group(4) or "", match.group(5) or ""


def bump_semver(current: str, target: str) -> str:
    """Return next SemVer string for 'patch', 'minor', 'major', or an explicit SemVer."""
    major, minor, patch, _, _ = parse_semver(current)
    norm = target.strip().lower()
    if norm == "patch":
        return f"{major}.{minor}.{patch + 1}"
    if norm == "minor":
        return f"{major}.{minor + 1}.0"
    if norm == "major":
        return f"{major + 1}.0.0"
    c_major, c_minor, c_patch, pre, _ = parse_semver(target)
    suffix = f"-{pre}" if pre else ""
    return f"{c_major}.{c_minor}.{c_patch}{suffix}"


def _read_pyproject_version(repo_root: Path = _REPO_ROOT) -> str:
    pyproject = repo_root / "pyproject.toml"
    if not pyproject.is_file():
        return ""
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return ""
    raw = data.get("project", {}).get("version")
    return str(raw).strip() if isinstance(raw, str) else ""


def _read_package_version() -> str:
    try:
        return importlib.metadata.version("aish")
    except importlib.metadata.PackageNotFoundError:
        return ""


def _read_wheel_build_info() -> dict[str, Any] | None:
    try:
        resource = importlib.resources.files("aish").joinpath("_build_info.json")
        if not resource.is_file():
            return None
        parsed = json.loads(resource.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except (OSError, ValueError, TypeError, ModuleNotFoundError):
        return None


def _git(repo_root: Path, *args: str) -> str:
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return res.stdout.strip() if res.returncode == 0 else ""


def semver(repo_root: Path = _REPO_ROOT) -> str:
    """Fast SemVer lookup without spawning git."""
    wheel = _read_wheel_build_info()
    if wheel and isinstance(wheel.get("version"), str) and wheel["version"]:
        return wheel["version"]
    return _read_pyproject_version(repo_root) or _read_package_version() or "0.0.0"


@lru_cache(maxsize=1)
def build_info() -> BuildInfo:
    """Collect running version, git SHA, dirty status, and GitHub URLs."""
    return collect_build_info()


def collect_build_info(repo_root: Path = _REPO_ROOT) -> BuildInfo:
    """Uncached builder for `build_info()`, factored cleanly for tests."""
    wheel = _read_wheel_build_info()
    if wheel is not None:
        ver = str(wheel.get("version") or _read_package_version() or "0.0.0")
        tag = str(wheel.get("tag") or f"v{ver}")
        commit_full = str(wheel.get("commit_full") or "")
        commit = str(wheel.get("commit") or (commit_full[:8] if commit_full else ""))
        return BuildInfo(
            version=ver,
            tag=tag,
            commit=commit,
            commit_full=commit_full,
            dirty=bool(wheel.get("dirty", False)),
            built_at=str(wheel.get("built_at") or ""),
            source="wheel",
        )

    ver = _read_pyproject_version(repo_root) or _read_package_version() or "0.0.0"
    if (repo_root / ".git").exists():
        commit_full = _git(repo_root, "rev-parse", "HEAD")
        commit = commit_full[:8] if commit_full else ""
        exact_tag = _git(repo_root, "describe", "--tags", "--exact-match", "HEAD")
        dirty = bool(_git(repo_root, "status", "--porcelain"))
        return BuildInfo(
            version=ver,
            tag=exact_tag or f"v{ver}",
            commit=commit,
            commit_full=commit_full,
            dirty=dirty,
            built_at="",
            source="git" if commit_full else "package",
        )

    return BuildInfo(
        version=ver,
        tag=f"v{ver}",
        commit="",
        commit_full="",
        dirty=False,
        built_at="",
        source="package",
    )
