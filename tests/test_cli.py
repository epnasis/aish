"""Approver flow tests: monkeypatch input() to script the interactive prompt."""

import builtins
from pathlib import Path
from types import SimpleNamespace

import pytest

from aish import recipients
from aish import skills as skills_module
from aish.approval import AutoApproved, Licensed, load_prefixes
from aish.cli import (
    make_approver,
    make_import_approver,
    make_read_approver,
    make_tool_approver,
    make_write_approver,
)


def no_card(verdict) -> str:
    """The command an auto-approval let through. It is a typed verdict, not
    the bare string a "y" returns (epic #462): the agent runs a command
    nobody saw in its sandbox, so the two must not be confusable."""
    assert isinstance(verdict, AutoApproved), verdict
    return verdict.command


def scripted_input(monkeypatch, answers):
    answers = iter(answers)
    monkeypatch.setattr(builtins, "input", lambda _prompt="": next(answers))


def test_yes_approves_once_without_persisting(tmp_path, monkeypatch):
    approve = make_approver(False, tmp_path / "allow.txt", None)
    scripted_input(monkeypatch, ["y"])
    assert approve("brew doctor") == "brew doctor"
    assert load_prefixes(tmp_path / "allow.txt") == []


def test_deny_returns_none(tmp_path, monkeypatch):
    approve = make_approver(False, tmp_path / "allow.txt", None)
    scripted_input(monkeypatch, ["n"])
    assert approve("rm stale.txt") is None


def test_always_persists_per_segment_and_future_auto_approves(tmp_path, monkeypatch):
    allow = tmp_path / "allow.txt"
    approve = make_approver(False, allow, None)
    # 'a', then per-segment: accept 'git status' default, custom for cargo
    scripted_input(monkeypatch, ["a", "", "cargo build"])
    assert approve("git status && cargo build --quiet") == "git status && cargo build --quiet"
    assert load_prefixes(allow) == ["git status", "cargo build"]
    # next time: no prompt at all (input would raise StopIteration if called)
    command = "git status && cargo build --release"
    assert no_card(approve(command)) == command


def test_always_says_so_when_no_prefix_could_ever_help(tmp_path, monkeypatch, capsys):
    """#265: a command the gate cannot model is refused before the allowlist is
    read. Running the save loop anyway wrote junk rules to disk and reported
    'approved+allowlisted' for a rule that does nothing. Only ONE input is
    scripted — a per-prefix prompt would raise StopIteration."""
    allow = tmp_path / "allow.txt"
    approve = make_approver(False, allow, None)
    scripted_input(monkeypatch, ["a"])
    assert approve("echo $(whoami)") == "echo $(whoami)"
    assert load_prefixes(allow) == []
    assert "no saved prefix" in capsys.readouterr().out


def test_always_on_a_quoted_filter_saves_the_binary_not_the_filter(tmp_path, monkeypatch):
    """`jq keys` would need re-approving on the very next filter, and the
    orphan fragment `keys'` used to land in allow.txt permanently (#265)."""
    allow = tmp_path / "allow.txt"
    approve = make_approver(False, allow, None)
    scripted_input(monkeypatch, ["a", ""])  # 'always', accept the suggestion
    command = "jq '.listings[0] | keys' data.json"
    assert approve(command) == command
    assert load_prefixes(allow) == ["jq"]
    # the next filter is a different command entirely — and now needs no prompt
    assert approve("jq '.listings[] | {title}' data.json")


def test_session_allow_auto_approves_without_persisting(tmp_path, monkeypatch):
    allow = tmp_path / "allow.txt"
    approve = make_approver(False, allow, None)
    # 's', then accept the suggested prefix for each unvetted segment
    scripted_input(monkeypatch, ["s", ""])
    assert approve("cargo build --quiet") == "cargo build --quiet"
    assert load_prefixes(allow) == []  # nothing written to disk
    # same prefix auto-approves for the rest of the session (no prompt)
    assert no_card(approve("cargo build --release")) == "cargo build --release"


def test_session_allow_is_per_approver_not_global(tmp_path, monkeypatch):
    allow = tmp_path / "allow.txt"
    approve = make_approver(False, allow, None)
    scripted_input(monkeypatch, ["s", ""])
    assert approve("cargo build") == "cargo build"
    # a fresh approver (new session) starts clean and prompts again
    fresh = make_approver(False, allow, None)
    scripted_input(monkeypatch, ["n"])
    assert fresh("cargo build") is None


def test_trust_dir_approves_and_widens_roots(tmp_path, monkeypatch):
    """'t' on a root-escaping command trusts the escaping directory: the
    command runs AND allowlisted commands there auto-approve afterwards."""
    root = tmp_path / "project"
    other = tmp_path / "other"
    root.mkdir()
    other.mkdir()
    roots = [root]
    trusted = []

    def trust_dir(path):
        trusted.append(path)
        roots.append(other)
        return f"[trusted for this session: {path}]"

    approve = make_approver(
        False, tmp_path / "allow.txt", None,
        get_scope=lambda: (str(root), roots), trust_dir=trust_dir,
    )
    scripted_input(monkeypatch, ["t"])
    assert approve(f"ls {other}") == f"ls {other}"
    assert trusted == [str(other)]
    # the widened roots now auto-approve without any prompt
    assert no_card(approve(f"ls {other}")) == f"ls {other}"


def test_trust_option_absent_inside_roots(tmp_path, monkeypatch, capsys):
    """No escape → no 't' offer; a stray 't' answer counts as deny."""
    approve = make_approver(
        False, tmp_path / "allow.txt", None,
        get_scope=lambda: (str(tmp_path), [tmp_path]),
        trust_dir=lambda _p: "unreachable",
    )
    scripted_input(monkeypatch, ["t"])
    assert approve("brew doctor") is None
    assert "t(rust dir)" not in capsys.readouterr().out


def test_read_approver_trust_widens_roots(tmp_path, monkeypatch):
    trusted = []
    approve_read = make_read_approver(
        None, trust_dir=lambda p: trusted.append(p) or f"[trusted: {p}]"
    )
    scripted_input(monkeypatch, ["t"])
    assert approve_read(str(tmp_path / "elsewhere" / "notes.txt"), "outside") is True
    assert trusted == [str(tmp_path / "elsewhere")]
    # sensitive reads never offer trust — 't' is just not-yes
    scripted_input(monkeypatch, ["t"])
    assert approve_read(str(tmp_path / ".env"), "sensitive") is False


def test_slash_prefix_resolves_when_unambiguous(tmp_path, capsys):
    from aish.cli import LogRef, handle_slash
    from aish.session import SessionLog

    log = SessionLog.new(tmp_path)
    logref = LogRef(log)
    agent = type("A", (), {"reset": lambda self: None, "cwd": str(tmp_path),
                           "roots": [tmp_path], "model": "m"})()
    assert handle_slash("/ex", agent, logref, tmp_path) == "exit"
    assert handle_slash("/c", agent, logref, tmp_path) == "handled"  # ambiguous
    assert "ambiguous" in capsys.readouterr().out


@pytest.mark.parametrize("spelling", ["/chat", "/session", "/ch", "/sess"])
def test_chat_slash_shows_log_path(tmp_path, capsys, spelling):
    """`/chat` is the name (#260); `/session` is what it was called until then
    and still runs, because a rename that breaks the command the user's fingers
    already know is a worse bug than the inconsistency it fixes. Prefixes of
    both resolve, so neither habit has to be typed out in full."""
    from aish.cli import LogRef, handle_slash
    from aish.session import SessionLog

    log = SessionLog.new(tmp_path)
    log.message({"role": "user", "content": "hi"})  # one real message to count
    logref = LogRef(log)
    agent = type("A", (), {"reset": lambda self: None, "cwd": str(tmp_path),
                           "roots": [tmp_path], "model": "m"})()
    assert handle_slash(spelling, agent, logref, tmp_path) == "handled"
    out = capsys.readouterr().out
    assert str(log.path) in out
    assert "1 message" in out  # the path, not the raw audit trail
    assert "unknown command" not in out


@pytest.mark.parametrize("flag", ["--chat", "--session"])
def test_usage_accepts_both_spellings_of_the_chat_flag(tmp_path, monkeypatch, capsys, flag):
    """`aish usage --chat NAME` is the name (#260) and `--session NAME` is the
    one already in the owner's shell history. Both must reach the lookup; an
    unrecognised flag prints the usage line instead, which is what tells the
    two apart."""
    from aish.cli import _usage_cli

    monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
    assert _usage_cli([flag, "no-such-chat"]) == 1  # ran the lookup, found none
    assert "no chat log matching" in capsys.readouterr().out
    assert _usage_cli(["--bogus", "x"]) == 2  # not a flag: usage line, no lookup


def test_approving_for_this_chat_answers_to_c_and_to_s(tmp_path, monkeypatch):
    """The scope key is offered as `c(hat)` (#260), but `s` is what the owner's
    fingers know and it still means the same thing. The SCOPE is unchanged
    either way: an in-memory prefix, never written to allow.txt."""
    allow = tmp_path / "allow.txt"
    for key in ("c", "s"):
        approve = make_approver(False, allow, None)
        scripted_input(monkeypatch, [key, ""])  # scope key, then accept the prefix
        assert approve("cargo build --quiet") == "cargo build --quiet"
        assert no_card(approve("cargo build --release")) == "cargo build --release"  # no prompt
        assert not allow.exists()


def test_always_with_skip_leaves_segment_unvetted(tmp_path, monkeypatch):
    allow = tmp_path / "allow.txt"
    approve = make_approver(False, allow, None)
    scripted_input(monkeypatch, ["a", "s"])
    assert approve("cargo build") == "cargo build"
    assert load_prefixes(allow) == []


def test_edit_returns_edited_command(tmp_path, monkeypatch):
    import aish.cli as cli

    approve = make_approver(False, tmp_path / "allow.txt", None)
    scripted_input(monkeypatch, ["e"])
    monkeypatch.setattr(cli, "edit_line", lambda initial: initial.replace("-x", "-y"))
    assert approve("tool -x") == "tool -y"


def test_edited_command_is_re_checked_against_denylist(tmp_path, monkeypatch):
    import aish.cli as cli
    from aish.approval import Blocked

    approve = make_approver(False, tmp_path / "allow.txt", None, tmp_path / "deny.txt")
    scripted_input(monkeypatch, ["e"])
    # user edits a benign (non-auto-approved) command into an unrecoverable one
    monkeypatch.setattr(cli, "edit_line", lambda _initial: "rm -rf /")
    result = approve("brew doctor")
    assert isinstance(result, Blocked)


def test_ask_all_prompts_even_for_read_only(tmp_path, monkeypatch):
    approve = make_approver(True, tmp_path / "allow.txt", None)
    scripted_input(monkeypatch, ["n"])
    assert approve("ls") is None


def test_read_only_auto_approves_without_input(tmp_path):
    approve = make_approver(False, tmp_path / "allow.txt", None)
    assert no_card(approve("ls -la | wc -l && date")) == "ls -la | wc -l && date"


def test_load_context_files_reads_cwd_aish_md(tmp_path, monkeypatch):
    from aish.cli import load_context_files

    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "no-home")
    (tmp_path / "AISH.md").write_text("host facts here")
    parts = load_context_files(str(tmp_path))
    assert len(parts) == 1
    assert "host facts here" in parts[0]
    assert "AISH.md" in parts[0]


def test_load_context_files_empty_when_absent(tmp_path, monkeypatch):
    from aish.cli import load_context_files

    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "no-home")
    assert load_context_files(str(tmp_path)) == []


class TestConfig:
    def test_load_config_parses_toml(self, tmp_path):
        from aish.cli import load_config

        path = tmp_path / "config.toml"
        path.write_text('vi_mode = true\nmodel = "qwen3:8b"\nnum_ctx = 8192\n')
        config = load_config(path)
        assert config["vi_mode"] is True
        assert config["model"] == "qwen3:8b"
        assert config["num_ctx"] == 8192

    def test_missing_config_is_empty(self, tmp_path):
        from aish.cli import load_config

        assert load_config(tmp_path / "nope.toml") == {}

    def test_invalid_toml_warns_and_ignores(self, tmp_path, capsys):
        from aish.cli import load_config

        path = tmp_path / "config.toml"
        path.write_text("vi_mode = [unclosed")
        assert load_config(path) == {}
        assert "ignoring invalid config" in capsys.readouterr().err


class TestUsageContext:
    """The terminal's usage notes (`usage_context`) are gone (H3, #444): the
    core prompt's CLI render took what every task needs, and the reference
    half moved to the aish-cli-help skill the core points at. What these tests
    guarded follows the facts to where they live now."""

    HELP = Path(__file__).resolve().parent.parent / "docs" / "shipped-skills" / "aish-cli-help.md"

    def test_the_help_skill_carries_the_self_knowledge(self):
        text = self.HELP.read_text(encoding="utf-8")
        for needle in (
            "--resume",
            "!<command>",
            "!cd",
            "always allow",
            "vi_mode = true",
            "AISH.md",
            "~/.config/aish/allow.txt",
            "~/.config/aish/config.toml",
            "~/.config/aish/deny.txt",
        ):
            assert needle in text, needle

    def test_the_prompt_names_no_config_path_so_none_can_be_stale(self, tmp_path):
        """#381 and #390: paths bound at import told an isolated suite (and the
        verify harness) where the OWNER's corpus and lists were. The usage
        notes that named them are gone, and the composed terminal prompt names
        no config path at all — the one way it cannot name the wrong one."""
        from aish.agent import compose_system_content, environment_context, surface_slot
        from aish.paths import DEFAULT_CONFIG_HOME, config_home

        context = f"{surface_slot('cli')}\n\n{environment_context(str(tmp_path))}"
        text = compose_system_content(context, str(tmp_path), index="")
        for path in (DEFAULT_CONFIG_HOME, config_home(), skills_module.GLOBAL_SKILLS_DIR):
            assert str(path) not in text

    def test_asks_for_unicode_maths_with_an_example(self):
        """#391: the terminal prints an answer's markdown as typed, so a model's
        LaTeX reaches the owner raw. The web renders LaTeX and says nothing
        about maths (tests/test_server.py pins that); the terminal's render of
        the core asks for Unicode, imperatively and with an example."""
        from aish.agent import system_prompt

        text = system_prompt(surface="cli")
        line = next(part for part in text.split("\n\n") if "maths" in part)
        assert "Write maths in plain Unicode" in line
        assert "∠TBP₁ = 90° − 10° = 80°" in line
        assert "h/sin(45°)" in line
        assert "cannot typeset LaTeX" in line

    def test_grounds_identity_as_local_ollama(self):
        # The identity section itself (usage_context carries only the SLOT).
        from aish.agent import identity_context

        text = identity_context("qwen3:8b", "ollama")
        lower = text.lower()
        # names its real model, says it's local (not cloud), and that killing
        # the server stops it answering. NOT "ends the chat" (#260): the chat's
        # log survives an Ollama kill and resumes — what dies is the process.
        assert "qwen3:8b" in text
        assert "not a cloud" in lower
        assert "llama-server" in lower
        assert "you stop mid-answer" in lower


class TestSlashCompleter:
    def completions(self, text):
        from prompt_toolkit.document import Document

        from aish.cli import SLASH_COMMANDS
        from aish.prompt import SlashCompleter

        completer = SlashCompleter(SLASH_COMMANDS)
        return [c.text for c in completer.get_completions(Document(text), None)]

    def test_prefix_completes(self):
        assert self.completions("/re") == ["/rename", "/resume"]
        assert self.completions("/res") == ["/resume"]
        assert self.completions("/q") == ["/quit"]

    def test_bare_slash_lists_all(self):
        from aish.cli import SLASH_COMMANDS

        assert self.completions("/") == list(SLASH_COMMANDS)

    def test_only_at_line_start_first_word(self):
        assert self.completions("hello /r") == []
        assert self.completions("/resume extra") == []


class TestSlashCommands:
    def fake_agent(self):
        from aish.agent import Agent

        return Agent(model="fake", approve=lambda _c: None, client_chat=lambda **_k: None)

    def logref(self, tmp_path):
        from aish.cli import LogRef
        from aish.session import SessionLog

        return LogRef(SessionLog.new(tmp_path))

    def test_quit_and_exit(self, tmp_path):
        from aish.cli import handle_slash

        agent, logref = self.fake_agent(), self.logref(tmp_path)
        assert handle_slash("/quit", agent, logref, tmp_path) == "exit"
        assert handle_slash("/exit", agent, logref, tmp_path) == "exit"

    def test_clear_resets_conversation_and_swaps_log(self, tmp_path):
        from aish.cli import handle_slash

        agent, logref = self.fake_agent(), self.logref(tmp_path)
        old_path = logref.log.path
        agent.messages.append({"role": "user", "content": "old"})
        assert handle_slash("/clear", agent, logref, tmp_path) == "handled"
        assert len(agent.messages) == 1
        assert agent.messages[0]["role"] == "system"
        assert logref.log.path != old_path

    def test_new_session_records_current_model(self, tmp_path):
        import json

        from aish.cli import handle_slash

        agent, logref = self.fake_agent(), self.logref(tmp_path)
        handle_slash("/new", agent, logref, tmp_path)
        # The model note is lazy — it lands with the first real activity.
        logref.message({"role": "user", "content": "hi"})
        records = [json.loads(line) for line in logref.log.path.read_text().splitlines()]
        assert records[0]["kind"] == "model" and records[0]["model"] == "fake"

    def test_session_row_shows_model_and_omits_when_absent(self, tmp_path):
        from aish.cli import session_row
        from aish.session import SessionInfo

        with_model = SessionInfo(
            path=tmp_path, when="2026-01-01 00:00", count=3, title="fix build", model="qwen3:8b"
        )
        assert session_row(with_model) == "2026-01-01 00:00 ·   3 msgs · qwen3:8b · fix build"
        legacy = SessionInfo(path=tmp_path, when="2026-01-01 00:00", count=3, title="fix build")
        assert session_row(legacy) == "2026-01-01 00:00 ·   3 msgs · fix build"

    def test_resume_loads_previous_replays_and_switches_the_log(self, tmp_path, capsys):
        from aish.cli import handle_slash
        from aish.session import SessionLog

        previous = SessionLog(tmp_path / "session-20260101-000000.jsonl")
        previous.message({"role": "user", "content": "old question"})
        previous.message({"role": "assistant", "content": "old answer"})

        agent, logref = self.fake_agent(), self.logref(tmp_path)
        assert handle_slash("/resume", agent, logref, tmp_path) == "handled"
        assert any(
            isinstance(m, dict) and m.get("content") == "old question"
            for m in agent.messages
        )
        out = capsys.readouterr().out
        assert "old question" in out and "old answer" in out  # replayed on screen
        # Nothing is re-logged: resume SWITCHES the REPL to that session, so the
        # log now IS the resumed file — its history is there because that is
        # where it was written, and further turns append to the same chat.
        assert logref.log.path == previous.path
        assert "old question" in logref.log.path.read_text()

    def test_resume_with_no_previous(self, tmp_path, capsys):
        from aish.cli import handle_slash

        agent, logref = self.fake_agent(), self.logref(tmp_path)
        assert handle_slash("/resume", agent, logref, tmp_path) == "handled"
        assert "no earlier chat" in capsys.readouterr().out

    def test_unknown_command_suggests_help(self, tmp_path, capsys):
        from aish.cli import handle_slash

        agent, logref = self.fake_agent(), self.logref(tmp_path)
        assert handle_slash("/bogus", agent, logref, tmp_path) == "handled"
        assert "/help" in capsys.readouterr().out

    def test_help_lists_commands(self, tmp_path, capsys):
        from aish.cli import handle_slash

        agent, logref = self.fake_agent(), self.logref(tmp_path)
        handle_slash("/help", agent, logref, tmp_path)
        out = capsys.readouterr().out
        for cmd in ("/resume", "/new", "/clear", "/quit"):
            assert cmd in out


def test_replay_history_shows_roles_and_truncates_tools(capsys):
    from aish.cli import replay_history

    replay_history(
        [
            {"role": "user", "content": "question"},
            {"role": "assistant", "content": ""},  # tool-call-only: skipped
            {"role": "tool", "content": "\n".join(f"l{i}" for i in range(10))},
            {"role": "assistant", "content": "answer"},
        ]
    )
    out = capsys.readouterr().out
    assert "question" in out and "answer" in out
    assert "l0" in out and "l9" not in out
    assert "more lines" in out


def test_replay_names_attachments_instead_of_printing_the_models_note(capsys):
    """Resuming a web session in the terminal printed the note aish wrote to
    the model as if the user had typed it, uploads path and all."""
    from aish.cli import replay_history

    replay_history(
        [
            {
                "role": "user",
                "content": "what is this?\n\n"
                "[image attached: cat.png — you can see it; file at /u/uploads/cat.png]",
            },
            {"role": "assistant", "content": "a cat"},
        ]
    )
    out = capsys.readouterr().out
    assert "what is this?" in out
    assert "cat.png" in out  # the file is still accounted for…
    assert "you can see it" not in out  # …but not the sentence about it
    assert "/uploads/" not in out


def test_resume_skips_empty_sessions(tmp_path, capsys):
    from aish.agent import Agent
    from aish.cli import LogRef, handle_slash
    from aish.session import SessionLog

    old = SessionLog(tmp_path / "session-20260101-000000-000000.jsonl")
    old.message({"role": "user", "content": "real content"})
    SessionLog(tmp_path / "session-20260102-000000-000000.jsonl")  # newer but empty

    agent = Agent(model="fake", approve=lambda _c: None, client_chat=lambda **_k: None)
    logref = LogRef(SessionLog.new(tmp_path))
    handle_slash("/resume", agent, logref, tmp_path)
    assert "real content" in capsys.readouterr().out


def two_session_setup(tmp_path):
    from aish.agent import Agent
    from aish.cli import LogRef
    from aish.session import SessionLog

    older = SessionLog(tmp_path / "session-20260101-000000-000000.jsonl")
    older.message({"role": "user", "content": "from january"})
    newer = SessionLog(tmp_path / "session-20260201-000000-000000.jsonl")
    newer.message({"role": "user", "content": "from february"})

    agent = Agent(model="fake", approve=lambda _c: None, client_chat=lambda **_k: None)
    return agent, LogRef(SessionLog.new(tmp_path))


def test_resume_switches_sessions_and_back(tmp_path, capsys, monkeypatch):
    """Resume is a SWITCH, so the session left behind stays selectable — you can
    hop back to it. (It used to be a merge, which had to hide already-imported
    sessions from the picker to avoid duplicating them into the current chat.)"""
    from aish.cli import handle_slash

    agent, logref = two_session_setup(tmp_path)

    scripted_input(monkeypatch, [""])  # Enter = latest
    handle_slash("/resume", agent, logref, tmp_path)
    assert "from february" in capsys.readouterr().out
    assert logref.log.path.name == "session-20260201-000000-000000.jsonl"

    handle_slash("/resume", agent, logref, tmp_path)  # one left: auto-loads
    assert "from january" in capsys.readouterr().out
    assert logref.log.path.name == "session-20260101-000000-000000.jsonl"

    handle_slash("/resume", agent, logref, tmp_path)  # february is on offer again
    assert "from february" in capsys.readouterr().out
    assert logref.log.path.name == "session-20260201-000000-000000.jsonl"


def test_resume_writes_to_the_session_it_switched_to(tmp_path):
    """The chat being left must not absorb the resumed one: no history merged
    into the agent, and not one byte copied into the log left behind."""
    from aish.cli import handle_slash

    agent, logref = two_session_setup(tmp_path)
    left_behind = logref.log
    left_behind.message({"role": "user", "content": "current chat"})
    before = left_behind.path.read_text(encoding="utf-8")

    handle_slash("/resume 2", agent, logref, tmp_path)  # the january session

    assert left_behind.path.read_text(encoding="utf-8") == before
    assert logref.log.path.name == "session-20260101-000000-000000.jsonl"
    contents = [m.get("content") for m in agent.messages]
    assert "from january" in contents
    assert "current chat" not in contents


def test_resume_adopts_the_session_model_and_workspace(tmp_path, monkeypatch):
    """Switching sessions switches everything the session recorded about itself,
    matching what the web does when it cold-opens one (#94)."""
    from aish import backends
    from aish.agent import Agent
    from aish.cli import LogRef, handle_slash
    from aish.session import SessionLog

    workdir = tmp_path / "elsewhere"
    workdir.mkdir()
    older = SessionLog(tmp_path / "session-20260101-000000-000000.jsonl")
    older.model("gemini:gemini-3.5-flash")
    older.message({"role": "user", "content": "older chat"})
    older.workspace({"kind": "cwd", "cwd": str(workdir)})

    agent = Agent(model="fake", approve=lambda _c: None, client_chat=lambda **_k: None)
    logref = LogRef(SessionLog.new(tmp_path))
    monkeypatch.setattr(
        backends, "make_chat",
        lambda spec: (lambda **_k: None, "gemini", "gemini-3.5-flash"),
    )

    handle_slash("/resume", agent, logref, tmp_path)  # only one session: auto-selects

    assert (agent.provider, agent.model) == ("gemini", "gemini-3.5-flash")
    assert agent.cwd == str(workdir)


def workspace_setup(tmp_path, *names):
    """A state dir for sessions plus the named working directories."""
    made = [tmp_path / "sessions", *(tmp_path / name for name in names)]
    for path in made:
        path.mkdir()
    return made


def scope_approver(tmp_path, agent):
    """The real CLI approver bound to this agent's live scope — so a test can
    assert on the APPROVAL DECISION (prompt vs auto-approve), not just on the
    contents of agent.roots."""
    from aish.cli import make_approver

    return make_approver(
        False, tmp_path / "allow.txt", None,
        get_scope=lambda: (agent.cwd, agent.roots),
        get_session_prefixes=lambda: agent.session_prefixes,
        trust_dir=agent.trust_root,
    )


def test_resume_leaves_the_previous_chats_trusted_dirs_behind(tmp_path, monkeypatch):
    """Trusted dirs are session property (#176). The CLI reuses ONE live Agent
    across a /resume, so a dir trusted in the chat you leave must not stay
    auto-approvable in the chat you land in — that is the auto-approval scope
    outliving the chat that granted it."""
    from aish.agent import Agent
    from aish.cli import LogRef, handle_slash
    from aish.session import SessionLog

    sessions, old, extra, resumed_dir = workspace_setup(tmp_path, "old", "extra", "resumed")
    earlier = SessionLog(sessions / "session-20260101-000000-000000.jsonl")
    earlier.message({"role": "user", "content": "from january"})
    earlier.workspace({"kind": "cwd", "cwd": str(resumed_dir)})

    logref = LogRef(SessionLog.new(sessions))
    agent = Agent(
        model="fake", approve=lambda _c: None, client_chat=lambda **_k: None,
        cwd=str(old), state_log=logref.workspace,
    )
    approve = scope_approver(tmp_path, agent)

    scripted_input(monkeypatch, ["t"])  # 'trust this directory' at the prompt
    assert approve(f"ls {extra}") == f"ls {extra}"
    assert no_card(approve(f"ls {extra}")) == f"ls {extra}"  # auto-approved now (no input left)
    left_behind = logref.log

    handle_slash("/resume", agent, logref, sessions)

    assert agent.cwd == str(resumed_dir)
    assert extra.resolve() not in agent.roots
    # the trust stayed with the chat that granted it, on disk…
    assert "trust_dir" in left_behind.path.read_text(encoding="utf-8")
    # …and the gate asks again in the resumed chat, which never trusted it
    scripted_input(monkeypatch, ["n"])
    assert approve(f"ls {extra}") is None


def test_resume_restores_the_dirs_that_session_trusted(tmp_path, monkeypatch):
    """The other half of #176: a dir the resumed chat itself trusted is
    persisted with it and comes back, so resuming never makes the user
    re-answer a prompt they already answered in that chat."""
    from aish.agent import Agent
    from aish.cli import LogRef, handle_slash
    from aish.session import SessionLog

    sessions, work, shared = workspace_setup(tmp_path, "work", "shared")
    logref = LogRef(SessionLog(sessions / "session-20260101-000000-000000.jsonl"))
    agent = Agent(
        model="fake", approve=lambda _c: None, client_chat=lambda **_k: None,
        cwd=str(work), state_log=logref.workspace,
    )
    logref.message({"role": "user", "content": "from january"})
    agent.add_root(str(shared))  # /add-dir, in this chat
    approve = scope_approver(tmp_path, agent)
    assert no_card(approve(f"ls {shared}")) == f"ls {shared}"  # auto-approved, no prompt

    handle_slash("/new", agent, logref, sessions)  # a different chat: not trusted here
    assert shared.resolve() not in agent.roots
    scripted_input(monkeypatch, ["n"])
    assert approve(f"ls {shared}") is None

    handle_slash("/resume", agent, logref, sessions)  # back to january

    assert shared.resolve() in agent.roots
    assert no_card(approve(f"ls {shared}")) == f"ls {shared}"  # auto again, no input


def test_resume_without_a_recorded_cwd_returns_to_the_launch_dir(tmp_path):
    """A session that never moved records no cwd. It must re-anchor to the dir
    aish was launched in — the same base the web gives a cold-opened session —
    not silently keep the cwd of the chat being left (#176)."""
    from aish.agent import Agent
    from aish.cli import LogRef, handle_slash
    from aish.session import SessionLog

    sessions, launch, moved = workspace_setup(tmp_path, "launch", "moved")
    earlier = SessionLog(sessions / "session-20260101-000000-000000.jsonl")
    earlier.message({"role": "user", "content": "from january"})  # no cwd record

    agent = Agent(
        model="fake", approve=lambda _c: None, client_chat=lambda **_k: None,
        cwd=str(launch),
    )
    logref = LogRef(SessionLog.new(sessions))
    agent.rebase(str(moved))  # the chat being left had wandered off

    handle_slash("/resume", agent, logref, sessions)

    assert agent.cwd == str(launch)
    assert agent.roots == [launch.resolve()]


def prefix_grant_setup(tmp_path):
    """One live CLI agent in `work`, its log, and the real approver bound to it —
    plus an earlier session to /resume into."""
    from aish.agent import Agent
    from aish.cli import LogRef
    from aish.session import SessionLog

    sessions, work = workspace_setup(tmp_path, "work")
    earlier = SessionLog(sessions / "session-20260101-000000-000000.jsonl")
    earlier.message({"role": "user", "content": "from january"})
    earlier.workspace({"kind": "cwd", "cwd": str(work)})

    logref = LogRef(SessionLog.new(sessions))
    agent = Agent(
        model="fake", approve=lambda _c: None, client_chat=lambda **_k: None,
        cwd=str(work), state_log=logref.workspace,
    )
    return sessions, agent, logref, scope_approver(tmp_path, agent)


def test_session_prefix_allowance_lasts_only_that_session(tmp_path, monkeypatch):
    """A prefix allowed with 's' is session property, exactly like a trusted dir
    (#176): it auto-approves for the rest of THAT chat and the gate asks again in
    the next one. The CLI reuses ONE live Agent across /new, so this used to leak
    for the whole terminal."""
    from aish.cli import handle_slash

    sessions, agent, logref, approve = prefix_grant_setup(tmp_path)

    scripted_input(monkeypatch, ["s", ""])  # 'session', accept the suggested prefix
    assert approve("cargo build --quiet") == "cargo build --quiet"
    assert no_card(approve("cargo build --release")) == "cargo build --release"  # auto, no input

    handle_slash("/new", agent, logref, sessions)

    scripted_input(monkeypatch, ["n"])
    assert approve("cargo build --release") is None


def test_clear_also_drops_the_session_prefix_allowance(tmp_path, monkeypatch):
    """/clear is the same session boundary as /new — it starts a new log."""
    from aish.cli import handle_slash

    sessions, agent, logref, approve = prefix_grant_setup(tmp_path)

    scripted_input(monkeypatch, ["s", ""])
    assert approve("cargo build --quiet") == "cargo build --quiet"

    handle_slash("/clear", agent, logref, sessions)

    scripted_input(monkeypatch, ["n"])
    assert approve("cargo build --release") is None


def test_resume_leaves_the_previous_chats_session_prefixes_behind(tmp_path, monkeypatch):
    """Switching chats with /resume drops them too. Prefixes are NOT recorded on
    disk, so — unlike trusted dirs — nothing comes back for the chat landed in:
    the honest behaviour is to ask again rather than invent persistence."""
    from aish.cli import handle_slash

    sessions, agent, logref, approve = prefix_grant_setup(tmp_path)

    scripted_input(monkeypatch, ["s", ""])
    assert approve("cargo build --quiet") == "cargo build --quiet"

    handle_slash("/resume", agent, logref, sessions)  # only one other: auto-selects

    scripted_input(monkeypatch, ["n"])
    assert approve("cargo build --release") is None
    assert agent.session_prefixes == set()


def test_always_allowlist_outlives_the_session_that_saved_it(tmp_path, monkeypatch):
    """Only the 's' lifetime narrowed: 'a' is deliberately durable and
    file-backed, so it keeps auto-approving after a session switch."""
    from aish.cli import handle_slash

    sessions, agent, logref, approve = prefix_grant_setup(tmp_path)
    allow = tmp_path / "allow.txt"

    scripted_input(monkeypatch, ["s", ""])
    assert approve("cargo build --quiet") == "cargo build --quiet"
    assert load_prefixes(allow) == []  # 's' never writes to disk

    scripted_input(monkeypatch, ["a", ""])  # 'always', accept the suggested prefix
    assert approve("cargo test --quiet") == "cargo test --quiet"
    saved = load_prefixes(allow)
    assert saved

    handle_slash("/new", agent, logref, sessions)

    assert load_prefixes(allow) == saved
    assert no_card(approve("cargo test --release")) == "cargo test --release"  # auto, no input


def test_resume_picker_lists_slugs_and_selects_by_number(tmp_path, capsys, monkeypatch):
    from aish.cli import handle_slash

    agent, logref = two_session_setup(tmp_path)
    scripted_input(monkeypatch, ["2"])
    handle_slash("/resume", agent, logref, tmp_path)
    out = capsys.readouterr().out
    assert "1." in out and "2." in out  # numbered picker
    assert "from february" in out and "from january" in out  # slugs listed
    assert "resumed" in out and "session-20260101" in out  # picked #2 = older


def test_resume_with_numeric_arg_skips_picker(tmp_path, capsys):
    from aish.cli import handle_slash

    agent, logref = two_session_setup(tmp_path)
    handle_slash("/resume 2", agent, logref, tmp_path)
    out = capsys.readouterr().out
    assert "resume which?" not in out
    assert "session-20260101" in out


def test_resume_picker_cancel(tmp_path, capsys, monkeypatch):
    from aish.cli import handle_slash

    agent, logref = two_session_setup(tmp_path)
    scripted_input(monkeypatch, ["q"])
    handle_slash("/resume", agent, logref, tmp_path)
    assert "cancelled" in capsys.readouterr().out
    assert len(agent.messages) == 1  # nothing loaded


def test_resume_invalid_number(tmp_path, capsys):
    from aish.cli import handle_slash

    agent, logref = two_session_setup(tmp_path)
    handle_slash("/resume 9", agent, logref, tmp_path)
    assert "no such chat" in capsys.readouterr().out


def test_resume_search_loads_single_match_directly(tmp_path, capsys):
    from aish.cli import handle_slash

    agent, logref = two_session_setup(tmp_path)
    handle_slash("/resume january", agent, logref, tmp_path)
    out = capsys.readouterr().out
    assert "resume which?" not in out  # one match: no picker needed
    assert "resumed" in out and "session-20260101" in out


def test_resume_search_picker_defaults_to_best_match(tmp_path, capsys, monkeypatch):
    from aish.cli import handle_slash
    from aish.session import SessionLog

    agent, logref = two_session_setup(tmp_path)
    third = SessionLog(tmp_path / "session-20260301-000000-000000.jsonl")
    third.message({"role": "user", "content": "from january too"})

    scripted_input(monkeypatch, [""])  # Enter = best match
    handle_slash("/resume from january", agent, logref, tmp_path)
    out = capsys.readouterr().out
    # ranked picker: exact title first despite being oldest, then title phrase
    assert out.index("from january\n") < out.index("from january too")
    assert "resumed" in out and "session-20260101" in out  # Enter took the best match


def test_resume_search_no_match(tmp_path, capsys):
    from aish.cli import handle_slash

    agent, logref = two_session_setup(tmp_path)
    handle_slash("/resume nonexistent topic", agent, logref, tmp_path)
    assert "no chat matches" in capsys.readouterr().out
    assert len(agent.messages) == 1  # nothing loaded


def test_delete_picker_confirms_and_unlinks(tmp_path, capsys, monkeypatch):
    from aish.cli import handle_slash

    agent, logref = two_session_setup(tmp_path)
    scripted_input(monkeypatch, ["2", "y"])  # pick the older session, confirm
    handle_slash("/delete", agent, logref, tmp_path)
    out = capsys.readouterr().out
    assert "1." in out and "2." in out  # same numbered picker as /resume
    assert "deleted session-20260101" in out
    assert not (tmp_path / "session-20260101-000000-000000.jsonl").exists()
    assert (tmp_path / "session-20260201-000000-000000.jsonl").exists()


def test_delete_moves_the_chat_to_the_trash_and_says_how_to_get_it_back(
    tmp_path, capsys, monkeypatch
):
    """Both surfaces call the same helper (#177), so the terminal's delete is
    the web's delete — and it has to SAY so, since the terminal has no
    Recently deleted list to notice the chat in."""
    from aish.cli import handle_slash
    from aish.session import list_trash

    agent, logref = two_session_setup(tmp_path)
    doomed = tmp_path / "session-20260101-000000-000000.jsonl"
    body = doomed.read_bytes()
    scripted_input(monkeypatch, ["2", "y"])
    handle_slash("/delete", agent, logref, tmp_path)

    out = capsys.readouterr().out
    assert "aish trash restore session-20260101-000000-000000.jsonl" in out
    [entry] = list_trash(tmp_path)
    assert entry.name == doomed.name
    assert entry.path.read_bytes() == body


class TestTerminalDeleteTakesTheChatsFiles:
    """#467 slice 2c: the terminal's /delete destroys what the web's delete
    destroys — the chat's skill runs and its scratch — where it used to leave
    the scratch behind while session.py said both surfaces removed it."""

    def test_its_skill_runs_and_scratch_go_with_it(self, tmp_path, capsys, monkeypatch):
        from aish.agent import chat_scratch_dir, chat_skill_runs_dir
        from aish.cli import handle_slash

        agent, logref = two_session_setup(tmp_path)
        doomed = tmp_path / "session-20260101-000000-000000.jsonl"
        kept = tmp_path / "session-20260201-000000-000000.jsonl"
        for chat in (doomed, kept):
            (chat_skill_runs_dir(tmp_path, chat) / "run" / "files").mkdir(parents=True)
            chat_scratch_dir(tmp_path, chat).mkdir(parents=True)
        scripted_input(monkeypatch, ["2", "y"])
        handle_slash("/delete", agent, logref, tmp_path)

        assert "deleted session-20260101" in capsys.readouterr().out
        assert not chat_skill_runs_dir(tmp_path, doomed).exists()
        assert not chat_scratch_dir(tmp_path, doomed).exists()
        assert chat_skill_runs_dir(tmp_path, kept).is_dir()
        assert chat_scratch_dir(tmp_path, kept).is_dir()

    def test_the_scratch_this_terminal_still_writes_to_is_kept(
        self, tmp_path, capsys, monkeypatch
    ):
        """/new does not move a live Agent's scratch, so the chat it was built
        for can be deleted from under it; removing that folder would take the
        current chat's throwaway files with it."""
        from aish.agent import Agent, chat_scratch_dir, chat_skill_runs_dir
        from aish.cli import LogRef, handle_slash
        from aish.session import SessionLog

        first = SessionLog(tmp_path / "session-20260101-000000-000000.jsonl")
        first.message({"role": "user", "content": "from january"})
        agent = Agent(
            model="fake", approve=lambda _c: None, client_chat=lambda **_k: None,
            state_dir=tmp_path, current_session=lambda: first.path,
        )
        (chat_skill_runs_dir(tmp_path, first.path) / "run").mkdir(parents=True)
        logref = LogRef(SessionLog.new(tmp_path))  # as after /new
        scripted_input(monkeypatch, ["y"])
        handle_slash("/delete january", agent, logref, tmp_path)

        assert "deleted session-20260101" in capsys.readouterr().out
        assert agent.scratch_dir == chat_scratch_dir(tmp_path, first.path).resolve()
        assert agent.scratch_dir.is_dir()
        assert not chat_skill_runs_dir(tmp_path, first.path).exists()


def test_trash_cli_lists_restores_and_deletes_for_good(tmp_path, capsys, monkeypatch):
    """The terminal's whole way back. Without it a web-less user's delete is
    still one-way, whatever the trash holds."""
    from aish.cli import _trash_cli, handle_slash
    from aish.session import list_trash

    monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
    agent, logref = two_session_setup(tmp_path)
    doomed = tmp_path / "session-20260101-000000-000000.jsonl"
    body = doomed.read_bytes()
    scripted_input(monkeypatch, ["2", "y"])
    handle_slash("/delete", agent, logref, tmp_path)
    capsys.readouterr()

    assert _trash_cli(["list"]) == 0
    assert doomed.name in capsys.readouterr().out

    assert _trash_cli(["restore", doomed.name]) == 0
    assert "restored" in capsys.readouterr().out
    assert doomed.read_bytes() == body
    assert list_trash(tmp_path) == []

    scripted_input(monkeypatch, ["2", "y"])
    handle_slash("/delete", agent, logref, tmp_path)
    capsys.readouterr()
    # The one irreversible step asks first, the way /delete does.
    scripted_input(monkeypatch, ["y"])
    assert _trash_cli(["delete", doomed.name]) == 0
    assert "for good" in capsys.readouterr().out
    assert list_trash(tmp_path) == []
    assert not doomed.exists()


def test_trash_cli_delete_default_answer_keeps_the_entry(tmp_path, capsys, monkeypatch):
    """The README promises `aish trash delete` asks first; the first cut did
    not. Enter (or EOF) at the y/N is No, and the entry is still there."""
    from aish.cli import _trash_cli, handle_slash
    from aish.session import list_trash

    monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
    agent, logref = two_session_setup(tmp_path)
    doomed = tmp_path / "session-20260101-000000-000000.jsonl"
    scripted_input(monkeypatch, ["2", "y"])
    handle_slash("/delete", agent, logref, tmp_path)
    capsys.readouterr()

    prompts = []
    monkeypatch.setattr(builtins, "input", lambda prompt="": prompts.append(prompt) or "")
    assert _trash_cli(["delete", doomed.name]) == 0  # Enter = No
    assert "cancelled" in capsys.readouterr().out
    assert len(prompts) == 1 and "[y/N]" in prompts[0] and "for good" in prompts[0]
    assert len(list_trash(tmp_path)) == 1

    def eof(_prompt=""):
        raise EOFError

    monkeypatch.setattr(builtins, "input", eof)  # Ctrl-D at the prompt = No as well
    assert _trash_cli(["delete", doomed.name]) == 0
    assert "cancelled" in capsys.readouterr().out
    assert len(list_trash(tmp_path)) == 1


def test_trash_cli_refuses_an_ambiguous_chat_name(tmp_path, capsys, monkeypatch):
    """Deleted, restored, deleted again: two trash entries share one chat
    name. Neither `restore` nor `delete` may silently pick the newest — both
    list the entries and ask for the entry's own name, which still works."""
    from aish.cli import _trash_cli
    from aish.session import SessionLog, list_trash, trash_session

    monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
    log = SessionLog.new(tmp_path)
    log.message({"role": "user", "content": "twice deleted"})
    log.close()
    first = trash_session(tmp_path, log.path, now=1_000)
    log.path.write_text(first.read_text())  # "restored" and edited again
    second = trash_session(tmp_path, log.path, now=2_000)
    assert len(list_trash(tmp_path)) == 2

    for cmd in ("restore", "delete"):
        assert _trash_cli([cmd, log.path.name]) == 1
        out = capsys.readouterr().out
        assert "2 deleted chats have that name" in out
        assert first.name in out and second.name in out
    assert len(list_trash(tmp_path)) == 2, "nothing was picked for them"

    assert _trash_cli(["restore", second.name]) == 0
    assert "restored" in capsys.readouterr().out
    assert log.path.read_text() == first.read_text()
    assert [e.path.name for e in list_trash(tmp_path)] == [first.name]


def test_trash_cli_restore_says_which_condition_it_saw(tmp_path, capsys, monkeypatch):
    from aish.cli import _trash_cli
    from aish.session import SessionLog, trash_session

    monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
    log = SessionLog.new(tmp_path)
    log.message({"role": "user", "content": "held"})
    log.close()
    trash_session(tmp_path, log.path)
    log.path.write_text("a newer chat under the same name\n")
    assert _trash_cli(["restore", log.path.name]) == 1
    out = capsys.readouterr().out
    assert "already holds that name" in out
    assert "no longer" not in out


def test_trash_cli_reports_a_name_it_does_not_hold(tmp_path, capsys, monkeypatch):
    from aish.cli import _trash_cli

    monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
    assert _trash_cli(["restore", "session-20200101-000000-000000.jsonl"]) == 1
    assert "not in the trash" in capsys.readouterr().out
    assert _trash_cli(["wat"]) == 2


def test_delete_default_answer_keeps_file(tmp_path, capsys, monkeypatch):
    from aish.cli import handle_slash

    agent, logref = two_session_setup(tmp_path)
    scripted_input(monkeypatch, ["1", ""])  # Enter at the y/N confirm = No
    handle_slash("/delete", agent, logref, tmp_path)
    assert "cancelled" in capsys.readouterr().out
    assert (tmp_path / "session-20260201-000000-000000.jsonl").exists()


def test_delete_prefix_and_numeric_arg_skip_picker(tmp_path, capsys, monkeypatch):
    from aish.cli import handle_slash

    agent, logref = two_session_setup(tmp_path)
    scripted_input(monkeypatch, ["y"])
    handle_slash("/del 2", agent, logref, tmp_path)
    out = capsys.readouterr().out
    assert "1." not in out  # numeric arg: no numbered list shown
    assert "deleted session-20260101" in out
    assert not (tmp_path / "session-20260101-000000-000000.jsonl").exists()


def test_delete_excludes_current_session(tmp_path, capsys):
    from aish.agent import Agent
    from aish.cli import LogRef, handle_slash
    from aish.session import SessionLog

    agent = Agent(model="fake", approve=lambda _c: None, client_chat=lambda **_k: None)
    logref = LogRef(SessionLog.new(tmp_path))
    logref.message({"role": "user", "content": "live conversation"})
    handle_slash("/delete", agent, logref, tmp_path)
    assert "no earlier chat to delete" in capsys.readouterr().out
    assert logref.log.path.exists()


def test_resume_uses_live_picker_when_interactive(tmp_path, capsys, monkeypatch):
    import aish.cli as cli
    from aish.cli import handle_slash

    agent, logref = two_session_setup(tmp_path)

    class FakeBox:
        def pick(self, search, initial="", render=str):
            assert initial == "jan"  # /resume <text> pre-fills the filter
            assert [i.title for i in search("")] == ["from february", "from january"]
            assert "from january" in render(search("january")[0])
            return search("january")[0]

    monkeypatch.setattr(cli, "_box", FakeBox())
    handle_slash("/resume jan", agent, logref, tmp_path)
    out = capsys.readouterr().out
    assert "resumed" in out and "session-20260101" in out


def test_resume_live_picker_cancel(tmp_path, capsys, monkeypatch):
    import aish.cli as cli
    from aish.cli import handle_slash

    agent, logref = two_session_setup(tmp_path)
    monkeypatch.setattr(
        cli,
        "_box",
        type("Box", (), {"pick": lambda self, s, initial="", render=str: None})(),
    )
    handle_slash("/resume", agent, logref, tmp_path)
    assert "cancelled" in capsys.readouterr().out
    assert len(agent.messages) == 1  # nothing loaded


def test_resume_lists_all_sessions_not_just_ten(tmp_path, capsys, monkeypatch):
    from aish.agent import Agent
    from aish.cli import LogRef, handle_slash
    from aish.session import SessionLog

    for day in range(1, 13):
        log = SessionLog(tmp_path / f"session-202601{day:02d}-000000-000000.jsonl")
        log.message({"role": "user", "content": f"task number {day}"})

    agent = Agent(model="fake", approve=lambda _c: None, client_chat=lambda **_k: None)
    logref = LogRef(SessionLog.new(tmp_path))
    scripted_input(monkeypatch, ["q"])
    handle_slash("/resume", agent, logref, tmp_path)
    out = capsys.readouterr().out
    assert " 12." in out and "task number 1" in out  # oldest still listed
    assert "2026-01-12" in out  # full start date with year


def test_session_info_slug_and_time(tmp_path):
    from aish.session import SessionLog

    log = SessionLog(tmp_path / "session-20260712-232744-000000.jsonl")
    log.message({"role": "user", "content": "  count the .py   files\nunder ~/dev  "})
    info = SessionLog.info(log.path)
    assert info.title == "count the .py files under ~/dev"
    assert info.when == "2026-07-12 23:27"
    assert info.count == 1


def test_session_info_bang_first_and_truncation(tmp_path):
    from aish.session import SessionLog

    log = SessionLog(tmp_path / "session-20260712-000000-000000.jsonl")
    log.message({"role": "user", "content": "[I ran `git status` myself; output:]\nclean"})
    assert SessionLog.info(log.path).title == "! git status"

    long_log = SessionLog(tmp_path / "session-20260712-000001-000000.jsonl")
    long_log.message({"role": "user", "content": "x" * 200})
    title = SessionLog.info(long_log.path).title
    assert len(title) == 60 and title.endswith("…")


def test_session_info_none_for_empty(tmp_path):
    from aish.session import SessionLog

    empty = tmp_path / "session-20260712-000002-000000.jsonl"
    empty.touch()  # legacy blank file from before lazy creation
    assert SessionLog.info(empty) is None


def test_clear_clears_screen(tmp_path, capsys):
    from aish.agent import Agent
    from aish.cli import LogRef, handle_slash
    from aish.session import SessionLog

    agent = Agent(model="fake", approve=lambda _c: None, client_chat=lambda **_k: None)
    logref = LogRef(SessionLog.new(tmp_path))
    handle_slash("/clear", agent, logref, tmp_path)
    assert "\033[2J" in capsys.readouterr().out


class TestDenylistApprover:
    def test_blocked_without_prompting(self, tmp_path, capsys):
        from aish.approval import Blocked
        from aish.cli import make_approver

        approve = make_approver(False, tmp_path / "allow.txt", None, tmp_path / "deny.txt")
        verdict = approve("rm -rf /")  # input() would raise if called
        assert isinstance(verdict, Blocked)
        assert "blocked" in capsys.readouterr().out

    def test_allowlist_cannot_bypass_denylist(self, tmp_path):
        from aish.approval import Blocked, save_prefix
        from aish.cli import make_approver

        allow = tmp_path / "allow.txt"
        save_prefix(allow, "rm")
        approve = make_approver(False, allow, None, tmp_path / "deny.txt")
        assert isinstance(approve("rm -rf /tmp/x"), Blocked)

    def test_destructive_warning_shown(self, tmp_path, capsys, monkeypatch):
        from aish.cli import make_approver

        approve = make_approver(False, tmp_path / "allow.txt", None, tmp_path / "deny.txt")
        scripted_input(monkeypatch, ["n"])
        approve("mv /etc/hosts /tmp/")
        assert "⚠ destructive" in capsys.readouterr().out


class TestModelPicker:
    def test_rank_models_tiers(self):
        from aish.cli import rank_models

        models = [("qwen3:8b", "local · 5 GB"), ("gemini", "cloud"), ("gemini-embed", "cloud")]
        assert [m[0] for m in rank_models(models, "")] == ["qwen3:8b", "gemini", "gemini-embed"]
        assert rank_models(models, "gemini")[0][0] == "gemini"  # exact beats prefix
        assert rank_models(models, "gem")[0][0] == "gemini"  # prefix, list order on ties
        assert rank_models(models, "local")[0][0] == "qwen3:8b"  # substring in description
        assert rank_models(models, "qwn3")[0][0] == "qwen3:8b"  # fuzzy typo
        assert rank_models(models, "zzz") == []

    def test_rank_models_multi_word_queries(self):
        from aish.cli import rank_models

        models = [
            ("gemini:gemini-3.5-pro", "cloud · Google Gemini"),
            ("gemini:gemini-3.5-flash", "cloud · Google Gemini"),
            ("qwen3:8b", "local · 5 GB"),
        ]
        # words match independently anywhere in name+description
        assert rank_models(models, "gem pro")[0][0] == "gemini:gemini-3.5-pro"
        # each word may be a typo (per-word fuzzy against name tokens)
        assert rank_models(models, "gemni flsh")[0][0] == "gemini:gemini-3.5-flash"
        # a word matching nothing kills the row
        assert all("qwen" not in name for name, _ in rank_models(models, "gem zzz"))

    def test_rank_models_offers_typed_cloud_model(self):
        from aish.cli import rank_models

        models = [("gemini", "cloud · default gemini-3.5-flash"), ("qwen3:8b", "local")]
        results = rank_models(models, "gemini:gemini-3.5-pro")
        assert results[0][0] == "gemini:gemini-3.5-pro"  # exact typed model on top
        assert "Gemini" in results[0][1]
        assert results[0][0] not in [name for name, _ in models]  # synthesized

        # Uppercase provider still yields a switchable name
        assert rank_models(models, "Gemini:pro-x")[0][0] == "gemini:pro-x"
        # claude-max:opus is a valid restart target — offer it too
        assert rank_models(models, "claude-max:opus")[0][0] == "claude-max:opus"
        # bare provider and ollama-style colon names never synthesize
        assert all(":" not in name for name, _ in rank_models(models, "gemini"))
        assert [name for name, _ in rank_models(models, "qwen3:8b")] == ["qwen3:8b"]
        # provider prefix without a model name doesn't synthesize either
        assert rank_models(models, "gemini:")[0][0] == "gemini"

    def test_available_models_merges_local_and_cloud(self, monkeypatch):
        import sys
        from types import SimpleNamespace

        from aish.cli import available_models

        fake_ollama = SimpleNamespace(
            list=lambda: SimpleNamespace(
                models=[SimpleNamespace(model="qwen3:8b", size=5_000_000_000)]
            )
        )
        monkeypatch.setitem(sys.modules, "ollama", fake_ollama)
        agent = SimpleNamespace(model="qwen3:8b", provider="ollama")
        models = dict(available_models(agent))
        assert "current" in models["qwen3:8b"]
        assert "gemini" in models and "openai" in models and "claude" in models
        assert "claude-max" in models

    def test_available_models_when_ollama_down(self, monkeypatch):
        import sys
        from types import SimpleNamespace

        from aish.cli import available_models

        def boom():
            raise ConnectionError("ollama not running")

        monkeypatch.setitem(sys.modules, "ollama", SimpleNamespace(list=boom))
        agent = SimpleNamespace(model="x", provider="gemini")
        models = available_models(agent)
        assert [name for name, _ in models] == [
            "gemini", "openai", "claude", "local", "claude-max"
        ]
        assert "current" in dict(models)["gemini"]

    def test_cloud_model_catalog_fetches_and_caches(self, tmp_path, monkeypatch):
        import aish.cli as cli

        def fake_list(name):
            if name == "gemini":
                return ["gemini-3.5-pro", "gemini-3.5-flash"]
            raise cli.backends.BackendError("no key")

        monkeypatch.setattr(cli.backends, "list_models", fake_list)
        catalog = cli.cloud_model_catalog(tmp_path)
        assert catalog == {"gemini": ["gemini-3.5-pro", "gemini-3.5-flash"]}

        def explode(_name):
            raise AssertionError("second call must be served from cache")

        monkeypatch.setattr(cli.backends, "list_models", explode)
        assert cli.cloud_model_catalog(tmp_path) == catalog

    def test_a_provider_set_up_after_the_fetch_is_not_hidden_by_the_cache(
        self, tmp_path, monkeypatch
    ):
        import aish.cli as cli

        for var in ("GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "AISH_LOCAL_URL"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("GEMINI_API_KEY", "k")

        def before(name):
            if name == "gemini":
                return ["gemini-3.5-flash"]
            raise cli.backends.BackendError("not configured")

        monkeypatch.setattr(cli.backends, "list_models", before)
        assert cli.cloud_model_catalog(tmp_path) == {"gemini": ["gemini-3.5-flash"]}

        monkeypatch.setenv("AISH_LOCAL_URL", "http://mi.lan:8080/v1")

        def after(name):
            return {"gemini": ["gemini-3.5-flash"], "local": ["mlx/qwen"]}.get(name) or []

        monkeypatch.setattr(cli.backends, "list_models", after)
        assert cli.cloud_model_catalog(tmp_path) == {
            "gemini": ["gemini-3.5-flash"], "local": ["mlx/qwen"]
        }

    def test_a_cache_written_before_it_recorded_its_providers_is_refetched(
        self, tmp_path, monkeypatch
    ):
        import datetime
        import json

        import aish.cli as cli

        (tmp_path / "cloud-models.json").write_text(json.dumps({
            "fetched": datetime.datetime.now().isoformat(), "models": {"gemini": ["old"]},
        }))
        monkeypatch.setattr(cli.backends, "list_models", lambda name: ["new"])
        assert cli.cloud_model_catalog(tmp_path)["gemini"] == ["new"]

    def test_a_provider_that_missed_the_wait_is_not_hidden_for_the_day(
        self, tmp_path, monkeypatch
    ):
        """#412: the cache is written when ANY provider answered, so one slow
        reply from the owner's MLX server hid every local: model for 24 hours.
        It is asked again — alone — once `CATALOG_RETRY` has passed."""
        import datetime
        import threading

        import aish.cli as cli

        for var in ("GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "AISH_LOCAL_URL"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("GEMINI_API_KEY", "k")
        monkeypatch.setenv("AISH_LOCAL_URL", "http://127.0.0.1:1/v1")
        monkeypatch.setattr(cli, "CATALOG_FETCH_WAIT", 0.05)
        release = threading.Event()

        def slow_local(name):
            if name == "gemini":
                return ["gemini-3.5-flash"]
            if name == "local":
                release.wait(5)  # misses the wait; released at the end of the test
                return ["mlx/qwen"]
            raise cli.backends.BackendError("not configured")

        monkeypatch.setattr(cli.backends, "list_models", slow_local)
        try:
            assert cli.cloud_model_catalog(tmp_path) == {"gemini": ["gemini-3.5-flash"]}
        finally:
            release.set()

        asked: list[str] = []

        def answering(name):
            asked.append(name)
            return {"local": ["mlx/qwen"]}.get(name) or []

        monkeypatch.setattr(cli.backends, "list_models", answering)
        # Inside the retry window the cache stands: a server that is really down
        # must not cost every picker open the full wait.
        assert cli.cloud_model_catalog(tmp_path) == {"gemini": ["gemini-3.5-flash"]}
        assert asked == []

        monkeypatch.setattr(cli, "CATALOG_RETRY", datetime.timedelta(0), raising=False)
        assert cli.cloud_model_catalog(tmp_path) == {
            "gemini": ["gemini-3.5-flash"], "local": ["mlx/qwen"]
        }
        assert asked == ["local"]  # only the missing provider, never the whole set

        asked.clear()
        assert cli.cloud_model_catalog(tmp_path)["local"] == ["mlx/qwen"]
        assert asked == []  # complete again, so served from the cache

    def test_recent_keeps_a_used_model_the_list_lacks_when_it_is_selectable(
        self, monkeypatch
    ):
        """#412: Recent used to keep only names present in the list, and a
        `provider:model` id is in the list only via the catalog. A configured
        provider's id stays; an unlisted Ollama name (gone, or Ollama down) and
        an unconfigured provider's id do not — not even as the bare provider
        row the list always carries; the current model never shows."""
        from aish.cli import recent_models

        for var in ("GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "AISH_LOCAL_URL"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("AISH_LOCAL_URL", "http://127.0.0.1:1/v1")
        listed = [
            ("qwen3:8b", "local · 5 GB"),
            ("gemini", "cloud · default x"),  # always listed, key or not
            ("claude-max", "cloud · Claude subscription (restart to switch)"),
            ("local:mlx/listed", "your server · OpenAI-compatible server"),
        ]
        used = iter([
            "gemini:gemini-3.5-pro",  # gemini not configured here
            "gemini",  # its bare row: listed, but still not configured
            "claude-max",  # listed, but the web cannot switch to it
            "qwen3:8b",  # the current model
            "local:mlx-community/Qwen3.6-35B-A3B-8bit",  # catalog missed it
            "qwen3:14b",  # an Ollama model no longer installed
            "local:mlx/listed",
        ])
        recent = recent_models(used, listed, current="qwen3:8b")
        assert [name for name, _ in recent] == [
            "local:mlx-community/Qwen3.6-35B-A3B-8bit", "local:mlx/listed"
        ]
        assert dict(recent)["local:mlx/listed"] == "your server · OpenAI-compatible server"
        assert dict(recent)["local:mlx-community/Qwen3.6-35B-A3B-8bit"].startswith(
            "your server"
        )

    def test_recent_spells_a_bare_provider_as_its_default_model(self, monkeypatch):
        """`aish --model gemini` logs the spec raw, and model_spec() reports the
        same model as `gemini:<default>`: one model, one row, and never the
        current model under its other spelling."""
        from aish import backends
        from aish.cli import recent_models

        monkeypatch.setenv("GEMINI_API_KEY", "k")
        default = f"gemini:{backends.PROVIDERS['gemini'].default_model}"
        names = [n for n, _ in recent_models(iter(["gemini", default]), [], current="qwen3:8b")]
        assert names == [default]
        assert recent_models(iter(["gemini"]), [], current=default) == []

    def test_recent_stops_reading_once_it_has_enough(self):
        from aish.cli import recent_models

        def used():
            yield from ("a", "b")
            raise AssertionError("read past the limit")

        assert [n for n, _ in recent_models(used(), [("a", ""), ("b", "")], "", limit=2)] == [
            "a", "b"
        ]

    def test_toggle_goes_to_the_last_model_used_on_the_other_side(self, monkeypatch):
        """Cmd+M: from a local model, the most recent cloud one; from a cloud
        model, the most recent local one — `local:` counts as local."""
        from aish.cli import last_model_elsewhere, runs_locally

        monkeypatch.setenv("GEMINI_API_KEY", "k")
        monkeypatch.setenv("AISH_LOCAL_URL", "http://127.0.0.1:1/v1")
        listed = [("qwen3:8b", "local · 5 GB"), ("llama3:8b", "local · 5 GB")]
        used = [
            "qwen3:8b", "gemini:gemini-3.5-pro", "local:mlx/x", "llama3:8b", "gemini:older",
        ]
        assert last_model_elsewhere(iter(used), listed, "llama3:8b") == "gemini:gemini-3.5-pro"
        assert last_model_elsewhere(iter(used), listed, "gemini:gemini-3.5-pro") == "qwen3:8b"
        assert runs_locally("local:mlx/x") and runs_locally("qwen3:8b")
        assert not runs_locally("gemini") and not runs_locally("claude-max")

    def test_toggle_skips_what_the_picker_could_not_switch_to(self, monkeypatch):
        """The same Recent rules as the picker: an uninstalled Ollama model and
        claude-max are passed over; nothing left on the other side is None."""
        from aish.cli import last_model_elsewhere

        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        used = ["claude-max", "gemini:gemini-3.5-pro", "qwen3:14b", "qwen3:8b"]
        listed = [("qwen3:8b", "local · 5 GB")]
        assert last_model_elsewhere(iter(used), listed, "claude-max") == "qwen3:8b"
        assert last_model_elsewhere(iter(used), listed, "qwen3:8b") is None

    def test_available_models_includes_fetched_catalog(self, tmp_path, monkeypatch):
        import sys
        from types import SimpleNamespace

        import aish.cli as cli

        def boom():
            raise ConnectionError("ollama not running")

        monkeypatch.setitem(sys.modules, "ollama", SimpleNamespace(list=boom))
        monkeypatch.setattr(
            cli, "cloud_model_catalog", lambda _s: {"gemini": ["gemini-3.5-pro"]}
        )
        agent = SimpleNamespace(model="gemini-3.5-pro", provider="gemini")
        models = dict(cli.available_models(agent, tmp_path))
        assert "gemini:gemini-3.5-pro" in models
        assert "current" in models["gemini:gemini-3.5-pro"]

    def test_model_no_arg_opens_picker_and_switches(self, tmp_path, capsys, monkeypatch):
        import aish.cli as cli
        from aish.agent import Agent
        from aish.cli import LogRef, handle_slash
        from aish.session import SessionLog

        agent = Agent(model="old", approve=lambda _c: None, client_chat=lambda **_k: None)
        logref = LogRef(SessionLog.new(tmp_path))
        monkeypatch.setattr(
            cli, "available_models", lambda _a, _s=None: [("qwen3:8b", "local · 5 GB")]
        )

        class FakeBox:
            def pick(self, search, initial="", render=str):
                assert "qwen3:8b" in render(search("")[0])
                return search("")[0]

        monkeypatch.setattr(cli, "_box", FakeBox())
        handle_slash("/model", agent, logref, tmp_path)
        assert agent.model == "qwen3:8b"
        assert "switched" in capsys.readouterr().out

    def test_model_picker_cancel_keeps_model(self, tmp_path, capsys, monkeypatch):
        import aish.cli as cli
        from aish.agent import Agent
        from aish.cli import LogRef, handle_slash
        from aish.session import SessionLog

        agent = Agent(model="old", approve=lambda _c: None, client_chat=lambda **_k: None)
        logref = LogRef(SessionLog.new(tmp_path))
        monkeypatch.setattr(
            cli, "available_models", lambda _a, _s=None: [("qwen3:8b", "local")]
        )
        monkeypatch.setattr(
            cli,
            "_box",
            type("Box", (), {"pick": lambda self, s, initial="", render=str: None})(),
        )
        handle_slash("/model", agent, logref, tmp_path)
        assert agent.model == "old"
        assert "cancelled" in capsys.readouterr().out


class TestModelAndJobs:
    def test_model_switch(self, tmp_path, capsys):
        from aish.agent import Agent
        from aish.cli import LogRef, handle_slash
        from aish.session import SessionLog

        agent = Agent(model="old", approve=lambda _c: None, client_chat=lambda **_k: None)
        logref = LogRef(SessionLog.new(tmp_path))
        handle_slash("/model qwen3:8b", agent, logref, tmp_path)
        assert agent.model == "qwen3:8b"
        handle_slash("/model", agent, logref, tmp_path)
        assert "qwen3:8b" in capsys.readouterr().out

    def test_jobs_empty(self, tmp_path, capsys, monkeypatch):
        from aish import tools
        from aish.agent import Agent
        from aish.cli import LogRef, handle_slash
        from aish.session import SessionLog

        monkeypatch.setattr(tools, "JOBS", [])
        agent = Agent(model="m", approve=lambda _c: None, client_chat=lambda **_k: None)
        handle_slash("/jobs", agent, LogRef(SessionLog.new(tmp_path)), tmp_path)
        assert "no background jobs" in capsys.readouterr().out


def test_lessons_surface_in_memory_index_not_bulk_context(tmp_path, monkeypatch):
    """Lessons are no longer dumped wholesale into the prompt: they reach the
    model through the capped Memory index (and recall) instead."""
    from aish.cli import load_context_files
    from aish.skills import knowledge_index

    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "no-home")
    lessons = tmp_path / "lessons.md"
    lessons.write_text("- macOS ps: ps aux -m\n")
    assert load_context_files(str(tmp_path)) == []
    index = knowledge_index(str(tmp_path), lessons)
    assert "Memory" in index
    assert "ps aux -m" in index


def test_darwin_note_names_bsd_and_read_docs():
    """The BSD trap list (ps --sort, sed -i '', date -d) left the core with
    H3 (#444): it rode every call for the tasks that run a command. What stays
    is the userland family and the tool that checks a flag; a usage error now
    draws its own read_docs note on the failed result."""
    import sys

    from aish.agent import system_prompt

    if sys.platform == "darwin":
        assert "This Mac has BSD userland: when unsure of a flag, read_docs(" in system_prompt()


class TestLiveTimer:
    def test_paints_immediately_and_erases_on_stop(self, capsys):
        from aish.cli import LiveTimer

        timer = LiveTimer()
        timer.start("thinking")
        timer.stop()
        out = capsys.readouterr().out
        assert "✻ thinking… 0s" in out
        assert out.endswith("\r\033[K")  # line erased: safe to print after stop()

    def test_stop_is_idempotent_and_start_replaces(self, capsys):
        from aish.cli import LiveTimer

        timer = LiveTimer()
        timer.stop()  # no-op before any start
        timer.start("web_search")
        timer.start("read_url")  # implicit stop of the previous phase
        timer.stop()
        timer.stop()
        out = capsys.readouterr().out
        assert "✻ web_search… 0s" in out
        assert "✻ read_url… 0s" in out

    def test_token_count_appears_after_add_tokens(self, capsys):
        from aish.cli import LiveTimer

        timer = LiveTimer()
        timer.start("thinking")
        timer.add_tokens(8100)
        timer._paint()  # deterministic repaint; the ticker thread does this every 0.25s
        timer.stop()
        out = capsys.readouterr().out
        assert "✻ thinking… 0s · ↓ 8.1k tokens" in out

    def test_println_erases_ticker_frame_first(self, capsys):
        from aish.cli import LiveTimer

        timer = LiveTimer()
        timer.start("2 parallel lookups")
        timer.println("  ✓ web_search 2.8s")
        timer.stop()
        out = capsys.readouterr().out
        assert "\r\033[K  ✓ web_search 2.8s\n" in out  # never glued to the ✻ frame


class TestModelSave:
    def _agent(self):
        from types import SimpleNamespace

        from aish.agent import Agent

        agent = Agent(model="old", approve=lambda _c: None, client_chat=lambda **_k: None)
        return agent, SimpleNamespace

    def test_save_creates_config_file(self, tmp_path):
        import tomllib

        from aish.cli import save_default_model

        config = tmp_path / "sub" / "config.toml"
        assert save_default_model(config, "qwen3:8b") is None
        assert tomllib.loads(config.read_text())["model"] == "qwen3:8b"

    def test_save_replaces_line_keeps_comments_and_keys(self, tmp_path):
        import tomllib

        from aish.cli import save_default_model

        config = tmp_path / "config.toml"
        config.write_text(
            "# my config\n"
            'model = "old-model"  # old choice\n'
            "num_ctx = 8192\n"
            "[extras]\n"
            'model = "table-scoped, must survive"\n'
        )
        assert save_default_model(config, "gemini:gemini-3.5-pro") is None
        text = config.read_text()
        assert "# my config" in text
        assert "num_ctx = 8192" in text
        assert 'model = "table-scoped, must survive"' in text
        assert tomllib.loads(text)["model"] == "gemini:gemini-3.5-pro"

    def test_save_inserts_before_first_table(self, tmp_path):
        import tomllib

        from aish.cli import save_default_model

        config = tmp_path / "config.toml"
        config.write_text("num_ctx = 8192\n[extras]\nfoo = 1\n")
        assert save_default_model(config, "qwen3:8b") is None
        parsed = tomllib.loads(config.read_text())
        assert parsed["model"] == "qwen3:8b"
        assert parsed["extras"]["foo"] == 1

    def test_save_rejects_toml_breaking_name(self, tmp_path):
        from aish.cli import save_default_model

        config = tmp_path / "config.toml"
        error = save_default_model(config, 'bad"\nrogue = true')
        assert error is not None
        assert not config.exists()

    def test_model_spec_roundtrip(self):
        from types import SimpleNamespace

        from aish.cli import model_spec

        assert model_spec(SimpleNamespace(model="qwen3:8b", provider="ollama")) == "qwen3:8b"
        assert (
            model_spec(SimpleNamespace(model="gemini-3.5-pro", provider="gemini"))
            == "gemini:gemini-3.5-pro"
        )
        assert model_spec(SimpleNamespace(model="", provider="claude-max")) == "claude-max"

    def test_model_switch_and_save(self, tmp_path, capsys):
        import tomllib

        from aish.cli import LogRef, handle_slash
        from aish.session import SessionLog

        agent, _ = self._agent()
        logref = LogRef(SessionLog.new(tmp_path))
        config = tmp_path / "config.toml"
        handle_slash("/model qwen3:8b --save", agent, logref, tmp_path, config_path=config)
        assert agent.model == "qwen3:8b"
        assert tomllib.loads(config.read_text())["model"] == "qwen3:8b"
        assert "startup default" in capsys.readouterr().out

    def test_model_save_current_without_switch(self, tmp_path, capsys):
        import tomllib

        from aish.cli import LogRef, handle_slash
        from aish.session import SessionLog

        agent, _ = self._agent()
        logref = LogRef(SessionLog.new(tmp_path))
        config = tmp_path / "config.toml"
        handle_slash("/model --save", agent, logref, tmp_path, config_path=config)
        assert agent.model == "old"
        assert tomllib.loads(config.read_text())["model"] == "old"

    def test_model_unknown_flag_shows_usage(self, tmp_path, capsys):
        from aish.cli import LogRef, handle_slash
        from aish.session import SessionLog

        agent, _ = self._agent()
        logref = LogRef(SessionLog.new(tmp_path))
        handle_slash("/model qwen3:8b --bogus", agent, logref, tmp_path)
        assert agent.model == "old"
        assert "usage: /model" in capsys.readouterr().out

    def test_model_save_without_config_path_errors(self, tmp_path, capsys):
        from aish.cli import LogRef, handle_slash
        from aish.session import SessionLog

        agent, _ = self._agent()
        logref = LogRef(SessionLog.new(tmp_path))
        handle_slash("/model --save", agent, logref, tmp_path)
        assert "cannot save" in capsys.readouterr().out

    def test_failed_switch_does_not_save(self, tmp_path, capsys):
        from aish.cli import LogRef, handle_slash
        from aish.session import SessionLog

        agent, _ = self._agent()
        agent.provider = "claude-max"  # switching away is blocked in-session
        logref = LogRef(SessionLog.new(tmp_path))
        config = tmp_path / "config.toml"
        handle_slash("/model qwen3:8b --save", agent, logref, tmp_path, config_path=config)
        assert not config.exists()


class TestDefaultWorkspace:
    """Launching from $HOME must not make the whole home tree the session
    root — it re-anchors to ~/aish; every other launch dir is respected."""

    def _fake_home(self, tmp_path, monkeypatch):
        from pathlib import Path

        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: home)
        return home

    def test_home_launch_reanchors_to_aish_subdir(self, tmp_path, monkeypatch):
        from aish.cli import default_workspace

        home = self._fake_home(tmp_path, monkeypatch)
        assert default_workspace(str(home)) == str(home / "aish")
        assert (home / "aish").is_dir()  # created on first use

    def test_existing_workspace_is_reused(self, tmp_path, monkeypatch):
        from aish.cli import default_workspace

        home = self._fake_home(tmp_path, monkeypatch)
        (home / "aish").mkdir()
        assert default_workspace(str(home)) == str(home / "aish")

    def test_non_home_launch_dir_is_respected(self, tmp_path, monkeypatch):
        from aish.cli import default_workspace

        self._fake_home(tmp_path, monkeypatch)
        project = tmp_path / "project"
        project.mkdir()
        assert default_workspace(str(project)) == str(project)

    def test_subdir_of_home_is_respected(self, tmp_path, monkeypatch):
        from aish.cli import default_workspace

        home = self._fake_home(tmp_path, monkeypatch)
        sub = home / "dev"
        sub.mkdir()
        assert default_workspace(str(sub)) == str(sub)


class TestParseLearn:
    def test_learn_returns_distillation_prompt(self):
        from aish.cli import parse_learn

        prompt = parse_learn("/learn")
        assert prompt is not None
        assert "recall" in prompt and "skills" in prompt

    def test_hint_is_embedded(self):
        from aish.cli import parse_learn

        prompt = parse_learn("/learn the gh issue flow")
        assert "the gh issue flow" in prompt

    def test_lessons_hint_switches_to_migration(self, tmp_path):
        from aish.cli import parse_learn

        lessons = tmp_path / "lessons.md"
        prompt = parse_learn("/learn lessons", lessons)
        assert str(lessons) in prompt
        assert "lessons.md.bak" in prompt

    def test_prefix_resolves_and_other_commands_pass_through(self):
        from aish.cli import parse_learn

        assert parse_learn("/lea") is not None
        assert parse_learn("/resume") is None
        assert parse_learn("/model gemini") is None
        assert parse_learn("/feedback") is None  # feedback is not learn


class TestParseFeedback:
    def test_feedback_returns_flow_prompt(self):
        from aish.cli import parse_feedback

        prompt = parse_feedback("/feedback")
        assert prompt is not None
        assert "gh_issue" in prompt and "GitHub issue" in prompt
        assert "aish-reply://Create the issue" in prompt  # approval chip

    def test_initial_details_are_embedded(self):
        from aish.cli import parse_feedback

        prompt = parse_feedback("/feedback the dark mode toggle is broken")
        assert "the dark mode toggle is broken" in prompt

    def test_attachments_add_public_upload_consent_rules(self):
        # #130: with attachments the classic prompt orders the draft to list
        # the assets with per-file exclude chips — confirm/deselect happens
        # before anything is uploaded to the public release.
        from aish.cli import parse_feedback

        prompt = parse_feedback("/feedback broken", attachments=True)
        assert "PUBLIC GitHub release" in prompt
        assert "aish-reply://Exclude <name> from the issue" in prompt
        assert "asset workflow" in prompt

    def test_without_attachments_no_consent_section(self):
        # The CLI's plain /feedback has nothing to upload: no Attachments
        # section, no exclude chips, no upload instruction.
        from aish.cli import parse_feedback

        prompt = parse_feedback("/feedback broken")
        assert "Exclude <name>" not in prompt
        assert "asset workflow" not in prompt

    def test_block_flow_emits_aish_issue_block_not_gh_create(self):
        # Web text-only feedback (#110): the model emits an aish-issue block and
        # must NOT run gh issue create — the backend files it on confirm.
        from aish.cli import parse_feedback

        prompt = parse_feedback("/feedback broken", block_flow=True)
        assert "```aish-issue" in prompt
        assert "Do NOT run `gh issue create`" in prompt
        assert "aish-reply://Create the issue" not in prompt  # no old chip

    def test_prefix_resolves_and_other_commands_pass_through(self):
        from aish.cli import parse_feedback

        assert parse_feedback("/feed") is not None
        assert parse_feedback("/f") is not None  # unambiguous: only /feedback
        assert parse_feedback("/learn") is None
        assert parse_feedback("/model gemini") is None


class TestLaunchResume:
    """`aish --resume` at LAUNCH (cli.main), which had no test at all — so both
    "adopts the session's model" and "an explicit --model still wins" were
    implemented but unverified (#176). No model and no network: the backend is
    a stub and run_task never reaches one."""

    def launch(self, monkeypatch, tmp_path, argv, name_the_lists=True):
        import io
        import sys

        from aish import backends, cli
        from aish.agent import Agent

        state = tmp_path / "state"
        workdir = tmp_path / "work"
        for path in (state, workdir):
            path.mkdir(exist_ok=True)
        monkeypatch.chdir(workdir)
        monkeypatch.setenv("AISH_STATE_DIR", str(state))
        monkeypatch.setenv("AISH_CONFIG", str(tmp_path / "absent.toml"))
        if name_the_lists:
            monkeypatch.setenv("AISH_ALLOWLIST", str(tmp_path / "allow.txt"))
            monkeypatch.setenv("AISH_DENYLIST", str(tmp_path / "deny.txt"))
            monkeypatch.setenv("AISH_LESSONS", str(tmp_path / "lessons.md"))
        monkeypatch.delenv("AISH_MODEL", raising=False)
        monkeypatch.setattr(cli, "_box", None)  # no interactive picker…
        monkeypatch.setattr(sys, "stdin", io.StringIO())  # …piped: resume the latest
        monkeypatch.setattr(backends, "make_chat", self.fake_backend)
        monkeypatch.setattr(Agent, "run_task", lambda self, *a, **k: "done")
        monkeypatch.setattr(sys, "argv", ["aish", *argv])
        assert cli.main() == 0
        return state

    @staticmethod
    def fake_backend(spec):
        provider, _, name = spec.partition(":")
        if not name:  # bare Ollama model name
            return (lambda **_kw: None), "ollama", provider
        return (lambda **_kw: None), provider, name

    def recorded_session(self, tmp_path, spec):
        from aish.session import SessionLog

        state = tmp_path / "state"
        state.mkdir(exist_ok=True)
        log = SessionLog(state / "session-20260101-000000-000000.jsonl")
        log.model(spec)
        log.message({"role": "user", "content": "from january"})
        return log

    def test_adopts_the_recorded_model(self, tmp_path, monkeypatch, capsys):
        self.recorded_session(tmp_path, "gemini:gemini-3.5-flash")
        self.launch(monkeypatch, tmp_path, ["--resume", "carry", "on"])
        assert "model gemini:gemini-3.5-flash" in capsys.readouterr().out

    def test_explicit_model_beats_the_recorded_one(self, tmp_path, monkeypatch, capsys):
        self.recorded_session(tmp_path, "gemini:gemini-3.5-flash")
        self.launch(
            monkeypatch, tmp_path, ["--model", "openai:gpt-9", "--resume", "carry", "on"]
        )
        assert "model openai:gpt-9" in capsys.readouterr().out

    def test_abbreviated_model_flag_still_wins(self, tmp_path, monkeypatch, capsys):
        """argparse accepts abbreviations, so `--mo` IS an explicit --model. The
        old sys.argv string scan missed it and let the recorded model win."""
        self.recorded_session(tmp_path, "gemini:gemini-3.5-flash")
        self.launch(monkeypatch, tmp_path, ["--mo", "openai:gpt-9", "--resume", "carry", "on"])
        assert "model openai:gpt-9" in capsys.readouterr().out

    def test_without_the_flag_the_startup_default_is_used(self, tmp_path, monkeypatch, capsys):
        """No flag, no session to adopt from: the default still fills in — the
        SUPPRESS default must never leave args.model unset. No task, so this
        reaches the banner and then exits the REPL on end-of-input."""
        self.launch(monkeypatch, tmp_path, [])
        assert "model qwen3.6:35b-a3b" in capsys.readouterr().out

    def test_unnamed_lists_live_in_the_config_home_in_effect_now(self, tmp_path, monkeypatch):
        """A launch that names no list — every launch outside this harness —
        used to resolve `allow.txt` from a `Path.home()` bound at approval's
        IMPORT, which no tmp config home and no monkeypatch could move (#390).
        The `a` answer appends there, and an append is the one write the
        corpus guard cannot see. So the paths must follow the config home in
        effect NOW: conftest points AISH_CONFIG_HOME at a tmp dir, and that
        is where all three must resolve."""
        from aish import cli
        from aish.agent import Agent
        from aish.paths import DEFAULT_CONFIG_HOME, config_home

        # Observed where the launch HANDS them over — the approver gets the two
        # lists, the agent the lessons file (the usage notes that used to echo
        # all three are gone, H3 #444).
        seen: dict = {}
        real_make_approver = cli.make_approver
        real_init = Agent.__init__

        def record_approver(ask_all, allow_path, logref, deny_path, *a, **kw):
            seen.update(allow=allow_path, deny=deny_path)
            return real_make_approver(ask_all, allow_path, logref, deny_path, *a, **kw)

        def record_agent(agent, *a, **kw):
            seen["lessons"] = kw.get("lessons_path")
            real_init(agent, *a, **kw)

        monkeypatch.setattr(cli, "make_approver", record_approver)
        monkeypatch.setattr(Agent, "__init__", record_agent)
        self.launch(monkeypatch, tmp_path, [], name_the_lists=False)

        home = config_home()
        assert home != DEFAULT_CONFIG_HOME  # the suite is isolated, or nothing below means anything
        assert seen == {
            "allow": home / "allow.txt",
            "deny": home / "deny.txt",
            "lessons": home / "lessons.md",
        }


def test_suite_never_inherits_aish_env():
    """Exactly the AISH_* variables conftest sets on purpose are visible to a
    test, and nothing the developer's shell exported (#390). `main()` reads
    AISH_ALLOWLIST / AISH_DENYLIST / AISH_LESSONS / AISH_CONFIG / AISH_MODEL
    straight from the environment, so an exported value used to outrank every
    tmp-home fixture — and the allowlist is a file the `a` answer appends to.
    Pinned as an exact set: a new deliberate setter must be added here, and an
    inherited one fails here rather than in whichever test it silently steered.
    """
    import os

    visible = {name for name in os.environ if name.startswith("AISH_")}
    assert visible == {
        "AISH_CONFIG_HOME", "AISH_STATE_DIR", "AISH_NOTIFY", "AISH_OBJECTIVE", "AISH_OCR",
        "AISH_DOWNLOADS_DIR", "AISH_PAYNOTES", "AISH_MAILWATCH_IN_WEB", "AISH_MAIL_ACTUATE",
    }


# --- The gate says why (#252) ---------------------------------------------
#
# The terminal and the web card gate identically, so the terminal shows the
# same reason. Printed WHOLE: the reason in the incident is the second
# sentence, and every one-line summary of that narration stops before it.
INCIDENT_INTENT = (
    'I am going to open the "Faktury i platnosci" page in the browser again. '
    "This will let us see if there is any credit, overpayment, or adjusting "
    "transaction on the account balance that explains why the portal asks for "
    "354.56 while the PDF invoice itself shows 356.46."
)


def test_the_command_prompt_prints_the_reason(tmp_path, monkeypatch, capsys):
    approve = make_approver(
        False, tmp_path / "allow.txt", None, get_intent=lambda: INCIDENT_INTENT
    )
    scripted_input(monkeypatch, ["y"])
    approve("touch note.txt")
    printed = capsys.readouterr().out
    assert "aish says" in printed.lower()
    # The whole reason, not its first sentence.
    assert "credit, overpayment" in printed
    assert "356.46" in printed


def test_the_tool_prompt_prints_it_too(tmp_path, monkeypatch, capsys):
    approve_tool = make_tool_approver(None, get_intent=lambda: INCIDENT_INTENT)
    scripted_input(monkeypatch, ["y"])
    assert approve_tool("browse", {"url": "https://example.invalid/"}) is True
    assert "credit, overpayment" in capsys.readouterr().out


def test_an_owner_only_send_needs_no_terminal_prompt(monkeypatch, capsys):
    """#377: the terminal gives the same answer the web does — a mail that can
    reach nobody but the owner runs with no prompt. `input` is left unscripted
    on purpose: if the approver asks anything, the test errors rather than
    quietly consuming a scripted 'y' and passing for the wrong reason."""
    def refuse(_prompt=""):
        raise AssertionError("prompted for an owner-only send")
    monkeypatch.setattr(builtins, "input", refuse)
    approve_tool = make_tool_approver(None)
    verdict = approve_tool("gmail_send", {"to": "pawel@wenda.eu", "body": "hi"})
    # Not a bare True: the agent announces a cardless send itself, so the
    # approver says no card was drawn and which policy licensed it.
    assert isinstance(verdict, Licensed) and verdict.policy == recipients.OWNER_ONLY
    assert "auto-approved" in capsys.readouterr().out


def test_a_third_party_send_still_prompts_in_the_terminal(monkeypatch, capsys):
    approve_tool = make_tool_approver(None)
    scripted_input(monkeypatch, ["n"])
    assert approve_tool("gmail_send", {"to": "stranger@evil.com", "body": "hi"}) is False
    assert "run tool?" in capsys.readouterr().out


def test_a_silent_step_prints_no_empty_box(tmp_path, monkeypatch, capsys):
    """No reason means nothing extra on the prompt — a labelled blank line is
    noise in a terminal, where the missing line is itself legible."""
    approve = make_approver(False, tmp_path / "allow.txt", None, get_intent=lambda: "")
    scripted_input(monkeypatch, ["y"])
    approve("touch note.txt")
    assert "aish says" not in capsys.readouterr().out.lower()


def test_an_unwired_approver_still_works(tmp_path, monkeypatch):
    """get_intent is late-bound and optional — the CLI builds approvers before
    the agent exists, and every existing caller passes nothing."""
    approve = make_approver(False, tmp_path / "allow.txt", None)
    scripted_input(monkeypatch, ["y"])
    assert approve("touch note.txt") == "touch note.txt"


def test_every_prompt_kind_prints_the_reason(tmp_path, monkeypatch, capsys):
    """The terminal gates identically to the web, so it explains identically —
    on every kind of prompt, not just the two slice 1 covered."""
    plan = SimpleNamespace(
        is_new=False, target=tmp_path / "a.py", diff="+1", note="", rule="",
        rule_verb="", added=1, removed=0,
    )
    prompts = {
        "command": lambda: make_approver(
            False, tmp_path / "allow.txt", None, get_intent=lambda: INCIDENT_INTENT
        )("touch note.txt"),
        "tool": lambda: make_tool_approver(None, get_intent=lambda: INCIDENT_INTENT)(
            "browse", {"url": "https://example.invalid/"}
        ),
        "write": lambda: make_write_approver(None, lambda: INCIDENT_INTENT)(plan),
        "read": lambda: make_read_approver(None, get_intent=lambda: INCIDENT_INTENT)(
            "/etc/hosts"
        ),
        "import": lambda: make_import_approver(None, lambda: INCIDENT_INTENT)(
            "skill", "desc", [], [], [], "/dest"
        ),
    }
    for kind, ask in prompts.items():
        scripted_input(monkeypatch, ["y"])
        ask()
        printed = capsys.readouterr().out
        assert "aish says" in printed.lower(), f"the {kind} prompt gave no reason"
        assert "credit, overpayment" in printed, f"the {kind} prompt cut the reason"
