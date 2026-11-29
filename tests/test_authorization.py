"""The authorized set: what a session may use, decided before anything is shown."""

from pathlib import Path

from aish import authorization, tool_plugins, tools
from aish.authorization import SessionFacts, authorize


def _plugin(name: str, mutating: bool) -> tool_plugins.Tool:
    return tool_plugins.Tool(
        name=name, description=f"{name} does a thing", executable="true",
        mutating=mutating, schema={}, timeout=5, body="", dir=Path("."),
    )


PLUGINS = [_plugin("drive_list", False), _plugin("drive_share", True)]
OWNER = SessionFacts(origin="user", can_card_tools=True)


def _names(authorized) -> list[str]:
    return [s["function"]["name"] for s in authorized.schemas]


def test_the_owners_session_is_handed_everything_in_the_full_menus_order():
    authorized = authorize(OWNER, tools.TOOL_SCHEMAS, PLUGINS)
    assert _names(authorized) == [
        *(s["function"]["name"] for s in tools.TOOL_SCHEMAS), "drive_list", "drive_share",
    ]
    assert not authorized.refused


def test_a_session_nobody_started_is_not_offered_the_owner_only_tools():
    facts = SessionFacts(origin="trigger", can_card_tools=True)
    authorized = authorize(facts, tools.TOOL_SCHEMAS, PLUGINS)
    native = {s["function"]["name"] for s in tools.TOOL_SCHEMAS}
    present = authorization.OWNER_SESSION_ONLY & native
    assert present == authorization.OWNER_SESSION_ONLY, "the table names a tool that is gone"
    for name in present:
        assert name not in authorized
        assert authorized.why_not(name) == authorization.NOT_OWNER_SESSION
    assert set(_names(authorized)) == (native - present) | {"drive_list", "drive_share"}


def test_a_mutating_plugin_needs_somewhere_to_show_its_card():
    facts = SessionFacts(origin="user", can_card_tools=False)
    authorized = authorize(facts, tools.TOOL_SCHEMAS, PLUGINS)
    assert "drive_list" in authorized and "drive_share" not in authorized
    assert authorized.why_not("drive_share") == authorization.NO_TOOL_APPROVER


def test_a_name_that_exists_nowhere_has_no_reason():
    authorized = authorize(OWNER, tools.TOOL_SCHEMAS, PLUGINS)
    assert "no_such_tool" not in authorized
    assert authorized.why_not("no_such_tool") is None
    assert authorized.why_not("drive_list") is None


# --- the agent: every surface is built from the authorized set -------------

import re  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402

from aish import agent as agent_module  # noqa: E402
from aish import claude_max, tool_menu  # noqa: E402
from aish.paths import config_home  # noqa: E402
from tests.test_agent import make_agent, model_says, tool_call, tool_messages  # noqa: E402

REFUSED = sorted(authorization.OWNER_SESSION_ONLY)
UNATTENDED = ("trigger", "schedule", "email")


def _unattended(responses, tmp_path, origin="trigger"):
    return make_agent(
        responses, cwd=str(tmp_path), origin=origin,
        approve_tool=lambda *_a, **_k: True,
    )


def _sent(chat, call=0) -> list[dict]:
    return chat.calls[call]["tools"]


def _text_of(schemas) -> str:
    return "\n".join(
        s["function"]["name"] + " " + s["function"].get("description", "") for s in schemas
    )


def _assert_none_named(text: str, where: str) -> None:
    for name in REFUSED:
        assert not re.search(rf"(?<![a-z_]){name}(?![a-z_])", text), f"{name} named in {where}"


class TestNoSurfaceNamesAnUnauthorizedTool:
    @pytest.mark.parametrize("origin", UNATTENDED)
    def test_the_selected_menu(self, tmp_path, origin):
        agent, chat = _unattended([model_says("done")], tmp_path, origin)
        agent.run_task("schedule this for later and list my automations")
        assert not {s["function"]["name"] for s in _sent(chat)} & set(REFUSED)

    def test_the_full_menu_under_the_kill_switch(self, tmp_path, full_menu):
        agent, chat = _unattended([model_says("done")], tmp_path)
        agent.run_task("anything")
        names = {s["function"]["name"] for s in _sent(chat)}
        assert not names & set(REFUSED)
        assert "run_command" in names

    def test_the_catalog_and_its_text(self, tmp_path):
        home = config_home()
        home.mkdir(parents=True, exist_ok=True)
        (home / "config.toml").write_text('tool_menu = "catalog"\n')
        agent, chat = _unattended([model_says("done")], tmp_path)
        agent.run_task("anything")
        sent = _sent(chat)
        assert sent[-1]["function"]["name"] == tool_menu.LOAD_TOOL
        assert not {s["function"]["name"] for s in sent} & set(REFUSED)
        _assert_none_named(sent[-1]["function"]["description"], "the load_tool catalog")

    def test_what_a_rule_may_require_and_what_claude_max_registers(self, tmp_path):
        agent, _ = _unattended([model_says("done")], tmp_path)
        assert not agent._known_capabilities() & set(REFUSED)
        registered = claude_max.ClaudeMaxAgent._current_tool_defs(SimpleNamespace(inner=agent))
        assert not {s["function"]["name"] for s in registered} & set(REFUSED)

    @pytest.mark.parametrize("name", REFUSED)
    def test_a_call_made_anyway_is_refused_and_never_joins_the_menu(self, tmp_path, name):
        agent, chat = _unattended(
            [model_says(tool_calls=[tool_call(name)]), model_says("done")], tmp_path
        )
        agent.run_task("anything")
        (result,) = tool_messages(agent.messages)
        said = agent_module.NOT_OWNER_SESSION_SAYS[name].format(
            origin="trigger", slug="(unnamed)"
        )
        assert result["content"].startswith(said)
        assert name not in agent._menu.names
        assert name not in {s["function"]["name"] for s in _sent(chat, 1)}


    def test_a_refused_tool_never_rides_the_parallel_read_path(self, tmp_path):
        """The parallel thunks never enter `_dispatch`, so a refused name must
        leave that path before it is taken — whatever the tool reads."""
        agent, _ = _unattended([model_says("done")], tmp_path)
        for name in REFUSED:
            assert agent._read_needs_prompt(name, {}) is True

    def test_the_gate_answers_before_a_skill_read_or_a_rule_can_hold_the_call(self, tmp_path):
        agent, _ = _unattended([model_says("done")], tmp_path)
        asked = []
        agent._skill_gate = lambda *a: asked.append("skill")
        agent._rule_gate = lambda *a: asked.append("rule")
        result = agent._dispatch("schedule_task", {})
        assert str(result).startswith(agent_module.SCHEDULE_ONLY_FROM_OWNER)
        assert asked == []


def test_a_denial_still_outranks_the_authorization_answer(tmp_path):
    agent, _ = _unattended([model_says("done")], tmp_path)
    agent._arm_stop_gate("stop, explain first")
    result = str(agent._dispatch("schedule_task", {}))
    assert not result.startswith(agent_module.SCHEDULE_ONLY_FROM_OWNER)


def test_every_owner_only_tool_has_its_sentence():
    assert set(agent_module.NOT_OWNER_SESSION_SAYS) == authorization.OWNER_SESSION_ONLY


def test_the_owners_session_is_handed_what_it_always_was(tmp_path, full_menu):
    agent, chat = make_agent([model_says("done")], cwd=str(tmp_path))
    agent.run_task("anything")
    assert _sent(chat) == [
        *tools.TOOL_SCHEMAS,
        *(tool_plugins.to_tool_def(t) for t in agent._plugin_tools.values()
          if not t.mutating),
    ]


def test_the_owners_session_with_a_card_channel_is_offered_its_mutating_plugins(tmp_path):
    agent, _ = make_agent(
        [model_says("done")], cwd=str(tmp_path), approve_tool=lambda *_a, **_k: True
    )
    agent._plugin_tools = {t.name: t for t in PLUGINS}
    agent._authorized_for = None
    assert agent._full_menu() == [
        *tools.TOOL_SCHEMAS, *(tool_plugins.to_tool_def(t) for t in PLUGINS)
    ]
    assert not agent._authorized().refused


def test_the_plugin_list_is_only_ever_looked_up_by_name():
    """Outside the seam that builds the authorized set, `_plugin_tools` may be
    asked about ONE name (to run it, or to classify it). Walking it is how a
    surface would come to name a tool the session is not authorized for."""
    lookups = re.compile(
        r"self\._plugin_tools\.get\(name\)|\bif name in self\._plugin_tools:"
        r"|self\._plugin_tools: dict|self\._plugin_tools = \{t\.name: t for t in found\}"
        r"|tools\.TOOL_SCHEMAS, self\._plugin_tools\.values\(\)"
    )
    root = Path(agent_module.__file__).parent
    for path in sorted(root.glob("*.py")):
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if "._plugin_tools" in line.replace("_refresh_plugin_tools", ""):
                assert lookups.search(line), f"{path.name}:{number}: {line.strip()}"
    assert not lookups.search("for name in self._plugin_tools:")
    assert not lookups.search("names = list(self._plugin_tools)")


def test_the_raw_tool_lists_are_read_in_one_place():
    """A presentation site that reads the raw lists has skipped authorization.
    `NATIVE_TOOL_NAMES` answers "is this name native", which presents nothing."""
    allowed = {"NATIVE_TOOL_NAMES = frozenset(", "tools.TOOL_SCHEMAS, self._plugin_tools.values()"}
    root = Path(agent_module.__file__).parent
    for path in sorted(root.glob("*.py")):
        if path.name in ("tools.py", "authorization.py"):
            continue
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if "TOOL_SCHEMAS" in line and not line.lstrip().startswith("#"):
                assert any(a in line for a in allowed), f"{path.name}:{number}: {line.strip()}"
