#!/usr/bin/env bash
# Bump SemVer in pyproject.toml, commit on main, and create annotated git tag vX.Y.Z.
set -euo pipefail

PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
TARGET="${1:?usage: release.sh <patch|minor|major|X.Y.Z> [--push]}"
PUSH=0
[ "${2:-}" = "--push" ] && PUSH=1

cd "$PROJECT"

branch="$(git rev-parse --abbrev-ref HEAD)"
if [ "$branch" != "main" ]; then
    echo "[!] refusing release: current branch is '$branch', expected 'main'" >&2
    exit 1
fi
if [ -n "$(git status --porcelain)" ]; then
    echo "[!] refusing release: working tree is dirty" >&2
    exit 1
fi

current="$(uv run --quiet python -c 'from aish.version import semver; print(semver())')"
next="$(uv run --quiet python -c "from aish.version import bump_semver; print(bump_semver('${current}', '${TARGET}'))")"
tag="v${next}"

if git rev-parse -q --verify "refs/tags/${tag}" >/dev/null; then
    echo "[!] tag ${tag} already exists" >&2
    exit 1
fi

echo "[*] bumping version: v${current} -> ${tag}"
uv run --quiet python -c "
from pathlib import Path
import re
p = Path('pyproject.toml')
text = p.read_text(encoding='utf-8')
updated, n = re.subn(r'(?m)^version\s*=\s*\"[^\"]+\"', f'version = \"${next}\"', text, count=1)
assert n == 1, 'could not update [project] version in pyproject.toml'
p.write_text(updated, encoding='utf-8')
"

uv lock
git add pyproject.toml uv.lock
git commit -m "release: ${tag}"
git tag -a "${tag}" -m "aish ${tag}"
echo "[+] created commit and annotated tag ${tag}"

if [ "$PUSH" -eq 1 ]; then
    echo "[*] pushing main and ${tag} to origin"
    git push origin main "${tag}"
else
    echo "[*] next: run 'make ship' and 'git push origin main ${tag}' (triggers GitHub Release)"
fi
