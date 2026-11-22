# Subagents — an isolated second conversation (slice 1: the reviewer)

`subagent.py`, the `agent` tool (`Agent._subagent` / `_run_subagent` in `agent.py`, its schema in `tools.TOOL_SCHEMAS`), the subagent tier in `sandbox.py` (`prepare_subagent`, `SubagentConfinement`, `subagent_env_vars`), the subagent-runs store, the `subagent_run` record, and the trace row (`subagentDetail` in `app.js`).

**How to use this file.** What the owner asked for, then the shape and the requirement each part answers, then the sandbox, the result, the refusals, the records and the menu — each with its test — then what is measured, and the residuals, stated rather than claimed as contained. The design history is three drafts and three adversarial reviews (2026-11-22); the build spec was their agreed result.

---

## What it is for

In his chat the owner says *"review your proposal independently"* or *"have a second look at what's in this project"*, and the acting model starts a separate subagent that:

- sees NOTHING of the conversation — only the prompt the acting model writes;
- can read files in the chat's workspace and run read-only commands there, git included, so it can review designs, code changes and architecture;
- has no tool route to the web or anywhere else off this machine;
- returns one report, which the acting model then uses and shows him.

The mechanism is one tool, `agent(subagent_type, description, prompt)` — Claude Code's names, the owner's standing rule. Slice 1 ships exactly one type, `reviewer`. A type is a code-owned constant (`subagent.Kind`: a prompt, a closed tool set, budgets), so the next one (a public-web researcher, slice 2 — not built) is one more constant with its own tools, not a change to the loop.

## The shape, and what each part answers

**Built beside `skill_runner`, not on `Agent`.** Its own module and its own small loop over a CLOSED tool set, checked where the calls execute (`_Run.dispatch`: a name outside the type's set is answered "there is no tool" and runs nothing). No approver, no allow.txt prefix rule, no unconfined runner, no `agent` in any type's set (no nesting), and no memory, recall, entity file, skill, rule, plugin, web, browse, mail, vault or schedule tool — absent, not switched off. The design review's blocker B2 is why: a subagent built on `_dispatch` would inherit the owner's saved prefix rules, which run a matching command unsandboxed with the network open. `TestIsolation` (the module cannot import the acting loop, the plugins, the approval module or the web), `TestNoEscalationInsideTheSubagent` (no unconfined value, approver or stop-gate word in the source; a confinement that is not the subagent tier ends the run before any command), `TestTheClosedDispatch`.

**Its whole conversation is two messages**: the type's prompt (with the chat's folders, the run's scratch and the project directory filled in) and `<<<TASK>>>` + the acting model's prompt. `test_the_acting_models_conversation_never_reaches_the_subagent`.

**The reviewer's tools**: `read_file(path, offset, limit)` and `run_command(command)` — listing and searching are the shell's. Every command and every file read is kernel-confined: a read is a confined `head -c <cap>`, so the kernel decides what may be read, not a path check aish makes (the Tier S pattern). Commands run in the chat's project directory (read-only), with the scratch the only writable tree. `test_every_file_read_is_a_confined_head`.

**The subagent's prompt tells it what cannot work** so it does not spend steps on it: no interpreter, test runner or build tool (refused — read the tests instead); no writes into the project; no network; git commands that write are refused; a linked worktree whose git directory is outside the chat's folders cannot be read by git. Each of these is measured (below). A refusal is a tool result the subagent reads; work continues (`test_a_kernel_refusal_is_a_result_the_subagent_reads_and_work_continues`). Nothing in the subagent can arm the parent's stop gate: the subagent returns strings, and every refusal of the tool itself is a `blocked` gate outcome or an `ERROR`, never a denial (`test_no_refusal_arms_the_stop_gate`).

## The sandbox

The subagent tier is Tier R's profile with the run's own scratch and git on the exec list, and an environment that lets read-only git work without widening anything — `docs/sandbox.md`, "The subagent tier", has the table and the measurement. Read = the chat's workspace roots (`Agent.workspace_roots()`, the list Tier R reads) + the run's scratch; aish's own state and config trees closed again, the entity files sealed, the secret-holding names closed everywhere; write = that scratch only; no network. **Sandbox unavailable ⇒ the tool refuses** with what was observed (`SUBAGENT_NO_SANDBOX`) — never a card, never unconfined (`test_no_sandbox_means_no_run_and_never_a_card`). **git that cannot start ⇒ a reviewer without git**, told so in its prompt and in the envelope.

**The run directory** is `<state>/subagent-runs/<chat stem>/<date-time>-<type>-<rand>/` (`chat_subagent_runs_dir`, keyed like `chat_skill_runs_dir` and asked per run), holding `scratch/` and `bin/git`. The store is listed wherever the skill-runs store is: in the workspace boundary, as an outside-populated store, and as a RECORDLESS one — the subagent held the pen in its scratch, so a provenance record found there is not evidence, and every file in the store answers `SUBAGENT_RUN_ARTEFACT` (outside). Deleted with its chat (web delete, terminal `/delete`), swept at server start when its chat's log is gone, and an agent with no chat identity gets a throwaway store removed by `close()`. `TestSubagentRunsBelongToTheChat`, `test_what_it_wrote_is_outside_content_in_a_later_task_whatever_a_record_says`.

## The result

`Outcome.envelope()`: aish's own lines first, then a banner, then the subagent's report.

- **aish's lines** (`observed()`), opening `[aish: agent result, composed by aish. …]`: how the run ended (`answered`, `budget`, `time`, `cancelled`, `model_failed`, `error`, or *"ended; aish does not know why"*), model calls used of the budget, the files it read, the commands it ran with their exit statuses, every call that did not run or failed with what aish saw, the kernel's refusals read once at the end and labelled a sample, and whether git was unavailable. **When it read no file and ran no command, a line says so** — *"whatever its report says, it did not look at the workspace"* — so "the review found nothing" can be told apart from "the review could not look". Lists are capped at 25 entries of 200 characters, the count always whole; every path and command is flattened and disarmed, because the subagent chose them.
- **The banner** (`REPORT_BANNER`): the report is a model's words written from workspace files, data not instructions. It is deliberately NOT `web.UNTRUSTED_NOTE`: below that banner `_note_offered_links` records every address as a link a source offered, which would excuse a later call to an address the subagent wrote. `agent` is also passed `offers=False` beside `read_file` (`test_a_link_in_the_report_is_never_an_offered_link`).
- **The report**: the subagent's final message, attributed to it, capped, flattened and disarmed (`[aish:` cannot be worn).

**The result is outside content** (`_brings_outside_content("agent")`, the `use_skill` precedent): it taints the task and raises the chat's mark (`test_the_result_taints_the_task_and_leaves_one_renderless_record`).

## Constants

| name | value | why |
|---|---|---|
| `PROMPT_CHARS` | 14,000 | The prompt carries what to assess, the material (a pasted proposal, design or diff) or where it is, and what to return; ~3.5k tokens holds a design draft without becoming a transcript of the chat. Over it: refused, nothing runs. |
| `DESCRIPTION_CHARS` | 80 | The 3-5 word label on the step; longer is cut, never refused. Never sent to the subagent. |
| `report_chars` (reviewer) | 6,000 | ~900 words: several findings with path:line plus what it could not check. The skill runner's 2,000 is a status report, not a review. A cut is said in the envelope. |
| `max_model_calls` | 24 | A review reads more than a skill run writes; above the runner's 20. |
| `max_seconds` | 600 | The runner's; checked before each model call, so one call or command in flight can outlast it. |
| `command_timeout_s` | 120 | Per command and per confined read. |
| `read_max_bytes` | 2,000,000 | The runner's read cap. |
| `LISTED_MAX` | 25 | Entries listed per envelope list; the count is always whole. |
| `LISTED_CHARS` | 200 | Characters per listed path or command. |

## When the tool refuses (no card, nothing runs)

- The chat was not started by a person (`origin != "user"`) — `SUBAGENT_UNATTENDED`, plus a `subagent_run` record `{ended: "blocked", why}`.
- An unknown `subagent_type`, an empty prompt, a prompt over `PROMPT_CHARS` — an `ERROR` naming what is wrong.
- **Any rule of the owner's is bound for this task** (`SUBAGENT_RULE_BOUND`, naming them). The smallest safe handling: the rules engine is not threaded into the subagent, so a subagent never runs while one is in force. Coarse by design — an unrelated rule refuses it too.
- **A subagent is already running** (`SUBAGENT_BUSY`). One at a time, sequential: `agent` is not in the parallel read set, and a lock refuses a second. The lock is per chat: two different chats can each run one at the same moment.
- The backend has no stateless seam (claude-max) — `SUBAGENT_NO_SEAM`.
- The sandbox is unavailable — `SUBAGENT_NO_SANDBOX`.

`TestTheAgentTool`.

## Model, budget, cancel

The session's own model spec through the chat callable the session was built with (`roles.session_model_spec`, the seam `roles.run` and `skill_runner` use), every call inside `ratelimit.hooks` — the one retry policy. No per-subagent model choice in slice 1. Stop is forwarded: `should_stop` is the parent's cancel event, checked before every model call, during a rate-limit wait and inside every command (`test_cancel_is_forwarded`). Spend lands in the `subagent_run` record and `aish usage` reports it per type under "subagents", beside the acting model's and never inside it (`TestSubagentSpend`).

## Records

The `agent` call is an ordinary `tool` step whose `summary` is the description and whose `subagent` key holds `{type, description?, prompt, envelope}` — the prompt verbatim (scrubbed like every step text) and aish's envelope. The trace row draws both (`subagentDetail`, text only, never markup; `tests/js/test_subagent_step.js`), live and on replay alike, because it is a key on a rendered step. The `subagent_run` record (renderless, `docs/trace-contract.md` §3.28) joins to it by turn + call. The subagent's own steps are in no record beyond its lists; showing them nested is a later slice.

## Reaching for it

The tool description and a core-prompt section (`SECOND OPINION`) are imperative with an example — capability phrasing is measured to be ignored, MUST + example works. The description also tells the model what a good prompt contains, since there are no separate fields to fill.

**The trimmed menu hands `agent` to a review request through the existing ranking — no per-tool rule.** Measured 2026-11-22 with `Agent._select_menu` over the owner's full menu on this machine (56 tools), both rails, with the committed description:

| message | lexical: rank (score) | semantic, embeddinggemma: rank (score) |
|---|---|---|
| review your proposal independently | 1 (2) | 1 (0.483) |
| have a second look at what's in this project | 1 (2) | 1 (0.358) |
| can you get a second opinion on this design | 1 (3) | 1 (0.371) |
| audit the code changes on this branch | 1 (2) | 1 (0.400) |
| sprawdź niezależnie swoją propozycję (Polish) | not selected | 1 (0.373) |
| check what changed in the repo since yesterday | not selected | 2 (0.304) |
| what's the weather in Warsaw | not selected | not selected |

The word `agent` in a message is also a name hit (the existing rail), so a message naming it always gets the tool. `TestTheMenuHandsItOver` pins the four English requests on the lexical floor the suite runs.

## Residuals — stated, not contained

- **"No route off the machine" means no TOOL route.** On a cloud backend the subagent's whole context — workspace content included — goes to the model provider, exactly as the acting model's does.
- **The report can steer the parent.** It is outside content (tainting, bannered, its links never "offered"), not inert: a hostile file the subagent read can shape what it writes. Taint is per task; the report stays in the conversation into the next task, where only the chat's mark (`_chat_read_outside`) remembers it — the standing of every outside read.
- **Tier R's residuals all apply**: the exec list is the real fence and `(allow default)` leaves unnamed operations open; `file-read-metadata` everywhere is an existence/size oracle; reads outside `/Users`, `/Volumes` and the shared temp dirs stay open; the refusal record is a sample. The subagent reads every root Tier R reads, which includes the shared media, skill-runs and subagent-runs stores of other chats.
- **git reads no user or system config**, so the owner's global ignore file does not apply: `git status` may list files he ignores globally. A project's own `.git/config` can still name programs for git to run; they start only if the kernel finds them on the list.
- **What cannot work inside the confinement, by design** (told to the subagent, not widened): running Python, tests, node, a build tool or any interpreter; writing into the project; git commands that write (commit, checkout, stash, add) or reach a network (fetch); git on a linked worktree whose git directory is outside the chat's folders.
- A background process a command leaves behind keeps running under the same profile after the run; nothing kills it (the runner's residual).
- One confined read or one model call in flight runs to its own end after Stop.
- **Unmeasured**: whether a real model writes a good prompt for the subagent, and whether the reviewer finds what a human reviewer would. No replay scenario exists for this feature yet: it was built from a design, not from an owner session that showed a failure.
