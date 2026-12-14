"""Prompt composition, per-task reminder deltas, message serialization, and trim stubs.

Extracted from `agent.py` so prompt rendering and context-budget helpers live
in a focused module independent of the dispatch loop.
"""

from __future__ import annotations

import dataclasses
import datetime
import getpass
import json
import os
import platform
import pwd
import re
import sys
from collections.abc import Callable, Iterable
from typing import Any

from . import backends, provenance, rules, secrets, skills, tool_plugins
from . import plan as checklist

_SURFACE_SLOT_RE = re.compile(r"<aish:surface:(web|cli)>\n*")
_VARIANT_RE = re.compile(r"«([^«»|]*)\|([^«»]*)»")
_REMINDER_SEGMENT = re.compile(r"<system-reminder>(.*?)</system-reminder>", re.DOTALL)


def surface_slot(surface: str) -> str:
    """The token a caller puts in its context to declare its surface."""
    from . import agent as _agent

    if surface not in _agent.SURFACES:
        raise ValueError(f"unknown surface {surface!r}; expected one of {_agent.SURFACES}")
    return f"<aish:surface:{surface}>"


def take_surface(context: str) -> tuple[str, str]:
    """`(surface, context without its declaration)`."""
    from . import agent as _agent

    match = _SURFACE_SLOT_RE.search(context)
    if match is None:
        return _agent.DEFAULT_SURFACE, context
    return match.group(1), (context[: match.start()] + context[match.end() :]).strip("\n")


def _rules_in_force(earlier: list[str]) -> str:
    """The rule prose the newest earlier reminder left in force, "" for none."""
    from . import agent as _agent

    for reminder in reversed(earlier):
        for segment in reversed(_REMINDER_SEGMENT.findall(reminder)):
            if segment == _agent.RULES_NONE:
                return ""
            if segment.startswith(rules.SEED_HEADER):
                return segment
    return ""


def reminder_delta(
    earlier: list[str], blocks: list[str], names: list[str], rules_text: str
) -> tuple[str, str]:
    """`(knowledge, rules)` for a new reminder relative to earlier reminders."""
    from . import agent as _agent

    blocks = [provenance.disarm_markers(block) for block in blocks]
    rules_text = provenance.disarm_markers(rules_text)
    fresh: list[str] = []
    repeated: list[str] = []
    for name, block in zip(names, blocks, strict=True):
        if any(block in reminder for reminder in earlier):
            repeated.append(name)
        else:
            fresh.append(block)
    knowledge = "\n\n".join(fresh)
    if repeated:
        line = _agent.KNOWLEDGE_SHOWN_EARLIER.format(names=", ".join(repeated))
        knowledge = f"{knowledge}\n\n{line}" if knowledge else line
    in_force = _rules_in_force(earlier)
    if rules_text and rules_text == in_force:
        active_rules = _agent.RULES_UNCHANGED
    elif rules_text:
        active_rules = rules_text
    else:
        active_rules = _agent.RULES_NONE if in_force else ""
    return knowledge, active_rules


def objective_statement(revision: dict | None) -> str:
    """The full reminder segment for an objective revision, "" for none."""
    from . import agent as _agent

    if not revision or not str(revision.get("statement") or "").strip():
        return ""
    template = (
        _agent.OBJECTIVE_OWN if revision.get("origin") == "owner" else _agent.OBJECTIVE_READ
    )
    return template.format(statement=provenance.disarm_markers(str(revision["statement"])))


def _objective_in_force(earlier: list[str]) -> str:
    """The objective segment the newest earlier reminder left in force, "" for none."""
    from . import agent as _agent

    for reminder in reversed(earlier):
        for segment in reversed(_REMINDER_SEGMENT.findall(reminder)):
            if segment == _agent.OBJECTIVE_NONE:
                return ""
            if segment == _agent.OBJECTIVE_UNCHANGED:
                continue
            if segment.startswith(_agent.OBJECTIVE_PREFIX):
                return segment
    return ""


def objective_delta(earlier: list[str], segment: str) -> tuple[str, str]:
    """`(text, shown)` for the objective in a new reminder."""
    from . import agent as _agent

    in_force = _objective_in_force(earlier)
    if segment and segment == in_force:
        return _agent.OBJECTIVE_UNCHANGED, "unchanged"
    if segment:
        return segment, "full"
    if in_force:
        return _agent.OBJECTIVE_NONE, "none"
    return "", ""


def plan_segment(current: dict | None, replan_pending: bool = False) -> str:
    """The full reminder segment for the plan in force, "" for none."""
    from . import agent as _agent

    if not current:
        return ""
    lines = [checklist.render(current)]
    if checklist.open_tasks(current):
        lines.append(checklist.OPEN_RULE)
    if replan_pending:
        lines.append(_agent.PLAN_REPLAN_ASKED)
    body = provenance.disarm_markers("\n".join(lines))
    return _agent.PLAN_FULL.format(revision=current.get("revision"), body=body)


def _task_lines(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if line.startswith("["))


def _plan_in_force(messages: list[dict]) -> str | None:
    """The newest plan rendering in history: a recorded plan tool result or reminder."""
    from . import agent as _agent

    for message in reversed(messages):
        content = str(message.get("content") or "")
        role = message.get("role")
        if role == "tool" and message.get("tool_name") == checklist.PLAN_TOOL:
            if content.startswith(checklist.PLAN_RECORDED.split("{", 1)[0]):
                return content
            continue
        if role == "system" and content.startswith(_agent.TASK_REMINDER_MARK):
            for segment in reversed(_REMINDER_SEGMENT.findall(content)):
                if segment == _agent.PLAN_NONE:
                    return ""
                if segment == _agent.PLAN_UNCHANGED:
                    continue
                if segment.startswith(_agent.PLAN_PREFIX):
                    return segment
    return None


def plan_delta(
    messages: list[dict], current: dict | None, replan_pending: bool = False
) -> tuple[str, str]:
    """`(text, shown)` for the plan in a new reminder."""
    from . import agent as _agent

    in_force = _plan_in_force(messages)
    if current is None:
        return (_agent.PLAN_NONE, "none") if in_force else ("", "")
    if (
        in_force
        and _task_lines(in_force) == provenance.disarm_markers(checklist.render(current))
        and (not replan_pending or _agent.PLAN_REPLAN_ASKED in in_force)
    ):
        return _agent.PLAN_UNCHANGED, "unchanged"
    return plan_segment(current, replan_pending), "full"


def task_reminder(
    index: str,
    preload_text: str = "",
    rules_text: str = "",
    scratch_dir: os.PathLike | str | None = None,
    supersedes: bool = False,
    objective_text: str = "",
    plan_text: str = "",
    trigger_text: str = "",
    mention_text: str = "",
    partial_menu: bool = False,
    closest_tools: Iterable[str] = (),
) -> str:
    """Render the per-task `<system-reminder>` block inserted before the user turn."""
    from . import agent as _agent

    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    scratch = (
        _agent.SCRATCH_REMINDER_LINE.format(scratch_dir=scratch_dir) + "\n"
        if scratch_dir
        else ""
    )
    time_note = f"{_agent.TASK_REMINDER_MARK}{scratch}Current local time: {now}</system-reminder>"
    if supersedes:
        time_note = f"{_agent.SUPERSEDES_EARLIER}\n{time_note}"
    if rules_text:
        time_note += "\n" + _agent.RULES_REMINDER.format(rules=rules_text)
    if objective_text:
        time_note += "\n" + _agent.OBJECTIVE_REMINDER.format(objective=objective_text)
    if plan_text:
        time_note += "\n" + _agent.OBJECTIVE_REMINDER.format(objective=plan_text)
    if trigger_text:
        time_note += "\n" + _agent.OBJECTIVE_REMINDER.format(objective=trigger_text)
    if mention_text:
        time_note += "\n" + _agent.OBJECTIVE_REMINDER.format(objective=mention_text)
    if partial_menu:
        time_note += "\n" + _agent.PARTIAL_MENU_REMINDER
    if closest_tools:
        time_note += "\n" + _agent.CLOSEST_TOOLS_REMINDER.format(
            names=", ".join(closest_tools)
        )
    if preload_text:
        return f"{time_note}\n{_agent.PRELOAD_REMINDER.format(knowledge=preload_text)}"
    return f"{time_note}\n{_agent.TASK_REMINDER}" if index else time_note


def learn_prompt(hint: str, lessons_path=None) -> str:
    from . import agent as _agent

    if hint.strip().casefold() == "lessons" and lessons_path:
        return _agent.LEARN_LESSONS_PROMPT.format(path=lessons_path)
    clause = f", with attention to: {hint.strip()}" if hint.strip() else ""
    return _agent.LEARN_PROMPT.format(hint=clause)


def feedback_prompt(hint: str = "", block_flow: bool = False, attachments: bool = False) -> str:
    """Render the `/feedback` prompt expansion."""
    from . import agent as _agent

    hint = hint.strip()
    clause = f" (their words: {hint})" if hint else ""
    template = _agent.FEEDBACK_BLOCK_PROMPT if block_flow else _agent.FEEDBACK_CLASSIC_PROMPT
    prompt = template.format(clause=clause)
    if attachments and not block_flow:
        prompt += (
            "\nThe user attached logs, screenshots, or files — incorporate "
            "them into the issue.\n" + _agent.FEEDBACK_ASSETS_RULES
        )
    return prompt


def owner_name() -> str:
    """Owner display name for the core prompt."""
    try:
        full = pwd.getpwuid(os.getuid()).pw_gecos.split(",")[0].strip()
    except (KeyError, OSError):
        full = ""
    return full or getpass.getuser()


def system_prompt(
    scratch_dir: os.PathLike | str | None = None,
    *,
    scratch_in_reminder: bool = False,
    surface: str = "cli",
    identity: str = "",
) -> str:
    """Render the deterministic core system prompt for one surface."""
    from . import agent as _agent

    if surface not in _agent.SURFACES:
        raise ValueError(f"unknown surface {surface!r}; expected one of {_agent.SURFACES}")
    side = 1 if surface == "web" else 2
    text = _VARIANT_RE.sub(lambda m: m.group(side), _agent.SYSTEM_PROMPT_TEMPLATE)
    note = _agent._PLATFORM_NOTES.get(
        sys.platform,
        f"This machine runs {sys.platform}: when unsure of a flag, read_docs(<command>) first.",
    )
    text = text.format(owner=owner_name(), platform_note=note)
    text = text.replace(_agent.IDENTITY_SLOT + "\n", identity + "\n" if identity else "")
    if scratch_dir and not scratch_in_reminder:
        text += "\n\n" + _agent.SCRATCH_IN_PLACE.format(scratch_dir=scratch_dir)
    return text


def identity_context(model: str, provider: str) -> str:
    """The one system-prompt section that depends on where the model runs."""
    from . import agent as _agent

    if provider == "ollama":
        return (
            f"- YOUR IDENTITY: you are the local model '{model}' running through Ollama "
            "ON THIS MACHINE — you are NOT a cloud service and NOT accessed over any API. "
            "The Ollama process (ollama / llama-server, often ~20+ GB RAM) that the user "
            "sees in `top`/`ps` IS you: it is the server executing your weights right now. "
            "If the user stops Ollama, quits the Ollama app, or runs `killall llama-server` "
            "/ `ollama stop`, YOU STOP MID-ANSWER — you would be killing "
            "yourself. So when the user is hunting memory hogs or asks about that process, "
            "say plainly that it is you; never recommend or run a command that kills it "
            "without first warning that it cuts this chat off until Ollama is back, "
            "and let them decide."
        )
    if provider == "local":
        try:
            where = backends.local_url()
        except backends.BackendError:
            where = ""
        where = where or f"the address in {backends.LOCAL_URL_WHERE}"
        return (
            f"- YOUR IDENTITY: you are the model '{model}' served by the user's own "
            f"OpenAI-compatible server at {where} — not a cloud service, and not Ollama. "
            "aish executes approved commands on this machine and sends this conversation "
            "to that server over the network. Stopping Ollama does not affect this chat; "
            "stopping that server stops you mid-answer."
        )
    label = _agent.PROVIDER_LABELS.get(provider, provider)
    model_desc = f"the model '{model}'" if model else "a Claude model"
    return (
        f"- YOUR IDENTITY: you are {model_desc}, reached over the {label} "
        "cloud API — you do NOT run on this machine. aish executes approved commands "
        f"locally and sends only this conversation to {label}. PRIVACY: everything "
        "in the conversation — the user's messages, files you read, command output — "
        f"leaves this machine for {label}'s servers, so be conservative about "
        "pulling sensitive local data (keys, credentials, personal files) into "
        "context, and warn the user before reading such files. Local Ollama models "
        "are unrelated to you; stopping Ollama does not affect this chat."
    )


def compose_system_content(
    base_context: str,
    cwd: str,
    lessons_path=None,
    index: str | None = None,
    scratch_dir: os.PathLike | str | None = None,
    scratch_in_reminder: bool = False,
    identity: str = "",
    tool_index: str = "",
) -> str:
    """Assemble the deterministic system prompt message."""
    if index is None:
        index = skills.knowledge_index(cwd, lessons_path)
    surface, base_context = take_surface(base_context)
    content = system_prompt(
        scratch_dir, scratch_in_reminder=scratch_in_reminder, surface=surface, identity=identity
    )
    content += f"\n\n{base_context}" if base_context else ""
    content += f"\n\n{tool_index}" if tool_index else ""
    return content + (f"\n\n{index}" if index else "")


def environment_context(cwd: str) -> str:
    if sys.platform == "darwin":
        os_desc = f"macOS {platform.mac_ver()[0]}"
    else:
        os_desc = platform.platform(terse=True)
    return (
        "Environment:\n"
        f"- project directory (all commands run here): {cwd}\n"
        f"- user: {getpass.getuser()}\n"
        f"- OS: {os_desc} ({platform.machine()})"
    )


@dataclasses.dataclass
class _PlannedStub:
    """One message a trim pass would rewrite, planned before mutating history."""

    fields: dict
    build: Callable[[str], dict]
    key: str
    cached: str
    source: tool_plugins.ContinuationSource | None
    content_delta: int
    payload_delta: int

    @property
    def shrinks(self) -> bool:
        if "content" in self.fields:
            return self.content_delta < 0 and self.payload_delta < 0
        return self.payload_delta < 0


def _json_len(value: Any) -> int:
    return len(json.dumps(value, default=str))


def _arg_text_len(value: Any) -> int:
    return len(value) if isinstance(value, str) else len(json.dumps(value, ensure_ascii=False))


def _args_json_len(tool_calls: list[dict]) -> int:
    return sum(
        _json_len(json.dumps((call.get("function") or {}).get("arguments") or {}))
        for call in tool_calls
    )


def _stub_shrinks(message: dict, fields: dict) -> bool:
    if "content" in fields:
        old, new = message.get("content") or "", fields["content"]
        return len(new) < len(old) and _json_len(new) < _json_len(old)
    return _args_json_len(fields["tool_calls"]) < _args_json_len(message.get("tool_calls") or [])


def _note_spans(content: str, notes: list[tuple[str, str]] | None) -> list[dict]:
    spans = []
    for source, text in notes or []:
        at = content.rfind(text)
        if at >= 0:
            spans.append({"source": source, "at": at, "chars": len(text)})
    return spans


def _serialize(message: dict) -> dict:
    keys = ("role", "content", "tool_name", "images", "documents", "interim")
    record = {k: message[k] for k in keys if k in message}
    if message.get("tool_calls"):
        record["tool_calls"] = _logged_tool_calls(message["tool_calls"])
    return record


def _logged_tool_calls(tool_calls: list[dict]) -> list[dict]:
    logged = []
    for call in tool_calls:
        function = call.get("function") or {}
        entry = {"name": function.get("name", ""), "arguments": function.get("arguments") or {}}
        scrubbed, _ = _scrub_tree(entry)
        logged.append({"function": scrubbed})
    return logged


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def _as_sent(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _scrub_tree(value: Any) -> tuple[Any, int]:
    if isinstance(value, str):
        scrubbed = secrets.scrub(value)
        if scrubbed is value or scrubbed == value:
            return value, 0
        return scrubbed, scrubbed.count(secrets.SCRUB_SUFFIX) - value.count(secrets.SCRUB_SUFFIX)
    if isinstance(value, dict):
        total = 0
        out: dict = {}
        for key, item in value.items():
            out[key], count = _scrub_tree(item)
            total += count
        return out, total
    if isinstance(value, list):
        total = 0
        items = []
        for item in value:
            scrubbed_item, count = _scrub_tree(item)
            items.append(scrubbed_item)
            total += count
        return items, total
    return value, 0
