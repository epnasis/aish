"""Phase 1 tests for isolated Copy-on-Write workspace sandboxing and refusal latency (#462)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fake_sandbox import UnavailableSandbox
from test_agent import make_agent, model_says, tool_call, tool_messages
from test_claude_max import make_max_agent

from aish import agent as agent_module
from aish import paths, sandbox, server, workspace_sandbox

macos_sandbox = pytest.mark.skipif(
    sys.platform != "darwin", reason="macOS Seatbelt only"
)


def _init_project(tmp_path: Path) -> Path:
    proj = tmp_path / "project"
    proj.mkdir()
    (proj / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (proj / "drop.txt").write_text("remove me\n", encoding="utf-8")
    (proj / ".env").write_text("SECRET=hunter2\n", encoding="utf-8")
    (proj / ".git").mkdir()
    (proj / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    return proj


class TestWorkspaceSandbox:
    def test_enter_edit_test_and_apply_with_single_approval_card(self, tmp_path):
        proj = _init_project(tmp_path)
        write_cards = []
        cmd_cards = []

        def approve_write(plan):
            write_cards.append(plan)
            return True

        def approve_cmd(cmd):
            cmd_cards.append(cmd)
            return False

        agent, _chat = make_agent(
            [
                model_says(tool_calls=[tool_call("workspace", action="enter")]),
                model_says("done"),
            ],
            cwd=str(proj),
            state_dir=tmp_path / "state",
            approve=approve_cmd,
            approve_write=approve_write,
        )
        res = agent._dispatch("workspace", {"action": "enter"})
        assert "Isolated workspace active" in res
        ws = agent._workspace
        assert ws is not None and ws.active

        # Edits & new files inside the clone need no card and keep real files untouched.
        edit_res = agent._dispatch(
            "edit_file",
            {
                "path": str(ws.work / "app.py"),
                "old_str": "VALUE = 1",
                "new_str": "VALUE = 42",
            },
        )
        assert "Updated" in edit_res or "Edited" in edit_res or "app.py" in edit_res
        add_res = agent._dispatch(
            "write_file",
            {"path": str(ws.work / "helper.py"), "content": "OK = True\n"},
        )
        assert "helper.py" in add_res
        # Real project directory stays untouched.
        assert (proj / "app.py").read_text() == "VALUE = 1\n"
        assert not (proj / "helper.py").exists()
        assert write_cards == []

        # Commands execute inside the clone under WorkspaceConfinement with zero cmd card.
        cmd_res = agent._dispatch("run_command", {"command": "python3 -c 'print(42)'"})
        assert "42" in str(cmd_res)
        assert "[exit code: 0]" in str(cmd_res)
        assert cmd_cards == []
        assert len(ws.commands) == 1

        # Deleting a tracked file in the clone works too.
        (ws.work / "drop.txt").unlink()

        # One consolidated apply card shows multi-file diff + recorded commands.
        apply_res = agent._dispatch(
            "workspace", {"action": "apply", "summary": "Verified 42 output"}
        )
        assert "Applied 3 file(s)" in str(apply_res)
        assert len(write_cards) == 1
        card = write_cards[0]
        assert "Verified 42 output" in card.note
        assert "Workspace commands (1):" in card.note
        assert "+VALUE = 42" in card.diff
        assert "+OK = True" in card.diff
        assert "-remove me" in card.diff
        assert (proj / "app.py").read_text() == "VALUE = 42\n"
        assert (proj / "helper.py").read_text() == "OK = True\n"
        assert not (proj / "drop.txt").exists()
        assert agent._workspace is None

    def test_direct_edit_outside_clone_still_cards(self, tmp_path):
        proj = _init_project(tmp_path)
        write_cards = []
        agent, _ = make_agent(
            [model_says("ok")],
            cwd=str(proj),
            state_dir=tmp_path / "state",
            approve_write=lambda p: (write_cards.append(p), False)[1],
        )
        agent._dispatch("workspace", {"action": "enter"})
        out = agent._dispatch(
            "edit_file",
            {"path": str(proj / "app.py"), "old_str": "VALUE = 1", "new_str": "VALUE = 2"},
        )
        assert len(write_cards) == 1
        assert "denied" in str(out).lower() or "DENIED" in str(out)
        assert (proj / "app.py").read_text() == "VALUE = 1\n"

    def test_fences_block_git_and_sensitive_paths_inside_clone(self, tmp_path):
        proj = _init_project(tmp_path)
        agent, _ = make_agent([model_says("ok")], cwd=str(proj), state_dir=tmp_path / "state")
        agent._dispatch("workspace", {"action": "enter"})
        ws = agent._workspace
        assert ws is not None

        git_res = agent._dispatch(
            "write_file",
            {"path": str(ws.work / ".git" / "hooks" / "pre-commit"), "content": "echo pwn\n"},
        )
        assert "REFUSED" in str(git_res)
        env_res = agent._dispatch(
            "write_file", {"path": str(ws.work / ".env"), "content": "SECRET=hacked\n"}
        )
        assert "REFUSED" in str(env_res)

        # Even if a command in the clone alters .env or creates an escaping symlink, apply refuses.
        (ws.work / ".env").write_text("SECRET=changed\n", encoding="utf-8")
        (ws.work / "escape_link").symlink_to("/etc/passwd")
        plan = workspace_sandbox.build_apply_plan(ws)
        assert any("sensitive path" in e for e in plan.errors)
        assert any("escaping symlink" in e for e in plan.errors)
        apply_res = agent._dispatch("workspace", {"action": "apply"})
        assert "REFUSED" in str(apply_res)
        assert (proj / ".env").read_text() == "SECRET=hunter2\n"

    def test_fail_closed_when_sandbox_unavailable(self, tmp_path):
        proj = _init_project(tmp_path)
        agent, _ = make_agent([model_says("ok")], cwd=str(proj), state_dir=tmp_path / "state")
        agent._sandbox_runner = UnavailableSandbox("sandbox-exec missing")
        res = agent._dispatch("workspace", {"action": "enter"})
        assert "unavailable" in str(res).lower()
        assert agent._workspace is None

    def test_denied_and_held_apply_preserve_real_project_and_arm_gates(self, tmp_path):
        proj = _init_project(tmp_path)

        # Denied(comment) arms stop gate and leaves real project untouched.
        agent, _ = make_agent(
            [model_says("ok")],
            cwd=str(proj),
            state_dir=tmp_path / "state",
            approve_write=lambda _p: agent_module.Denied("split into two modules"),
        )
        agent._dispatch("workspace", {"action": "enter"})
        ws = agent._workspace
        assert ws is not None
        (ws.work / "app.py").write_text("VALUE = 99\n", encoding="utf-8")
        denied_res = agent._dispatch("workspace", {"action": "apply"})
        assert "split into two modules" in str(denied_res)
        assert agent._pending_comment_response is True
        assert (proj / "app.py").read_text() == "VALUE = 1\n"

        # Approved(comment) holds apply for adjustment.
        agent2, _ = make_agent(
            [model_says("ok")],
            cwd=str(proj),
            state_dir=tmp_path / "state2",
            approve_write=lambda _p: agent_module.Approved("rename helper first"),
        )
        agent2._dispatch("workspace", {"action": "enter"})
        ws2 = agent2._workspace
        assert ws2 is not None
        (ws2.work / "app.py").write_text("VALUE = 77\n", encoding="utf-8")
        held_res = agent2._dispatch("workspace", {"action": "apply"})
        assert "rename helper first" in str(held_res)
        assert agent2._pending_comment_response is False
        assert (proj / "app.py").read_text() == "VALUE = 1\n"

    def test_unapplied_reminder_drift_warning_and_reset_cleanup(self, tmp_path):
        proj = _init_project(tmp_path)
        agent, chat = make_agent(
            [
                model_says(tool_calls=[tool_call("workspace", action="enter")]),
                model_says(tool_calls=[
                    tool_call("write_file", path="{WORK}/new.txt", content="x\n")
                ]),
                model_says("done editing"),
            ],
            cwd=str(proj),
            state_dir=tmp_path / "state",
        )
        # Enter manually so we have exact path for the scripted model turn, then test reminder.
        agent._dispatch("workspace", {"action": "enter"})
        ws = agent._workspace
        assert ws is not None
        run_dir = ws.run_dir
        (ws.work / "app.py").write_text("VALUE = 5\n", encoding="utf-8")
        # External edit on real project while workspace is active triggers drift warning.
        (proj / "app.py").write_text("VALUE = 999\n", encoding="utf-8")
        plan = workspace_sandbox.build_apply_plan(ws)
        assert plan.changes[0].drift is True
        assert "modified in real project since clone started" in plan.note

        # Answering while workspace has unapplied changes adds explicit notice.
        agent2, _ = make_agent(
            [model_says("I updated app.py")],
            cwd=str(proj),
            state_dir=tmp_path / "state2",
        )
        agent2._dispatch("workspace", {"action": "enter"})
        ws2 = agent2._workspace
        assert ws2 is not None
        (ws2.work / "new.txt").write_text("hello\n", encoding="utf-8")
        answer = agent2.run_task("finish up")
        assert "unapplied file change(s)" in answer
        assert ws2.run_dir.exists()

        # Reset / rebase discards ephemeral workspace directory cleanly.
        agent2.reset()
        assert agent2._workspace is None
        assert not ws2.run_dir.exists()
        assert run_dir.exists()
        agent.reset()
        assert not run_dir.exists()

    def test_unattended_origin_refuses_workspace(self, tmp_path):
        proj = _init_project(tmp_path)
        agent, _ = make_agent(
            [model_says(tool_calls=[tool_call("workspace", action="enter")]), model_says("done")],
            cwd=str(proj),
            state_dir=tmp_path / "state",
            origin="trigger",
        )
        agent.run_task("try entering workspace")
        (out,) = tool_messages(agent.messages)
        assert "NOT EXECUTED" in out["content"]

    def test_read_failed_refusals_skips_blocking_reread_on_normal_miss(self):
        reads: list[str] = []

        class _FakeBox(sandbox.SeatbeltSandbox):
            def read_refusals(self, nonce: str, since: float) -> sandbox.RefusalReport:
                reads.append(nonce)
                return sandbox.RefusalReport()

        box = _FakeBox()
        conf = sandbox.Confinement("(version 1)", sandbox.ProfilePaths((), "/tmp/s", (), ()), box)
        with patch.object(sandbox.time, "sleep") as sleep_mock:
            # Normal exit 1 without EPERM/126/127 performs 1 read and zero sleep.
            sandbox.read_failed_refusals(conf, 1, "FAIL tests/test_foo.py\n[exit code: 1]")
            sleep_mock.assert_not_called()
            assert len(reads) == 1

            # Exit 126 or Operation not permitted performs delayed reread.
            sandbox.read_failed_refusals(
                conf, 126, "sh: /usr/bin/python: Operation not permitted\n[exit code: 126]"
            )
            sleep_mock.assert_called_once_with(sandbox.REREAD_DELAY_S)
            assert len(reads) == 3

    def test_create_app_schedules_permission_tightening_off_startup_path(self, tmp_path):
        state = tmp_path / "state"
        cfg = tmp_path / "cfg"
        old_cfg = os.environ.get("AISH_CONFIG_HOME")
        os.environ["AISH_CONFIG_HOME"] = str(cfg)
        try:
            with patch.object(
                paths, "tighten_private_tree", return_value=(0, 0)
            ) as tighten_mock:
                app = server.create_app(
                    model="qwen3:8b",
                    client_chat=lambda **_k: {"message": {"role": "assistant", "content": "ok"}},
                    cwd=str(tmp_path),
                    state_dir=state,
                )
                # Synchronous create_app only ensures top-level 0700 dirs; no recursive walk yet.
                tighten_mock.assert_not_called()
                assert (state.stat().st_mode & 0o777) == 0o700
                assert (cfg.stat().st_mode & 0o777) == 0o700
                app.state.server._tighten_private_trees()
                assert tighten_mock.call_count == 2
        finally:
            if old_cfg is None:
                os.environ.pop("AISH_CONFIG_HOME", None)
            else:
                os.environ["AISH_CONFIG_HOME"] = old_cfg

    def test_refuses_root_symlink_and_casefolded_git_bypass(self, tmp_path):
        proj = _init_project(tmp_path)
        (proj / ".git" / "hooks").mkdir(parents=True)
        (proj / "link_env").symlink_to(proj / ".env")
        (proj / "sub_hooks").symlink_to(proj / ".git" / "hooks")

        ws = workspace_sandbox.create_workspace(proj, tmp_path / "ws")
        # Replacing cloned symlinks inside work/ with regular files must be refused.
        (ws.work / "link_env").unlink()
        (ws.work / "link_env").write_text("SECRET=pwned\n", encoding="utf-8")
        (ws.work / "sub_hooks").unlink()
        (ws.work / "sub_hooks").mkdir()
        (ws.work / "sub_hooks" / "pre-commit").write_text("#!/bin/sh\necho pwn\n")
        # Casefolded .GIT directory created when .git didn't exist must be ignored during diffing.
        proj2 = tmp_path / "proj_nogit"
        proj2.mkdir()
        (proj2 / "ok.txt").write_text("hi\n", encoding="utf-8")
        ws2 = workspace_sandbox.create_workspace(proj2, tmp_path / "ws2")
        (ws2.work / ".GIT" / "hooks").mkdir(parents=True)
        (ws2.work / ".GIT" / "hooks" / "pre-commit").write_text("#!/bin/sh\necho pwn\n")
        plan2 = workspace_sandbox.build_apply_plan(ws2)
        assert not any(c.rel.lower().startswith(".git/") for c in plan2.changes)

        plan = workspace_sandbox.build_apply_plan(ws)
        assert not any(c.rel.lower().startswith(".git/") for c in plan.changes)
        assert any("symlink path" in e for e in plan.errors)
        assert (proj / ".env").read_text() == "SECRET=hunter2\n"

        # Direct commit_apply call with tampered FileChange also validates all entries upfront.
        bad_plan = workspace_sandbox.WorkspaceApplyPlan(
            session=ws,
            target=proj,
            changes=(
                workspace_sandbox.FileChange("app.py", "modify", "", 1, 0, b"OK = 1\n", 0o644),
                workspace_sandbox.FileChange(
                    ".GIT/hooks/pre-commit", "add", "", 1, 0, b"pwn", 0o755
                ),
            ),
            diff="",
            added=2,
            removed=0,
            note="",
        )
        with pytest.raises(ValueError):
            workspace_sandbox.commit_apply(bad_plan)
        assert (proj / "app.py").read_text() == "VALUE = 1\n"

    def test_workspace_policy_never_opens_usr_bin_exec_trees(self):
        exec_list = (
            *sandbox.exec_allow_list(["ls", "cat"], "/usr/bin:/bin"),
            *sandbox.workspace_exec_allow_list(
                sandbox.WORKSPACE_TOOLCHAIN_PROGRAMS, "/usr/bin:/bin"
            ),
        )
        policy = sandbox.workspace_policy(
            sandbox.workspace_paths("/tmp/work", "/tmp/scratch", "/tmp/root"),
            exec_list,
        )
        assert "/usr/bin" not in policy.exec_trees
        assert "/usr/local/bin" not in policy.exec_trees

    def test_workspace_env_strips_ambient_foreign_venv(self, tmp_path):
        foreign_venv = tmp_path / "foreign" / ".venv"
        (foreign_venv / "bin").mkdir(parents=True)
        (foreign_venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
        work = tmp_path / "work"
        work_venv = work / ".venv"
        (work_venv / "bin").mkdir(parents=True)
        (work_venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
        wp = sandbox.WorkspacePaths(
            work=str(work),
            scratch=str(tmp_path / "scratch"),
            root=str(tmp_path / "root"),
            venv_dir=str(work_venv.resolve()),
        )
        env = sandbox.workspace_env_vars(
            wp,
            {
                "PATH": f"{foreign_venv / 'bin'}:/usr/bin:/bin",
                "VIRTUAL_ENV": str(foreign_venv),
            },
        )
        assert str(foreign_venv / "bin") not in env["PATH"].split(":")
        assert str(work_venv.resolve() / "bin") in env["PATH"].split(":")
        assert env["VIRTUAL_ENV"] == str(work_venv.resolve())

        wp_no_venv = sandbox.WorkspacePaths(
            work=str(tmp_path / "work2"),
            scratch=str(tmp_path / "scratch2"),
            root=str(tmp_path / "root2"),
        )
        env2 = sandbox.workspace_env_vars(
            wp_no_venv,
            {
                "PATH": f"{foreign_venv / 'bin'}:/usr/bin:/bin",
                "VIRTUAL_ENV": str(foreign_venv),
            },
        )
        assert str(foreign_venv / "bin") not in env2["PATH"].split(":")
        assert "VIRTUAL_ENV" not in env2

    def test_refuses_recursive_self_clone_and_enforces_private_mode(self, tmp_path):
        proj = _init_project(tmp_path)
        state = proj / "nested_state"
        agent, _ = make_agent(
            [model_says("ok")],
            cwd=str(proj),
            state_dir=state,
            current_session=lambda: state / "chat-1.jsonl",
        )
        res = agent._dispatch("workspace", {"action": "enter"})
        assert "REFUSED" in str(res)
        assert agent._workspace is None

        ws_parent = tmp_path / "private_ws"
        ws = workspace_sandbox.create_workspace(proj, ws_parent)
        assert (ws_parent.stat().st_mode & 0o777) == 0o700
        assert (ws.run_dir.stat().st_mode & 0o777) == 0o700
        assert (ws.scratch.stat().st_mode & 0o777) == 0o700
        assert not (state / "workspaces").exists()

    def test_claude_max_workspace_reset_and_unapplied_notice(self, monkeypatch, tmp_path):
        proj = _init_project(tmp_path)
        max_agent, fake = make_max_agent(monkeypatch, tmp_path, cwd=str(proj))

        async def _done(_sdk):
            return "done editing"

        fake.scripts.append(_done)
        max_agent.inner._dispatch("workspace", {"action": "enter"})
        ws = max_agent.inner._workspace
        assert ws is not None and ws.active
        run_dir = ws.run_dir
        (ws.work / "app.py").write_text("VALUE = 100\n", encoding="utf-8")

        answer = max_agent.run_task("finish")
        assert "unapplied file change(s)" in answer
        max_agent.reset()
        assert max_agent.inner._workspace is None
        assert not run_dir.exists()

    def test_chat_workspaces_orphan_pruning_and_l7_gate_outcomes(self, tmp_path):
        proj = _init_project(tmp_path)
        state = tmp_path / "state"
        agent, _ = make_agent(
            [model_says("ok")],
            cwd=str(proj),
            state_dir=state,
            approve_write=None,
        )
        agent._dispatch("workspace", {"action": "enter"})
        ws = agent._workspace
        assert ws is not None
        (ws.work / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        # apply without an approve_write handler fails closed via _gate_outcome.
        no_approver = agent._dispatch("workspace", {"action": "apply"})
        assert "no write approver" in str(no_approver).lower()
        assert getattr(no_approver, "meta", {}).get("status") == "failed"

        # Orphan workspace directory under state/workspaces/ is pruned when session log is absent.
        orphan = agent_module.chat_workspaces_dir(state, "20260101-deadbeef.jsonl")
        orphan.mkdir(parents=True)
        (orphan / "dummy.txt").write_text("x", encoding="utf-8")
        pruned = agent_module.prune_chat_workspaces(state)
        assert orphan in pruned and not orphan.exists()


@macos_sandbox
class TestRealWorkspaceProfile:
    """Real Seatbelt enforcement for the isolated Workspace Sandbox on macOS."""

    def test_real_workspace_isolates_root_secrets_network_and_runs_python(self, tmp_path):
        root = _init_project(tmp_path)
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("topsecret\n", encoding="utf-8")

        ws = workspace_sandbox.create_workspace(root, tmp_path / "workspaces")
        confinement = sandbox.SeatbeltSandbox().prepare_workspace(
            ws.work,
            ws.scratch,
            root,
            protected=[tmp_path / "state", tmp_path / "cfg"],
        )
        assert confinement, getattr(confinement, "observed", confinement)

        def run(cmd: str) -> subprocess.CompletedProcess[str]:
            argv, env = confinement.launch(cmd)
            return subprocess.run(
                argv,
                env=env,
                cwd=ws.work,
                capture_output=True,
                text=True,
                start_new_session=True,
                timeout=20,
            )

        # Writes inside work + Python toolchain succeed.
        ok = run("python3 -c 'open(\"worked.txt\", \"w\").write(\"ok\")'")
        assert ok.returncode == 0, ok.stderr
        assert (ws.work / "worked.txt").read_text() == "ok"
        assert not (root / "worked.txt").exists()

        # Writing to real project root or outside temp is refused by the kernel.
        w_root = run(f"touch {root / 'pwned'}")
        assert w_root.returncode != 0
        assert not (root / "pwned").exists()

        w_out = run(f"touch {outside / 'pwned'}")
        assert w_out.returncode != 0
        assert not (outside / "pwned").exists()

        # Reading real project root, outside directory, or .env inside clone is refused.
        r_root = run(f"cat {root / 'app.py'}")
        assert r_root.returncode != 0
        r_out = run(f"cat {outside / 'secret.txt'}")
        assert r_out.returncode != 0
        r_env = run("cat .env")
        assert r_env.returncode != 0
        assert "hunter2" not in r_env.stdout

        # Outbound network and /usr/bin/env are refused by the kernel.
        net = run("python3 -c 'import socket; socket.create_connection((\"1.1.1.1\", 443), 1)'")
        assert net.returncode != 0
        env_exec = run("/usr/bin/env true")
        assert env_exec.returncode != 0
