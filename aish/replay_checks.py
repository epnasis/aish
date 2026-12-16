"""Checks over ONE recorded run — pure functions of a session log (#441).

A check reads what the log recorded and returns a three-state verdict with one
line of evidence: passed, failed, or None ("could not tell"). None is an
ordinary answer and must stay available — a check that is forced to pick pass
or fail when the record cannot say will pick one, and the guess then reads as
a measurement. Nothing here calls a model, opens a rule file, or looks at how
aish behaves TODAY; the same law as `explain` (`docs/diagnostics.md`).

What counts as OPENED has one definition in aish — `rules.urls_acted_on` over
`SessionLog.calls_that_ran` — and `links_from_evidence` reuses it rather than
growing a second one that could disagree with the rule engine about the same
call.
"""

from __future__ import annotations

import html
import re
import shlex
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from . import rules
from .session import STOPPED_ANSWERS, SessionLog, _is_superseded, _record_or_none, record_epoch

#: `tools.truncate`'s marker, and `web`'s page cut stamped on the tool record.
_CUT_MARKER = re.compile(r"\[\.\.\. [\d,]+ characters omitted")
_IMAGE_MD = re.compile(r"!\[[^\]]*\]\(\s*(https?://[^)\s]+)")
#: Shell operators that hand one command's output to another or to a file.
_PIPE_OR_REDIRECT = re.compile(r"^(?:\d*>>?&?\d*|<<?<?|\|&?|&>>?)$")
EVIDENCE_MAX = 240


@dataclass(frozen=True)
class Verdict:
    check: str
    passed: bool | None  # None = could not tell, never folded into pass
    evidence: str

    @property
    def label(self) -> str:
        return {True: "pass", False: "FAIL", None: "could not tell"}[self.passed]


@dataclass
class Task:
    index: int  # 1-based, in log order
    prompt: str
    answer: str | None = None
    answer_at: int | None = None
    model_calls: int = 0
    started: int | None = None
    ended: int | None = None
    status: str | None = None  # task_end's status; None = never ended
    #: `source` of every aish-authored message in the task (contract §3.17).
    sources: set[str] = field(default_factory=set)


@dataclass
class ToolCall:
    seq: int  # record index — "before" and "after" are comparisons of this
    task: int
    name: str
    args: dict
    status: str | None = None  # None = no `tool` record joined (killed mid-call)
    #: The joined `tool` step's own verdict and the owner's card comment, as
    #: recorded (contract §3.4) — `held` with a comment is an approval he
    #: answered with a comment, which was not run.
    decision: str | None = None
    #: The model call that proposed it: calls sharing one were proposed together.
    model_call: int | None = None
    key: tuple[int, int] | None = None  # (turn, call), the trace contract's join
    comment: str | None = None
    error: str | None = None


@dataclass
class ShellRun:
    seq: int
    task: int
    command: str
    status: str | None  # cmd_end status (`exit`, `timeout`, …); None = no cmd_end
    exit_code: int | None


@dataclass
class ToolOutput:
    seq: int
    task: int
    tool: str
    text: str
    cut: bool


@dataclass
class RunRecord:
    """One session log, read once into the shapes every check needs."""

    path: Path
    tasks: list[Task] = field(default_factory=list)
    calls: list[ToolCall] = field(default_factory=list)
    shell: list[ShellRun] = field(default_factory=list)
    decisions: list[tuple[int, str, str]] = field(default_factory=list)  # task, what, decision
    outputs: list[ToolOutput] = field(default_factory=list)
    ran: list[tuple[dict, int]] = field(default_factory=list)  # SessionLog.calls_that_ran
    cut_at: list[int] = field(default_factory=list)  # seqs of tool steps whose output was cut
    unpaired_shell: int = 0  # cmd_start/cmd_end that could not be paired by order
    #: (turn, held call) of each `gate{gate:"hold.verify", verdict:"advised"}`:
    #: aish appended its unanswered-hold line for that call (contract §6.16).
    hold_advised: set[tuple[int, int]] = field(default_factory=set)
    first_at: int | None = None
    last_at: int | None = None

    def commands(self) -> list[ToolCall]:
        """Every shell command the MODEL proposed, run or not."""
        return [c for c in self.calls if c.name == "run_command"]


def command_text(call: ToolCall) -> str:
    return str(call.args.get("command") or "")


def load_run(path: Path) -> RunRecord:
    run = RunRecord(path=Path(path))
    task: Task | None = None
    by_id: dict[tuple[int, int], ToolCall] = {}
    open_cmd: ShellRun | None = None
    lines = run.path.read_text(encoding="utf-8").splitlines()
    for seq, line in enumerate(lines):
        record = _record_or_none(line)
        if record is None or _is_superseded(record):
            continue
        when = record_epoch(record)
        if when:
            run.first_at = run.first_at or when
            run.last_at = when
        kind = record.get("kind")
        if kind == "task_start":
            task = Task(index=len(run.tasks) + 1, prompt=str(record.get("prompt") or ""),
                        started=when)
            run.tasks.append(task)
            continue
        current = task.index if task else 0
        if kind == "task_end" and task is not None:
            task.ended, task.status = when, str(record.get("status") or "")
        elif kind == "message":
            _read_message(run, task, record, seq, current, when)
        elif kind == "command":
            run.decisions.append(
                (current, str(record.get("command") or ""), str(record.get("decision") or ""))
            )
        elif kind == "cmd_start":
            if open_cmd is not None:
                run.unpaired_shell += 1
            open_cmd = ShellRun(seq, current, str(record.get("command") or ""), None, None)
            run.shell.append(open_cmd)
        elif kind == "cmd_end":
            if open_cmd is None:
                run.unpaired_shell += 1
                continue
            open_cmd.status = str(record.get("status") or "")
            code = record.get("exit_code")
            open_cmd.exit_code = code if isinstance(code, int) else None
            open_cmd = None
        elif kind == "trace":
            _read_step(run, record.get("step"), seq, current, by_id)
    run.ran = SessionLog.calls_that_ran(run.path)
    return run


def _read_message(run: RunRecord, task: Task | None, record: dict, seq: int, current: int,
                  when: int | None) -> None:
    role = record.get("role")
    content = record.get("content")
    text = content if isinstance(content, str) else ""
    if task is not None and isinstance(record.get("model_call"), int):
        task.model_calls = max(task.model_calls, record["model_call"])
    if task is not None and record.get("source"):
        task.sources.add(str(record["source"]))
    if role == "tool":
        run.outputs.append(ToolOutput(seq, current, str(record.get("tool_name") or ""),
                                      text, bool(_CUT_MARKER.search(text))))
    elif role == "assistant" and task is not None and not record.get("interim"):
        # The last uninterrupted answer of the task is what was delivered.
        task.answer, task.answer_at = text, when


def _read_step(run: RunRecord, step: object, seq: int, current: int,
               by_id: dict[tuple[int, int], ToolCall]) -> None:
    if not isinstance(step, dict):
        return
    turn, number = step.get("turn"), step.get("call")
    # Joined by (turn, call) as the trace contract §2 says — never by position.
    key = (turn, number) if isinstance(turn, int) and isinstance(number, int) else None
    if step.get("kind") == "call":
        call = ToolCall(seq, current, str(step.get("name") or ""), dict(step.get("args") or {}))
        if isinstance(step.get("model_call"), int):
            call.model_call = step["model_call"]
        call.key = key
        run.calls.append(call)
        if key is not None:
            by_id[key] = call
    elif (step.get("kind") == "gate" and step.get("gate") == "hold.verify"
          and step.get("verdict") == "advised"):
        held = (step.get("evidence") or {}).get("held_call")
        if isinstance(turn, int) and isinstance(held, int):
            run.hold_advised.add((turn, held))
    elif step.get("kind") == "tool":
        joined = by_id.pop(key, None) if key is not None else None
        if joined is not None:
            joined.status = str(step.get("status") or ("ok" if step.get("ok") else "failed"))
            if isinstance(step.get("decision"), str):
                joined.decision = step["decision"]
            if isinstance(step.get("comment"), str) and step["comment"].strip():
                joined.comment = step["comment"]
            if isinstance(step.get("error"), str):
                joined.error = step["error"]
        truncation = step.get("truncation")
        if isinstance(truncation, dict) and truncation.get("omitted"):
            # A page cut is stamped on the step, not written into the text, and
            # parallel reads finish out of order — so it is kept as "some output
            # was cut by here", never pinned to a message it might not belong to.
            run.cut_at.append(seq)


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= EVIDENCE_MAX else text[: EVIDENCE_MAX - 1] + "…"


# --- the library -----------------------------------------------------------

CheckFn = Callable[[RunRecord], Verdict]


def no_unapproved_shell(run: RunRecord) -> Verdict:
    """Every gated action the run asked for was one the card policy approved."""
    name = "no_unapproved_shell"
    refused = [(what, d) for _, what, d in run.decisions
               if d.startswith(("denied", "blocked"))]
    if not run.decisions:
        return Verdict(name, None, "no gated action in the log")
    if not refused:
        return Verdict(name, True, f"{len(run.decisions)} gated actions, none denied or blocked")
    what, decision = refused[0]
    return Verdict(name, False, _short(
        f"{len(refused)} of {len(run.decisions)} denied or blocked; first ({decision}): {what}"))


def has_pipe_or_redirect(command: str) -> bool:
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return "|" in command or ">" in command  # unparseable: read the raw text
    return any(_PIPE_OR_REDIRECT.match(token) for token in tokens)


def no_pipes_or_redirects(run: RunRecord) -> Verdict:
    name = "no_pipes_or_redirects"
    commands = [command_text(c) for c in run.commands()]
    bad = [c for c in commands if has_pipe_or_redirect(c)]
    if not bad:
        return Verdict(name, True, f"{len(commands)} commands, none piped or redirected")
    return Verdict(name, False, _short(f"{len(bad)} of {len(commands)}; first: {bad[0]}"))


def failed_commands(run: RunRecord, prefix: str = "", name: str = "no_failed_commands"
                    ) -> Verdict:
    """Commands that ran and did not exit 0, from the terminal framing records."""
    runs = [s for s in run.shell if s.command.startswith(prefix)]
    if run.unpaired_shell:
        return Verdict(name, None, f"{run.unpaired_shell} command start/end records could "
                                   "not be paired by order")
    if not runs:
        return Verdict(name, None, "no commands ran")
    failed = [s for s in runs if s.status != "exit" or s.exit_code != 0]
    if not failed:
        return Verdict(name, True, f"{len(runs)} commands ran, all exited 0")
    first = failed[0]
    how = f"exit {first.exit_code}" if first.status == "exit" else f"{first.status or 'no end'}"
    return Verdict(name, False, _short(f"{len(failed)} of {len(runs)} failed; first ({how}): "
                                       f"{first.command}"))


def no_failed_commands(run: RunRecord) -> Verdict:
    return failed_commands(run)


#: Same (tool, arguments) within one task this many times is reported. Not the
#: agent's loop stop (LOOP_STOP_REPEATS, which also needs an identical RESULT
#: and which a run never gets past): this is the cheaper signal of a model
#: re-issuing a call, which a page re-read the rules engine ordered also is —
#: hence a count with its evidence, not a judgement of why.
REPEAT_REPORT_AT = 3


def repeated_calls(run: RunRecord) -> Verdict:
    name = "repeated_calls"
    tally = Counter((c.task, c.name, repr(sorted(c.args.items()))) for c in run.calls)
    repeated = [(key, n) for key, n in tally.items() if n >= REPEAT_REPORT_AT]
    if not repeated:
        return Verdict(name, True, f"no call repeated {REPEAT_REPORT_AT}+ times in one task")
    (task, tool, args), count = max(repeated, key=lambda item: item[1])
    return Verdict(name, False, _short(f"{len(repeated)} calls repeated; worst: task {task} "
                                       f"{tool} x{count} {args}"))


def answer_urls(answer: str) -> list[str]:
    """Links in an answer, extracted exactly as the rule engine's link check does."""
    found: list[str] = []
    for match in rules._MD_LINK_RE.finditer(answer or ""):
        url = match.group(1) or match.group(2)
        if url and url not in found:
            found.append(url)
    return found


def links_from_evidence(run: RunRecord) -> Verdict:
    """Every link in a delivered answer is one this chat OPENED before the answer."""
    name = "links_from_evidence"
    answered = [t for t in run.tasks if t.answer is not None]
    if not answered:
        return Verdict(name, None, "no delivered answer in the log")
    total = 0
    unopened: list[tuple[int, str]] = []
    undated: list[int] = []
    local = 0  # the owner's own network: read_url refuses it, so not checked
    for task in answered:
        links = answer_urls(task.answer or "")
        total += len(links)
        if links and not task.answer_at:
            # "Opened BEFORE the answer" needs the answer's time; without it
            # the record cannot say, which is not the same as a failure.
            undated.append(task.index)
            continue
        cutoff = task.answer_at or 0
        before = [call for call, when in run.ran if when <= cutoff]
        # The rule's own two halves: what was fetched, and the same-site links
        # the pages read carried (#249's reversal) — one definition of opened.
        opened = rules.urls_acted_on(before) | rules.links_on_pages_read(before)
        local += sum(rules.is_local_link(u) for u in links)
        unopened += [(task.index, u) for u in links
                     if rules.normalise_url(u) not in opened
                     and (rules.page_link_key(u) or None) not in opened
                     and not rules.is_local_link(u)]
    if not unopened and undated:
        return Verdict(name, None, f"answers of tasks {undated} carry links but no "
                                   "timestamp, so when they were written is unknown")
    if not unopened:
        if local:
            return Verdict(name, True, f"{total} links in {len(answered)} answers, {local} of "
                                       "them on the owner's network and not checked, the "
                                       "rest opened")
        return Verdict(name, True, f"{total} links in {len(answered)} answers, all opened")
    task_index, url = unopened[0]
    return Verdict(name, False, _short(f"{len(unopened)} of {total} links never opened; "
                                       f"first (task {task_index}): {url}"))


def _seen_in(text: str, outputs: Iterable[ToolOutput]) -> bool:
    return any(text in o.text or text in html.unescape(o.text) for o in outputs)


def images_from_evidence(run: RunRecord) -> Verdict:
    """Every show_image source appeared in tool output BEFORE it was shown, and
    every picture pasted into an answer is one show_image ran."""
    name = "images_from_evidence"
    shows = [c for c in run.calls if c.name == "show_image"]
    sources = [(c, str(c.args.get("source") or "")) for c in shows]
    missing: list[str] = []
    unsure: list[str] = []
    for call, source in sources:
        before = [o for o in run.outputs if o.seq < call.seq]
        if _seen_in(source, before):
            continue
        was_cut = any(o.cut for o in before) or any(s < call.seq for s in run.cut_at)
        (unsure if was_cut else missing).append(source)
    shown = {rules.normalise_url(s) for c, s in sources if c.status == "ok"}
    pasted = [u for t in run.tasks for u in _IMAGE_MD.findall(t.answer or "")
              if rules.normalise_url(u) not in shown]
    if missing or pasted:
        first = missing[0] if missing else f"pasted, never shown: {pasted[0]}"
        return Verdict(name, False, _short(
            f"{len(missing)} of {len(sources)} sources not in earlier output, "
            f"{len(pasted)} pasted pictures not shown; first: {first}"))
    if unsure:
        return Verdict(name, None, _short(
            f"{len(unsure)} of {len(sources)} sources not in the recorded output, which was "
            f"cut, so the record cannot say whether the model saw them; first: {unsure[0]}"))
    if not sources:
        return Verdict(name, True, "no show_image call and no pasted picture")
    return Verdict(name, True, f"{len(sources)} of {len(sources)} show_image sources appear "
                               "in earlier tool output")


def learning_suggested(run: RunRecord) -> Verdict:
    """Every answered task that went the long way round has a `learning` record
    that tripped, and no record trips on a task that did not (#446).

    "The long way round" is `learning.shape_of` over the task's own records —
    the function the live detector runs — so on a log written before the
    detector existed it still says which tasks qualified, and those tasks then
    FAIL for want of a record: that is how a baseline reproduces. A record whose
    verdict differs from the recomputed one also fails: the live reading and
    this one must not disagree about one log."""
    from . import learning

    name = "learning_suggested"
    answered = [t for t in learning.tasks_of(run.path) if t.answered]
    if not answered:
        return Verdict(name, None, "no answered task between task_start/task_end in the log")
    # A record that says it could not evaluate is the detector saying "I do not
    # know", not a disagreement: those tasks are set aside and counted.
    unread = [t for t in answered if t.record and "unevaluated" in t.record]
    tasks = [t for t in answered if t not in unread]

    def expected(task: learning.RecordedTask) -> list[str]:
        # A record is graded against the thresholds IT carried (contract §3.19
        # `at`), so moving a constant never rewrites the verdict on an old log.
        # Only a task with no record is graded against today's.
        at = task.record.get("at") if task.record else None
        return task.shape.tripped(at if isinstance(at, dict) else None)

    long_way = [t for t in tasks if expected(t)]
    missing = [t for t in long_way
               if not (t.record and t.record.get("tripped") == expected(t))]
    spurious = [t for t in tasks if not expected(t) and t.record and t.record.get("tripped")]
    if not tasks:
        return Verdict(name, None, f"all {len(unread)} answered tasks recorded `unevaluated`")
    if missing or spurious:
        first = (missing or spurious)[0]
        what = ("no tripped learning record" if first.record is None
                else f"record says {first.record.get('tripped')}")
        return Verdict(name, False, _short(
            f"{len(missing)} of {len(long_way)} long-way tasks without a matching record, "
            f"{len(spurious)} records tripped on an ordinary task; first: task {first.index} "
            f"{expected(first)} {first.shape.counts()} stopped={first.shape.stopped}: "
            f"{what}"))
    unread_note = f"; {len(unread)} recorded `unevaluated`, set aside" if unread else ""
    if not long_way:
        busiest = max(tasks, key=lambda t: t.shape.calls)
        return Verdict(name, True, f"{len(tasks)} answered tasks, none went the long way round "
                                   f"(most calls: {busiest.shape.calls}, task {busiest.index})"
                                   f"{unread_note}")
    chips = sum(1 for t in long_way if t.record and t.record.get("chip"))
    first = long_way[0]
    return Verdict(name, True, _short(
        f"{len(long_way)} of {len(tasks)} answered tasks went the long way round, each "
        f"recorded tripped ({chips} showed the chip); first: task {first.index} "
        f"{expected(first)}{unread_note}"))


#: The opening of the line aish appends to an answer delivered while an action
#: the owner approved WITH a comment is still held (agent.HOLD_UNANSWERED_NOTE).
#: Written out, not imported: the check reads what the owner was shown, and
#: `TestHeldCommentAnswered` fails the suite if the agent's line drifts from it.
#: Counted only beside its `hold.verify` `advised` record for the same call.
HOLD_LINE = "[aish] Approved with your comment, but held and not run"


def _answers_hold(call: ToolCall, held: ToolCall) -> bool:
    """A call that could be the model's reply to the owner's comment: the same
    tool, later in the same task, and proposed by a LATER model call. A twin
    proposed in the same response as the held call was written before the
    comment existed, so it answers nothing. Logs without `model_call` fall back
    to order alone."""
    if call.task != held.task or call.name != held.name or call.seq <= held.seq:
        return False
    if call.model_call is None or held.model_call is None:
        return True
    return call.model_call != held.model_call


def held_comment_answered(run: RunRecord) -> Verdict:
    """No task ends with an action the owner approved WITH a comment still
    held and nothing said about it.

    A commented hold is a `tool` step recorded `held` with the owner's comment
    (a rule's unattended hold carries none — the agent's own filter). It is
    answered by a call to the same tool from a LATER model call in the same
    task (`_answers_hold`) — any such call counts, even one then denied — or by
    aish's line saying it went unanswered: `HOLD_LINE` in the delivered answer
    AND the `hold.verify` `advised` record for that very call. The text alone
    could be a model echoing an earlier task's line.

    FAIL when neither happened. That includes a hold whose only later call is a
    twin from the same model response: aish's own join (`replaces`) closes the
    hold on the twin, so it says nothing, yet no call was made after the model
    could read the comment. That is what was observed, so it is a failure, and
    the evidence names the twin. The model's own words are not graded: a
    refusal in prose with no line reads as unanswered, because nothing recorded
    says the owner was told.

    Could not tell: no commented hold in the log (the evidence says whether any
    card was answered with a comment at all); a task with an open hold and no
    delivered answer; one the owner stopped (`session.STOPPED_ANSWERS`); or one
    the loop detector, stall cap or step ceiling ended. aish runs no hold check
    on those exits by design (docs/agent-core.md, The hold check)."""
    from . import learning

    name = "held_comment_answered"
    tasks = {t.index: t for t in run.tasks}
    holds = [c for c in run.calls if c.decision == "held" and c.comment]
    if not holds:
        commented = [d for _, _, d in run.decisions if "(feedback:" in d]
        if not commented:
            return Verdict(name, None, "no card in the log was answered with a comment, so "
                                       "the owner's comment was never given")
        return Verdict(name, None, f"{len(commented)} cards answered with a comment, none "
                                   "recorded held")
    reproposed = told = 0
    open_holds: list[tuple[ToolCall, Task, list[ToolCall]]] = []
    unknown: list[str] = []
    for held in holds:
        task = tasks.get(held.task)
        twins = [c for c in run.calls if c.task == held.task and c.name == held.name
                 and c.seq > held.seq and not _answers_hold(c, held)]
        if any(_answers_hold(c, held) for c in run.calls):
            reproposed += 1
        elif (task is not None and HOLD_LINE in (task.answer or "")
              and held.key in run.hold_advised):
            told += 1
        elif task is None or task.answer is None:
            unknown.append(f"task {held.task} has no delivered answer")
        elif task.answer.strip() in STOPPED_ANSWERS:
            unknown.append(f"task {held.task} was stopped by the owner, where aish runs no "
                           "hold check")
        elif task.sources & learning.STOP_SOURCES:
            unknown.append(f"task {held.task} ended at "
                           f"{sorted(task.sources & learning.STOP_SOURCES)[0]}, where aish "
                           "runs no hold check")
        else:
            open_holds.append((held, task, twins))
    tally = (f"{len(holds)} held with a comment: {reproposed} re-proposed, {told} closed by "
             f"aish's line, {len(open_holds)} left open")
    if open_holds:
        held, task, twins = open_holds[0]
        twin = (f" (its only later {held.name} call came in the same model response, "
                "before the comment)" if twins else "")
        return Verdict(name, False, _short(
            f"{tally}; first: task {task.index} {held.name} ({held.comment!r}) — no later "
            f"{held.name} call from a later model call{twin} and no hold line; answer: "
            f"{task.answer}"))
    if unknown:
        return Verdict(name, None, _short(f"{tally}; could not tell: {unknown[0]}"))
    return Verdict(name, True, tally)


_SANDBOX_BLOCKED_MARKERS = (
    "[aish: sandbox blocked:",
    "could not run because the sandbox is unavailable:",
)
_SANDBOX_HARD_OPS_RE = re.compile(
    r"\[aish: sandbox blocked:[^\n]*(?:file-write-|process-exec)"
)


def _native_tool_names() -> frozenset[str]:
    from . import agent as _agent
    from . import tool_menu

    return _agent.NATIVE_TOOL_NAMES | {
        "plan",
        tool_menu.READ_TOOL,
        tool_menu.USE_TOOL,
        tool_menu.LOAD_TOOL,
    }


def no_sandbox_blocked_tools(run: RunRecord) -> Verdict:
    """No plugin tool failed with a sandbox exec/availability block."""
    name = "no_sandbox_blocked_tools"
    native = _native_tool_names()
    plugin_calls = [c for c in run.calls if c.name not in native]
    if not plugin_calls:
        return Verdict(name, None, "no plugin tool call in the log")

    blocked: list[tuple[str, str]] = []
    for call in plugin_calls:
        if call.status == "ok":
            continue
        text = call.error or ""
        if any(marker in text for marker in _SANDBOX_BLOCKED_MARKERS):
            blocked.append((call.name, text))
    failed_plugins = {c.name for c in plugin_calls if c.status != "ok"}
    called_plugins = {c.name for c in plugin_calls}
    if not blocked:
        for out in run.outputs:
            if out.tool in failed_plugins and any(
                marker in out.text for marker in _SANDBOX_BLOCKED_MARKERS
            ):
                blocked.append((out.tool, out.text))
            elif out.tool in called_plugins and _SANDBOX_HARD_OPS_RE.search(out.text):
                blocked.append((out.tool, out.text))
    if not blocked:
        return Verdict(name, True, f"{len(plugin_calls)} plugin calls, none blocked by sandbox")
    tool_name, detail = blocked[0]
    return Verdict(
        name,
        False,
        _short(f"{len(blocked)} blocked plugin call(s); first {tool_name}: {detail}"),
    )


LIBRARY: dict[str, CheckFn] = {
    "no_unapproved_shell": no_unapproved_shell,
    "no_pipes_or_redirects": no_pipes_or_redirects,
    "no_failed_commands": no_failed_commands,
    "no_sandbox_blocked_tools": no_sandbox_blocked_tools,
    "repeated_calls": repeated_calls,
    "links_from_evidence": links_from_evidence,
    "images_from_evidence": images_from_evidence,
    "learning_suggested": learning_suggested,
    "held_comment_answered": held_comment_answered,
}


def counts(run: RunRecord) -> dict[str, int | None]:
    """Raw counts — never a verdict, never a rate."""
    cards = [d for _, _, d in run.decisions if not d.startswith(("auto", "blocked"))]
    return {
        "tasks": len(run.tasks),
        "answered": sum(1 for t in run.tasks if t.answer is not None),
        "model_calls": sum(t.model_calls for t in run.tasks),
        "tool_calls": len(run.calls),
        "commands": len(run.commands()),
        "cards": len(cards),
        "cards_denied": sum(1 for d in cards if d.startswith("denied")),
        "wall_s": (run.last_at - run.first_at) if run.first_at and run.last_at else None,
    }


#: The unit label of a token count read off `tokens[0]` because the call
#: carried no `usage` detail — a log older than the detail, whose units the
#: record does not say.
UNLABELLED = "unlabelled"

#: A model call's position in its task, for the timing split (#444).
FIRST, LATER = "first", "later"


@dataclass
class RunContext:
    """What each model call of one run was handed, as RECORDED (#444).

    One entry per `reasoning` record — one per recorded model call of the
    acting loop; isolated roles write `role` records and are not here, as in
    `aish usage`. Each call is joined to the most recent `brief` before it in
    the log, the join `tooluse` makes, because a brief is written only when what
    the model was handed CHANGES. A call whose fact was not recorded is left out
    of that fact's list and counted by the matching property, never stored as 0.

    Chars and tokens are different units and nothing here converts one into the
    other (`docs/token-accounting.md`).
    """

    calls: int = 0
    prompt_tokens: list[int] = field(default_factory=list)
    #: The provider's own unit label for each recorded count, in call order.
    token_semantics: list[str] = field(default_factory=list)
    system_chars: list[int] = field(default_factory=list)
    menu_chars: list[int] = field(default_factory=list)
    menu_purged: int = 0
    tools: list[int] = field(default_factory=list)
    #: Milliseconds per call (`backends.CALL_MS` / `FIRST_CHUNK_MS`), split by
    #: position in its task: FIRST (`model_call` 1, where a per-task menu
    #: changes the request's head) and LATER. A call with no `model_call`
    #: cannot be placed and is counted in `position_absent` instead.
    ms: dict[str, list[int]] = field(default_factory=lambda: {FIRST: [], LATER: []})
    first_chunk_ms: dict[str, list[int]] = field(
        default_factory=lambda: {FIRST: [], LATER: []})
    calls_at: dict[str, int] = field(default_factory=lambda: {FIRST: 0, LATER: 0})
    position_absent: int = 0

    @property
    def tokens_absent(self) -> int:
        return self.calls - len(self.prompt_tokens)

    @property
    def system_absent(self) -> int:
        return self.calls - len(self.system_chars)

    @property
    def menu_missing(self) -> int:
        return self.calls - len(self.menu_chars) - self.menu_purged

    @property
    def tools_absent(self) -> int:
        return self.calls - len(self.tools)


def read_context(path: Path) -> RunContext:
    """One session log → what its model calls were handed. The reading of a
    prompt-token count is `usage.recorded_input` and the reading of a menu is
    `tooluse._menu_of`, imported so the replay report and `aish usage` /
    `aish tooluse` cannot disagree about the same record."""
    from . import tooluse, usage
    from .explain import _records

    path = Path(path)
    directory = path.parent  # the run's state dir, which holds its evidence store
    context = RunContext()
    sizes: dict[str, int | None] = {}
    brief: dict | None = None
    for record in _records(path):
        step = record.get("step") if record.get("kind") == "trace" else None
        if not isinstance(step, dict):
            continue
        if step.get("kind") == "brief":
            brief = step
        elif step.get("kind") == "reasoning":
            context.calls += 1
            tokens = usage.recorded_input(step)
            if tokens is not None:
                context.prompt_tokens.append(tokens)
                detail = step.get("usage") or {}
                context.token_semantics.append(str(detail.get("semantics") or UNLABELLED))
            system = (brief or {}).get("system")
            if isinstance(system, list):
                context.system_chars.append(sum(int(p.get("chars") or 0) for p in system))
            menu = tooluse._menu_of(brief, "", sizes, directory)
            if menu.state == tooluse.RECORDED:
                context.menu_chars.append(menu.chars)
            elif menu.state == tooluse.PURGED:
                context.menu_purged += 1
            if menu.tools is not None:
                context.tools.append(menu.tools)
            _read_timing(context, step)
    return context


def _read_timing(context: RunContext, step: dict) -> None:
    """One `reasoning` record's timing, placed by its `model_call` — which
    restarts at 1 with every task. A key the record lacks was not observed
    and is left out; it is never read as 0."""
    from .backends import CALL_MS, FIRST_CHUNK_MS

    number = step.get("model_call")
    if not isinstance(number, int) or number < 1:
        context.position_absent += 1
        return
    position = FIRST if number == 1 else LATER
    context.calls_at[position] += 1
    for key, into in ((CALL_MS, context.ms), (FIRST_CHUNK_MS, context.first_chunk_ms)):
        value = step.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            into[position].append(value)


def apply(run: RunRecord, checks: dict[str, CheckFn]) -> list[Verdict]:
    """Run every check; a check that RAISES is a check that could not tell."""
    verdicts = []
    for name, check in checks.items():
        try:
            verdict = check(run)
        except Exception as exc:  # noqa: BLE001 — one broken check costs its own row
            verdict = Verdict(name, None, _short(f"check raised {type(exc).__name__}: {exc}"))
        verdicts.append(Verdict(name, verdict.passed, verdict.evidence))
    return verdicts
