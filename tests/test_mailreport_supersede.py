"""A report replaces the report chats he never opened (the owner, 2026-11-29:
*"combine the output and remove older inbox review"*).

`mailreport` names the unopened chats (`supersedes`); the SERVER removes each
only when its own facts agree — never looked at, not pinned, nobody viewing,
idle, a log that is the delivery and nothing since — into Recently deleted,
and says in the new chat what it did. `docs/mail-assistant.md` §An unopened
brief."""

from __future__ import annotations

import json
import time

from test_mailreport_chat import REPORT, done_in, trigger, wait_idle
from test_server import app_env, connected, make_client, model_says, recv_until

from aish import server as server_module

__all__ = ["app_env"]  # the fixture, imported for pytest

TRIGGER = "/trigger?token=secret"
WS = "/ws?token=secret"


def deliver(client, day: str, **extra) -> dict:
    r = trigger(client, meta={"kind": "report", "dedup_key": f"mailreport:{day}"}, **extra)
    assert r.status_code == 200, r.text
    wait_idle(client.app.state.server, r.json()["session"])
    return r.json()


def trashed(server) -> list[str]:
    return [entry.name for entry in server_module.list_trash(server.state_dir)]


class TestAReportReplacesTheUnopenedOnes:
    def test_an_unopened_report_chat_goes_to_recently_deleted_and_the_new_one_says_so(
        self, app_env
    ):
        client, chat = make_client(app_env, [], token="secret")
        with client:
            server = client.app.state.server
            old = deliver(client, "2026-10-27")["session"]
            new = deliver(client, "2026-10-28", supersedes=[old])
            assert new["superseded"] == [old]
            assert old not in server.sessions and old in trashed(server)
            assert not (server.state_dir / old).exists()
            with connected(client, f"{WS}&session={new['session']}") as (ws, _, replay):
                shown = done_in(ws, replay)["result"]
            assert server_module.replaced_line(1) in shown
            # Under the headline, which the push quotes.
            assert server_module.replaced_line(1) not in shown.splitlines()[0]
        assert chat.calls == []

    def test_a_report_chat_he_looked_at_stays(self, app_env):
        client, _ = make_client(app_env, [], token="secret")
        with client:
            server = client.app.state.server
            old = deliver(client, "2026-10-27")["session"]
            server.seen.merge({old: time.time()})
            new = deliver(client, "2026-10-28", supersedes=[old])
            assert "superseded" not in new and old not in trashed(server)
            with connected(client, f"{WS}&session={new['session']}") as (ws, _, replay):
                assert "Replaced" not in done_in(ws, replay)["result"]

    def test_a_look_the_seen_ledger_forgot_keeps_it(self, app_env, monkeypatch):
        client, _ = make_client(app_env, [], token="secret")
        with client:
            server = client.app.state.server
            old = deliver(client, "2026-10-27")["session"]
            monkeypatch.setattr(server.seen, "floor", lambda: time.time() + 60)
            assert "superseded" not in deliver(client, "2026-10-28", supersedes=[old])

    def test_a_pinned_one_stays(self, app_env, monkeypatch):
        client, _ = make_client(app_env, [], token="secret")
        with client:
            server = client.app.state.server
            old = deliver(client, "2026-10-27")["session"]
            monkeypatch.setattr(server.pins, "state", lambda name: name == old)
            assert "superseded" not in deliver(client, "2026-10-28", supersedes=[old])

    def test_one_somebody_is_viewing_stays(self, app_env):
        client, _ = make_client(app_env, [], token="secret")
        with client:
            old = deliver(client, "2026-10-27")["session"]
            with connected(client, f"{WS}&session={old}"):
                assert "superseded" not in deliver(client, "2026-10-28", supersedes=[old])

    def test_one_he_typed_in_stays(self, app_env):
        client, _ = make_client(app_env, [model_says("ok")], token="secret")
        with client:
            server = client.app.state.server
            old = deliver(client, "2026-10-27")["session"]
            with connected(client, f"{WS}&session={old}") as (ws, _, _replay):
                ws.send_json({"type": "task", "text": "what is this?"})
                recv_until(ws, "done")
            wait_idle(server, old)
            # Even with no look recorded: a chat somebody used is never removed for him.
            assert "superseded" not in deliver(client, "2026-10-28", supersedes=[old])
            assert (server.state_dir / old).is_file()

    def test_a_chat_that_is_not_a_report_is_never_removed(self, app_env):
        client, _ = make_client(app_env, [model_says("ok")], token="secret")
        with client:
            server = client.app.state.server
            r = client.post(TRIGGER, json={"prompt": "hello", "origin": "schedule", "meta": {}})
            other = r.json()["session"]
            wait_idle(server, other)
            new = deliver(client, "2026-10-28",
                          supersedes=[other, "../outside.jsonl", "session-1.jsonl"])
            assert "superseded" not in new and (server.state_dir / other).is_file()

    def test_only_a_scheduled_report_may_name_chats_to_replace(self, app_env):
        client, _ = make_client(app_env, [], token="secret")
        with client:
            server = client.app.state.server
            old = deliver(client, "2026-10-27")["session"]
            report_meta = {"kind": "report"}
            bodies = [
                {"origin": "schedule", "meta": report_meta, "supersedes": [old]},  # no report
                {"origin": "email", "meta": report_meta, "report": REPORT, "supersedes": [old]},
                {"origin": "schedule", "meta": {}, "report": REPORT, "supersedes": [old]},
                {"origin": "schedule", "meta": report_meta, "report": REPORT, "supersedes": old},
                {"origin": "schedule", "meta": report_meta, "report": REPORT, "supersedes": [1]},
                {"origin": "schedule", "meta": report_meta, "report": REPORT,
                 "supersedes": ["x"] * (server_module.REPORT_SUPERSEDES_MAX + 1)},
            ]
            for body in bodies:
                answer = client.post(TRIGGER, json={"prompt": "p", **body})
                assert answer.status_code == 400, body
            assert (server.state_dir / old).is_file() and old not in trashed(server)

    def test_a_deduped_delivery_removes_nothing(self, app_env):
        client, _ = make_client(app_env, [], token="secret")
        with client:
            server = client.app.state.server
            old = deliver(client, "2026-10-27")["session"]
            first = deliver(client, "2026-10-28")
            again = trigger(client, supersedes=[old]).json()
            assert again["deduped"] and again["session"] == first["session"]
            assert "superseded" not in again and (server.state_dir / old).is_file()

    def test_the_owners_own_delete_still_works_through_the_shared_core(self, app_env):
        client, _ = make_client(app_env, [], token="secret")
        with client:
            server = client.app.state.server
            old = deliver(client, "2026-10-27")["session"]
            with connected(client, WS) as (ws, _, _replay):
                ws.send_json({"type": "delete_session", "name": old})
                recv_until(ws, "session_deleted")
            assert old in trashed(server) and old not in server.sessions


class TestTheLogTest:
    def test_what_counts_as_an_unopened_report_log(self, tmp_path):
        def log(*records) -> bool:
            path = tmp_path / "s.jsonl"
            path.write_text("".join(json.dumps(r) + "\n" for r in records))
            return server_module.unopened_report_log(path)

        origin = {"kind": "origin", "origin": "schedule"}
        note = {"kind": "message", "role": "user", "source": "inbox_report"}
        task = {"kind": "task_start", "prompt": "p"}
        assert log(origin, note, task)
        assert not log(origin, note, task, task)  # something ran in it since
        assert not log(note, task)  # not a scheduled chat
        assert not log({"kind": "origin", "origin": "email"}, note, task)
        assert not log(origin, task)  # holds no report
        (tmp_path / "s.jsonl").write_text("not json\n")
        assert not server_module.unopened_report_log(tmp_path / "s.jsonl")
        assert not server_module.unopened_report_log(tmp_path / "absent.jsonl")
