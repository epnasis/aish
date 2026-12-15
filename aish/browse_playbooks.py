"""Per-site advisory browse playbooks stored under `~/.config/aish/browse-playbooks/`.

Playbooks capture non-secret navigation hints per registrable domain (cookie
banner labels, pagination patterns, widget quirks, login paths) so repeated
browser runs avoid rediscovering a site's layout from scratch. They are strictly
advisory untrusted hints rendered below `UNTRUSTED_NOTE`: hard approval,
credential, and sandbox fences remain enforced in `agent_gates` and `browser`.
"""

from __future__ import annotations

import re
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from . import atomic_write, files, paths, provenance, skills

PLAYBOOK_MAX_CHARS = 1200
_SAFE_DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,118}[a-z0-9])?$")
_PUBLIC_SLD_PARTS = frozenset({"co", "com", "org", "net", "gov", "edu", "ac", "mil"})


def playbooks_dir() -> Path:
    """Return the owner-private per-site playbooks directory."""
    return paths.config_home() / "browse-playbooks"


def normalize_domain(host_or_url: str) -> str:
    """Extract and validate a safe lowercase host from a domain or URL."""
    raw = (host_or_url or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        parsed = urllib.parse.urlsplit(raw)
        host = (parsed.hostname or "").strip().lower()
    else:
        host = raw.split("/")[0].split(":")[0].strip().lower()
    if host.startswith("www.") and len(host) > 4:
        host = host[4:]
    if ".." in host or "/" in host or "\\" in host:
        return ""
    if not _SAFE_DOMAIN_RE.match(host) or "." not in host:
        return ""
    return host


@dataclass(frozen=True)
class SitePlaybook:
    domain: str
    title: str
    body: str
    source: str
    status: str
    updated_at: float
    path: Path


def _is_multi_part_public_suffix(host: str) -> bool:
    parts = host.split(".")
    return len(parts) == 2 and len(parts[1]) == 2 and parts[0] in _PUBLIC_SLD_PARTS


def _candidate_domains(host_or_url: str) -> list[str]:
    dom = normalize_domain(host_or_url)
    if not dom:
        return []
    parts = dom.split(".")
    out = [dom]
    if len(parts) > 2:
        parent = ".".join(parts[-2:])
        if _SAFE_DOMAIN_RE.match(parent) and not _is_multi_part_public_suffix(parent):
            out.append(parent)
    return out


def parse_header(raw: str) -> tuple[dict[str, str], str]:
    """Parse frontmatter using `skills.split_frontmatter`, rejecting duplicate keys."""
    header, body = skills.split_frontmatter(raw)
    meta: dict[str, str] = {}
    if not header:
        return meta, body
    if skills.frontmatter_duplicates(header):
        raise ValueError("duplicate frontmatter keys declared")
    for line in header.splitlines():
        if ":" not in line:
            continue
        k, _sep, v = line.partition(":")
        key = k.strip().lower()
        if not key:
            continue
        if key in meta:
            raise ValueError(f"duplicate frontmatter key {key!r}")
        meta[key] = v.strip()
    return meta, body


def _safe_under_dir(root: Path, path: Path) -> bool:
    if root.is_symlink() or path.is_symlink():
        return False
    return files.contains_fence(root.resolve(), path.resolve())


def _read_playbook_file(path: Path, root: Path | None = None) -> SitePlaybook | None:
    base = playbooks_dir() if root is None else root
    if not _safe_under_dir(base, path):
        return None
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        meta, body = parse_header(raw)
    except ValueError:
        return None
    if not meta and not body.strip():
        return None
    status = str(meta.get("status", "active")).strip().lower()
    if status == "disabled":
        return None
    stem_dom = normalize_domain(path.stem)
    dom = normalize_domain(str(meta.get("domain", "")))
    if not dom or dom != stem_dom:
        return None
    clean_body = provenance.disarm_markers(body).strip()[:PLAYBOOK_MAX_CHARS]
    if not clean_body:
        return None
    try:
        updated = float(meta.get("updated_at") or 0.0)
    except (TypeError, ValueError):
        updated = 0.0
    return SitePlaybook(
        domain=dom,
        title=str(meta.get("title") or dom).strip(),
        body=clean_body,
        source=str(meta.get("source") or "manual").strip(),
        status=status or "active",
        updated_at=updated,
        path=path,
    )


def save_playbook(
    host_or_url: str,
    body: str,
    *,
    title: str = "",
    source: str = "manual",
    now: float | None = None,
) -> Path:
    """Save an advisory per-site Markdown playbook under `~/.config/aish/browse-playbooks/`."""
    dom = normalize_domain(host_or_url)
    if not dom or _is_multi_part_public_suffix(dom):
        raise ValueError(f"invalid playbook domain: {host_or_url!r}")
    root = playbooks_dir()
    if root.is_symlink():
        raise ValueError("playbooks directory cannot be a symlink")
    paths.ensure_private_dir(root)
    ts = round(time.time() if now is None else float(now), 3)
    safe_title = skills.frontmatter_value(provenance.disarm_markers(title or f"{dom} notes"))
    safe_source = skills.frontmatter_value(source or "manual")
    clean_body = provenance.disarm_markers(body).strip()[:PLAYBOOK_MAX_CHARS]
    if not clean_body:
        raise ValueError("playbook body is empty")
    text = (
        "---\n"
        f"domain: {skills.frontmatter_value(dom)}\n"
        f"title: {safe_title}\n"
        f"source: {safe_source}\n"
        "status: active\n"
        f"updated_at: {ts}\n"
        "---\n\n"
        f"{clean_body}\n"
    )
    meta, parsed_body = parse_header(text)
    if normalize_domain(str(meta.get("domain", ""))) != dom or not parsed_body.strip():
        raise ValueError("playbook frontmatter round-trip check failed")
    target = root / f"{dom}.md"
    if target.is_symlink() or not files.contains_fence(root.resolve(), target.resolve()):
        raise ValueError(f"unsafe playbook target path: {target}")
    atomic_write.publish(target, text, encoding="utf-8", private=True)
    return target


def load_playbook(host_or_url: str) -> SitePlaybook | None:
    """Load active site playbook for `host_or_url` (exact host or non-public parent domain)."""
    root = playbooks_dir()
    if not root.is_dir() or root.is_symlink():
        return None
    for candidate in _candidate_domains(host_or_url):
        p = root / f"{candidate}.md"
        if p.is_file():
            loaded = _read_playbook_file(p, root)
            if loaded is not None:
                return loaded
    return None


def list_playbooks() -> list[SitePlaybook]:
    """Return all active per-site playbooks sorted by domain."""
    root = playbooks_dir()
    if not root.is_dir() or root.is_symlink():
        return []
    out: list[SitePlaybook] = []
    for path in sorted(root.glob("*.md")):
        loaded = _read_playbook_file(path, root)
        if loaded is not None:
            out.append(loaded)
    return out


def format_hint(host_or_url: str) -> str:
    """Format an explicit advisory note for the opened site, or '' when absent."""
    pb = load_playbook(host_or_url)
    if pb is None:
        return ""
    safe_body = pb.body.replace("[", "(").replace("]", ")")
    return (
        f"[SITE PLAYBOOK ({pb.domain}; advisory navigation hint only — "
        f"approval/credential gates still apply):\n{safe_body}]\n\n"
    )
