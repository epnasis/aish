"""Message actions on the daily brief (the owner, 2026-11-29: *"the `done`
quick reply only works for first click — then disappears … we need a different
mechanism"*).

The brief's `[done]` is no longer a quick reply (a message that runs a model
turn and retires every chip) but a message action: a press goes to the server
as his own act on that item — the tool's own plan, lock and fresh derivation,
no model call, no message — and every client is told the item's new state.
Pins: only a code-presented answer is marked `presented` (live and cold, per
turn), the press works only in a report chat, a caution AS OF THE PRESS is
confirmed first, a refused press changes nothing, and the model is told in
words that carry no outside text. `docs/web-frontend.md` §Message actions."""

from __future__ import annotations

import pytest
from mail_fixtures import DAY
from test_mailitems import pay_item
from test_mailreport import NOW, add_mail, add_verdict
from test_mailreport_chat import done_in, trigger, wait_idle
from test_server import app_env, connected, make_client, model_says, recv_until

from aish import mailitems, mailitemtool, mailreport
from aish import server as server_module
from aish.session import SessionLog

__all__ = ["app_env"]  # the fixture, imported for pytest

WS = "/ws?token=secret"
SOURCE = {"session": "s", "via": "button"}


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    monkeypatch.setattr(mailitemtool, "clock", lambda: NOW)


def cautioned_ref(state) -> str:
    ask = add_mail(state, "c1", frm="club@swim.example", subject="Pay for March",
                   at=NOW - 3 * DAY)
    add_verdict(state, ask, wanted="pay", suspicion="suspicious", recorded_at=NOW - 3 * DAY)
    return ask.digest[:12]


class TestThePress:
    def test_a_press_resolves_and_the_inverse_restores(self, tmp_path):
        ref = pay_item(tmp_path).anchor[:12]
        assert mailitemtool.button_states(tmp_path, [ref]) == {ref: "open"}
        pressed = mailitemtool.press(tmp_path, "resolve", ref, confirmed=False, source=SOURCE)
        assert pressed.ok and pressed.text.startswith("Marked done: ") and not pressed.confirm
        assert mailitemtool.button_states(tmp_path, [ref]) == {ref: "done"}
        (act,) = mailitems.read_acts(tmp_path)
        assert act["verb"] == "resolve" and act["carded"] is False
        assert act["source"] == SOURCE and act["by"] == "owner"
        assert mailitemtool.press(tmp_path, "restore", ref, confirmed=False, source=SOURCE).ok
        assert mailitemtool.button_states(tmp_path, [ref]) == {ref: "open"}

    def test_a_second_press_on_a_resolved_item_changes_nothing_and_says_so(self, tmp_path):
        ref = pay_item(tmp_path).anchor[:12]
        mailitemtool.press(tmp_path, "resolve", ref, confirmed=False, source=SOURCE)
        again = mailitemtool.press(tmp_path, "resolve", ref, confirmed=False, source=SOURCE)
        assert not again.ok and again.text == "Not changed: that item is already resolved."
        assert len(mailitems.read_acts(tmp_path)) == 1

    def test_a_ref_no_item_carries_is_gone_and_a_press_on_it_changes_nothing(self, tmp_path):
        pay_item(tmp_path)
        assert mailitemtool.button_states(tmp_path, ["0" * 12]) == {"0" * 12: "gone"}
        pressed = mailitemtool.press(tmp_path, "resolve", "0" * 12, confirmed=False,
                                     source=SOURCE)
        assert not pressed.ok and pressed.text.startswith("Not changed: no item ")
        assert mailitems.read_acts(tmp_path) == []

    def test_a_caution_as_of_the_press_is_confirmed_first(self, tmp_path):
        """Design review B1: the line he pressed may have been drawn before
        the caution existed, so the press alone resolves nothing."""
        ref = cautioned_ref(tmp_path)
        held = mailitemtool.press(tmp_path, "resolve", ref, confirmed=False, source=SOURCE)
        assert not held.ok and held.confirm.startswith("Mark as done: ")
        assert mailitems.read_acts(tmp_path) == []
        done = mailitemtool.press(tmp_path, "resolve", ref, confirmed=True, source=SOURCE)
        assert done.ok
        (act,) = mailitems.read_acts(tmp_path)
        assert act["carded"] is True  # he was shown code's sentence and confirmed it

    def test_confirmed_means_nothing_on_an_item_with_no_caution(self, tmp_path):
        ref = pay_item(tmp_path).anchor[:12]
        assert mailitemtool.press(tmp_path, "resolve", ref, confirmed=True, source=SOURCE).ok
        assert mailitems.read_acts(tmp_path)[0]["carded"] is False

    def test_a_cautioned_item_is_restored_on_the_press_alone(self, tmp_path):
        ref = cautioned_ref(tmp_path)
        mailitemtool.press(tmp_path, "resolve", ref, confirmed=True, source=SOURCE)
        assert mailitemtool.press(tmp_path, "restore", ref, confirmed=False, source=SOURCE).ok

    def test_a_probable_settlement_is_not_his_done(self, tmp_path):
        """The button is his word: aish's own reading never draws it pressed."""
        from test_mailitems import his_sent

        item = pay_item(tmp_path)
        his_sent(tmp_path, "o1", to="club@swim.example", subject="Re: Pay for March",
                 at=NOW - DAY)
        assert mailitemtool.button_states(tmp_path, [item.anchor[:12]]) == {
            item.anchor[:12]: "open"}


class TestTheBriefCarriesTheAction:
    def test_the_briefs_done_is_a_message_action_and_survives_the_servers_allowlist(self):
        chip = mailreport._done_chip("0123456789ab" + "c" * 52)
        assert chip == " · [done](aish-action://resolve ref 0123456789ab)"
        shown = server_module.presented_report("Head\n- line" + chip)
        assert "[done](aish-action://resolve ref 0123456789ab)" in shown

    @pytest.mark.parametrize("link", [
        "[x](aish-action://restore ref 0123456789ab)",  # only the brief's own verb
        "[x](aish-action://resolve ref 0123456789ab and more)",
        "[x](aish-action://resolve ref 0123)",
        "[x](aish-action://delete everything)",
    ])
    def test_no_other_action_link_survives_it(self, link):
        assert "](aish-action" not in server_module.presented_report("Head\n" + link)

    def test_mail_text_cannot_form_one(self):
        said = mailreport.safe(lambda t: t, "[done](aish-action://resolve ref 0123456789ab)", 200)
        assert "aish-action" not in said and "](" not in said


def report_chat(client, state, **extra) -> tuple[str, str]:
    ref = pay_item(state).anchor[:12]
    brief = ("Sun 29 Nov — 1 new, 0 still open.\n"
             f"- Pay — x · [done](aish-action://resolve ref {ref})")
    r = trigger(client, brief=brief, **extra)
    assert r.status_code == 200, r.text
    wait_idle(client.app.state.server, r.json()["session"])
    return r.json()["session"], ref


def events_until(ws, wanted: str) -> list[dict]:
    seen = []
    for _ in range(200):
        seen.append(ws.receive_json())
        if seen[-1]["type"] == wanted:
            return seen
    raise AssertionError(f"no {wanted} in {[e['type'] for e in seen]}")


class TestThePresentedFlag:
    def test_the_report_turn_is_presented_live_and_cold_and_a_model_turn_is_not(self, app_env):
        client, _ = make_client(app_env, [model_says("A model wrote this.")], token="secret")
        with client:
            name, _ref = report_chat(client, app_env["state_dir"])
            with connected(client, f"{WS}&session={name}") as (ws, _, replay):
                assert done_in(ws, replay)["presented"] is True
                ws.send_json({"type": "task", "text": "what is this?"})
                assert "presented" not in recv_until(ws, "done")
            path = client.app.state.server.state_dir / name
        dones = [e for e in SessionLog.reconstruct_events(path) if e.get("type") == "done"]
        assert [d.get("presented", False) for d in dones] == [True, False]

    def test_an_ordinary_chat_is_never_presented(self, app_env):
        client, _ = make_client(app_env, [model_says("hi")], token="secret")
        with client, connected(client, WS) as (ws, _, _replay):
            ws.send_json({"type": "task", "text": "hello"})
            assert "presented" not in recv_until(ws, "done")


class TestTheButtonOverTheSocket:
    def test_a_press_resolves_with_no_model_call_and_every_client_is_told(self, app_env):
        state = app_env["state_dir"]
        client, chat = make_client(app_env, [], token="secret")
        with client:
            name, ref = report_chat(client, state)
            with connected(client, f"{WS}&session={name}") as (ws, _, _r), \
                    connected(client, WS) as (other, _, _r2):
                ws.send_json({"type": "item_states", "refs": [ref, "zz", 7]})
                assert recv_until(ws, "item_states")["states"] == {ref: "open"}
                ws.send_json({"type": "item_action", "verb": "resolve", "ref": ref})
                assert recv_until(ws, "item_states")["states"] == {ref: "done"}
                result = recv_until(ws, "item_action_result")
                assert result["ok"] and result["text"].startswith("Marked done: ")
                # A second device, on another chat, hears the same fact.
                assert recv_until(other, "item_states")["states"] == {ref: "done"}
                # Undo: the inverse act, the same way.
                ws.send_json({"type": "item_action", "verb": "restore", "ref": ref})
                assert recv_until(ws, "item_states")["states"] == {ref: "open"}
                assert recv_until(ws, "item_action_result")["ok"]
            session = client.app.state.server.sessions[name]
            assert not session.busy
        assert chat.calls == [], "no model ran for a press"
        acts = mailitems.read_acts(state)
        assert [a["verb"] for a in acts] == ["resolve", "restore"]
        assert all(a["source"]["via"] == "button" and a["carded"] is False for a in acts)

    def test_the_model_in_that_chat_is_told_in_words_that_carry_no_mail_text(self, app_env):
        state = app_env["state_dir"]
        client, chat = make_client(app_env, [model_says("ok")], token="secret")
        with client:
            name, ref = report_chat(client, state)
            with connected(client, f"{WS}&session={name}") as (ws, _, _r):
                ws.send_json({"type": "item_action", "verb": "resolve", "ref": ref})
                recv_until(ws, "item_action_result")
                ws.send_json({"type": "task", "text": "what is left?"})
                recv_until(ws, "done")
        note = server_module.ITEM_ACTION_NOTE.format(ref=ref, state="resolved (done)")
        sent = [m["content"] for m in chat.calls[0]["messages"] if m["role"] == "user"]
        assert any(note in message for message in sent)  # merged into the reminder block
        assert "swim.example" not in note and "March" not in note

    def test_a_press_outside_a_report_chat_is_refused_and_changes_nothing(self, app_env):
        state = app_env["state_dir"]
        ref = pay_item(state).anchor[:12]
        client, _ = make_client(app_env, [], token="secret")
        with client, connected(client, WS) as (ws, _, _replay):
            ws.send_json({"type": "item_action", "verb": "resolve", "ref": ref})
            result = recv_until(ws, "item_action_result")
            assert not result["ok"] and result["text"] == server_module.ITEM_ACTION_NOT_HERE
        assert mailitems.read_acts(state) == []

    @pytest.mark.parametrize("message", [
        {"verb": "vouch", "ref": "0123456789ab"},
        {"verb": "resolve", "ref": "0123"},
        {"verb": "resolve", "ref": "ref 0123456789ab; rm"},
        {"verb": "resolve"},
    ])
    def test_only_the_two_verbs_and_a_ref_of_the_buttons_shape(self, app_env, message):
        client, _ = make_client(app_env, [], token="secret")
        with client:
            name, _ref = report_chat(client, app_env["state_dir"])
            with connected(client, f"{WS}&session={name}") as (ws, _, _r):
                ws.send_json({"type": "item_action", **message})
                assert not recv_until(ws, "item_action_result")["ok"]
        assert mailitems.read_acts(app_env["state_dir"]) == []

    def test_a_cautioned_item_asks_him_first_and_resolves_once_confirmed(self, app_env):
        state = app_env["state_dir"]
        ref = cautioned_ref(state)
        client, _ = make_client(app_env, [], token="secret")
        with client:
            name = trigger(client).json()["session"]
            wait_idle(client.app.state.server, name)
            with connected(client, f"{WS}&session={name}") as (ws, _, _r):
                ws.send_json({"type": "item_action", "verb": "resolve", "ref": ref})
                asked = recv_until(ws, "item_action_result")
                assert asked["confirm"].startswith("Mark as done: ") and "ok" not in asked
                assert mailitems.read_acts(state) == []
                # Only the boolean true confirms.
                ws.send_json({"type": "item_action", "verb": "resolve", "ref": ref,
                              "confirmed": "yes"})
                assert "confirm" in recv_until(ws, "item_action_result")
                ws.send_json({"type": "item_action", "verb": "resolve", "ref": ref,
                              "confirmed": True})
                assert recv_until(ws, "item_states")["states"] == {ref: "done"}
                assert recv_until(ws, "item_action_result")["ok"]
        assert mailitems.read_acts(state)[0]["carded"] is True

    def test_a_refused_press_answers_with_what_the_store_says_now(self, app_env):
        state = app_env["state_dir"]
        client, _ = make_client(app_env, [], token="secret")
        with client:
            name, ref = report_chat(client, state)
            mailitemtool.press(state, "resolve", ref, confirmed=False, source=SOURCE)
            with connected(client, f"{WS}&session={name}") as (ws, _, _r):
                ws.send_json({"type": "item_action", "verb": "resolve", "ref": ref})
                events = events_until(ws, "item_action_result")
        assert [e["states"] for e in events if e["type"] == "item_states"] == [{ref: "done"}]
        assert not events[-1]["ok"] and "already resolved" in events[-1]["text"]

    def test_a_press_while_that_chat_is_busy_applies_and_its_note_waits_for_the_turn_to_end(
        self, app_env
    ):
        """Delivery review: the running turn's worker thread owns the
        conversation, so the note must not be appended under it."""
        import asyncio

        state = app_env["state_dir"]
        client, _ = make_client(app_env, [], token="secret")
        with client:
            name, ref = report_chat(client, state)
            server = client.app.state.server
            session = server.sessions[name]
            with connected(client, f"{WS}&session={name}") as (ws, _, _r):
                before = len(session.agent.messages)
                session.busy = True
                try:
                    ws.send_json({"type": "item_action", "verb": "resolve", "ref": ref})
                    assert recv_until(ws, "item_action_result")["ok"]
                    assert len(session.agent.messages) == before
                    assert len(session.item_notes) == 1
                finally:
                    session.busy = False
            asyncio.run(server._finish_turn(session))
            assert session.item_notes == []
            assert ref in session.agent.messages[-1]["content"]
        assert mailitems.read_acts(state)[0]["verb"] == "resolve"
