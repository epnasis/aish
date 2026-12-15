"""Hatchling wheel hook that stamps git & build metadata into `aish/_build_info.json`."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


def _git(root: Path, *args: str) -> str:
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return res.stdout.strip() if res.returncode == 0 else ""


class BuildInfoHook(BuildHookInterface):
    """Include build metadata inside built wheels without dirtying the source tree."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._tmp_dir: tempfile.TemporaryDirectory[str] | None = None

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        root = Path(self.root)
        commit_full = _git(root, "rev-parse", "HEAD")
        commit_short = commit_full[:8] if commit_full else ""
        dirty = bool(_git(root, "status", "--porcelain"))
        exact_tag = _git(root, "describe", "--tags", "--exact-match", "HEAD")
        epoch = os.environ.get("SOURCE_DATE_EPOCH")
        if epoch and epoch.isdigit():
            built_at = datetime.fromtimestamp(int(epoch), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        else:
            built_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        payload = {
            "version": self.metadata.version,
            "tag": exact_tag or f"v{self.metadata.version}",
            "commit": commit_short,
            "commit_full": commit_full,
            "dirty": dirty,
            "built_at": built_at,
        }
        self._tmp_dir = tempfile.TemporaryDirectory(prefix="aish-build-info-")
        info_path = Path(self._tmp_dir.name) / "_build_info.json"
        info_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        build_data.setdefault("force_include", {})[str(info_path)] = "aish/_build_info.json"

    def finalize(self, version: str, build_data: dict[str, Any], artifact_path: str) -> None:
        if self._tmp_dir is not None:
            self._tmp_dir.cleanup()
            self._tmp_dir = None
