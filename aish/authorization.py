"""Which tools a session may use — the one filter in front of everything aish
presents to a model.

Presentation (the menu, a catalog, an index, a hint) decides what a model is
SHOWN; authorization decides what the session may USE. They are separate, and
authorization comes first: every surface that names a tool is built from
`Authorized.schemas`, so nothing dynamic can show a session a tool it would be
refused. A requirement lives in the table below, as data — not as a check at
the top of the tool's handler, which is a line the next surface has to
remember exists. `docs/agent-core.md`, *The authorized set*.

Only what depends on the SESSION and the tool's NAME belongs here. A refusal
that depends on a call's arguments, or on what a task has read, is a gate at
the call and stays one.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from . import tool_plugins

OWNER_ORIGIN = "user"

# Why a tool that exists is not authorized. A name that exists nowhere has no
# reason: it is unknown, which is a different answer.
NOT_OWNER_SESSION = "not_owner_session"
NO_TOOL_APPROVER = "no_tool_approver"

# Refused whole, whatever the arguments, in a session no person started. Each
# was an `if self.origin != "user"` at the top of its own handler while its
# schema was still handed to that session on every call.
OWNER_SESSION_ONLY = frozenset({
    "schedule_task",  # no triggered session authors what triggers sessions
    "automations",
    "find_skill",
    "update_skill",
    "use_skill",
    "agent",
    # Deleting his knowledge with nobody there; attended, it holds on a card.
    "forget_memory",
    # Ephemeral isolated workspace edits/applies are owner-chat only (#462).
    "workspace",
})


@dataclass(frozen=True)
class SessionFacts:
    """What authorization is decided FROM. Adding a limit means adding a fact
    here and a requirement below — never a branch at a presentation site."""

    origin: str
    # A mutating plugin tool runs only behind its card; with no channel to
    # show one it cannot run, so it is not offered.
    can_card_tools: bool


@dataclass(frozen=True)
class Authorized:
    """The tools one session may use: their schemas in the full menu's order,
    and, for each tool that exists but is withheld, why."""

    schemas: tuple[dict, ...]
    refused: Mapping[str, str] = field(default_factory=dict)
    names: frozenset[str] = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "names", frozenset(s["function"]["name"] for s in self.schemas)
        )
        object.__setattr__(self, "refused", MappingProxyType(dict(self.refused)))

    def __contains__(self, name: object) -> bool:
        return name in self.names

    def why_not(self, name: str) -> str | None:
        """The reason an existing tool is withheld; None when it is authorized
        or does not exist at all."""
        return self.refused.get(name)


def _requirement(name: str, mutating_plugin: bool, facts: SessionFacts) -> str | None:
    if name in OWNER_SESSION_ONLY and facts.origin != OWNER_ORIGIN:
        return NOT_OWNER_SESSION
    if mutating_plugin and not facts.can_card_tools:
        return NO_TOOL_APPROVER
    return None


def authorize(
    facts: SessionFacts,
    native_schemas: Iterable[dict],
    plugins: Iterable[tool_plugins.Tool],
) -> Authorized:
    """Everything `facts` licenses, native tools first and plugins after, each
    in the order it was given — the full menu's order, which selection and the
    prompt cache both depend on (`docs/tool-menu.md` M3)."""
    schemas: list[dict] = []
    refused: dict[str, str] = {}
    for schema in native_schemas:
        name = schema["function"]["name"]
        why = _requirement(name, False, facts)
        if why is None:
            schemas.append(schema)
        else:
            refused[name] = why
    for tool in plugins:
        why = _requirement(tool.name, tool.mutating, facts)
        if why is None:
            schemas.append(tool_plugins.to_tool_def(tool))
        else:
            refused[tool.name] = why
    return Authorized(tuple(schemas), refused)
