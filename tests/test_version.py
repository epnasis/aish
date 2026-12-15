"""Semantic versioning, wheel build-info stamping, and CLI `--version`."""

from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from aish import __version__, version


class TestVersionModule:
    def test_semver_parse_and_bump(self) -> None:
        assert version.parse_semver("0.2.0") == (0, 2, 0, "", "")
        assert version.parse_semver("v1.4.2-rc.1+build5") == (1, 4, 2, "rc.1", "build5")
        assert version.bump_semver("0.2.0", "patch") == "0.2.1"
        assert version.bump_semver("0.2.3", "minor") == "0.3.0"
        assert version.bump_semver("0.2.3", "major") == "1.0.0"
        assert version.bump_semver("0.2.0", "1.0.0") == "1.0.0"
        with pytest.raises(ValueError):
            version.parse_semver("not-a-version")

    def test_package_exposes_valid_semver(self) -> None:
        version.parse_semver(__version__)
        info = version.build_info()
        assert info.version == __version__
        assert info.tag.startswith("v")
        assert info.release_url == f"https://github.com/epnasis/aish/releases/tag/{info.tag}"
        if info.commit_full:
            assert info.commit == info.commit_full[:8]
            assert info.commit_url == f"https://github.com/epnasis/aish/commit/{info.commit_full}"

    def test_wheel_build_info_takes_precedence(self, monkeypatch) -> None:
        stamped = {
            "version": "1.2.3",
            "tag": "v1.2.3",
            "commit": "deadbeef",
            "commit_full": "deadbeef" * 5,
            "dirty": False,
            "built_at": "2026-12-15T20:00:00Z",
        }
        monkeypatch.setattr(version, "_read_wheel_build_info", lambda: stamped)
        info = version.collect_build_info()
        assert info.source == "wheel"
        assert info.display == "v1.2.3 (deadbeef)"
        assert info.built_at == "2026-12-15T20:00:00Z"
        assert info.release_url == "https://github.com/epnasis/aish/releases/tag/v1.2.3"
        assert info.commit_url == f"https://github.com/epnasis/aish/commit/{'deadbeef' * 5}"

    def test_hatch_build_hook_writes_build_info_without_dirtying_tree(self, tmp_path) -> None:
        repo = Path(__file__).resolve().parent.parent
        wheel_out = tmp_path / "dist"
        res = subprocess.run(
            ["uv", "build", "--offline", "--wheel", "--out-dir", str(wheel_out)],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            pytest.skip(f"offline wheel build unavailable: {res.stderr.strip()}")
        wheels = list(wheel_out.glob("aish-*.whl"))
        assert len(wheels) == 1
        with zipfile.ZipFile(wheels[0]) as zf:
            raw = zf.read("aish/_build_info.json").decode("utf-8")
        data = json.loads(raw)
        assert data["version"] == __version__
        assert data["built_at"].endswith("Z")
        assert not (repo / "aish" / "_build_info.json").exists()


class TestVersionCli:
    def test_cli_version_flag(self, monkeypatch, capsys) -> None:
        from aish import cli

        monkeypatch.setattr(sys, "argv", ["aish", "--version"])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        out = capsys.readouterr().out
        assert f"aish v{__version__}" in out
