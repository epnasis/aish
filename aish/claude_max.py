"""Claude-subscription backend: aish's brain runs through the Claude Agent SDK.

`--model claude-max[:opus|sonnet|<model-id>]` routes tasks through the local
`claude` CLI's login, so usage draws on a Claude Pro/Max subscription instead
of per-token API billing (Anthropic officially supports Agent SDK usage on
those plans).

The SDK normally supplies the whole Claude Code harness; here it is stripped
to bare inference: `tools=[]` removes every built-in tool (Read/Write/Bash/…)
and aish's own tools are re-exposed as in-process MCP tools whose handlers
call the same dispatch path the local Agent uses — so command approval, the
denylist, and file-diff review all still gate every action.

Unlike the chat backends this cannot be a `client_chat`: the SDK owns the
agent loop. ClaudeMaxAgent therefore mirrors the parts of Agent's surface the
CLI drives (run_task, run_user_command, reset, cwd, model, provider) and keeps
multi-turn context by resuming the SDK session id between tasks.
"""

import asyncio
import os
import threading
from functools import partial
from typing import Any

from . import provenance, tools
from .agent import (
    KEPT_OUTSIDE,
    RULES_REMINDER,
    Agent,
    ModelUnavailable,
    compose_system_content,
    format_secs,
    identity_context,
    outside_note,
)
from .session import harness_step

# Opens with aish's note marker, so the log can tell it apart from words the
# owner typed (`session.synthetic_kind`) and the trace draws it as aish's.
SESSION_NOTE = (
    "[aish: the user ran `{command}` directly; output:]\n{output}"
)


class ClaudeMaxAgent:
    provider = "claude-max"

    def __init__(
        self,
        model: str = "",
        approve=None,
        approve_write=None,
        approve_read=None,
        approve_tool=None,
        approve_import=None,
        echo=lambda _t: None,
        stream=None,
        max_steps: int = 25,
        cwd: str | None = None,
        context: str = "",
        on_message=None,
        on_token=None,
        on_delivered=None,
        on_step=None,
        on_command_start=None,
        on_command_end=None,
        step_log=None,
        command_log=None,
        job_log_dir=None,
        lessons_path=None,
        status=None,
        state_dir=None,
        current_session=None,
        state_log=None,
        on_state=None,
        check_pending_cwd=None,
        check_pending_messages=None,
        semantic=None,
        aliases=None,
        origin: str = "user",
    ):
        # NO **kwargs sink here, deliberately (#178 P0-4): every capability an
        # entry point passes must be either kept on this wrapper or forwarded
        # to the inner Agent — an unknown kwarg is a wiring bug and must raise
        # TypeError, not silently no-op a feature for claude-max sessions only.
        #
        # The inner Agent supplies tool dispatch (approval, denylist, file
        # diffs, cd tracking); its chat client is never invoked. Workspace
        # sinks flow to it so /cd + dir-trust persist and emit for claude-max
        # too (rebase/add_root/trust_root all delegate to the inner Agent), the
        # trace/command sinks so a claude-max session logs + renders the same
        # activity trace as every other backend, and the tool/import approvers
        # so plugin tools and skill imports gate identically. on_message stays
        # on this wrapper (display history is claude-max's own; the inner Agent
        # never appends conversation turns), and status drives the SDK loop's
        # "thinking" only — forwarding it would let a tool dispatch stop() the
        # still-running task status.
        self.inner = Agent(
            model="unused",
            approve=approve or (lambda _c: None),
            approve_write=approve_write or (lambda _p: False),
            approve_read=approve_read or (lambda _p, _r: True),
            approve_tool=approve_tool,
            approve_import=approve_import,
            echo=echo,
            stream=stream,
            client_chat=self._never_called,
            cwd=cwd,
            on_step=on_step,
            on_command_start=on_command_start,
            on_command_end=on_command_end,
            step_log=step_log,
            command_log=command_log,
            job_log_dir=job_log_dir,
            lessons_path=lessons_path,
            state_dir=state_dir,
            current_session=current_session,
            state_log=state_log,
            on_state=on_state,
            # Inert under claude-max (the SDK owns the loop, so the inner
            # run_task that polls these never runs) but forwarded so the
            # wrapper keeps zero capability state of its own.
            check_pending_cwd=check_pending_cwd,
            check_pending_messages=check_pending_messages,
            semantic=semantic,
            aliases=aliases,
            # Every origin-scoped gate lives in the inner Agent's _dispatch,
            # which _locked_dispatch is the single path to — so forwarding the
            # session's origin is what makes the egress gate (#178 P0-2) and the
            # knowledge-write gate (#196) hold on this backend too. The server
            # has always passed origin= here; without the parameter the whole
            # constructor raised TypeError, so no claude-max web session
            # survived construction at all.
            origin=origin,
        )
        # The wrapper's `provider` is a class attribute; the INNER agent's
        # defaults to "ollama" and nothing overwrote it. That matters since
        # #192, because the inner agent sizes plugin-output truncation from its
        # own provider — leaving it would cap a Claude session as if it were a
        # 32k local one, which is precisely the "cap describing a window that
        # is not the one in use" this phase exists to remove.
        self.inner.provider = self.provider
        self.model = model  # "" = the claude CLI's configured default
        self.echo = echo
        self.max_steps = max_steps
        self.on_message = on_message
        self.on_token = on_token
        # Narration (#212) is emitted by whichever loop is running, and here
        # that is the SDK's — so this sink stays on the wrapper, like
        # on_message and on_token, rather than being forwarded to an inner
        # run_task that never runs.
        self.on_delivered = on_delivered
        self.status = status
        self.base_context = context
        self.messages: list[dict] = []  # display-only history (replay/logs)
        self._session_id: str | None = None
        # (source, text): what aish will put in front of the next prompt.
        self._pending_notes: list[tuple[str, str]] = []
        # Notes already recorded by `present`, still owed to the SDK's next prompt.
        self._recorded_unsent: list[str] = []
        # The SDK may run tool handlers concurrently; the inner Agent is not
        # thread-safe (_run_meta, _pending_skill_reads, cwd) and two approval
        # prompts must never interleave — every entry into it serializes here.
        self._dispatch_lock = threading.Lock()
        self._sdk = self._load_sdk()
        self._tool_defs = self._current_tool_defs()
        self._server, self._tool_names = self._build_server(self._tool_defs)

    # ------------------------------------------------------------ plumbing

    @staticmethod
    def _never_called(**_kwargs):
        raise AssertionError("claude-max drives the SDK loop; no chat client")

    @property
    def cwd(self) -> str:
        return self.inner.cwd

    @property
    def scratch_dir(self):
        return self.inner.scratch_dir

    @property
    def plugin_env(self) -> dict[str, str]:
        # The inner Agent runs plugin tools (`_locked_dispatch`), so the
        # owner's browser UA the server stamps here must land on ITS dict.
        return self.inner.plugin_env

    def close(self) -> None:
        self.inner.close()

    def current_context_fill(self) -> dict | None:
        return self.inner.current_context_fill()

    @property
    def roots(self):
        return self.inner.roots

    @property
    def session_prefixes(self):
        return self.inner.session_prefixes

    @property
    def aliases(self):
        return self.inner.aliases

    @property
    def lessons_path(self):
        return self.inner.lessons_path

    @property
    def objective_source(self):
        return self.inner.objective_source

    @objective_source.setter
    def objective_source(self, source) -> None:
        # Held on the inner Agent for symmetry with every other entry point.
        # claude-max composes no per-task reminder (its SDK owns the loop), so
        # the objective is not shown to the model here (#432).
        self.inner.objective_source = source

    # The plan (#433). Its tool runs here like any — the SDK routes it through
    # `_locked_dispatch` into the inner `_dispatch` — so the inner Agent reads
    # the log and announces revisions. There is no per-task reminder on this
    # backend, so the plan reaches the model only through the tool's results.
    @property
    def plan_records(self):
        return self.inner.plan_records

    @plan_records.setter
    def plan_records(self, source) -> None:
        self.inner.plan_records = source

    @property
    def on_plan(self):
        return self.inner.on_plan

    @on_plan.setter
    def on_plan(self, callback) -> None:
        self.inner.on_plan = callback

    @property
    def task_from_owner(self) -> bool:
        return self.inner.task_from_owner

    @task_from_owner.setter
    def task_from_owner(self, value: bool) -> None:
        # The case verbs read it on the inner agent, whose `_dispatch` runs
        # every native tool here too.
        self.inner.task_from_owner = value

    @property
    def plan_owner_changed(self):
        return self.inner.plan_owner_changed

    @property
    def browse_key(self) -> str:
        # The inner Agent is what dispatches `browse`, so its BrowseView holds
        # the tab this chat is driving — and the live watch (#289 slice 2) has
        # to be able to find it here too, or watching a claude-max chat would
        # fail with an AttributeError the watcher swallows as "stop watching".
        return self.inner.browse_key

    def rebase(self, target: str) -> str:
        result = self.inner.rebase(target)
        if not result.startswith("ERROR"):
            self._pending_notes.append((
                "cd",
                f"[I moved the session to {self.cwd} with /cd — this directory "
                "is the project now]",
            ))
        return result

    def add_root(self, target: str) -> str:
        result = self.inner.add_root(target)
        if result.startswith("[added"):
            self._pending_notes.append((
                "add_dir",
                f"[I added {self.roots[-1]} as a session root with /add-dir — "
                "you may work there too]",
            ))
        return result

    def trust_root(self, target: str) -> str:
        return self.inner.trust_root(target)

    def turn_intent(self) -> str:
        # The approvers read this off whichever agent the session holds (#252),
        # and this class delegates by hand — an omission here is not a missing
        # reason on the card, it is an AttributeError inside the gate on every
        # approval this backend ever shows.
        return self.inner.turn_intent()

    def card_offer(self):
        # Hand-forwarded like `asking_gate` (#467 slice 2c). Missing, every
        # tool card on this backend would raise inside the approver; the
        # backend never reaches the one card that offers anything, because
        # use_skill is refused on claude-max before its card.
        return self.inner.card_offer()

    def asking_gate(self) -> str:
        # Same seam, same hazard, one line lower (#295 M3): the gates run on
        # the inner agent because `_locked_dispatch` routes through it, so that
        # is the object that knows who is asking. Missing here, this backend's
        # approvals would record no gate at all — #311's lesson, which is that a
        # seam `server.py` appears to cover generically covers it only where it
        # is forwarded by hand.
        return self.inner.asking_gate()

    def shell_card_reason(self) -> str:
        # The same hand-forwarded seam (epic #462): the shell gate runs on the
        # inner agent, which is the one that knows its sandbox needs a card.
        return self.inner.shell_card_reason()

    def restore_workspace(self, cwd: str | None, trusted: list[str]) -> None:
        self.inner.restore_workspace(cwd, trusted)

    def resume_turns(self, last: int) -> None:
        # The turn counter lives on the inner agent for the same reason the
        # rest of this state does: _locked_dispatch routes through it, so it is
        # the thing that stamps the records.
        self.inner.resume_turns(last)

    def restore_opened_links(self, calls: list[tuple[dict, int]]) -> None:
        # Same reason as resume_turns: the ledger lives on the inner agent
        # because _locked_dispatch routes through it, so that is the object
        # whose verify pass reads it.
        self.inner.restore_opened_links(calls)

    def restore_site_grants(self, hosts: list[str]) -> None:
        # Same reason as restore_opened_links: the gate runs on the inner agent
        # because _locked_dispatch routes through it, so that is the object
        # whose `_approved_sites` decides.
        self.inner.restore_site_grants(hosts)

    def restore_egress_vouches(self, hosts: list[str]) -> None:
        # Delegated by hand like every line above it, and #311 is why that
        # sentence is worth writing down: this backend owns its own loop, so a
        # seam server.py appears to cover generically covers it only if it is
        # forwarded here. An omission is not a slower gate, it is the owner
        # answering the same egress card again on every claude-max chat.
        self.inner.restore_egress_vouches(hosts)

    @staticmethod
    def _load_sdk():
        try:
            import claude_agent_sdk
        except ModuleNotFoundError as exc:
            raise ModelUnavailable(
                "the 'claude-agent-sdk' package is missing — reinstall aish "
                "(uv tool install --force --reinstall /path/to/aish)"
            ) from exc
        return claude_agent_sdk

    def _current_tool_defs(self) -> list[dict]:
        """Native tools plus discovered plugin tools (TOOL.md), exactly the set
        Agent._chat_turn exposes — mutating plugin tools appear only when a
        tool approver is wired (fail-closed in dispatch either way)."""
        self.inner._refresh_plugin_tools()
        return self.inner._full_menu()

    def _refresh_server(self) -> None:
        """Rebuild the SDK MCP server when the exposed tool set moved (a
        create_tool or a TOOL.md dropped mid-session shows up next task)."""
        defs = self._current_tool_defs()
        if defs != self._tool_defs:
            self._tool_defs = defs
            self._server, self._tool_names = self._build_server(defs)

    def _locked_dispatch(self, name: str, args: dict) -> str:
        """The single execution path for SDK tool calls: serialized entry into
        the inner Agent, routed through _call_result so the same trace steps
        (tool_start/tool) are emitted and exceptions are contained exactly as
        in the native loop."""
        with self._dispatch_lock:
            return self.inner._call_result(
                name,
                partial(self.inner._timed, partial(self.inner._dispatch, name, args)),
                args=args,
            )

    def _build_server(self, defs: list[dict]):
        sdk = self._sdk
        sdk_tools = []
        names = []

        def make_handler(name: str):
            async def handler(args: dict[str, Any]):
                # Tool handlers run on the SDK's event loop; aish approval
                # prompts block on stdin, so push them to a worker thread.
                try:
                    result = await asyncio.to_thread(
                        self._locked_dispatch, name, args or {}
                    )
                except Exception as exc:  # noqa: BLE001 — never kill the loop
                    result = f"ERROR: tool '{name}' failed internally: {exc!r}"
                    self.echo(result)
                return {"content": [{"type": "text", "text": result}]}

            return handler

        for schema in defs:
            function = schema["function"]
            name = function["name"]
            names.append(name)
            sdk_tools.append(
                sdk.tool(name, function["description"], function["parameters"])(
                    make_handler(name)
                )
            )
        return sdk.create_sdk_mcp_server("aish", "1.0.0", sdk_tools), names

    # ------------------------------------------------------------- surface

    def reset(self) -> None:
        self._session_id = None
        self._pending_notes.clear()
        self._recorded_unsent.clear()
        self.messages.clear()
        self.inner._discard_workspace()
        self.inner._kept_outside = False  # the SDK session holding it is gone
        self.inner._chat_read_outside = False  # and so is what it read

    def load_history(self, _messages: list[dict]) -> None:
        self.echo(
            "(claude-max keeps its own session state — resuming aish session "
            "history into it is not supported; showing it for reference only)"
        )

    def run_user_command(self, command: str) -> str:
        """! escape: run locally now, tell the model on the next task."""
        command = self.inner.expand_alias(command)
        cd_target = self.inner._parse_cd(command)
        if cd_target is not None:
            return self.rebase(cd_target)  # !cd aliases /cd: root moves too
        result = tools.run_command(
            command,
            confinement=tools.OWNER_TYPED,
            cwd=self.cwd,
            on_line=self.inner.stream,
            allow_detach=True,
            log_dir=self.inner.job_log_dir,
        )
        self._pending_notes.append(
            ("user_command", SESSION_NOTE.format(command=command, output=result))
        )
        return result

    def add_system_note(self, text: str, source: str | None = None) -> None:
        """A note aish wrote (a picture that did not display), for the next
        prompt. This backend had none, so the server's render report was
        dropped silently inside its `suppress` (found by the harness-row
        inventory)."""
        self._pending_notes.append((source or "", text))

    def add_outside_note(
        self, heading: str, text: str, source: str, *, kept: bool = False
    ) -> None:
        """`Agent.add_outside_note` for this backend: the same disarmed, banner-
        wrapped text in front of the next prompt, and the same taint, raised by
        the inner reset this backend's `run_task` already calls. No hosts fold
        here either. `kept` taints every later task too: the conversation lives
        in the SDK session, not `inner.messages`, so the inner flag carries it."""
        if kept:
            heading = KEPT_OUTSIDE + heading
            self.inner._kept_outside = True
        self._pending_notes.append((source, outside_note(heading, text)))
        self.inner._outside_note_pending = True

    def holds_kept_outside_note(self) -> bool:
        """The live flag only: this backend cannot resume an SDK session from
        the log (`load_history`), so after a cold reopen the report is not in
        the model's context at all, and no taint is owed for it."""
        return self.inner._kept_outside

    def present(self, task: str, answer: str) -> str:
        """`Agent.present` for this backend: a code-composed answer, no SDK
        call. The pending notes are RECORDED now, as the turn they belong to,
        and stay queued — unrecorded — for the next prompt the SDK sees, which
        is where this backend delivers notes to the model."""
        inner = self.inner
        inner._previous_unfinished, inner._task_unfinished = inner._task_unfinished, ""
        inner._in_task = True
        try:
            inner._reset_task_state()
            task = provenance.disarm_markers(task)
            notes, self._pending_notes = list(self._pending_notes), []
            for source, text in notes:
                self._record_note(text, source)
            self._recorded_unsent.extend(text for _source, text in notes)
            self._record({"role": "user", "content": task})
            inner._emit_record(kind="presented", by="code", chars=len(answer), model_calls=0)
            self._record({"role": "assistant", "content": answer})
            if self.on_token:
                self.on_token("\n" + answer + "\n")
            return answer
        finally:
            inner._in_task = False
            inner._settle_refusal_reads()
            inner._flush_vocab()

    def run_task(self, task: str) -> str:
        # The SDK owns the loop, so the inner Agent's run_task — where per-task
        # state normally resets — never runs here. Reset it explicitly or a
        # denial's stop gate (and stale _run_meta/skill gates/cancel) would
        # wedge every later tool call in this AND future tasks (#178 P0-4).
        self.inner._reset_task_state()
        task = provenance.disarm_markers(task)  # as Agent.run_task, for its reason
        try:
            return self._run_task_body(task)
        except BaseException:
            # The SDK loop died after a cardless change: still say it ran.
            self.inner.announce_cardless_apart(
                record=self.on_message, stream=self.on_token,
                delivered=self.on_delivered,
            )
            raise
        finally:
            # Same reason as the reset above: the loop that flushes word-list
            # counters (#322) never runs on this backend, so a claude-max
            # session would record none of its consultations and every list
            # would read as "not consulted" on the days he worked here.
            self.inner._settle_refusal_reads()  # the same, for epic #462's reads
            self.inner._flush_vocab()

    def _run_task_body(self, task: str) -> str:
        self._refresh_server()  # plugin tools created since last task
        notes, self._pending_notes = list(self._pending_notes), []
        # Seed this turn's rule bindings (#191). The SDK owns the loop, so the
        # prose rides the prompt rather than a system reminder — but the gate is
        # the SAME one, because every SDK tool call routes back through
        # inner._dispatch. A rule that governed only local turns would be a rule
        # the model can escape by being asked on a different backend. Wrapped
        # as the native path wraps it, so it is aish's voice to the model AND
        # to the log, which can then tell it from the owner's words.
        if rules_text := self.inner.seed_rules(task):
            # Disarmed before it is framed, as the native reminder disarms it:
            # a closing tag inside a rule's prose would end aish's frame early.
            framed = RULES_REMINDER.format(rules=provenance.disarm_markers(rules_text))
            notes.insert(0, ("rules", framed))
            self.inner.mark_rules_seeded()
        # Notes `present` already recorded ride this prompt too, unrecorded.
        unsent, self._recorded_unsent = self._recorded_unsent, []
        prompt = "\n\n".join([*unsent, *(text for _source, text in notes), task])
        # Everything in front of his words is recorded, each as the note it is,
        # and drawn as a row (contract §3.17): before this, the rules prose and
        # the pending notes reached the model and NO record held them.
        for source, text in notes:
            self._record_note(text, source)
        self._record({"role": "user", "content": task})
        # The one path the `sent` seam does not cover (#352, #242): the SDK
        # spawns the `claude` CLI, and the CLI issues the HTTP requests — the
        # SDK's hook vocabulary (PreToolUse … PermissionRequest) has no
        # pre-request event and the payload never passes through Python. So
        # the turn says ONCE that this backend records none of its requests,
        # instead of a reader inferring it from a dozen absences. No
        # `model_call`, matching `call` on this backend: absence says the loop
        # is not aish's, a zero would say "round zero".
        self.inner._emit_record(
            kind="sent",
            coverage="sdk",
            provider=self.provider,
            **({"model": self.model} if self.model else {}),
        )
        # The response is the SDK's too (#355): symmetric with `sent`, one
        # marker per turn so the received side reads as "not aish's loop"
        # rather than a bare absence.
        self.inner._emit_record(
            kind="received",
            coverage="sdk",
            provider=self.provider,
            **({"model": self.model} if self.model else {}),
        )
        try:
            result = asyncio.run(self._run(prompt))
        except KeyboardInterrupt:
            raise
        except ModelUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001 — subprocess/transport errors
            raise ModelUnavailable(str(exc)) from exc
        # The SDK's answer is final by the time it lands here, so Verify runs
        # in its note-only mode: no ask (there is no loop to ask into, and the
        # text has already streamed), but the rules still get their say.
        answered = (result or "").strip()
        result = self.inner.verify_final(result)
        if note_ws := self.inner.unapplied_workspace_note():
            result = f"{result}\n\n{note_ws}" if result.strip() else note_ws
        if self.on_token and result.startswith(answered) and len(result) > len(answered):
            # What aish appended (an unfollowed rule, a change made with no
            # card) never passed through the SDK's stream, and a client that
            # saw the answer stream does not repaint it from `done` — so the
            # appended lines are streamed here, or they reach only the log.
            self.on_token(result[len(answered):] + "\n")
        self._record({"role": "assistant", "content": result})
        return result

    def _deliver_interim(self, text: str) -> None:
        """Close out one interim delivery on the SDK path (#212).

        The tokens have already streamed (the SDK reports partial messages when
        on_token is wired), so this marks the END of that message and hands the
        complete text over: recorded like any assistant turn, so a cold reload
        replays the narration instead of losing it, and joined to the turn's
        deliverable so `verify_final` grades everything the owner was told.
        """
        text = (text or "").strip()
        if not text or self.inner._delivered:
            # One acknowledgement per task, the same cap as the native loop:
            # the owner asked for a colleague's "I'm on it", not a progress log.
            return
        self.inner._delivered.append(text)
        # `interim` stamped explicitly: this path logs no tool-role records at
        # all (the SDK's tool calls leave trace steps), so the adjacency rule
        # every "was this the answer?" reader used cannot see it — each
        # narration line would count as a final answer and walk the fork
        # ordinal off by one per narrated turn.
        self._record({"role": "assistant", "content": text, "interim": True})
        if self.on_delivered:
            self.on_delivered(text)

    def _record(self, message: dict) -> None:
        self.messages.append(message)
        if self.on_message:
            self.on_message(message)

    def _record_note(self, text: str, source: str) -> None:
        """One note in front of the prompt, as the record and the row the
        native `Agent._append` makes of a note. NOT one message on the wire:
        the SDK receives the notes and the task as ONE user message, which the
        row's text does not claim otherwise — it says what aish added."""
        record = {"role": "user", "content": text, **({"source": source} if source else {})}
        self._record(record)
        if self.inner.on_step is not None:
            self.inner.on_step(harness_step(record))

    # ------------------------------------------------------------ SDK loop

    def _options(self):
        sdk = self._sdk
        return sdk.ClaudeAgentOptions(
            # Recomposed every query: the skills index follows live cwd and
            # picks up skills created mid-session. Mid-session skill edits do
            # invalidate the API prompt cache for the changed prefix — an
            # accepted cost, skills change rarely.
            system_prompt=compose_system_content(
                self.base_context,
                self.cwd,
                self.inner.lessons_path,
                scratch_dir=self.inner.scratch_dir,
                identity=identity_context(self.model, self.provider),
            ),
            model=self.model or None,
            tools=[],  # no Claude Code built-ins — aish tools only
            mcp_servers={"aish": self._server},
            allowed_tools=[f"mcp__aish__{name}" for name in self._tool_names],
            cwd=self.cwd,
            max_turns=self.max_steps,
            setting_sources=[],  # ignore the user's Claude Code config/CLAUDE.md
            include_partial_messages=self.on_token is not None,
            resume=self._session_id,
        )

    async def _run(self, prompt: str) -> str:
        sdk = self._sdk
        # The last assistant text seen. It is only a CANDIDATE answer: what
        # makes it a delivery is something happening after it (#212).
        pending = ""
        result_text = ""
        streamed = False
        tool_use = getattr(sdk, "ToolUseBlock", None)

        def close_pending() -> None:
            """The pending text is now known to be interim — hand it over."""
            nonlocal pending, streamed
            if not pending:
                return
            self._deliver_interim(pending)
            pending = ""
            # The next tokens open a NEW bubble, so they lead with their own
            # newline exactly as the first ones did.
            streamed = False

        if self.status:
            self.status.start("thinking")
        try:
            async for message in sdk.query(prompt=prompt, options=self._options()):
                if isinstance(message, sdk.StreamEvent):
                    text = _delta_text(message)
                    if text and self.on_token:
                        # A delta means a NEW message is being generated, so
                        # anything still pending was not the answer. Closing it
                        # HERE is what keeps the next message's tokens out of
                        # the previous delivery's bubble — the SDK reports
                        # partials for message N+1 after message N completes,
                        # so a delivery closed one message late would glue two
                        # messages together and paint the answer twice.
                        close_pending()
                        if self.status:
                            self.status.stop()
                        if not streamed:
                            self.on_token("\n")
                        streamed = True
                        self.on_token(text)
                elif isinstance(message, sdk.SystemMessage):
                    if getattr(message, "subtype", "") == "init" and not self.model:
                        # Surface which model the CLI's default resolved to.
                        self.model = (message.data or {}).get("model") or self.model
                elif isinstance(message, sdk.AssistantMessage):
                    if not getattr(message, "parent_tool_use_id", None):
                        # A message with a parent belongs to a sub-agent the SDK
                        # ran inside a tool call — its own, smaller context.
                        self.inner.note_reported_fill(
                            _prompt_tokens(getattr(message, "usage", None))
                        )
                    for block in message.content:
                        if isinstance(block, sdk.TextBlock) and block.text:
                            close_pending()
                            pending = block.text
                            if self.on_token is None:
                                self.echo(block.text)
                    if tool_use is not None and any(
                        isinstance(block, tool_use) for block in message.content
                    ):
                        # This message ACTED, so its words were narration
                        # whatever comes next. Closing on the message rather
                        # than waiting for the following one also puts the log
                        # record BEFORE the tool's trace steps, so a cold
                        # reload replays the narration above the work it
                        # announced instead of below it.
                        #
                        # The gate's copy is taken FIRST and outside the
                        # one-bubble cap (#252): narration suppressed from the
                        # chat must still reach the card of the action it
                        # explains. `pending` is emptied by close_pending, so
                        # a following tool-only message notes an empty intent
                        # and clears this one — the same self-clearing the
                        # native loop gets from assigning on every response.
                        self.inner.note_intent(pending)
                        close_pending()
                elif isinstance(message, sdk.ResultMessage):
                    self._session_id = message.session_id or self._session_id
                    if message.result:
                        result_text = message.result
                    self._report(message)
        finally:
            if self.status:
                self.status.stop()
        if streamed:
            self.on_token("\n")
        return result_text or pending or "(the model returned no text)"

    def _report(self, result) -> None:
        note = f"∑ total {format_secs((result.duration_ms or 0) / 1000)}"
        usage = result.usage or {}
        tokens_out = usage.get("output_tokens")
        if tokens_out:
            note += f" · ↓ {tokens_out} tokens"
        # The SDK computes a nominal cost either way; billing mode depends on
        # auth — an API key in the environment outbills the subscription.
        if result.total_cost_usd:
            if os.environ.get("ANTHROPIC_API_KEY"):
                note += f" · ${result.total_cost_usd:.4f} (API-key billing)"
            else:
                note += f" · subscription (≈${result.total_cost_usd:.4f} API-equivalent)"
        self.echo(note)


def _prompt_tokens(usage: dict | None) -> int:
    """The whole prompt of one API call, from the Messages-API usage the CLI
    passes through: `input_tokens` excludes the cache reads and writes, and
    both still occupy the window."""
    usage = usage or {}
    return sum(
        int(usage.get(key) or 0)
        for key in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    )


def _delta_text(event) -> str:
    raw = getattr(event, "event", None) or {}
    if raw.get("type") != "content_block_delta":
        return ""
    delta = raw.get("delta") or {}
    if delta.get("type") != "text_delta":
        return ""
    return delta.get("text") or ""


def api_key_warning() -> str | None:
    if os.environ.get("ANTHROPIC_API_KEY"):
        return (
            "ANTHROPIC_API_KEY is set — the claude CLI will bill that key "
            "instead of your subscription; unset it to use your plan"
        )
    return None
