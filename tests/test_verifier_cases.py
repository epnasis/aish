"""`aish verifier --cases` / `--case <id>` (docs/verifier.md, "Cases").

The logs here are written by the real writers — an `Agent` run through a real
`SessionLog`, bracketed the way aish-web brackets a task — into the suite's
isolated state dir, so the reader is tested against what the runtime records
rather than against a hand-made imitation of it. No model, no network.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from aish import cli, evidence, paths, session, verifier, verifier_cases, verifier_report
from tests.test_agent import make_agent, model_says, tool_call
from tests.test_verifier import (
    DRAFT,
    FLAG,
    PAGE,
    REVISED,
    VerifierChat,
    admit,
    gaps,
)

QUESTION = "How much is the drill?"


def chat_log(name: str = "20261201-100000-000001") -> session.SessionLog:
    state = paths.state_home()
    state.mkdir(parents=True, exist_ok=True)
    return session.SessionLog(state / f"session-{name}.jsonl")


def checked_task(log: session.SessionLog, work: Path, responses, vchat,
                 question: str = QUESTION) -> None:
    """One task as aish-web runs it: `task_start`, the agent logging its
    messages and steps into the chat's log, `task_end`."""
    (work / "page.txt").write_text(PAGE)
    log.task_start(question)
    agent, _chat = make_agent(responses, step_log=log.step, on_message=log.message,
                              cwd=str(work))
    agent.verifier_chat = vchat
    agent.run_task(question)
    log.task_end()


def sent_back_responses():
    return [
        model_says(tool_calls=[tool_call("read_file", path="page.txt")]),
        model_says(DRAFT),
        # The rework: one call, then the revised answer.
        model_says(tool_calls=[tool_call("read_file", path="page.txt")]),
        model_says(REVISED),
    ]


def clean_responses():
    return [
        model_says(tool_calls=[tool_call("read_file", path="page.txt")]),
        model_says(DRAFT),
    ]


def only_case() -> dict:
    (case,) = verifier_cases.scan().cases
    return case


def detail(case_id: str) -> dict:
    found = verifier_cases.detail(verifier_cases.scan(), case_id)
    assert found is not None
    return found


def run_cli(monkeypatch, capsys, *args: str) -> tuple[int, str]:
    monkeypatch.setattr(cli.sys, "argv", ["aish", "verifier", *args])
    code = cli.main()
    return code, capsys.readouterr().out


class TestASentBackCase:
    def test_every_piece_is_read_back_from_what_was_recorded(self, tmp_path, monkeypatch,
                                                             capsys):
        admit()
        log = chat_log()
        checked_task(log, tmp_path, sent_back_responses(), VerifierChat(gaps(FLAG)))
        summary = only_case()
        assert summary["outcome"] == "sent_back"
        assert summary["kept"] == {"unsupported": 1}
        assert summary["rework_model_calls"] == 2 and summary["rework_tool_calls"] == 1
        assert summary["id"].startswith("20261201-100000-000001:")

        case = detail(summary["id"])
        assert case["owner_message"]["text"] == QUESTION
        assert case["owner_message"]["opened_by"] == "owner"
        # The withheld draft, from the evidence store, byte for byte.
        assert case["draft"]["state"] == verifier_cases.RECORDED
        assert case["draft"]["text"] == DRAFT
        assert case["findings"] == [{"claim": FLAG["claim"], "kind": "unsupported",
                                     "still_present": False}]
        assert case["sent_back"] and case["gate_verdicts"] == ["refused"]
        # The ask as aish wrote it into the chat — whole, not the gate's 400 chars.
        assert case["ask"]["from"] == "note"
        assert verifier.ASK_HEAD in case["ask"]["text"]
        assert [(c["name"], c["args"]) for c in case["rework"]["tool_calls"]] == [
            ("read_file", {"path": "page.txt"})]
        assert case["rework"]["tool_calls"][0]["status"] == "ok"
        assert case["delivered"]["state"] == verifier_cases.RECORDED
        assert case["delivered"]["text"] == REVISED
        assert case["next"]["next_message"] is None and case["next"]["rating"] is None

        # What he did next: a 👎 on that answer and a message, verbatim.
        log.rating(case["opening_turn"], "down", "it guessed the other shop")
        log.task_start("And at Leroy Merlin?")
        log.message({"role": "user", "content": "And at Leroy Merlin?"})
        log.task_end()
        after = detail(summary["id"])
        assert after["next"]["rating"]["rating"] == "down"
        assert after["next"]["rating"]["comment"] == "it guessed the other shop"
        assert after["next"]["next_message"]["text"] == "And at Leroy Merlin?"
        assert after["next"]["next_message"]["after_retry"] is False

        code, out = run_cli(monkeypatch, capsys, "--case", summary["id"])
        assert code == 0
        assert "THE DRAFT THE CHECK HELD" in out and "│ " + DRAFT.splitlines()[0] in out
        assert "not present verbatim in the delivered answer" in out
        assert 'read_file {"path": "page.txt"} → ok' in out
        assert "his next message" in out and "│ And at Leroy Merlin?" in out
        assert "cannot say" in out

        code, out = run_cli(monkeypatch, capsys, "--case", summary["id"], "--json")
        assert code == 0
        data = json.loads(out)
        assert data["draft"]["text"] == DRAFT and data["delivered"]["text"] == REVISED
        assert out.isascii()  # lossless, and inert in a terminal

    def test_a_retry_is_reported_and_the_attempt_kept(self, tmp_path):
        admit()
        log = chat_log()
        checked_task(log, tmp_path, sent_back_responses(), VerifierChat(gaps(FLAG)))
        case_id = only_case()["id"]
        log.supersede_last_turn("owner")
        checked_task(log, tmp_path, clean_responses(), VerifierChat(gaps(status="supported")))
        cases = {c["id"]: c for c in verifier_cases.scan().cases}
        assert len(cases) == 2
        assert cases[case_id]["discarded_by_retry"] is True
        retried = detail(case_id)
        assert [r["continued"] for r in retried["next"]["retry"]] == [False]
        assert retried["next"]["next_message"]["after_retry"] is True
        assert retried["draft"]["text"] == DRAFT  # still evidence


class TestACleanCase:
    def test_nothing_sent_back_and_the_draft_is_what_was_delivered(self, tmp_path):
        admit()
        checked_task(chat_log(), tmp_path, clean_responses(),
                     VerifierChat(gaps(status="supported")))
        summary = only_case()
        assert summary["outcome"] == "clean" and summary["kept"] == {}
        assert summary["rework_model_calls"] is None
        case = detail(summary["id"])
        assert not case["sent_back"] and case["rework"] is None
        assert case["findings"] == [] and case["findings_state"] == verifier_cases.EMPTY
        assert case["ask"]["state"] == verifier_cases.NOT_RECORDED
        assert case["draft"]["text"] == DRAFT == case["delivered"]["text"]
        text = verifier_cases.render_case(case)
        assert "NOT SENT BACK" in text and "nothing kept" in text

    def test_a_task_the_check_did_not_run_on_is_no_case(self, tmp_path):
        checked_task(chat_log(), tmp_path, clean_responses(), VerifierChat())  # not admitted
        assert verifier_cases.scan().cases == []
        assert "absence is not a result" in verifier_cases.render_cases(
            verifier_cases.scan(), None)


class TestTheDraftWhenItsBytesAreGone:
    def run_one(self, tmp_path) -> dict:
        admit()
        checked_task(chat_log(), tmp_path, sent_back_responses(), VerifierChat(gaps(FLAG)))
        return detail(only_case()["id"])

    def test_a_missing_blob_says_so_and_is_never_an_empty_draft(self, tmp_path):
        digest = self.run_one(tmp_path)["draft"]["digest"]
        assert evidence.purge(digest, paths.state_home())
        case = detail(only_case()["id"])
        assert case["draft"]["state"] == verifier_cases.ABSENT
        assert case["draft"]["text"] is None and case["draft"]["digest"] == digest
        text = verifier_cases.render_case(case)
        assert "the evidence store has no blob under it" in text
        # Everything else is still read.
        assert case["delivered"]["text"] == REVISED and case["findings"]

    def test_a_blob_that_does_not_hash_to_its_name_is_unreadable(self, tmp_path):
        digest = self.run_one(tmp_path)["draft"]["digest"]
        blob = evidence.store_dir(paths.state_home()) / digest[:2] / digest
        blob.write_text("not what was recorded")
        case = detail(only_case()["id"])
        assert case["draft"]["state"] == verifier_cases.UNREADABLE
        assert case["draft"]["text"] is None

    def test_a_digest_that_is_not_one_is_never_opened(self, tmp_path):
        self.run_one(tmp_path)
        path = chat_log().path
        lines = []
        for line in path.read_text().splitlines():
            record = json.loads(line)
            if (record.get("step") or {}).get("kind") == "role":
                record["step"]["draft"]["digest"] = "../../\x00escape"
            lines.append(json.dumps(record, ensure_ascii=False))
        path.write_text("\n".join(lines) + "\n")
        assert detail(only_case()["id"])["draft"]["state"] == verifier_cases.UNREADABLE

    def test_a_role_record_with_no_draft_field_is_not_recorded(self, tmp_path):
        self.run_one(tmp_path)
        path = chat_log().path
        lines = []
        for line in path.read_text().splitlines():
            record = json.loads(line)
            if (record.get("step") or {}).get("kind") == "role":
                record["step"].pop("draft")
            lines.append(json.dumps(record, ensure_ascii=False))
        path.write_text("\n".join(lines) + "\n")
        assert detail(only_case()["id"])["draft"]["state"] == verifier_cases.NOT_RECORDED


class TestDamage:
    def test_a_corrupt_log_beside_a_good_one_costs_only_itself(self, tmp_path):
        admit()
        checked_task(chat_log(), tmp_path, sent_back_responses(), VerifierChat(gaps(FLAG)))
        state = paths.state_home()
        # Torn lines and bytes that are not UTF-8, around a record that trips
        # the reader's expectations (a non-dict step, a string where ints go).
        (state / "session-20261202-100000-000001.jsonl").write_bytes(
            b'{"kind": "task_start", "prompt": "x"}\n{"kind": "trace", "st\n\xff\xfe\x00junk\n'
            b'{"kind": "trace", "step": "nope"}\n[1, 2]\n'
            b'{"kind": "trace", "ts": "2026-12-02T10:00:00", "step": {"kind": '
            b'"evidence_check", "ran": true, "check": {"ms": "slow", "kept": {"x": "y"}}, '
            b'"rework": {"model_calls": "two"}}}\n'
        )
        # A path the reader cannot read at all.
        (state / "session-20261203-100000-000001.jsonl").mkdir()
        result = verifier_cases.scan()
        assert result.unreadable_files == 1
        assert result.damaged_files == 1 and result.skipped_lines == 3
        assert {c["chat"] for c in result.cases} == {
            "20261201-100000-000001", "20261202-100000-000001"}
        odd = next(c for c in result.cases if c["chat"] == "20261202-100000-000001")
        assert odd["check_s"] is None and odd["kept"] == {"x": 0}
        odd_case = detail(odd["id"])
        assert odd_case["draft"]["state"] == verifier_cases.NOT_RECORDED
        assert odd_case["delivered"]["state"] == verifier_cases.NOT_RECORDED
        text = verifier_cases.render_cases(result, None)
        assert "1 log file(s) could not be read" in text
        assert "3 line(s) in 1 log(s) did not parse" in text


class TestIdentity:
    def test_ids_are_the_same_on_every_run_and_survive_a_later_task(self, tmp_path):
        admit()
        log = chat_log()
        checked_task(log, tmp_path, sent_back_responses(), VerifierChat(gaps(FLAG)))
        first = [c["id"] for c in verifier_cases.scan().cases]
        assert first == [c["id"] for c in verifier_cases.scan().cases]
        checked_task(log, tmp_path, clean_responses(), VerifierChat(gaps(status="supported")),
                     question="And the delivery?")
        second = [c["id"] for c in verifier_cases.scan().cases]
        assert len(second) == 2 and first[0] in second
        assert len(set(second)) == 2

    def test_a_log_with_no_task_brackets_is_bracketed_by_his_messages(self, tmp_path):
        """The terminal writes no `task_start` (docs/session-log.md): its
        tasks are bracketed at his typed messages, as `aish explain` does."""
        admit()
        log = chat_log()
        (tmp_path / "page.txt").write_text(PAGE)
        for question, responses, vchat in (
            (QUESTION, sent_back_responses(), VerifierChat(gaps(FLAG))),
            ("And the delivery?", clean_responses(), VerifierChat(gaps(status="supported"))),
        ):
            agent, _chat = make_agent(responses, step_log=log.step, on_message=log.message,
                                      cwd=str(tmp_path))
            agent.verifier_chat = vchat
            agent.run_task(question)
        cases = verifier_cases.scan().cases
        assert len({c["id"] for c in cases}) == 2
        owners = {detail(c["id"])["owner_message"]["text"] for c in cases}
        assert owners == {QUESTION, "And the delivery?"}
        first = next(c for c in cases if c["outcome"] == "sent_back")
        assert detail(first["id"])["next"]["next_message"]["text"] == "And the delivery?"

    def test_a_fork_copy_is_named_not_merged(self, tmp_path):
        admit()
        log = chat_log()
        checked_task(log, tmp_path, sent_back_responses(), VerifierChat(gaps(FLAG)))
        shutil.copy(log.path, log.path.with_name("session-20261201-110000-000001.jsonl"))
        cases = verifier_cases.scan().cases
        assert len(cases) == 2
        assert all(len(c["also_in"]) == 1 for c in cases)

    def test_a_task_opened_by_aish_s_note_names_his_last_typed_message(self, tmp_path):
        admit()
        log = chat_log()
        log.task_start(QUESTION)
        log.message({"role": "user", "content": QUESTION})
        log.task_end("error", "process killed")
        note = "[automatic resume] The previous attempt was interrupted."
        checked_task(log, tmp_path, sent_back_responses(), VerifierChat(gaps(FLAG)),
                     question=note)
        owner = detail(only_case()["id"])["owner_message"]
        assert owner["opened_by"] == "aish" and owner["text"] == QUESTION


class TestTheCommand:
    def test_cases_json_is_enough_to_rebuild_the_table(self, tmp_path, monkeypatch, capsys):
        admit()
        checked_task(chat_log(), tmp_path, sent_back_responses(), VerifierChat(gaps(FLAG)))
        code, out = run_cli(monkeypatch, capsys, "--cases", "--json", "--since", "2026-01-01")
        assert code == 0
        data = json.loads(out)
        (row,) = data["cases"]
        assert set(row) >= {"id", "at", "model", "outcome", "kept", "check_s", "delay_s",
                            "rework_model_calls", "rework_tool_calls"}
        assert data["unreadable_files"] == 0 and "cannot_say" in data
        code, out = run_cli(monkeypatch, capsys, "--cases", "--since", "2999-01-01")
        assert code == 0 and "0 checked answer(s)" in out

    def test_arguments_it_does_not_take_are_refused(self, monkeypatch, capsys):
        for args in (["--cases", "--bogus"], ["--case"], ["--case", "x", "--since",
                     "2026-01-01"], ["--case", "x", "--cases"], ["--cases", "--cases"],
                     ["--since", "yesterday"], ["stray"]):
            code, out = run_cli(monkeypatch, capsys, *args)
            assert code == 2 and out.startswith("usage: aish verifier"), args

    def test_an_unknown_id_is_a_miss_not_a_guess(self, monkeypatch, capsys):
        code, out = run_cli(monkeypatch, capsys, "--case", "20261201-100000-000001:nope")
        assert code == 1 and "no checked answer with id" in out

    def test_it_writes_nothing(self, tmp_path, monkeypatch, capsys):
        admit()
        checked_task(chat_log(), tmp_path, sent_back_responses(), VerifierChat(gaps(FLAG)))
        state = paths.state_home()

        def snapshot() -> dict:
            return {str(p): (p.stat().st_size, p.stat().st_mtime_ns)
                    for p in state.rglob("*")}

        before = snapshot()
        case_id = only_case()["id"]
        for args in (["--cases"], ["--cases", "--json"], ["--case", case_id],
                     ["--case", case_id, "--json"]):
            assert run_cli(monkeypatch, capsys, *args)[0] == 0
        assert snapshot() == before

    def test_terminal_controls_in_an_answer_are_neutralised_in_the_text(
            self, tmp_path, monkeypatch, capsys):
        admit()
        hostile = DRAFT + "\x1b]8;;http://x\x07link\x1b]8;;\x07 \x1b[2J"
        checked_task(chat_log(), tmp_path, [
            model_says(tool_calls=[tool_call("read_file", path="page.txt")]),
            model_says(hostile),
        ], VerifierChat(gaps(status="supported")))
        code, out = run_cli(monkeypatch, capsys, "--case", only_case()["id"])
        assert code == 0 and "\x1b]8" not in out and "\x1b[2J" not in out
        # The data keeps the bytes, escaped.
        code, out = run_cli(monkeypatch, capsys, "--case", only_case()["id"], "--json")
        assert json.loads(out)["delivered"]["text"] == hostile


def test_the_existing_counts_report_is_unchanged_by_the_new_flags(monkeypatch, capsys):
    code, out = run_cli(monkeypatch, capsys, "--json")
    assert code == 0 and json.loads(out)["tasks"] == 0
    assert verifier_report.USAGE.splitlines()[0] == (
        "usage: aish verifier [--since YYYY-MM-DD] [--json]")
    assert os.environ.get("AISH_STATE_DIR")  # the suite's isolated state, never his
