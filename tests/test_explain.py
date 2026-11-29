"""The diagnostic reader and the brief writer (#214, #239 slice 1).

Two things under test and one law shared by both: the reader must never present
"not recorded" as "recorded and empty", nor either of those as "recorded, then
removed" — the three states redaction and a purgeable evidence store create.
"""

import json
from types import SimpleNamespace

import pytest

from aish import agent as agent_module
from aish import evidence, tool_plugins
from aish import explain as explain_mod
from aish import session as session_module
from aish.session import RENDERLESS_STEPS, SessionLog


# Local rather than imported from test_agent: no test module in this suite
# imports another, and a scripted model is three lines.
def tool_call(name: str, **arguments):
    return SimpleNamespace(function=SimpleNamespace(name=name, arguments=arguments))


def model_says(content: str = "", tool_calls: list | None = None, **extra):
    message = SimpleNamespace(content=content, tool_calls=tool_calls or None, **extra)
    return SimpleNamespace(message=message)


class FakeChat:
    def __init__(self, responses: list):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        response = self.responses.pop(0)
        return iter([response]) if kwargs.get("stream") else response



def make_logged_agent(responses, tmp_path, **kwargs):
    """An Agent wired to a real SessionLog, the way both entry points wire it."""
    from aish.agent import Agent

    log = SessionLog(tmp_path / "session-20260101-000000-000000.jsonl")
    chat = FakeChat(responses)
    agent = Agent(
        model="fake",
        approve=lambda _cmd: True,
        client_chat=chat,
        on_message=log.message,
        step_log=log.step,
        state_dir=tmp_path,
        **kwargs,
    )
    return agent, chat, log


def steps(path, kind):
    out = []
    for line in path.read_text().splitlines():
        record = json.loads(line)
        if record.get("kind") == "trace" and (record.get("step") or {}).get("kind") == kind:
            out.append(record["step"])
    return out


class TestEvidenceStore:
    def test_put_is_content_addressed_and_get_round_trips(self, tmp_path):
        digest = evidence.put("the tool menu", tmp_path)
        assert digest == evidence.digest_of("the tool menu")
        assert evidence.get(digest, tmp_path) == "the tool menu"

    def test_crlf_round_trips_exactly(self, tmp_path):
        """A mail body written with CRLF line ends is what was recorded; a
        universal-newline read failed its hash and every such body read as
        "not recorded" (367 of the owner's 454 Gmail bodies, 2026-11-02)."""
        from aish import turns

        text = "Dzień dobry,\r\nZrobiłam dopłatę.\r\n"
        digest = evidence.put(text, tmp_path)
        assert evidence.get(digest, tmp_path) == text
        sent = turns.put(text, tmp_path, "session-crlf.jsonl")
        assert turns.get(sent, tmp_path, "session-crlf.jsonl") == text

    def test_identical_content_is_stored_once(self, tmp_path):
        first = evidence.put("same bytes", tmp_path)
        second = evidence.put("same bytes", tmp_path)
        assert first == second
        blobs = list(evidence.store_dir(tmp_path).rglob("*"))
        assert len([b for b in blobs if b.is_file()]) == 1

    def test_purge_makes_get_report_absence(self, tmp_path):
        """The operation that keeps forget/redact honest once a body is
        referenced from more than one log."""
        digest = evidence.put("a remembered secret", tmp_path)
        assert evidence.purge(digest, tmp_path) is True
        assert evidence.get(digest, tmp_path) is None
        assert evidence.purge(digest, tmp_path) is False  # already gone

    def test_a_tampered_blob_is_not_handed_back(self, tmp_path):
        """Returning bytes that do not hash to their own name would let a
        reader quote evidence that is not what was recorded."""
        digest = evidence.put("original", tmp_path)
        path = next(p for p in evidence.store_dir(tmp_path).rglob("*") if p.is_file())
        path.write_text("substituted")
        assert evidence.get(digest, tmp_path) is None

    def test_undecodable_bytes_read_back_as_absent_rather_than_raising(self, tmp_path):
        """The store is text-only by construction, not by enforcement: nothing
        here can WRITE binary, and nothing here refuses to read it either. A
        blob whose bytes are not UTF-8 must land on the same answer as a
        truncated one — what is on disk is not what was recorded — because the
        module's stated law is that unreadable bytes are reportable, not an
        error, and this is a READER."""
        digest = evidence.put("original", tmp_path)
        path = next(p for p in evidence.store_dir(tmp_path).rglob("*") if p.is_file())
        path.write_bytes(b"\xff\xd8\xff\xe0 not text at all")
        assert evidence.get(digest, tmp_path) is None

    def test_no_state_dir_still_yields_a_reference(self, tmp_path):
        """A caller with nowhere to write must still record a digest, so the
        reader reports it as unresolvable rather than as never recorded."""
        digest = evidence.put("orphan", None)
        assert digest == evidence.digest_of("orphan")
        assert evidence.get(digest, None) is None


class TestBriefWriter:
    def test_brief_is_registered_renderless(self):
        """Both halves are required (docs/trace-records.md): log-only emit AND
        the replay skip. Either alone still opens an empty live trace card."""
        assert "brief" in RENDERLESS_STEPS

    def test_brief_never_reaches_a_renderer(self, tmp_path):
        rendered = []
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.on_step = rendered.append
        agent.run_task("hello")
        assert steps(log.path, "brief"), "nothing was logged"
        assert not [s for s in rendered if s.get("kind") == "brief"]

    def test_menu_bytes_land_in_the_store_and_resolve(self, tmp_path):
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.run_task("hello")
        (brief,) = steps(log.path, "brief")
        menu = json.loads(evidence.get(brief["tools"]["digest"], tmp_path))
        names = {entry["function"]["name"] for entry in menu}
        assert "run_command" in names and "read_url" in names
        assert brief["tools"]["count"] == len(menu)
        assert brief["tools"]["names"] == sorted(names)
        # The point of storing the bytes: descriptions and schemas, not names.
        assert all(entry["function"].get("description") for entry in menu)

    def test_options_are_recorded_beside_the_menu(self, tmp_path):
        agent, _, log = make_logged_agent(
            [model_says("done")], tmp_path, num_ctx=4096, think=True
        )
        agent.run_task("hello")
        (brief,) = steps(log.path, "brief")
        assert brief["options"]["model"] == "fake"
        assert brief["options"]["num_ctx"] == 4096
        assert brief["options"]["think"] is True
        # How the provider carries the per-task reminder, recorded as a declared
        # fact rather than left for a reader to infer (#241).
        assert brief["options"]["system_role"] == "all_system"
        assert brief["options"]["provider"] == "ollama"

    def test_written_once_per_task_not_once_per_model_call(self, tmp_path, full_menu):
        """Interning within a task: several model calls that were handed the
        same menu and the same system text name it once."""
        agent, _, log = make_logged_agent(
            [
                model_says(tool_calls=[tool_call("read_docs", command="ls")]),
                model_says("first"),
            ],
            tmp_path,
        )
        agent.run_task("one")
        assert agent._model_call == 2, "the task must make more than one call"
        assert len(steps(log.path, "brief")) == 1

    def test_the_menu_bytes_are_stored_once_however_many_briefs(self, tmp_path):
        """What interning is FOR. The system text moves every task (the reminder
        carries the current time), so a second task writes a second brief — but
        the menu is ~31 KB and unchanged, and content addressing means it is on
        disk once. Asserting the record count here would pin the clock."""
        agent, _, log = make_logged_agent(
            [model_says("first"), model_says("second")], tmp_path
        )
        agent.run_task("one")
        agent.run_task("two")
        digests = {b["tools"]["digest"] for b in steps(log.path, "brief")}
        assert len(digests) == 1
        digest = digests.pop()
        stored = [p for p in (tmp_path / "evidence").rglob("*") if p.is_file()]
        assert sum(1 for p in stored if p.name == digest) == 1

    def test_a_menu_change_mid_turn_is_recorded_at_the_call_it_changed_at(self, tmp_path):
        """The reason this is per model call and not per turn: the plugin menu
        refreshes at the top of every call, so a tool appearing mid-task must
        not be attributed to the whole turn."""
        agent, _, log = make_logged_agent(
            [
                model_says(tool_calls=[tool_call("read_docs", command="ls")]),
                model_says("done"),
            ],
            tmp_path,
        )
        late_tool = tool_plugins.Tool(
            name="late_tool", description="arrived mid-turn", executable="true",
            mutating=False, schema={}, timeout=5, body="", dir=tmp_path,
        )
        original = agent._refresh_plugin_tools

        def grow_on_second_call():
            original()
            if agent._model_call >= 1:
                agent._plugin_tools = {**agent._plugin_tools, "late_tool": late_tool}
                agent._authorized_for = None

        agent._refresh_plugin_tools = grow_on_second_call
        agent.run_task("go")
        briefs = steps(log.path, "brief")
        assert len(briefs) == 2
        assert briefs[0]["model_call"] == 1 and briefs[1]["model_call"] == 2
        assert "late_tool" not in briefs[0]["tools"]["names"]
        assert "late_tool" in briefs[1]["tools"]["names"]

    def test_the_system_text_is_stored_and_resolves(self, tmp_path):
        """The question this exists for: a model acting on a constraint nobody
        can find. The `context` record names WHICH memory was injected; only the
        bytes say what it told the model."""
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.run_task("hello")
        (brief,) = steps(log.path, "brief")
        texts = [evidence.get(part["digest"], tmp_path) for part in brief["system"]]
        assert all(t is not None for t in texts), "a digest did not resolve"
        joined = "\n".join(texts)
        # The standing prompt and the per-task reminder are both in there.
        assert "aish" in joined
        assert agent_module.TASK_REMINDER_MARK in joined
        assert [part["chars"] for part in brief["system"]] == [len(t) for t in texts]

    def test_system_evidence_is_the_bytes_as_sent(self, tmp_path):
        """Recorded as what went out, not as a list of contributors — so the
        reader never has to reassemble four sources in the right order to answer
        "what was it actually told"."""
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.run_task("hello")
        (brief,) = steps(log.path, "brief")
        sent = [m for m in agent.messages if m.get("role") == "system"]
        assert len(brief["system"]) == len(sent)
        for part, message in zip(brief["system"], sent, strict=True):
            assert evidence.get(part["digest"], tmp_path) == message["content"]
            assert agent.messages[part["at"]] is message

    def test_a_changed_rule_or_memory_writes_a_new_brief(self, tmp_path):
        """The menu can be identical while what the model was TOLD is not. A
        stamp over only the tools would let a reader conclude the turn was
        handed what the previous one was."""
        agent, _, log = make_logged_agent(
            [model_says("first"), model_says("second")], tmp_path
        )
        agent.run_task("one")
        first = steps(log.path, "brief")[-1]
        agent.base_context = "the shop closes at 18:00"
        agent.run_task("two")
        second = steps(log.path, "brief")[-1]
        assert first["tools"]["digest"] == second["tools"]["digest"]
        assert first["system"] != second["system"]
        assert "18:00" in evidence.get(second["system"][0]["digest"], tmp_path)

    def test_replay_ignores_the_brief(self, tmp_path):
        """Renderless on both paths: a log carrying a brief must reconstruct to
        the same events as one without it."""
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.run_task("hello")
        with_brief = session_module.SessionLog.reconstruct_events(log.path)
        lines = [
            line
            for line in log.path.read_text().splitlines()
            if (json.loads(line).get("step") or {}).get("kind") != "brief"
        ]
        stripped = tmp_path / "stripped.jsonl"
        stripped.write_text("\n".join(lines) + "\n")
        assert session_module.SessionLog.reconstruct_events(stripped) == with_brief


class TestReasoningCapture:
    """#240. The rendered `thinking` step keeps a snippet for a status ticker —
    26 characters on average across a real month — and that was the only durable
    record of how the model decided."""

    def test_both_new_kinds_are_registered_renderless(self):
        assert {"reasoning", "call"} <= RENDERLESS_STEPS

    def test_full_thinking_is_kept_not_a_snippet(self, tmp_path):
        essay = "I should check the Polish shops first. " * 40
        agent, _, log = make_logged_agent(
            [model_says("here you go", thinking=essay)], tmp_path
        )
        agent.run_task("find me a hammock")
        (record,) = steps(log.path, "reasoning")
        assert record["text"] == essay
        assert "truncated" not in record
        # …and the rendered step still carries only its snippet, unchanged.
        (rendered,) = steps(log.path, "thinking_cancel") or steps(log.path, "thinking")
        assert len(str(rendered.get("gist", ""))) <= 120

    def test_reasoning_never_reaches_a_renderer(self, tmp_path):
        """A quarter megabyte of reasoning hung off the rendered step would
        cross the wire live AND land in replay."""
        rendered = []
        agent, _, log = make_logged_agent([model_says("ok", thinking="lots")], tmp_path)
        agent.on_step = rendered.append
        agent.run_task("hello")
        assert steps(log.path, "reasoning")
        assert not [s for s in rendered if s.get("kind") == "reasoning"]

    def test_the_cap_is_named_and_says_how_much_it_cut(self, tmp_path):
        """Contract §8.5: a named constant, and a truncated record says which
        cap cut it — a silently short record is indistinguishable from a model
        that was silently brief."""
        from aish import agent as agent_module

        monkey = agent_module.REASONING_CHARS
        agent_module.REASONING_CHARS = 50
        try:
            agent, _, log = make_logged_agent([model_says("ok", thinking="x" * 130)], tmp_path)
            agent.run_task("hello")
        finally:
            agent_module.REASONING_CHARS = monkey
        (record,) = steps(log.path, "reasoning")
        assert len(record["text"]) == 50
        assert record["truncated"] == 80
        assert record["cap_source"] == "constant:REASONING_CHARS"

    def test_the_default_cap_cannot_bite_at_the_default_context(self):
        """The cap is a backstop, not a limit: a turn cannot generate more than
        num_ctx tokens, so at 32k context it is unreachable by ~2x."""
        from aish.agent import REASONING_CHARS

        assert REASONING_CHARS >= 32768 * 4

    def test_a_turn_records_one_reasoning_per_model_call(self, tmp_path):
        agent, _, log = make_logged_agent(
            [
                model_says(tool_calls=[tool_call("read_docs", command="ls")], thinking="first"),
                model_says("done", thinking="second"),
            ],
            tmp_path,
        )
        agent.run_task("go")
        got = steps(log.path, "reasoning")
        assert [r["text"] for r in got] == ["first", "second"]
        assert [r["model_call"] for r in got] == [1, 2]

    def test_the_stop_reason_is_recorded(self, tmp_path):
        agent, _, log = make_logged_agent(
            [model_says("cut off", stop="max_tokens")], tmp_path
        )
        agent.run_task("hello")
        (record,) = steps(log.path, "reasoning")
        assert record["stop"] == "max_tokens"

    def test_ollama_puts_the_reason_somewhere_else_and_it_is_still_found(self, tmp_path):
        """The adapted backends set it on the message; ollama sets `done_reason`
        on the RESPONSE. Reading only one place records nothing for every local
        model, and the absence reads as "the provider did not say" when in fact
        nobody looked."""
        response = model_says("done")
        response.done_reason = "stop"
        agent, _, log = make_logged_agent([response], tmp_path)
        agent.run_task("hello")
        (record,) = steps(log.path, "reasoning")
        assert record["stop"] == "stop"

    def test_aishs_own_sentence_is_not_attributed_to_the_model(self, tmp_path):
        """The Anthropic path fabricates a refusal sentence and logs it as model
        content. Unmarked, a dossier credits the harness's words to the model."""
        agent, _, log = make_logged_agent(
            [model_says("(the model declined this request…)", synthesized=True)], tmp_path
        )
        agent.run_task("hello")
        (record,) = steps(log.path, "reasoning")
        assert record["synthesized"] is True
        assert "aish's sentence" in explain_mod.explain(log.path, root=tmp_path)

    def test_block_types_are_recorded_without_their_content(self, tmp_path):
        """Enough to see a provider-redacted thinking block; not enough to
        store a second copy of the turn."""
        blocks = [{"type": "redacted_thinking", "data": "opaque"}, {"type": "text", "text": "hi"}]
        agent, _, log = make_logged_agent([model_says("hi", raw_blocks=blocks)], tmp_path)
        agent.run_task("hello")
        (record,) = steps(log.path, "reasoning")
        assert record["blocks"] == ["redacted_thinking", "text"]
        assert "opaque" not in json.dumps(record)


class TestEmittedArguments:
    def test_the_exact_arguments_are_recorded(self, tmp_path):
        """The rendered step keeps a per-tool label — the query for a search,
        the path for an edit — and is silent about every other argument."""
        agent, _, log = make_logged_agent(
            [
                model_says(tool_calls=[tool_call("read_docs", command="tar", topic="--exclude")]),
                model_says("done"),
            ],
            tmp_path,
        )
        agent.run_task("go")
        (record,) = steps(log.path, "call")
        assert record["args"] == {"command": "tar", "topic": "--exclude"}
        assert record["name"] == "read_docs"

    def test_arguments_are_capped_per_value_not_per_blob(self, tmp_path):
        """A huge body on a write must not push the path beside it out."""
        from aish import agent as agent_module

        args, dropped = agent_module._safe_args(
            {"path": "/tmp/x", "content": "y" * 9000}, agent_module.CALL_ARG_CHARS
        )
        assert args["path"] == "/tmp/x"
        assert len(args["content"]) == agent_module.CALL_ARG_CHARS
        assert dropped == 9000 - agent_module.CALL_ARG_CHARS

    def test_a_value_that_cannot_serialise_keeps_its_key(self, tmp_path):
        """Which argument was passed matters even when what it held does not
        survive JSON — dropping the key loses the more important half."""
        from aish import agent as agent_module

        args, _ = agent_module._safe_args({"fn": object()}, 100)
        assert "fn" in args and isinstance(args["fn"], str)

    def test_malformed_arguments_are_distinguished_from_no_arguments(self, tmp_path):
        """A JSON decode failure becomes `{}` downstream, which is exactly what
        a deliberate no-argument call looks like — and the two route to
        different repairs."""
        from aish.backends import _parse_args, _tool_function

        assert _parse_args("{not json") == ({}, True)
        assert _parse_args("") == ({}, False)
        assert _parse_args("[1,2]") == ({}, True)
        assert _tool_function("t", "{bad").malformed is True
        assert _tool_function("t", '{"a":1}').malformed is False

    def test_a_malformed_call_is_named_on_the_turn_that_emitted_it(self, tmp_path):
        broken = SimpleNamespace(
            function=SimpleNamespace(name="read_docs", arguments={}, malformed=True)
        )
        agent, _, log = make_logged_agent(
            [model_says(tool_calls=[broken]), model_says("done")], tmp_path
        )
        agent.run_task("go")
        first = steps(log.path, "reasoning")[0]
        assert first["malformed"] == ["read_docs"]
        assert "did not parse" in explain_mod.explain(log.path, root=tmp_path)

    def test_replay_ignores_both_new_kinds(self, tmp_path):
        agent, _, log = make_logged_agent(
            [
                model_says(tool_calls=[tool_call("read_docs", command="ls")], thinking="why"),
                model_says("done"),
            ],
            tmp_path,
        )
        agent.run_task("go")
        full = session_module.SessionLog.reconstruct_events(log.path)
        lines = [
            line
            for line in log.path.read_text().splitlines()
            if (json.loads(line).get("step") or {}).get("kind")
            not in ("reasoning", "call", "brief")
        ]
        stripped = tmp_path / "stripped.jsonl"
        stripped.write_text("\n".join(lines) + "\n")
        assert session_module.SessionLog.reconstruct_events(stripped) == full


class TestCoverageHoles:
    """#241. Each of these let a reader reach a confident FALSE conclusion,
    which is worse than the gap it replaced."""

    def test_the_mid_task_trim_is_recorded(self, tmp_path):
        """The third trim site ran mid-task and recorded nothing, so a result the
        model read at step 2 could be a stub by step 7 with no trace. The
        transcript still holds the full text, so the log positively suggested
        the model had something it did not."""
        agent, _, log = make_logged_agent([model_says("done")], tmp_path, num_ctx=1)
        agent.messages.extend(
            [
                {"role": "user", "content": "go"},
                {"role": "tool", "tool_name": "read_url", "content": "x" * 4000},
                {"role": "tool", "tool_name": "web_search", "content": "y" * 4000},
                {"role": "tool", "tool_name": "read_file", "content": "z" * 4000},
                {"role": "tool", "tool_name": "recall", "content": "w" * 4000},
            ]
        )
        agent._enforce_budget(1)
        (record,) = [s for s in steps(log.path, "trim") if s["policy"] == "mid_task_budget"]
        assert record["affected"] >= 1
        assert record["budget"] is not None
        assert [s["tool"] for s in record["stubbed"]]

    def test_a_trim_names_which_results_were_stubbed(self, tmp_path):
        """`affected: 3` said something was cut but never WHAT."""
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.messages.extend(
            [
                {"role": "user", "content": "go"},
                {"role": "tool", "tool_name": "read_url", "content": "x" * 4000},
            ]
        )
        agent.num_ctx = 1024   # a 3072-char budget, so the history overflows
        agent._trim_history_to_budget()
        (record,) = steps(log.path, "trim")
        (stub,) = record["stubbed"]
        assert stub["at"] == 2 and stub["tool"] == "read_url"
        # …and whether the model can fetch it back, which is a different fact
        # about the same turn: with a key the history is bounded, without one
        # it is lossy.
        assert stub["continuation"], stub
        assert agent.messages[2]["content"].endswith("]")
        assert stub["continuation"] in agent.messages[2]["content"]

    def test_the_dossier_names_the_stubbed_results(self, tmp_path):
        path = tmp_path / "session-stub.jsonl"
        rows = [
            {"kind": "task_start", "ts": "t", "prompt": "hi"},
            {"kind": "trace", "step": {"kind": "trim", "policy": "eager_stub", "affected": 2,
                                       "bytes_before": 9000, "bytes_after": 400, "turn": 1,
                                       "stubbed": [{"at": 2, "tool": "read_url"},
                                                   {"at": 4, "tool": "web_search"}]}},
        ]
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        out = explain_mod.explain(path, root=tmp_path)
        assert "stubbed for the model" in out
        assert "#2 read_url" in out and "#4 web_search" in out

    def test_an_old_trim_record_says_which_messages_are_unknown(self, tmp_path):
        """A log written before #241 has `affected` but no `stubbed`. That must
        read as "not recorded", never as "nothing was stubbed"."""
        path = tmp_path / "session-oldtrim.jsonl"
        rows = [
            {"kind": "task_start", "ts": "t", "prompt": "hi"},
            {"kind": "trace", "step": {"kind": "trim", "policy": "eager_stub", "affected": 3,
                                       "bytes_before": 900, "bytes_after": 400, "turn": 1}},
        ]
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        out = explain_mod.explain(path, root=tmp_path)
        assert "which messages" in out and explain_mod.NOT_RECORDED in out

    def test_steering_typed_mid_task_appears_in_the_dossier(self, tmp_path):
        """It is folded into the model's messages without passing through the
        recorder, and is not restored on resume — this trace step is the only
        place it exists."""
        path = tmp_path / "session-steer.jsonl"
        rows = [
            {"kind": "task_start", "ts": "t", "prompt": "find a hammock"},
            {"kind": "trace", "step": {"kind": "injected", "text": "only Polish shops please"}},
        ]
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        out = explain_mod.explain(path, root=tmp_path)
        assert "only Polish shops please" in out
        assert "typed mid-task" in out

    def test_the_reminder_reaching_the_model_as_a_user_message_is_stated(self, tmp_path):
        """On the OpenAI-shaped backends aish's per-task reminder is relabelled
        `user` (#74). A dossier claiming system authority was in force would be
        describing something the model never saw."""
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.provider = "gemini"
        agent.run_task("hello")
        out = explain_mod.explain(log.path, root=tmp_path)
        assert "reached this model as a USER message" in out

    def test_declared_system_policy_matches_the_code(self):
        """The record carries a DECLARED policy so a reader never has to infer
        it from source. Declaring and doing must therefore be pinned together,
        or the record becomes a confident lie the day the converter changes."""
        from aish import backends

        history = [
            {"role": "system", "content": "base"},
            {"role": "system", "content": "<system-reminder>per-task</system-reminder>"},
            {"role": "user", "content": "hi"},
        ]
        converted = backends.convert_messages(history)
        roles = [m["role"] for m in converted]
        demoted = roles.count("system") == 1 and "user" in roles[1:2]
        assert demoted, roles
        for name in ("gemini", "openai"):
            assert backends.system_role_policy(name) == "first_only"
        assert backends.system_role_policy("ollama") == "all_system"
        # An unknown provider goes through the same converter, so it inherits
        # the demoting policy rather than the safe-sounding one.
        assert backends.system_role_policy("something-new") == "first_only"


class TestReaderIsPureAndHonest:
    def test_no_model_and_no_live_state_can_reach_the_reader(self):
        """§0: an explanation is assembled from recorded evidence, never
        re-derived from source. A reader that can reach a backend, a rule file
        or the live tool table can answer with how aish behaves TODAY.

        Checked against the IMPORT GRAPH, not the source text. A substring scan
        reads a module name in a comment as a violation, which teaches the next
        author to reword the prose — and a test you satisfy by rewording is one
        that will wave the real import through later.
        """
        import ast
        import pathlib

        # `signin` joined the list with #325: it holds the failure TABLE, so a
        # reader that could import it could explain a recorded verdict by
        # re-running the rule that produced it — an answer about how aish
        # behaves today, wearing a record's clothes. The reader's words for
        # those tokens are pinned against the vocabulary by a test instead.
        # `ratelimit` joined the list with #330's contributor breakdown. It
        # owns `estimate_tokens`, whose chars/3 is the GOVERNOR's convention
        # today — importing it would put today's divisor in front of a log
        # written under another one, and hand this reader a module that reports
        # how aish behaves NOW. The reader's refusal to estimate had no
        # enforcing line until this one; a guarantee stated only in prose is the
        # shape this repository keeps finding broken.
        forbidden = {"backends", "ollama", "rules", "rule_compiler", "tools",
                     "tool_plugins", "skills", "embeddings", "web", "browser",
                     "signin", "ratelimit"}
        tree = ast.parse(pathlib.Path(explain_mod.__file__).read_text())
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.update(alias.name for alias in node.names)
                if node.module:
                    imported.add(node.module.split(".")[-1])
        assert not (imported & forbidden), imported & forbidden

    def test_a_turn_names_the_tools_that_were_on_the_menu(self, tmp_path):
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.run_task("hello")
        out = explain_mod.explain(log.path, root=tmp_path, show_tools=True)
        assert "run_command" in out
        assert "resolved" in out  # the bytes were found, not merely referenced

    def test_purged_bytes_are_reported_as_purged_not_as_unrecorded(self, tmp_path):
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.run_task("hello")
        (brief,) = steps(log.path, "brief")
        evidence.purge(brief["tools"]["digest"], tmp_path)
        out = explain_mod.explain(log.path, root=tmp_path)
        assert "purged" in out
        assert explain_mod.NOT_RECORDED not in out.split("brief")[1].split("\n")[0]

    def test_a_log_that_predates_a_record_says_not_recorded(self, tmp_path):
        """A kind absent from the WHOLE file means the writer did not exist —
        a different answer from a turn that happens to have none."""
        path = tmp_path / "session-old.jsonl"
        path.write_text(
            json.dumps({"kind": "task_start", "ts": "2026-01-01T00:00:00", "prompt": "hi"})
            + "\n"
            + json.dumps({"kind": "message", "role": "assistant", "content": "hello"})
            + "\n"
        )
        out = explain_mod.explain(path, root=tmp_path)
        assert explain_mod.NOT_RECORDED in out

    def test_turns_are_bracketed_by_task_start(self, tmp_path):
        agent, _, log = make_logged_agent([model_says("a"), model_says("b")], tmp_path)
        agent.run_task("first")
        agent.run_task("second")
        assert "turn 1" in explain_mod.explain(log.path, 1, root=tmp_path)
        assert "second" in explain_mod.explain(log.path, 2, root=tmp_path)
        assert "first" not in explain_mod.explain(log.path, 2, root=tmp_path)

    def test_a_missing_turn_is_reported_rather_than_guessed(self, tmp_path):
        agent, _, log = make_logged_agent([model_says("a")], tmp_path)
        agent.run_task("only one")
        assert "no turn 9" in explain_mod.explain(log.path, 9, root=tmp_path)

    def test_a_refused_gate_is_shown_and_allowed_ones_are_counted(self, tmp_path):
        path = tmp_path / "session-gates.jsonl"
        rows = [
            {"kind": "task_start", "ts": "2026-01-01T00:00:00", "prompt": "do it"},
            {"kind": "trace", "step": {"kind": "tool", "name": "run_command", "call": 1,
                                       "ok": False, "status": "failed", "turn": 1,
                                       "decision": "blocked"}},
            {"kind": "trace", "step": {"kind": "gate", "call": 1, "at": "gate",
                                       "gate": "rule", "rule": "no-rm", "verdict": "blocked",
                                       "turn": 1}},
            {"kind": "trace", "step": {"kind": "gate", "call": 1, "at": "gate",
                                       "gate": "rule", "rule": "quiet", "verdict": "allowed",
                                       "turn": 1}},
        ]
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        out = explain_mod.explain(path, root=tmp_path)
        assert "no-rm" in out and "blocked" in out
        assert "1 gate(s) allowed" in out
        assert "quiet" not in out  # collapsed, so the refusal is not buried

    def test_a_verify_verdict_is_not_reported_as_a_broken_join(self, tmp_path):
        """Verify verdicts are about the turn's answer and carry no call id.
        Filing them under 'no tool step for this call' read like a bug."""
        path = tmp_path / "session-verify.jsonl"
        rows = [
            {"kind": "task_start", "ts": "2026-01-01T00:00:00", "prompt": "hi"},
            {"kind": "trace", "step": {"kind": "gate", "at": "verify", "gate": "rule.verify",
                                       "verdict": "allowed", "turn": 1}},
        ]
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        out = explain_mod.explain(path, root=tmp_path)
        assert "no tool step" not in out
        assert "verify" in out

    def test_an_advised_verdict_is_not_summarised_as_a_refusal(self, tmp_path):
        """`advised` means the answer WAS delivered, carrying a not-followed
        note. The contract records that conflating it with a termination had the
        ledger counting shipped answers as stops."""
        path = tmp_path / "session-advised.jsonl"
        rows = [
            {"kind": "task_start", "ts": "2026-01-01T00:00:00", "prompt": "hi"},
            {"kind": "trace", "step": {"kind": "gate", "at": "verify", "gate": "rule.verify",
                                       "rule": "live-price", "verdict": "advised", "turn": 1}},
            {"kind": "trace", "step": {"kind": "gate", "at": "verify", "gate": "rule.verify",
                                       "rule": "no-flattery", "verdict": "allowed", "turn": 1}},
        ]
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        out = explain_mod.explain(path, root=tmp_path)
        assert "answer delivered, with a note" in out
        assert "1 check(s) passed" in out  # the advised row is not counted as failed

    def test_a_redaction_is_announced(self, tmp_path):
        path = tmp_path / "session-redacted.jsonl"
        rows = [
            {"kind": "redact", "ts": "2026-01-02T00:00:00", "turn": "abc", "at": "2026-01-02",
             "records": 26},
            {"kind": "task_start", "ts": "2026-01-02T00:01:00", "prompt": "what remains"},
        ]
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        out = explain_mod.explain(path, root=tmp_path)
        assert "redacted 26 record(s)" in out

    def test_a_torn_line_does_not_stop_the_explanation(self, tmp_path):
        """A reader that raises on one bad line cannot explain the session that
        produced it — and a torn line is the failure every other reader of this
        file silently skips."""
        path = tmp_path / "session-torn.jsonl"
        path.write_text(
            json.dumps({"kind": "task_start", "ts": "t", "prompt": "hi"})
            + "\n{not json\n"
            + json.dumps({"kind": "message", "role": "assistant", "content": "answered"})
            + "\n"
        )
        out = explain_mod.explain(path, root=tmp_path)
        assert "answered" in out

    def test_an_ambiguous_name_lists_candidates_instead_of_choosing(self, tmp_path):
        for stamp in ("session-20260101-a.jsonl", "session-20260101-b.jsonl"):
            (tmp_path / stamp).write_text("")
        assert len(explain_mod.resolve("20260101", tmp_path)) == 2


class TestSubcommand:
    def test_explain_is_reachable_from_argv(self, tmp_path, monkeypatch, capsys):
        from aish import cli

        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.run_task("hello")
        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        monkeypatch.setattr("sys.argv", ["aish", "explain", log.path.name])
        assert cli.main() == 0
        assert "run_command" in capsys.readouterr().out

    def test_an_unmatched_name_fails_loudly(self, tmp_path, monkeypatch, capsys):
        from aish import cli

        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        monkeypatch.setattr("sys.argv", ["aish", "explain", "nothing-like-this"])
        assert cli.main() == 1
        assert "no chat log matching" in capsys.readouterr().out


def _only_first_brief(path):
    """The log as an interned session writes it: one brief, at the turn it
    changed at. `make_logged_agent` writes one per task because the per-task
    reminder carries the clock, so the case has to be made rather than waited
    for."""
    kept, seen = [], False
    for line in path.read_text().splitlines():
        if (json.loads(line).get("step") or {}).get("kind") == "brief":
            if seen:
                continue
            seen = True
        kept.append(line)
    trimmed = path.with_name("interned.jsonl")
    trimmed.write_text("\n".join(kept) + "\n")
    return trimmed


class TestDossier:
    """The single assembly both renderers read (#243)."""

    def test_it_serialises_whole(self, tmp_path):
        """The web panel fetches this as JSON. A field that cannot cross the
        wire is a field the phone silently does not have."""
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.run_task("hello")
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        assert json.loads(json.dumps(doc))["prompt"] == "hello"

    def test_the_system_text_rides_along_resolved(self, tmp_path):
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.run_task("hello")
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        system = doc["given"]["briefs"][0]["system"]
        assert system["state"] == explain_mod.RECORDED
        assert all(part["state"] == explain_mod.RECORDED for part in system["parts"])
        assert any(agent_module.TASK_REMINDER_MARK in part["text"] for part in system["parts"])

    def test_purged_bytes_are_purged_not_missing(self, tmp_path):
        """The distinction the whole reader exists for. A purged blob must not
        read as a turn that was told nothing."""
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.run_task("hello")
        (brief,) = steps(log.path, "brief")
        evidence.purge(brief["system"][0]["digest"], tmp_path)
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        parts = doc["given"]["briefs"][0]["system"]["parts"]
        assert parts[0]["state"] == explain_mod.PURGED
        assert parts[0]["text"] is None
        assert "purged" in explain_mod.explain(log.path, root=tmp_path)

    def test_a_turn_with_no_brief_of_its_own_is_shown_the_one_in_force(self, tmp_path):
        """The brief is interned, so most turns have none of their own. A panel
        that rendered only this turn's brief would show an empty "what it was
        given" on nearly every turn — the one screen the feature exists for."""
        agent, _, log = make_logged_agent(
            [model_says("first"), model_says("second")], tmp_path
        )
        agent.run_task("one")
        agent.run_task("two")
        # The interned case: the second turn's brief is dropped, which is what
        # a session whose tools and system text did not move actually writes.
        lg = explain_mod.load(_only_first_brief(log.path))
        first = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        second = explain_mod.dossier(lg.turns[1], lg, tmp_path)
        assert first["given"]["briefs"][0]["written_here"] is True
        assert second["given"]["briefs"], "the turn was shown no brief at all"
        assert second["given"]["briefs"][0]["written_here"] is False
        assert second["given"]["briefs"][0]["in_force_since"] == 1
        assert second["given"]["carried"] is True
        # …and the tools are actually THERE, which is the point of carrying it.
        assert second["given"]["briefs"][0]["tools"]["count"]

    def test_carried_forward_is_never_confused_with_written_here(self, tmp_path):
        """A reader who cannot tell them apart concludes "the tools changed at
        turn 2" off a record that only says they had not changed since turn 1."""
        agent, _, log = make_logged_agent(
            [model_says("first"), model_says("second")], tmp_path
        )
        agent.run_task("one")
        agent.run_task("two")
        out = explain_mod.explain(_only_first_brief(log.path), 2, root=tmp_path)
        assert "unchanged since turn 1" in out

    def test_a_log_predating_the_record_says_not_recorded(self, tmp_path):
        """Absence must never be the evidence: a log with no brief at all is a
        different answer from a turn whose brief was unchanged."""
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.run_task("hello")
        stripped = tmp_path / "old.jsonl"
        stripped.write_text(
            "\n".join(
                line
                for line in log.path.read_text().splitlines()
                if (json.loads(line).get("step") or {}).get("kind") != "brief"
            )
            + "\n"
        )
        lg = explain_mod.load(stripped)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        assert doc["given"]["state"] == explain_mod.MISSING
        assert doc["given"]["carried"] is False


class TestWorthALook:
    """Facts about a turn, never causes — and never a claim of "all clear"."""

    def _doc(self, log, tmp_path):
        lg = explain_mod.load(log.path)
        return explain_mod.dossier(lg.turns[0], lg, tmp_path)

    def test_a_failed_call_is_flagged_and_cites_the_call(self, tmp_path, monkeypatch):
        agent, _, log = make_logged_agent(
            [
                model_says(tool_calls=[tool_call("read_docs", command="nope")]),
                model_says("gave up"),
            ],
            tmp_path,
        )
        monkeypatch.setattr(
            agent_module.tools,
            "read_docs",
            lambda *a, **k: agent_module.tools.ToolOutcome(
                "no such page", ok=False, status="not_found"
            ),
        )
        agent.run_task("go")
        rows = self._doc(log, tmp_path)["notes"]["rows"]
        failed = [r for r in rows if r["check"] == "tool_failed"]
        assert failed, rows
        # The section a READER sees, not the record kind it came from: the
        # panel's three parts are given / flow / produced — and, since #352,
        # the step-screen step and the pane the row was computed from.
        assert failed[0]["where"] == {
            "section": "flow", "call": 1, "step": "c1", "pane": "result",
        }
        assert "read_docs" in failed[0]["text"]

    def test_every_row_cites_where_it_came_from(self, tmp_path):
        """A row the reader cannot follow back to a record is an assertion, not
        evidence."""
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.run_task("hello")
        for row in self._doc(log, tmp_path)["notes"]["rows"]:
            assert row["where"].get("section") in {"given", "flow", "produced"}
            assert row["text"].strip()

    def test_the_empty_case_names_the_checks_rather_than_claiming_all_clear(
        self, tmp_path, monkeypatch
    ):
        """"Nothing unusual in this turn" is a claim a checker is not entitled
        to make: it only knows the classes somebody coded, so on the one turn
        whose cause is an uncoded class it would state the opposite of the
        truth, directly above the evidence."""
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.run_task("hello")
        monkeypatch.setattr(
            explain_mod,
            "notes",
            lambda doc: {"rows": [], "checks": [{"id": "x", "label": "y"}] * 4},
        )
        text = explain_mod.explain(log.path, root=tmp_path)
        assert "nothing flagged by the 4 checks this reader runs" in text
        assert "nothing unusual" not in text.lower()

    def test_only_a_NEAR_abstention_is_worth_a_look(self, tmp_path):
        """The rule corpus is evaluated in full against every turn, so "this
        rule did not apply" is the ordinary case for almost all of them. Listing
        them all put six rows of noise above the two real findings on the first
        live turn this ran against."""
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.run_task("hello")
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        doc["given"]["rules"] = {
            "state": explain_mod.RECORDED,
            "corpus": {},
            "skipped": [],
            "dropped": 0,
            "groups": {
                "abstain": [
                    {"rule": "far-off", "evidence": {"sim": 0.10, "floor": 0.62}},
                    {"rule": "near-miss", "evidence": {"sim": 0.58, "floor": 0.62}},
                    {"rule": "no-distance", "evidence": {}},
                ]
            },
        }
        rows = [r for r in explain_mod.notes(doc)["rows"] if r["check"] == "rule_abstained"]
        assert len(rows) == 1, rows
        assert "near-miss" in rows[0]["text"]
        assert "far-off" not in rows[0]["text"]
        assert "no-distance" not in rows[0]["text"]

    def test_an_event_note_names_the_round_it_happened_before(self, tmp_path):
        """A row citing only "the flow" lands the reader on a section header,
        which is indistinguishable from the tap doing nothing."""
        path = tmp_path / "session-ev.jsonl"
        path.write_text("\n".join(json.dumps(r) for r in [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            {"ts": "t", "kind": "trace", "step": {"kind": "reasoning", "model_call": 1,
                                                  "text": "first"}},
            {"ts": "t", "kind": "trace", "step": {"kind": "injected",
                                                  "text": "only Polish shops please"}},
            {"ts": "t", "kind": "trace", "step": {"kind": "reasoning", "model_call": 2,
                                                  "text": "second"}},
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ]) + "\n")
        lg = explain_mod.load(path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        steering = [r for r in doc["notes"]["rows"] if r["check"] == "steering"]
        assert steering, doc["notes"]["rows"]
        assert steering[0]["where"] == {
            "section": "flow", "model_call": 2, "step": "s1", "pane": "event",
        }
        assert "before model call 2" in steering[0]["text"]

    def test_an_event_with_no_round_says_so_instead_of_implying_one(self, tmp_path):
        path = tmp_path / "session-loose.jsonl"
        path.write_text("\n".join(json.dumps(r) for r in [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            {"ts": "t", "kind": "trace", "step": {"kind": "injected", "text": "wait"}},
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ]) + "\n")
        lg = explain_mod.load(path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        steering = [r for r in doc["notes"]["rows"] if r["check"] == "steering"]
        assert steering, doc["notes"]["rows"]
        assert "model_call" not in steering[0]["where"]
        assert "at some point in this turn" in steering[0]["text"]

    def test_a_seed_trim_still_earns_a_row(self, tmp_path):
        """It is not an event in the flow, but it is the same fact about the
        same turn — the model did not have what the transcript still shows it
        having. Reading events off the flow alone dropped these, and on a real
        turn it was the sharpest row on the list."""
        path = tmp_path / "session-seedtrim.jsonl"
        path.write_text("\n".join(json.dumps(r) for r in [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            {"ts": "t", "kind": "trace", "step": {
                "kind": "trim", "policy": "eager_stub", "affected": 2,
                "stubbed": [{"at": 3, "tool": "web_search"}]}},
            {"ts": "t", "kind": "trace", "step": {"kind": "reasoning", "model_call": 1,
                                                  "text": "thinking"}},
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ]) + "\n")
        lg = explain_mod.load(path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        stub = [r for r in doc["notes"]["rows"] if r["check"] == "result_stubbed"]
        assert stub, doc["notes"]["rows"]
        # A seed trim is not a step of its own — it shaped what the first model
        # call started from, so it cites that call's context pane.
        assert stub[0]["where"] == {"section": "given", "step": "m1", "pane": "context"}
        assert "before the model was called at all" in stub[0]["text"]
        assert "web_search" in stub[0]["text"]

    def test_a_full_context_is_measured_against_the_RECORDED_window(self, tmp_path):
        """`num_ctx` is an Ollama option carried on every turn whatever the
        backend. Comparing against it called a Gemini turn at 5% of its
        million-token window "nearly full" — a confident wrong claim sitting at
        the top of the evidence, which is the one thing this pass must not do."""
        base = {
            "prompt": "p", "given": {"briefs": [], "rules": {}, "state": "recorded"},
            "thought": {"state": explain_mod.RECORDED, "calls": []},
            "did": {"calls": [], "orphan_gates": [], "verify": []},
            "produced": {"answer": "", "status": "ok", "error": "",
                         "verify": {"stopped": [], "advised": [], "passed": 0}},
            "steering": [], "trim": [],
            "flow": {"grouping": "none", "rounds": [], "unplaced": [], "loose": []},
            "context_cost": {"state": explain_mod.EMPTY, "stamped": True, "calls": [],
                        "peak": None, "unattributed_chars": 0, "roles": [], "failed": []},
        }

        def rows_for(options, tokens):
            doc = json.loads(json.dumps(base))
            doc["given"]["briefs"] = [{"options": options, "written_here": True,
                                       "in_force_since": None, "model_call": 1}]
            doc["thought"]["calls"] = [{"model_call": 1, "text": "", "truncated": 0,
                                        "cap_source": None, "said": "", "said_truncated": 0,
                                        "stop": "stop", "tokens": tokens, "blocks": [],
                                        "malformed": [], "synthesized": False}]
            return [r for r in explain_mod.notes(doc)["rows"] if r["check"] == "context_full"]

        gemini = {"provider": "gemini", "num_ctx": 32768, "window": 1048576}
        assert not rows_for(gemini, [50631, 100]), "a Gemini turn at 5% was called full"
        assert rows_for(gemini, [1_000_000, 100]), "a genuinely full window was not flagged"
        # Ollama: num_ctx IS the window, so an old log is still readable.
        assert rows_for({"provider": "ollama", "num_ctx": 32768}, [31000, 10])
        # Any other backend, with no window recorded: the reader cannot know.
        assert not rows_for({"provider": "gemini", "num_ctx": 32768}, [50631, 100])

    def test_notes_are_a_pure_function_of_the_dossier(self, tmp_path):
        """So the terminal and the panel surface the same list, and neither
        re-reads the log to build it."""
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.run_task("hello")
        doc = self._doc(log, tmp_path)
        again = explain_mod.notes(doc)
        assert again["rows"] == doc["notes"]["rows"]


class TestTheFlow:
    """A turn read in the order it happened (#243 follow-up).

    Sectioned by record kind, a dossier cannot answer "what did it think after
    it got that result" — which is the question people open one to ask. The
    owner put it plainly: "I don't know which information was retrieved after
    which tool."
    """

    def _flow(self, log, tmp_path, ordinal=0):
        lg = explain_mod.load(log.path)
        return explain_mod.dossier(lg.turns[ordinal], lg, tmp_path)

    def test_each_call_sits_under_the_thinking_that_issued_it(self, tmp_path):
        agent, _, log = make_logged_agent(
            [
                model_says(tool_calls=[tool_call("read_docs", command="ls")],
                           thinking="check the docs first"),
                model_says(tool_calls=[tool_call("read_docs", command="grep")],
                           thinking="now the other one"),
                model_says("done", thinking="ready to answer"),
            ],
            tmp_path,
        )
        agent.run_task("go")
        doc = self._flow(log, tmp_path)
        flow = doc["flow"]
        assert flow["grouping"] == explain_mod.GROUPING_RECORDED
        assert flow["unplaced"] == []
        rounds = {r["model_call"]: r for r in flow["rounds"]}
        assert rounds[1]["calls"] == [1]
        assert rounds[2]["calls"] == [2]
        assert rounds[3]["calls"] == []
        thoughts = {t["model_call"]: t["text"] for t in doc["thought"]["calls"]}
        assert thoughts[1] == "check the docs first"
        assert thoughts[3] == "ready to answer"

    def test_rounds_reference_by_id_and_never_copy(self, tmp_path):
        """Tool output is the bulk of the payload and this is fetched to a
        phone; copying it into the rounds would double the response."""
        agent, _, log = make_logged_agent(
            [model_says(tool_calls=[tool_call("read_docs", command="ls")]), model_says("ok")],
            tmp_path,
        )
        agent.run_task("go")
        flow = self._flow(log, tmp_path)["flow"]
        for rnd in flow["rounds"]:
            assert all(isinstance(c, int) for c in rnd["calls"])
            assert rnd["thought"] is None or isinstance(rnd["thought"], int)

    def test_a_log_without_the_stamp_is_labelled_inferred(self, tmp_path):
        """File order is the real chronology within a turn, so attaching a call
        to the preceding reasoning is right for these files — but it is still an
        inference, and a reader must never see inference wearing a record's
        clothes."""
        agent, _, log = make_logged_agent(
            [model_says(tool_calls=[tool_call("read_docs", command="ls")]), model_says("ok")],
            tmp_path,
        )
        agent.run_task("go")
        stripped = tmp_path / "unstamped.jsonl"
        kept = []
        for line in log.path.read_text().splitlines():
            record = json.loads(line)
            step = record.get("step") or {}
            if step.get("kind") == "call":
                step.pop("model_call", None)
                line = json.dumps(record)
            kept.append(line)
        stripped.write_text("\n".join(kept) + "\n")
        lg = explain_mod.load(stripped)
        flow = explain_mod.dossier(lg.turns[0], lg, tmp_path)["flow"]
        assert flow["grouping"] == explain_mod.GROUPING_INFERRED
        assert flow["rounds"][0]["calls"] == [1], "the fallback did not attach it"
        assert "inferred" in explain_mod.explain(stripped, root=tmp_path)

    def test_a_call_with_no_round_to_belong_to_is_not_folded_into_round_one(self, tmp_path):
        """claude-max routes tool calls straight into _call_result without ever
        entering the model loop, so nothing recorded issued them. Filing them
        under round 1 would be a fabricated join."""
        # The claude-max shape for real: tool calls, and no `reasoning` record
        # anywhere to infer an order from.
        path = tmp_path / "session-sdk.jsonl"
        path.write_text("\n".join(json.dumps(r) for r in [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            {"ts": "t", "kind": "trace",
             "step": {"kind": "call", "call": 1, "name": "read_docs", "args": {"command": "ls"}}},
            {"ts": "t", "kind": "trace",
             "step": {"kind": "tool", "call": 1, "name": "read_docs", "ok": True, "secs": 0.1}},
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ]) + "\n")
        lg = explain_mod.load(path)
        flow = explain_mod.dossier(lg.turns[0], lg, tmp_path)["flow"]
        assert flow["grouping"] == explain_mod.GROUPING_NONE
        assert flow["unplaced"] == [1], "the call vanished"
        assert flow["rounds"] == [], "a round was invented for a backend that records none"
        assert "records no model calls" in explain_mod.explain(path, root=tmp_path)

    def test_the_claude_max_path_records_no_model_call_at_all(self, tmp_path):
        """A zero would say "round zero"; absence says "this backend records no
        model calls". They route to different repairs."""
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.run_task("hello")
        agent._call_result("read_docs", lambda: ("out", 0.1), args={"command": "ls"})
        emitted = steps(log.path, "call")
        assert "model_call" not in emitted[-1], emitted[-1]

    def test_a_mid_task_stub_shows_up_where_it_happened(self, tmp_path):
        """The sharpest between-round event: a result the model had already read
        was replaced with a stub before the next call. Sectioned by kind, that
        fact sat nowhere near the thinking it explains."""
        agent, _, log = make_logged_agent(
            [model_says(tool_calls=[tool_call("read_docs", command="ls")]), model_says("ok")],
            tmp_path,
        )
        agent.run_task("go")
        rows = log.path.read_text().splitlines()
        # A mid-task trim, written where the agent writes one: before a call.
        for index, line in enumerate(rows):
            if (json.loads(line).get("step") or {}).get("model_call") == 2:
                rows.insert(index, json.dumps({
                    "ts": "t", "kind": "trace",
                    "step": {"kind": "trim", "policy": "mid_task_budget", "affected": 1,
                             "stubbed": [{"at": 3, "tool": "read_docs"}]},
                }))
                break
        path = tmp_path / "trimmed.jsonl"
        path.write_text("\n".join(rows) + "\n")
        lg = explain_mod.load(path)
        flow = explain_mod.dossier(lg.turns[0], lg, tmp_path)["flow"]
        events = [e for r in flow["rounds"] for e in r["before"]]
        loose = flow["loose"]
        assert events or loose, "the trim disappeared from the flow"
        out = explain_mod.explain(path, root=tmp_path)
        assert "were stubbed for the model" in out

    def test_a_seed_time_trim_stays_out_of_the_flow(self, tmp_path):
        """It happened before the first model call, so it shaped what the turn
        STARTED from. Putting it in a round asserts a causality that is false."""
        path = tmp_path / "session-seed.jsonl"
        path.write_text("\n".join(json.dumps(r) for r in [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            {"ts": "t", "kind": "trace", "step": {"kind": "trim", "policy": "eager_stub",
                                                  "affected": 2, "bytes_before": 10,
                                                  "bytes_after": 5}},
            {"ts": "t", "kind": "trace", "step": {"kind": "reasoning", "model_call": 1,
                                                  "text": "thinking"}},
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ]) + "\n")
        lg = explain_mod.load(path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        assert doc["given"]["trims"], "the seed trim was dropped"
        assert not [e for r in doc["flow"]["rounds"] for e in r["before"]]
        assert "eager_stub" in explain_mod.explain(path, root=tmp_path)

    def test_an_overflow_trim_is_filed_after_the_failure_it_answers(self, tmp_path):
        """The record the REAL overflow path writes (#388), not a hand-made
        one: the provider refuses the first call for its size, aish trims and
        retries. That trim fired between two calls, so it is a mid-turn event —
        filing it in `given` would put it above the failure it answers and read
        as what the turn started from."""
        from aish.agent import Agent

        log = SessionLog(tmp_path / "session-20260101-000000-000000.jsonl")
        calls = []

        class Overflow(Exception):
            status_code = 400

        def chat(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                raise Overflow("prompt is too long: 234567 tokens > 200000 maximum")
            return model_says("recovered")

        agent = Agent(model="fake", approve=lambda _c: True, client_chat=chat,
                      on_message=log.message, step_log=log.step, state_dir=tmp_path)
        agent.messages.append({"role": "tool", "tool_name": "run_command", "content": "y" * 9000})
        assert agent.run_task("go") == "recovered"

        (trim,) = steps(log.path, "trim")
        assert trim["policy"] == "overflow_oldest_first"
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        assert doc["given"]["trims"] == [], "an overflow trim is not what the turn started from"
        flow = doc["flow"]
        placed = [e for r in flow["rounds"] for e in r["before"]] + flow["loose"]
        assert any(e.get("kind") == "trim" for e in placed), "the trim disappeared from the flow"
        out = explain_mod.explain(log.path, root=tmp_path)
        # The failed attempt is on the page as a call that did not return and
        # was retried; the stubbing is reported as what happened BEFORE the
        # call that recovered, never as the turn's starting state.
        assert "call 1 did not return" in out and "(retry)" in out
        assert "before this call" in out and "were stubbed for the model" in out


class TestTheStepList:
    """The turn as a ledger of steps (#352 slice 1) — what the web step screen
    walks. The same facts as the flow, in the order they happened, with
    references into `thought` / `did` / `messages` and never copies, and every
    inference labelled as one."""

    def _doc(self, log, tmp_path, ordinal=0):
        lg = explain_mod.load(log.path)
        return explain_mod.dossier(lg.turns[ordinal], lg, tmp_path)

    @staticmethod
    def _write(path, records):
        path.write_text("\n".join(json.dumps(r) for r in records) + "\n")

    def test_every_kind_appears_in_the_order_it_happened(self, tmp_path):
        path = tmp_path / "session-kinds.jsonl"
        tr = lambda step: {"ts": "t", "kind": "trace", "step": step}  # noqa: E731
        self._write(path, [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            {"ts": "t", "kind": "message", "role": "user", "content": "go", "model_call": 0},
            tr({"kind": "model_error", "model_call": 1, "class": "rate_limit",
                "action": "retry", "attempt": 1, "attempts": 8, "waited_s": 2.0}),
            tr({"kind": "reasoning", "model_call": 1, "text": "first", "tokens": [10, 2]}),
            tr({"kind": "call", "call": 1, "name": "read_docs", "args": {"topic": "a"},
                "model_call": 1}),
            tr({"kind": "tool", "call": 1, "name": "read_docs", "ok": True, "secs": 0.1,
                "model_call": 1}),
            {"ts": "t", "kind": "message", "role": "tool", "tool_name": "read_docs",
             "content": "the docs", "model_call": 1},
            tr({"kind": "trim", "policy": "mid_task_budget", "affected": 1,
                "stubbed": [{"at": 2, "tool": "read_docs"}]}),
            tr({"kind": "injected", "text": "hurry up"}),
            tr({"kind": "brief", "model_call": 2, "system": [], "tools": {"count": 3},
                "options": {"model": "m", "provider": "ollama"}}),
            tr({"kind": "reasoning", "model_call": 2, "text": "second", "said": "done"}),
            tr({"kind": "call", "call": 2, "name": "run_command", "args": {"command": "ls"},
                "model_call": 2}),
            tr({"kind": "tool", "call": 2, "name": "run_command", "ok": True, "secs": 0.2,
                "output": "a b", "model_call": 2}),
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ])
        lg = explain_mod.load(path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        steps = doc["steps"]
        assert [s["kind"] for s in steps] == [
            "model_error", "model_call", "tool_call", "trim", "steering", "brief_changed",
            "model_call", "tool_call",
        ]
        assert [s["n"] for s in steps] == list(range(1, 9))
        assert [s["id"] for s in steps if s["kind"] == "model_call"] == ["m1", "m2"]
        assert [s["id"] for s in steps if s["kind"] == "tool_call"] == ["c1", "c2"]
        model, tool = steps[1], steps[2]
        assert model["panes"] == ["context", "response"]
        assert tool["panes"] == ["call", "result"]
        assert steps[3]["panes"] == ["event"]
        # The failure that preceded model call 1 hangs off it by id.
        assert model["errors"] == [steps[0]["id"]]
        assert steps[0]["model_call"] == 1
        # The trim and the steering say which call they came before.
        assert steps[3]["before"] == 2 and steps[4]["before"] == 2
        assert steps[5]["before"] == 2
        # The answer rides the LAST model call's response pane, so exactly one
        # model step says it is the last.
        assert [s["is_last"] for s in steps if s["kind"] == "model_call"] == [False, True]
        json.dumps(doc)

    def test_each_step_carries_its_duration(self, tmp_path):
        """A tool step's seconds come from the tool record; a model call's from
        its rendered `thinking` step (matched by order); an event has none."""
        path = tmp_path / "session-dur.jsonl"
        tr = lambda step: {"ts": "t", "kind": "trace", "step": step}  # noqa: E731
        self._write(path, [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            {"ts": "t", "kind": "message", "role": "user", "content": "go", "model_call": 0},
            tr({"kind": "thinking", "secs": 5.4, "tokens": [10, 2]}),
            tr({"kind": "reasoning", "model_call": 1, "text": "t", "tokens": [10, 2]}),
            tr({"kind": "call", "call": 1, "name": "read_docs", "args": {}, "model_call": 1}),
            tr({"kind": "tool", "call": 1, "name": "read_docs", "ok": True, "secs": 1.25,
                "model_call": 1}),
            {"ts": "t", "kind": "message", "role": "tool", "tool_name": "read_docs",
             "content": "x", "model_call": 1},
            tr({"kind": "thinking", "secs": 0.3, "tokens": [12, 1]}),
            tr({"kind": "reasoning", "model_call": 2, "text": "t2", "said": "done"}),
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ])
        lg = explain_mod.load(path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        by = {s["id"]: s for s in doc["steps"]}
        assert by["m1"]["secs"] == 5.4
        assert by["m2"]["secs"] == 0.3
        assert by["c1"]["secs"] == 1.25

    def test_steps_reference_and_never_copy(self, tmp_path):
        """Tool output is the bulk of the payload; a step holds ids."""
        agent, _, log = make_logged_agent(
            [model_says(tool_calls=[tool_call("read_docs", topic="aliases")],
                        thinking="look it up"),
             model_says("done")],
            tmp_path,
        )
        agent.run_task("what are aliases")
        doc = self._doc(log, tmp_path)
        tool = next(s for s in doc["steps"] if s["kind"] == "tool_call")
        model = next(s for s in doc["steps"] if s["kind"] == "model_call")
        for key in ("output", "args", "error", "text", "said"):
            assert key not in tool and key not in model, key
        assert tool["ref"]["call"] == 1
        assert model["ref"]["thought"] == 1
        assert doc["thought"]["calls"][0]["text"] == "look it up"

    def test_a_tool_calls_model_facing_text_is_joined_and_says_how(self, tmp_path, monkeypatch):
        monkeypatch.setattr(agent_module.tools, "read_docs", lambda *a, **k: "the docs")
        agent, _, log = make_logged_agent(
            [model_says(tool_calls=[tool_call("read_docs", topic="aliases")]),
             model_says(tool_calls=[tool_call("run_command", command="echo hi")]),
             model_says("done")],
            tmp_path,
        )
        agent.run_task("go")
        doc = self._doc(log, tmp_path)
        docs, cmd = [s for s in doc["steps"] if s["kind"] == "tool_call"]
        # Every result message names its call (2026-10-05), so the join is
        # EXACT for both — including run_command, whose step output is the
        # recorder's preview and not what the model was handed. The name-and-
        # order inferences are for logs without the stamp (fixtures below).
        results = [m for m in agent.messages if m.get("role") == "tool"]
        for step, sent in ((docs, results[0]), (cmd, results[1])):
            assert step["ref"]["shown_how"] == explain_mod.SHOWN_MESSAGE_CALL
            message = doc["messages"][step["ref"]["shown"]]
            assert message["role"] == "tool" and message["text"] == sent["content"]

    def test_a_join_that_cannot_be_settled_says_not_matched(self, tmp_path):
        """Two calls to the same tool in one round, and messages that do not
        line up: a wrong text presented as what the model saw is the lie this
        reader exists to prevent, so neither is matched."""
        path = tmp_path / "session-join.jsonl"
        tr = lambda step: {"ts": "t", "kind": "trace", "step": step}  # noqa: E731
        self._write(path, [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            tr({"kind": "reasoning", "model_call": 1, "text": "x"}),
            tr({"kind": "call", "call": 1, "name": "a", "args": {}, "model_call": 1}),
            tr({"kind": "call", "call": 2, "name": "a", "args": {}, "model_call": 1}),
            tr({"kind": "tool", "call": 1, "name": "a", "ok": True, "secs": 0}),
            tr({"kind": "tool", "call": 2, "name": "a", "ok": True, "secs": 0}),
            {"ts": "t", "kind": "message", "role": "tool", "tool_name": "a",
             "content": "one", "model_call": 1},
            {"ts": "t", "kind": "message", "role": "tool", "tool_name": "b",
             "content": "two", "model_call": 1},
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ])
        lg = explain_mod.load(path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        hows = [s["ref"]["shown_how"] for s in doc["steps"] if s["kind"] == "tool_call"]
        assert hows == [explain_mod.SHOWN_NONE, explain_mod.SHOWN_NONE]

    def test_placement_is_labelled_when_inferred_or_absent(self, tmp_path):
        agent, _, log = make_logged_agent(
            [model_says(tool_calls=[tool_call("read_docs", topic="a")]), model_says("ok")],
            tmp_path,
        )
        agent.run_task("go")
        recorded = self._doc(log, tmp_path)
        tool = next(s for s in recorded["steps"] if s["kind"] == "tool_call")
        assert tool["placement"] == explain_mod.GROUPING_RECORDED
        assert tool["model_call"] == 1
        # Strip the stamp off the call record: file order still attaches it,
        # and the step says that is an inference.
        kept = []
        for line in log.path.read_text().splitlines():
            record = json.loads(line)
            step = record.get("step") or {}
            if step.get("kind") in ("call", "tool", "tool_start"):
                step.pop("model_call", None)
                line = json.dumps(record)
            kept.append(line)
        stripped = tmp_path / "unstamped.jsonl"
        stripped.write_text("\n".join(kept) + "\n")
        lg = explain_mod.load(stripped)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        tool = next(s for s in doc["steps"] if s["kind"] == "tool_call")
        assert tool["placement"] == explain_mod.GROUPING_INFERRED
        assert tool["model_call"] == 1
        # And the claude-max shape: no reasoning anywhere, so no round at all.
        sdk = tmp_path / "session-sdk.jsonl"
        self._write(sdk, [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            {"ts": "t", "kind": "trace",
             "step": {"kind": "call", "call": 1, "name": "read_docs", "args": {}}},
            {"ts": "t", "kind": "trace",
             "step": {"kind": "tool", "call": 1, "name": "read_docs", "ok": True, "secs": 0.1}},
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ])
        lg = explain_mod.load(sdk)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        assert [s["kind"] for s in doc["steps"]] == ["tool_call"]
        assert doc["steps"][0]["placement"] == explain_mod.GROUPING_NONE
        assert doc["steps"][0]["model_call"] is None

    def test_a_log_with_only_fragments_yields_model_steps_labelled_inferred(self, tmp_path):
        """A pre-#240 log kept only the rendered thinking snippet. It is still
        a model call — numbered by order, and the step says the numbering is
        an inference and the text a fragment."""
        path = tmp_path / "session-old.jsonl"
        tr = lambda step: {"ts": "t", "kind": "trace", "step": step}  # noqa: E731
        self._write(path, [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            tr({"kind": "thinking", "secs": 1.0, "gist": "checking the docs"}),
            tr({"kind": "tool", "name": "read_docs", "ok": True, "secs": 0.1}),
            tr({"kind": "thinking", "secs": 1.0, "gist": "answering"}),
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ])
        lg = explain_mod.load(path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        kinds = [s["kind"] for s in doc["steps"]]
        assert kinds == ["model_call", "tool_call", "model_call"]
        first = doc["steps"][0]
        assert first["numbering"] == explain_mod.GROUPING_INFERRED
        assert first["fragment"] == "checking the docs"
        assert first["ref"]["thought"] is None
        # A tool step from before call ids is still a step, placed by nothing.
        assert doc["steps"][1]["placement"] == explain_mod.GROUPING_NONE

    def test_the_context_of_a_call_names_what_was_new_to_it(self, tmp_path):
        agent, _, log = make_logged_agent(
            [model_says(tool_calls=[tool_call("read_docs", topic="a")]), model_says("ok")],
            tmp_path,
        )
        agent.run_task("go")
        doc = self._doc(log, tmp_path)
        m1, m2 = [s for s in doc["steps"] if s["kind"] == "model_call"]
        messages = doc["messages"]
        assert [messages[i]["role"] for i in m1["context"]["new"]] == ["user"]
        assert messages[m1["context"]["new"][0]]["text"] == "go"
        # New to call 2: what call 1 said and the result it got.
        roles = sorted(messages[i]["role"] for i in m2["context"]["new"])
        assert roles == ["assistant", "tool"]
        assert set(m1["context"]["new"]) <= set(m2["context"]["in_front"])
        # This loop writes a `sent` record, so the context is the exact request
        # (below); the reconstructed fields stay beside it as the fallback.
        assert m1["context"]["source"] == explain_mod.CONTEXT_SENT
        assert m1["context"]["unstamped"] == 0

    def test_the_context_is_the_exact_request_where_the_sent_record_has_it(self, tmp_path):
        """#352 slice 2: a model step whose call the `sent` record covers says
        `source: sent` and points at the call, so the web pane shows the bytes
        that LEFT aish instead of a reconstruction — and a log with no such
        record (one written before the writer existed) stays reconstructed,
        with the reconstruction's fields intact in both cases."""
        session = tmp_path / "session-20260101-000000-000000.jsonl"
        agent, _, log = make_logged_agent(
            [model_says(tool_calls=[tool_call("read_docs", topic="a")]), model_says("ok")],
            tmp_path, current_session=lambda: session,
        )
        agent.run_task("go")
        doc = self._doc(log, tmp_path)
        assert [c["model_call"] for c in doc["sent"]["calls"]] == [1, 2]
        for step in (s for s in doc["steps"] if s["kind"] == "model_call"):
            assert step["context"]["source"] == explain_mod.CONTEXT_SENT
            assert step["ref"]["sent"] == step["model_call"]
            assert "new" in step["context"] and "in_front" in step["context"]
        # The same records with every `sent` line dropped: the fallback.
        stripped = tmp_path / "session-20260102-000000-000000.jsonl"
        kept = [
            line for line in log.path.read_text().splitlines()
            if (json.loads(line).get("step") or {}).get("kind") != "sent"
        ]
        stripped.write_text("\n".join(kept) + "\n")
        lg = explain_mod.load(stripped)
        old = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        assert old["sent"]["calls"] == []
        before = [s for s in old["steps"] if s["kind"] == "model_call"]
        after = [s for s in doc["steps"] if s["kind"] == "model_call"]
        for step, exact in zip(before, after, strict=True):
            assert step["context"]["source"] == explain_mod.CONTEXT_RECONSTRUCTED
            assert step["ref"]["sent"] is None
            # The reconstruction is the same list either way — it is not
            # replaced, only labelled.
            assert step["context"]["new"] == exact["context"]["new"]
            assert step["context"]["in_front"] == exact["context"]["in_front"]

    def test_stubbed_results_are_attached_to_the_call_they_preceded(self, tmp_path):
        path = tmp_path / "session-stub.jsonl"
        tr = lambda step: {"ts": "t", "kind": "trace", "step": step}  # noqa: E731
        self._write(path, [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            tr({"kind": "reasoning", "model_call": 1, "text": "x"}),
            tr({"kind": "trim", "policy": "mid_task_budget", "affected": 1,
                "stubbed": [{"at": 3, "tool": "read_docs"}]}),
            tr({"kind": "reasoning", "model_call": 2, "text": "y"}),
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ])
        lg = explain_mod.load(path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        m1, m2 = [s for s in doc["steps"] if s["kind"] == "model_call"]
        assert m1["context"]["stubbed"] == []
        assert m2["context"]["stubbed"] == [{"at": 3, "tool": "read_docs"}]

    def test_a_page_pane_exists_only_where_page_evidence_was_recorded(self, tmp_path):
        path = tmp_path / "session-page.jsonl"
        tr = lambda step: {"ts": "t", "kind": "trace", "step": step}  # noqa: E731
        self._write(path, [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            tr({"kind": "reasoning", "model_call": 1, "text": "x"}),
            tr({"kind": "call", "call": 1, "name": "browse", "args": {}, "model_call": 1}),
            tr({"kind": "tool", "call": 1, "name": "browse", "ok": True, "secs": 1,
                "frame_skipped": "hands", "bytes": 120, "phases": {"act_ms": 3}}),
            tr({"kind": "call", "call": 2, "name": "read_docs", "args": {}, "model_call": 1}),
            tr({"kind": "tool", "call": 2, "name": "read_docs", "ok": True, "secs": 0}),
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ])
        lg = explain_mod.load(path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        browse, docs = [s for s in doc["steps"] if s["kind"] == "tool_call"]
        assert browse["panes"] == ["call", "result", "page"]
        assert docs["panes"] == ["call", "result"]
        assert {"k": "bytes", "v": "120"} in browse["facts"]
        # Recorded verbatim on the call, three states: a key only where written.
        by_call = {c["call"]: c for c in doc["did"]["calls"]}
        assert by_call[1]["phases"] == {"act_ms": 3}
        assert "phases" not in by_call[2]
        assert by_call[2]["bytes"] is None

    def test_notes_cite_the_step_and_the_pane(self, tmp_path):
        """A row is a shortcut INTO the evidence: it lands on the step and the
        pane it was computed from, not on the step's first pane."""
        path = tmp_path / "session-cite.jsonl"
        tr = lambda step: {"ts": "t", "kind": "trace", "step": step}  # noqa: E731
        self._write(path, [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            tr({"kind": "reasoning", "model_call": 1, "text": "x", "stop": "max_tokens"}),
            tr({"kind": "call", "call": 1, "name": "read_url", "args": {}, "model_call": 1,
                "truncated": 40, "cap_source": "constant:CALL_ARG_CHARS"}),
            tr({"kind": "tool", "call": 1, "name": "read_url", "ok": False, "status": "failed",
                "error": "403"}),
            tr({"kind": "injected", "text": "wait"}),
            tr({"kind": "reasoning", "model_call": 2, "text": "y"}),
        ])
        lg = explain_mod.load(path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        cited = {row["check"]: (row["where"]["step"], row["where"]["pane"])
                 for row in doc["notes"]["rows"]}
        assert cited["tool_failed"] == ("c1", "result")
        assert cited["args_truncated"] == ("c1", "call")
        assert cited["stop_unusual"] == ("m1", "response")
        assert cited["steering"] == ("s1", "event")
        # No end recorded: about the turn's end, which is the last call's answer.
        assert cited["task_unfinished"] == ("m2", "response")

    def test_a_retry_that_opened_this_turn_is_its_first_step(self, tmp_path):
        """The `retry` record sits at the END of the attempt it discarded (a
        reader rule, docs/session-log.md), so the rerun reads it off the
        previous turn — and it is the rerun's first step, as the row is the
        rerun's first row."""
        agent, _, log = make_logged_agent(
            [model_says("first try"), model_says("second try")], tmp_path
        )
        agent.run_task("go")
        step = log.supersede_last_turn(by="owner")
        assert step and step["kind"] == "retry"
        agent.run_task("go")
        lg = explain_mod.load(log.path)
        assert len(lg.turns) == 2
        doc = explain_mod.dossier(lg.turns[1], lg, tmp_path)
        first = doc["steps"][0]
        assert first["kind"] == "retry"
        assert first["panes"] == ["event"]
        assert {"k": "attempt", "v": "2"} in first["facts"]
        # The agent writes no `task_end` (the entry points do), so the discarded
        # attempt's ending is genuinely unrecorded here — and the fact says so
        # rather than being given an ending.
        assert {"k": "the attempt before", "v": "unknown"} in first["facts"]
        # …and the discarded attempt does not claim it.
        assert "retry" not in [s["kind"] for s in
                               explain_mod.dossier(lg.turns[0], lg, tmp_path)["steps"]]


class TestTheKnowledgeStep:
    """Pre-flight recall is a step of the ledger (#386): the "Recalled
    knowledge" row has somewhere to land. The step carries what was recalled
    with the per-item retrieval diagnostics (#183) and the text it was injected
    as — read off the turn's own brief by the digest the record stamped (#396),
    by position on a log older than the stamp (#239), and refused in words
    wherever the brief cannot answer."""

    @pytest.fixture(autouse=True)
    def _opt_in(self, project_scope):
        """Corpus lives in the project's .aish — explicit opt-in (#178 P0-1)."""

    @staticmethod
    def _write_skill(cwd, name, body):
        skills_dir = cwd / ".aish" / "skills"
        skills_dir.mkdir(parents=True, exist_ok=True)
        (skills_dir / f"{name}.md").write_text(
            f"---\nname: {name}\ndescription: Use when zzfrobbing\n---\n{body}"
        )

    @staticmethod
    def _write(path, records):
        path.write_text("\n".join(json.dumps(r) for r in records) + "\n")

    def test_the_real_loop_lands_the_step_with_the_text_it_sent(self, tmp_path):
        """Driven through the real seed path, not a hand-shaped log: the
        `knowledge` step, the brief and the evidence bytes are all the agent's
        own, and the text on the step is byte-identical to the reminder the
        model was handed."""
        self._write_skill(tmp_path, "zzfrob", "Pull the zzfrob lever twice.")
        agent, chat, log = make_logged_agent([model_says("done")], tmp_path, cwd=str(tmp_path))
        # Bracketed as the web server brackets it: the seed-time records land
        # inside the turn they describe (docs/diagnostics.md, turn bracketing).
        log.task_start("please zzfrob the thing")
        agent.run_task("please zzfrob the thing")
        log.task_end()
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        (step,) = [s for s in doc["steps"] if s["kind"] == "knowledge"]
        assert step["id"] == "k1" and step["panes"] == ["event"]
        assert step["title"] == "recalled knowledge"
        assert step["n"] < next(s["n"] for s in doc["steps"] if s["kind"] == "model_call")
        assert step["before"] == 1
        assert [it["label"] for it in step["items"]] == ["zzfrob"]
        assert step["items"][0]["kind"] == "skill"
        assert {"rail", "score"} & set(step["items"][0]) or "sim" in step["items"][0]
        reminder = step["reminder"]
        assert reminder["state"] == explain_mod.RECORDED
        assert reminder["why"] is None
        # Joined by the digest the writer stamped on the record (#396), not by
        # position: the stamp is the digest of the message it built, and the
        # brief's part with that digest is the one shown.
        assert reminder["located"] == explain_mod.REMINDER_BY_DIGEST
        (record,) = steps(log.path, "knowledge")
        assert record["reminder"] == reminder["stamp"] == reminder["digest"]
        # The role on the wire, as the brief declared it: the fake backend is
        # the ollama shape, where a system message IS a system message.
        assert reminder["system_role"] == "all_system"
        # The bytes the model was sent, whole — the system message at that
        # position of the request the fake backend received.
        sent = chat.calls[0]["messages"][reminder["at"]]
        assert sent["role"] == "system"
        assert reminder["text"] == sent["content"]
        assert record["reminder"] == evidence.digest_of(sent["content"])
        assert "Pull the zzfrob lever twice." in reminder["text"]
        assert reminder["chars"] == len(sent["content"])
        assert {"k": "recalled", "v": "1 (1 skill)"} in step["facts"]
        assert any(f["k"] == "injected text" and f["v"].startswith("recorded")
                   for f in step["facts"])
        assert json.loads(json.dumps(doc))["steps"]  # crosses the wire whole

    def test_a_log_older_than_the_brief_says_not_recorded(self, tmp_path):
        """The `knowledge` record predates the brief (#183 vs #239). Nothing may
        be rebuilt from the item labels: the pane says the text is not on
        record."""
        path = tmp_path / "session-old.jsonl"
        tr = lambda step: {"ts": "t", "kind": "trace", "step": step}  # noqa: E731
        self._write(path, [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            tr({"kind": "knowledge", "mode": "lexical",
                "items": [{"label": "a-memory", "kind": "memory", "score": 3}]}),
            {"ts": "t", "kind": "message", "role": "user", "content": "go", "model_call": 0},
            tr({"kind": "reasoning", "model_call": 1, "text": "first", "tokens": [10, 2]}),
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ])
        lg = explain_mod.load(path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        assert [s["kind"] for s in doc["steps"]] == ["knowledge", "model_call"]
        step = doc["steps"][0]
        assert step["reminder"]["state"] == explain_mod.MISSING
        assert step["reminder"]["why"] == explain_mod.REMINDER_NO_BRIEF
        assert step["reminder"]["text"] is None and step["reminder"]["located"] is None
        assert {"k": "injected text", "v": "not recorded"} in step["facts"]
        assert {"k": "recalled", "v": "1 (1 memory)"} in step["facts"]

    def test_a_brief_that_kept_no_system_text_is_not_recorded_never_on_record(self, tmp_path):
        """The #239 stratum before the system half joined the brief: a `brief`
        with no `system` field at all. `_given` reports its system state as
        not_recorded, and this step must agree — folding it into `not_located`
        would print "on record" about a log with nothing on record."""
        path = tmp_path / "session-239.jsonl"
        tr = lambda step: {"ts": "t", "kind": "trace", "step": step}  # noqa: E731
        self._write(path, [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            tr({"kind": "knowledge", "mode": "semantic",
                "items": [{"label": "s", "kind": "skill", "sim": 0.5, "rail": 1}]}),
            {"ts": "t", "kind": "message", "role": "user", "content": "go", "model_call": 0},
            tr({"kind": "brief", "model_call": 1, "tools": {"count": 0},
                "options": {"model": "m", "provider": "gemini", "system_role": "first_only"}}),
            tr({"kind": "reasoning", "model_call": 1, "text": "first", "tokens": [10, 2]}),
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ])
        lg = explain_mod.load(path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        assert doc["given"]["briefs"][0]["system"]["state"] == explain_mod.MISSING
        step = doc["steps"][0]
        assert step["kind"] == "knowledge"
        assert step["reminder"]["state"] == explain_mod.MISSING
        assert step["reminder"]["why"] == explain_mod.REMINDER_SYSTEM_NOT_KEPT
        assert step["reminder"]["text"] is None and step["reminder"]["candidates"] == 0
        assert step["reminder"]["system_role"] == "first_only"
        assert {"k": "injected text", "v": "not recorded"} in step["facts"]

    def test_the_role_on_the_wire_rides_on_the_step(self, tmp_path):
        """A `first_only` provider sends the reminder as a USER message (#74);
        the brief records that, and the step carries it so no renderer can
        call it a system message the model never saw."""
        for provider, role in (("gemini", "first_only"), ("ollama", "all_system")):
            path = tmp_path / f"session-{provider}.jsonl"
            tr = lambda step: {"ts": "t", "kind": "trace", "step": step}  # noqa: E731
            prompt = evidence.put("the standing prompt", tmp_path)
            reminder = evidence.put("<system-reminder>the reminder</system-reminder>", tmp_path)
            self._write(path, [
                {"ts": "t", "kind": "task_start", "prompt": "go"},
                tr({"kind": "knowledge", "mode": "semantic",
                    "items": [{"label": "s", "kind": "skill", "sim": 0.5, "rail": 1}]}),
                {"ts": "t", "kind": "message", "role": "user", "content": "go", "model_call": 0},
                tr({"kind": "brief", "model_call": 1,
                    "system": [{"at": 0, "chars": 19, "digest": prompt},
                               {"at": 1, "chars": 45, "digest": reminder}],
                    "tools": {"count": 0},
                    "options": {"model": "m", "provider": provider, "system_role": role}}),
                tr({"kind": "reasoning", "model_call": 1, "text": "first", "tokens": [10, 2]}),
                {"ts": "t", "kind": "task_end", "status": "ok"},
            ])
            lg = explain_mod.load(path)
            step = explain_mod.dossier(lg.turns[0], lg, tmp_path)["steps"][0]
            assert step["reminder"]["state"] == explain_mod.RECORDED, provider
            assert step["reminder"]["system_role"] == role, provider
            assert step["reminder"]["text"] == "<system-reminder>the reminder</system-reminder>"

    def test_two_briefs_for_the_first_call_are_refused_not_picked(self, tmp_path):
        """The writer emits one brief per model call. Two for call 1 is a log
        this reader does not know; picking the last would be a guess."""
        path = tmp_path / "session-two.jsonl"
        tr = lambda step: {"ts": "t", "kind": "trace", "step": step}  # noqa: E731
        a = evidence.put("prompt", tmp_path)
        b = evidence.put("reminder", tmp_path)
        brief = {"kind": "brief", "model_call": 1,
                 "system": [{"at": 0, "chars": 6, "digest": a}, {"at": 1, "chars": 8, "digest": b}],
                 "tools": {"count": 0}, "options": {"model": "m", "provider": "ollama"}}
        self._write(path, [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            tr({"kind": "knowledge", "mode": "semantic",
                "items": [{"label": "s", "kind": "skill", "sim": 0.5, "rail": 1}]}),
            {"ts": "t", "kind": "message", "role": "user", "content": "go", "model_call": 0},
            tr(dict(brief)), tr(dict(brief)),
            tr({"kind": "reasoning", "model_call": 1, "text": "first", "tokens": [10, 2]}),
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ])
        lg = explain_mod.load(path)
        step = explain_mod.dossier(lg.turns[0], lg, tmp_path)["steps"][0]
        assert step["reminder"]["state"] == explain_mod.KNOWLEDGE_NOT_LOCATED
        assert step["reminder"]["candidates"] == 2
        assert step["reminder"]["text"] is None

    def test_purged_bytes_are_purged_not_missing(self, tmp_path):
        """Three states, never two (docs/diagnostics.md)."""
        self._write_skill(tmp_path, "zzfrob", "Pull the lever.")
        agent, _, log = make_logged_agent([model_says("done")], tmp_path, cwd=str(tmp_path))
        log.task_start("please zzfrob the thing")
        agent.run_task("please zzfrob the thing")
        log.task_end()
        (brief,) = steps(log.path, "brief")
        reminder_part = [p for p in brief["system"] if p["at"] != 0]
        assert len(reminder_part) == 1
        evidence.purge(reminder_part[0]["digest"], tmp_path)
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        (step,) = [s for s in doc["steps"] if s["kind"] == "knowledge"]
        assert step["reminder"]["state"] == explain_mod.PURGED
        assert step["reminder"]["text"] is None
        assert {"k": "injected text", "v": "recorded, then deleted"} in step["facts"]

    def test_a_log_older_than_the_stamp_resolves_by_position_and_says_so(self, tmp_path):
        """A `knowledge` record with no `reminder` stamp (#386's stratum, before
        #396): the positional join still serves it, and the step says that is
        how it was found."""
        path = tmp_path / "session-386.jsonl"
        tr = lambda step: {"ts": "t", "kind": "trace", "step": step}  # noqa: E731
        prompt = evidence.put("the standing prompt", tmp_path)
        reminder = evidence.put("the reminder", tmp_path)
        self._write(path, [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            tr({"kind": "knowledge", "mode": "semantic",
                "items": [{"label": "s", "kind": "skill", "sim": 0.5, "rail": 1}]}),
            {"ts": "t", "kind": "message", "role": "user", "content": "go", "model_call": 0},
            tr({"kind": "brief", "model_call": 1,
                "system": [{"at": 0, "chars": 19, "digest": prompt},
                           {"at": 4, "chars": 12, "digest": reminder}],
                "tools": {"count": 0},
                "options": {"model": "m", "provider": "ollama", "system_role": "all_system"}}),
            tr({"kind": "reasoning", "model_call": 1, "text": "first", "tokens": [10, 2]}),
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ])
        lg = explain_mod.load(path)
        step = explain_mod.dossier(lg.turns[0], lg, tmp_path)["steps"][0]
        assert step["reminder"]["state"] == explain_mod.RECORDED
        assert step["reminder"]["located"] == explain_mod.REMINDER_BY_POSITION
        assert step["reminder"]["stamp"] is None
        assert step["reminder"]["at"] == 4
        assert step["reminder"]["text"] == "the reminder"

    def test_a_stamp_matching_no_part_is_not_on_brief_never_a_positional_guess(self, tmp_path):
        """The record names the message by digest and the brief has no part
        with it. The brief HAS the positional shape — one part beside the
        standing prompt — so falling back to position would find a text; it
        would also be a guess wearing the writer's authority. The reader says
        the two records disagree, shows nothing, and names no cause."""
        path = tmp_path / "session-disagree.jsonl"
        tr = lambda step: {"ts": "t", "kind": "trace", "step": step}  # noqa: E731
        prompt = evidence.put("the standing prompt", tmp_path)
        on_brief = evidence.put("a reminder the brief has", tmp_path)
        stamped = evidence.digest_of("a reminder the record names")
        assert stamped != on_brief
        self._write(path, [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            tr({"kind": "knowledge", "mode": "semantic", "reminder": stamped,
                "items": [{"label": "s", "kind": "skill", "sim": 0.5, "rail": 1}]}),
            {"ts": "t", "kind": "message", "role": "user", "content": "go", "model_call": 0},
            tr({"kind": "brief", "model_call": 1,
                "system": [{"at": 0, "chars": 19, "digest": prompt},
                           {"at": 1, "chars": 24, "digest": on_brief}],
                "tools": {"count": 0},
                "options": {"model": "m", "provider": "ollama", "system_role": "all_system"}}),
            tr({"kind": "reasoning", "model_call": 1, "text": "first", "tokens": [10, 2]}),
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ])
        lg = explain_mod.load(path)
        step = explain_mod.dossier(lg.turns[0], lg, tmp_path)["steps"][0]
        reminder = step["reminder"]
        assert reminder["state"] == explain_mod.KNOWLEDGE_NOT_ON_BRIEF
        assert reminder["located"] is None and reminder["text"] is None
        assert reminder["stamp"] == stamped and reminder["digest"] is None
        assert reminder["candidates"] == 2  # every part was a candidate for the digest
        assert reminder["system_role"] == "all_system"
        (fact,) = [f["v"] for f in step["facts"] if f["k"] == "injected text"]
        assert "no part with that digest" in fact
        assert "not recorded" not in fact and "on record" not in fact

    def test_two_extra_parts_resolve_by_digest_where_position_could_not(self, tmp_path):
        """The case #396 exists for: a writer that keeps a second per-task
        system message beside the reminder. Position has two candidates and
        must refuse (the test below); the stamp picks the one the writer
        named, at whatever position it sits."""
        path = tmp_path / "session-two-parts.jsonl"
        tr = lambda step: {"ts": "t", "kind": "trace", "step": step}  # noqa: E731
        prompt = evidence.put("the standing prompt", tmp_path)
        other = evidence.put("some other per-task system text", tmp_path)
        reminder = evidence.put("the reminder", tmp_path)
        self._write(path, [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            tr({"kind": "knowledge", "mode": "semantic", "reminder": reminder,
                "items": [{"label": "s", "kind": "skill", "sim": 0.5, "rail": 1}]}),
            {"ts": "t", "kind": "message", "role": "user", "content": "go", "model_call": 0},
            tr({"kind": "brief", "model_call": 1,
                "system": [{"at": 0, "chars": 19, "digest": prompt},
                           {"at": 1, "chars": 31, "digest": other},
                           {"at": 2, "chars": 12, "digest": reminder}],
                "tools": {"count": 0},
                "options": {"model": "m", "provider": "ollama", "system_role": "all_system"}}),
            tr({"kind": "reasoning", "model_call": 1, "text": "first", "tokens": [10, 2]}),
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ])
        lg = explain_mod.load(path)
        step = explain_mod.dossier(lg.turns[0], lg, tmp_path)["steps"][0]
        assert step["reminder"]["state"] == explain_mod.RECORDED
        assert step["reminder"]["located"] == explain_mod.REMINDER_BY_DIGEST
        assert step["reminder"]["at"] == 2
        assert step["reminder"]["digest"] == step["reminder"]["stamp"] == reminder
        assert step["reminder"]["text"] == "the reminder"
        assert step["reminder"]["candidates"] == 1

    def test_the_same_digest_at_two_positions_is_refused_not_picked(self, tmp_path):
        """Contract §3.8 rule 1: identical bytes at two positions under a
        stamp is `not_located`, not a pick — the one refusal the digest
        branch owns beyond `not_on_brief`, pinned so a later "simplification"
        to a first-match cannot turn a duplicate into a guess."""
        path = tmp_path / "session-dup.jsonl"
        tr = lambda step: {"ts": "t", "kind": "trace", "step": step}  # noqa: E731
        prompt = evidence.put("the standing prompt", tmp_path)
        reminder = evidence.put("the reminder", tmp_path)
        self._write(path, [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            tr({"kind": "knowledge", "mode": "semantic", "reminder": reminder,
                "items": [{"label": "s", "kind": "skill", "sim": 0.5, "rail": 1}]}),
            {"ts": "t", "kind": "message", "role": "user", "content": "go", "model_call": 0},
            tr({"kind": "brief", "model_call": 1,
                "system": [{"at": 0, "chars": 19, "digest": prompt},
                           {"at": 1, "chars": 12, "digest": reminder},
                           {"at": 2, "chars": 12, "digest": reminder}],
                "tools": {"count": 0},
                "options": {"model": "m", "provider": "ollama", "system_role": "all_system"}}),
            tr({"kind": "reasoning", "model_call": 1, "text": "first", "tokens": [10, 2]}),
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ])
        lg = explain_mod.load(path)
        step = explain_mod.dossier(lg.turns[0], lg, tmp_path)["steps"][0]
        assert step["reminder"]["state"] == explain_mod.KNOWLEDGE_NOT_LOCATED
        assert step["reminder"]["candidates"] == 2
        assert step["reminder"]["text"] is None
        assert step["reminder"]["stamp"] == reminder

    def test_a_brief_of_another_shape_is_refused_not_guessed(self, tmp_path):
        """With no stamp the join is positional — the one system part beside
        the standing prompt — and it is a fact about the writer. A brief with
        two such parts is a writer this reader does not know; it says so
        rather than picking one."""
        path = tmp_path / "session-odd.jsonl"
        tr = lambda step: {"ts": "t", "kind": "trace", "step": step}  # noqa: E731
        a = evidence.put("first extra system text", tmp_path)
        b = evidence.put("second extra system text", tmp_path)
        self._write(path, [
            {"ts": "t", "kind": "task_start", "prompt": "go"},
            tr({"kind": "knowledge", "mode": "semantic",
                "items": [{"label": "s", "kind": "skill", "sim": 0.5, "rail": 1}]}),
            {"ts": "t", "kind": "message", "role": "user", "content": "go", "model_call": 0},
            tr({"kind": "brief", "model_call": 1,
                "system": [{"at": 0, "chars": 1, "digest": a},
                           {"at": 1, "chars": 23, "digest": a},
                           {"at": 2, "chars": 24, "digest": b}],
                "tools": {"count": 0}, "options": {"model": "m", "provider": "ollama"}}),
            tr({"kind": "reasoning", "model_call": 1, "text": "first", "tokens": [10, 2]}),
            {"ts": "t", "kind": "task_end", "status": "ok"},
        ])
        lg = explain_mod.load(path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        step = doc["steps"][0]
        assert step["kind"] == "knowledge"
        assert step["reminder"]["state"] == explain_mod.KNOWLEDGE_NOT_LOCATED
        assert step["reminder"]["candidates"] == 2
        assert step["reminder"]["text"] is None


class TestEveryReaderParsesALogWithNearMisses:
    """#435: `preload.near_misses` is a new key on the `context` record. Every
    reader of a session log is driven over a log the REAL agent wrote with
    near-misses in it — explain (text and dossier), usage, curate's ledger and
    its context scan, the tool and vocabulary counters, the cold replay — and
    the ledger is pinned to count admitted entries only."""

    def _log_with_near_misses(self, tmp_path):
        memory = agent_module.skills.GLOBAL_MEMORY_DIR
        memory.mkdir(parents=True, exist_ok=True)
        for name in ("winner", "runner-up", "family-profile"):
            keywords = "keywords: family\n" if name == "family-profile" else ""
            (memory / f"{name}.md").write_text(
                f"---\nname: {name}\ndescription: about {name}\n{keywords}---\nbody\n"
            )
        table = {"winner": 0.5, "runner-up": 0.3, "family-profile": 0.154}
        semantic = SimpleNamespace(
            scores=lambda query, entries: {id(e): table.get(e.name, 0.0) for e in entries},
            error=None,
        )
        agent, _, log = make_logged_agent(
            [model_says("first"), model_says("second")], tmp_path, semantic=semantic
        )
        for task in ("hotels for my family", "and the second one"):
            log.task_start(task)
            agent.run_task(task)
            log.task_end()
        (context, _) = steps(log.path, "context")
        assert [r["label"] for r in context["preload"]["near_misses"]["items"]] == [
            "runner-up", "family-profile"
        ]
        return log

    def test_explain_shows_them_and_the_dossier_carries_them(self, tmp_path):
        log = self._log_with_near_misses(tmp_path)
        out = explain_mod.explain(log.path, 1, root=tmp_path)
        assert "near misses (within 0.1): runner-up 0.3 < 0.35 plain" in out
        assert "family-profile 0.154 < 0.24 keyword" in out
        lg = explain_mod.load(log.path)
        doc = json.loads(json.dumps(explain_mod.dossier(lg.turns[0], lg, tmp_path)))
        (record,) = doc["given"]["context"]["records"]
        assert record["preload"]["near_misses"]["truncated"] == 0
        assert [it["label"] for it in doc["given"]["knowledge"][0]["items"]] == ["winner"]

    def test_a_preload_older_than_the_key_says_not_recorded(self, tmp_path):
        log = self._log_with_near_misses(tmp_path)
        old = tmp_path / "session-20260101-000000-000001.jsonl"
        lines = []
        for line in log.path.read_text().splitlines():
            record = json.loads(line)
            step = record.get("step") or {}
            if step.get("kind") == "context":
                step["preload"].pop("near_misses")
            lines.append(json.dumps(record))
        old.write_text("\n".join(lines) + "\n")
        out = explain_mod.explain(old, 1, root=tmp_path)
        plain = out.replace(explain_mod.DIM, "").replace(explain_mod.RESET, "")
        assert "near misses: " + explain_mod.NOT_RECORDED in plain

    def test_the_line_says_empty_truncated_and_lexical_plainly(self):
        line = explain_mod._near_miss_line
        assert line({"band": 0.1, "items": [], "truncated": 0}) == (
            "near misses: none within 0.1 of the floor"
        )
        assert line({
            "band": 1, "truncated": 2,
            "items": [{"label": "frob", "kind": "skill", "score": 1, "threshold": 2}],
        }) == "near misses (within 1): frob score 1 < 2 (+2 more)"

    def test_usage_tooluse_vocab_and_replay_read_it(self, tmp_path):
        from aish import tooluse, usage, vocab

        log = self._log_with_near_misses(tmp_path)
        assert usage.scan_session(log.path).path == log.path
        assert any(s.path == log.path for s in usage.scan(tmp_path))
        tooluse.scan(tmp_path)
        vocab.scan(tmp_path)
        events = SessionLog.reconstruct_events(log.path)
        assert events
        assert not [e for e in events if (e.get("step") or {}).get("kind") == "context"]

    def test_curate_ledger_counts_admitted_entries_only(self, tmp_path):
        from datetime import datetime

        from aish import curate

        self._log_with_near_misses(tmp_path)
        now = datetime(2026, 1, 2)
        ledger = curate.scan_ledger(tmp_path, now=now)
        assert ledger.tasks == 2
        assert "winner" in ledger.entries
        assert "runner-up" not in ledger.entries
        assert "family-profile" not in ledger.entries
        curate.scan_context(tmp_path, now=now)


class TestUsageOnTheReasoningRecord:
    """The provider's usage report reaches the log with its units intact (#262).

    Without it, "how many tokens did I spend yesterday" sums three different
    quantities: input INCLUDING cache on OpenAI-shaped providers, EXCLUDING it
    on Anthropic, and excluding KV-cache reuse on Ollama. And the cache split —
    what actually decides whether a 120k-token resend was expensive or nearly
    free — was discarded at the adapter, recoverable only from the provider's
    documentation as it reads today. Evidence that decays.
    """

    def test_the_report_lands_on_the_record_that_already_carries_tokens(self, tmp_path):
        from aish import backends

        detail = backends.usage_detail(
            backends.INPUT_INCLUDES_CACHE, input=129_623, cached=100_000, output=250
        )
        reply = model_says("done")
        reply.usage = detail
        reply.prompt_eval_count, reply.eval_count = 129_623, 250
        agent, _, log = make_logged_agent([reply], tmp_path)
        agent.run_task("hi")
        (record,) = steps(log.path, "reasoning")
        assert record["usage"] == detail
        # The two-int summary stays put beside it — everything downstream sizes
        # context from it, and a scanner needs both to show the residual.
        assert record["tokens"] == [129_623, 250]

    def test_ollama_is_labelled_rather_than_assumed(self, tmp_path):
        """Ollama attaches no report, so the meaning of its two counts has to
        travel with them or a reader supplies the wrong one."""
        from aish import backends

        reply = model_says("done")
        reply.prompt_eval_count, reply.eval_count = 900, 40
        agent, _, log = make_logged_agent([reply], tmp_path)
        agent.run_task("hi")
        (record,) = steps(log.path, "reasoning")
        assert record["usage"]["semantics"] == backends.INPUT_EXCLUDES_KV_REUSE
        assert record["usage"]["input"] == 900

    def test_a_call_that_reported_nothing_records_no_usage(self, tmp_path):
        """Absent, not zeroed: a provider that said nothing and a turn that cost
        nothing are different facts."""
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.run_task("hi")
        (record,) = steps(log.path, "reasoning")
        assert "usage" not in record


class TestTheEvidenceFrameOnTheRecord:
    """#289 slice 1. aish drives pages the owner cannot see, so a frame is the
    only way to check what one said. The record must be complete enough to be
    worth trusting: a reference that RESOLVES, or an honest statement that the
    bytes are gone.

    The frame proves what happened. It prevents nothing, and nothing anywhere
    is permitted or widened on the strength of it.
    """

    def _browsed(self, tmp_path, monkeypatch, outcome):
        agent, _, log = make_logged_agent(
            [
                model_says(tool_calls=[tool_call("browse", url="https://eon.pl/x")]),
                model_says("done"),
            ],
            tmp_path,
        )
        agent._approved_sites.add("eon.pl")
        monkeypatch.setattr(agent_module.web, "browse", lambda *a, **kw: outcome)
        agent.run_task("what does the portal say")
        return log

    def _stored(self, tmp_path):
        path = tmp_path / "media" / "abc123-browse-eon-pl.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\xff\xd8\xff\xe0 a picture of the page")
        return path

    def test_the_tool_step_points_at_the_bytes_and_never_carries_them(
        self, tmp_path, monkeypatch
    ):
        from aish import tools

        picture = self._stored(tmp_path)
        log = self._browsed(
            tmp_path, monkeypatch, tools.ToolOutcome("the page", frame=str(picture))
        )
        (step,) = [s for s in steps(log.path, "tool") if s["name"] == "browse"]
        assert step["frame"] == str(picture)
        # Bulk bytes never enter the log — the record only POINTS at them, and
        # that is what keeps them purgeable on their own schedule. None of the
        # picture's own content is in the file, escaped or not.
        written = log.path.read_text()
        assert "a picture of the page" not in written
        assert "\\ud8" not in written and "\\u00ff" not in written

    def test_explain_points_at_a_frame_that_is_still_there(self, tmp_path, monkeypatch):
        from aish import tools

        picture = self._stored(tmp_path)
        log = self._browsed(
            tmp_path, monkeypatch, tools.ToolOutcome("the page", frame=str(picture))
        )
        out = explain_mod.explain(log.path, root=tmp_path)
        assert str(picture) in out
        assert "purged" not in out.split("browse")[-1]

    def test_a_frame_the_store_evicted_reads_as_gone_not_as_never_taken(
        self, tmp_path, monkeypatch
    ):
        """The media store is a bounded LRU cache, so a record outliving its
        picture is the NORMAL end of a frame's life. It must never read as
        though nothing was captured — those route to different repairs."""
        from aish import tools

        picture = self._stored(tmp_path)
        log = self._browsed(
            tmp_path, monkeypatch, tools.ToolOutcome("the page", frame=str(picture))
        )
        picture.unlink()
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[-1], lg, tmp_path)
        call = next(c for c in doc["did"]["calls"] if c["name"] == "browse")
        assert call["frame"] == str(picture)
        assert call["frame_state"] == explain_mod.PURGED
        assert "purged" in explain_mod.explain(log.path, root=tmp_path)

    def test_a_page_nobody_could_picture_says_which_page_that_was(
        self, tmp_path, monkeypatch
    ):
        from aish import browse as browse_mod
        from aish import tools

        log = self._browsed(
            tmp_path,
            monkeypatch,
            tools.ToolOutcome(
                "a page with a password box",
                frame_skipped=browse_mod.NO_FRAME_PASSWORD,
            ),
        )
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[-1], lg, tmp_path)
        call = next(c for c in doc["did"]["calls"] if c["name"] == "browse")
        assert call["frame"] == ""
        assert call["frame_skipped"] == browse_mod.NO_FRAME_PASSWORD
        assert "frame_state" not in call
        assert browse_mod.NO_FRAME_PASSWORD in explain_mod.explain(log.path, root=tmp_path)

    def test_a_call_that_recorded_nothing_claims_no_capture_was_considered(
        self, tmp_path
    ):
        """A log written before frames existed, and every tool that has no
        page. Absence of the key is the third state, and it must not be
        manufactured into an empty one."""
        agent, _, log = make_logged_agent([model_says("done")], tmp_path)
        agent.run_task("hello")
        lg = explain_mod.load(log.path)
        for call in explain_mod.dossier(lg.turns[-1], lg, tmp_path)["did"]["calls"]:
            assert "frame" not in call
            assert "console" not in call and "signin" not in call

    def test_the_picture_is_captioned_with_what_the_action_did(
        self, tmp_path, monkeypatch
    ):
        """A frame on its own answers "what did this page look like"; the
        question asked of a browse step is "what did this press do". The
        caption is carried, never re-derived here — a reader guessing at a
        navigation would be a second answer to a question with one."""
        from aish import tools

        picture = self._stored(tmp_path)
        log = self._browsed(
            tmp_path, monkeypatch,
            tools.ToolOutcome(
                "the page",
                frame=str(picture),
                frame_url="https://eon.pl/mojeon/faktury",
                frame_from="https://eon.pl/mojeon",
            ),
        )
        out = explain_mod.explain(log.path, root=tmp_path)
        assert "taken at https://eon.pl/mojeon/faktury" in out
        assert "aish was on https://eon.pl/mojeon before this" in out

    def test_a_frame_from_an_older_log_grows_no_caption(self, tmp_path, monkeypatch):
        """No key, no sentence. Inventing "unknown" would be this reader
        claiming the writer tried and failed to record an address."""
        from aish import tools

        picture = self._stored(tmp_path)
        log = self._browsed(
            tmp_path, monkeypatch, tools.ToolOutcome("the page", frame=str(picture))
        )
        out = explain_mod.explain(log.path, root=tmp_path)
        assert "taken at" not in out and "the address did not change" not in out


class TestTheConsoleAndTheSignInOnTheRecord:
    """Reading back the two things a whole day of eon.pl diagnosis did not
    have: what the page said, and what the sign-in attempt's own page looked
    like. `aish explain` assembles from recorded evidence only — it may never
    re-derive either from source."""

    # Borrowed rather than subclassed: inheriting the class above would re-run
    # every one of its tests for nothing.
    _browsed = TestTheEvidenceFrameOnTheRecord._browsed
    _stored = TestTheEvidenceFrameOnTheRecord._stored

    def test_the_pages_console_is_read_back_as_the_pages_words(
        self, tmp_path, monkeypatch
    ):
        from aish import tools

        log = self._browsed(
            tmp_path, monkeypatch,
            tools.ToolOutcome(
                "the page",
                console=["uncaught: ReferenceError: grecaptcha is not defined"],
            ),
        )
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[-1], lg, tmp_path)
        call = next(c for c in doc["did"]["calls"] if c["name"] == "browse")
        assert call["console"] == [
            "uncaught: ReferenceError: grecaptcha is not defined"
        ]
        out = explain_mod.explain(log.path, root=tmp_path)
        assert "grecaptcha is not defined" in out
        # A dossier is read by a person and can be pasted to a model, so the
        # same discipline applies here as in the tool result: these are the
        # page's words and must never read as aish's account of itself.
        assert "the page's words" in out

    def test_the_sign_in_attempt_is_read_back_as_a_different_page(
        self, tmp_path, monkeypatch
    ):
        from aish import tools

        picture = self._stored(tmp_path)
        log = self._browsed(
            tmp_path, monkeypatch,
            tools.ToolOutcome(
                "the signed-out page",
                signin={
                    "host": "eon.pl",
                    "frame": str(picture),
                    "console": ["uncaught: ReferenceError: grecaptcha is not defined"],
                },
            ),
        )
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[-1], lg, tmp_path)
        call = next(c for c in doc["did"]["calls"] if c["name"] == "browse")
        assert call["signin"]["host"] == "eon.pl"
        assert call["signin"]["frame_state"] == explain_mod.RECORDED
        out = explain_mod.explain(log.path, root=tmp_path)
        assert "attempted an automatic sign-in at eon.pl" in out
        assert "picture of the sign-in page" in out
        assert "the sign-in page wrote to its own console" in out

    def test_a_sign_in_picture_the_store_dropped_reads_as_purged(
        self, tmp_path, monkeypatch
    ):
        from aish import tools

        picture = self._stored(tmp_path)
        log = self._browsed(
            tmp_path, monkeypatch,
            tools.ToolOutcome(
                "the signed-out page",
                signin={"host": "eon.pl", "frame": str(picture)},
            ),
        )
        picture.unlink()
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[-1], lg, tmp_path)
        call = next(c for c in doc["did"]["calls"] if c["name"] == "browse")
        assert call["signin"]["frame_state"] == explain_mod.PURGED
        assert "purged" in explain_mod.explain(log.path, root=tmp_path)

    def test_what_covered_a_control_is_read_back_as_aishs_own_observation(
        self, tmp_path, monkeypatch
    ):
        """#321. A press that never landed writes nothing to a console, because
        nothing ran — so the driver is the only witness, and if that witness is
        heard only by the acting model it is one restart from being lost."""
        from aish import tools

        log = self._browsed(
            tmp_path, monkeypatch,
            tools.ToolOutcome(
                "the page",
                covered={"by": "clb clb-container", "dismissed": False},
            ),
        )
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[-1], lg, tmp_path)
        call = next(c for c in doc["did"]["calls"] if c["name"] == "browse")
        assert call["covered"] == {"by": "clb clb-container", "dismissed": False}
        out = explain_mod.explain(log.path, root=tmp_path)
        assert "a click could not land" in out
        assert "'clb clb-container'" in out
        # It is aish's own account of its own hands, so it does NOT arrive
        # under the label a console line does — a press that never landed
        # produces no console line to be labelled.
        assert "wrote to its own console" not in out

    def test_a_dismissed_cover_says_it_was_dismissed(self, tmp_path, monkeypatch):
        from aish import tools

        log = self._browsed(
            tmp_path, monkeypatch,
            tools.ToolOutcome(
                "the page", covered={"by": "cookie-bar", "dismissed": True}
            ),
        )
        out = explain_mod.explain(log.path, root=tmp_path)
        assert "aish dismissed it and clicked again" in out

    def test_a_cover_block_with_no_element_is_no_cover(self, tmp_path, monkeypatch):
        """Absence must never be the evidence. A step that names nothing says
        nothing about coverage — which includes every step written before
        this."""
        from aish import tools

        log = self._browsed(
            tmp_path, monkeypatch,
            tools.ToolOutcome("the page", covered={"by": "", "dismissed": False}),
        )
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[-1], lg, tmp_path)
        call = next(c for c in doc["did"]["calls"] if c["name"] == "browse")
        assert "covered" not in call
        assert "a click could not land" not in explain_mod.explain(
            log.path, root=tmp_path
        )

    def test_the_sign_in_pages_cover_is_read_back_too(self, tmp_path, monkeypatch):
        from aish import tools

        log = self._browsed(
            tmp_path, monkeypatch,
            tools.ToolOutcome(
                "the signed-out page",
                signin={"host": "eon.pl", "covered": "clb clb-container"},
            ),
        )
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[-1], lg, tmp_path)
        call = next(c for c in doc["did"]["calls"] if c["name"] == "browse")
        assert call["signin"]["covered"] == "clb clb-container"
        assert "a click could not land" in explain_mod.explain(log.path, root=tmp_path)

    def test_a_block_with_no_host_is_no_attempt(self, tmp_path, monkeypatch):
        """`host` is what says an attempt happened at all — an empty block must
        read as "no sign-in", never as an attempt with nothing to show."""
        from aish import tools

        log = self._browsed(
            tmp_path, monkeypatch, tools.ToolOutcome("the page", signin={})
        )
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[-1], lg, tmp_path)
        call = next(c for c in doc["did"]["calls"] if c["name"] == "browse")
        assert "signin" not in call

    OBSERVED = {
        "credential_seen_leaving": False, "refusal_status": False,
        "page_said_no": False, "declared_widget": "", "body_to_own_origin": False,
    }

    def _judged(self, tmp_path, monkeypatch, verdict, **observed):
        """A browse whose sign-in was judged, read back through the real
        assembly and the real renderer."""
        from aish import tools

        log = self._browsed(
            tmp_path, monkeypatch,
            tools.ToolOutcome("the signed-out page", signin={
                "host": "eon.pl", "ok": False, "verdict": verdict,
                "observed": {**self.OBSERVED, **observed},
            }),
        )
        return explain_mod.explain(log.path, root=tmp_path)

    def test_each_verdict_is_read_back_in_words_that_name_no_cause(
        self, tmp_path, monkeypatch
    ):
        """#325's second half. The observations were recorded and this reader
        dropped them on the way in, so the one tool built to answer *why did
        that sign-in fail* still could not. The wording is the risk here and
        not the plumbing: a token spoken carelessly is the failure the whole
        record exists to prevent, so each sentence is pinned rather than
        described."""
        out = self._judged(
            tmp_path, monkeypatch, "refused",
            credential_seen_leaving=True, refusal_status=True,
        )
        # The token is drawn BOLD inside a dim block, so the escape sits
        # between the label and the word — asserted as the two fragments a
        # terminal actually shows, the way the purged caption already is.
        assert "verdict recorded:" in out and "refused" in out
        assert "aish read this as the site refusing the saved password" in out

    def test_never_sent_is_read_back_as_a_matcher_that_saw_nothing(
        self, tmp_path, monkeypatch
    ):
        """It is an absence from a matcher with declared blind spots, which is
        why `body_to_own_origin` sits beside it. A line reading *the password
        was never sent* would be the confident-absence claim #295 removed from
        the owner-facing sentence, rebuilt in the reader."""
        out = self._judged(tmp_path, monkeypatch, "never_sent")
        assert "aish did not recognise anything carrying the password leaving" in out
        assert "not proof that nothing was sent" in out
        for claim in ("was never sent", "nothing was sent to", "the page sent nothing"):
            assert claim not in out

    def test_a_contradiction_is_read_back_as_two_observers_disagreeing(
        self, tmp_path, monkeypatch
    ):
        """Not the site failing, and not the password being wrong. One of the
        two observers is wrong, there is no way to tell which, and this reader
        may not resolve what the record deliberately left open."""
        out = self._judged(
            tmp_path, monkeypatch, "contradiction", refusal_status=True
        )
        assert "two observers disagreed about this attempt" in out
        assert "aish did not resolve it" in out
        assert "refusing the saved password" not in out

    def test_unexplained_says_aish_does_not_know_and_names_nothing(
        self, tmp_path, monkeypatch
    ):
        """*I do not know why* is an ordinary, unembarrassed ending. The
        declaration prints beside it as the page fact it is — and a reader that
        let the two touch is `FAILED_CAPTCHA` coming back through the door it
        was thrown out of."""
        out = self._judged(
            tmp_path, monkeypatch, "unexplained",
            credential_seen_leaving=True, declared_widget="reCAPTCHA",
        )
        assert "aish does not know why this attempt did not get in" in out
        assert "the page declares it is protected by reCAPTCHA" in out
        assert "not something aish saw act on this attempt" in out
        for cause in ("because", "refused the sign-in", "which refuses", "blocked"):
            assert cause not in out.split("verdict recorded")[1]

    def test_observations_that_are_all_FALSE_still_print_every_one(
        self, tmp_path, monkeypatch
    ):
        """The collapse this reader exists to refuse. Five things aish looked
        for and did not see is a positive set of observations; printing only
        the true ones would render it identically to an attempt that recorded
        none, and those two route to different repairs."""
        out = self._judged(tmp_path, monkeypatch, "never_sent")
        for line in (
            "aish did not see anything carrying the saved password leave the page",
            "no request carrying the password came back with a refusal status",
            "the page showed no new message after the submit",
            "the page declared no anti-automation widget",
            "aish saw the page send nothing to the site's own addresses",
        ):
            assert line in out
        assert explain_mod.SIGNIN_NO_VERDICT not in out

    def test_no_verdict_on_a_session_that_did_not_come_up_says_BOTH_meanings(
        self, tmp_path, monkeypatch
    ):
        """The third state, and the one that must not be a blank. An absent
        group means the attempt ended before the failure table ran OR the log
        predates the record — the record cannot separate them, so neither may
        this, and it says so instead of picking."""
        from aish import tools

        log = self._browsed(
            tmp_path, monkeypatch,
            tools.ToolOutcome("the page", signin={"host": "eon.pl", "ok": False}),
        )
        out = explain_mod.explain(log.path, root=tmp_path)
        assert explain_mod.SIGNIN_NO_VERDICT in out
        assert "verdict recorded" not in out

    def test_a_session_that_came_up_and_an_older_log_claim_nothing(
        self, tmp_path, monkeypatch
    ):
        """A renewal that worked is not a failure nothing judged, and a log
        written before any of this is not one either. Neither grows a line
        about a verdict — this reader may not say more than the evidence."""
        from aish import tools

        for block in ({"host": "eon.pl", "ok": True}, {"host": "eon.pl"}):
            log = self._browsed(
                tmp_path, monkeypatch,
                tools.ToolOutcome("the page", signin=dict(block)),
            )
            out = explain_mod.explain(log.path, root=tmp_path)
            assert "attempted an automatic sign-in at eon.pl" in out
            assert explain_mod.SIGNIN_NO_VERDICT not in out
            assert "verdict recorded" not in out

    def test_a_token_this_reader_has_no_words_for_is_still_rendered(
        self, tmp_path, monkeypatch
    ):
        """Retiring an entry retires the WRITER, never the reading of it — the
        rule `frame_skipped` already runs under. A fact a reader cannot render
        is a fact it has erased."""
        out = self._judged(tmp_path, monkeypatch, "something_later_on")
        assert "verdict recorded:" in out and "something_later_on" in out
        assert explain_mod.SIGNIN_UNKNOWN_VERDICT in out

    def test_an_observation_this_reader_does_not_know_is_carried_not_dropped(
        self, tmp_path, monkeypatch
    ):
        """The exact bug this change closes, one level down. `_signin_of`
        whitelisted its keys, so `verdict` and `observed` were silently
        dropped for a day after they started being written — and a whitelist
        inside `observed` would swallow the next observation the same way."""
        out = self._judged(tmp_path, monkeypatch, "never_sent", a_later_field=3)
        assert "a_later_field: 3" in out

    def test_a_token_with_no_observations_reads_as_no_judgement(
        self, tmp_path, monkeypatch
    ):
        """Trace contract section 4: an evidence record holds the inputs the
        verdict was a function of, never a rendering of the verdict. The
        writer refuses to write one half; a reader that printed half a
        judgement from a corrupt or hand-edited log would undo that."""
        from aish import tools

        log = self._browsed(
            tmp_path, monkeypatch,
            tools.ToolOutcome("the page", signin={
                "host": "eon.pl", "ok": False, "verdict": "refused",
            }),
        )
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[-1], lg, tmp_path)
        call = next(c for c in doc["did"]["calls"] if c["name"] == "browse")
        assert call["signin"]["verdict"] == "" and call["signin"]["observed"] == {}
        out = explain_mod.explain(log.path, root=tmp_path)
        assert "verdict recorded" not in out
        assert explain_mod.SIGNIN_NO_VERDICT in out

    def test_the_words_live_in_the_ASSEMBLY_and_the_renderer_holds_no_copy(
        self, tmp_path, monkeypatch
    ):
        """The two-renderers problem, settled by a single source rather than by
        careful duplication. The sentence travels in the document, so `render`
        and the panel print the same one — patching the map has to change what
        comes out, or somewhere a renderer is wording a token itself."""
        monkeypatch.setitem(
            explain_mod.SIGNIN_VERDICT_WORDS, "never_sent", "PATCHED WORDING"
        )
        out = self._judged(tmp_path, monkeypatch, "never_sent")
        assert "PATCHED WORDING" in out
        assert "aish did not recognise anything carrying" not in out

    def test_the_reader_words_exactly_the_tokens_the_table_can_return(self):
        """Checked by a TEST rather than by an import, because this reader may
        not import the module that holds the verdict table — it could then
        explain a recorded token by re-running the rule that produced it,
        which is what section 0 forbids outright."""
        from aish import signin

        assert set(explain_mod.SIGNIN_VERDICT_WORDS) == signin.FAILURE_VERDICTS

    def test_the_declaration_is_worded_the_same_here_as_in_the_tool_result(self):
        """One fact, two surfaces, and its evidentiary status attached at both.
        A dossier that dropped the *not something aish saw act* clause would be
        the shortest road back to a page decoration standing in for a cause."""
        from aish import browser

        clause = "not something aish saw act on this attempt"
        assert clause in browser.DECLARED_WIDGET
        assert clause in explain_mod.SIGNIN_WIDGET_SAID

    def test_the_console_is_read_back_even_for_a_clean_step(
        self, tmp_path, monkeypatch
    ):
        """The OPPOSITE rule from the chat timeline, on purpose. The timeline
        is a stream the owner scrolls past, so a clean step's console is
        surfaced nowhere there; a dossier is opened deliberately, about one
        turn, and hiding recorded evidence from it would re-create the eon.pl
        gap — a load-time error on a clean open whose damage only shows on a
        later press is readable ONLY here."""
        from aish import tools

        log = self._browsed(
            tmp_path, monkeypatch,
            tools.ToolOutcome(
                "the page",
                status=tools.STATUS_OK,
                verdict_by=tools.VERDICT_EXIT_CODE,
                console=["error: the site's everyday noise"],
            ),
        )
        out = explain_mod.explain(log.path, root=tmp_path)
        assert "the site's everyday noise" in out
        assert "the page's words" in out

    def test_aishs_own_problem_sentence_is_read_back(
        self, tmp_path, monkeypatch
    ):
        from aish import tools

        log = self._browsed(
            tmp_path, monkeypatch,
            tools.ToolOutcome(
                "the page", problem="could not click 'Zaloguj': it is inert"
            ),
        )
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[-1], lg, tmp_path)
        call = next(c for c in doc["did"]["calls"] if c["name"] == "browse")
        assert call["problem"] == "could not click 'Zaloguj': it is inert"
        out = explain_mod.explain(log.path, root=tmp_path)
        assert "problem: could not click 'Zaloguj': it is inert" in out

    def test_an_empty_delta_is_read_back_as_the_fact_it_is(
        self, tmp_path, monkeypatch
    ):
        from aish import tools

        log = self._browsed(
            tmp_path, monkeypatch,
            tools.ToolOutcome("the page", unchanged=True),
        )
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[-1], lg, tmp_path)
        call = next(c for c in doc["did"]["calls"] if c["name"] == "browse")
        assert call["unchanged"] is True
        assert "nothing on the page changed when aish did this" in (
            explain_mod.explain(log.path, root=tmp_path)
        )

    def test_the_sign_in_outcome_is_read_back_in_three_states(
        self, tmp_path, monkeypatch
    ):
        """True, false and absent are three facts: the session came up, it was
        not seen to, and a log written before the outcome was recorded. The
        dossier may say exactly as much as each one earns and no more."""
        from aish import tools

        for name, block, said, unsaid in (
            ("up", {"host": "eon.pl", "ok": True},
             "the session came up", "not seen to come up"),
            ("down", {"host": "eon.pl", "ok": False},
             "the session was not seen to come up", None),
            ("older", {"host": "eon.pl"},
             "attempted an automatic sign-in at eon.pl", "the session"),
        ):
            root = tmp_path / name
            root.mkdir()
            log = self._browsed(
                root, monkeypatch,
                tools.ToolOutcome("the page", signin=dict(block)),
            )
            out = explain_mod.explain(log.path, root=root)
            assert said in out
            if unsaid:
                assert unsaid not in out


class TestTheContextBreakdownIsCheckedAgainstTheRealLoop:
    """The reader reconstructs what was in front of each model call. That is a
    claim about the agent's own message list, so it is checked against the agent
    itself — driving the real entry point and comparing with what the real chat
    callable was actually handed, rather than against records this test wrote.
    """

    class Recording(FakeChat):
        """Every call's live char total, taken AT CALL TIME. `messages` is the
        agent's own list and keeps mutating, so a snapshot after the fact would
        compare the reader against the end state and pass regardless."""

        def __init__(self, responses):
            super().__init__(responses)
            self.chars: list[int] = []

        def __call__(self, **kwargs):
            self.chars.append(
                sum(len(m.get("content") or "") for m in kwargs.get("messages") or [])
            )
            return super().__call__(**kwargs)

    def test_each_call_accounts_for_exactly_what_the_backend_was_handed(
        self, tmp_path, full_menu
    ):
        from aish.agent import Agent

        log = SessionLog(tmp_path / "session-20260101-000000-000000.jsonl")
        chat = self.Recording([
            model_says(tool_calls=[tool_call("read_docs", topic="aliases")]),
            model_says("done"),
        ])
        agent = Agent(
            model="fake",
            approve=lambda _cmd: True,
            client_chat=chat,
            on_message=log.message,
            step_log=log.step,
            state_dir=tmp_path,
        )
        agent.run_task("what are aliases")

        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)["context_cost"]
        assert doc["stamped"] is True
        menu = [
            p for p in doc["peak"]["parts"] if p["origin"] == "tool menu"
        ][0]
        assert menu["state"] == explain_mod.RECORDED, "the menu blob must be resolvable"
        # The menu travels BESIDE the messages (`tools=`), so it is subtracted
        # before comparing with the char total the backend's `messages` held.
        assert len(doc["calls"]) == len(chat.chars)
        for call, live in zip(doc["calls"], chat.chars, strict=True):
            assert call["accounted_chars"] - menu["chars"] == live


class TestSentRecord:
    """The exact request of every successful model call, captured at the
    backend seam and stored beside its chat (#352, contract §3.12)."""

    def _agent(self, responses, tmp_path, **kwargs):
        session = tmp_path / "session-20260101-000000-000000.jsonl"
        return make_logged_agent(responses, tmp_path, current_session=lambda: session, **kwargs)

    def test_sent_is_registered_renderless(self):
        assert "sent" in RENDERLESS_STEPS

    def test_one_record_per_successful_call_written_before_its_response(self, tmp_path):
        agent, _, log = self._agent(
            [model_says(tool_calls=[tool_call("read_docs", command="ls")]), model_says("done")],
            tmp_path,
        )
        agent.run_task("hello")
        sent = steps(log.path, "sent")
        assert [s["model_call"] for s in sent] == [1, 2]
        assert all(s["turn"] == 1 for s in sent)
        order = []
        for line in log.path.read_text().splitlines():
            record = json.loads(line)
            step = record.get("step") or {}
            if record.get("kind") == "trace" and step.get("kind") in ("sent", "reasoning"):
                order.append((step["kind"], step.get("model_call")))
        assert order == [("sent", 1), ("reasoning", 1), ("sent", 2), ("reasoning", 2)]

    def test_the_complete_response_is_stored_whole_beside_the_request(self, tmp_path):
        """#355: every successful call writes a `received` record whose blob is
        the whole response — content, and (where the provider gives them) the
        raw_blocks that carry new content types verbatim — after its reasoning."""
        from aish import turns
        agent, _, log = self._agent(
            [model_says(tool_calls=[tool_call("read_docs", command="ls")]), model_says("done")],
            tmp_path,
        )
        agent.run_task("hello")
        received = steps(log.path, "received")
        assert [r["model_call"] for r in received] == [1, 2]
        assert "received" in RENDERLESS_STEPS
        # written AFTER the response's reasoning record, in exchange order.
        order = []
        for line in log.path.read_text().splitlines():
            step = (json.loads(line).get("step") or {})
            if step.get("kind") in ("reasoning", "received"):
                order.append((step["kind"], step.get("model_call")))
        assert order == [("reasoning", 1), ("received", 1), ("reasoning", 2), ("received", 2)]
        # the blob resolves in the chat's directory and round-trips to a dict
        # holding what the model produced.
        for record in received:
            blob = turns.get(record["digest"], tmp_path, log.path)
            assert blob is not None
            assert record["chars"] == len(blob)
            body = json.loads(blob)
            assert "content" in body
        # the second call's response is the answer text, complete.
        last = turns.get(received[-1]["digest"], tmp_path, log.path)
        assert "done" in last

    def test_a_streamed_empty_reply_keeps_the_reason_the_provider_gave(self, tmp_path):
        """session-20260923-212625: a zero-token reply whose finish reason the
        streaming path dropped, so nothing could say what the provider said."""
        from aish import turns
        reply = model_says("")
        reply.message.stop = "MALFORMED_FUNCTION_CALL"
        streamed: list[str] = []
        agent, _, log = self._agent(
            [model_says(""), reply], tmp_path, on_token=streamed.append
        )
        result = agent.run_task("hello")
        assert '"MALFORMED_FUNCTION_CALL"' in result
        received = steps(log.path, "received")
        body = json.loads(turns.get(received[-1]["digest"], tmp_path, log.path))
        assert body["stop"] == "MALFORMED_FUNCTION_CALL"

    def test_the_reader_and_step_carry_the_complete_response(self, tmp_path):
        agent, _, log = self._agent([model_says("hi there")], tmp_path)
        agent.run_task("hello")
        loaded = explain_mod.load(log.path)
        turn = explain_mod.find(loaded, None)[0]
        doc = explain_mod.dossier(turn, loaded, tmp_path, request_text=True)
        received = doc["received"]
        assert received["state"] == "recorded"
        call = received["calls"][0]
        assert call["state"] == "recorded"
        assert "hi there" in call["text"]
        # the model step points at it, so the pane can show it.
        model_step = next(s for s in doc["steps"] if s["kind"] == "model_call")
        assert model_step["ref"]["received"] == call["model_call"]

    def test_a_call_that_never_succeeded_records_no_request(self, tmp_path):
        """kwargs are built once and re-sent on every retry; a permanently
        failing call must not record a request the model never received."""
        import pytest

        from aish.agent import Agent, ModelUnavailable

        class Refusing:
            def __call__(self, **kwargs):
                raise RuntimeError("400 Bad Request: invalid_request_error")

        log = SessionLog(tmp_path / "session-20260101-000000-000000.jsonl")
        agent = Agent(
            model="fake", approve=lambda _c: True, client_chat=Refusing(),
            on_message=log.message, step_log=log.step, state_dir=tmp_path,
            current_session=lambda: log.path,
        )
        with pytest.raises(ModelUnavailable):
            agent.run_task("hello")
        assert steps(log.path, "model_error")
        assert steps(log.path, "sent") == []

    def test_the_manifest_reassembles_to_the_bytes_the_backend_was_handed(self, tmp_path):
        """Byte identity on the pass-through (ollama) shape: the blobs in the
        chat's store, put back in the manifest's order under the recorded
        options, serialise to exactly what the chat callable received — and
        hash to the recorded `request` digest."""
        import copy

        from aish import turns
        from aish.agent import _as_sent

        class Snapshotting(FakeChat):
            """`messages` is the agent's own list and keeps mutating after the
            call; what was SENT is what it held at call time."""

            def __call__(self, **kwargs):
                self.calls.append(copy.deepcopy(kwargs))
                response = self.responses.pop(0)
                return iter([response]) if kwargs.get("stream") else response

        log = SessionLog(tmp_path / "session-20260101-000000-000000.jsonl")
        chat = Snapshotting(
            [model_says(tool_calls=[tool_call("read_docs", command="ls")]), model_says("done")]
        )
        from aish.agent import Agent

        agent = Agent(
            model="fake", approve=lambda _cmd: True, client_chat=chat, on_message=log.message,
            step_log=log.step, state_dir=tmp_path, current_session=lambda: log.path,
        )
        agent.run_task("hello")
        for record, kwargs in zip(steps(log.path, "sent"), chat.calls, strict=True):
            assert record["provider"] == "ollama"
            messages = []
            for entry in record["messages"]:
                blob = turns.get(entry["digest"], tmp_path, log.path)
                assert blob is not None, "every message blob resolves in the chat's directory"
                assert entry["chars"] == len(blob)
                messages.append(json.loads(blob))
            tools_blob = turns.get(record["tools"]["digest"], tmp_path, log.path)
            assert tools_blob is not None
            assert record["tools"]["count"] == len(json.loads(tools_blob))
            parts = {**record["options"], "messages": messages, "tools": json.loads(tools_blob)}
            rebuilt = {key: parts[key] for key in record["order"]}
            assert turns.digest_of(_as_sent(rebuilt)) == record["request"]
            assert record["chars"] == len(_as_sent(rebuilt))
            sent = {k: v for k, v in kwargs.items() if k != "stream"}
            sent["messages"] = [
                {k: v for k, v in m.items() if not k.startswith("_")} for m in sent["messages"]
            ]
            assert _as_sent(rebuilt) == _as_sent(sent)
        # And the bytes are in the CHAT's directory, once each. The `received`
        # records (#355) store the response blobs in the same directory, so the
        # expected set is the request blobs AND the response blobs.
        stored = [p for p in turns.chat_dir(tmp_path, log.path).iterdir() if p.is_file()]
        digests = {e["digest"] for s in steps(log.path, "sent") for e in s["messages"]}
        digests |= {s["tools"]["digest"] for s in steps(log.path, "sent")}
        digests |= {s["digest"] for s in steps(log.path, "received") if s.get("digest")}
        assert {p.name for p in stored} == digests

    def test_the_stored_request_keeps_the_key_order_it_was_sent_in(self, tmp_path):
        """#420: key order is part of the prompt wherever a chat template
        renders the request as JSON text (Qwen's renders the tool schemas), so
        a stored-then-loaded request must re-serialise to the adapter's bytes
        EXACTLY — with a tool schema, a message and the options deliberately
        out of sorted order, and `messages` sitting between other keywords."""
        from aish import backends, turns
        from aish.agent import _as_sent

        tool = {
            "type": "function",
            "function": {
                "name": "zeta",
                "parameters": {
                    "type": "object",
                    "required": ["path"],
                    "properties": {"path": {"type": "string", "description": "where"}},
                },
                "description": "a schema whose keys are not in sorted order",
            },
        }
        kwargs = dict(
            model="fake",
            messages=[
                {"role": "system", "content": "base"},
                {"role": "user", "content": "go", "images": []},
            ],
            tools=[tool],
            options={"temperature": 0, "num_ctx": 8},
            think=False,
            stream=True,
        )
        request = backends.passthrough_request("ollama", kwargs)
        reported = _as_sent(request.payload)
        sorted_form = json.dumps(
            request.payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
        assert reported != sorted_form, "the fixture must be out of sorted order to test this"

        agent, _, log = self._agent([model_says("done")], tmp_path)
        agent._model_call = 1
        agent._record_sent(request, kwargs)
        (record,) = steps(log.path, "sent")

        def load(digest):
            blob = turns.get(digest, tmp_path, log.path)
            assert blob is not None
            return blob

        tools_blob = load(record["tools"]["digest"])
        assert tools_blob == _as_sent(request.payload["tools"])  # the blob IS the bytes sent
        parts = {
            **record["options"],
            "messages": [json.loads(load(e["digest"])) for e in record["messages"]],
            "tools": json.loads(tools_blob),
        }
        assert record["order"] == ["model", "messages", "tools", "options", "think"]
        rebuilt = _as_sent({key: parts[key] for key in record["order"]})
        assert rebuilt == reported
        assert turns.digest_of(rebuilt) == record["request"]
        assert record["chars"] == len(reported)

    def test_origin_and_tool_name_point_back_at_the_aish_side(self, tmp_path):
        agent, _, log = self._agent(
            [model_says(tool_calls=[tool_call("read_docs", command="ls")]), model_says("done")],
            tmp_path,
        )
        agent.run_task("hello")
        second = steps(log.path, "sent")[1]
        tool_entries = [e for e in second["messages"] if e["role"] == "tool"]
        assert tool_entries and tool_entries[0]["tool_name"] == "read_docs"
        assert all(e["origin"] == e["at"] for e in second["messages"])  # pass-through is 1:1
        assert "stub" not in tool_entries[0]

    def test_a_trimmed_message_is_marked_as_a_stub_not_re_derived(self, tmp_path, monkeypatch):
        from aish import turns

        monkeypatch.setattr(agent_module.tools, "read_docs", lambda *a, **k: "x" * 5000)
        agent, _, log = self._agent(
            [
                model_says(tool_calls=[tool_call("read_docs", command="ls")]),
                model_says("first"),
                model_says("second"),
            ],
            tmp_path,
            num_ctx=100,  # a tiny budget, so the seed trim of task two must stub
        )
        agent.run_task("one")
        agent.run_task("two")  # the budget trim at seed stubs the earlier result
        stubbed = [m for m in agent.messages if m.get("_stub")]
        assert stubbed and stubbed[0]["role"] == "tool"
        last = steps(log.path, "sent")[-1]
        tool_entries = [e for e in last["messages"] if e["role"] == "tool"]
        assert tool_entries[0]["stub"] is True
        # The stub's bytes are what was sent — not the original result.
        blob = turns.get(tool_entries[0]["digest"], tmp_path, log.path)
        assert blob is not None and "[trimmed" in blob and "x" * 1000 not in blob

    def test_a_stored_secret_is_scrubbed_from_the_blob_and_the_record_says_so(
        self, tmp_path, monkeypatch
    ):
        """The stored request is byte-identical to what was sent EXCEPT where
        a stored secret was scrubbed; the digest is of what is stored."""
        from aish import secrets as secrets_module
        from aish import turns

        token = "awov6ybawmor59a9d7u926vk1yfdsm"
        index = tmp_path / "names.txt"
        index.write_text("PUSHOVER_TOKEN\n", encoding="utf-8")
        monkeypatch.setattr(secrets_module, "names_index", lambda i=index: i)
        monkeypatch.setattr(
            secrets_module, "get", lambda name: token if name == "PUSHOVER_TOKEN" else None
        )
        secrets_module._invalidate()
        try:
            agent, _, log = self._agent([model_says("done")], tmp_path)
            agent.run_task(f"my token is {token}, remember it")
        finally:
            secrets_module._invalidate()
        (record,) = steps(log.path, "sent")
        user = [e for e in record["messages"] if e["role"] == "user"][-1]
        assert user["scrubbed"] == 1
        blob = turns.get(user["digest"], tmp_path, log.path)
        assert blob is not None and token not in blob
        assert "[secret PUSHOVER_TOKEN — redacted by aish]" in blob
        for entry in record["messages"]:
            assert token not in (turns.get(entry["digest"], tmp_path, log.path) or "")

    def test_media_travels_as_path_and_size_never_as_bytes(self, tmp_path):
        from aish import backends

        picture = tmp_path / "cat.png"
        picture.write_bytes(b"\x89PNG" + b"\x00" * 100)
        agent, _, log = self._agent([model_says("done")], tmp_path)
        kwargs = dict(
            model="fake",
            messages=[{"role": "user", "content": "look", "images": [str(picture)]}],
            tools=[],
            options={"num_ctx": 1},
            think=False,
        )
        agent._model_call = 1
        agent._record_sent(backends.passthrough_request("ollama", kwargs), kwargs)
        (record,) = steps(log.path, "sent")
        assert record["messages"][0]["media"] == [{"path": str(picture), "bytes": 104}]
        lg = explain_mod.load(log.path)
        # The turn bracket needs a task; the record alone is enough for the
        # reader's media state to be checked through the assembly.
        assert lg.turns == [] or lg.turns[0].of_kind("sent")

    def test_the_reader_lists_the_request_per_message_with_the_provider_role(self, tmp_path):
        agent, _, log = self._agent(
            [model_says(tool_calls=[tool_call("read_docs", command="ls")]), model_says("done")],
            tmp_path,
        )
        agent.run_task("hello there")
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        assert doc["sent"]["state"] == explain_mod.RECORDED
        assert doc["sent"]["coverage"] == "seam"
        assert [c["model_call"] for c in doc["sent"]["calls"]] == [1, 2]
        first = doc["sent"]["calls"][0]
        assert first["state"] == explain_mod.RECORDED
        assert all(m["state"] == explain_mod.RECORDED for m in first["messages"])
        assert "text" not in first["messages"][0], "bytes ride only on request"
        assert first["tools"]["state"] == explain_mod.RECORDED
        assert first["system"] is None  # ollama carries system as messages
        out = explain_mod.explain(log.path, root=tmp_path)
        assert "request" in out and "resolved" in out
        with_text = explain_mod.explain(log.path, root=tmp_path, show_context=True)
        # The prompt line already says it once; --context quotes the user
        # message as the provider received it, under the request.
        assert with_text.count("hello there") > out.count("hello there")
        assert with_text.count("│") > out.count("│")

    def test_purged_evicted_and_not_recorded_are_told_apart(self, tmp_path):
        from aish import turns

        agent, _, log = self._agent([model_says("done")], tmp_path)
        agent.run_task("hello")
        (record,) = steps(log.path, "sent")
        digest = record["messages"][-1]["digest"]
        turns.unlink({digest}, tmp_path, log.path)
        lg = explain_mod.load(log.path)
        call = explain_mod.dossier(lg.turns[0], lg, tmp_path)["sent"]["calls"][0]
        assert call["messages"][-1]["state"] == explain_mod.PURGED
        assert call["state"] == explain_mod.PURGED
        assert "purged" in explain_mod.explain(log.path, root=tmp_path)

        turns.sweep(tmp_path, budget=0)
        lg = explain_mod.load(log.path)
        sent = explain_mod.dossier(lg.turns[0], lg, tmp_path)["sent"]
        assert sent["evicted_on"]
        assert sent["calls"][0]["state"] == explain_mod.EVICTED
        assert all(m["state"] == explain_mod.EVICTED for m in sent["calls"][0]["messages"])
        assert f"evicted on {sent['evicted_on']}" in explain_mod.explain(log.path, root=tmp_path)

        old = tmp_path / "session-old.jsonl"
        old.write_text(
            json.dumps({"kind": "task_start", "ts": "2026-01-01T00:00:00", "prompt": "hi"})
            + "\n"
            + json.dumps({"kind": "message", "role": "assistant", "content": "hello"})
            + "\n"
        )
        lg = explain_mod.load(old)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        assert doc["sent"]["state"] == explain_mod.MISSING
        assert "log predates #352" in explain_mod.explain(old, root=tmp_path)

    def test_never_stored_and_empty_are_reader_states_too(self, tmp_path):
        """The last two of the six states: a media entry is *never stored*
        whatever its message's blob says, and a turn whose writer existed but
        whose calls all failed is *empty* — not *not recorded*."""
        from aish import turns

        path = tmp_path / "session-20260101-000000-000000.jsonl"
        blob = '{"content":"look","role":"user"}'
        digest = turns.put(blob, tmp_path, path)
        record = {
            "kind": "sent", "turn": 1, "model_call": 1, "provider": "ollama", "model": "m",
            "messages": [{"at": 0, "role": "user", "digest": digest, "chars": len(blob),
                          "origin": 0, "media": [{"path": "/tmp/cat.png", "bytes": 104}]}],
            "options": {}, "request": digest, "chars": len(blob),
        }
        rows = [
            {"kind": "task_start", "ts": "t", "prompt": "look"},
            {"kind": "trace", "step": record},
            {"kind": "message", "role": "assistant", "content": "a cat"},
            {"kind": "task_start", "ts": "t", "prompt": "again"},
            {"kind": "message", "role": "assistant", "content": "no call succeeded"},
        ]
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        lg = explain_mod.load(path)
        first = explain_mod.dossier(lg.turns[0], lg, tmp_path)["sent"]
        (media,) = first["calls"][0]["messages"][0]["media"]
        assert media["state"] == explain_mod.NEVER_STORED
        assert first["calls"][0]["tools"]["state"] == explain_mod.EMPTY
        second = explain_mod.dossier(lg.turns[1], lg, tmp_path)["sent"]
        assert second["state"] == explain_mod.EMPTY, "the writer existed; no call succeeded"
        out = explain_mod.explain(path, root=tmp_path)
        assert "cat.png (104 bytes) never stored" in out
        assert "tools: none sent" in out
        assert "recorded, and there was none" in out

    def test_claude_max_says_once_that_it_records_none_of_it(self, tmp_path):
        path = tmp_path / "session-max.jsonl"
        rows = [
            {"kind": "task_start", "ts": "t", "prompt": "go"},
            {"kind": "trace", "step": {"kind": "sent", "coverage": "sdk",
                                       "provider": "claude-max", "turn": 1}},
            {"kind": "message", "role": "assistant", "content": "done"},
        ]
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        lg = explain_mod.load(path)
        sent = explain_mod.dossier(lg.turns[0], lg, tmp_path)["sent"]
        assert sent["state"] == explain_mod.MISSING
        assert sent["coverage"] == "sdk" and sent["calls"] == []
        assert "drives the SDK's own loop" in explain_mod.explain(path, root=tmp_path)

    def test_context_cost_reads_sent_where_present_and_says_inferred_where_not(self, tmp_path):
        agent, chat, log = self._agent(
            [model_says(tool_calls=[tool_call("read_docs", command="ls")]), model_says("done")],
            tmp_path,
        )
        agent.run_task("hello")
        lg = explain_mod.load(log.path)
        cost = explain_mod.dossier(lg.turns[0], lg, tmp_path)["context_cost"]
        assert cost["basis"] == explain_mod.BASIS_RECORDED
        recorded = {s["model_call"]: s["chars"] for s in steps(log.path, "sent")}
        for call in cost["calls"]:
            assert call["basis"] == explain_mod.BASIS_RECORDED
            assert call["sent_chars"] == recorded[call["model_call"]]
            roles = {p["role"] for p in call["sent_parts"]}
            assert {"system", "user", "tools"} <= roles
        assert "chars sent" in explain_mod.explain(log.path, root=tmp_path)

        # The same log with the `sent` records stripped is a pre-#352 log.
        stripped = tmp_path / "session-stripped.jsonl"
        stripped.write_text(
            "".join(
                line + "\n"
                for line in log.path.read_text().splitlines()
                if (json.loads(line).get("step") or {}).get("kind") != "sent"
            )
        )
        lg = explain_mod.load(stripped)
        cost = explain_mod.dossier(lg.turns[0], lg, tmp_path)["context_cost"]
        assert cost["basis"] == explain_mod.BASIS_INFERRED
        assert all(c["basis"] == explain_mod.BASIS_INFERRED for c in cost["calls"])
        assert "(inferred)" in explain_mod.explain(stripped, root=tmp_path)


class TestTheRepeatNudgeIsExplained:
    """The repeat nudge (#433) leaves a `repeat_nudge` record at every threshold
    it crosses; `aish explain` shows it between the rounds it fell between, on
    the step screen, and as a row worth a look — sent or not."""

    def _run(self, tmp_path, responses):
        agent, _, log = make_logged_agent(responses, tmp_path, cwd=str(tmp_path))
        count = iter(range(1, 1000))
        original = agent._dispatch

        def dispatch(name, args):  # a live source: a different result each time
            if name == "run_command":
                return f"kept {next(count)}/25 offers"
            return original(name, args)

        agent._dispatch = dispatch
        return agent, log

    def test_a_sent_nudge_is_an_event_a_step_and_a_row(self, tmp_path):
        search = model_says(tool_calls=[tool_call("run_command", command="trippy search")])
        agent, log = self._run(tmp_path, [search, search, search, model_says("done")])
        agent.run_task("find hotels")
        (record,) = steps(log.path, "repeat_nudge")
        assert record["sent"] is True
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        (event,) = [e for r in doc["flow"]["rounds"] for e in r["before"]
                    if e["kind"] == "repeat_nudge"]
        assert event["record"]["text"] == record["text"]
        (step,) = [s for s in doc["steps"] if s["kind"] == "repeat_nudge"]
        assert step["panes"] == ["event"] and step["before"] == 4
        assert {"k": "ran 3 times", "v": "trippy search"} in step["facts"]
        assert event["step"] == step["id"], "the flow event links to its step"
        (row,) = [r for r in doc["notes"]["rows"] if r["check"] == "repeat_nudge"]
        assert row["text"] == ("2 of 3 calls repeated an earlier call exactly; aish added a "
                               "line asking for a plan before model call 4")
        out = explain_mod.explain(log.path, root=tmp_path)
        assert "aish told the model:" in out and record["text"] in out

    def test_a_suppressed_one_says_why(self, tmp_path):
        search = model_says(tool_calls=[tool_call("run_command", command="trippy search")])
        plan = model_says(tool_calls=[tool_call(
            "plan", tasks=[{"id": "1", "title": "Tokyo", "state": "doing"}])])
        agent, log = self._run(tmp_path, [plan, search, search, search, model_says("done")])
        agent.run_task("find hotels")
        lg = explain_mod.load(log.path)
        doc = explain_mod.dossier(lg.turns[0], lg, tmp_path)
        (step,) = [s for s in doc["steps"] if s["kind"] == "repeat_nudge"]
        assert {"k": "not sent", "v": "the plan tool was called in this task"} in step["facts"]
        assert "no line was sent: the plan tool was called in this task" in (
            explain_mod.explain(log.path, root=tmp_path))
