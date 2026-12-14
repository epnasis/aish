"""A model picked while a turn runs: the running step finishes on the model it
started on, and the switch is taken at the next opening — between steps, or
wherever a call is found not being served (queued, failed, waiting to retry)."""

import threading

import pytest

from aish import ratelimit
from aish.agent import CANCELLED_RESULT, ModelUnavailable, identity_context
from tests.test_agent import Agent, FakeChat, model_says, tool_call
from tests.test_ratelimit import FakeAPIError

_REAL_WAIT = ratelimit.wait


def switch_steps(steps):
    return [s for s in steps if s.get("kind") == "model_switch"]


def agent_on(chat, steps):
    agent = Agent(model="old", approve=lambda _c: True, client_chat=chat, step_log=steps.append)
    agent.provider = "gemini"
    return agent


class QueuesDuringCall:
    """The old model's chat: at the given call, the owner picks the new model
    WHILE that call is being served, and the call then ends as scripted."""

    def __init__(self, outcomes, new_chat, at=1):
        self.outcomes = list(outcomes)
        self.new_chat = new_chat
        self.at = at
        self.calls: list[dict] = []
        self.agent = None
        self.queue = lambda: self.agent.queue_model(self.new_chat, "local", "new")

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        # Copied now: the system message is one dict, rewritten in place.
        self.system_seen = kwargs["messages"][0]["content"]
        if len(self.calls) == self.at:
            self.queue()
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class TestBetweenSteps:
    def test_the_running_step_finishes_and_the_next_one_is_on_the_new_model(self, monkeypatch):
        from aish import agent as agent_module

        monkeypatch.setattr(agent_module.tools, "read_docs", lambda *a, **k: "the docs")
        steps: list[dict] = []
        new = FakeChat([model_says("answered by new")])
        old = QueuesDuringCall([model_says(tool_calls=[tool_call("read_docs", command="ls")])], new)
        agent = old.agent = agent_on(old, steps)
        applied: list[tuple] = []
        agent.on_model_switch = lambda spec: applied.append((spec, len(switch_steps(steps))))

        assert agent.run_task("hi") == "answered by new"

        assert len(old.calls) == 1 and old.calls[0]["model"] == "old"
        # The tool call the old model asked for still ran, and its result is
        # what the new model was handed.
        assert new.calls[0]["model"] == "new"
        assert any(m.get("role") == "tool" for m in new.snapshots[0])
        [switch] = switch_steps(steps)
        assert switch["from_model"] == "gemini:old"
        assert switch["to_model"] == "local:new"
        assert switch["during"] == "step_boundary"
        assert "model_call" not in switch
        # The log is told BEFORE the step is written, so the session's `model`
        # record precedes it.
        assert applied == [("local:new", 0)]
        assert (agent.provider, agent.model, agent.chat) == ("local", "new", new)

    def test_only_the_identity_section_of_the_system_prompt_changes(self):
        steps: list[dict] = []
        new = FakeChat([model_says("ok")])
        old = QueuesDuringCall([model_says(tool_calls=[tool_call("nope")])], new)
        agent = old.agent = agent_on(old, steps)
        agent.run_task("hi")
        before = old.system_seen
        after = new.snapshots[0][0]["content"]
        assert identity_context("old", "gemini") in before
        assert after == before.replace(
            identity_context("old", "gemini"), identity_context("new", "local")
        )
        assert switch_steps(steps)[0]["identity_updated"] is True

    def test_a_pick_during_the_last_step_is_left_for_the_caller(self):
        """The turn ended before another boundary: no step is invented for it,
        and the server takes it once the turn is over."""
        steps: list[dict] = []
        new = FakeChat([])
        old = QueuesDuringCall([model_says("answered by old")], new)
        agent = old.agent = agent_on(old, steps)
        assert agent.run_task("hi") == "answered by old"
        assert switch_steps(steps) == []
        assert agent.model == "old"
        assert agent.take_queued_model() == (new, "local", "new")
        assert agent.take_queued_model() is None

    def test_picking_the_model_already_running_queues_nothing(self):
        steps: list[dict] = []
        chat = FakeChat([model_says(tool_calls=[tool_call("nope")]), model_says("ok")])
        agent = agent_on(chat, steps)
        assert agent.queue_model(chat, "gemini", "old") is False
        assert agent.model_queued() is False
        assert agent.run_task("hi") == "ok"
        assert switch_steps(steps) == []

    def test_picking_the_running_model_withdraws_an_earlier_pick(self):
        agent = agent_on(FakeChat([]), [])
        assert agent.queue_model(FakeChat([]), "local", "new") is True
        assert agent.queue_model(FakeChat([]), "gemini", "old") is False
        assert agent.take_queued_model() is None


class TestACallThatIsNotRunning:
    def test_a_wait_to_retry_ends_the_moment_a_model_is_picked(self, monkeypatch):
        steps: list[dict] = []
        new = FakeChat([model_says("answered by new")])
        calls = {"old": 0}

        def failing(**kwargs):
            calls["old"] += 1
            raise FakeAPIError("busy", status=429)

        agent = agent_on(failing, steps)
        waits: list[float] = []

        def pick_during_wait(delay, stop, note=None, what="", interrupt=None):
            waits.append(delay)
            agent.queue_model(new, "local", "new")
            return interrupt()

        monkeypatch.setattr(ratelimit, "wait", pick_during_wait)
        assert agent.run_task("hi") == "answered by new"

        assert calls["old"] == 1 and len(waits) == 1  # never re-sent to the old model
        errors = [s for s in steps if s.get("kind") == "model_error"]
        assert [e["action"] for e in errors] == ["retry"]
        [switch] = switch_steps(steps)
        assert switch["during"] == "retry_wait"
        # The abandoned call's number; the call that answered has its own.
        assert switch["model_call"] == errors[0]["model_call"]
        assert steps.index(switch) > steps.index(errors[0])

    @pytest.mark.parametrize("status", [429, 400, 503])
    def test_a_call_that_fails_with_a_model_picked_is_not_retried_or_given_up(self, status):
        """Retryable or not: the failed call's next move is the switch, and
        the record says so rather than `retry` or `give_up`."""
        steps: list[dict] = []
        new = FakeChat([model_says("answered by new")])
        old = QueuesDuringCall([FakeAPIError("no", status=status)], new)
        agent = old.agent = agent_on(old, steps)
        assert agent.run_task("hi") == "answered by new"
        assert len(old.calls) == 1
        [error] = [s for s in steps if s.get("kind") == "model_error"]
        assert error["action"] == "switch_model"
        assert error["model"] == "old"
        assert "waited_s" not in error
        assert switch_steps(steps)[0]["during"] == "after_failure"

    def test_a_pick_of_the_running_model_does_not_stand_in_for_a_failure(self):
        """It would change nothing, so it must not cut a wait short, restart
        the attempt count, or write `switch_model` with no switch after it."""
        steps: list[dict] = []
        sends = {"n": 0}

        def failing(**kwargs):
            sends["n"] += 1
            agent.queue_model(failing, "gemini", "old")
            raise FakeAPIError("bad request", status=400)

        agent = agent_on(failing, steps)
        with pytest.raises(ModelUnavailable):
            agent.run_task("hi")
        assert sends["n"] == 1
        assert [s["action"] for s in steps if s.get("kind") == "model_error"] == ["give_up"]
        assert switch_steps(steps) == []

    def test_a_stop_outranks_a_picked_model_after_a_failure_too(self):
        steps: list[dict] = []
        new = FakeChat([])

        def fails_as_he_stops(**kwargs):
            agent.queue_model(new, "local", "new")
            agent.cancel()
            raise FakeAPIError("busy", status=429)

        agent = agent_on(fails_as_he_stops, steps)
        assert agent.run_task("hi") == CANCELLED_RESULT
        assert switch_steps(steps) == []
        assert new.calls == []
        assert agent.take_queued_model() == (new, "local", "new")

    def test_a_failure_with_no_model_picked_still_ends_the_turn(self):
        steps: list[dict] = []

        def failing(**kwargs):
            raise FakeAPIError("bad request", status=400)

        agent = agent_on(failing, steps)
        with pytest.raises(ModelUnavailable):
            agent.run_task("hi")
        assert [s["action"] for s in steps if s.get("kind") == "model_error"] == ["give_up"]

    def test_leaving_the_headroom_queue_for_the_picked_model(self):
        steps: list[dict] = []
        new = FakeChat([model_says("answered by new")])
        old = QueuesDuringCall([ratelimit.Cancelled("stopped while waiting for headroom")], new)
        agent = old.agent = agent_on(old, steps)
        assert agent.run_task("hi") == "answered by new"
        assert switch_steps(steps)[0]["during"] == "headroom_wait"
        assert not [s for s in steps if s.get("kind") == "model_error"]

    def test_a_stop_outranks_a_picked_model(self):
        steps: list[dict] = []
        new = FakeChat([])

        def stopped_in_queue(**kwargs):
            agent.queue_model(new, "local", "new")
            agent.cancel()
            raise ratelimit.Cancelled("stopped")

        agent = agent_on(stopped_in_queue, steps)
        assert agent.run_task("hi") == CANCELLED_RESULT
        assert switch_steps(steps) == []
        assert new.calls == []

    def test_the_headroom_queue_is_told_to_stop_for_a_picked_model(self):
        agent = agent_on(FakeChat([]), [])
        assert agent._stop_or_model_queued() is False
        agent.queue_model(FakeChat([]), "local", "new")
        assert agent._stop_or_model_queued() is True


class TestTheWaitItself:
    def test_an_interrupt_ends_the_wait_without_a_stop(self):
        stop = threading.Event()
        asked = {"n": 0}

        def interrupt():
            asked["n"] += 1
            return asked["n"] >= 2

        assert _REAL_WAIT(30.0, stop, interrupt=interrupt) is True
        assert not stop.is_set()

    def test_no_interrupt_is_the_wait_it_always_was(self):
        assert _REAL_WAIT(0.01, threading.Event()) is False


class TestSwitchingToASmallerWindow:
    """A conversation that fitted a cloud window is sized again for the local
    one BEFORE the first request the local model receives — whichever opening
    the switch was taken at. Counted by the server, not by aish's estimate."""

    MAX_TOKENS = 2_000

    def _run(self, monkeypatch, tmp_path, last_outcome):
        from aish import agent as agent_module
        from aish import token_ratio
        from tests import test_local_token_budget as local

        prefix = local._fixed_prefix_tokens(monkeypatch, tmp_path)
        ctx = prefix + self.MAX_TOKENS + 30_000
        monkeypatch.setenv("AISH_LOCAL_URL", "http://mi.lan:8080/v1")
        monkeypatch.setenv("AISH_LOCAL_CTX", str(ctx))
        monkeypatch.setenv("AISH_LOCAL_MAX_TOKENS", str(self.MAX_TOKENS))
        monkeypatch.setattr(agent_module.tools, "read_docs", local._big_page)
        token_ratio.reset()
        server = local.CountingServer([("done", None)])
        local_chat, _, _ = local.make_chat(local.KEY, client=server)

        def reads(*names):
            return model_says(tool_calls=[tool_call("read_docs", command=n) for n in names])

        steps: list[dict] = []
        # Three steps of ~32k-character pages on the cloud model, then the
        # pick lands during the fourth call.
        old = QueuesDuringCall(
            [reads("a", "b"), reads("c", "d"), reads("e", "f"), last_outcome],
            local_chat, at=4,
        )
        old.queue = lambda: old.agent.queue_model(local_chat, "local", local.REPO)
        agent = old.agent = Agent(
            model="old", approve=lambda _c: True, client_chat=old, cwd=str(tmp_path),
            state_dir=str(tmp_path / "state"), step_log=steps.append,
        )
        agent.provider = "gemini"
        assert agent.run_task("read the docs") == "done"
        return server, steps, ctx

    def _assert_fitted(self, server, steps, ctx, during):
        [switch] = switch_steps(steps)
        assert switch["during"] == during
        prompt, cap = server.counted[0]
        assert prompt + cap <= ctx, (prompt, cap, ctx)
        # Not vacuous: something had to be cut, and it was cut AFTER the switch.
        trims = [s for s in steps if s.get("kind") == "trim" and s.get("affected")]
        assert trims and steps.index(trims[0]) > steps.index(switch)
        assert not [s for s in steps if s.get("policy") == "over_budget"]

    def test_between_steps(self, monkeypatch, tmp_path):
        last = model_says(tool_calls=[tool_call("read_docs", command="g")])
        server, steps, ctx = self._run(monkeypatch, tmp_path, last)
        self._assert_fitted(server, steps, ctx, "step_boundary")

    def test_in_place_of_a_failed_call(self, monkeypatch, tmp_path):
        server, steps, ctx = self._run(monkeypatch, tmp_path, FakeAPIError("busy", status=429))
        self._assert_fitted(server, steps, ctx, "after_failure")
