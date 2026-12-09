# AGENTS.md

This file provides guidance to coding agents working in this repository. Codex and others read it as `AGENTS.md`; Claude Code reads it through the `CLAUDE.md` symlink — a `CLAUDE.md` is kept because Claude Code reads `AGENTS.md` only when no `CLAUDE.md` exists in the directory or any parent, and the owner's home directory has one.

## What this is

`aish` is a terminal AI agent (local Ollama model by default, cloud backends optional) that runs shell commands, edits files, and browses the web — with a mandatory user-approval gate on anything that mutates state. The README covers user-facing behavior thoroughly; this file covers what you need to change the code safely.

## Commands

```sh
uv run pytest                          # full test suite — no model/network needed
uv run pytest tests/test_agent.py      # one file
uv run pytest tests/test_agent.py -k compaction   # one test by keyword
uv run ruff check .                    # lint (also formats config: line-length 100)
uv run mypy                            # type check (CI-gated; config in pyproject.toml)
uv run aish                            # run from source
```

## Shipping

After changing code, the user's installed `aish` does NOT pick it up — uv freezes the wheel and caches it at the same version. Ship with:

```sh
make ship          # guard → lint → tests → bootout → reinstall → bootstrap → health-check
make ship-check    # the preflight alone: what would ship, and whether it may
```

**Never run `uv tool install` by hand.** It builds the wheel from the **WORKING TREE, not from HEAD**, so anything uncommitted — including another session's half-finished work in a checkout you did not inspect — ships silently. `make ship` refuses on a dirty tree for exactly this; `--dirty` overrides it when you mean it. On 2026-08-11 a bare install came within one command of shipping 129 uncommitted frontend lines that were also failing two doc-gate tests, and nothing about the command would have said so. `scripts/ship.sh`, `tests/test_ship_guard.py`.

**After every push to main, check CI for that exact commit, and a red run is the next work item.** Run `gh run list --repo epnasis/aish --commit <sha>` and wait for it to finish. If it fails, read `gh run view <id> --log-failed` and fix it before merging anything else. Local gates run on macOS; CI runs on Linux, and the two differ. From 2026-09-24 to 2026-09-27, main was red on 15 consecutive pushes, all from one BSD-only `mktemp` call in `ship.sh` that passed every local run, because nobody looked (#421). A "passes locally" claim is not a CI result.

The remote equivalent is `scripts/deploy-web.sh <host>`, which ships the working tree ON PURPOSE (that is the remote dev loop) but asks first when the tree is dirty — and, with no tty to ask on, refuses rather than assuming consent.

## Workflow: always work in a worktree

**Every change goes in a git worktree on a feature branch (via EnterWorktree), then merges to main. There is no trivial-enough exception.** This checkout is never edited directly — not for a one-line fix, not for a doc tweak.

Why the rule has no exception: this checkout may hold the owner's or another session's in-flight work, and a `git add -A` sweeps it into an unrelated commit while a wheel built from that tree ships it silently (see Shipping). On 2026-08-18 a whole multi-file feature was built and committed straight to main while a worktree created for it sat unused — the tree happened to be clean, so nothing was captured, and nothing about the commands would have said otherwise. A rule with a "trivial" carve-out is a rule you decide about under time pressure; this one you do not.

**The way this goes wrong is `cd`.** Prefixing a shell call with `cd /Users/epnasis/dev/aish` silently leaves the worktree, because the worktree lives *inside* that path. Confirm `pwd` is the worktree before the first edit, and keep it there.

Merge back to main after tests pass, then remove the worktree. `make ship` always runs from this main checkout after merge — never from a worktree path, and never as a bare `uv tool install` (see Shipping).

**A fix that comes from an owner session ships with a replay scenario mined from that session** (in the private config tree, `~/.config/aish/evals/<name>/` — never the repo, which is public; `aish-replay`); the baseline must reproduce the failure; the commit carries the one-line verdict + run-dir path, the issue/PR carries the table. `docs/replay.md`.

## Never type into a chat you did not create

**A verification run MUST NOT send a message to a chat it did not start.** Use the isolated harness in `.claude/skills/verify/SKILL.md` (its own `state_dir`, port 8899); if a check genuinely needs the live server, click ＋ for a NEW chat first and drive only that. The port is not a defence — `scripts/aish-preview.sh` points preview at PROD's `AISH_STATE_DIR` deliberately, so :8788 writes the same sessions as :8787. On 2026-07-28 a verification run drove the live UI through Chrome while the browser was parked on the owner's own shopping chat and typed five probes into it; a chat has no way to delete a message, so they are permanent, they auto-retitled the chat, and days later they were still what the owner saw when the chat flagged itself as having something new (#201).

## No evidence, no claim

**Every claim carries what established it.** The test is mechanical: name the line of code, the command output, or the experiment that checked the thing being asserted. If you cannot name one, you do not know it — find out, or say you do not know. Artifacts (a log, page text, a fetched copy) *suggest* hypotheses; only an experiment that would come out differently under a rival hypothesis *settles* one.

**This binds what aish SAYS, not only what you say.** Any sentence aish emits — an outcome, a note, a push, an error string — states what was observed. A cause may be stated only where a line checked it: a 401 on a request carrying the credential IS the site refusing it, and that claim is earned. *"reCAPTCHA refused the sign-in"* was a hypothesis shipped as an outcome and repeated to the owner about a widget that was never given anything to refuse.

**"I did X, Y happened, aish does not know why" must be a sayable ending in every outcome vocabulary.** A vocabulary that forces a cause will be handed a guess, and the guess then stands where the disproving evidence should be — that is the defect, not the wrong guess. When the unknown ending is too common, **improve the instrumentation; never sharpen the sentence.**

This binds your own diagnoses too: a hypothesis is for designing the experiment that checks it, never for writing into code, issues or docs as fact. Law **L8** in `docs/agent-core.md`; the scar in `docs/browser.md` (#320, #321).

## Where the knowledge lives

**This file is a routing table, not the knowledge.** It holds the rules that apply to every task; the rationale for each area lives in `docs/` and is read on demand.

**Read an area's doc BEFORE changing code in it.** Each one records why the code is shaped the way it is — invariants, ownership fences, and the bug that put them there. Almost none of it is derivable from the code, and several of the fences look like arbitrary indirection until you read why they exist.

| Touching… | Read first |
|---|---|
| `agent.py`, `claude_max.py`, `approval.py`, `authorization.py`, `tools.py`, `files.py`, `web.py`, `backends.py`, `provenance.py`, `vouches.py`, `recipients.py`, `vault_writes.py`, `repetition.py` | `docs/agent-core.md` |
| `sandbox.py`, `processes.py`, `tools.run_command`'s `confinement`, `approval.AutoApproved`, **anything that decides how or whether a shell command runs without a card** | `docs/sandbox.md` |
| `browser.py`, `browse.py`, `signin.py`, `_browser_read`, `_login_gate`, `_browse_gate`, anything that renders or drives a page in Chrome | `docs/browser.md` |
| `cli.py`, `prompt.py`, `aliases.py`, `dir_ignore.py`, `notify.py`, `automation_admin.py` | `docs/cli.md` |
| `media.py`, `show_image`, anything that renders an image | `docs/media-and-images.md` |
| `recordings.py`, `read_media`, anything that reads a video or audio file | `docs/recordings-and-video.md` |
| `documents.py`, `ocr.py`, `read_pdf`, `workspace_roots` (where aish may read unasked) | `docs/documents-and-pdf.md` |
| anything that emits or replays a trace record | `docs/trace-contract.md` (binding schema) + `docs/trace-records.md` (rationale) |
| `session.py` | `docs/session-log.md` |
| `server.py`, `pty_session.py`, `email_poll.py`, `schedule.py`, `scheduler.py`, `schedule_task` | `docs/web-server.md` |
| `aish/static/` (`app.js`, `style.css`, `sw.js`) | `docs/web-frontend.md` |
| `skills.py`, `embeddings.py`, `curate.py`, `skill_import.py`, `skill_catalog.py`, `skill_outdated.py`, `skill_update.py`, `skill_runner.py`, `skill_env.py`, `skill_grants.py`, `use_skill`, `entities.py` | `docs/knowledge-layer.md` (+ `docs/sandbox.md` "Tier S" for the runner's profile) |
| `rules.py`, `rule_compiler.py`, `seed_rules`, `_rule_gate` | `docs/rules-engine.md` |
| `roles.py`, `aish/charters/`, `web_search`'s rendering, anything a role reads or a charter declares | `docs/roles.md` |
| `verifier.py`, `verifier_report.py` (`aish verifier`), `_check_evidence`, the `evidence_check` record, anything that checks an answer against what the chat read | `docs/verifier.md` |
| `objective.py`, the tracker charter, the `objective` record, the objective strip, anything that reads or writes what a chat is FOR | `docs/objective.md` |
| `plan.py`, the `plan` tool, the `plan` record, the plan on the objective strip, `/plan` | `docs/plan.md` |
| `learning.py`, the `learning` record, the "Save this as a lesson?" chip | `docs/learning-suggestions.md` |
| `tool_plugins.py`, `secrets.py` | `docs/tools-layer.md` |
| `tool_menu.py`, which tools a model call is HANDED (`_sent_menu`, the off-menu net) | `docs/tool-menu.md` |
| `explain.py`, `evidence.py`, `turns.py`, `tooluse.py`, the `brief` and `sent` records | `docs/diagnostics.md` |
| `cards.py`, `aish cards` (the approval-card census) | `docs/diagnostics.md` |
| `ratelimit.py`, `_chat_turn`'s retry loop, anything that retries a model call | `docs/rate-limits.md` |
| `usage.py`, `aish usage`, anything that reports or attributes token spend | `docs/token-accounting.md` |
| `vocab.py`, `aish vocab`, **any list of words matched against page text, a control label, error text or a command name** | `docs/vocabularies.md` |
| `export.py` | `docs/export-pdf.md` |
| `paynotes.py`, `aish paynotes`, anything that reads the owner's bill notes | `docs/payments.md` |
| `paysig.py`, `aish paysig`, anything that pairs a bill note or its invoice with a bank payment | `docs/payments.md` |
| `replay.py`, `replay_driver.py`, `replay_checks.py`, `evals/`, `aish-replay` | `docs/replay.md` |
| `subagent.py`, `researcher.py`, `web.read_url_public`, the `agent` tool, the subagent tier in `sandbox.py`, the `subagent_run` record | `docs/subagents.md` (+ `docs/sandbox.md` "The subagent tier") |
| `mailbank.py` (the bank as a settlement source: the daily `bank_sync` run, the read-only ledger, amounts recorded at ingest, the match and the pairing ledger) | `docs/mail-assistant.md` §The bank as a settlement source |
| `mailindex.py`, `mailgate.py`, `mailcases.py`, `mailreader.py`, `mailverdicts.py`, `mailwatch.py`, `mailsource.py`, `mailtuta.py`, `mailview.py` (`/mail`), `mailbacktest.py`, `mailcasetool.py` (the `cases` tool), `mailprefs.py` (the `inbox_preferences` tool), `mailitems.py` (open items and their settlement), `mailsettle.py` (the settlement judge), `mailitemtool.py` (the `inbox_items` tool), `mailvouch.py` (his settler vouches), the mail-reader and item-settler charters, the `mail_verdict`, `case_act`, `preference_act` and `item_act` records | `docs/mail-assistant.md` |
| `paynotes.py` (the payment notes index and its invoice facts), `invoicefacts.py`, `aish paynotes` | `docs/payments.md` |

**New rationale goes in the area's doc, never here.** This file spent a year as a decision log — a paragraph per issue — and grew past the 150k-char limit Claude Code warns at, which is the point where the whole thing stops being reliable context. `tests/test_claude_md_size.py` fails if it passes 40k. Add a line here only for a rule that applies to *every* task; everything else belongs in `docs/`.

## Architecture

The core invariant: **the model never executes anything directly.** Backends only return structured tool-call requests; `Agent._dispatch()` in `agent.py` is the acting model's single execution point, and `run_command` is unreachable there unless the `approve()` callback returns the (possibly user-edited) command. The one other execution point is a third-party skill's runner (`skill_runner.py`), entered only through a `use_skill` the owner approved — on its card, or by his recorded "Always for this skill" — and confined by the kernel; the third is a subagent's loop (`subagent.py`), entered cardless through the `agent` tool and confined by the kernel too (`docs/agent-core.md` L1).

Data flow: `cli.py` (REPL/argv, slash commands, rendering) constructs an `Agent` with a chat callable from `backends.py` and an `approve` callback, then calls `agent.run_task()`. The agent loops: model proposes tool calls → `_dispatch()` executes them (gated) → results appended → repeat until a final answer. Approver verdicts: `True`/edited-string approve (a click), `AutoApproved(command, by_rule)` (no card — the agent runs it in aish's sandbox unless a prefix rule was needed, `docs/sandbox.md`), `None`/`False` deny, `Blocked(reason)` (denylist — unapprovable), `Denied(comment)` and `Approved(comment, command=None)` — both web-card-only (CLI approvers still return bool/str/None), and both constructed ONLY when the user typed a comment. **A comment makes approve and deny mean opposite things (issue #81):** `Denied(comment)` = STOP — the action is denied, the comment appended to the denial result, and the **stop gate** armed; `Approved(comment, ...)` = CONTINUE — the original action is HELD (never run, even if `command` was edited), and the model is told to re-propose: reworked to the comment if it asks a change, identical if it asks none (#368); the re-proposal is approved again before it runs. The **stop gate** (`_stop_gate`, arms via `_arm_stop_gate`, only denials arm it): eager models run another tool before addressing a denial, so while `self._pending_comment_response` is set every tool call is refused; the main loop clears it only on a **text-only turn** (not a same-turn text+tool: chatty preamble alongside a command would otherwise slip past), and that text-only turn ends the task — deny means stop. `run_task` resets the flag so it never leaks across tasks. Approvals never arm the gate (continue); the HOLD + re-approval is what keeps an unwanted original command from running. The step budget is **progress-gated (#108)**, not a flat cap: a step counts as progress when a tool call yields a (tool, args, result) tuple seen for the first time (reusing the loop detector's `repeats` dict — no extra model call, no timer). A progressing task may run past `max_steps` up to the unconditional hard ceiling `max(max_steps, HARD_STEP_CEILING=60)`; `MAX_STALL_STEPS` (8) consecutive no-progress steps stop it early. The loop ends three ways: a text-only answer, a cancel, or `_finish_stopped()` — reached at a stall, the hard ceiling, or when loop detection fires (identical call + identical result: warn at 3 repeats, stop at 5) — which runs one final no-tools turn so the model reports completion state instead of cutting off; the ceiling is never silently exceeded.

Model execution is **stateless**: every `run_command` runs in the project directory (`Agent.cwd`), a bare model-issued `cd` is rejected with guidance instead of executing (see `CD_NOT_STICKY` in `agent.py`), and excursions are `cd x && ...` subshells (`cd` is in `SAFE_COMMANDS` because it is subshell-scoped and root-checked). Only user actions move cwd: `/cd` and its alias `!cd` both move cwd AND re-anchor `roots[0]` (`Agent.rebase`). This keeps the model permanently anchored to the project directory — do not reintroduce model-driven cwd mutation.

### Module map

- **`agent.py`** — the loop and the single execution point (`_dispatch`); approval verdicts, the stop gate, the progress-gated step budget. → `docs/agent-core.md`
- **`backends.py`** — routes `--model` strings to a chat callable. Every backend (Ollama, Gemini, Claude API, OpenAI) is adapted to the *exact* `ollama.chat` calling convention (`chat(model, messages, tools, options, think, stream)`), so `agent.py` never knows which provider it's on. New backends must preserve this shape.
- **`claude_max.py`** — the exception: routes through the Claude Agent SDK / local `claude` CLI login, stripping Claude Code to bare inference and injecting aish's own tools so the approval gate still applies. → `docs/agent-core.md`
- **`authorization.py`** — the tools one session may USE, computed from its facts before anything is SHOWN: every menu, catalog and index is built from it, and one gate in `_dispatch` refuses outside it. A session-wide limit is a row in its table, never a check in a handler. → `docs/agent-core.md`
- **`approval.py`** — conservative parser classifying commands as read-only for auto-approval, scoped to session roots. When touching this file, err toward prompting. → `docs/agent-core.md`
- **`tools.py`** — `run_command` (approval-gated shell), `read_docs`, the denylist, and the `ToolOutcome` result envelope. → `docs/agent-core.md`
- **`sandbox.py`** — the kernel boundary for every shell command that runs with NO card (epic #462): a Seatbelt profile (exact-path exec list, project read-only, writes to scratch only, no network), proven per profile by a canary judged on disk, and the kernel's refusals read back by a per-run nonce as a SAMPLE. No sandbox ⇒ no cardless shell. `run_command` has no default `confinement`; only `tools.Unsandboxed` runs with the owner's rights. → `docs/sandbox.md`
- **`processes.py`** — aish's own "is X running" (`ps` is setuid and cannot run sandboxed): fixed-argv `ps`, pid/name/running time only, never arguments or environment. → `docs/sandbox.md`
- **`files.py`** — pure `plan_*` functions compute (old, new, diff) without touching disk; `commit()` writes. The gap between plan and commit is where the diff is shown and approval obtained — nothing is written unseen. → `docs/agent-core.md`
- **`provenance.py`** — where a piece of content came from and what that permits: the mail-link rules behind `_mail_link_gate`. A structural half that needs no classifier, and a judged half that may only ever RESTRICT. → `docs/agent-core.md`
- **`vouches.py`** — the hosts the owner has agreed data may ride an address to: machine-wide,
  permanent, EXACT-matched, and seeded once from his own recorded approvals. His answer, not a
  judgement, which is what lets it grant. → `docs/agent-core.md`
- **`recipients.py`** — whether an outbound mail can reach anybody but the owner, and the
  cardless send that a No licenses. Origin-independent by construction (#377): the licence is a
  property of the ACTION, so the web and the CLI import the same answer. → `docs/agent-core.md`
- **`vault_writes.py`** — whether an `obsidian_write` can destroy anything the owner did not opt
  in, and the cardless create / opted-in edit that a No licenses (#379). Re-derived by aish from
  the config and the note's own frontmatter, never from the manifest; every unreadable fact is a
  card. → `docs/agent-core.md`
- **`web.py`** — `web_search`/`read_url`/`fetch_binary`: auto-approved, but their inputs leave the machine, so every call is echoed and fetched content is wrapped in an untrusted-content banner. http/https only, one SSRF guard, one TLS trust store. → `docs/agent-core.md`
- **`browser.py`** — the real Chrome behind `read_url` when a fetch is not enough: JavaScript-only pages and sites the owner is signed into. Headful but off-screen (headless is what such sites block), one owner thread, one persistent profile that is never in the git-backed config tree. Reading as the signed-in owner is free and reported — no card since the login list was retired; driving a site keeps its once-per-site card. → `docs/browser.md`
- **`signin.py`** — sign-ins aish may re-establish by itself when a site expires the session. Bound to an exact ORIGIN, replayed only at the login page the owner recorded, written only after it was seen to work, and tried exactly once. → `docs/browser.md`
- **`browse.py`** — the model's own hands on a page (#237): a page as a NUMBERED LIST OF CONTROLS, and the labelling that decides which of them need their own approval card. The browser-free half of `browser.browse_*`. → `docs/browser.md`
- **`media.py`** — the content-addressed, bounded-LRU media store behind `show_image`. → `docs/media-and-images.md`
- **`recordings.py`** — video and audio read by TIME: probe once, then seek. Frames come from a range-seek into the stream, never a download, and each is stamped with the timestamp it was actually decoded at. → `docs/recordings-and-video.md`
- **`documents.py`** — PDF → a page-marked markdown rendition behind `read_pdf`: convert once, then read it like a file. Every page is classified (text / columns / table / scan / figure) BEFORE it is read, so a hollow extraction can never pass as a complete one. → `docs/documents-and-pdf.md`
- **`ocr.py`** — a scanned page's words, read by macOS Vision in a one-at-a-time child process; labelled as OCR in the rendition, and off a Mac (or `AISH_OCR=0`) a stated NOT READ, never silence. → `docs/documents-and-pdf.md`
- **`session.py`** — append-only JSONL per session in `~/.local/state/aish/`: conversation, audit trail, trace records, and the replay that makes a cold session render identically to a live one. → `docs/session-log.md`
- **`cli.py`** — the terminal client: REPL, argv, slash commands, model picker, rendering. Gates identically to the web; a terminal session dies with its terminal and is never resurrected. → `docs/cli.md`
- **`prompt.py`** — the boxed input UI, a small prompt_toolkit `Application` (not `PromptSession`) because the footer-under-input layout requires it. → `docs/cli.md`
- **`aliases.py`** — user aliases expanded BEFORE the approval gate, so the gate parses the real command and not an opaque name. → `docs/cli.md`
- **`automation_admin.py`** — the terminal's `/tasks` and `/runs` (#5 S4): reads the automation stores, and writes only as a toggle (`enabled`, on an existing file) and a shredder (delete) — never an author; the approval card stays the only author of what an automation does. → `docs/cli.md`
- **`notify.py`** — Pushover sending; unconfigured or failing is a silent no-op that never raises into the approval path. → `docs/cli.md`
- **`server.py`** — `aish-web`: the same Agent behind a Starlette WebSocket instead of a TTY. The approval gate is unchanged; only the transport differs. → `docs/web-server.md`
- **`aish/static/`** — the vanilla-JS frontend (no build step, iOS-styled). → `docs/web-frontend.md`
- **`seen.py`** — the seen ledger: when the OWNER last read each chat, shared by every device. Monotonic and server-clocked, which is what makes sharing it safe. → `docs/web-server.md`
- **`pins.py`** — the pin ledger: which chats the OWNER has pinned, shared by every device. A toggle, so not monotonic — no client time is trusted at all (last-reconnect-wins in the server's clock), which is what makes sharing it safe. → `docs/web-server.md`
- **`pty_session.py`** — the PTY behind the one global interactive console. The model has NO write path to it, by construction. → `docs/web-server.md`
- **`email_poll.py`** — the Gmail→`/trigger` poller; every effectful edge (gws, HTTP, notifier, clock) is a parameter seam, so it tests with no subprocess, no network and no sleeps. → `docs/web-server.md`
- **`mailindex.py` … `mailbacktest.py`** — the inbox assistant in SHADOW mode (#142 W5 S1): aish's own thread index, the deterministic Gate (owner-acts-only ledger), a code-side correlator and minimal case store, the toolless `mail-reader` role's typed verdict, a verdict store, the `aish-mailwatch` CLI and the `aish-mailbacktest` harness. S1.5: both inboxes (Gmail and Tuta — Tuta authenticated only by the bridge's own first-line header since #461, and read without `--seen`), typed gws failures with the one retry policy in the adapter, a top-up ledger, a launchd interval job, and the owner surface `/mail`. Verdicts act on NOTHING; every mailbox call is read-only by an allowlist enforced in code; every question is asked as of the mail, so nothing sees its future. `mailcasetool.py` is the `cases` tool: LOOK is outside content; every case change is the owner's, refused unless a person sent the task, carded with a code-composed sentence, applied under the store's lock — and his close is what releases the keeper clamp. `mailprefs.py` is `inbox_preferences`, his standing feedback on the daily report, under the same law; a hide can never suppress a risk-flagged mail, and the report always counts what was hidden. `mailitems.py` is the ONE derivation of open items the watcher and the report share, and whether each is settled — his word, then a code-verified judgement of the toolless `item-settler` role (`mailsettle.py`, in the watcher only), then his own reply; settled-but-not-by-him is demoted into a named, restorable line, never removed. → `docs/mail-assistant.md`
- **`mailbank.py`** — the bank closes paid bills (2026-11-12): the owner's `bank_sync` plugin run once a day by code, his ledger read READ-ONLY (absent, foreign or locked = "could not check", never "unpaid"), amounts recorded at ingest, and a match that needs the amount AND a tie; each payment is spent once. → `docs/mail-assistant.md`
- **`schedule.py` + `scheduler.py`** — the owner's one-shot automations: inert JSON files written only through `schedule_task`'s card (never from a triggered session; other model writes are fenced, with a named open gap for writes made inside approved scripts/plugins), fired by a loop inside aish-web through the SAME guarded seam `/trigger` uses. The fired ledger in the state tree is the one authority on what ran. → `docs/web-server.md`
- **`skills.py`** — the knowledge store (skills + memory): progressive disclosure, pre-flight injection, lifecycle. → `docs/knowledge-layer.md`
- **`entities.py`** — the files on people, organisations, accounts and interests: two sections (*From him* / *Read somewhere*) that only its writer chooses, by whether the CHAT ever read outside content; the name rail preloads *From him* alone, and recall's rendering of the rest taints. → `docs/knowledge-layer.md`
- **`embeddings.py`** — the semantic layer over retrieval. Lexical word-matching is the guaranteed floor; embeddings are an upgrade, never a dependency. → `docs/knowledge-layer.md`
- **`curate.py`** — the retrieval self-curation loop; the orchestration lives in the script, not in a model session. → `docs/knowledge-layer.md`
- **`skill_import.py` + `import_skill`** — import a skill from an approved GitHub source under ONE consolidated review; `aish skill outdated` (`skill_outdated.py`) reports which have moved on upstream, and `update_skill` / `aish skill update` (`skill_update.py`) takes one through a reviewed diff. Safety is enforced in code, not by asking the model. → `docs/knowledge-layer.md`
- **`skill_catalog.py` + `find_skill`** — search the owner's approved skill sources: each cloned through the import's own seam, cached 24 h, ranked lexically on this machine (the query never leaves it). The result is outside content and installs nothing. → `docs/knowledge-layer.md`
- **`skill_runner.py` + `use_skill`** — a third-party skill run in quarantine (#467): a throwaway conversation of the skill, the brief and the input paths only, a closed three-tool loop whose every command runs under the Tier S sandbox, and a code-composed result. The SECOND execution point (L1); its control is the kernel, and every run is carded unless the owner's standing grant (`skill_grants.py`, bound to the skill's reviewed hashes) covers it. `skill_env.py` derives a skill's packages from its imports and installs them on the import's approval, never at run time. → `docs/knowledge-layer.md`
- **`subagent.py` + `agent`** — an isolated subagent (slice 1: the reviewer): a two-message conversation of its type's prompt and the acting model's prompt, a closed read/run loop under the kernel's subagent tier (read the chat's roots, write its own scratch, git, no network), and a code-composed envelope above its capped report. The THIRD execution point (L1); no card. Its `researcher` type (`researcher.py`) reads only the public web, through a reader that cannot reach his signed-in profile. → `docs/subagents.md`
- **`rules.py`** — the rules engine (#191): owner-authored turn contracts the harness enforces. Rules only ever RESTRICT, so a bug over-restricts and can never under-restrict. → `docs/rules-engine.md`
- **`roles.py`** — cheaply appointed, isolated, narrow-duty helpers (#297): a charter, its
  declared inputs, and a code-validated typed answer. Isolation is structural — a role
  composes its own two messages and calls the backend seam, so no `Agent` exists for
  history or tools to leak from. **One role is called — the distiller, at task end
  (#424) — and its output reaches only the log.** The snippet reader was measured and its
  wiring removed while the framework stayed. Admission is bound to the
  charter's CONTENT DIGEST, which is what keeps the model out of its own oversight; the
  command fence is early refusal and is known-incomplete. → `docs/roles.md`
- **`objective.py`** — why the owner is here (#432): one statement a model writes in its
  own words from his TYPED messages only (card comments never feed it), citing the
  messages it rests on, updated off the interactive path by the `tracker` role; his own
  edit outranks it and is never a user message. Reaches the model through the per-task
  reminder as a delta, and him through the web strip and `/objective`. → `docs/objective.md`
- **`plan.py`** — how aish gets there (#433): its own checklist, written only by the
  acting model through the `plan` tool, which records and executes nothing. Done needs
  evidence that resolves to the chat's own records; a vanished task is kept as dropped;
  a task the owner dropped is final. Rides the reminder beside the objective. → `docs/plan.md`
- **`learning.py`** — the lesson chip (#446): at each answer, the task's own records read back and
  counted against named thresholds; a tripped task the owner sent gets one "Save this as a lesson?"
  quick reply that sends `/learn`. Measured, never judged; it only ever adds, and every evaluation
  is a `learning` record. → `docs/learning-suggestions.md`
- **`verifier.py`** — a tool-using answer in his chat is held unseen while one sealed role call checks it against the record of what the chat read; every quote is a validated substring; findings send it back once; every task end leaves `evidence_check`. Restrict-only. → `docs/verifier.md`
- **`rule_compiler.py`** — the owner's plain language → rule field values (#205). Isolated because it is more accurate; safe because code validates it and the owner approves it. The acting model never learns the grammar. → `docs/rules-engine.md`
- **`tool_plugins.py`** — droppable `TOOL.md` plugin tools, indistinguishable from native ones to the model and gated by the same `_dispatch`. → `docs/tools-layer.md`
- **`secrets.py`** — local secret store backed by the macOS login Keychain; structurally un-committable. → `docs/tools-layer.md`
- **`explain.py` + `evidence.py`** — reading back why a turn went the way it did: `aish explain` assembles a
  dossier from recorded evidence only, and the content-addressed evidence store holds the bytes it points at,
  purgeably. No model call, and it must never be able to re-derive behaviour from source. → `docs/diagnostics.md`
- **`turns.py`** — the per-chat evidence store behind the `sent` record (#352): every request a model call
  sent, whole and never cut, content-addressed WITHIN the chat so a chat is a directory and nothing else;
  evicted a whole chat at a time behind a dated tombstone, never one step. → `docs/diagnostics.md`
- **`ratelimit.py`** — what a failed model call WAS (quota vs blip vs permanent), how long to
  wait, and the record that says it happened. There must be exactly one retry policy and aish
  owns it; a 429 that recovered still leaves evidence. → `docs/rate-limits.md`
- **`vocab.py`** — the counters on every word list, and the inventory of what a miss costs
  for each. Measures only; it decides nothing, and no list was changed by its arrival. →
  `docs/vocabularies.md`
- **`tooluse.py`** — the tool menu's own counters: per-tool call outcomes and the recorded
  size of the menu each model call was handed. A pure scan under the same reader law as
  `usage`; it measures only, and the size fence is `tests/test_tool_menu_size.py`. →
  `docs/diagnostics.md`
- **`tool_menu.py`** — the per-task tool menu (#444 H1, a replay candidate): core + what the
  task's structure needs + what ranks against it, frozen for the task. It narrows what is
  SENT, never what is callable; a call to an unsent tool still runs and is counted
  `off_menu`. `AISH_MENU_ALL=1` restores the full menu. → `docs/tool-menu.md`
- **`usage.py`** — what was spent and what filled the context that made it cost that. A pure
  scan over the logs, under the same reader law as `explain`; it reports what was RECORDED
  and says plainly what it cannot know. → `docs/token-accounting.md`
- **`paynotes.py`** — the payment notes index: aish-web, the only process that can open the vault, lists and reads `Payments/` through the owner's obsidian plugin tools (never a vault path) and writes a typed, 0600 index to the state tree; disagreements are recorded, never resolved; no index is never zero bills. → `docs/payments.md`
- **`paysig.py`** — the payee account IS the bill (the owner, 2026-11-13): bills are learned by code from the ledger alone, and a note's wording never identifies one. Notes attach by their invoice: tier A (an account AND an amount it prints) is the only recorded pairing; B (account only) is a finding that spends nothing; C, for a note with no invoice account, is the one bill of its payee's bank names (and, among several, its transfer title) and yields to any later A claim. One payment per bill across both pairing ledgers; only the report job writes, under the item acts' lock. → `docs/payments.md`
- **`export.py`** — local Markdown → PDF for the web UI; the text never leaves the machine. → `docs/export-pdf.md`
- **`atomic_write.py`** — the ONE write-through-temp helper: scratch name unique per CALL, removed on every failure path, yields to a concurrent winner for content-addressed stores. A PID-named scratch is unique per process only, and aish-web is one process (#395). → `docs/diagnostics.md`
- **`dir_ignore.py`** — the configurable gitignore-style ignore list shared by the web folder browser and @-file completion. Name-level `fnmatch` on basenames only — it must never add a per-subfolder stat. → `docs/cli.md`

Startup safety: launching either entry point from `$HOME` re-anchors the session to `~/aish` (`cli.default_workspace`, also used by `create_app`) so the home tree never becomes the auto-approval root; explicit `cwd` overrides are respected.

Web-only UI conventions the model is told about (the web render of the core prompt, `SYSTEM_PROMPT_TEMPLATE`'s `«web|cli»` variants): quick-reply chips — `[Label](aish-reply://answer text)` links rendered as one-tap buttons by `app.js` — and the approval-card feedback field that produces `Denied(comment)`.

## Testing pattern

Tests script the model side instead of running one: `FakeChat` (see `tests/test_agent.py`) returns pre-canned responses shaped like the ollama library's, injected via `Agent(client_chat=...)`. Tool implementations are monkeypatched at the module level (`agent_module.tools.read_docs`, `agent_module.web.web_search`). Follow this pattern — tests must run with no model, no network, no real command execution. Frontend logic gets dependency-free Node checks in `tests/js/`: the REAL function is extracted from app.js by source markers and run in a `vm` context against a minimal fake DOM — the shipped code is tested, never a hand-copied duplicate. `tests/test_frontend_js.py` runs each script inside the pytest suite (skipped when node is absent).

**Tests must never reach the outside world, and "no network" includes the developer's phone.** `notify.configured()` reads the LIVE macOS Keychain, so any test that runs a triggered session to completion with no viewer reaches `_notify_done` and sends a REAL Pushover push — the restart-recovery tests did exactly that, firing two notifications on every `uv run pytest` (bodies `read it` / `sent the reply`, and no deep-link, since the test env sets no `AISH_PUBLIC_URL` — that missing URL is what identified them). The autouse `no_real_notifications` fixture in `tests/conftest.py` sets `AISH_NOTIFY=0` suite-wide, which short-circuits `pushover()` before it touches credentials or the network; tests asserting notification behaviour monkeypatch `notify.pushover`/`configured` themselves and are unaffected, and `test_notify.py` (which exercises the sender) opts out via its own autouse fixture with `urlopen` stubbed. The general rule: a module that reaches a real credential store needs a suite-wide guard, not per-test discipline — `test_suite_never_reaches_the_real_notifier` pins it.

**The same rule, one store over: a suite run must leave `~/.config/aish` byte-identical.** `isolated_global_dirs` redirects the knowledge dirs by rebinding constants each module bound at IMPORT, so any path that captured one earlier writes to the owner's real corpus and nothing says so. On 2026-08-24 that happened: 49 fixture memories (`f000`–`f019`, `rule-000`–`rule-021`, …) landed in `~/.config/aish/memory`, the WatchPaths autocommit pushed them to the backup within seconds, and they were live entries for three weeks until a retrieval probe returned one. `no_writes_to_the_real_corpus` in `tests/conftest.py` compares a session-start listing against a session-end one. The state dir is deliberately NOT guarded — the owner's aish-web appends to it continuously, and a guard that fails when he uses his own agent is one people learn to ignore (#381).

The choreography harness (`tests/js/harness.js`) and the ownership lint (`tests/js/test_ownership.js`) are described in `docs/web-frontend.md`. A race fix ships with its interleaving as a test, not just its decision function.

## Documentation duplication

The README's user-facing docs are also summarized in the help skills aish reads to answer questions about itself (`docs/shipped-skills/aish-web-help.md`, `aish-cli-help.md`); they reach the model only once copied into `~/.config/aish/skills/` — by hand today, nothing installs them; the core prompt (`SYSTEM_PROMPT_TEMPLATE`) points at them. When changing user-visible behavior, update both the README and the matching help skill.
