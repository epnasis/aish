"""Harvest (#450): mine session logs into quarantined skill/memory/playbook proposals.

Proposals land strictly under `~/.config/aish/proposals/` with `status: proposed`
and explicit `provenance: clean|tainted` metadata. Automatic preflight/index/recall
loaders NEVER read `proposals/`; promotion requires explicit owner confirmation.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import (
    atomic_write,
    browse_playbooks,
    curate,
    explain,
    files,
    paths,
    provenance,
    session,
    skills,
)
from .session import synthetic_kind

HARVEST_DAYS = 14
PROPOSALS_MAX = 10
MIN_WORKFLOW_STEPS = 2
MIN_REPEATS = 2
BODY_MAX_CHARS = 1500
CLEAN = "clean"
TAINTED = "tainted"
RATING_UP = "up"
RATING_DOWN = "down"

_THINK_RE = re.compile(r"<think>.*?</think>", re.S)

#: Native tools safe from external untrusted data unless reading outside artefact stores.
NATIVE_LOCAL_TOOLS = frozenset({
    "read_docs",
    "read_file",
    "write_file",
    "edit_file",
    "run_command",
    "processes",
    "read_skill",
    "remember",
    "forget_memory",
    "create_skill",
    "create_rule",
    "edit_rule",
    "retire_rule",
    "workspace",
    "plan",
})

UNTRUSTED_TOOLS = frozenset({
    "read_url",
    "web_search",
    "browse",
    "browse_act",
    "browse_fill",
    "fetch_binary",
    "read_pdf",
    "read_media",
    "show_image",
    "show_video",
    "read_tool_output",
    "recall",
    "use_skill",
    "agent",
    "find_skill",
    "update_skill",
    "cases",
    "inbox_preferences",
    "inbox_items",
    "read_email",
})

_SECRET_PATTERNS = (
    re.compile(r"Bearer\s+\S{8,}", re.I),
    re.compile(r"Basic\s+[A-Za-z0-9+/=]{8,}", re.I),
    re.compile(r"https?://[^\s/:@]+:[^\s/@]+@[^\s/]+", re.I),
    re.compile(r"\b(?:sk|ghp|gho|glpat|xox[a-z])-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"\b(?:sk_live|pk_live|github_pat)_[A-Za-z0-9_\-]{10,}"),
    re.compile(r"\b(?:AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_\-]{20,})"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{4,}"),
    re.compile(r"(?i)\b(?:password|passwd|api[_-]?key|token|secret)\s*[:=]\s*\S{6,}"),
    re.compile(r"(?i)--(?:password|passwd|token|secret|api-key)\s+\S{4,}"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
)
_SAFE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,78}$")


def proposals_dir() -> Path:
    """Return the quarantined proposal queue directory outside `skills/` and `memory/`."""
    return paths.config_home() / "proposals"


def contains_secret(text: str) -> bool:
    """Return True if `text` carries credential/token patterns that must never be proposed."""
    raw = text or ""
    return any(p.search(raw) for p in _SECRET_PATTERNS)


def redact_secrets(text: str) -> str:
    """Scrub secret-like literals before writing proposal excerpts."""
    out = text or ""
    for pat in _SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out


def _slugify(kind: str, seed: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", seed.lower()).strip("-")[:48] or "item"
    digest = hashlib.sha256(f"{kind}:{seed}".encode()).hexdigest()[:8]
    return f"{kind}-{base}-{digest}"


@dataclass
class TaskTrace:
    session_id: str
    ts: str
    turn: str
    prompt: str
    tools: list[tuple[str, str]]
    tainted: bool
    has_secret: bool = False
    rating: str = ""
    hosts: list[str] = field(default_factory=list)


@dataclass
class ProposalCandidate:
    kind: str  # "skill" | "memory" | "playbook"
    slug: str
    title: str
    description: str
    body: str
    provenance: str  # CLEAN | TAINTED
    domain: str = ""
    source_sessions: list[str] = field(default_factory=list)
    score: int = 1


@dataclass
class HarvestReport:
    scanned_sessions: int = 0
    scanned_tasks: int = 0
    proposals_written: int = 0
    skipped_existing: int = 0
    skipped_secrets: int = 0
    written_paths: list[Path] = field(default_factory=list)


def _hosts_from_text(text: str) -> list[str]:
    hosts: list[str] = []
    for match in re.findall(r"https?://[^\s)\"'>]+", text or ""):
        host = browse_playbooks.normalize_domain(match)
        if host and host not in hosts:
            hosts.append(host)
    return hosts


def _iter_recent_sessions(
    state_dir: Path, *, days: int = HARVEST_DAYS, now: datetime | None = None
) -> list[Path]:
    sessions_dir = explain.state_dir() if state_dir is None else Path(state_dir)
    if not sessions_dir.is_dir():
        return []
    anchor = now if now is not None else datetime.now()
    cutoff = (anchor - timedelta(days=max(1, days))).strftime("%Y%m%d")
    out: list[Path] = []
    for path in sorted(sessions_dir.glob("session-*.jsonl")):
        parts = path.stem.split("-", 2)
        if len(parts) >= 2 and parts[1].isdigit() and len(parts[1]) == 8:
            if parts[1] < cutoff:
                continue
        out.append(path)
    return out


def _is_untrusted_tool(tname: str, tsum: str, state_dir: Path) -> bool:
    if not tname:
        return True
    if tname in UNTRUSTED_TOOLS or "mail" in tname:
        return True
    if tname not in NATIVE_LOCAL_TOOLS:
        # Custom/plugin/MCP tools cannot be assumed clean.
        return True
    if tname == "read_skill":
        resolved = skills.resolve_skill(tsum, str(state_dir))
        if resolved is not None and resolved.third_party:
            return True
    if tname == "read_file" and (
        "/downloads/" in tsum.lower()
        or "/skill-runs/" in tsum.lower()
        or "/tmp/" in tsum.lower()
    ):
        return True
    return False


def _extract_session_tasks(
    path: Path, ratings: dict[str, dict], state_dir: Path
) -> list[TaskTrace]:
    tasks: list[TaskTrace] = []
    current: TaskTrace | None = None
    sid = path.stem
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []

    session_tainted = session.SessionLog.session_has_outside_content(path)

    for raw in lines:
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        rkind = rec.get("kind")
        if rkind == "origin":
            if str(rec.get("origin") or "user") != "user":
                session_tainted = True
                if current is not None:
                    current.tainted = True
            continue
        if rkind == "outside_content":
            session_tainted = True
            if current is not None:
                current.tainted = True
            continue
        if rkind == "message" and rec.get("role") == "user":
            raw_content = str(rec.get("content") or "")
            if synthetic_kind(raw_content) == "note":
                continue
            if current is not None:
                tasks.append(current)
            turn = str(rec.get("turn") or "")
            rated = ratings.get(turn, {}) if turn else {}
            r_val = str(rated.get("rating") or "")
            current = TaskTrace(
                session_id=sid,
                ts=str(rec.get("ts") or ""),
                turn=turn,
                prompt=" ".join(raw_content.split())[:300],
                tools=[],
                tainted=session_tainted,
                has_secret=contains_secret(raw_content),
                rating=r_val,
                hosts=_hosts_from_text(raw_content),
            )
        elif rkind == "trace" and current is not None:
            step = rec.get("step") or {}
            if not isinstance(step, dict):
                continue
            sk = step.get("kind")
            if bool(step.get("untrusted")):
                session_tainted = True
                current.tainted = True
            if sk == "tool":
                tname = str(step.get("name") or "")
                raw_sum = str(step.get("summary") or "")
                if contains_secret(raw_sum):
                    current.has_secret = True
                tsum = " ".join(raw_sum.split())[:200]
                if _is_untrusted_tool(tname, raw_sum.strip(), state_dir):
                    session_tainted = True
                    current.tainted = True
                current.tools.append((tname, tsum))
                for h in _hosts_from_text(raw_sum):
                    if h not in current.hosts:
                        current.hosts.append(h)
            elif sk == "knowledge":
                for item in step.get("items") or []:
                    if not isinstance(item, dict):
                        continue
                    slot = str(item.get("slot") or item.get("section") or "")
                    if slot == "third_party" or bool(item.get("third_party")):
                        session_tainted = True
                        current.tainted = True
        elif rkind == "message" and rec.get("role") == "tool" and current is not None:
            if contains_secret(str(rec.get("content") or "")):
                current.has_secret = True
    if current is not None:
        tasks.append(current)
    return tasks


def scan_sessions(
    state_dir: os.PathLike | str,
    *,
    days: int = HARVEST_DAYS,
    now: datetime | None = None,
) -> tuple[list[ProposalCandidate], int, int, int]:
    """Scan recent session logs and return `(candidates, n_sessions, n_tasks, n_secret_skips)`."""
    sdir = Path(state_dir)
    ratings = curate.scan_ratings(sdir) if hasattr(curate, "scan_ratings") else {}
    files_list = _iter_recent_sessions(sdir, days=days, now=now)

    workflows: dict[tuple[str, ...], list[TaskTrace]] = {}
    domain_flows: dict[str, list[TaskTrace]] = {}
    positives: list[TaskTrace] = []
    n_tasks = 0
    secret_skips = 0

    for sf in files_list:
        for task in _extract_session_tasks(sf, ratings, sdir):
            n_tasks += 1
            joined = task.prompt + "\n" + "\n".join(s for _t, s in task.tools)
            if task.has_secret or contains_secret(joined):
                secret_skips += 1
                continue
            if task.rating == RATING_DOWN:
                continue
            tool_names = [t for t, _s in task.tools if t]
            if len(tool_names) >= MIN_WORKFLOW_STEPS:
                sig = tuple(tool_names[:6])
                workflows.setdefault(sig, []).append(task)
            browse_steps = [
                (t, s) for t, s in task.tools if t in ("browse", "browse_act", "browse_fill")
            ]
            if len(browse_steps) >= MIN_WORKFLOW_STEPS and task.hosts:
                domain_flows.setdefault(task.hosts[0], []).append(task)
            if task.rating == RATING_UP and len(task.prompt) >= 24:
                positives.append(task)

    candidates: list[ProposalCandidate] = []
    for sig, group in sorted(workflows.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(group) < MIN_REPEATS and not any(g.rating == RATING_UP for g in group):
            continue
        tainted = TAINTED if any(g.tainted for g in group) else CLEAN
        desc = f"Repeated workflow ({' -> '.join(sig[:4])})"
        examples = "\n".join(f"- {redact_secrets(g.prompt)}" for g in group[:3])
        body = (
            f"## Observed Workflow\n"
            f"Steps observed across {len(group)} task(s): `{' -> '.join(sig)}`\n\n"
            f"## Trigger Examples\n{examples}\n"
        )
        candidates.append(ProposalCandidate(
            kind="skill",
            slug=_slugify("skill", "-".join(sig)),
            title=desc,
            description=desc,
            body=body[:BODY_MAX_CHARS],
            provenance=tainted,
            source_sessions=sorted({g.session_id for g in group})[:5],
            score=len(group),
        ))

    for dom, group in sorted(domain_flows.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        steps = [f"- `{t}`: {redact_secrets(s)}" for t, s in group[0].tools if "browse" in t][:8]
        body = (
            f"Observed browser flow on `{dom}` across {len(group)} task(s):\n"
            + "\n".join(steps)
        )
        candidates.append(ProposalCandidate(
            kind="playbook",
            slug=_slugify("playbook", dom),
            title=f"Site navigation playbook for {dom}",
            description=f"Site navigation steps observed on {dom}",
            body=body[:BODY_MAX_CHARS],
            provenance=TAINTED,
            domain=dom,
            source_sessions=sorted({g.session_id for g in group})[:5],
            score=len(group),
        ))

    for task in positives:
        if any(c.kind == "skill" and task.session_id in c.source_sessions for c in candidates):
            continue
        tainted = TAINTED if task.tainted else CLEAN
        clean_prompt = redact_secrets(task.prompt)
        candidates.append(ProposalCandidate(
            kind="memory",
            slug=_slugify("memory", clean_prompt),
            title=clean_prompt[:80],
            description=f"Positively rated pattern: {clean_prompt[:120]}",
            body=f"Task confirmed helpful:\n- {clean_prompt}\n",
            provenance=tainted,
            source_sessions=[task.session_id],
            score=2,
        ))

    return candidates, len(files_list), n_tasks, secret_skips


def render_proposal(
    cand: ProposalCandidate,
    *,
    now: float | None = None,
    refined_body: str | None = None,
) -> str:
    """Render a candidate as round-trip-validated quarantined proposal Markdown."""
    ts = round(time.time() if now is None else float(now), 3)
    raw_body = refined_body if refined_body is not None else cand.body
    safe_body = provenance.disarm_markers(redact_secrets(raw_body)).strip()[:BODY_MAX_CHARS]
    safe_title = skills.frontmatter_value(
        provenance.disarm_markers(redact_secrets(cand.title))
    )
    safe_desc = skills.frontmatter_value(
        provenance.disarm_markers(redact_secrets(cand.description))
    )
    sessions = ", ".join(skills.frontmatter_value(s) for s in cand.source_sessions)
    lines = [
        "---",
        f"name: {skills.frontmatter_value(cand.slug)}",
        f"kind: {skills.frontmatter_value(cand.kind)}",
        f"title: {safe_title}",
        f"description: {safe_desc}",
        "status: proposed",
        "reviewed: false",
        f"provenance: {skills.frontmatter_value(cand.provenance)}",
    ]
    if cand.domain:
        lines.append(f"domain: {skills.frontmatter_value(cand.domain)}")
    lines.extend([
        f"source_sessions: {sessions}",
        f"harvested_at: {ts}",
        "---",
        "",
        safe_body,
        "",
    ])
    text = "\n".join(lines)
    meta, body = browse_playbooks.parse_header(text)
    if (
        str(meta.get("status", "")) != "proposed"
        or str(meta.get("reviewed", "")).lower() != "false"
        or str(meta.get("provenance", "")) != cand.provenance
        or not body.strip()
    ):
        raise ValueError("proposal frontmatter round-trip check failed")
    return text


def harvest_sessions(
    state_dir: os.PathLike | str,
    *,
    days: int = HARVEST_DAYS,
    max_proposals: int = PROPOSALS_MAX,
    dry_run: bool = False,
    judge: Callable[[str], str] | None = None,
    now: datetime | None = None,
) -> HarvestReport:
    """Mine recent sessions and queue Markdown proposals in `~/.config/aish/proposals/`."""
    candidates, n_sessions, n_tasks, secret_skips = scan_sessions(
        state_dir, days=days, now=now
    )
    report = HarvestReport(
        scanned_sessions=n_sessions,
        scanned_tasks=n_tasks,
        skipped_secrets=secret_skips,
    )
    root = proposals_dir()
    if root.is_symlink():
        raise ValueError("proposals directory cannot be a symlink")
    if not dry_run:
        paths.ensure_private_dir(root)

    for cand in candidates[: max(0, max_proposals)]:
        if not _SAFE_SLUG_RE.match(cand.slug):
            continue
        target = root / f"{cand.slug}.md"
        if target.exists():
            report.skipped_existing += 1
            continue
        refined: str | None = None
        if judge is not None and not dry_run:
            prompt = (
                f"Summarize this observed {cand.kind} cleanly without adding credentials:\n"
                f"Title: {cand.title}\n{cand.body}"
            )
            raw_judged = judge(prompt)
            if isinstance(raw_judged, str):
                cleaned = _THINK_RE.sub("", raw_judged).strip()
                if cleaned and not contains_secret(cleaned):
                    refined = cleaned
        text = render_proposal(cand, refined_body=refined)
        if not dry_run:
            if target.is_symlink() or not files.contains_fence(
                root.resolve(), target.resolve()
            ):
                continue
            atomic_write.publish(target, text, encoding="utf-8", private=True)
        report.proposals_written += 1
        report.written_paths.append(target)
    return report


def list_proposals() -> list[dict[str, Any]]:
    """Return metadata for all queued proposals under `~/.config/aish/proposals/`."""
    root = proposals_dir()
    if not root.is_dir() or root.is_symlink():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.md")):
        if path.is_symlink() or not files.contains_fence(root.resolve(), path.resolve()):
            continue
        try:
            raw = path.read_text(encoding="utf-8")
            meta, body = browse_playbooks.parse_header(raw)
        except (OSError, ValueError):
            continue
        if not meta:
            continue
        out.append({
            "slug": str(meta.get("name") or path.stem),
            "kind": str(meta.get("kind") or ""),
            "title": str(meta.get("title") or ""),
            "status": str(meta.get("status") or ""),
            "provenance": str(meta.get("provenance") or TAINTED),
            "domain": str(meta.get("domain") or ""),
            "path": str(path),
            "body": body.strip(),
        })
    return out


def _rewrite_proposal_promoted(src: Path, raw_text: str) -> None:
    header, body = skills.split_frontmatter(raw_text)
    if not header:
        return
    new_lines: list[str] = []
    for line in header.splitlines():
        key = line.partition(":")[0].strip().lower()
        if key == "status":
            new_lines.append("status: promoted")
        elif key == "reviewed":
            new_lines.append("reviewed: true")
        else:
            new_lines.append(line)
    updated = "---\n" + "\n".join(new_lines) + "\n---\n" + body
    atomic_write.publish(src, updated, encoding="utf-8", private=True)


def promote_proposal(
    slug: str,
    *,
    approve: bool = False,
    allow_tainted: bool = False,
) -> Path:
    """Explicitly promote one owner-approved proposal with taint and round-trip guards."""
    if not approve:
        raise PermissionError("proposal promotion requires explicit approve=True confirmation")
    clean_slug = str(slug or "").strip()
    if clean_slug.endswith(".md"):
        clean_slug = clean_slug[:-3]
    if (
        not _SAFE_SLUG_RE.match(clean_slug)
        or "/" in str(slug)
        or "\\" in str(slug)
        or ".." in str(slug)
    ):
        raise ValueError(f"invalid proposal slug: {slug!r}")
    root = proposals_dir()
    if not root.is_dir() or root.is_symlink():
        raise FileNotFoundError(f"proposal not found: {clean_slug}")
    src = root / f"{clean_slug}.md"
    if not src.is_file() or src.is_symlink() or not files.contains_fence(
        root.resolve(), src.resolve()
    ):
        raise FileNotFoundError(f"proposal not found: {clean_slug}")
    raw_text = src.read_text(encoding="utf-8")
    meta, body = browse_playbooks.parse_header(raw_text)
    if str(meta.get("status") or "").strip().lower() != "proposed":
        raise ValueError(f"proposal {clean_slug!r} is not in proposed status")
    prov = str(meta.get("provenance") or TAINTED).strip().lower()
    if prov != CLEAN and not allow_tainted:
        raise PermissionError(
            f"proposal {clean_slug!r} has provenance={prov!r}; pass allow_tainted=True after review"
        )
    kind = str(meta.get("kind") or "").strip().lower()
    if kind not in ("skill", "memory", "playbook"):
        raise ValueError(f"unsupported proposal kind: {kind!r}")
    raw_desc = str(meta.get("description") or clean_slug)
    if contains_secret(body) or contains_secret(raw_desc):
        raise ValueError(f"proposal {clean_slug!r} contains secret-like patterns")
    clean_body = provenance.disarm_markers(redact_secrets(body)).strip()
    clean_desc = skills.frontmatter_value(provenance.disarm_markers(redact_secrets(raw_desc)))
    if not clean_body:
        raise ValueError(f"proposal {clean_slug!r} has empty body")

    if kind == "playbook":
        dom = str(meta.get("domain") or "")
        dest = browse_playbooks.save_playbook(
            dom,
            clean_body,
            title=provenance.disarm_markers(str(meta.get("title") or dom)),
            source="harvest-approved",
        )
    elif kind == "skill":
        if prov == CLEAN:
            paths.ensure_private_dir(skills.GLOBAL_SKILLS_DIR)
            dest = skills.GLOBAL_SKILLS_DIR / f"{clean_slug}.md"
        else:
            # Tainted skills NEVER enter trusted GLOBAL_SKILLS_DIR: isolate in VENDOR_SKILLS_DIR.
            skill_dir = skills.VENDOR_SKILLS_DIR / clean_slug
            paths.ensure_private_dir(skill_dir)
            dest = skill_dir / "SKILL.md"
        doc = (
            "---\n"
            f"name: {skills.frontmatter_value(clean_slug)}\n"
            f"description: {clean_desc}\n"
            "---\n\n"
            f"{clean_body}\n"
        )
        pmeta, pbody = browse_playbooks.parse_header(doc)
        if pmeta.get("name") != clean_slug or not pbody.strip():
            raise ValueError("promoted skill frontmatter round-trip failed")
        atomic_write.publish(dest, doc, encoding="utf-8", private=True)
    else:
        if prov != CLEAN:
            raise PermissionError(
                "tainted memory proposals cannot be promoted into trusted GLOBAL_MEMORY_DIR"
            )
        paths.ensure_private_dir(skills.GLOBAL_MEMORY_DIR)
        dest = skills.GLOBAL_MEMORY_DIR / f"{clean_slug}.md"
        doc = (
            "---\n"
            f"name: {skills.frontmatter_value(clean_slug)}\n"
            f"description: {clean_desc}\n"
            "---\n\n"
            f"{clean_body}\n"
        )
        pmeta, pbody = browse_playbooks.parse_header(doc)
        if pmeta.get("name") != clean_slug or not pbody.strip():
            raise ValueError("promoted memory frontmatter round-trip failed")
        atomic_write.publish(dest, doc, encoding="utf-8", private=True)

    _rewrite_proposal_promoted(src, raw_text)
    return dest
