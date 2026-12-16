"""Stand-ins for `aish.sandbox`'s process-wide runner (epic #462).

The suite must not depend on the host: CI is Linux, where the real sandbox is
unavailable by construction, and on macOS a real run reads the system log for
most of a second per command. `tests/conftest.py` installs `PassThroughSandbox`
for every test, so a cardless command still runs (unconfined, as the suite has
always run it) and every test that drives one can see that it WAS routed
through the sandbox seam. Tests about the sandbox itself install their own:
`UnavailableSandbox` for the fail-closed paths, `RefusingSandbox` for the
refusal record, and the real `SeatbeltSandbox` under the `macos_sandbox` marker.
"""

from __future__ import annotations

import os

from aish import sandbox


class FakeConfinement:
    tier = "read_only"
    nonce = "fakenonce"
    started = 0.0

    def __init__(self, owner: PassThroughSandbox, report: sandbox.RefusalReport):
        self._owner = owner
        self._report = report
        self.paths = None

    def launch(self, command: str) -> tuple[list[str], dict[str, str]]:
        self._owner.launched.append(command)
        return ["/bin/sh", "-c", command], dict(os.environ)

    def refusals(self, exit_code: int | None = None) -> sandbox.RefusalReport:
        self._owner.read.append(exit_code)
        return self._report

    def describe(self) -> str:
        return "it could read this chat's folders (test stand-in)"


class FakeSkillConfinement(FakeConfinement):
    """A Tier S stand-in (epic #467 slice 2b): runs unconfined, says it is a
    skill confinement, and records the paths it was prepared with."""

    tier = "skill"

    def __init__(self, owner: PassThroughSandbox, report: sandbox.RefusalReport, prepared: dict):
        super().__init__(owner, report)
        self.prepared = prepared

    def describe(self) -> str:
        return "it could read its inputs (test stand-in)"


class FakeSubagentConfinement(FakeConfinement):
    """A subagent-tier stand-in (docs/subagents.md): runs unconfined, says it is
    a subagent confinement, and records what it was prepared with."""

    tier = "subagent"

    def __init__(self, owner: PassThroughSandbox, report: sandbox.RefusalReport, prepared: dict):
        super().__init__(owner, report)
        self.prepared = prepared
        self.subagent_paths = sandbox.SubagentPaths(
            roots=tuple(str(r) for r in prepared["roots"]), scratch=str(prepared["scratch"]),
            protected=(), git=prepared.get("git", ""),
        )
        self.git_unavailable = "" if self.subagent_paths.git else "test stand-in has no git"

    def describe(self) -> str:
        return "it could read this chat's folders (subagent test stand-in)"


class FakePluginConfinement(FakeConfinement):
    """A plugin-tier stand-in: runs unconfined with clean_env + explicit overrides."""

    tier = "plugin"

    def __init__(self, owner: PassThroughSandbox, report: sandbox.RefusalReport, prepared: dict):
        super().__init__(owner, report)
        self.prepared = prepared

    def launch_argv(self, argv, env_overrides=None):
        argv_list = list(argv)
        self._owner.plugin_launched.append(argv_list)
        env = sandbox.clean_env(str(self.prepared["scratch"]))
        os.makedirs(env["TMPDIR"], exist_ok=True)
        os.makedirs(env["XDG_CACHE_HOME"], exist_ok=True)
        path_val = sandbox._augmented_plugin_path(env.get("PATH"))
        venv_dir = self.prepared.get("venv_dir")
        if venv_dir:
            venv_bin = os.path.join(str(venv_dir), "bin")
            if os.path.isdir(venv_bin):
                path_val = os.pathsep.join([venv_bin, path_val])
        env["PATH"] = path_val
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        if env_overrides:
            env.update(env_overrides)
        return argv_list, env

    def describe(self) -> str:
        return "plugin test stand-in"


class FakeWorkspaceConfinement(FakeConfinement):
    """A workspace-tier stand-in: runs unconfined inside the isolated clone."""

    tier = "workspace"

    def __init__(self, owner: PassThroughSandbox, report: sandbox.RefusalReport, prepared: dict):
        super().__init__(owner, report)
        self.prepared = prepared

    def describe(self) -> str:
        return "workspace test stand-in"


class PassThroughSandbox:
    """Available; runs the command unconfined; records what went through it."""

    def __init__(self, report: sandbox.RefusalReport | None = None):
        self.launched: list[str] = []
        self.plugin_launched: list[list[str]] = []
        self.read: list[int | None] = []
        self.prepared: list[dict] = []
        self.skill_prepared: list[dict] = []
        self.subagent_prepared: list[dict] = []
        self.plugin_prepared: list[dict] = []
        self.workspace_prepared: list[dict] = []
        self.report = report if report is not None else sandbox.RefusalReport()

    def prepare(self, roots, scratch, protected=(), path_env=None, sealed=()):
        self.prepared.append(
            {"roots": list(roots), "scratch": scratch, "protected": list(protected)}
        )
        return FakeConfinement(self, self.report)

    def prepare_skill(self, scratch, skill, inputs=(), env="", interpreter="", prefix="",
                      path_env=None):
        prepared = {"scratch": scratch, "skill": skill, "inputs": list(inputs), "env": env,
                    "interpreter": interpreter, "prefix": prefix}
        self.skill_prepared.append(prepared)
        return FakeSkillConfinement(self, self.report, prepared)

    def prepare_subagent(self, roots, scratch, bin_dir, protected=(), sealed=(), path_env=None,
                       git=None):
        prepared = {"roots": list(roots), "scratch": scratch, "bin_dir": bin_dir,
                    "protected": list(protected), "sealed": list(sealed), "git": git or ""}
        self.subagent_prepared.append(prepared)
        return FakeSubagentConfinement(self, self.report, prepared)

    def prepare_plugin(
        self,
        tool_dir,
        scratch,
        *,
        cwd="",
        downloads_dir="",
        state_dir="",
        state_dir_writable=True,
        read_paths=(),
        read_literals=(),
        exempt_sensitive_literals=(),
        write_paths=(),
        protected=(),
        sealed=(),
        allow_network=False,
        exec_literals=(),
        venv_dir="",
        path_env=None,
        cache=False,
    ):
        prepared = {
            "tool_dir": tool_dir,
            "scratch": scratch,
            "cwd": cwd,
            "downloads_dir": downloads_dir,
            "state_dir": state_dir,
            "state_dir_writable": state_dir_writable,
            "read_paths": list(read_paths),
            "read_literals": list(read_literals),
            "exempt_sensitive_literals": list(exempt_sensitive_literals),
            "write_paths": list(write_paths),
            "protected": list(protected),
            "sealed": list(sealed),
            "allow_network": allow_network,
            "exec_literals": list(exec_literals),
            "venv_dir": venv_dir,
            "cache": cache,
        }
        self.plugin_prepared.append(prepared)
        return FakePluginConfinement(self, self.report, prepared)

    def prepare_workspace(self, work, scratch, root, protected=(), sealed=(), path_env=None):
        prepared = {
            "work": work,
            "scratch": scratch,
            "root": root,
            "protected": list(protected),
            "sealed": list(sealed),
        }
        self.workspace_prepared.append(prepared)
        return FakeWorkspaceConfinement(self, self.report, prepared)


class RefusingSandbox(PassThroughSandbox):
    """Available, and its log names one refusal for every run."""

    def __init__(self, refusal: sandbox.Refusal | None = None):
        refusal = refusal or sandbox.Refusal("sort", "file-write-data", "/etc/hosts")
        super().__init__(sandbox.RefusalReport(refusals=[refusal], seen=1))


class UnavailableSandbox:
    """What a Linux box, a missing sandbox-exec or a failed canary looks like."""

    def __init__(self, observed: str = "this machine runs linux, and aish's sandbox needs macOS"):
        self.observed = observed
        self.prepared = 0

    def prepare(self, roots, scratch, protected=(), path_env=None, sealed=()):
        self.prepared += 1
        return sandbox.Unavailable(self.observed)

    def prepare_skill(self, scratch, skill, inputs=(), env="", interpreter="", prefix="",
                      path_env=None):
        self.prepared += 1
        return sandbox.Unavailable(self.observed)

    def prepare_subagent(self, roots, scratch, bin_dir, protected=(), sealed=(), path_env=None,
                       git=None):
        self.prepared += 1
        return sandbox.Unavailable(self.observed)

    def prepare_plugin(self, *_args, **_kwargs):
        self.prepared += 1
        return sandbox.Unavailable(self.observed)

    def prepare_workspace(self, *_args, **_kwargs):
        self.prepared += 1
        return sandbox.Unavailable(self.observed)
