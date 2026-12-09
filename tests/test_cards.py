"""`aish cards` — the approval-card census, read off the logs as recorded.

Every number must be a field the writer set: a card is a recorded answer, a
gate is a recorded `asked_by`, a time on screen is a recorded `shown_ms`. An
absent field is its own count, never a 0 and never a guess at which gate.
"""

from __future__ import annotations

import datetime
import json

from aish import cards, cli


def today_stem(n: int = 1) -> str:
    return f"session-{datetime.date.today():%Y%m%d}-000000-{n:06d}.jsonl"


def write_log(directory, records, name=None):
    path = directory / (name or today_stem())
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n")
    return path


def command(cmd, decision, asked_by="shell", **extra):
    record = {"ts": "2026-12-01T10:00:00", "kind": "command", "command": cmd,
              "decision": decision, **extra}
    if asked_by:
        record["asked_by"] = asked_by
    return record


class TestCardOrNot:
    def test_every_recorded_decision_spelling_lands_in_its_kind(self):
        for decision in ("approved", "approved+trusted:/tmp", "approved+session",
                         "approved+always:git", "approved+always-skill",
                         "approved (feedback: ok)", "denied", "denied (feedback: no)"):
            assert cards.classify(decision) == cards.CARD, decision
        assert cards.classify("auto") == cards.AUTO
        assert cards.classify("auto (owner-opted vault write)") == cards.AUTO
        assert cards.classify("blocked: rm -rf") == cards.BLOCKED
        assert cards.classify("user-direct") == cards.OWNER_TYPED

    def test_cards_are_counted_apart_from_what_ran_without_one(self, tmp_path):
        write_log(tmp_path, [
            command("ls", "auto"),
            command("ls -la", "auto"),
            command("git push", "approved"),
            command("rm x", "denied (feedback: no)"),
            command("rm -rf /", "blocked: denylist"),
            command("make", "user-direct", asked_by=""),
            {"kind": "user", "content": "hi"},
        ])
        report = cards.scan(root=tmp_path)
        shell = report.gates["shell"]
        assert (shell.cards, shell.approved, shell.denied) == (2, 1, 1)
        assert (shell.auto, shell.blocked) == (2, 1)
        assert shell.approved_pct == 50.0
        assert report.owner_typed == 1
        assert (report.chats, report.chats_with_cards, report.cards) == (1, 1, 2)

    def test_gates_are_kept_apart_and_ranked_by_cards(self, tmp_path):
        write_log(tmp_path, [
            command("tool read_url(url='a')", "approved", asked_by="egress"),
            command("git push", "approved"),
            command("git pull", "approved"),
        ])
        report = cards.scan(root=tmp_path)
        assert [g.gate for g in cards._ranked(report)] == ["shell", "egress"]


class TestPredatesTheField:
    def test_a_record_without_asked_by_is_its_own_row_never_a_gate(self, tmp_path):
        write_log(tmp_path, [
            command("git push", "approved", asked_by=""),
            command("ls", "auto", asked_by=""),
            command("git push", "approved"),
        ])
        report = cards.scan(root=tmp_path)
        old = report.gates[cards.PREDATES_FIELD]
        assert (old.cards, old.auto) == (1, 1)
        assert report.gates["shell"].cards == 1
        assert cards._ranked(report)[-1].gate == cards.PREDATES_FIELD
        assert "predates the field" in cards.render(report, 30)

    def test_the_json_keeps_it_out_of_the_gates(self, tmp_path):
        write_log(tmp_path, [command("x", "denied", asked_by="")])
        doc = cards.json_report(cards.scan(root=tmp_path), 30)
        assert doc["gates"] == {}
        assert doc["predates_asked_by"]["cards"] == 1


class TestAskedAgain:
    def test_a_repeat_within_one_chat_is_counted_from_the_second(self, tmp_path):
        write_log(tmp_path, [
            command("git push", "approved"),
            command("git push", "approved"),
            command("git push", "denied"),
            command("git pull", "approved"),
        ])
        assert cards.scan(root=tmp_path).gates["shell"].asked_again == 2

    def test_the_same_question_in_another_chat_is_not_a_repeat(self, tmp_path):
        write_log(tmp_path, [command("git push", "approved")], name=today_stem(1))
        write_log(tmp_path, [command("git push", "approved")], name=today_stem(2))
        report = cards.scan(root=tmp_path)
        assert report.gates["shell"].asked_again == 0
        assert report.chats == 2

    def test_the_question_is_the_preview_when_one_was_shown(self, tmp_path):
        write_log(tmp_path, [
            command("tool read_url(url='a')", "approved", asked_by="egress",
                    preview="read example.com"),
            command("tool read_url(url='b')", "approved", asked_by="egress",
                    preview="read example.com"),
        ])
        egress = cards.scan(root=tmp_path).gates["egress"]
        assert egress.asked_again == 1
        assert egress.questions["read example.com"] == 2

    def test_the_shell_gates_preview_is_its_reason_not_its_question(self, tmp_path):
        note = "this command writes outside the sandbox"
        write_log(tmp_path, [
            command("git push", "approved", preview=note),
            command("make install", "approved", preview=note),
        ])
        shell = cards.scan(root=tmp_path).gates["shell"]
        assert shell.asked_again == 0
        assert shell.questions == {"git": 1, "make": 1}

    def test_an_auto_approval_is_not_a_question_asked(self, tmp_path):
        write_log(tmp_path, [command("ls", "auto"), command("ls", "approved")])
        assert cards.scan(root=tmp_path).gates["shell"].asked_again == 0


class TestShownMs:
    def test_absent_is_counted_apart_and_never_as_zero(self, tmp_path):
        write_log(tmp_path, [
            command("a", "approved", shown_ms=1000),
            command("b", "approved", shown_ms=3000),
            command("c", "approved"),
            command("d", "approved"),
        ])
        shell = cards.scan(root=tmp_path).gates["shell"]
        assert shell.median_shown_ms == 2000
        assert shell.shown_absent == 2

    def test_a_gate_with_no_recorded_time_has_no_median_at_all(self, tmp_path):
        write_log(tmp_path, [command("a", "approved")])
        doc = cards.json_report(cards.scan(root=tmp_path), 30)
        assert "median_shown_ms" not in doc["gates"]["shell"]
        assert doc["gates"]["shell"]["shown_ms_absent"] == 1


class TestBrokenLogs:
    def test_a_torn_line_is_skipped_and_counted(self, tmp_path):
        path = write_log(tmp_path, [command("git push", "approved")])
        with path.open("a") as f:
            f.write('{"kind": "command", "decis\n[1, 2]\n')
        report = cards.scan(root=tmp_path)
        assert report.gates["shell"].cards == 1
        assert report.lines_unparseable == 2

    def test_an_unreadable_log_is_counted_and_the_rest_still_read(self, tmp_path):
        write_log(tmp_path, [command("git push", "approved")], name=today_stem(1))
        (tmp_path / today_stem(2)).mkdir()  # read_text raises IsADirectoryError
        report = cards.scan(root=tmp_path)
        assert report.logs_unreadable == 1
        assert report.chats == 1
        assert "1 logs could not be read" in cards.render(report, 30)

    def test_a_missing_directory_is_an_empty_report(self, tmp_path):
        report = cards.scan(root=tmp_path / "nope")
        assert report.cards == 0
        assert "no chat in this window" in cards.render(report, 30)


class TestTheWindowAndRendering:
    def test_an_old_log_is_outside_the_window(self, tmp_path):
        write_log(tmp_path, [command("a", "approved")],
                  name="session-20200101-000000-000001.jsonl")
        assert cards.scan(root=tmp_path, days=30).cards == 0
        assert cards.scan(root=tmp_path, days=None).cards == 1

    def test_a_recorded_question_cannot_drive_the_terminal(self, tmp_path):
        write_log(tmp_path, [command("x", "approved", asked_by="egress",
                                     preview="evil \x1b]8;;http://x\x07 link\nnext")])
        out = cards.render(cards.scan(root=tmp_path), 30)
        assert "\x1b]8" not in out and "\x07" not in out

    def test_program_of_reads_past_cd_and_assignments(self):
        assert cards.program_of("cd sub && git status") == "git"
        assert cards.program_of("FOO=1 /usr/bin/make all") == "make"
        assert cards.program_of("A=1 \\\nB=2 \\\ngws drive files get") == "gws"
        assert cards.program_of("") == "(empty)"


class TestTheCardsSubcommand:
    def test_it_rejects_an_argument_it_does_not_understand(self, capsys):
        assert cli._cards_cli(["--nonsense"]) == 2
        assert "usage: aish cards" in capsys.readouterr().out

    def test_a_non_numeric_day_count_is_rejected(self, capsys):
        assert cli._cards_cli(["--days", "week"]) == 2
        assert "usage: aish cards" in capsys.readouterr().out

    def test_json_shape(self, tmp_path, capsys):
        write_log(tmp_path, [command("git push", "approved", shown_ms=500)])
        assert cli._cards_cli(["--json", "--days", "7", "--state-dir", str(tmp_path)]) == 0
        doc = json.loads(capsys.readouterr().out)
        assert doc["days"] == 7
        assert (doc["chats"], doc["cards"], doc["logs_unreadable"]) == (1, 1, 0)
        shell = doc["gates"]["shell"]
        assert shell["approved"] == 1 and shell["median_shown_ms"] == 500
        assert shell["top_questions"] == [{"question": "git", "cards": 1}]
        assert "cannot_know" in doc

    def test_main_dispatches_the_subcommand(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        write_log(tmp_path, [command("git push", "approved")])
        monkeypatch.setattr("sys.argv", ["aish", "cards", "--json"])
        assert cli.main() == 0
        doc = json.loads(capsys.readouterr().out)
        assert doc["days"] == 30 and doc["cards"] == 1

    def test_text_report_runs(self, tmp_path, capsys):
        write_log(tmp_path, [command("git push", "approved")])
        assert cli._cards_cli(["--all", "--state-dir", str(tmp_path)]) == 0
        assert "approval cards" in capsys.readouterr().out
