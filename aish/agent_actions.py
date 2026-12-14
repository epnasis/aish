"""Mutating/privileged tool handlers for Agent: skills, plugins, rules, and mail/task stores.

Extracted from `agent.py` so skill/tool/rule authoring, third-party skill runs,
subagent/researcher dispatch, file-write gating, mail-store verbs, and
automation scheduling live in a focused action-handlers module.
"""

from __future__ import annotations

import datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from . import files, rules, schedule, skill_grants, skillaudit, subagent, tools


def create_skill(agent: Any, args: dict) -> str:
    """Save or update a skill (#380) via diff-approval gate and near-duplicate check."""
    from . import agent as _agent

    name = str(args.get("name", "")).strip()
    disabled = args.get("disabled")
    dropped_keywords: list[str] = []
    kept_existing: list[bool] = []

    def keywords_dropped(dropped: list[str], kept: bool) -> None:
        dropped_keywords.extend(dropped)
        kept_existing.append(kept)

    path, text, refusal = _agent.skills.plan_skill(
        name,
        str(args.get("description", "") or ""),
        str(args.get("content", "") or ""),
        keywords=str(args.get("keywords", "") or ""),
        cwd=agent.cwd,
        semantic=agent.semantic.scores if agent.semantic is not None else None,
        force=bool(args.get("force", False)),
        expires=str(args.get("expires", "") or "") or None,
        disabled=None if disabled is None else bool(disabled),
        on_admission=partial(agent._record_admission, target="skill"),
        on_keywords_dropped=keywords_dropped,
    )
    unwritten_note = _agent.skills.dropped_keywords_note(dropped_keywords, written=False)
    dropped_note = _agent.skills.dropped_keywords_note(
        dropped_keywords, kept_existing=any(kept_existing)
    )
    if refusal:
        refusal += unwritten_note
        agent._note(f"→ {refusal}")
        if refusal.startswith("NOT saved"):
            return _agent._gate_outcome(refusal, decision="rejected")
        return refusal
    assert path is not None
    if agent.approve_write is None:
        return "ERROR: no write approver available; cannot save a skill." + unwritten_note
    verb = "updating" if path.exists() else "creating"
    agent._note(f"→ {verb} skill {name} at {_agent._display_path(path)}")
    commit_res = agent._commit_tool_file(path, text, executable=False)
    if commit_res is not None:
        if not unwritten_note:
            return commit_res
        meta = getattr(commit_res, "meta", None)
        noted = str(commit_res) + unwritten_note
        return _agent.tools.ToolOutcome(noted, **meta) if meta is not None else noted
    agent._note(f"→ saved skill {name}")
    entry = _agent.skills._parse(path, "skill")
    if not _agent.skills.entry_active(entry):
        reason = (
            "status: disabled"
            if entry.status == "disabled"
            else f"expired {entry.expires}"
        )
        return (
            f"Saved skill {name!r} at {path} — but it is retired "
            f"({reason}), so it will NOT be indexed, preloaded or "
            "recalled until re-enabled (create_skill with "
            "disabled=false)." + dropped_note
        )
    return (
        f"Saved skill {name!r} at {path}. It is indexed from the next "
        "task and preloaded when a task matches its description/keywords."
        + dropped_note
    )


def create_tool(agent: Any, args: dict) -> str:
    """Author a plugin tool (issue #141): lint first, then diff-approve manifest and wrapper."""
    from . import agent as _agent

    name = str(args.get("name", "")).strip()
    if not _agent.tool_plugins.NAME_RE.match(name):
        return f"ERROR: invalid tool name {name!r} (need [A-Za-z0-9_-], 1-64)."
    lang = str(args.get("wrapper_lang", "sh") or "sh").strip()
    if lang not in agent._WRAPPER_META:
        return f"ERROR: wrapper_lang must be one of {sorted(agent._WRAPPER_META)}."
    raw_schema = str(args.get("schema", "") or "{}").strip() or "{}"
    try:
        schema_obj = _agent.json.loads(raw_schema)
    except _agent.json.JSONDecodeError as exc:
        return f"ERROR: schema is not valid JSON ({exc})."

    wrapper_name, shebang = agent._WRAPPER_META[lang]
    wrapper_body = str(args.get("wrapper", ""))
    if not wrapper_body.strip():
        return "ERROR: wrapper (the executable script body) is required."
    if not wrapper_body.startswith("#!"):
        wrapper_body = f"{shebang}\n{wrapper_body}"
    if not wrapper_body.endswith("\n"):
        wrapper_body += "\n"

    mutating = "yes" if args.get("mutating") else "no"
    one_line = _agent.skills.frontmatter_value
    lines = [
        "---",
        f"name: {name}",
        f"description: {one_line(args.get('description', ''))}",
        f"exec: ./{wrapper_name}",
        f"mutating: {mutating}",
    ]
    preview = args.get("preview")
    if preview not in (None, "", False):
        lines.append(f"preview: {'yes' if preview is True else one_line(preview)}")
    if args.get("timeout"):
        lines.append(f"timeout: {int(args['timeout'])}")
    if one_line(args.get("prefer_over", "") or ""):
        lines.append(f"prefer_over: {one_line(args['prefer_over'])}")
    if one_line(args.get("secrets", "") or ""):
        lines.append(f"secrets: {one_line(args['secrets'])}")
    lines.append(f"returns: {one_line(args.get('returns', '') or '')}")
    lines.append(f"schema: {_agent.json.dumps(schema_obj)}")
    lines.append("---")
    lines.append(str(args.get("notes", "")).strip() or f"{name} tool.")
    manifest_text = "\n".join(lines) + "\n"

    with _agent.tempfile.TemporaryDirectory(prefix="aish-tool-lint-") as tmp:
        tdir = Path(tmp)
        (tdir / wrapper_name).write_text(wrapper_body, encoding="utf-8")
        _agent.os.chmod(tdir / wrapper_name, 0o755)
        (tdir / "TOOL.md").write_text(manifest_text, encoding="utf-8")
        errors = _agent.tool_plugins.lint(tdir / "TOOL.md")
    if errors:
        joined = "; ".join(e.split(": ", 1)[-1] for e in errors)
        return (
            f"ERROR: tool {name!r} did not validate: {joined}. "
            "Fix and call create_tool again."
        )

    if agent.approve_write is None:
        return "ERROR: no write approver available; cannot create a tool."

    if str(args.get("scope", "global")).strip() == "project":
        if not _agent.tool_plugins.INCLUDE_PROJECT_DIRS:
            return (
                "ERROR: scope 'project' is unavailable — project-scope tool "
                "discovery (./.aish/tools) is disabled pending a per-directory "
                "trust mechanism, so a project tool would never be discovered "
                "or run. Call create_tool again with scope 'global'."
            )
        base = Path(agent.cwd) / ".aish" / "tools" / name
    else:
        base = _agent.tool_plugins.GLOBAL_TOOLS_DIR / name

    agent._note(f"→ creating tool {name} in {_agent._display_path(base)}")
    manifest_res = agent._commit_tool_file(base / "TOOL.md", manifest_text, executable=False)
    if manifest_res is not None:
        return manifest_res
    wrapper_res = agent._commit_tool_file(base / wrapper_name, wrapper_body, executable=True)
    if wrapper_res is not None:
        return wrapper_res
    agent._plugin_sig = None
    agent._note(f"→ created tool {name} at {base}")
    result = f"Created tool {name!r} at {base}. It is available on the next step."
    prefer_over = [
        p.strip() for p in str(args.get("prefer_over", "") or "").split(",") if p.strip()
    ]
    stale = agent._reconcile_candidates(
        name, str(args.get("description", "")), prefer_over
    )
    if stale:
        listed = "\n".join(f"- [{e.kind}] {e.name}: {e.description}" for e in stale)
        result += (
            f"\n\nRECONCILE KNOWLEDGE (do this now): {name!r} is now the PREFERRED "
            "way to do this, so any saved skill/memory describing the OLD manual way "
            "must not stay and contradict it. These existing entries look related:\n"
            f"{listed}\n"
            f"For EACH: if it tells you to do this task by hand, UPDATE it to use the "
            f"{name!r} tool instead (edit the skill with edit_file, or remember() the "
            "correction), or forget_memory() it if it is purely the superseded "
            "command. KEEP entries that only add orthogonal context (labels, repo "
            "conventions, IDs). Then say what you changed."
        )
    return result


def reconcile_candidates(
    agent: Any, name: str, description: str, prefer_over: list[str]
) -> list:
    """Skills/memories that may conflict with a just-created tool (#150)."""
    from . import agent as _agent

    try:
        entries = _agent.skills.load_entries(agent.cwd, agent.lessons_path)
    except Exception:  # noqa: BLE001 — reconciliation must never break creation
        return []
    subject = set(_agent.skills._content_words(f"{name} {description}"))
    needles = [p.casefold() for p in prefer_over if p.strip()]
    scored: list[tuple[int, Any]] = []
    for entry in entries:
        text = f"{entry.name} {entry.description} {entry.body}".casefold()
        if needles and any(n in text for n in needles):
            scored.append((100, entry))
        elif len(subject & entry.words) >= 2:
            scored.append((len(subject & entry.words), entry))
    scored.sort(key=lambda pair: -pair[0])
    return [entry for _score, entry in scored[:6]]


def commit_tool_file(
    agent: Any, target: Path, content: str, executable: bool
) -> str | None:
    """Write one tool/skill file through the diff-approval gate."""
    from . import agent as _agent

    if fenced := _agent.skills.third_party_write_refusal(target, agent.cwd):
        return _agent._gate_outcome(
            _agent.THIRD_PARTY_NOT_WRITABLE.format(path=str(target), what=fenced),
            decision="blocked",
        )
    plan = _agent.files.plan_write(str(target), content, agent.cwd)
    if plan.error:
        return f"ERROR: {plan.error}"
    decision = agent.approve_write(plan)
    if isinstance(decision, _agent.Denied):
        agent._arm_stop_gate(decision.comment)
        return _agent._gate_outcome(
            _agent._with_feedback(_agent.WRITE_DENIED, decision.comment, card_said=None),
            decision="denied",
            comment=decision.comment,
        )
    if isinstance(decision, _agent.Approved):
        return _agent._gate_outcome(
            _agent.WRITE_HELD_FOR_ADJUSTMENT.format(comment=decision.comment),
            decision="held",
            comment=decision.comment,
        )
    if not decision:
        return _agent._gate_outcome(_agent.WRITE_DENIED, decision="denied")
    _agent.files.commit(plan)
    if executable:
        try:
            mode = _agent.os.stat(target).st_mode
            _agent.os.chmod(
                target, mode | _agent.stat.S_IEXEC | _agent.stat.S_IXGRP | _agent.stat.S_IXOTH
            )
        except OSError as exc:
            return f"ERROR: wrote {target} but could not make it executable: {exc}"
    return None


def rules_dir() -> Path:
    from . import agent as _agent

    return _agent.rules.rule_dirs()[0]


def rule_card(
    agent: Any, rule: rules.Rule, text: str, verb: str, could_not_express: str = ""
) -> str:
    """Render the owner-facing rule summary and historical retro-match for the card."""
    from . import agent as _agent

    parts = [f"{verb} rule '{rule.name}'", "", _agent.rules.explain(rule)]
    if could_not_express:
        parts += ["", f"NOT ENFORCED by this rule: {could_not_express}",
                  "Everything above IS enforced. Approve if that is worth "
                  "having on its own."]
    history = _agent.rules.past_turns(Path(agent.state_dir)) if agent.state_dir else []
    match = _agent.rules.retro_match(rule, history, meaning=agent._meaning_scorer())
    if match.per_call:
        parts += ["", "This arms on every turn and fires only on a matching "
                      "action — and past calls are not replayed here, so there "
                      "is no history to show."]
    elif match.checked:
        parts += ["", f"Over your last {match.checked} turns this would have "
                      f"bound on {len(match.bound)}."]
        for turn in match.bound[: agent.RULE_RETRO_SHOWN]:
            parts.append(f"  · {turn['prompt'][:100]}")
        if len(match.bound) > agent.RULE_RETRO_SHOWN:
            parts.append(f"  · … and {len(match.bound) - agent.RULE_RETRO_SHOWN} more")
        if not match.bound:
            parts.append("  (nothing in your history — it may still be right.)")
    return "\n".join(parts)


def write_rule(
    agent: Any,
    path: Path,
    text: str,
    rule: rules.Rule,
    verb: str,
    could_not_express: str = "",
) -> str:
    """Write a compiled rule through the diff-approval gate."""
    from . import agent as _agent

    if agent.approve_write is None:
        return "ERROR: no write approver available; cannot change rules."
    plan = _agent.files.plan_write(str(path), text, agent.cwd)
    if plan.error:
        return f"ERROR: {plan.error}"
    plan = _agent.dataclasses.replace(
        plan, note=agent._rule_card(rule, text, verb, could_not_express),
        rule=rule.name, rule_verb=verb,
    )
    decision = agent.approve_write(plan)
    if isinstance(decision, _agent.Denied):
        agent._arm_stop_gate(decision.comment)
        return _agent._gate_outcome(
            _agent._with_feedback(_agent.WRITE_DENIED, decision.comment, card_said=None),
            decision="denied",
            comment=decision.comment,
        )
    if isinstance(decision, _agent.Approved):
        return _agent._gate_outcome(
            _agent.WRITE_HELD_FOR_ADJUSTMENT.format(comment=decision.comment),
            decision="held",
            comment=decision.comment,
        )
    if not decision:
        return _agent._gate_outcome(_agent.WRITE_DENIED, decision="denied")
    _agent.files.commit(plan)
    return (
        f"{verb} rule '{rule.name}'.\n\n{_agent.rules.explain(rule)}\n\n"
        "It is in force from your next turn."
    )


def compiled_fields(
    agent: Any, args: dict, existing: dict | None = None
) -> dict | str:
    """Compile a natural-language rule request or pass named fields through."""
    from . import agent as _agent

    request = str(args.get("request", "") or "").strip()
    named = agent._rule_fields(args)
    if not request:
        return named
    spec = _agent.roles.session_model_spec(agent.provider, agent.model)
    if agent.rule_compiler is None and not spec:
        agent._compile_outcome("unreachable", spec, error="no model this backend can ask")
        if named:
            return named
        return (
            "ERROR: no model this backend can ask to turn that into a rule. "
            "Call create_rule again naming the fields directly."
        )
    try:
        ask = agent.rule_compiler or _agent.rule_compiler.make_compiler(spec)
    except Exception as exc:  # noqa: BLE001 — no backend is a fallback, not a crash
        agent._compile_outcome("unreachable", spec, error=str(exc))
        if named:
            return named
        return (
            f"ERROR: could not reach a model to turn that into a rule ({exc}). "
            "Call create_rule again naming the fields directly."
        )
    try:
        compiled = _agent.rule_compiler.compile_request(
            request, ask, agent._known_capabilities(), existing=existing
        )
    except Exception as exc:  # noqa: BLE001 — a dead backend is a fallback
        agent._compile_outcome("unreachable", spec, error=str(exc))
        if named:
            return named
        return (
            f"ERROR: could not reach a model to turn that into a rule ({exc}). "
            "Call create_rule again naming the fields directly."
        )
    if compiled.problem:
        agent._compile_outcome("no_rule", spec, rounds=compiled.rounds)
        return "ERROR: " + compiled.problem
    agent._compile_outcome(
        "partial" if compiled.dropped else "compiled", spec,
        rounds=compiled.rounds, dropped=compiled.dropped,
    )
    fields = {**compiled.fields, **named}
    if compiled.dropped:
        fields["_could_not_express"] = compiled.dropped
    return fields


def rule_file_lint(agent: Any, plan: files.WritePlan) -> str | None:
    """Refuse a raw write into the rules folder that would not lint."""
    from . import agent as _agent

    target = _agent.files.resolved(plan.target)
    if target is None or not _agent.files.within_roots(_agent.rules.rule_dirs(), target):
        return None
    if target.suffix != ".md":
        return None
    _rule, errors = _agent.rules.lint(
        plan.new,
        capabilities=agent._known_capabilities(),
        skill_names=agent._known_skill_names(),
    )
    if not errors:
        return None
    return (
        f"ERROR: {_agent._display_path(target)} is in the rules folder, which holds rule "
        f"files and nothing else — and that would not load as one: "
        f"{'; '.join(errors)} Use create_rule or edit_rule, which render the file "
        "for you and show the user what it means before it is saved."
    )


def create_rule(agent: Any, args: dict) -> str:
    """Author a rule (#205) via compile, unskippable lint, and card approval."""
    from . import agent as _agent

    name = str(args.get("name", "") or "").strip()
    path = agent._rule_path(name) if _agent.rules.NAME_RE.match(name) else None
    if path is not None and path.exists():
        return (
            f"ERROR: a rule named {name!r} already exists. Use edit_rule to change "
            "it — that carries over everything you do not name, so a rule cannot "
            "lose what it already did."
        )
    fields = agent._compiled_fields(args)
    if isinstance(fields, str):
        return fields
    fields = {**fields, "name": name or str(fields.get("name", "") or "")}
    if not _agent.rules.NAME_RE.match(str(fields["name"])):
        return (
            f"ERROR: invalid rule name {fields['name']!r} — lowercase letters, "
            "digits and hyphens, e.g. 'bounded-material'."
        )
    target = agent._rule_path(str(fields["name"]))
    if target.exists():
        return (
            f"ERROR: a rule named {fields['name']!r} already exists. Use edit_rule "
            "to change it — that carries over everything you do not name, so a "
            "rule cannot lose what it already did."
        )
    return agent._compile_and_write(fields, verb="Created")


def edit_rule(agent: Any, args: dict) -> str:
    """Patch named fields of an existing rule without regenerating unmentioned fields."""
    from . import agent as _agent

    name = str(args.get("name", "") or "").strip()
    path = agent._rule_path(name) if _agent.rules.NAME_RE.match(name) else None
    if path is None or not path.exists():
        return f"ERROR: no rule named {name!r} in {_agent._display_path(agent._rules_dir())}."
    try:
        current = _agent.rules.author_fields(path)
    except OSError as exc:
        return f"ERROR: could not read {_agent._display_path(path)} ({exc})."
    changes = agent._compiled_fields(args, existing=current)
    if isinstance(changes, str):
        return changes
    if not changes:
        return (
            "ERROR: edit_rule needs either `request` (what should change, in the "
            "user's words) or at least one field. Name only what changes — have: "
            f"{', '.join(agent.RULE_FIELD_ARGS)}."
        )
    fields = {**current, **changes, "name": name}
    return agent._compile_and_write(fields, verb="Updated")


def retire_rule(agent: Any, args: dict) -> str:
    """Reversibly disable a rule without deleting its file."""
    from . import agent as _agent

    name = str(args.get("name", "") or "").strip()
    path = agent._rule_path(name) if _agent.rules.NAME_RE.match(name) else None
    if path is None or not path.exists():
        return f"ERROR: no rule named {name!r} in {_agent._display_path(agent._rules_dir())}."
    try:
        text = _agent.rules.disable_text(path.read_text(encoding="utf-8"))
    except OSError as exc:
        return f"ERROR: could not read {_agent._display_path(path)} ({exc})."
    rule, _errors = _agent.rules.lint(text)
    if rule is None:
        rule = _agent.rules.Rule(
            name=name, description="(this rule does not compile)", prose="",
            trigger="unknown", tier=0, fail=_agent.rules.FAIL_DEFAULT, obligations=(),
            status="disabled",
        )
    return agent._write_rule(path, text, rule, verb="Retired")


def compile_and_write(agent: Any, fields: dict, verb: str) -> str:
    """Render rule fields -> lint -> card -> write."""
    from . import agent as _agent

    could_not_express = str(fields.pop("_could_not_express", "") or "")
    try:
        text = _agent.rules.render(fields)
    except _agent.rules.LintError as exc:
        return f"ERROR: {exc}"
    rule, errors = _agent.rules.lint(
        text,
        capabilities=agent._known_capabilities(),
        skill_names=agent._known_skill_names(),
    )
    if rule is None:
        return (
            f"ERROR: that rule did not validate: {'; '.join(errors)} "
            "Fix and call again."
        )
    return agent._write_rule(
        agent._rule_path(str(fields["name"])), text, rule, verb, could_not_express
    )


def import_skill(agent: Any, args: dict) -> str:
    """Stage, audit, and install a third-party skill (#139, #467) under one card."""
    from . import agent as _agent

    repo = str(args.get("repo", "")).strip()
    if not repo:
        return "ERROR: repo (https://github.com/<owner>/<repo>) is required."
    if agent.approve_import is None:
        return "ERROR: no import reviewer available; cannot import a skill."
    sub_path = str(args.get("path", "")).strip()
    try:
        name, description, imported, skipped, tmp = _agent.skill_import.stage(repo, sub_path)
    except _agent.skill_import.SkillImportError as exc:
        return f"ERROR: {exc}"
    imported, dropped_keywords = _agent.skill_import.english_manifest(imported)
    try:
        declared = name
        override = str(args.get("name", "")).strip()
        if override:
            if not _agent.skills.NAME_RE.match(override):
                return f"ERROR: invalid skill name {override!r}."
            name = override
        reserved = _agent.skill_import.reserved_name_error([name, declared])
        if reserved is not None:
            return f"ERROR: {reserved}; nothing was installed."
        clash = _agent.skill_import.existing_skill(sorted({name, declared}))
        if clash is not None:
            return f"ERROR: {_agent.skill_import.already_exists_error(clash)}"
        tree = _agent.skills.VENDOR_SKILLS_DIR
        dest = tree / name
        flags = (
            _agent.skill_import.safety_scan(imported)
            + _agent.skill_import.keywords_flag(dropped_keywords)
            + _agent.skill_env.card_flags(_agent.skill_env.needs((r, t) for r, t, _x in imported))
        )
        files_payload = [
            {"path": rel, "content": text, "lang": _agent.skill_import.lang_for(rel),
             "executable": is_exec}
            for rel, text, is_exec in imported
        ]
        audit = agent._audit_import(name, imported)
        agent._note(f"→ reviewing skill '{name}' ({len(imported)} files)")
        decision = agent.approve_import(
            name=name, description=description, files=files_payload,
            skipped=skipped, flags=flags, dest=str(dest), audit=audit.card(),
        )
        if isinstance(decision, _agent.Denied):
            agent._arm_stop_gate(decision.comment)
            return _agent._gate_outcome(
                _agent._with_feedback(
                    f"Import of {name!r} was DENIED — nothing was installed.",
                    decision.comment,
                    card_said=None,
                ),
                decision="denied",
                comment=decision.comment,
            )
        if not decision:
            return f"Import of {name!r} was denied — nothing was installed."
        try:
            _agent.skill_import.write_install(dest, _agent.skill_import.install_bytes(imported))
        except OSError as exc:
            return (
                f"ERROR importing {name!r} into {dest}: {exc}. Whatever was written "
                "before the failure is there; no lock entry was recorded."
            )
        env = _agent.skill_import.install_env(name, dest)
        lock_note = _agent.skill_import.lock_failure_note(
            tree, name, _agent.skill_import.source_label(repo),
            _agent.skill_import.lock_path(sub_path), _agent.skill_import.clone_commit(tmp), env,
            audit=audit,
        )
    finally:
        if tmp:
            _agent.shutil.rmtree(tmp, ignore_errors=True)
    agent._note(f"→ imported skill '{name}'")
    skipped_note = f" Skipped binary assets: {', '.join(skipped)}." if skipped else ""
    keywords_note = "".join(
        f" {flag}." for flag in _agent.skill_import.keywords_flag(dropped_keywords)
    )
    env_note = _agent.skill_env.install_note(env)
    env_note = f" {env_note[0].upper()}{env_note[1:]}." if env_note else ""
    lock_note = f" NOTE: {lock_note}." if lock_note else ""
    return (
        f"Imported third-party skill {name!r} into {dest} ({len(imported)} files)."
        f"{skipped_note}{keywords_note}{env_note}{lock_note} It is third-party: from "
        "the next task it is listed as such and never preloaded; use_skill(<name>) "
        "runs it in an isolated runner."
    )


def update_skill(agent: Any, args: dict) -> str | tools.ToolOutcome:
    """Update an installed third-party skill (#467 slice 4c) under the review card."""
    from . import agent as _agent

    name = str(args.get("name", "") or "").strip()
    if not name:
        return "ERROR: update_skill needs the installed skill's name."
    if agent.approve_import is None:
        return "ERROR: no import reviewer available; cannot update a skill."
    try:
        prepared = _agent.skill_update.prepare(name)
    except _agent.skill_import.SkillImportError as exc:
        return f"ERROR: {exc}"
    name = prepared.name
    files_payload = [
        {"path": rel, "content": text, "lang": _agent.skill_import.lang_for(rel),
         "executable": is_exec}
        for rel, text, is_exec in prepared.files
    ]
    audit = agent._audit_import(name, prepared.files)
    agent._note(f"→ reviewing an update of skill '{name}' ({prepared.counts()})")
    decision = agent.approve_import(
        name=name, description=prepared.description, files=files_payload,
        skipped=prepared.skipped, flags=prepared.flags(),
        dest=str(prepared.folder), audit=audit.card(), update=prepared.card(),
    )
    said = f"update {name} ({prepared.commits()})"
    if isinstance(decision, _agent.Denied):
        agent._arm_stop_gate(decision.comment)
        return _agent._gate_outcome(
            _agent._with_feedback(
                f"Update of {name!r} was DENIED — nothing was changed.",
                decision.comment, card_said=said,
            ),
            decision="denied", comment=decision.comment,
        )
    if isinstance(decision, _agent.Approved):
        return _agent._gate_outcome(
            _agent._tool_held("update_skill", decision.comment, card_said=said),
            decision="held", comment=decision.comment,
        )
    if not decision:
        return f"Update of {name!r} was denied — nothing was changed."
    try:
        applied = _agent.skill_update.apply(prepared, audit)
    except _agent.skill_import.SkillImportError as exc:
        return f"ERROR: {exc}"
    agent._note(f"→ updated skill '{name}'")
    notes = "".join(
        f" {n[0].upper()}{n[1:]}." for n in (*applied.notes, applied.grant) if n
    )
    return (
        f"Updated third-party skill {name!r} ({prepared.commits()}): "
        f"{prepared.counts()}.{notes} It is still third-party; use_skill(<name>) runs it."
    )


def audit_import(
    agent: Any, name: str, imported: list[tuple[str, str, bool]]
) -> skillaudit.Audit:
    """Run the isolated import auditor (#467 slice 3) and record its R7 trace."""
    from . import agent as _agent

    audit, charter, result = _agent.skillaudit.audit(
        name, [(rel, text) for rel, text, _x in imported], state_dir=agent.state_dir,
        chat=agent.skill_audit_chat, should_stop=agent._cancel.is_set,
    )
    if charter is not None and result is not None:
        agent._record_role(charter, result)
    else:
        agent._record_role_skip(_agent.skillaudit.AUDITOR, audit.why)
    return audit


def skill_inputs(agent: Any, raw: Any) -> tuple[list[str], str]:
    """Validate and resolve input files passed to a sandboxed third-party skill runner."""
    from . import agent as _agent

    items = [raw] if isinstance(raw, str) else list(raw or [])
    if len(items) > _agent.USE_SKILL_MAX_INPUTS:
        return [], f"at most {_agent.USE_SKILL_MAX_INPUTS} input files"
    state = Path(agent.state_dir) if agent.state_dir else _agent.paths.state_home()
    out: list[str] = []
    for item in items:
        path = str(item)
        target = _agent.files.resolved(path, agent.cwd)
        if target is None or not target.is_file():
            return [], f"{path!r} is not an existing file"
        if _agent.files.is_sensitive_path(str(target), agent.cwd):
            return [], f"{path!r} is a file that commonly holds secrets"
        if _agent.files.is_outside_roots(str(target), agent.cwd, agent.workspace_roots()):
            return [], f"{path!r} is outside this chat's folders"
        aish_tree = any(
            _agent.files.contains(tree, target) for tree in (state, _agent.paths.config_home())
        ) and not any(
            _agent.files.contains(store, target)
            for store in (agent.media_dir, agent.documents_dir, agent.transcripts_dir,
                          agent.tool_downloads_dir, agent.skill_runs_dir,
                          _agent.browser.downloads_dir())
        )
        if aish_tree or agent._in_third_party_skills(str(target)):
            return [], f"{path!r} is in aish's own files"
        out.append(str(target))
    return list(dict.fromkeys(out)), ""


def skill_run_home(agent: Any) -> Path:
    from . import agent as _agent

    if agent.state_dir is not None and agent.current_session is not None:
        return _agent.chat_skill_runs_dir(agent.state_dir, agent.current_session())
    return agent.skill_runs_dir


def skill_sources_approved() -> bool:
    from . import agent as _agent

    try:
        text = _agent.skills.SKILL_SOURCES_FILE.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return bool(_agent.skill_import.parse_sources(text)[0])


def find_skill(agent: Any, args: dict) -> str | tools.ToolOutcome:
    """Search owner-approved skill sources (#467 4a)."""
    from . import agent as _agent

    query = " ".join(str(args.get("query", "") or "").split())
    if not query:
        return "ERROR: find_skill needs a query."
    raw = args.get("refresh")
    refresh = raw is True or (
        not isinstance(raw, bool) and str(raw).strip().casefold() in ("true", "yes", "on", "1")
    )
    agent._note(f"→ find_skill: {query}" + (" (re-reading every source)" if refresh else ""))
    return _agent.skill_catalog.find(query, refresh=refresh)


def use_skill(agent: Any, args: dict) -> str | tools.ToolOutcome:
    """Run a third-party skill in Tier-S quarantine (#467 slice 2b)."""
    from . import agent as _agent

    name = str(args.get("name", "") or "").strip()
    brief = str(args.get("brief", "") or "").strip()
    if not name or not brief:
        return "ERROR: use_skill needs name and brief."
    if len(brief) > _agent.USE_SKILL_BRIEF_CHARS:
        return f"ERROR: brief is over {_agent.USE_SKILL_BRIEF_CHARS} characters."
    entry = _agent.skills.resolve_skill(name, agent.cwd)
    if entry is None or not entry.third_party:
        listed = ", ".join(e.name for e in _agent.skills.third_party_entries(agent.cwd)) or "none"
        own = " It is your own skill: read_skill it." if entry is not None else ""
        return f"ERROR: no third-party skill named {name!r}.{own} Third-party: {listed}."
    model_spec = _agent.roles.session_model_spec(agent.provider, agent.model)
    if not model_spec:
        return _agent._gate_outcome(
            _agent.USE_SKILL_NO_SEAM.format(provider=agent.provider), decision="blocked"
        )
    inputs, problem = agent._skill_inputs(args.get("inputs"))
    if problem:
        return f"ERROR: inputs: {problem}. Nothing ran."
    body = _agent.skills.load_skill(entry.name, [_agent.skills.VENDOR_SKILLS_DIR])
    if body.startswith(("ERROR", "NOTE")):
        return body
    assert entry.path is not None
    skill_dir = entry.path.parent if entry.path.name == "SKILL.md" else entry.path
    env = _agent.skill_env.locate(entry.name)
    if isinstance(env, str):
        return _agent._gate_outcome(
            _agent.USE_SKILL_ENV_BROKEN.format(skill=entry.name, problem=env),
            decision="blocked",
        )
    if agent.approve_tool is None:
        return _agent._gate_outcome(_agent.USE_SKILL_NO_APPROVER, decision="blocked")
    run_dir = agent._skill_run_home() / (
        _agent.time.strftime("%Y%m%d-%H%M%S") + "-" + entry.name + "-" + _agent.os.urandom(3).hex()
    )
    scratch = run_dir / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    confinement = agent._sandbox().prepare_skill(
        scratch, skill_dir, inputs,
        env=env.dir if env else "",
        interpreter=env.interpreter if env else "",
        prefix=env.prefix if env else "",
        path_env=_agent.os.environ.get("PATH", ""),
    )
    if not confinement:
        _agent.shutil.rmtree(run_dir, ignore_errors=True)
        return _agent._gate_outcome(
            _agent.USE_SKILL_NO_SANDBOX.format(observed=confinement.observed),
            decision="blocked",
        )
    preview = (
        f"Run the third-party skill {entry.name!r} in an isolated runner. It sees "
        f"only the brief; of your files it may read only the {len(inputs)} listed, "
        "the skill's own folder and its packages; every command runs in aish's sandbox "
        "with no network, and it writes only to its own scratch folder."
    )
    recorded = _agent.skill_import.recorded_hashes(
        _agent.skills.VENDOR_SKILLS_DIR, skill_dir.name
    )
    if recorded is None:
        preview += (
            " Its files have NO recorded review hashes, so aish did not check "
            "whether they changed since import."
        )
    card_args = dict(skill=entry.name, brief=brief, inputs=inputs)
    grant = agent._standing_skill_grant(entry.name, recorded, skill_dir)
    approved_by = _agent.skill_grants.STANDING_GRANT if grant else "card"
    decision: Any
    if grant is not None:
        decision = True
    else:
        offer = (
            _agent.skill_grants.Offer(entry.name, recorded)
            if recorded and _agent.skill_grants.readable()
            else None
        )
        decision = agent._ask_owner(_agent.ASKED_BY_SKILL, "use_skill", card_args, preview, offer)
        if isinstance(decision, _agent.AlwaysForSkill) and offer is not None:
            grant = _agent.skill_grants.record(offer, decision.how)
            agent.echo(
                f"✓ always for this skill: {entry.name!r} runs with no card while "
                f"its {len(recorded or {})} reviewed file(s) are unchanged — "
                f"`aish skill revoke {entry.name}` withdraws it"
                if grant else
                f"✗ Always for {entry.name!r} was NOT recorded: the grants file could "
                "not be read or written; this run is approved once"
            )
    if isinstance(decision, _agent.Denied):
        _agent.shutil.rmtree(run_dir, ignore_errors=True)
        agent._arm_stop_gate(decision.comment)
        return _agent._gate_outcome(
            _agent._with_feedback(_agent.USE_SKILL_DENIED, decision.comment, card_said=preview),
            decision="denied", comment=decision.comment,
        )
    if isinstance(decision, _agent.Approved):
        _agent.shutil.rmtree(run_dir, ignore_errors=True)
        return _agent._gate_outcome(
            _agent._tool_held("use_skill", decision.comment, card_said=preview),
            decision="held", comment=decision.comment,
        )
    if decision is None or decision is False:
        _agent.shutil.rmtree(run_dir, ignore_errors=True)
        return _agent._gate_outcome(_agent.USE_SKILL_DENIED, decision="denied")
    if approved_by == _agent.skill_grants.STANDING_GRANT:
        agent._note(f"→ use_skill: running {entry.name!r} with no card (standing grant)")
    else:
        agent._note(f"→ use_skill: running {entry.name!r} in an isolated runner")
    agent.status.start("use_skill")
    try:
        outcome = _agent.skill_runner.run(_agent.skill_runner.Request(
            skill=entry.name, body=body, skill_dir=skill_dir, brief=brief,
            inputs=tuple(inputs), run_dir=run_dir, confinement=confinement,
            chat=agent.chat, model=model_spec, model_name=agent.model,
            has_python=env is not None, num_ctx=agent.num_ctx,
            should_stop=agent._cancel.is_set,
        ))
    finally:
        agent.status.stop()
    agent._emit_record(
        kind="skill_run", call=getattr(agent._call_ids, "current", 0), **outcome.record(),
        inputs=inputs, approved=approved_by,
        **({"grant": {"at": grant.at, "how": grant.how}} if grant else {}),
    )
    agent._note(f"→ use_skill: {outcome.ended_sentence()}; {len(outcome.files)} file(s)")
    if approved_by == _agent.skill_grants.STANDING_GRANT:
        assert grant is not None
        agent._cardless.add(
            "use_skill",
            {"skill": entry.name, "at": grant.at,
             "ended": _agent.skill_runner.flatten(outcome.ended_sentence(), 300)},
            _agent.skill_grants.STANDING_GRANT,
            ran_ok=outcome.ended == _agent.skill_runner.ENDED_ANSWERED,
        )
        agent.cardless_this_task += 1
    return outcome.envelope()


def subagent_run_home(agent: Any) -> Path:
    from . import agent as _agent

    if agent.state_dir is not None and agent.current_session is not None:
        return _agent.chat_subagent_runs_dir(agent.state_dir, agent.current_session())
    return agent.subagent_runs_dir


def subagent_call(agent: Any, args: dict) -> str | tools.ToolOutcome:
    """Dispatch the isolated `agent` subagent tool (`docs/subagents.md`)."""
    from . import agent as _agent

    type_name = (
        str(args.get("subagent_type", "") or "").strip() or _agent.subagent.REVIEWER.name
    )
    prompt = str(args.get("prompt", "") or "").strip()
    description = " ".join(str(args.get("description", "") or "").split())
    kind = _agent.SUBAGENT_KINDS.get(type_name)
    if kind is None:
        return (
            f"ERROR: there is no subagent_type {type_name!r}. Types: "
            + ", ".join(sorted(_agent.SUBAGENT_KINDS)) + ". Nothing ran."
        )
    if not prompt:
        return (
            "ERROR: agent needs a prompt: the complete task — what to assess, the "
            "material or where it is, and what to return. Nothing ran."
        )
    research = kind is _agent.researcher.RESEARCHER
    if research:
        refused = agent._researcher_prompt_refused(prompt)
        if refused is not None:
            return refused
    if len(prompt) > _agent.subagent.PROMPT_CHARS:
        return f"ERROR: prompt is over {_agent.subagent.PROMPT_CHARS:,} characters. Nothing ran."
    if len(description) > _agent.subagent.DESCRIPTION_CHARS:
        description = description[: _agent.subagent.DESCRIPTION_CHARS - 1] + "…"
    if agent._bindings:
        names = ", ".join(sorted({b.name for b in agent._bindings}))
        return agent._subagent_refused(
            kind, prompt, _agent.SUBAGENT_RULE_BOUND.format(rules=names),
            _agent.RESEARCHER_BLOCKED_RULE_BOUND,
        )
    model_spec = _agent.roles.session_model_spec(agent.provider, agent.model)
    if not model_spec:
        return agent._subagent_refused(
            kind, prompt, _agent.SUBAGENT_NO_SEAM.format(provider=agent.provider),
            _agent.RESEARCHER_BLOCKED_NO_SEAM,
        )
    if not agent._subagent_lock.acquire(blocking=False):
        return agent._subagent_refused(
            kind, prompt, _agent.SUBAGENT_BUSY, _agent.RESEARCHER_BLOCKED_BUSY
        )
    try:
        if research:
            agent._researchers_this_task += 1
        return agent._run_subagent(kind, prompt, description, model_spec)
    finally:
        agent._subagent_lock.release()


def subagent_refused(
    agent: Any, kind: subagent.Kind, prompt: str, text: str, reason: str
) -> tools.ToolOutcome:
    from . import agent as _agent

    if kind is _agent.researcher.RESEARCHER:
        agent._emit_record(
            kind="subagent_run", subagent_type=kind.name, ended="blocked",
            why=reason, prompt_chars=len(prompt),
            run_in_task=agent._researchers_this_task,
        )
    return _agent._gate_outcome(text, decision="blocked")


def researcher_prompt_refused(agent: Any, prompt: str) -> tools.ToolOutcome | None:
    """Validate researcher prompt against caps and stored secrets/personal values."""
    from . import agent as _agent

    kind = _agent.researcher.RESEARCHER
    cap = _agent.researcher.RESEARCHER_PROMPT_CHARS
    if len(prompt) > cap:
        return agent._subagent_refused(
            kind, prompt, _agent.RESEARCHER_OVER_CAP.format(cap=cap, chars=len(prompt)),
            _agent.RESEARCHER_BLOCKED_OVER_CAP,
        )
    if _agent.secrets.index_unreadable():
        return agent._subagent_refused(
            kind, prompt,
            "ERROR: stored-secret index could not be read; refusing to run researcher.",
            "secret_index_unreadable",
        )
    if _agent.secrets.contains(prompt):
        return agent._subagent_refused(
            kind, prompt, _agent.RESEARCHER_CARRIES_SECRET, _agent.RESEARCHER_BLOCKED_SECRET
        )
    unreadable = _agent.secrets.personal_unreadable()
    if unreadable:
        return agent._subagent_refused(
            kind, prompt,
            _agent.RESEARCHER_PERSONAL_UNREADABLE.format(
                what=_agent.secrets.personal_words(unreadable)
            ),
            _agent.RESEARCHER_BLOCKED_UNREADABLE,
        )
    personal = _agent.secrets.personal_matches(prompt)
    if personal:
        return agent._subagent_refused(
            kind, prompt,
            _agent.RESEARCHER_CARRIES_PERSONAL.format(
                what=_agent.secrets.personal_words(personal)
            ),
            _agent.RESEARCHER_BLOCKED_PERSONAL,
        )
    if agent._researchers_this_task >= _agent.researcher.RESEARCHERS_PER_TASK:
        return agent._subagent_refused(
            kind, prompt,
            _agent.RESEARCHER_PER_TASK.format(cap=_agent.researcher.RESEARCHERS_PER_TASK),
            _agent.RESEARCHER_BLOCKED_PER_TASK,
        )
    return None


def run_subagent(
    agent: Any, kind: subagent.Kind, prompt: str, description: str, model_spec: str
) -> str | tools.ToolOutcome:
    from . import agent as _agent

    if not kind.needs_sandbox:
        return agent._run_researcher(kind, prompt, description, model_spec)
    run_dir = agent._subagent_run_home() / (
        _agent.time.strftime("%Y%m%d-%H%M%S") + "-" + kind.name + "-" + _agent.os.urandom(3).hex()
    )
    scratch = run_dir / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    state = Path(agent.state_dir) if agent.state_dir else _agent.paths.state_home()
    confinement = agent._sandbox().prepare_subagent(
        agent.workspace_roots(), scratch, run_dir / "bin",
        protected=[state, _agent.paths.config_home()],
        sealed=[_agent.entities.knowledge_root()],
        path_env=_agent.os.environ.get("PATH", ""),
    )
    if not confinement:
        _agent.shutil.rmtree(run_dir, ignore_errors=True)
        return _agent._gate_outcome(
            _agent.SUBAGENT_NO_SANDBOX.format(observed=confinement.observed),
            decision="blocked",
        )
    agent._note(f"→ agent: a {kind.name} subagent is working in an isolated conversation")
    agent.status.start("agent")
    try:
        outcome = _agent.subagent.run(_agent.subagent.Request(
            kind=kind, prompt=prompt,
            cwd=Path(agent.cwd), roots=tuple(str(r) for r in agent.roots),
            run_dir=run_dir, confinement=confinement, chat=agent.chat,
            model=model_spec, model_name=agent.model, num_ctx=agent.num_ctx,
            should_stop=agent._cancel.is_set,
        ))
    finally:
        agent.status.stop()
    run_record = outcome.record()
    run_record["reads"] = [_agent.secrets.scrub(item) for item in run_record["reads"]]
    run_record["refused"] = [_agent.secrets.scrub(item) for item in run_record["refused"]]
    run_record["commands"] = [
        {**entry, "command": _agent.secrets.scrub(entry["command"])}
        for entry in run_record["commands"]
    ]
    if "error" in run_record:
        run_record["error"] = _agent.secrets.scrub(run_record["error"])
    agent._emit_record(
        kind="subagent_run", call=getattr(agent._call_ids, "current", 0), **run_record,
        prompt_chars=len(prompt),
    )
    agent._note(f"→ agent: {outcome.ended_sentence()}")
    return agent._subagent_result(kind, prompt, description, outcome)


def subagent_result(
    kind: subagent.Kind, prompt: str, description: str, outcome: subagent.Outcome
) -> tools.ToolOutcome:
    from . import agent as _agent

    return _agent.tools.ToolOutcome(
        outcome.envelope(),
        subagent={
            "type": kind.name,
            **({"description": _agent.secrets.scrub(description)} if description else {}),
            "prompt": _agent.secrets.scrub(prompt),
            "envelope": _agent.secrets.scrub(outcome.observed()),
        },
    )


def run_researcher(
    agent: Any, kind: subagent.Kind, prompt: str, description: str, model_spec: str
) -> tools.ToolOutcome:
    from . import agent as _agent

    agent._note(f"→ agent: a {kind.name} subagent is working in an isolated conversation")
    agent.status.start("agent")
    try:
        outcome = _agent.subagent.run(_agent.subagent.Request(
            kind=kind, prompt=prompt, chat=agent.chat,
            model=model_spec, model_name=agent.model, num_ctx=agent.num_ctx,
            should_stop=agent._cancel.is_set,
        ))
    finally:
        agent.status.stop()
    run_record = outcome.record()
    run_record["queries"] = [_agent.secrets.scrub(q) for q in run_record.get("queries", [])]
    run_record["reads"] = [
        {**page, "url": _agent.secrets.scrub(page["url"]),
         "landed": _agent.secrets.scrub(page["landed"])}
        for page in run_record.get("reads", [])
    ]
    run_record["refused"] = [
        {**entry, "what": _agent.secrets.scrub(entry["what"])}
        for entry in run_record.get("refused", [])
    ]
    if "error" in run_record:
        run_record["error"] = _agent.secrets.scrub(run_record["error"])
    agent._emit_record(
        kind="subagent_run", call=getattr(agent._call_ids, "current", 0), **run_record,
        prompt_chars=len(prompt), run_in_task=agent._researchers_this_task,
    )
    agent._note(f"→ agent: {outcome.ended_sentence()}")
    return agent._subagent_result(kind, prompt, description, outcome)


def standing_skill_grant(
    skill: str, recorded: dict[str, str] | None, skill_dir: Path
) -> skill_grants.Grant | None:
    from . import agent as _agent

    grant = _agent.skill_grants.standing(skill, recorded)
    if grant is None or recorded is None:
        return None
    if skill_dir.is_symlink() or _agent.skill_import.check_folder(skill_dir, recorded, {}):
        return None
    return grant


def dispatch_write(agent: Any, name: str, args: dict) -> str:
    """Gate and execute `write_file` / `edit_file` across store fences and diff approval."""
    from . import agent as _agent

    if agent._is_tool_output_cache(str(args.get("path", ""))):
        return _agent._gate_outcome(
            _agent.TOOL_OUTPUT_NOT_A_FILE.format(path=str(args.get("path", ""))),
            decision="blocked",
        )
    if agent._is_evidence_frame(str(args.get("path", ""))):
        return _agent._gate_outcome(
            _agent.EVIDENCE_FRAME_NOT_A_FILE.format(path=str(args.get("path", ""))),
            decision="blocked",
        )
    if agent._is_artefact_record(str(args.get("path", ""))):
        return _agent._gate_outcome(
            _agent.ARTEFACT_RECORD_NOT_A_FILE.format(path=str(args.get("path", ""))),
            decision="blocked",
        )
    if agent._is_charter(str(args.get("path", ""))):
        return _agent._gate_outcome(
            _agent.CHARTER_NOT_WRITABLE.format(path=str(args.get("path", ""))),
            decision="blocked",
        )
    if agent._is_automation_file(str(args.get("path", ""))):
        return _agent._gate_outcome(
            _agent.AUTOMATION_NOT_WRITABLE.format(path=str(args.get("path", ""))),
            decision="blocked",
        )
    if fenced := _agent.skills.third_party_write_refusal(str(args.get("path", "")), agent.cwd):
        return _agent._gate_outcome(
            _agent.THIRD_PARTY_NOT_WRITABLE.format(path=str(args.get("path", "")), what=fenced),
            decision="blocked",
        )
    if _agent.entities.in_entity_tree(str(args.get("path", "")), agent.cwd):
        return _agent._gate_outcome(
            _agent.ENTITY_FILE_REFUSED.format(path=str(args.get("path", ""))),
            decision="blocked",
        )
    if name == "write_file":
        plan = _agent.files.plan_write(
            str(args.get("path", "")), str(args.get("content", "")), agent.cwd
        )
    else:
        plan = _agent.files.plan_edit(
            str(args.get("path", "")),
            str(args.get("old_str", "")),
            str(args.get("new_str", "")),
            agent.cwd,
        )
    if plan.error:
        return f"ERROR: {plan.error}"
    if refusal := agent._rule_file_lint(plan):
        return refusal
    if _agent.path_within(str(plan.target), agent.cwd, agent.scratch_dir):
        result = _agent.files.commit(plan)
        agent.echo(result)
        return result
    ws = getattr(agent, "_workspace", None)
    if (
        ws is not None
        and ws.active
        and _agent.files.contains(ws.work, plan.target, agent.cwd)
    ):
        if _agent.files.contains_fence(ws.work / ".git", plan.target, agent.cwd):
            return _agent._gate_outcome(
                "REFUSED: cannot write inside .git of the isolated workspace.",
                decision="blocked",
            )
        rel_in_work = str(Path(plan.target).resolve().relative_to(ws.work.resolve()))
        if _agent.files.is_sensitive_path(rel_in_work, str(ws.work)):
            return _agent._gate_outcome(
                f"REFUSED: cannot write sensitive path in isolated workspace: {rel_in_work}",
                decision="blocked",
            )
        result = _agent.files.commit(plan)
        agent.echo(result)
        return result
    diff_meta = {"diff": plan.diff, "added": plan.added, "removed": plan.removed}
    decision = agent.approve_write(plan)
    if isinstance(decision, _agent.Denied):
        agent._run_meta = {
            "decision": "denied", "ok": False, "output": "",
            "comment": decision.comment, **diff_meta,
        }
        agent._arm_stop_gate(decision.comment)
        return _agent._with_feedback(_agent.WRITE_DENIED, decision.comment, card_said=None)
    if isinstance(decision, _agent.Approved):
        agent._run_meta = {
            "decision": "held", "ok": False, "output": "",
            "comment": decision.comment, **diff_meta,
        }
        return _agent.WRITE_HELD_FOR_ADJUSTMENT.format(comment=decision.comment)
    if not decision:
        agent._run_meta = {"decision": "denied", "ok": False, "output": "", **diff_meta}
        return _agent.WRITE_DENIED
    result = _agent.files.commit(plan)
    agent.echo(result)
    agent._run_meta = {"decision": "approved", **diff_meta}
    return result


def automations(agent: Any, args: dict) -> str | tools.ToolOutcome:
    """List automations or inspect one stored automation (#459)."""
    from . import agent as _agent

    now = datetime.datetime.now().replace(microsecond=0)
    state_dir = Path(agent.state_dir) if agent.state_dir else _agent.paths.state_home()
    listing = _agent.automation_admin.read_listing(
        state_dir, deny_prefixes=agent._automation_deny_prefixes(), now=now
    )
    task_id = str(args.get("id", "") or "").strip()
    if not task_id:
        lines = _agent.automation_admin.task_lines(listing, now)
        if not lines:
            return "The user has no automations."
        return (
            "The user's automations (call automations with an id for one's whole "
            "instruction and settings):\n\n" + "\n".join(lines)
        )
    for task in listing.tasks:
        if task.id == task_id:
            one = _agent.dataclasses.replace(listing, tasks=[task], problems=[])
            coming = (
                f"\nRuns {_agent.schedule.next_runs_words(task, now)}"
                if task.recurring and _agent.schedule.upcoming(task, now, 1)
                else ""
            )
            return (
                "\n".join(_agent.automation_admin.task_lines(one, now)) + coming
                + "\n\nIts stored file — to change it, call schedule_task with this "
                "id and ONLY the fields that change:\n" + task.render()
            )
    for problem in listing.problems:
        if Path(problem.path).stem == task_id:
            return (
                f"{Path(problem.path).name} is not a runnable automation, so it does "
                f"not run: {problem.error}. To replace it, call schedule_task with this "
                "id and a complete task (prompt and at or cron); or delete=true."
            )
    known = ", ".join(t.id for t in listing.tasks) or "none"
    return f"ERROR: there is no automation {task_id!r}. The user's automations: {known}."


def cases(agent: Any, args: dict) -> str | tools.ToolOutcome:
    """Look up or act on mail cases (#142 W5)."""
    from . import agent as _agent

    state_dir = Path(agent.state_dir) if agent.state_dir else _agent.paths.state_home()
    action = str(args.get("action") or "list").strip()
    if action in _agent.mailcasetool.LOOK_ACTIONS:
        try:
            body = _agent.mailcasetool.look(state_dir, {**args, "action": action})
        except _agent.mailcasetool.CaseError as exc:
            return f"ERROR: {exc}"
        return (
            _agent.mailcasetool.LOOK_NOTE
            + _agent.web.UNTRUSTED_NOTE
            + _agent.provenance.disarm_markers(body)
        )
    if action not in _agent.mailcases.VERBS:
        return f"ERROR: action must be one of {', '.join(_agent.mailcasetool.ACTIONS)}."
    if not agent.task_from_owner:
        agent._emit_record(
            kind="case_act", verb=action, outcome="blocked",
            why="task not sent by the owner",
        )
        return _agent._gate_outcome(_agent.CASES_CHANGE_NOT_FROM_OWNER, decision="blocked")
    if agent.approve_tool is None:
        return _agent._gate_outcome(_agent.CASES_NO_APPROVER, decision="blocked")
    try:
        planned = _agent.mailcasetool.plan(state_dir, {**args, "action": action})
    except _agent.mailcasetool.CaseError as exc:
        return f"ERROR: {exc}"
    preview = planned.sentence
    decision = agent._ask_owner(
        _agent.ASKED_BY_CASES, "cases", {"action": action, **planned.fields}, preview
    )
    if isinstance(decision, _agent.Denied):
        agent._arm_stop_gate(decision.comment)
        agent._emit_record(kind="case_act", verb=action, outcome="denied")
        return _agent._gate_outcome(
            _agent._with_feedback(_agent.CASES_DENIED, decision.comment, card_said=preview),
            decision="denied", comment=decision.comment,
        )
    if isinstance(decision, _agent.Approved):
        agent._emit_record(kind="case_act", verb=action, outcome="held")
        return _agent._gate_outcome(
            _agent._tool_held("cases", decision.comment, card_said=preview),
            decision="held", comment=decision.comment,
        )
    if decision is None or decision is False:
        agent._emit_record(kind="case_act", verb=action, outcome="denied")
        return _agent._gate_outcome(_agent.CASES_DENIED, decision="denied")
    applied = _agent.mailcasetool.apply(state_dir, planned, by="owner", now=_agent.time.time())
    agent._emit_record(
        kind="case_act", verb=action, outcome="applied" if applied.ok else "not_applied",
        cases=sorted({str(v) for k, v in applied.record.items() if k in ("case", "into")}),
    )
    agent._note(f"→ cases: {action}" + ("" if applied.ok else " (not applied)"))
    return (
        _agent.mailcasetool.DONE_NOTE
        + _agent.web.UNTRUSTED_NOTE
        + _agent.provenance.disarm_markers(applied.text)
    )


def inbox_preferences(agent: Any, args: dict) -> str | tools.ToolOutcome:
    """List or update standing inbox-report preferences (#142 W5)."""
    from . import agent as _agent

    state_dir = Path(agent.state_dir) if agent.state_dir else _agent.paths.state_home()
    action = str(args.get("action") or "list").strip()
    if action in _agent.mailprefs.LOOK_ACTIONS:
        body = _agent.mailprefs.list_text(state_dir)
        return (
            _agent.mailprefs.LOOK_NOTE
            + _agent.web.UNTRUSTED_NOTE
            + _agent.provenance.disarm_markers(body)
        )
    if action not in _agent.mailprefs.CHANGE_ACTIONS:
        return f"ERROR: action must be one of {', '.join(_agent.mailprefs.ACTIONS)}."
    kind = str(args.get("kind") or "")[:40]
    if not agent.task_from_owner:
        agent._emit_record(
            kind="preference_act", action=action, pref_kind=kind,
            outcome="blocked", why="task not sent by the owner",
        )
        return _agent._gate_outcome(_agent.PREFS_CHANGE_NOT_FROM_OWNER, decision="blocked")
    if agent.approve_tool is None:
        return _agent._gate_outcome(_agent.PREFS_NO_APPROVER, decision="blocked")
    try:
        planned = _agent.mailprefs.plan(state_dir, {**args, "action": action})
    except _agent.mailprefs.PrefError as exc:
        return f"ERROR: {exc}. NOT SAVED: nothing will be remembered."
    preview = planned.card
    card_args = {
        "action": action, "kind": planned.kind, **planned.fields,
        **({"id": planned.target} if planned.target else {}),
    }
    decision = agent._ask_owner(
        _agent.ASKED_BY_PREFERENCES, "inbox_preferences", card_args, preview
    )
    pref_act = {"kind": "preference_act", "action": action, "pref_kind": planned.kind}
    if isinstance(decision, _agent.Denied):
        agent._arm_stop_gate(decision.comment)
        agent._emit_record(**pref_act, outcome="denied")
        return _agent._gate_outcome(
            _agent._with_feedback(_agent.PREFS_DENIED, decision.comment, card_said=preview),
            decision="denied", comment=decision.comment,
        )
    if isinstance(decision, _agent.Approved):
        agent._emit_record(**pref_act, outcome="held")
        return _agent._gate_outcome(
            "NOT SAVED yet: nothing will be remembered until a card is approved. "
            + _agent._tool_held("inbox_preferences", decision.comment, card_said=preview),
            decision="held", comment=decision.comment,
        )
    if decision is None or decision is False:
        agent._emit_record(**pref_act, outcome="denied")
        return _agent._gate_outcome(_agent.PREFS_DENIED, decision="denied")
    chat = ""
    if agent.current_session is not None:
        try:
            chat = Path(agent.current_session()).stem
        except Exception:  # noqa: BLE001 — a name is a label, never worth a call
            chat = ""
    applied = _agent.mailprefs.apply(
        state_dir, planned, source={"session": chat, "turn": agent._turn}, now=_agent.time.time()
    )
    agent._emit_record(
        **pref_act, outcome="applied" if applied.ok else "not_applied", id=applied.pref_id
    )
    agent._note(f"→ inbox_preferences: {action}" + ("" if applied.ok else " (not saved)"))
    if not applied.ok:
        return _agent._gate_outcome(applied.text, decision="blocked")
    return (
        _agent.mailprefs.DONE_NOTE
        + _agent.web.UNTRUSTED_NOTE
        + _agent.provenance.disarm_markers(applied.text)
    )


def inbox_items(agent: Any, args: dict) -> str | tools.ToolOutcome:
    """List, resolve, restore, or vouch open inbox items (#142 W5)."""
    from . import agent as _agent

    state_dir = Path(agent.state_dir) if agent.state_dir else _agent.paths.state_home()
    action = str(args.get("action") or "list").strip()
    if action in _agent.mailitemtool.LOOK_ACTIONS:
        body = _agent.mailitemtool.list_text(state_dir)
        return (
            _agent.mailitemtool.LOOK_NOTE
            + _agent.web.UNTRUSTED_NOTE
            + _agent.provenance.disarm_markers(body)
        )
    if action not in _agent.mailitemtool.CHANGE_ACTIONS:
        return f"ERROR: action must be one of {', '.join(_agent.mailitemtool.ACTIONS)}."
    if not agent.task_from_owner:
        agent._emit_item_act(
            verb=action, outcome="blocked", carded=False, why="task not sent by the owner"
        )
        if action in _agent.mailitems.VERBS:
            agent._cardless.add_line(_agent.mailitemtool.NOT_FROM_OWNER_LINE)
        return _agent._gate_outcome(_agent.ITEMS_CHANGE_NOT_FROM_OWNER, decision="blocked")
    try:
        planned = _agent.mailitemtool.plan(state_dir, {**args, "action": action})
    except _agent.mailitemtool.ItemError as exc:
        return f"ERROR: {exc}. NOT SAVED: nothing changed."
    item_act = {"verb": action, "anchor": planned.anchor, **planned.row}
    if action in _agent.mailitems.VERBS and not (
        action == _agent.mailitems.RESOLVE and planned.cautioned
    ):
        applied = _agent.mailitemtool.apply(
            state_dir, planned, source=agent._act_source(),
            now=_agent.mailitemtool.clock(), carded=False,
        )
        agent._emit_item_act(
            **item_act, carded=False,
            outcome="applied" if applied.ok else "not_applied",
            items=list(planned.items) if applied.ok else [],
        )
        agent._note(f"→ inbox_items: {action}" + ("" if applied.ok else " (not saved)"))
        agent._cardless.add_line(planned.result if applied.ok else planned.unsaved)
        if applied.ok:
            agent.cardless_this_task += 1
        if not applied.ok:
            return _agent._gate_outcome(applied.text, decision="blocked")
        return (
            _agent.mailitemtool.ASKED_NOTE
            + _agent.web.UNTRUSTED_NOTE
            + _agent.provenance.disarm_markers(applied.text)
        )
    if agent.approve_tool is None:
        return _agent._gate_outcome(_agent.ITEMS_NO_APPROVER, decision="blocked")
    preview = planned.sentence
    decision = agent._ask_owner(
        _agent.ASKED_BY_ITEMS, "inbox_items", {"action": action, **planned.fields}, preview
    )
    if isinstance(decision, _agent.Denied):
        agent._arm_stop_gate(decision.comment)
        agent._emit_item_act(**item_act, carded=True, outcome="denied")
        return _agent._gate_outcome(
            _agent._with_feedback(_agent.ITEMS_DENIED, decision.comment, card_said=preview),
            decision="denied", comment=decision.comment,
        )
    if isinstance(decision, _agent.Approved):
        agent._emit_item_act(**item_act, carded=True, outcome="held")
        return _agent._gate_outcome(
            "NOT SAVED yet: nothing changes until a card is approved. "
            + _agent._tool_held("inbox_items", decision.comment, card_said=preview),
            decision="held", comment=decision.comment,
        )
    if decision is None or decision is False:
        agent._emit_item_act(**item_act, carded=True, outcome="denied")
        return _agent._gate_outcome(_agent.ITEMS_DENIED, decision="denied")
    applied = _agent.mailitemtool.apply(
        state_dir, planned, source=agent._act_source(), now=_agent.mailitemtool.clock()
    )
    agent._emit_item_act(
        **item_act, carded=True,
        outcome="applied" if applied.ok else "not_applied",
        items=list(planned.items) if applied.ok else [],
    )
    agent._note(f"→ inbox_items: {action}" + ("" if applied.ok else " (not saved)"))
    if not applied.ok:
        return _agent._gate_outcome(applied.text, decision="blocked")
    return (
        _agent.mailitemtool.DONE_NOTE
        + _agent.web.UNTRUSTED_NOTE
        + _agent.provenance.disarm_markers(applied.text)
    )


def act_source(agent: Any) -> dict:
    chat = ""
    if agent.current_session is not None:
        try:
            chat = Path(agent.current_session()).stem
        except Exception:  # noqa: BLE001 — a name is a label, never worth a call
            chat = ""
    return {"session": chat, "turn": agent._turn}


def emit_item_act(agent: Any, **fields: Any) -> None:
    agent._emit_step(kind="item_act", call=agent._current_call(), **fields)


def automation_deny_prefixes() -> list[str]:
    from . import agent as _agent

    return _agent.load_prefixes(
        Path(_agent.os.environ.get("AISH_DENYLIST") or _agent.default_denylist())
    )


def schedule_task(agent: Any, args: dict) -> str | tools.ToolOutcome:
    """Propose, edit, pause, or delete a scheduled automation via diff card."""
    from . import agent as _agent

    if agent.approve_write is None:
        return "ERROR: no write approver available; cannot schedule work."
    now = datetime.datetime.now().replace(microsecond=0)
    task_id = str(args.get("id", "") or "").strip()
    if not _agent.schedule.TASK_ID_RE.fullmatch(task_id):
        return (
            f"ERROR: id {task_id!r} must be lowercase letters, digits and "
            "hyphens, e.g. 'eon-invoices'. Fix it and call schedule_task again."
        )
    flags: dict[str, bool] = {}
    for name in ("enabled", "delete"):
        if args.get(name) is None:
            continue
        value = {True: True, False: False, "true": True, "false": False}.get(
            args[name].strip().lower() if isinstance(args[name], str) else args[name]
        )
        if value is None:
            return f"ERROR: {name} must be true or false, got {args[name]!r}."
        flags[name] = value
    clear = args.get("clear") or []
    if isinstance(clear, str):
        clear = [clear]
    if not isinstance(clear, list) or not all(isinstance(c, str) for c in clear):
        return f"ERROR: clear must be a list of field names, got {clear!r}."
    deny = agent._automation_deny_prefixes()
    target = _agent.schedule.automations_dir() / f"{task_id}.json"
    if flags.get("delete"):
        return agent._delete_automation(task_id, target, args, now, deny)
    if target.exists():
        try:
            raw_file = _agent.json.loads(target.read_text(encoding="utf-8"))
            old = _agent.schedule.validate_task(raw_file, deny_prefixes=deny, as_of=now)
            if old.id != task_id:
                raise _agent.schedule.InvalidTask(f"its id is {old.id!r}")
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            if not (args.get("prompt") and (args.get("at") or args.get("cron"))):
                return (
                    f"ERROR: {target.name} is not a runnable automation ({exc}), so "
                    "aish will not change one field of it. Pass a complete task "
                    "(prompt and at or cron) to replace it, or delete=true."
                )
        else:
            return agent._edit_automation(old, target, args, flags, clear, now, deny)
    if clear:
        return f"ERROR: clear changes an existing automation, and there is no {task_id!r}."
    raw: dict[str, Any] = {
        "id": task_id,
        "note": str(args.get("note", "") or "").strip(),
        "prompt": str(args.get("prompt", "") or ""),
        "schedule": {
            k: args[k] for k in ("at", "cron", "from", "until") if args.get(k)
        },
        "enabled": flags.get("enabled", True),
        "created": now.isoformat(),
    }
    for key in ("model", "cwd", "kind", "notify"):
        if args.get(key):
            raw[key] = args[key]
    for key in ("allow", "sites"):
        if args.get(key):
            raw[key] = args[key]
    psu_ua = agent.plugin_env.get(_agent.owner_ua.ENV_KEY, "")
    if psu_ua and "at" in raw["schedule"] and "cron" not in raw["schedule"]:
        raw["psu_ua"] = psu_ua
    try:
        task = _agent.schedule.validate_task(raw, deny_prefixes=deny, now=now)
    except _agent.schedule.InvalidTask as exc:
        return f"ERROR: {exc}. Fix it and call schedule_task again."
    plan = _agent.files.plan_write(str(target), task.render(), agent.cwd)
    if plan.error:
        return f"ERROR: {plan.error}"
    plan = _agent.dataclasses.replace(
        plan, note=_agent.schedule.describe(task, now, replacing=not plan.is_new)
    )
    refused = agent._automation_card(plan, task_id)
    if refused is not None:
        return refused
    if task.recurring:
        begins = (
            f"; it starts at {task.start.isoformat(sep=' ', timespec='minutes')}, and no "
            "occurrence before that ever runs"
            if task.start is not None and task.start > now else ""
        )
        ends = (
            f"; it ends at {task.until.isoformat(sep=' ', timespec='minutes')}, and no "
            "occurrence after that ever runs" if task.until is not None else ""
        )
        nxt = agent._next_run_words(task, now)
        when = f"on the schedule `{task.cron}` ({nxt}{begins}{ends}). Each time"
    else:
        when = f"for {task.one_shot_at().isoformat(sep=' ', timespec='minutes')}. At that time"
    watching = (
        " As a monitor, each run compares against the previous run's snapshot "
        f"and notifies the user per notify={task.notify}." if task.monitor else ""
    )
    return (
        f"Scheduled '{task.id}' {when} aish runs it in a new chat; anything that "
        f"needs approval will wait for the user there.{watching} Tell the user it is "
        "scheduled — do not also set a reminder."
    )


def next_run_words(task: schedule.Task, now: datetime.datetime) -> str:
    from . import agent as _agent

    return _agent.schedule.next_runs_words(task, now)


def edit_automation(
    agent: Any,
    old: schedule.Task,
    target: Path,
    args: dict,
    flags: dict[str, bool],
    clear: list[str],
    now: datetime.datetime,
    deny: list[str],
) -> str | tools.ToolOutcome:
    """Patch only the named fields of an existing automation (#459)."""
    from . import agent as _agent

    change: dict[str, Any] = {
        key: args[key]
        for key in ("at", "cron", "from", "until", "prompt", "note", "model", "cwd",
                    "kind", "notify", "allow", "sites")
        if args.get(key)
    }
    if "enabled" in flags:
        change["enabled"] = flags["enabled"]
    try:
        raw = _agent.schedule.edited(old, change, clear)
        moved = raw["schedule"] != old.schedule
        task = _agent.schedule.validate_task(
            raw, deny_prefixes=deny, now=now if moved else None, as_of=now
        )
    except _agent.schedule.InvalidTask as exc:
        return f"ERROR: {exc}. Fix it and call schedule_task again."
    if task.enabled != old.enabled:
        refusal = _agent.automation_admin.toggle_refusal(old, task.enabled, now)
        if refusal:
            return f"ERROR: {refusal}."
    delta = _agent.schedule.changes(old, task)
    if not delta:
        return (
            f"Nothing to change: '{old.id}' already is what was asked. Tell the "
            "user it is already so."
        )
    plan = _agent.files.plan_write(str(target), task.render(), agent.cwd)
    if plan.error:
        return f"ERROR: {plan.error}"
    note = (
        "Changes:\n" + "\n".join(f"  · {line}" for line in delta) + "\n\n"
        + _agent.schedule.describe(task, now, replacing=True)
    )
    refused = agent._automation_card(_agent.dataclasses.replace(plan, note=note), old.id)
    if refused is not None:
        return refused
    if not task.enabled:
        stands = "It is paused: nothing runs until it is resumed."
    elif task.recurring:
        stands = f"It runs on `{task.cron}` ({agent._next_run_words(task, now)})."
    else:
        stands = (
            f"It runs once, at "
            f"{task.one_shot_at().isoformat(sep=' ', timespec='minutes')}."
        )
    if task.recurring and task.enabled and task.cron != old.cron:
        stands += " The new schedule counts from now: no earlier run fires."
    elif task.recurring and task.enabled:
        stands += " A run already due and not yet started will start with this version."
    return f"Changed '{old.id}': " + "; ".join(delta) + f". {stands}"


def delete_automation(
    agent: Any,
    task_id: str,
    target: Path,
    args: dict,
    now: datetime.datetime,
    deny: list[str],
) -> str | tools.ToolOutcome:
    """Delete one automation behind an explicit approval card (#459)."""
    from . import agent as _agent

    others = sorted(
        key for key, value in args.items()
        if key not in ("id", "delete") and value not in (None, "", [])
    )
    if others:
        return (
            f"ERROR: delete=true takes only id; also passed: {', '.join(others)}. "
            "Call schedule_task again with id and delete=true only."
        )
    try:
        _agent.automation_admin.automation_file(task_id)
        text = target.read_text(encoding="utf-8")
    except _agent.automation_admin.AdminError as exc:
        return f"ERROR: {exc}."
    except (OSError, UnicodeDecodeError) as exc:
        return (
            f"ERROR: cannot read {target.name} ({exc}); the user can delete it "
            f"with /tasks delete {task_id}."
        )
    task: schedule.Task | None = None
    problem = ""
    try:
        task = _agent.schedule.validate_task(_agent.json.loads(text), deny_prefixes=deny, as_of=now)
    except (ValueError, _agent.schedule.InvalidTask) as exc:
        problem = str(exc)
    plan = _agent.files.WritePlan(
        target, str(target), text, "", False, remove=True,
        note=_agent.schedule.describe_deletion(task_id, task, problem, now),
    )
    refused = agent._automation_card(plan, task_id)
    if refused is not None:
        return refused
    return (
        f"Deleted automation '{task_id}'. aish-web drops its schedule state and any "
        "monitor snapshot the next time it reads the folder."
    )


def automation_card(
    agent: Any, plan: files.WritePlan, task_id: str
) -> str | tools.ToolOutcome | None:
    """Show the automation card, check against concurrent edits at commit, and update admission."""
    from . import agent as _agent

    assert agent.approve_write is not None
    decision = agent.approve_write(plan)
    if isinstance(decision, _agent.Denied):
        agent._arm_stop_gate(decision.comment)
        return _agent._gate_outcome(
            _agent._with_feedback(_agent.WRITE_DENIED, decision.comment, card_said=None),
            decision="denied",
            comment=decision.comment,
        )
    if isinstance(decision, _agent.Approved):
        return _agent._gate_outcome(
            _agent.WRITE_HELD_FOR_ADJUSTMENT.format(comment=decision.comment),
            decision="held",
            comment=decision.comment,
        )
    if not decision:
        return _agent._gate_outcome(_agent.WRITE_DENIED, decision="denied")
    try:
        current: str | None = (
            plan.target.read_text(encoding="utf-8") if plan.target.exists() else None
        )
    except (OSError, UnicodeDecodeError):
        current = "\0unreadable"
    if current != (None if plan.is_new else plan.old):
        return _agent.AUTOMATION_CHANGED_WHILE_OPEN.format(
            path=plan.target.name, task_id=task_id
        )
    state_root = Path(agent.state_dir) if agent.state_dir else _agent.paths.state_home()
    try:
        if plan.remove:
            plan.target.unlink()
            _agent.schedule.unadmit_task(state_root, task_id)
        else:
            _agent.paths.ensure_private_dir(plan.target.parent)
            _agent.atomic_write.publish(plan.target, plan.new, encoding="utf-8", private=True)
            _agent.schedule.admit_task(state_root, task_id, plan.new)
    except OSError as exc:
        return f"ERROR: cannot write {plan.target}: {exc}"
    return None


def workspace_action(agent: Any, args: dict) -> str:
    """Manage an isolated Copy-on-Write workspace sandbox for autonomous edits/tests (#462)."""
    from . import agent as _agent
    from . import workspace_sandbox

    if agent.origin != "user":
        return _agent._gate_outcome(
            "REFUSED: isolated workspaces are available only in owner-interactive sessions.",
            decision="rejected",
        )
    action = str(args.get("action", "") or "").strip()
    if action == "enter":
        if agent._workspace is not None and agent._workspace.active:
            ws = agent._workspace
            return (
                f"[Isolated workspace already active at {ws.work}. Real project "
                f"{ws.root_str} is untouched until workspace(action='apply').]"
            )
        run_home = (
            _agent.chat_workspaces_dir(agent.state_dir, agent.current_session())
            if agent.state_dir is not None and agent.current_session is not None
            else agent.workspaces_dir
        )
        try:
            ws = workspace_sandbox.create_workspace(agent.cwd, run_home)
        except (ValueError, OSError) as exc:
            return _agent._gate_outcome(f"REFUSED: {exc}", decision="blocked")
        state = Path(agent.state_dir) if agent.state_dir else _agent.paths.state_home()
        confinement = agent._sandbox().prepare_workspace(
            ws.work,
            ws.scratch,
            agent.cwd,
            protected=[state, _agent.paths.config_home()],
            sealed=[_agent.entities.knowledge_root()],
        )
        if not confinement:
            ws.cleanup()
            observed = getattr(confinement, "observed", "sandbox unavailable")
            return _agent._gate_outcome(
                f"ERROR: isolated workspace sandbox is unavailable ({observed}).",
                decision="rejected",
            )
        ws.confinement = confinement
        agent._workspace = ws
        agent._note(f"✓ entered isolated workspace ({ws.strategy}): {ws.work}")
        return (
            f"[Isolated workspace active at {ws.work} (strategy: {ws.strategy}).\n"
            f"Edit/create files under {ws.work} and run tests with `run_command` — "
            "both run inside the network-off workspace sandbox with no per-step approval card.\n"
            f"Real files in {ws.root_str} are untouched until you call "
            "workspace(action='apply').]"
        )

    ws = agent._workspace
    if action == "status":
        if ws is None or not ws.active:
            return "[No active isolated workspace.]"
        plan = workspace_sandbox.build_apply_plan(ws)
        changed = [f"{c.kind}:{c.rel} (+{c.added} -{c.removed})" for c in plan.changes]
        return (
            f"Isolated workspace: {ws.work} (root: {ws.root_str})\n"
            f"Changed files ({len(changed)}): {', '.join(changed) or 'none'}\n"
            f"Commands run: {len(ws.commands)}"
        )

    if action == "discard":
        if ws is None or not ws.active:
            return "[No active isolated workspace.]"
        ws.cleanup()
        agent._workspace = None
        agent._note("✓ discarded isolated workspace")
        return f"[Discarded isolated workspace; {agent.cwd} is untouched.]"

    if action == "apply":
        if ws is None or not ws.active:
            return "ERROR: no active isolated workspace. Call workspace(action='enter') first."
        if agent.approve_write is None:
            return _agent._gate_outcome(
                "ERROR: no write approver available to review workspace changes.",
                decision="rejected",
            )
        summary = str(args.get("summary", "") or "")
        plan = workspace_sandbox.build_apply_plan(ws, summary=summary)
        if plan.errors:
            return _agent._gate_outcome(
                "REFUSED: isolated workspace has unsafe/blocked changes that cannot be applied:\n"
                + "\n".join(f"- {e}" for e in plan.errors),
                decision="blocked",
            )
        if not plan.changes:
            ws.cleanup()
            agent._workspace = None
            return "[Isolated workspace had no file changes to apply; workspace closed.]"
        diff_meta = {"diff": plan.diff, "added": plan.added, "removed": plan.removed}
        decision = agent.approve_write(plan)
        if isinstance(decision, _agent.Denied):
            agent._run_meta = {
                "decision": "denied", "ok": False, "output": "",
                "comment": decision.comment, **diff_meta,
            }
            agent._arm_stop_gate(decision.comment)
            return _agent._gate_outcome(
                _agent._with_feedback(_agent.WRITE_DENIED, decision.comment, card_said=None),
                decision="denied",
                comment=decision.comment,
            )
        if isinstance(decision, _agent.Approved):
            agent._run_meta = {
                "decision": "held", "ok": False, "output": "",
                "comment": decision.comment, **diff_meta,
            }
            return _agent._gate_outcome(
                _agent.WRITE_HELD_FOR_ADJUSTMENT.format(comment=decision.comment),
                decision="held",
                comment=decision.comment,
            )
        if not decision:
            agent._run_meta = {"decision": "denied", "ok": False, "output": "", **diff_meta}
            return _agent._gate_outcome(_agent.WRITE_DENIED, decision="denied")
        result = workspace_sandbox.commit_apply(plan)
        agent._workspace = None
        agent.echo(result)
        agent._run_meta = {"decision": "approved", **diff_meta}
        return result

    return f"ERROR: unknown workspace action: {action!r} (expected enter, status, apply, discard)"
