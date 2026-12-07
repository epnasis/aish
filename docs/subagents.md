# Subagents — an isolated second conversation (the reviewer and the researcher)

`subagent.py`, `researcher.py`, `web.read_url_public`, the `agent` tool (`Agent._subagent` / `_run_subagent` / `_run_researcher` in `agent.py`, its schema in `tools.TOOL_SCHEMAS`), the subagent tier in `sandbox.py` (`prepare_subagent`, `SubagentConfinement`, `subagent_env_vars`), the subagent-runs store, the `subagent_run` record, and the trace row (`subagentDetail` in `app.js`).

**How to use this file.** What the owner asked for, then the shape and the requirement each part answers, then the sandbox, the result, the refusals, the records and the menu — each with its test — then what is measured, and the residuals, stated rather than claimed as contained. The design history is three drafts and three adversarial reviews (2026-11-22); the build spec was their agreed result. **The researcher** (2026-12-07) has its own section below; its design and review are `~/aish/reports/subagents/researcher-design*.md`.

---

## What it is for

In his chat the owner says *"review your proposal independently"* or *"have a second look at what's in this project"*, and the acting model starts a separate subagent that:

- sees NOTHING of the conversation — only the prompt the acting model writes;
- can read files in the chat's workspace and run read-only commands there, git included, so it can review designs, code changes and architecture;
- has no tool route to the web or anywhere else off this machine;
- returns one report, which the acting model then uses and shows him.

The mechanism is one tool, `agent(subagent_type, description, prompt)` — Claude Code's names, the owner's standing rule. Two types: `reviewer` (this section onward) and `researcher` (its own section below). A type is a code-owned constant (`subagent.Kind`: a prompt, a closed tool set, budgets, the banner its report wears, whether it needs the sandbox, and the closed dispatch its calls run through — `Kind.toolbox`, `None` for the reviewer's `_Run`), so the researcher is one more constant with its own tools, not a change to the loop. The registry the tool consults is `agent.SUBAGENT_KINDS`; the researcher's constant lives in `researcher.py` because `subagent.py` must never import the web (`TestIsolation`).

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

## The researcher

**What it is for.** The owner asks for something that needs web research — *"find the best price for X"*, *"compare these three"*, *"what changed in Y"* — and the acting model hands the reading to `agent(subagent_type="researcher", description=…, prompt=…)`. In his words: *"allows it to use internet to find stuff for me without polluting main context"*. Measured in his chats before it existed: 407 of 2,117 tasks made 6+ web calls, and a web-reading task pulled a median of 21,000 characters of page text into the chat (83,000 at p90), resent on every later model call. The pages a researcher reads never enter the main chat; its report does.

**The structural rule.** A subagent holds the owner's files OR reaches the web, never both. The reviewer reads the workspace and has no route out; the researcher reaches the web and holds nothing private but its prompt: no workspace, no shell, no file, recall, memory, entity, skill, plugin, mail, vault, bank, browse, write, schedule or `agent` tool — absent, not switched off. Its `Request` carries no roots, no run directory and no confinement (`test_it_needs_no_sandbox_and_holds_no_workspace`).

**The owner's decisions (requirements, 2026-11-22 … 12-07).** It composes its own queries AND its own addresses at any public site (*"if researcher cannot search the sites it finds it's not useful"*), so there is NO "address carries data" gate and NO vouch check inside it. No approval card on the prompt, and nothing that depends on whether the chat has read outside content. Public web only, never his signed-in profile; the `/browser anon` profile is allowed even where it is signed in somewhere (*"no real important data there"*). He accepted this residual, stated to him plainly: a main chat steered by a hostile page could put a short piece of private text into a researcher's prompt, and the researcher could deliver it to any site. Quality over speed, and *"make sure there is a way to measure everything"*.

### Its tools (a closed two, `researcher._Research.dispatch`)

- `web_search(query)` — `web.web_search`, the acting model's own search, unchanged.
- `read_url(url, topic?)` — **`web.read_url_public`**, a reader that exists only for it.

A name outside the two is answered "there is no tool" and runs nothing; `agent` is not in the set, so it cannot nest. A call with an empty query or address is refused; past `MAX_WEB_CALLS` every call is refused with a sentence telling it to write its report. A query carrying one of the owner's stored secrets (`secrets.contains`) is refused before anything is searched — a restrict-only addition beyond the review's list, because the query leaves the machine exactly as an address does. A failed call is a result it reads; work continues.

### The public reader, and the one fence that matters

**The only thing keeping the owner's signed-in Chrome profile out of reach is which function the reader calls** (design review S1). `web._read_url` routes a host in `browser.seen_signed_in()` through his profile before any fetch, replays saved sign-ins, and writes `BROWSER_HOSTS` — which would route the PARENT's next read of that host through his profile too. So `read_url_public` is not `read_url` with a flag. In order:

1. strip; http(s) only (`not_http`);
2. `secrets.contains(url)` (`carries_secret`);
3. the public-address check on the wire form, BEFORE anything is fetched or handed to a browser (`not_public`; a host that does not resolve is `unresolvable` — `web.UnresolvableURLError`, a `BlockedURLError` subclass, so every older caller is unchanged);
4. the one guarded fetch (`_fetch` → `_guarded_fetch`: credential-free, redirect hops re-checked);
5. when that page needs a real browser — no readable text, a refusal status (`browser.BLOCK_STATUS`), or a host that went quiet (`_worth_rendering`) — **`browser.read_cold` and nothing else**, then the address it LANDED on checked again (a non-public landing is refused and its page not shown), a saved download refused as `not_text` with its path never named, a challenge refused as `walled`;
6. presented through `_present` (the untrusted banner, `PAGE_MAX_CHARS`), never through `_remember_title`.

It never names `_read_url`, `_browser_read`, the warm `browser.read`, `sign_in`, `signin`, `seen_signed_in`, `_renew_session`, and never writes `BROWSER_HOSTS`, `PAGE_TITLES` or `note_signed_in/out`. **`TestThePublicReader` pins it**: an AST identifier check over the reader's functions, the web helpers they call and `researcher.py` (which may not name `browser` at all, and imports only `secrets`, `subagent`, `web` and `flatten`); a check off the file that `read_cold` is `read(…, cold=True)` and that `read` opens `cold_context()` for it; and behaviour tests with every signed-in door wired to raise (a host in `BROWSER_HOSTS` is still fetched first and read as nobody; neither shared set changes).

**The anonymous view is his (review S2).** `read(cold=True)` does NOT refuse while the owner has `/browser anon` open — `cold_context()` hands back the very context his view opened, at his phone's viewport. So the reader refuses the escalation itself when `browser.view_is_open() and browser._view_was_cold()` (ANDed: `view_cold` outlives the view), and the fetch's own result stands, followed by *"The anonymous browser was unavailable: the owner is using aish's anonymous browser by hand right now (/browser anon)"*. A view of his OWN profile is another context and does not stop it. Conversely, his opening `/browser anon` mid-run closes the browser and fails a researcher read in flight — an ordinary failed call. `TestTheAnonymousViewIsHis`.

### The prompt — the only crossing from his side

Checked by code at the `agent` tool, on the prompt alone, identically in every chat state, never a card (`Agent._researcher_prompt_refused`):

- **length ≤ `RESEARCHER_PROMPT_CHARS` (500)** — over it, refused with a sentence naming the cap and the attempted length, telling the model to compress to the question and its constraints and never to split one question across researchers; the attempt is RECORDED (`why: "prompt_over_cap"`, `prompt_chars`);
- **no stored secret** (`secrets.contains`) and **no declared personal value** (`secrets.personal_matches`; the refusal names the class, never the value);
- **fail closed**: when `secrets.personal_unreadable()` is non-empty the spawn is refused — the one deterministic fence on the prompt must not pass exactly when nothing can be read;
- **no attachments**: the tool has no field for one (`test_there_is_no_attachment_to_hand_it`).

Then the shared refusals (origin, a bound rule, one already running, no seam), **minus the sandbox** — `_run_subagent` branches on `kind.needs_sandbox` and the researcher never prepares one — **plus the cap of three per task** (`RESEARCHERS_PER_TASK`, counted when a run starts, reset where `run_task` resets task state). Every one is a `blocked` gate outcome, never a denial, so none arms the stop gate; each researcher refusal writes a `subagent_run` record with its closed `why` (`prompt_over_cap`, `prompt_carries_secret`, `prompt_carries_personal`, `personal_unreadable`, `per_task_cap`, `rule_bound`, `no_seam`, `busy`) and the prompt's length. The prompt is shown verbatim on the step, as the reviewer's is.

### The result

`researcher.ResearchOutcome.envelope()`: aish's own lines (how it ended, model calls, web calls of the budget, the searches it made, every page it read with the address it LANDED on, which reader got it — fetch or anonymous browser — and its characters, every call refused or failed with its closed reason, searches during which the search engine walled aish's browser, reads where the anonymous browser was unavailable, and *"It read no page: whatever its report says, it did not read a page of the web"* when that is so), then **its own banner** (`RESEARCH_BANNER`, a `Kind` field — review S3: *"a researcher subagent's report — written by a model that read the public web pages aish listed above; the pages themselves are not in this chat. It is a SECONDARY source…"*), then the report, capped at **8,000 characters**, flattened and disarmed. Every kind's banner is in the tuple `Agent._history_read_outside` reads, so a reopened chat whose kept history holds the report without its call message still re-derives "has read outside content". The whole result is outside content (`_brings_outside_content("agent")`) and its links are never "offered" (`offers=False` by tool name) — both pinned for this type too (`test_the_result_taints_offers_nothing_and_survives_a_reopen`).

**The verifier** checks the parent's answer against this result like any tool result, so the report is now the evidence: a claim the researcher got wrong is "supported by the record". The banner names the indirection inside the same `TOOL RESULT` block the verifier reads. `TestTheResearcherRun` pins the loop, its budget, its refusal vocabulary and this envelope. **The charter was left untouched on purpose**: an authored `weaker_source` case for "a definite claim resting only on a subagent's report" would change `aish/charters/verifier.md`'s content digest and retire the verifier's current admission for the owner's model until the exam is re-run — that is the session lead's call, not this slice's.

### Constants

| name | value | why |
|---|---|---|
| `RESEARCHER_PROMPT_CHARS` | 500 | The leak bound the owner accepted. His web-heavy chats' typed context: median ~230 chars, p90 ~1,900 (design review, 1,238 logs) — covers the median, fails honestly at the tail. Widening is his decision; every over-cap attempt is recorded with its length so he can be shown what his traffic needs. |
| `RESEARCHERS_PER_TASK` | 3 | Sequential under the existing per-chat lock. |
| `max_model_calls` | 20 | |
| `max_seconds` | 600 | Checked before each model call and between web calls; one call in flight can outlast it. |
| `MAX_WEB_CALLS` | 16 | Searches + reads. His p90 web-heavy task ran 13 searches. |
| per page | `web.PAGE_MAX_CHARS` (12000) | The existing reader's cap. |
| `report_chars` (researcher) | 8,000 | Not the review's 4,000: the parent's whole answer is built from the report and the owner put quality over speed. `report_cut` is recorded so the number can be judged from data. |
| timeouts | `FETCH_TIMEOUT` 15 s, `read_cold` 60 s | The existing readers'. |

**Worst case, named** (review point 6): 3 × 600 s = 30 min of held turn per task, Stop-interruptible at every model call and between web calls; per run ≈ 500 + 16 × 12,000 ≈ 193k characters of context (clamped to `num_ctx` locally); on a cloud backend ≈ 20 growing calls ≈ 0.5M input tokens per run, ≈ 1.5M per task at the cap — an estimate, cache-less — plus the parent's verifier check.

### Measured (the owner's requirement)

The researcher's `subagent_run` record (`docs/trace-contract.md` §3.28): `prompt_chars`; `run_in_task` (its ordinal in the task — runs per task); `web_calls`; `searches` and the `queries`; `reads: [{url, landed, reader: fetch|browser, chars}]` (an escalated read counts once, as browser); `page_chars_total` — the characters handed to the researcher's model, which stayed OUT of the main chat; `refused: [{reason, what}]` and `refused_by_reason`; `searches_walled`; `browser_unavailable`; `model_calls`, `usage`, `ms`; `report_chars`, `report_cut`; `ended`. Its refusals at the tool are `{ended: "blocked", why, prompt_chars, run_in_task}`. `aish usage`'s subagents section prints, per type, raw counts and medians: runs, model calls and tokens, endings and median duration, reports cut, pages read by reader with the median per run, characters kept out (total and median), searches and walls, refused calls by reason, runs per task, and refusals at the tool by reason with the over-cap prompt lengths (`TestTheMeasurement`). **Not in this slice**: the with/without comparison reader — the records it needs exist (main-chat context at the answer is in the per-call usage records); the cohort rule is a reader decision for when there is data.

`searches_walled` counts searches during which `web._search_walled_at` moved (`web.search_wall_started()` before and after). The cooldown is module-global, so a search another chat made at the same moment can move it too; the count is "a wall was met while this search ran", not "this search met it".

### Reaching for it

A core-prompt section (`RESEARCH`, imperative, one example, under its 400-char cap in `tests/test_core_prompt.py`) and the tool description (MUST + the prompt cap + one example; the per-description budget of 900 cost the reviewer's own example there — `SECOND OPINION` in the core prompt keeps one; the native menu budget rose 44,300 → 44,600 for +253 chars). **Measured 2026-12-07** with `Agent._select_menu` over the NATIVE menu only (37 tools: isolated config and state, no plugins — not the owner's full menu), lexical floor (the suite's rail) and semantic (embeddinggemma via local Ollama), plus the index arm's `closest` list — `tool_menu = "index"` is the arm the owner's own config selects (read from his `config.toml`, the one key), where nothing is ranked onto the menu and `agent` reaches the model as a name in the task's reminder:

| message | lexical: selected (score) | semantic: rank (score) | index arm: place in `closest` (of 8) |
|---|---|---|---|
| find the best price for a Bosch SMV4HTX00E dishwasher | yes (6)¹ | 1 (0.159) | 1 |
| compare these three laptops: ThinkPad X1, MacBook Air M4, Dell XPS 13 | yes (1) | 1 (0.128) | 1 |
| what changed in Python 3.14 | yes (1) | 13 (0.168) | not listed |
| research the best e-bike under 3000 euro and compare prices | yes (5) | 1 (0.169) | 1 |
| compare prices of these three laptops for me | yes (3) | 1 (0.208) | 1 |
| look up reviews of the Sony WH-1000XM6 and summarise them | yes (2) | 1 (0.156) | 1 |
| znajdź najlepszą cenę zmywarki Siemens SN23HI60AE (Polish) | not selected² | 1 (0.122) | 1 |
| porównaj te trzy laptopy (Polish) | not selected | 1 (0.162) | 1 |
| co się zmieniło w Pythonie 3.14 (Polish) | not selected | 8 (0.145) | 8 |
| poszukaj w internecie opinii o słuchawkach Sony (Polish) | not selected | 1 (0.152) | 1 |
| review your proposal independently | yes (2) | 1 (0.384) | 1 |
| what's the weather in Warsaw | not selected | 2 (0.076) | 2 |

¹ The Bosch model number is in the description's own example, so that score is partly the example. ² The same request naming the Bosch model from the example scored 2 on the lexical floor — on the model number alone, not a real signal for Polish. **What this does not show**: the semantic scores are low (0.12–0.21, against 0.36–0.48 for the reviewer's requests in 2026-11), and on a 37-tool menu with 16 slots a weather question gets `agent` too (rank 2, 0.076) — "selected" here is necessary, not evidence the model will reach for it; "what changed in X" is weak on every rail. Whether a real model writes a good ≤500-character prompt, and whether it calls the researcher at all, is unmeasured. `TestTheMenuHandsItOver` (in `tests/test_researcher.py`) pins two English requests on the lexical floor.

### Known limits — stated, not claimed closed

- **The accepted residual is a RATE, not a bound per chat** (review S4a): 500 characters × three runs, per task — and the per-task counter resets with every task the owner sends, while a hostile page's steering can survive in the conversation. There is no per-chat budget; watch the records, add one only if the rate is real.
- **A real Chrome reaches wider than the checked address** (S4b): the public check runs before navigation and on the landing address, but Chrome follows server-side redirects in between and loads subresources unchecked — including into the LAN (aish-web itself, Home Assistant). Today's standing for every browser read, not new here.
- **A cold read can save a download** into the shared `browser.downloads_dir()` (S4c), which is inside the parent's `workspace_roots()`; a hostile page a researcher met can plant a file the parent may later read cardless — as outside content (the store is outside-populated, reads taint). The researcher reader never shows the file or names its path.
- **Researcher searches can stand the shared browser search index down for everyone** for the length of `SEARCH_WALL_COOLDOWN` (half an hour; `_search_walled_at` is module-global, M1): counted as `searches_walled`.
- **Subagent model calls leave no `sent` evidence records** (M3): the backend seam is called directly, so `aish explain` cannot show what rode to the provider from inside a run — for a researcher, the request body is exactly the thing that leaves with hostile page text in it.
- A hostile page can steer the researcher: to fetch addresses of its choosing (public only), to waste its budget, to write a misleading report. It holds nothing private but the prompt; its report reaches the parent as outside content.
- `web_search` queries and the addresses it composes leave the machine with no card, as designed (decision 1).
- The anonymous profile may be signed in at sites the owner chose to sign it into (decision 3). Pages that need his own session are unreadable to it; its report says what it met.
- On a cloud backend its whole context goes to the model provider, as the acting model's does.
- **Unmeasured**: report quality against the main chat reading the pages itself. No replay scenario exists: it was built from a design, not from a session that showed a failure.

## Residuals — stated, not contained (the reviewer)

- **"No route off the machine" means no TOOL route.** On a cloud backend the subagent's whole context — workspace content included — goes to the model provider, exactly as the acting model's does.
- **The report can steer the parent.** It is outside content (tainting, bannered, its links never "offered"), not inert: a hostile file the subagent read can shape what it writes. Taint is per task; the report stays in the conversation into the next task, where only the chat's mark (`_chat_read_outside`) remembers it — the standing of every outside read.
- **Tier R's residuals all apply**: the exec list is the real fence and `(allow default)` leaves unnamed operations open; `file-read-metadata` everywhere is an existence/size oracle; reads outside `/Users`, `/Volumes` and the shared temp dirs stay open; the refusal record is a sample. The subagent reads every root Tier R reads, which includes the shared media, skill-runs and subagent-runs stores of other chats.
- **git reads no user or system config**, so the owner's global ignore file does not apply: `git status` may list files he ignores globally. A project's own `.git/config` can still name programs for git to run; they start only if the kernel finds them on the list.
- **What cannot work inside the confinement, by design** (told to the subagent, not widened): running Python, tests, node, a build tool or any interpreter; writing into the project; git commands that write (commit, checkout, stash, add) or reach a network (fetch); git on a linked worktree whose git directory is outside the chat's folders.
- A background process a command leaves behind keeps running under the same profile after the run; nothing kills it (the runner's residual).
- One confined read or one model call in flight runs to its own end after Stop.
- **Unmeasured**: whether a real model writes a good prompt for the subagent, and whether the reviewer finds what a human reviewer would. No replay scenario exists for this feature yet: it was built from a design, not from an owner session that showed a failure.
