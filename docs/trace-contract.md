# The trace contract

**Status:** specification, partially built. **#193's CONTRACT half (2026-08-02) implemented the `required` evidence on §3.4 and the §5 "tool contract with no declared required fields" row**: `returns:` is now a required manifest field, so `verdict_by: "required_fields"` is reachable and `required.declared` is real rather than always empty. The `tool_check` record (§3.6) and the birth run that produces it are still unbuilt — a mutating tool cannot be smoke-run without mutating, and that decision is deferred. **#192 (2026-07-31) implemented §1.2, §1.3, §2, §3.4, §3.5, and the §3.7 near-duplicate half**, closing §6.7 and §6.13. Two `verdict_by` values were added during that build and are marked inline in §3.4. **#191's Verify slice (2026-08-02) added the `gate{at:"verify"}` rows §7 asks for, and `advised` acquired a second meaning there: an answer DELIVERED with a not-followed note. Calling that `stopped` had the ledger counting shipped answers as terminations.** **#191 (2026-07-31) implemented §3.1, §3.2 and the rule half of §3.3** — the `rule.*` gate ids only; the twelve hardcoded gates in §6 still log what they logged before, since extracting them is deferred (see `docs/rules-engine.md`). Its verdicts are Tier 0 throughout, so §7's counters are not yet due — the records are shaped so the scan is a pure function over the log when the first scored trigger arrives. Everything else is still unbuilt.
**Subagents slice 1 (2026-11-22, `docs/subagents.md`) added `subagent` to §3.4 and `subagent_run` as §3.28.** The first is a key on the `agent` tool's `tool` step — `{type, description?, prompt, envelope}`: the prompt the subagent was given, verbatim (scrubbed like every step text), and aish's own envelope of what it observed — rendered by the trace row live and on replay, no new kind. The second is renderless: the run's counts, refusals and spend, joined to that step by turn + call.
**#289 slice 1 (2026-08-25) added `frame` / `frame_skipped` to §3.4** — a reference to a picture of a driven page, stored outside the log, with the three states corollary 2 requires. **#318 moved the bytes** from the media store to a store of their own (`<state_dir>/frames`); the field is unchanged and a path recorded before the move still reads, since it is a reference and readers stat it.
**#348 (2026-09-02) added `phases` to §3.4 and `viewers_at_hold` to the `command` decision record.** The first is where a driven action's seconds went; the second is how many screens an approval card reached when it was raised. Both are additive keys on existing records, both are aish's own measurements with nothing page-authored among them, and neither is read back by anything that decides. They were added together because they answer the same unanswerable question from opposite ends: a 641-second task on 2026-09-01 spent 256s on one held card and 185s in the browser, and the log could establish neither — `held_ms` cannot say whether anyone was looking, and `secs` cannot say which phase was slow.

**#320's follow-up (2026-08-26) added `frame_url` / `frame_from`, `console` and `signin` to §3.4** — what the picture is evidence OF, what the page said while the action ran, and the sign-in that happened inside the call. All four are keys on the existing `tool` step and **no new kind**, which is what keeps them clear of §1.2's empty-live-card failure and out of `RENDERLESS_STEPS` entirely. `console` is the first PAGE-AUTHORED field in this document, so §8.6's "no fetched content" clause acquires a stated exception below rather than being quietly broken.
**#321 (2026-08-26) added `covered` to §3.4**, and a `covered` field inside `signin` — what was sitting on top of the control a press could not land on. Additive on the existing `tool` step for the same reason, and kept apart from `console` because it is aish's OWN observation and not the page's: a press that never landed writes nothing to a console, so the driver is the only witness to it. Only the quoted element name is page-authored, under the same scrub and the same text-not-markup rule.
**#323 (2026-08-26) added `comment` and `replaces` to §3.4, and closed §6.1.** The owner's sentence on an approval card is now a FIELD on every refuse/hold path rather than a field on one of them and prose everywhere else — and `output` stops carrying it, so that key means only what the command printed. The stop gate's arming, its refusals and its clearing are `gate` records in the shape §6.1 had already specified.

**The surfacing correction (2026-08-26, hours after #320's record shipped) added `problem` and `unchanged` to §3.4, and `ok` inside `signin`** — aish's own observations that a step did not do what it looked like it should, and the sign-in attempt's outcome. All three were already computed and reached only the acting model's turn; carrying them is what lets a renderer surface the recorded console on anomaly instead of on every page that is merely noisy — the owner's first successful automatic sign-in rendered covered in error blocks, a failure claim nothing had checked. Additive on the existing `tool` step, observations and never verdicts.
**#325 (2026-08-27) added `verdict` and `observed` inside `signin`** — the token the failure table returned for an attempt where the session did not come up, and the four observations it was composed from. They were computed in memory and discarded: what survived was the owner-facing SENTENCE, into the tool result and into `signins.json` as `suspect`, prose both times. A grep of every session log on the owner's machine for the observation names matched zero of 786 files on 2026-08-27, so *why did that sign-in fail* has never once been answerable from a log. Additive keys inside the existing block, no new kind, and §8.6 is untouched: every one of them is aish's OWN observation, four booleans and one canonical brand name, with nothing page-authored among them.
**#352 slice 2 (2026-09-03) added `sent` as §3.12** — the exact request of every successful model call, captured at the backend seam AFTER conversion, as a manifest of digests into a per-chat store (`aish/turns.py`) that is outside the log. Renderless. It is the first record whose bytes live beside their chat rather than in the shared evidence store, and §8.6 gains a stated clarification below rather than an exception: the log still holds no fetched content, because the log holds only digests.
**#355 (2026-09-04) added `received` as §3.13** — the COMPLETE response of every successful model call, stored whole in the per-chat store beside the request, so what came back is captured as completely as what went out (the point is completeness and forward-compatibility, not a curated summary: `raw_blocks` carries provider content types verbatim, so a new one is kept whole rather than reduced to its name). Renderless, symmetric with `sent`; the reader states it and the step screen shows it beside the curated reasoning/said view.

**#420 (2026-09-26) changed how `sent` (§3.12) serialises, and added `order`.** The blobs and the `request` digest were taken over SORTED keys (`agent._canonical`), so the stored request was not the one the model received wherever a chat template renders the request as JSON text — Qwen's renders the tool schemas. Measured on mi for session-20260925-204008-294943 turn 22 call 1: the request rebuilt from the record was 46,790 prompt tokens, the same request with the tool schemas' original key order 46,954 (exactly the original call), and greedy decoding of the sorted form produced a different reply. From #420 every blob, `options`, and the whole request are serialised in the order the adapter handed them to the client LIBRARY (`agent._as_sent`), and `order` lists the top-level keys in that order. **That is the adapter's order, which is not always the wire's.** On the OpenAI SDK (`local:` included) the stored `messages` and `tools` blobs equal the wire body's `messages` and `tools` serialised compactly with non-ASCII unescaped — pinned by a wire capture in the suite (`TestSentAtTheSeam.test_local_blobs_equal_the_wire_body`); the #420 review reported the same by wire capture on the Anthropic SDK, which the suite does not pin. On ollama the library rebuilds each message and tool through its own pydantic models before sending, so the wire carries ITS field order (a tool goes out `type` before `function`, `name`/`description`/`parameters` inside it), and the stored blob holds the arguments aish handed the library (`backends.passthrough_request`). The top-level order differs from the wire on every SDK: the OpenAI SDK flattens `extra_body` into the body and puts `messages` first, and the Anthropic and ollama libraries build their own body. **A record without `order` predates #420: its blobs hold the same values with keys sorted, and its `request` digest is over `_canonical({**options, messages, tools?, system?})`.** A reader that only resolves blobs by digest handles both unchanged; one that replays or re-hashes must branch on `order`.
**#424 (2026-09-27) added `objective` as §3.14** — what the chat is FOR, as a ledger of goals and tasks, one revision per task end, written off the interactive path by the distiller role or the extractive floor. **#432 (2026-09-29) reshaped it** under the owner's three-level decision: one model-written statement of his objective with cites, a trail of earlier statements, and owner edits. The ledger and the floor are retired. It now reaches the model through the per-task reminder and the screen through a pinned strip.
**#433 (2026-09-29) added `plan` as §3.15** — level two of the owner's model: aish's own checklist for the objective, written only by the acting model through a `plan` tool, with `done` accepted only on evidence that resolves to the chat's own records, and dropped or replanned by the owner through intercepted actions. Renderless; shown on the objective strip.
**#423 (2026-09-30, tracker charter v2) widened what the tracker reads in §3.14**: besides the new messages, an `earlier` list of owner messages it already read (what the statement rests on, and his newest), which a cite may now name. The `role` record gains `input.earlier` and `input.earlier_omitted`; the `objective` record's shape is unchanged.
**#446 (2026-10-12) added `learning` as §3.19** — the learning-suggestion detector's evaluation at every delivered answer: what the task's own records counted, the thresholds in force, what tripped, and whether the "Save this as a lesson?" chip was shown or why not. Renderless; written by the surface through `logref.step`; cold replay reads its `chip` to put the chip back on the turn's `done`.
**Epic #462 S1 (2026-10-26) added `sandbox` to §3.4 and `sandbox_refusals` as §3.21** (the latter: a succeeded run's refusals, read after its step and joined to it by turn + call; renderless) — how each `run_command` ran (aish's sandbox or not, and why) and a SAMPLE of what the kernel refused it, keyed by the run's nonce. Additive on the existing `tool` step, no new kind; present on every `run_command` step that ran since. The `kind:"command"` record keeps `auto` for a cardless decision; a card drawn because the sandbox could not take a command carries the reason as its `preview`.
**#142 W5 (2026-10-27, the keeper clamp) added `keeper_clamped` to §3.20's `mail_verdict`** — code's keeper-document override beside the untouched verdict. Additive; `v` kept.
**#142 W5 S1.6 (2026-10-25) added `owner_wrote_days` and `clamped` to §3.20's `mail_verdict`** — the live-conversation fact and code's override beside the untouched verdict. Additive; `v` kept.
**#142 W5 S1 (2026-10-24) added `mail_verdict` as §3.20** — the shadow inbox assistant's verdict on one mail, with every Gate and correlator fact beside it. Registered renderless, but in S1 written ONLY to the verdict store, never to a session log.
**The outcome row (2026-10-05) added `outcome` as §3.18** — the result of a decision made beside the acting model (the rules a turn bound, the answer's checks, a rule compiled from his words, the objective tracker's revision), rendered.
**The harness row (2026-10-05) added `harness` as §3.17** — aish's own notes to the model drawn as trace rows from their message records, with no logged step of their own; slice 2 added `call` and `notes` to tool-role `message` records, and closed two more green refusals in §6.13 (the speak-first gate's, and a denied `create_rule`/`create_tool` write).
**#352 slice 1 (2026-09-03) stamped `model_call` on the rendered `tool_start` and `tool` steps** — the second amendment to §2's fork 1(b), beside the `brief` one (`docs/diagnostics.md`). Additive; omitted rather than zeroed where no recorded model call issued the call (claude-max), matching the renderless `call` record it mirrors. The browser is built from rendered steps alone, so without it the trace card could fold its timeline into rounds only by counting rows. `thinking` is still untouched.
**#339 (2026-08-30) added `retry` as §3.11, and with it the `superseded` KEY** — the first record in this document about the log being rewritten rather than about a decision inside a turn. It exists because Retry deleted what it discarded, so a §0-corollary-2 absence could be created *after the fact*, which no record shape here anticipated. Rendered, and the one record whose PLACEMENT is a reader rule.
**#396 (2026-09-20) added `reminder` to §3.8** — the digest of the per-task system message the recalled items were injected AS, under the same content address the `brief` gives its system parts, so a reader joins the two records exactly instead of by position. Additive key on the existing `knowledge` step; absent on every log written before it, and a reader serves those by the positional join #386 shipped with. A stamp the brief has no part for is its own reader state (`not_on_brief`) and never a fallback to position: the writer named the message, and a part it did not name shown as "what the model was handed" is the confident-false-conclusion class §0 exists to prevent.
**#444 call timing (2026-10-11) added `ms` and `first_chunk_ms` to the `reasoning` record (§3.13, beside `repetition`)** — how long each acting-loop model call took and, where the backend streams, how long until its first chunk, measured at the backend seam after any wait for rate-limit headroom. Additive; each key absent, never 0, where it was not observed: a chat callable that is not `backends.governed`, a call that did not stream, a stream that delivered nothing. Every log written before it has neither. Isolated roles keep their own `ms` on the `role` record, unchanged.
**Link rule (2026-11-01, owner reversing #249; tool-agnostic 2026-11-02) added `page_at` and `page_links` to §3.4** — on a successful step of any reader that reports its page (`read_url`, `browse`, `browse_act`, `browse_fill`), the address the read LANDED on and the page's same-site markup links as `page:site/path[?query]` keys, full and path-only, sorted (`rules.page_links`, `docs/rules-engine.md`). The reader's whole record (`meta.read_page`) is removed from the step. Additive; `page_links` present only when non-empty. Read back by `SessionLog.calls_that_ran` so a reopened chat's link ledger vouches for what the live one did; logs from 2026-11-01 carry the same fact as `driven_page` with path-only keys, and are read too. The addresses are page-authored — text, never markup.
**#444 H1 (2026-10-10, replay candidate) added `menu` to §3.10, `selection` to the brief's `tools`, and `off_menu` to the `tool` step** — which tools a task was handed and how each got there, and which calls reached a tool its task was not handed. All three additive; `off_menu` is present only when true, and `selection` is absent whenever the full menu was sent, so a log from the kill switch has the pre-#444 shape apart from `context.menu = {mode: "all", via}`. `docs/tool-menu.md`.

**#435 (2026-10-05, epic #444) added `preload.near_misses` to §3.10** — the first built slice of §3.8(b)'s `considered[]`: entries preflight scored and did NOT admit, within a fixed band under the floor that applied to each, with that floor, nearest first and capped. Additive key on the existing renderless `context` record, not on `knowledge`, because `knowledge` is emitted only when something was admitted (§3.8(a), still open) and the miss worth watching is the one on a turn that admitted nothing. `knowledge.items[]` is untouched, so §8.8 holds.
**#403 (2026-09-22) added `answered` to the rendered `thinking_cancel` step** — whether this model call's text was delivered as the turn's answer, i.e. whether its row is the answer step. Stamped on every cancel the agent emits (`true` for the delivered answer and a wrap-up that said something, `false` for a Verify-rejected answer), so a reader can tell "did not answer" from "written before the key". Additive; for a log written before it `reconstruct_events` derives it for the one call whose promoted answer it lifts to `done` (the text lies inside that call, between its `thinking_start` and its cancel), never overriding a stamp — so, deliberately, pre-#403 logs do NOT replay byte-identically under §8.2 on that one key: the previous replay dropped the answer step, which is the defect. `thinking`'s shape is untouched.
**The context meter (2026-09-26) added `ctx` to the rendered `thinking` and `thinking_cancel` steps** — `{used, window, window_source, basis, model}`, how full the window was on THAT model call, which the web model chip reads live and on replay. `basis` is `reported` (the provider's input count covers the whole prompt: OpenAI-shaped, and Anthropic after the adapter adds the cache reads and writes back) or `estimated` (Ollama: request characters ÷ `CHARS_PER_TOKEN_BUDGET`, never below the count it reported). Omitted, never zeroed or carried over, on a call that reported nothing or reported zero. Additive; the first key ever added to `thinking`, and only there because it is the one step per model call that already reaches a renderer — a new kind would open §1.2's empty live card.
**Scope:** what #191, #192, #193, #194 and #196 must write to the session log so that #197 can answer *"what governed this turn, what fired, what didn't, and why?"* from the log alone.
**Gate:** phase 1 of #190's build order. A binding that ships without logging its evidence, or a gate that ships without logging which tier decided, makes that question unanswerable forever for everything built before someone notices. Retrofitting it is how #183's calibration problem ended up costing a 481-call audit.

Vocabulary is #190's ("Shared vocabulary" section) — *invariant, structural/scored/judged, judged trigger, injection surface, calibration debt, binding, isolation, prose explains / gate enforces*. No synonyms are introduced here.

---

## 0 · The one rule this document exists to enforce

> **An explanation is assembled from recorded evidence, never re-derived from source.**

Session B is the anti-pattern: asked why its output was truncated, the model grepped aish's own source, found one of three truncators, and confidently reported the wrong cause. It could not have done better — the log recorded the *outcome* (a short result) and nothing about the *decision* (which truncator, what cap, from where). Every shape below is chosen so that the corresponding question is a lookup, not a search.

Three corollaries used throughout:

1. **A record must be self-contained against later edits.** Rule files, tool manifests, thresholds and prompts all change. A record naming only `rule: youtube-url-analysis` forces the reader to open the file *as it reads today* — which is re-derivation with extra steps. Bindings therefore carry their compiled obligations; scored verdicts carry the floor that was in force.
2. **Absence must never be the evidence.** #190's key falsification ("no knowledge injection on that turn at all") had to be established by the *absence* of a record. That is a proof only for someone who already knows the emitting code. Every evaluation that happens must leave a record saying it happened, including when it decided nothing.
3. **The evidence channel is what the harness declared, never the acting model's summary.** This is #178's provenance discipline and #191's evidence channel, applied to logging: a `judged` verdict records the fields the harness gathered and handed to the judge, plus the judge's closed-vocabulary answer. It never records the acting model's prose account of why it did something.

---

## 1 · The carrier: existing mechanism, no parallel one

Everything specified here rides the mechanism that already exists.

| concern | mechanism today | change |
|---|---|---|
| durable write | `SessionLog._record("trace", step=…)` via the agent's `step_log` sink | none |
| serialisation | `SessionLog._write_lock`, held inside `_record` | none — new writers use `logref.step(...)`, never a raw handle |
| live render | `Agent._sink_step` → `on_step` | **new**: a log-only emit path (see 1.2) |
| cold replay | `SessionLog.reconstruct_events` | **new**: a renderless-kind registry (see 1.3) |

No new file, no new store, no second log. `render_error` (#188) is the precedent for every property below: a `kind:"trace"` record that is durable evidence, renders nowhere, and is written through `logref.step`.

### 1.1 · Who writes

- **Agent-side** (rule engine, gates, envelope, admission, birth check): through the agent's `step_log` sink, which both entry points already wire to `logref.step`. Records therefore appear in CLI and web sessions identically, and claude-max inherits them because `_locked_dispatch` routes through `inner._dispatch`.
- **Server-side** (anything the browser or an HTTP handler reports): `session.logref.step({...})` directly, as `_render_error` already does.

### 1.2 · Rendered vs log-only

`Agent._sink_step` writes to `step_log` **and** `on_step`. Every kind specified here is **log-only**. Add one method beside `_emit_step`:

```python
def _emit_record(self, **fields) -> None:
    """Durable governance evidence. Log-only: never handed to on_step, so it
    reaches no renderer and cannot open a live trace card."""
    if self.step_log is not None:
        self.step_log(fields)
```

This is not stylistic. `app.js`'s `traceStep` calls `ensureTrace()` **before** dispatching on `step.kind`, so a step kind with no renderer does not degrade to "renders nothing" — it opens an empty live trace card with a running ticker. A new kind reaching the frontend is a visible bug, not a no-op. That mechanical fact is why the registry in 1.3 must exist *before* the first new kind ships, not after.

### 1.3 · Renderless registry

`reconstruct_events` today special-cases exactly one kind:

```python
if sk == "render_error":
    continue
```

Replace with a set, in `session.py`, and skip membership:

```python
RENDERLESS_STEPS = frozenset({
    "render_error",   # #188
    "rule_eval", "binding", "gate",   # #191
    "trim",                            # #192
    "tool_check",                      # #193
    "admission",                       # #194
    "context",                         # #208
})
```

One set, one skip, named at the top of the module — not a growing chain of `if sk == …: continue` that the next author forgets to extend.

**Hot/cold parity holds by construction:** these kinds are emitted only through `_emit_record` (never live) and skipped on replay (never cold). The argument is #171's for `[aish: …]` notes and #188's for `render_error`, unchanged.

**A pre-contract log is byte-identical.** Old logs contain none of these kinds, so every new branch is inert on them; `has_trace` is already set by the `kind == "trace"` arm before the skip, exactly as `render_error` does today, so a log containing *only* governance records still reconstructs rather than falling back to a flat history blob. This must be pinned by a test that replays a fixture log captured before the change and asserts byte-identical event output.

**Amendment (#243): `trim` LEAVES this set.** It is the one governance record that is about something the reader can *see*. Everything else here describes a decision that can be looked up on demand; `trim` **contradicts what is in front of him** — the transcript still shows the whole page while the model was handed 200 characters of it, and the transcript is what he is reading. A record that only a dossier can surface leaves the screen quietly wrong.

So it is emitted through `_emit_step` (both logged and rendered), joins `TURN_STAMPED_STEPS`, and gains a renderer in `traceStep` — all three, because either half alone is the empty-live-card bug this registry exists to prevent. Hot/cold parity is preserved by the same construction as before, in the other direction: rendered live, and no longer skipped on replay. `TestTrimReplaysLikeItRendered`, `tests/js/test_trim_row.js`.

The row states only what the record holds — how many results were shortened, and whether the model can page them back — and never why. Which results, and their keys, stay in the dossier one tap below.

**Amendment (2026-11-12): `item_act` LEAVES this set too**, for the same reason in a stronger form: his resolve / restore now applies with no card, so the act's own record is what tells him what was marked (§3.25). Emitted through `_emit_step`, turn-stamped, drawn by `traceStep`.

---

## 2 · Turn identity and call identity

#197's unit of analysis is an incident the owner points at, which spans turns. Today, correlating records to a turn is **positional**: `curate._windows` pairs a `knowledge` step with the *next* user message because that is the order `run_task` happens to emit in, and its docstring says so. That heuristic is already fragile (a note landing mid-turn splits it) and it cannot survive records that are emitted mid-turn, at turn end, or from the server thread.

**Specification.** Two counters, stamped on every record defined in this document:

- `turn` — integer, monotonic within a session, incremented once per `run_task` (and once per `_run_task` on the web). It is the join key for "what governed this turn".
- `call` — integer, monotonic within a turn, assigned when a tool call is dispatched. It is the join key between a `gate` verdict and the `tool` step for the action it governed.

`call` requires adding a key to the existing `tool_start` / `tool` steps. That is additive (the frontend ignores unknown keys; old logs simply lack it) and it replaces the by-name matching `SessionLog.pending_task` already apologises for in its own docstring ("Read-only calls run in parallel, so match by name rather than assuming the last start is the one finishing"). Parallel read-only tools make name-matching genuinely ambiguous today.

> **Design fork 1 — how far to stamp `turn`.** Options: (a) new kinds only, leaving `knowledge`/`thinking`/`tool` positional; (b) new kinds plus `tool_start`/`tool`/`knowledge`; (c) every trace record.
> **Recommendation: (b).** It is the smallest set that makes the join complete — a governance answer always needs the tool steps and the knowledge step alongside the gate records — and it leaves the high-volume `thinking` steps untouched. (c) buys nothing #197 asks for. (a) leaves #197 doing the same positional inference `curate._windows` does, which is the thing this document exists to stop.

---

## 3 · Record shapes

Every record below carries `kind`, `turn`, and — where it concerns one action — `call`. `ts` is added by `_write_line`. All free text fields are capped (see §8).

### 3.1 · `rule_eval` — the ruleset evaluated for a turn (#191)

Emitted **once per turn at seed**, before the user message is appended (the same position `knowledge` is emitted from today). One row per rule in the active corpus, whatever the verdict.

```json
{
  "kind": "rule_eval",
  "turn": 7,
  "at": "seed",
  "corpus": {
    "total": 12,
    "active": 10,
    "skipped": [{"rule": "old-hotel-rule", "why": "disabled"},
                {"rule": "wc-2026-tickets", "why": "expired"}]
  },
  "evaluated": [
    {"rule": "youtube-url-analysis", "trigger": "message_shape", "tier": 0,
     "verdict": "bind", "binding": "b1",
     "evidence": {"on": "task", "pattern": "^\\s*https?://(www\\.)?(youtu\\.be|youtube\\.com)/\\S+\\s*$",
                  "matched": true, "span": [0, 43]},
     "ms": 0.2},

    {"rule": "file-issue-dont-investigate", "trigger": "task_domain", "tier": 1,
     "verdict": "abstain",
     "evidence": {"mode": "semantic", "sim": 0.212, "floor": 0.35, "rail": 0,
                  "query_chars": 31, "context_used": false},
     "ms": 11.4},

    {"rule": "no-forget-when-triggered", "trigger": "session_context", "tier": 0,
     "verdict": "abstain",
     "evidence": {"field": "origin", "value": "user", "required": "!= user"},
     "ms": 0.1},

    {"rule": "answer-analyses-the-video", "trigger": "deliverable_shape", "tier": 2,
     "verdict": "unevaluable", "fail": "open",
     "evidence": {"judge": "qwen3:8b", "error": "connection refused"},
     "ms": 902.0}
  ],
  "truncated": 0
}
```

| field | why #197 needs it |
|---|---|
| `corpus.total` / `active` / `skipped[]` | Separates the three answers #197 must distinguish and must never conflate: **no rule existed**, **a rule existed but was retired**, **a rule existed and abstained**. Each routes to a different repair destination in #197's table. `why` is the `entry_active` reason, so a rule silently expiring is legible. |
| `evaluated[].rule` | Join key to the rule file and to the per-rule ledger counters. |
| `trigger` | One of #191's six trigger kinds. #197's second repair shape is "the trigger is wrong or too narrow" — that diagnosis is only possible if the kind is recorded, since amending a `message_shape` trigger and amending a `task_domain` trigger are different proposals. |
| `tier` | #197 explicitly requires "whether it was structural, scored or judged". Also the ledger's admission key: a non-Tier-0 verdict without counters is #183 again. |
| `verdict` | Closed vocabulary: `bind` \| `abstain` \| `unevaluable` \| `error`. Not a sentence. |
| `binding` | Present only on `bind`; the id of the binding record it produced, so the two are joinable without guessing. |
| `evidence` | **The inputs the verdict was a function of** (see §4). Tier-shaped. |
| `fail` | Which failure direction was applied on `unevaluable` — `open` \| `hold`. #191 makes this per-enforcement-point *and* origin-dependent; "why did nothing bind during the embedding outage?" must not require re-deriving that policy from source. |
| `ms` | #191's cost law is a design claim ("two judged calls per bound turn, zero per unbound turn"). Unmeasured, it is unfalsifiable — and the first symptom of it being wrong is a slow assistant with no explanation. |
| `truncated` | Number of abstention rows dropped by the cap (§8). Non-zero means the reader is looking at a partial list and must say so. |

**Invariant:** every rule counted in `corpus.active` appears exactly once in `evaluated`. Absence from the list means the rule was not in the active corpus, which `corpus.skipped` explains. This is corollary 2 made structural.

### 3.2 · `binding` — the runtime object (#191)

One record per binding, at creation. Separate from `rule_eval` because a binding is not only a seed-time object: #191's deferred **tool-outcome** triggers fire mid-turn, where no `rule_eval` row exists to carry them.

```json
{
  "kind": "binding",
  "turn": 7,
  "id": "b1",
  "rule": "youtube-url-analysis",
  "at": "seed",
  "tier": 0,
  "evidence": {"on": "task", "pattern": "…", "matched": true, "span": [0, 43]},
  "obligations": [
    {"verb": "route", "to": "youtube_analyze", "of": "deliverable"},
    {"verb": "prohibit", "what": ["web_search", "read_url"], "unless": "disclosed"},
    {"verb": "disclose", "state": "transcript_empty"}
  ],
  "satisfiable": true,
  "unsatisfiable": [],
  "seeded": true
}
```

| field | why #197 needs it |
|---|---|
| `id` | Every downstream `gate` verdict references it. Names alone are ambiguous: the same rule may bind twice in a turn (seed, then re-bind on a tool outcome), and those two bindings can have different evidence. |
| `obligations` | **The compiled obligations as they were at bind time.** Rule files are hand-editable and git-backed; a record naming only the rule forces #197 to read today's file and claim it governed a turn three weeks ago. This is corollary 1, and it is the difference between an explanation and a plausible story. |
| `satisfiable` / `unsatisfiable[]` | #191's bind-time unsatisfiability check (a `route` naming a tool that no longer exists). Makes "the rule bound but its tool was gone" a recorded fact rather than an inference from a later failure. |
| `seeded` | Whether the *prose explains* half actually reached the model's context. #190 decision: the model must never be ambushed by a gate. If a refusal follows a binding that was never seeded, that is an enforcement-point bug — #197's third repair shape — and it is only detectable if the seeding is recorded separately from the binding. |
| `evidence` | Duplicated from the `rule_eval` row deliberately: a mid-turn binding has no `rule_eval` row, so the record must stand alone. |

### 3.3 · `gate` — a verdict at an enforcement point

The workhorse. One shape for **every** gate in the system, rule-derived or hardcoded, so #197 and the ledger have one reader.

```json
{
  "kind": "gate",
  "turn": 7,
  "call": 3,
  "at": "gate",
  "gate": "rule.prohibit",
  "binding": "b1",
  "rule": "youtube-url-analysis",
  "tool": "web_search",
  "action": {"query": "smoleńsk raport podkomisji"},
  "verdict": "refused",
  "tier": 0,
  "evidence": {"obligation": "prohibit", "matched": "web_search",
               "disclosed": false, "route_used": false},
  "round": 1,
  "max_rounds": 2,
  "escalated": false,
  "message": "NOT EXECUTED — the rule 'youtube-url-analysis' routes this…"
}
```

| field | why #197 needs it |
|---|---|
| `at` | Enforcement point: `seed` \| `gate` \| `verify` \| `approval` \| `loop` \| `post`. #191 defines failure directions **per enforcement point**; without this the reader cannot tell which policy applied. |
| `gate` | Stable identifier of *which mechanism* decided — the inventory in §6 fixes the vocabulary. This is the ledger's primary key and the answer to "which of the twelve things refused me?". |
| `binding` / `rule` | Null for the hardcoded gates. Present, and joinable, for rule-derived ones. |
| `tool` / `action` | What was gated. `action` is the args **as gated** (after alias expansion, before any edit) — capped, and never the post-edit command, which is already on the `tool` step. |
| `verdict` | Closed vocabulary: `allowed` \| `refused` \| `held` \| `blocked` \| `advised` \| `stopped`. `advised` exists for the non-blocking `prefer_over` nudge, which today produces no record at all. `stopped` is the loop/stall/ceiling terminator. |
| `tier` | Same requirement as §3.1. A gate is Tier 0 by construction under #191's cost law; recording it makes a future violation of that law visible instead of merely slow. |
| `evidence` | §4. |
| `round` / `max_rounds` | **Bounded refusals are a mandatory #191 mechanic.** "Why did the model give up?" and "why did this escalate to me?" are both unanswerable without the round number — and a gate that lifted because its counter ran out is a *completely different* event from one that lifted because the model complied. The skill gate has this bug today (§6.2). |
| `escalated` | Whether it reached Tier 3 (human). Distinguishes "refused and the model complied" from "refused and the owner had to decide". |
| `message` | The exact refusal text handed to the model, capped. #190 decision 2 says every refusal must be instructive; whether it *was* is checkable only if it is recorded. "The refusal was instructive and the model ignored it anyway" is a distinct incident class from "the refusal said nothing useful", and they route to different repairs. |

**When a gate logs.** Not every gate on every call — twelve records per tool call is noise that will get switched off. The rule:

> **A gate logs when it is ARMED.** Armed means its precondition state is non-empty: the stop gate while `_pending_comment_response` is set; the skill gate while `_pending_skill_reads` is non-empty; the egress gate in a non-`user` origin with an egress tool; a rule gate while a binding is active; approval always (it always runs).

Consequence: the *absence* of a `gate` record means the gate was disarmed. For that to be a usable answer, the disarmed condition must be recoverable from session-level facts already in the log — `origin` (a `kind:"origin"` record), `roots` (`kind:"cwd"` / `kind:"trust_dir"`), the active rule corpus (`rule_eval.corpus`). Where it is not recoverable, the gate must log `verdict:"allowed"` with the reason. §6 names the one place where this bites today: auto-approval, which logs `"auto"` and no reason at all.

### 3.4 · Tool result envelope — **extend `tool`, do not add a kind** (#192)

The `tool` step already carries `name`, `secs`, `ok`, `summary`, `error`, and (for `run_command` and writes) `decision` / `command` / `output`. #192 replaces the prefix sniff that computes `ok`; it does not need a new record.

```json
{
  "kind": "tool", "turn": 7, "call": 3,
  "name": "youtube_analyze", "secs": 4.2,
  "summary": "url=https://youtu.be/…",

  "ok": false,
  "status": "incomplete",
  "verdict_by": "required_fields",
  "exit_code": 0,
  "decision": "approved",
  "required": {"declared": ["transcript"], "missing": [], "empty": ["transcript"]},
  "bytes": 575,

  "frame": "/…/state/aish/frames/ab12cd-browse-eon-pl.jpg",
  "frame_skipped": "",
  "frame_url": "https://eon.pl/mojeon/faktury",
  "frame_from": "https://eon.pl/mojeon",

  "console": ["uncaught: ReferenceError: grecaptcha is not defined"],
  "covered": {"by": "clb clb-container", "dismissed": false},
  "problem": "aish could not click 'Zaloguj': something the page calls 'clb clb-container' is sitting on top of it…",
  "unchanged": true,
  "signin": {"host": "eon.pl",
             "ok": false,
             "frame": "/…/state/aish/frames/9f31ab-sign-in-eon-pl.jpg",
             "frame_skipped": "",
             "console": ["error: Failed to load resource: recaptcha"],
             "covered": "clb clb-container",
             "verdict": "never_sent",
             "observed": {"credential_seen_leaving": false,
                          "refusal_status": false,
                          "page_said_no": false,
                          "declared_widget": "reCAPTCHA",
                          "body_to_own_origin": false}},

  "truncation": {
    "kept": 8000, "omitted": 19365,
    "head": 6000, "tail": 2000,
    "truncator": "tool_plugins",
    "cap_source": "backend:gemini-3.5-flash:1048576",
    "continuation": "sha256:ab12…", "offered": true
  }
}
```

| field | why #197 needs it |
|---|---|
| `status` | `ok` \| `incomplete` \| `failed` — the honest verdict. `ok` is **kept** as `status == "ok"` so the frontend needs no change and old logs are unaffected. |
| `verdict_by` | Which deterministic rule produced the status: `exit_code` \| `required_fields` \| `empty_output` \| `error_field` \| `gate` \| `exception` \| `prefix`. Without it, "why is this red?" is a guess. **`error_field` and `prefix` were added when #192 was built** (2026-07-31), each for a reason the spec had not foreseen. `error_field`: the canonical `youtube_analyze` shape is a 575-char JSON payload with `transcript: ""` beside a populated `error_log` and exit 0 — `empty_output` cannot see it (the payload is not empty, only the field that mattered was) and `required_fields` needs #193's contract, which does not exist yet, so without a third floor the phase would not have fixed its own motivating case. It reads a NAMED channel the wrapper author chose (`error`/`error_log`/`errors`), never prose. `prefix`: the legacy `startswith()` sniff still decides for native tools not yet enveloped, and it is recorded EXPLICITLY rather than left absent — absence must never be the evidence (corollary 2), and counting these rows is the honest measure of how much of the tool surface remains un-enveloped. |
| `decision` | `approved` \| `denied` \| `held` \| `blocked` \| `auto` \| `rejected`. **Was set only for `run_command` and writes.** A held or denied *plugin tool* logged no decision and `ok: true` — see §6.13. Any audit of these logs, the #185 ledger included, counted a held mutation as a completed one. **Built in #192 as ONE rule rather than a fix per site:** a `decision` in `{denied, held, blocked, rejected}` means the action did not happen, so `_emit_tool_step` forces `ok: false` / `status: "failed"` / `verdict_by: "gate"` last, whichever path set it. That was necessary because the defect is wider than §6.13's table — `run_command` sets `decision` in `_run_meta` but no `ok`, and `DENIED_RESULT` ("USER DENIED…"), `HELD_FOR_ADJUSTMENT` ("NOT RUN…") and `BLOCKED_RESULT` ("BLOCKED…") sniff as SUCCESS, so a denied *shell command* logged green too. Deriving both fields from one source also keeps them coherent: `ok` is defined as `status == "ok"`, and the envelope and `_run_meta` could previously disagree. |
| `required.declared` / `missing` / `empty` | The evidence behind `incomplete`. The declared list comes from #193's tool contract, which is a file that will be edited — so it is snapshotted here rather than read back later (corollary 1). **Built 2026-08-02 as the manifest's `returns:` field** (`docs/tools-layer.md`), required on the same fail-closed terms as `mutating`. `declared: []` means the tool declared `returns: text` — a real contract whose only term is non-empty output; the key's ABSENCE means `returns: none`, the recorded opt-out. Declared fields with a payload that is not a JSON object is `incomplete` with `payload: "not_json"`, or a wrapper could shed its contract by no longer printing JSON. |
| `bytes` | Real payload size before truncation. Makes truncation ratio measurable across the corpus, which is what turns "truncation manufactures improvisation" from a hypothesis into a counted signal. |
| `off_menu` | **(#444 H1)** `true` when the tool existed on the full menu but this task's menu did not carry it (`docs/tool-menu.md`). The call ran through the same `_dispatch` and gates as any other — so it says nothing about `ok`, `decision` or `status` — and it is never an unknown-tool outcome, which stays `error` starting `UNKNOWN_TOOL_PREFIX`. Absent otherwise, and absent on every call when the full menu was sent. Counted per tool by `aish tooluse`. |
| `comment` | **The sentence the owner typed on the approval card** (#323). Present on every path that refused or held because of one — `run_command`, the writes, the plugin gate, egress, mail-link, remember, browse, and the rule gate's owner card — and absent otherwise, because a comment that said nothing and no comment at all are different facts (corollary 2). It is the most CAUSAL input a turn receives: deny + comment arms the stop gate and ends the task, approve + comment HOLDS the action and orders a rework. It was carried as a field on the write path alone; `run_command` wrote it into **`output`**, and every tool gate left it only as prose inside the result text, landing in `error`. **The `output` conflation is the defect this row exists to end:** that key meant *what the command printed* on an approved step and *what the owner said* on a denied one, so no reader — `aish explain`, the ledger, a person — could read it correctly without already knowing `decision`. A field whose meaning depends on another field is the confident-false-record class, in the place a dossier looks first. Owner-authored is not the same as safe to store, so it goes through the SAME scrub as every other free text (`secrets.scrub`, via `agent._owner_comment`) and is capped at `COMMENT_CHARS` — the card is a text box he may have pasted a value into, and a value that reaches the log is on disk in plain text forever. Applied in `_emit_tool_step`, the one funnel both carriers (`ToolOutcome.meta` and `_run_meta`) pass through, so a future refusal site cannot add the field without the scrub. |
| `replaces` | **The `call` this action stands in place of** (#323). An approve-with-comment HOLDS action A and the model re-proposes B; nothing joined B to A or to the sentence that caused it, so the record read as two unrelated proposals. What it ASSERTS is exactly what the harness observed: *the first later call to the SAME tool in this turn while a hold was outstanding*. It is **not** a claim that the model actually reworked anything — the held call's own args and command are recorded, so whether B differs from A is the reader's own lookup, one step away. Per-turn, because `call` numbers restart each turn and a stale entry would join a replacement to another turn's id. Absent on a call with no hold behind it. |
| `frame` | **#289 slice 1.** A path into the evidence-frame store (`<state_dir>/frames`; the media store in logs written before #318, and those paths still resolve) holding a picture of the page as the model was SHOWN it — a REFERENCE, never the bytes: bulk bytes never enter the log, and the picture is purgeable on its own schedule. Written by the browse tools only. It claims nothing about what the model *saw* (the model is handed text and a control list), and it is a RECORD, so it is detection and never protection — nothing may be permitted or widened on the strength of it. The store is a bounded LRU, so a reference that no longer resolves is the ORDINARY end of a frame's life and reads as *purged*, never as *never captured*. |
| `frame_skipped` | Why there is none, when there is none. **Written today: `hands` \| `failed`.** `password` \| `unknown` are **read-only since #320** — no writer emits them and both remain in the vocabulary, because they are in logs already on disk and a reader that cannot render a word an older writer emitted turns a recorded fact into a blank. Retiring an entry retires the WRITER, never the reading of it. `password` named what was SEEN (a password box), never what the page WAS; it was removed because aish never types a password on the browse path, so the frame it refused was an empty login form. `unknown` is a page that would not answer that check and stays apart from `failed`: a capture that broke and a page that would not say what it was route to different repairs. A closed vocabulary, because two renderers read it back and free text would drift between them. Written only when `frame` is empty; a step carrying NEITHER is the third state — a log written before frames existed, or a tool with no page — and must never be reported as an empty capture (corollary 2). |
| `frame_url` / `frame_from` | **What the picture is EVIDENCE OF**, rather than merely what it is of: the address the shutter fired at, and the address the page came FROM when the action moved it. Both are CARRIED, never re-derived by a reader — the writer (`web.BrowseView.remember`) is the only side that holds the page before and the page after, and a second answer computed downstream is a second thing that can disagree. `frame_from` is present only when the page actually moved: *navigated from the page it is still on* is a sentence with no content, and its absence beside a present `frame_url` is the positive statement *the address did not change* — the dead-control signal, on the FIRST press. Written only ALONGSIDE `frame`, because the claim is about the picture; a step with no picture has nothing for them to caption. A frame with neither is a log written before this, and neither renderer invents a caption for it. |
| `console` | **What the PAGE wrote to its own console during this action** — errors, warnings and uncaught exceptions (`pageerror`, which is the one a thrown handler produces and the one that matters most), bounded by `CONSOLE_MAX_MESSAGES` and `CONSOLE_MESSAGE_CHARS`, with the count of anything the cap refused stated in-band. Absent entirely on a clean page: a key saying the console was empty and a page nobody listened to are different facts, and the second is what a pre-#320 log is. **PAGE-AUTHORED**, so it is outside content wherever it is read back — every renderer labels it as the page's words and none may treat it as aish's own account. Scrubbed for stored secrets on the way in (`agent._scrub_page_console`), because a login page that echoes a rejected password into its own error text writes it here as readily as into the document, and a value that reaches the log is on disk in plain text forever. And it is a RECORD: nothing may be permitted, widened or checked less carefully because the console is now captured. **Recorded always, surfaced on anomaly** (2026-08-26): the field is unconditional, but the chat timeline draws it only on a step that also recorded aish's own observation of something going wrong (`ok: false`, `problem`, `unchanged`, or an undismissed `covered`) — most sites log errors on every healthy page, so an unconditional rendering painted working steps as failures, which is a claim nothing checked. `aish explain` prints it wherever it was recorded, because a dossier is opened deliberately about one turn and is where a clean step's console remains reachable. |
| `covered` | **What was found SITTING ON TOP of the control this action pressed** (#321) — `{by, dismissed}`, where `by` is the covering element in the page's own words (id, class or tag, collapsed and bounded at `browse.COVERED_NAME_CHARS`) and `dismissed` says the consent list took it down and the control came clear. Written by the browse tools only, and only from the rung where a real click already failed. It is here for the reason `console` is and it is a SEPARATE key for the reason `signin` is: a press that never landed writes nothing to a console — nothing ran — so the driver is the only witness, and the fact is **aish's own observation** rather than the page's account of itself, which is why it may be spoken above the untrusted banner where a console line may not. Only the quoted element NAME is page-authored, and it is scrubbed on the way in beside the console lines and drawn as text by both renderers. Absent when nothing covered anything, which is the ordinary case — a key saying "nothing was in the way" and a step written before this are different facts (corollary 2). **What it cannot say:** a press that lands on the right element and is ignored by a broken handler produces no interception and no console line, so an absent block is never evidence that a press worked. And it is a RECORD: nothing is permitted, widened or checked less carefully because it exists. |
| `signin` | **The automatic sign-in that happened INSIDE this call** — `{host, ok, frame \| frame_skipped, console, covered, verdict + observed}`. `covered` is the same fact as the key above, for the SIGN-IN page's own submit button, and is a bare string because the sign-in path has no consent-dismissal retry to report. Written by `browse` and `read_url`, and by `browse_act` and `browse_fill` when the act LANDED on the login page the owner recorded and aish signed in there (same shape, same rules — the act path's sign-in is the open path's, loaded at the address the act landed on). It is deliberately NOT hung on `frame`: that key claims *the page the model was SHOWN*, and the model is never shown the sign-in page — it is a different document, on a page it did not ask for and cannot name, so borrowing the key would state a guarantee wider than the capture enforces. A key on the existing `tool` step rather than a new kind, because a kind with no renderer opens an empty live trace card (§1.2) and this needs none. `host` is what says an attempt happened: no `host`, no block — an empty one would read as an attempt with nothing to show (corollary 2). `ok` is the attempt's OUTCOME and is `SignInResult.ok` verbatim: the session SEEN to come up — the walled URL read afresh and no longer asking — and nothing weaker. It is written `true` or `false` for every attempt, unlike the evidence keys beside it, because an outcome is a fact about every attempt and an absent-means-false reading would make a failed attempt in a new log indistinguishable from an attempt in a log written before the key existed; absent is therefore exactly the third state, an older log, and a renderer says nothing about the outcome there. Its `frame_skipped` vocabulary and its console are the same as the fields above, under the same rules.<br><br>**`verdict` and `observed` (#325)** — the failure table's token and the observations it was a function of — are specified in 3.4.1 below, because the pair has rules of its own about when it may be written at all. |
| `problem` | **aish's OWN sentence that this action could not be carried out as asked** — `Snapshot.problem` verbatim: a control that could not be resolved, a stuck press (`COVERED_STUCK` / `STUCK_NOT_COVERED`), a batch that refused. Carried because the tool-level verdict cannot say it: a browse whose action failed still returns a page, so the result sniffs `ok` — which is how a renderer deciding what to surface had nothing to key on, and every noisy page's console was painted as failure instead (the 2026-08-26 finding on #320's record). An observation already spoken to the model above the banner, now written down; never a verdict. aish-voiced but it QUOTES page-authored names (a control's label, a covering element), so it is scrubbed on the way in by `agent._scrub_page_console` beside the console lines and drawn as text by both renderers. Absent when the action went as asked, which is the ordinary case (corollary 2). |
| `unchanged` | **The action's delta against the page this chat was last shown came back EMPTY** (`Delta.empty`) — the "did that click work" fact, delivered on the first press. `true` or absent. Written ONLY where a delta was actually computed (the change-report path); a full-page report observes nothing about change and writes nothing, so absent means *not observed*, never *it changed* (corollary 2). It is the one anomaly on this step no other key carries: a press that lands on the right element and is ignored by a broken handler sets no `problem`, no `covered` and no error — and it is exactly the step whose `console` is the other half of the answer. An observation and NOT a verdict: a press that legitimately changes nothing on the page (a copy button) records it too, which is why every renderer words it as the fact ("nothing on the page changed") and never as a failure. |
| `phases` | **Where a driven action's seconds went** (#348, #351), in milliseconds. Top level: `settle_ms`, `enumerate_ms`, `frame_ms`, `act_ms`, `bar_ms` (the bar the settle was held to), `controls`, and on a batch `steps` and `stopped_at` (the step it died on). A `settle` block: `waited_ms`, `polls`, `idle_ms`, `first_quiet_ms`, `last_arrival_ms`, `last_meaningful_ms`, `traffic_waited_ms`, `kinds`, `released`. A `sections` block (#361): `named`, `anon`, `named_chars`, `anon_chars` — how much of the tiled page the walk could NAME on first sight, the standing measure behind the deferral of per-site structure memory. A `reach` block (#370): `hidden` (controls the MAX_CONTROLS cap left out), `unreachable` (controls the reachability walk dropped), `reasons` (the per-reason counts `REACH_JS` returned — `off-canvas`, `outside-scroll-range`, `clipped`, `behind-a-dialog`, …), and since #372 an additive `revealable` (controls listed as hidden-but-revealable on a checked signal) — kept APART from `unreachable` on purpose, so the `invisible` tally keeps meaning what #370 measured with it, so *why a control was not pressable* is answerable from the log instead of re-derived from a screenshot. Written by the browse tools only; absent on a call that never reached a page (corollary 2). Every value is aish's own clock or its own count, so §8.6 is untouched.<br><br>**`released` is a closed vocabulary** — `quiet` | `timeout` | `unknown` | `torn` | `quiet_with_traffic` — for the reason `frame_skipped` is one: a wait that ended at its ceiling and a wait that ended because the page went still are different facts, and reading the first as the second is how a timeout comes to be reported as a finished page.<br><br>**`last_arrival_ms` and `last_meaningful_ms` are SHADOW measurements**: the last time the page moved at all, and the last time it moved in a way a reader would call content. They exist to say what a shorter release bar WOULD have cost, per real page. Both are recorded and never read — in particular the bar they might license must not be shortened by the wait that measured them. `-1` on either means *not seen while looking*, which is weaker than *did not happen*: the probe installs on the first poll and cannot see before itself. `first_quiet_ms` is likewise -1 when the first poll did not answer, never 0. `kinds` is a DELTA over the wait, not the document's running total. Rationale and the measured numbers live in `docs/browser.md`. |
| `pressed` | **What was ACTUALLY pressed on the live page** — `{n, kind, label, to}`, off the control the act resolved on the page AS IT IS NOW, not off the model's target string. It is the fact the step could not state: a browse press recorded `summary: "target=press:c17·…"` and nothing about which control that number became, so the Ananasowa mis-press (session-20260908-141833 — `press:c17` was "Garaż Bluszczańska" and the site switched to "Ananasowa", the control one position earlier) logged as a clean success and could be found only by reproducing it. `label` is the control's durable `address`; `to` is a link's elided destination, absent for a non-navigating control. It also carries what the press gate read about the control — see *What `pressed` says about the control*, below the table. Written by `browse_act` only, on a REAL press — a refusal presses nothing and writes nothing, so absent means *no press happened here*, never *the press is unknown* (corollary 2). It is **aish's own observation of its own act**, like `covered`, so it may be read back above the untrusted banner; the `label` is page-authored (the control's name) and is scrubbed on the way in beside `problem` and the console (`agent._scrub_page_console`). It states what was pressed, never that the press had its intended effect — `unchanged` and `console` are the other half of *did it work*. The companion `asked` (what the card was about, from the shown snapshot) is the model-side view; it is not yet recorded, because the shown snapshot has already advanced to the new page by the time the step is emitted, so it needs capture before the call — a follow-up. `TestTheTracePressedRecord` pins the record and its carriage onto the step; `TestThePressedLabelIsScrubbed` pins the scrub of its page-authored label; `TestTheNeedleDoesNotMoveTheControlItPresses` and `TestActNeedleNeverReordersByNumber` pin the mis-press fix the record was built to make legible. |
| `truncation.truncator` | `tools` \| `tool_plugins` \| `history_trim` \| `web`. **This single field is what Session B got wrong.** Truncators with their own markers are unguessable; naming the one that cut is the entire diagnosis. `web` is the fourth, added with #274 — a PAGE cut (`read_url`, `browse`, `browse_act`, `browse_fill`) recorded nothing at all until then, which is how a model came to report the first 40 of a 250-row list as the whole thing and the log had nothing to say about it. |
| `truncation.cap_source` | Where the cap came from. #192's job is to make caps track the real backend; a log recording the cap but not its provenance cannot show whether that landed. One of `num_ctx:<window>`, `backend:<spec>:<window>`, `constant:_OUT_HEAD+_OUT_TAIL`, `constant:PAGE_MAX_CHARS`, `constant:DOCS_MAX_CHARS` — the last two kept apart because a whole-page read and a topic-narrowed one are cut by different budgets, and a record naming the wrong one is worse than none. |
| `truncation.offered` | Whether a continuation was actually handed to the model. "Improvised after a dead end" and "improvised despite being offered page 2" are different incident classes with different repairs. |
| `truncation.continuation` | The content-addressed cache key. Makes a later paging call joinable to the call it continues. |
| `sandbox` | **How a `run_command` ran, and what the kernel refused it** (epic #462 S1, `docs/sandbox.md`). On every `run_command` step that RAN (`decision: "approved"`) from S1 on, and on a cardless one refused for want of a sandbox; a step whose command never ran (denied, held, blocked, a bare `cd`) has none. So on a step that ran, absence means *written before the key*, never *ran unconfined*. Confined, FAILED run: `{confined: true, tier: "read_only", refused: [{process, op, target}], refused_seen, sample: true, log_ms, log_reads, nonce, started, log_error?}`; confined, SUCCEEDED run (exit 0): `{confined: true, tier, deferred: true, nonce, started}`, the sample arriving later in a `sandbox_refusals` record (§3.21) — `refused` is distinct (process, op, target) from kernel log entries tagged with the run's `nonce`, capped at `REFUSAL_SAMPLE_MAX` (20) with `refused_seen` the total; `sample` is always `true` because the kernel collapses repeats and drops lines under load, so an empty `refused` is NOT evidence nothing was refused; `nonce` + `started` let a reader query the log again. `log_error` says the log could not be read at all. A detached job: `refusals_read: false` instead of the sample. Unconfined: `{confined: false, why: "card" \| "allowlist"}` (a click, a prefix rule — sandboxed from S3 and S2; a `!` command the owner typed is not a tool step), or `{confined: false, unavailable: <what was observed>}` on a refused (`decision: "rejected"`) cardless command when the sandbox could not take it. Every value is aish's own observation or the kernel's; `target` is a path the command named, newlines shown escaped (a file name cannot forge a second refusal — `docs/sandbox.md`). |

**What `pressed` says about the control.** Since 2026-12-08 the record carries **the facts the press gate reads about that control, never the gate's verdict**, each absent when false or empty: `worded` (the name said it commits — the reason a control draws a card of its own on a granted site), `words` (the entries of the mutating word list its name contains, present on a navigating link too, where they decide nothing), `submits`, and `declares` — what the page itself declared the control to be, as closed tokens only: `expanded` / `pressed` (`true`, `false`, `other`), `haspopup` (the ARIA values, else `other`), `controls` and `summary` (`true`), and for an anchor `href` (`absent`, `empty`, `fragment`, `javascript`, `address`). No page-authored string rides `declares` (`browse.declared` drops anything outside the set), so it needs no scrub. One rule reads it: a control declared a disclosure (`expanded` in either state, or `summary`) that submits nothing and sits in no modal is a read (`browse.shows_or_hides`, `docs/browser.md`), so on such a control `worded` is absent while `words` still says what its name contains. `TestTheTracePressedRecord`; `scripts/verify_declares.py` runs the shipped enumeration in real Chrome.


#### 3.4.1 · `signin.verdict` and `signin.observed` — what a failed sign-in was, and what was SEEN of it (#325)

**They travel together or not at all.** `verdict` is `signin.judge_a_failed_sign_in`'s return verbatim, and `observed` is a §4 evidence object under §4's rule — *the inputs the verdict was a function of, never a rendering of the verdict*. A token with no inputs beside it is exactly what §4 forbids, so a writer that has one without the other writes neither.

**`verdict` is a closed vocabulary of four**, and each one is a PAIR of observations rather than an explanation: `refused` (the value was seen leaving and something said no to it) \| `contradiction` (something said no and nothing was seen leaving — the two observers disagree, which is stated and never resolved) \| `never_sent` (nothing carrying it was recognised leaving) \| `unexplained` (it left and nothing aish trusts judged it). **There is deliberately no token that names a cause, and adding one is forbidden.** `FAILED_CAPTCHA` sat in that vocabulary, was selected by a script tag, and put *"reCAPTCHA refused the sign-in"* in front of the owner for weeks about a widget that had never been given anything to refuse (#321). A vocabulary that offers a cause will be handed one.

**`observed` has five keys** — `credential_seen_leaving`, `refusal_status`, `page_said_no`, `declared_widget`, `body_to_own_origin` — and in that order they are: the fence WATCHED the value leave (armed and sent; an absence here is an absence from a matcher with declared blind spots, never proof that nothing was sent); the site answered a request the fence recognised as carrying it with a refusal status (401 only — 403 is a bot wall); the page's own machine-readable error APPEARED in answer to the submit (`aria-invalid`, or a live region that was not saying it before — what it is a statement ABOUT is not settled by this field); the anti-automation widget the page DECLARES about itself, or `""`; and a body went to one of the site's own origins in the submit window.

**The last one is the raw observation and not the conclusion drawn from it.** *aish could not recognise what it submitted* is `body_to_own_origin` AND NOT `credential_seen_leaving` — two facts, and the second is already a key here. Recording the derived answer beside its own inputs is two fields a later edit can leave disagreeing, so the reader recomputes instead.

**Every key inside `observed` is written unconditionally, `false` and `""` included.** The GROUP's presence is the discriminator, so inside a group that is there a `false` is a thing aish looked for and did not see. Two of these route to opposite repairs — *chase the gesture* and *chase the matcher* — which is precisely the case §8.5's zero-versus-omitted rule exists for, and one nesting settles it instead of five sentinels. (`_call_result` in `agent.py` solves the same problem the other way, by omitting `model_call` rather than zeroing it.)

**§8.6 needs no exception here.** Four booleans and one canonical brand name from `signin._CAPTCHA_TOKENS` — aish's own word for a token it matched, never a span of the document. So unlike `console` nothing page-authored passes through, and no credential can: not the value, not its length, not a digest of it.

**What the absence of the pair cannot say.** It means the failure table did not run OR the log was written before this, and a reader cannot tell which. A success, a second factor, a press something was covering, and every ending before the submit all reach no table, and none of them grows a token — a verdict invented for an attempt nothing evaluated is the defect this record exists to end. And it is a RECORD: detection, never protection. Nothing may be permitted, widened or checked less carefully because these five exist.

A continuation fetch is an ordinary `tool` step with `"page": 2, "source": "cache", "continuation": "<key>"` — so "the wrapper re-ran for page 2" (the thing #192 forbids) is visible rather than assumed, and "was the continuation this call offered ever used?" is a join rather than a guess.

**This clause said `"from": "cache"` for a year and the code has always written `"source"`, because `from` is a Python keyword and cannot be a kwarg — `ToolOutcome(text, from="cache")` is a syntax error.** A binding spec that cannot be implemented is a spec nobody follows, and it was noticed only when #274 came looking for the field. Corrected to what the runtime emits rather than the other way round: `"source"` is already in every log ever written. `TestTheContractSaysWhatTheCodeDoes` reads this file so it cannot drift again.

**A native tool may carry EVIDENCE without claiming a verdict (#274).** None of the `verdict_by` rules describes "a page came back", so a page read states no `status` and the legacy prefix sniff still decides it — and still records itself as `verdict_by: "prefix"`, which keeps the un-enveloped count honest. The `truncation` block travels alongside. `_emit_tool_step` therefore MERGES the sniff's verdict into whatever the value carried instead of replacing it; replacing was the original shape, and it silently discarded the evidence of every native tool that had any.

The recording seam is `web.PageCut` — one per tool call, never module state, because `read_url` runs on the parallel read path and a recorder on the agent would attribute one read's cut to another read's result. It is the same reasoning that put a tool's verdict on the VALUE (`tools.ToolOutcome`) rather than on the agent, and the envelope is built by `web.sealed` as the very last step, since every string operation above it composes banners and control lists onto the body with `+` and would drop it. `TestAPageCutWritesItselfDown` pins the record, `TestTheRecordReachesTheTrace` pins that it survives the funnel, and what a reader does with it is `docs/diagnostics.md`, *Worth a look*.

### 3.5 · `trim` — the third truncator, currently silent (#192)

`Agent._trim_tool_message` destroys every prior tool output down to 200-char stubs at the start of every task, unconditionally, and records **nothing**. It is the truncator with the largest blast radius and zero evidence. It cannot ride the `tool` step (it edits history, not a call), so it gets its own renderless kind:

```json
{"kind": "trim", "turn": 8, "policy": "eager_stub",
 "affected": 6, "bytes_before": 31402, "bytes_after": 1200,
 "keep_chars": 200, "budget": null,
 "cap_source": "constant:TRIM_KEEP_CHARS",
 "oldest_first": false}
```

`policy` is `eager_stub` \| `budget_oldest_first` (the `keep_history=True` resume path) \| `mid_task_budget` \| `delivered_images` \| `overflow_oldest_first` (#388 — the same oldest-first loop trimming to a target the provider's over-window rejection forced, below the standing budget; its `cap_source` is that target's own constant, never the history budget it deliberately ignored) \| `lost_connection_oldest_first` (#419 — the same trim, to the same `OVERFLOW_TRIM_FRACTION` target, after a `local:` call lost its connection on two sends; mid-turn, like the overflow one). The last three postdate this section and are recorded here so the enumeration does not lag the code. `budget` is the char budget when one applied, `null` when the trim was unconditional — which is exactly the fact #192 says is wrong and which no current record states.

**On `local:` (#415) the budget is in estimated tokens of the whole request**, and a budgeted trim says so with `unit: "tokens"`, `estimate_before`, `estimate_after`, `low_water` (where a triggered trim aims to stop) and `fits` (`estimate_after <= budget`); `bytes_*` stay characters of message content. Three policies join the enumeration: `turns_oldest_first` and `mid_task_turns` stub earlier turns' own words (the owner's messages and the replies) once no tool output is left — `stubbed[].tool` is then the message's role — and `over_budget` (`affected: 0`, `fits: false`, at most once per task) says a request went out ESTIMATED over the budget with nothing left to cut. It is aish's estimate and nothing refused the request (`docs/agent-core.md`, #416). `mid_task_turns` and `over_budget` are mid-turn (`explain.MID_TURN_TRIM`, and the same list in `app.js`). Each `local:` call's `reasoning` record carries `prompt_estimate: {tokens, basis: "anchored"|"ratio", chars, chars_per_token, ratio_source}` (`ratio_source`: `constant:DEFAULT_CHARS_PER_TOKEN:2.0`, or `learned:min_of_<n>`, suffixed with the sparse-ledger taper `*SPARSE_FLOOR_taper:<factor>` until `SAMPLES_KEPT` (20) samples stand behind it; see #416) beside `tokens`, the server's own count — both numbers, never a cause for their difference.

**#429 adds two policies and four fields.** `args_oldest_first` (preparing a task) and `mid_task_args` (between calls, mid-turn) cut earlier calls' argument values; `stubbed[].tool` is `assistant`, `bytes_*` are unchanged by construction, and the record carries `arg_chars_before` / `arg_chars_after` — the tool-call arguments as the request carries them (JSON text inside JSON). `skipped_longer: n`, on any trim record, counts messages the pass reached whose stub would have been no shorter than the text, and so were left whole. And a `local:` pass that was planned and NOT applied — it would free under `MIN_TRIM_YIELD_TOKENS` and leave the request over its budget — records under the pass's own policy with `affected: 0`, `fits: false`, `estimate_after == estimate_before`, `could_free` (estimated tokens the plan would have freed: `estimate_before` — anchored when the server's count stands — minus the whole request at the learned ratio after the plan, since any rewrite drops the anchor; negative when the rewrite would have RAISED the estimate, #439) and `min_yield` (the floor), at most once per task per pass policy (so a boundary and a mid-task one can both appear) and again after any pass that did rewrite. A pass that planned nothing at all writes no record, as before (`_record_trim` never wrote one with nothing stubbed); on `local:` `over_budget` still says the request went out over. Readers key on the presence of `could_free`, never on `affected: 0` alone (`over_budget` has that too).

### 3.6 · `tool_check` — birth check (#193)

```json
{"kind": "tool_check", "turn": 12, "tool": "youtube_analyze",
 "phase": "birth", "attempt": 1,
 "check": {"args": {"url": "https://youtu.be/…"}, "source": "model_supplied"},
 "path": "dispatch",
 "status": "failed", "exit_code": 1, "verdict_by": "exit_code",
 "required": {"declared": ["transcript"], "missing": ["transcript"]},
 "stderr": "ModuleNotFoundError: No module named 'youtube_transcript_api'",
 "offered": false}
```

| field | why #197 needs it |
|---|---|
| `phase` | `birth` \| `recheck` \| `manual` (`aish tool check`). #190's accepted residual risk is that a birth check is a *one-time* verdict — `youtube_analyze` passed at 11:17 and failed at 11:22. "Passed at birth, failing at use" must read as exactly that, not as a contradiction. |
| `path` | `dispatch` \| `none`. The entire point of #193 is that the check runs through the **real** dispatch path — the mismatch between "worked in my shell" and "works under dispatch" is the bug class that shipped. If that claim is unrecorded, a future regression routing it through a shell is undetectable. |
| `attempt` | Correct-and-retry rounds. Makes the #190 audit's churn signal (five `create_tool` attempts for `gh_issue_create`) countable instead of a hand audit. |
| `offered` | Whether the tool was exposed after this verdict. #193's contract is "fail → not offered"; a green log with `offered: true` after a failure is a gate bug. |
| `check.source` | `model_supplied` \| `stored`. A stored check is a regression test; a model-supplied one is a fresh claim. |

### 3.7 · `admission` — memory admission control (#194) and the near-duplicate gate

One kind covers both, because both are "a write to the knowledge corpus was classified and possibly redirected". `target` names which corpus: `"memory"` (`save_memory`), or `"skill"` since the gate reached `create_skill`/`plan_skill` (#380).

```json
{"kind": "admission", "turn": 9, "target": "memory",
 "name": "youtube-analyze-transcript-failure-policy",
 "verdict": "redirected",
 "classification": "behaviour",
 "tier": 0,
 "evidence": {"rail": "phrasing", "matched": ["if … fails", "never"],
              "tool_names": ["youtube_analyze"], "sim": null},
 "destination": "rule",
 "message": "NOT saved — this is a behaviour, not a fact. …",
 "chars": 184}
```

```json
{"kind": "admission", "turn": 4, "target": "memory",
 "name": "custom-tool-shebang-validation-rules",
 "verdict": "refused_duplicate",
 "classification": "fact",
 "tier": 1,
 "evidence": {"mode": "semantic", "sim": 0.612, "floor": 0.55,
              "against": "always-use-python-uv"},
 "destination": null,
 "message": "NOT saved — a similar memory already exists — always-use-python-uv: …"}
```

| field | why #197 needs it |
|---|---|
| `verdict` | `admitted` \| `redirected` \| `refused_duplicate` \| `refused_invalid`. |
| `classification` + `evidence` | A scored or judged classifier is right *at a rate*. Recording the inputs is the admission price (#190 decision 8). For the near-duplicate gate specifically, `sim` and `floor` are the fields that would have told us months ago whether `DEDUP_MIN_SIM = 0.55` is calibrated — it is currently documented as "provisional until measured on the live corpus" and nothing measures it. |
| `destination` | `rule` \| `tool` \| `issue` \| `null`. #197's repair loop requires diagnoses to end at a **named destination**; the ledger counts whether redirects were followed. |
| `message` | The redirect text. Same reasoning as `gate.message`: #194's whole claim is that the refusal is instructive. |

> **Design fork 2 — recording whether a redirect was followed.** A `followed` field cannot be set at write time (it is knowable only later, if at all). Options: (a) leave it out and let the ledger correlate a later `binding`-creating rule file or `tool_check` in the same session; (b) emit a second `admission` record with `verdict:"redirect_followed"` when a rule/tool lands within N turns of a redirect.
> **Recommendation: (a).** (b) requires the harness to guess causality, and a wrong guess in a ledger that measures improvement is worse than a missing number. Flagged because it is the one #197 counter that correlation may not deliver cleanly.

### 3.8 · `knowledge` — two changes to an existing record (#183 generalised)

The preflight record is the template #197's abstention requirement generalises from. Two defects.

**(a) It is suppressed when nothing is injected.** `run_task` emits the step only under `if preload.names:`. So "preflight ran and selected nothing" and "preflight never ran" are the same log. This is *exactly* #190's key falsification — established by absence, provable only by someone who knows the emitting code. **The step must always be emitted for a task that reached preflight.**

**(b) It records only what won.** #197's primary question is "why didn't this fire?".

```json
{"kind": "knowledge", "turn": 3, "mode": "semantic",
 "items": [{"label": "trippy-hotel-search", "kind": "skill", "sim": 0.512, "rail": 3}],
 "floors": {"inject": 0.35, "rail": 0.24, "top": 4, "budget_chars": 3200},
 "corpus": {"active": 67, "pinned": 9, "scored": 58},
 "query": {"chars": 31, "context_used": true, "context_chars": 400},
 "considered": [
   {"label": "youtube-analyze-transcript-failure-policy", "kind": "memory",
    "sim": 0.191, "rail": 0, "why": "below_floor"},
   {"label": "long-playbook", "kind": "skill", "sim": 0.402, "rail": 0,
    "why": "budget_exhausted"}
 ],
 "truncated": 3}
```

| field | why #197 needs it |
|---|---|
| `floors` | **The thresholds in force at the time.** #183's calibration failure was partly invisible because the floor lives as a constant in source: a log recording the outcome but not the threshold cannot be re-examined after someone moves the constant. This is the sharpest instance of "evidence, not conclusions" in the whole document. |
| `corpus.pinned` | Pinned standing rules never compete for preflight slots (#183). Recording that they were *excluded by policy* closes "why wasn't my standing rule injected?" with an answer instead of silence. |
| `query.context_used` | Whether prior user turns joined the embedding query (the short-task branch). It changes the meaning of every `sim` in the record. |
| `considered[]` | The abstentions: entries that were scored and not injected, with the reason. `why` is a closed vocabulary: `below_floor` \| `budget_exhausted` \| `oversized` \| `pinned_excluded` \| `outranked`. |
| `truncated` | Considered rows dropped by the cap. |

`items[]` keeps its current shape exactly (`label`, `kind`, `sim`/`rail` or `score`) — `curate.scan_ledger` reads it and must not break.

**(b)'s below-floor slice is built, on `context` (#435).** `context.preload.near_misses` (§3.10) carries the `below_floor` rows within a fixed band, each with its own floor — the per-row form of `floors`, which a row needs because the keyword and plain rails turn entries away at different bars. It rides `context` rather than this step because this step still suppresses itself when nothing was admitted ((a) above), and the turns that admitted nothing are the ones whose misses matter most. `outranked`, `budget_exhausted`, `oversized`, `pinned_excluded` and the record-level `floors` remain unbuilt.

**`reminder` (#396, shipped 2026-09-20)** — the content address of the message the items were injected AS.

```json
{"kind": "knowledge", "turn": 3, "mode": "semantic",
 "items": [{"label": "trippy-hotel-search", "kind": "skill", "sim": 0.512, "rail": 3}],
 "reminder": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"}
```

| field | why a reader needs it |
|---|---|
| `reminder` | The full sha256 hex (`evidence.digest_of`) of the per-task system message `run_task` appended at seed — `task_reminder`'s output: the time note, the rules in force and the preloaded knowledge in one string — computed on the SAME immutable string the message carries (the local is never reassigned between the append and the emit that stamps it). The `brief` written at the turn's first model call records that message as one of its system parts (the `brief` record is specified in `docs/diagnostics.md`, not here) under the same digest (`_system_evidence` calls `evidence.put`, which returns `digest_of` of the same bytes), so `reminder == brief.system[i].digest` is an exact join and needs no fact about where the loop puts its messages. Written by the writer that built the message, never re-derived from the brief; a bare digest, no bytes, so §3.10's names-only rule is untouched — the text still lives once in the evidence store and `purge` still reaches it. Absent only on a log written before the key (corollary 2: the step is emitted only when something was preloaded, so absent-key and absent-step are different facts). |

**How a reader joins, in this order** (`explain._reminder`, `located` on the step says which):

1. **By digest** (`located: "brief_digest"`) when the record carries `reminder`: the one brief part whose `digest` equals the stamp, at whatever `at` it sits. Two parts with the same digest — identical bytes at two positions — are `not_located` (the reader cannot say which `at`), not a pick.
2. **By position** (`located: "brief_position"`) only when the record has NO stamp — a log older than this key: the one system part not at position 0, on the writer's word that it keeps exactly one per-task system message beside the standing prompt (#386). A brief of another shape is `not_located`.
3. **A stamp that matches no part is `not_on_brief`**, a state of its own — the writer said which message it made and the brief has no part with that digest. It is NOT `not_located` (that one means *the reader cannot tell*; this one means *the two records disagree*), and it is never a fallback to rule 2: the brief may well have the positional shape, so position would FIND a text, and showing it would be a guess wearing the stamp's authority. The renderer says the two records disagree and names no cause — *why* they disagree is not on record, and "aish does not know why" is the sayable ending (`docs/agent-core.md` L8).

**`entities` (slice 2, 2026-11-12)** — what the name rail selected (`docs/knowledge-layer.md`, "Files on people, organisations, accounts and interests"), present only when it selected something: `{"preloaded": [{label, kind}], "pointers": [{label, kind, lines}], "ambiguous": [{labels, kinds}]}`. `label` is the file's name (or its slug while unconfirmed), `kind` one of `person`/`org`/`account`/`interest`, `lines` the COUNT of *Read somewhere* lines a pointer stands for — names and counts only, never a fact, per the names-only rule. Additive key; `items[]` keeps preflight's entries alone, so `curate.scan_ledger` (§8.8) is untouched. The step is now also emitted when the rail selected something and preflight admitted nothing (then `items: []`), so absent-key on a step means the rail matched nothing; absent step still means nothing was preloaded by either.

```json
{"kind": "knowledge", "turn": 3, "mode": "semantic", "items": [],
 "entities": {"preloaded": [{"label": "Anna Kowalska", "kind": "person"}],
              "pointers": [{"label": "Anna Kowalska", "kind": "person", "lines": 2}],
              "ambiguous": []},
 "reminder": "9f86d0…"}
```

The three refusal states #386 shipped (`not_recorded` with its two `why`s, `purged`, `not_located`) are unchanged in meaning; `not_on_brief` is a fifth beside them. `TestTheKnowledgeStep` (`tests/test_explain.py`) drives the real seed path and pins `reminder == digest_of(<the system message the fake backend received>)` and `located == "brief_digest"`, an unstamped fixture resolving positionally, the disagreeing fixture refusing, and a three-part brief resolving by digest where position could not; `tests/js/test_knowledge_step.js` pins the wording of each join and the causeless wording of `not_on_brief`.

### 3.9 · `incident` — the #197 unit itself

Written when the owner points at a failure and aish produces an explanation. It lives in the session where the complaint was made and *references* the session under analysis.

```json
{"kind": "incident", "id": "inc-20260730-1",
 "pointed_at": {"session": "session-20260730-112152-153277.jsonl", "turn": 4},
 "class": "rule_did_not_bind",
 "confidence": "recorded",
 "evidence_refs": [
   {"session": "session-20260730-112152-153277.jsonl", "turn": 4, "kind": "rule_eval"},
   {"session": "session-20260730-112152-153277.jsonl", "turn": 4, "call": 1, "kind": "tool"}
 ],
 "gaps": ["no rule_eval record — session predates the rules engine"],
 "repair": {"destination": "rule", "target": "youtube-url-analysis",
            "action": "amend_trigger", "applied": false}}
```

| field | why |
|---|---|
| `class` | Closed vocabulary — the recurrence metric is meaningless if the classes drift. Proposed set: `no_rule_existed`, `rule_did_not_bind`, `rule_bound_but_ignored`, `gate_did_not_refuse`, `tool_failed_silently`, `truncation_hid_evidence`, `knowledge_not_retrieved`, `knowledge_ignored`, `memory_used_as_repair`, `unverified_deliverable`. |
| `confidence` | `recorded` \| `partial` \| `inferred`. **Load-bearing.** It is the boundary between an explanation assembled from evidence and the Session-B guess with better framing. An `inferred` incident is a legitimate output — but it must be labelled, and it must not be counted in the improvement metric with the same weight. |
| `evidence_refs[]` | Resolvable pointers. This is why §2's `turn`/`call` ids exist. |
| `gaps[]` | Where the log could not answer. #197: *"Where the log cannot answer, it must say so rather than infer."* A record with an empty `gaps` list and `confidence: recorded` is a strong claim; the field forces it to be made explicitly. |
| `repair` | The named destination. `applied` is set when the mutation lands (a rule file written, a `tool_check` passed). |

### 3.10 · `context` — what the model was TOLD (#208)

**BUILT (2026-08-02).** Emitted at seed, next to `rule_eval`, on every task that reached index composition. Renderless.

The other nine records answer what the model **did**, what **governed** it, and what it **stored**. None of them answers what it was **given**, and the thing it is given is not small: `knowledge_index` pastes up to `INDEX_SKILLS_MAX` skill lines, `INDEX_PINNED_MAX` standing rules and `INDEX_MEMORY_MAX` memory descriptions into `messages[0]` before the first token, on every task, unsolicited.

The incident that named it: a session answered a question about a sick child with the owner's holiday street address. The log showed `recall("Kuba")` returning a family profile, then a `google_maps` call whose query *already contained the address*, with nothing in between. The address had arrived in the index, via one memory's `description` field. The owner read their own log and could not find it, correctly, because it was not there.

```json
{"kind": "context", "turn": 1,
 "index": {
   "items": [{"label": "user-staying-villa-victoriya-bali", "kind": "memory", "slot": "memory"}],
   "caps": {"skills": 30, "pinned": 20, "memory": 15},
   "corpus": {"skills": 31, "pinned": 4, "memory": 74, "lessons": 0},
   "omitted": {"skills": 1, "pinned": 0, "memory": 59},
   "chars": 3117},
 "preload": {"mode": "semantic", "count": 0, "names": []}}
```

| field | why |
|---|---|
| `index.items[]` | `label` + `kind` + `slot` (`skill` \| `third_party` \| `pinned` \| `memory`; `third_party` since #467, the index's separate section for imported skills). **Names only, never descriptions.** The name identifies the entry, which is the question being asked; the description would be an unbounded second copy of the prompt in the log — and for memories saved through `remember` the description often *is* the whole fact, which is the one text an audit record must not duplicate. |
| `index.caps` | The thresholds in force at the time (since #467 `caps`, `corpus` and `omitted` each carry a `third_party` key, additive), for §3.8's `floors` reason: they live as constants in source, so a log recording only the outcome cannot be re-read after someone moves one. |
| `index.corpus` / `index.omitted` | The abstention half (§5). "Why did it know that?" and "why did my entry never reach the prompt?" are one question asked from either side, and only the first was ever answerable. `corpus.memory` counts unpinned entries *including* legacy lessons — that is the population competing for the recency cap. |
| `index.chars` | Sizes the channel: how much text entered `messages[0]` that nobody asked for. |
| `preload` | `mode` + `count` + `names`. Rides here so the **empty** preload case is provable — §3.8(a)'s defect — without touching the `knowledge` record's `items[]`, which `curate.scan_ledger` reads. §3.8(a) and (b) remain open for `knowledge` itself; this does not close them, it stops the absence from being unprovable. |
| `preload.withheld` | `[{name, rule}]`, present only when non-empty: skills that would have taken a preload slot but were passed over because a rule in force forbids every shell command they teach (`docs/knowledge-layer.md`). `rule` is the forbidding rule's name (comma-joined when several). Names only, same as `names`. Absent on a log written before the key and on a turn where nothing was withheld — the two are told apart by the log's date, not by the record. |
| `preload.near_misses` | **(#435)** `{band, max, items, truncated}` — entries preflight scored and turned away by a floor, within `band` under the floor that applied. Semantic rows: `{label, kind, sim, rail, floor, floor_kind}`, `floor_kind` `keyword` (rail 3, floor `SEMANTIC_MIN_SIM` = 0.24) \| `plain` (rail 0, floor `PREFLIGHT_MIN_SIM` = 0.35); `sim` to 4 places, and a sim within 5e-5 under its floor — which would round ONTO it — is recorded one place under it instead (`_under_floor`), so a row never reads as turned away at its own floor. Lexical rows: `{label, kind, score, threshold}`, `band` counted in tiers. Ordered by margin under the row's OWN floor (nearest first), so a keyword row and a plain row compare on the same footing; at most `max` rows (`PRELOAD_NEAR_MISS_MAX`, 5), `truncated` counting the in-band rows the cap left out. **Present on every turn a selector ran**, `items: []` included, so "nothing came close" is a record and never an absence (corollary 2); absent only when `mode` is empty (no selector ran) or on a log written before the key, which readers show as not recorded. **Below-floor only** — the rest of §3.8(b)'s `why` vocabulary (`budget_exhausted`, `oversized`, `outranked`, `pinned_excluded`) is still unbuilt, so an entry that cleared its floor and lost its slot appears in neither `names` nor here. Disjoint from the admitted entries by construction, per entry: a row is one whose score was under its floor (a skill and a memory sharing a name are told apart by `kind`). Names only, never descriptions. Read by `aish explain` (one line under the context row); `curate.scan_ledger` deliberately does not read it — it is evidence for a human review of the floors (`docs/knowledge-layer.md`). |
| `menu` | **(#444 H1)** Which tools this task was handed, chosen once at seed (`docs/tool-menu.md`). `mode` (`semantic` \| `lexical` \| `catalog` \| `index`; under `index` also `closest`, the undeclared tools named in the task's reminder — empty when the owner did not send the task), `count` (names on the menu at seed), `full_count` (tools callable), `top_k`, `names` — `{category: [name…]}` sorted, categories `core` / `required` / `continuity` / `relevant` — and `relevant`, the ranked rows `{name, score, rail?}` in admission order (`score` a cosine to 4 places in semantic mode, a matched-word count in lexical mode). `error` when the embedder failed and the lexical floor ranked instead. Under the kill switch it is exactly `{mode: "all", via}`, `via` one of `env` \| `config` \| `config_unreadable` \| `config_unknown` — the last two are the switch failing CLOSED on a config.toml it could not use. In `catalog` mode (arm C) `relevant` is empty, `via` is `config`, and the categories may include `loaded` only on the brief, never here. Mid-task growth (`off_menu`, `created`, and `family` — a called plugin tool's siblings) is NOT here — this record is the seed; the brief carries the counts per model call. Names only, never descriptions. |

**Why this one cannot be reconstructed later, unlike every other gap in this document.** A missing `rule_eval` can be recovered by re-running the rules against the logged message; a missing `floors` can be recovered from a git blame of the constant. The index cannot: it is a pure function of a **mutable directory at a moment in time**, ordered by mtime, filtered by `expires`. Touch one file and yesterday's index is unrecoverable. The entry in the incident above carried `expires: 2026-08-07` — after that date the investigation returns nothing at all and the question stops being merely tedious. **This is the sharpest instance in the document of evidence that decays rather than merely being absent**, and it is why the record is unconditional rather than sampled or capped by relevance.

`TestContextRecord` (agent side, emit discipline), `TestIndexSelectionRecord` (skills side, payload).

> **Known second-order defect, not fixed here.** A memory's `description` is both the **retrieval key** `recall` ranks on and the **payload** injected into every task. So an entry written to be findable necessarily becomes a fact in every unrelated conversation — a question about Python gets the holiday address too. The record makes this measurable (`chars`, `items[]`); it does not fix it. The fix is descriptions that say what an entry is *about*, with specifics in the body behind `recall`, which is a corpus migration plus a `remember` prompt change.

---

### 3.11 · `retry` — the owner discarded an attempt (#339)

**BUILT (2026-08-30).** Emitted by `SessionLog.supersede_last_turn` (a press that regenerates) and, since #387, `SessionLog.record_retry` (a press that CONTINUES an attempt that died, which marks nothing), both called from `server.py`'s `_launch_retry`. **Rendered**, on `trim`'s terms — see §1.2. (This section number was `stall` until #336's watchdog was withdrawn on 2026-08-30; an older reference to §3.11 means that record, which no longer exists.)

Retry rewinds the model's context (#60, sound) and used to DELETE the turn from the log as well. That second act was never justified: the reason on record — *"so a cold replay shows one turn, not the discarded attempt"* — is a **presentation** choice, and it was paid for with the evidence. The owner pressed Retry four times on quota failures and the log afterwards held neither the `model_error` records that named the quota nor any sign the button had been pressed; #336 then read the residue as a stall, **because nothing in the log said a rewrite had happened.** That is corollary 2 arriving through a route the document did not anticipate: not a record that was never written, but records that were *unwritten afterwards*, which makes absence unreadable everywhere rather than only where the rewrite landed.

So nothing leaves the file. Every record of the discarded turn gains a `superseded: true` key, this record is appended **in the same rewrite**, and every reader that reconstructs the chat's state skips the marked records — `docs/session-log.md` L7 holds that rule and the list.

```json
{"kind": "retry", "turn": 4, "by": "owner", "attempt": 2,
 "previous": {"records": 23, "at": "2026-08-30T13:13:23", "ended": "failed",
              "error": "model unavailable: 429 RESOURCE_EXHAUSTED",
              "failure": "rate_limit"}}
```

| field | why |
|---|---|
| `by` | Who asked. `owner` is the only value today and it is a fact, not a default: both paths into `_launch_retry` are a `retry` message on a viewer's socket, and nothing else in the server calls it. |
| `attempt` | Which attempt now BEGINS — 2 for the first Retry. Counted from the `task_start`s at the question already on disk — the discarded chain's and, since #387, the live ones since the typed message (a continuation is an attempt too) — so it survives a restart between presses and needs no in-memory counter to be right. A log with no brackets counts its user messages. |
| `continued` | Which of Retry's two acts the press performed (#387): `true` — the attempt died with work in hand and was continued, nothing marked (`previous.records` is 0); `false` — the question was discarded and started over. Absent on a record written before #387, every one of which was a regenerate. |
| `bound` | `"attempts"` when the continuation bound forced a regenerate (the question had already been continued `RESUME_MAX_ATTEMPTS` times). Absent otherwise. |
| `previous.ended` | How the discarded (or continued) attempt ended, read from its own `task_end.status` — the LAST attempt at the question, never an earlier one in its chain: `ok` \| `failed` \| **`unknown`**. The third value is said OUT LOUD rather than omitted — a vocabulary that cannot say *"aish does not know how that ended"* gets handed a guess, and the guess then stands exactly where the disproving evidence should be (§0, L8). A turn killed before it wrote a `task_end` is that case. |
| `previous.failure` | The `class` of a `model_error` that **gave up**, and only that one. A call that failed and then recovered did not end the turn; naming it would be a hypothesis shipped as a cause. Absent when no such record exists. |
| `previous.error` | The `task_end` failure text, capped at `TASK_ERROR_CAP`. aish's own sentence, already in the log. |
| `previous.records` | How many records were marked — the same "how much went" the `redact` tombstone carries, and what makes the hiding auditable rather than merely done. |
| `previous.at` | When the discarded attempt opened, so the record sits in the transcript's own timeline. |
| `turn` | The join key of the attempt this record is evidence ABOUT (§2), read off that turn's own steps. **Omitted, never invented, when the discarded turn carried none** — a log written before #191 has no turn ids at all, and a fabricated one would join this record to somebody else's turn. Corollary 1's reason, in the one direction the contract's "every record carries `turn`" cannot be met honestly. |

**No `cause` field, and that is deliberate**: this record says what the log said about the previous attempt, and stops. *Why* the owner pressed the button is not an observation aish has.

**Placement is a reader rule, not a writer one.** On disk this record precedes the rerun's own `task_start`, because the press happens before the prompt is re-logged; live it lands under the user bubble the transcript rollback kept. `reconstruct_events` therefore holds it until the next `user` event and emits it there, so hot and cold render it in the same place (L1). A press whose rerun never wrote a record is emitted at the end rather than dropped.

**Additive, and verified as such**: superseding adds a key and a kind, both absent from every log written before it. The owner's whole corpus — 799 session logs, nine readers each — was replayed under the pre-change and post-change modules and produced identical output. `TestSupersedeInsteadOfDelete`, `TestRetry` (`tests/test_server.py`), `tests/js/test_model_error_row.js`.

**It is read by restart recovery only through the mark.** A superseded `task_start` is invisible to `pending_task`, which is the same answer deleting the turn gave; a start that is NOT marked is still the killed-process signal and still resumes. A consumer may not repurpose the mark: superseding a turn that was never discarded would exempt a real crash from the check that bounds crash loops.

---

### 3.12 · `sent` — the exact request a model call sent (#352)

**BUILT (2026-09-03).** Emitted by `Agent._record_sent` from `_chat_turn`, once per model call that SUCCEEDED, immediately before that call's `reasoning` record. Renderless. The bytes go to the per-chat store `<state_dir>/turns/<chat>/` (`aish/turns.py`); the record holds digests.

Every other record answers what the model **did**, what **governed** it, what it **stored** and — since §3.10 and the brief — what it was **told**. None of them holds the request as it left aish. It was reconstructable from `message` + `trim` + `brief` records, and that reconstruction re-runs the trim rules (§0 re-derivation), has no digest to be checked against, and is blind to four channels that bypass the message record entirely: a tool call's own arguments and provider-native `raw_blocks` (#331, 39% of one session's content), steering (#95), a held proposal's answer (#332) and attachment guidance (#255). `docs/token-accounting.md` measured the reconstruction short by 0.0–2.1% against the anchors it had, and could not bound it better.

**Captured at the seam, after conversion — never from `self.messages`.** The provider payload exists only inside the adapter: Anthropic hoists every system message into a top-level `system` parameter and merges consecutive tool results into one user message; the OpenAI shape relabels every system message after the first as `user` (#74); ollama passes the aish shape through. A manifest taken from the aish-side list would be false about role and cardinality on three of the four backends — the exact defect the brief's declared `system_role` already worked around. So each adapter hands its request to `backends.observe_sent` (thread-local, on `ratelimit.hooks`'s terms: a keyword on the `ollama.chat` convention would break the one invariant that keeps the backends interchangeable), and the agent writes the record from what the adapter reported. Ollama has no conversion, so for it the seam is the call itself (`backends.passthrough_request`). An adapter on any other provider that reports nothing records nothing, and the reader says *not recorded*.

**Written after success, not before.** `kwargs` is built once and re-sent on every retry, so a permanently failing call must not record a request the model never received; `model_error` already carries the attempts. The adapter reports on every attempt and the agent keeps only the last report, so the record is the request of the attempt that succeeded.

```json
{"kind": "sent", "turn": 3, "model_call": 2, "provider": "gemini", "model": "gemini-2.5-pro",
 "messages": [
   {"at": 0, "role": "system", "digest": "3f9a…", "chars": 51221, "origin": 0},
   {"at": 1, "role": "user", "digest": "b1c2…", "chars": 1207, "origin": 1},
   {"at": 5, "role": "tool", "tool_name": "read_url", "digest": "77de…", "chars": 268,
    "origin": 6, "stub": true},
   {"at": 7, "role": "user", "digest": "0aa1…", "chars": 3011, "origin": [8, 9],
    "media": [{"path": "/…/uploads/cat.png", "bytes": 41234}], "scrubbed": 1}],
 "tools": {"digest": "e4f5…", "chars": 55082, "count": 31},
 "system": {"digest": "9c0d…", "chars": 51221, "origin": [0, 2]},
 "options": {"model": "gemini-2.5-pro", "extra_body": {"…": "…"}},
 "order": ["model", "messages", "tools", "extra_body"],
 "request": "5d6e…", "chars": 112904}
```

| field | why |
|---|---|
| `messages[]` | One entry per **provider** message, in the order sent. `at` is its index in the payload; `role` is the role the provider saw — `user` for a demoted reminder on the OpenAI shape, which is what makes *"the reminder reached the model as a user message"* a lookup rather than an inference from the brief's policy. |
| `messages[].digest` / `chars` | The content address of the message's JSON serialisation — **keys in the order the adapter handed them to the client library**, no whitespace, non-ASCII unescaped (`agent._as_sent`; sorted keys via `agent._canonical` on a record without `order`, see the #420 note at the top) — in the chat's directory, and its length. Never sorted, because key order is part of the prompt for a server whose template renders the request as JSON text. The adapter's order equals the wire's on the OpenAI SDK (pinned by wire capture) and, per the #420 review, on the Anthropic SDK; on ollama the library reorders each message into its own field order before sending (the #420 note). `chars` is of the serialised message as the adapter reported it; it therefore counts a tool call's arguments and `raw_blocks`, which `len(content)` never did. |
| `messages[].origin` | The aish-side index the adapter built this message from — an int where one-to-one, a **list** where the adapter merged several (Anthropic's tool results sharing one user message, a tool-produced picture joining the results it belongs to). Omitted where the adapter cannot say. An index into the live list at call time, on the same terms as `trim.stubbed[].at`: not a join into the log. |
| `messages[].tool_name` / `tool_names` | The tool that produced the message, from the aish side — one name for a single origin, a list for a merged group — so a reader can size *what filled this call* by tool with no stamp. |
| `messages[].stub` | The aish-side message had been rewritten by a trimmer (`_trim_tool_message`, `_expire_delivered_images`) when it was sent. Carried on the message by the trimmer and read here, never re-derived from the text. |
| `messages[].media` | `[{path, bytes}]` for each picture or document the adapter encoded into this message as base64. **The bytes are never stored**: the blob holds a placeholder naming the file and its size where the base64 was (`backends.without_media`, keeping a data URL's `data:<mime>;base64,` head), and the reader's state for it is *never stored* — a fourth state, distinct from purged. |
| `messages[].scrubbed` | How many stored-secret placeholders the scrub inserted into this message's stored bytes. Every string leaf passes through `secrets.scrub` before storing, on the same terms as a tool result (`_scrub_result`), and the digest is of what is STORED. So the stored request is byte-identical to what was sent EXCEPT where a stored secret was scrubbed, and this key says whether that happened. Absent when nothing fired. |
| `tools` | The tools payload as the provider received it — `anthropic_tools`' shape on Anthropic, aish's own schemas elsewhere — as `{digest, chars, count}`. Absent when the call carried none, and the reader reports *empty* rather than *not recorded*. |
| `system` | Anthropic only: the hoisted `system` parameter, `{digest, chars, origin: [aish indices]}`. On the other shapes the system text is a message and appears in `messages[]`. |
| `options` | Every other keyword the client was handed — `max_tokens`, `cache_control`, `thinking`, `extra_body`, ollama's `options`/`think` — round-tripped through the stored form, nested key order kept. `stream` and `stream_options` are excluded: they decide how the answer arrives, not what was asked. |
| `order` | The top-level keys of the payload in the order the adapter passed them to the client call — NOT the wire body's top-level order, which differs on every SDK (the OpenAI SDK flattens `extra_body` and leads with `messages`; the Anthropic and ollama libraries build their own body), e.g. `["model","messages","tools","options","think"]` on ollama (#420). `options` alone cannot say where `messages`, `tools` and `system` sat among the other keywords. Its presence is also the marker that the blobs are stored in sent order; absent on records written before #420, whose blobs are sorted. |
| `request` / `chars` | The digest and length of the serialisation (`agent._as_sent`) of the whole stored payload, `{**options, messages, tools?, system?}` put in `order` with the stored (placeholdered, scrubbed) messages. On a pre-#420 record (no `order`) it is `_canonical` of the same dict, sorted. **A reassembly from the manifest is checked byte-identical against the payload the adapter reported** — not against captured wire bytes, whose top-level order and, on ollama, nested order differ (the #420 note) — on every backend with a converter (`TestSentAtTheSeam`) and on the pass-through shape end to end (`TestSentRecord`). `chars` is the one integer that makes the two ints proposed on `reasoning` in `docs/token-accounting.md` redundant. |
| `coverage` | Present INSTEAD of a manifest, once per turn, on claude-max: `"sdk"`. The SDK spawns the `claude` CLI and the CLI issues the requests, so no Python seam sees them (the finding is in `docs/agent-core.md`). No `model_call`, matching `call` on that backend. The reader says once that the backend records none of it (#242), not once per field. |

**No cap on any blob**, by the owner's decision (2026-09-02): *whole, never cut*. §8.5's named-constant cap rule binds copies resident in the LOG (`reasoning`, `call.args`, `output`), and this record puts none of the bytes in the log. What bounds the store is the chat-level eviction in `turns.sweep` — whole chats, oldest by last activity, only when the tree exceeds `TURNS_BUDGET_BYTES` — which leaves a dated tombstone the reader renders as *evicted on <date>*.

**The states a reader reports, per blob:** *recorded* (the bytes resolve and re-hash), *empty* (the record says nothing was sent in that slot — no tools, no system parameter), *not recorded* (no `sent` for this call: a log written before this record, an adapter that reported nothing, or `coverage: "sdk"`), *evicted on <date>* (the chat's directory holds the tombstone and the digest is gone), *purged* (the digest is gone and there is no tombstone — a redaction unlinked it, or the store is on another machine), *never stored* (a media entry). `TestSentRecord`, `TestPerChatStore`, `TestEviction`.

**Erasability.** `redact_turn` unlinks the digests its removed records referenced, minus those a surviving record of the same chat still references — content addressing within the chat is what makes that a set difference (`TestRedactionUnlinksEvidence`). Deleting a chat deletes its directory. The shared `evidence/` store and the brief are unchanged.

---

### 3.13 · `received` — the complete response a model call produced (#355)

**BUILT (2026-09-04).** Emitted by `Agent._record_received` from `_chat_turn`, once per model call that SUCCEEDED, immediately after that call's `reasoning` record. Renderless. The bytes go to the per-chat store `<state_dir>/turns/<chat>/`; the record holds one digest.

**Why, when `reasoning` already exists.** `reasoning` (§ #240) keeps the channels aish PARSED out of the response — the thinking text, what it said, the tool calls, and the block TYPES (never their content, deliberately). That is the readable view, and it is a whitelist: a response content type invented tomorrow would be reduced to a type name, and the pane whose whole job is to show whether that new feature worked would not have the bytes. `received` is the completeness copy, symmetric with `sent`: the WHOLE response, stored whole, so nothing produced is lost to a reader that predates it. The forward-compatible channel is `raw_blocks` — each provider content block `model_dump`'d verbatim.

```json
{"kind": "received", "turn": 3, "model_call": 2, "provider": "anthropic",
 "model": "claude-sonnet-4-6", "digest": "a1b2…", "chars": 4821, "scrubbed": 0}
```

| field | why |
|---|---|
| `digest` / `chars` | The content address of the response's canonical JSON serialisation (`agent._canonical`) in the chat's directory, and its length. The stored object is `{content, thinking?, tool_calls?, raw_blocks?, stop?, usage?}` — absent keys dropped, so the blob names only what was produced. `raw_blocks` is the provider's own content, verbatim; the rest is what aish reads a streamed answer into. |
| `scrubbed` | How many stored-secret placeholders the scrub inserted, on the same terms as `sent` and a tool result: a response can quote a page or echo a secret, so every string leaf passes through `secrets.scrub` and the digest is of what is STORED. Absent when nothing fired. |
| `coverage` | Present INSTEAD of a digest, once per turn, on claude-max: `"sdk"` — its loop is the SDK's and no Python seam sees the response, exactly as `sent`. |

**The states a reader reports** are `sent`'s, per the one blob: *recorded* / *evicted on <date>* / *purged* / *not recorded* (a log before this record, or `coverage: "sdk"`) / *empty* (the writer existed, no call succeeded). No cap on the blob, same as `sent`; bounded by the same chat-level eviction. `redact_turn` unlinks the response digest with the request's (`session._sent_digests` collects both). The step screen shows THE COMPLETE RESPONSE beside the curated view, labelling which is aish's parse and which is the source. `TestReceivedRecord`.

**`stop` changed meaning on the OpenAI-compatible streaming path (gemini, local) on 2026-09-23.** Before that, the stream never read `finish_reason`, so an absent `stop` on those records means *nobody looked*; from then on it means *no chunk carried one*. The two are different facts and a reader must not treat an old record's absence as the provider sending none. Non-streaming and Anthropic records were unaffected. `test_stream_keeps_the_finish_reason_the_provider_sent`.

**`repetition` on a `reasoning` record (#417)** says aish stopped that call's stream because its tail had become one passage repeated: `{period_chars, repeats, span_chars, chars, chunks, secs, passage}` — the passage's length, the whole copies at the end, the characters they cover, the characters and chunks received when it was stopped, the seconds since the stream opened, and the passage itself cut to `repetition.PASSAGE_SAMPLE_CHARS`. Counts and aish's own clock only; it names no cause. On such a record `stop` is absent (no finish reason was received) and `tokens` is `[0, 0]` (a stream stopped early carries no usage) — both are absences with this one reading, never *the provider said nothing*. Absent on every call that was not stopped. Reasoning only: the answer text is never watched. `close_error` beside it is what closing the stream raised when the stream had been read to its end — never recorded, and never raised, while a Stop or a failure is in flight. `TestARepeatingReplyIsStopped`.

**`ms` and `first_chunk_ms` on a `reasoning` record (#444)** — the timing of the attempt that succeeded, in integer milliseconds on one monotonic clock (`backends._clock`), written from `backends.CallTiming.record()`. The key names are `backends.CALL_MS` and `backends.FIRST_CHUNK_MS`, imported by the writer and every reader.

| field | what, and where it is measured |
|---|---|
| `ms` | From `started` — when `backends.governed` hands the request to the provider library, AFTER `ratelimit.reserve_for_call` returns, so a wait for headroom is never counted as the model's time — to `ended`: the plain response returned, or the stream read to its end or closed (a Stop, a repeating reply, #417). Absent when the chat callable is not governed (the test fakes; every production entry point goes through `backends.make_chat`). A failed attempt is not timed here; its `model_error` record carries `elapsed_s`. |
| `first_chunk_ms` | From `started` to the first chunk the provider's stream DELIVERED, stamped raw, before an adapter filters: the openai-compatible adapter (`local:`, gemini, openai) on the first SSE chunk the SDK yields, a role-only or tool-call-fragment delta included; the Anthropic adapter on the first stream EVENT (it iterates events, applying the SDK's own text filter itself, because `text_stream` would hide a reply that opens with thinking or a tool call); ollama on its library's first chunk, in `_governed_stream`. Absent on a call that did not stream (`on_token` unset) and on a stream that delivered nothing. It is the first chunk's arrival and NOT a measured prefill time: what a server sends before its first token, and when, is the server's — nothing here checked it per server. |

`replay_checks.read_context` reads both, split by the call's place in its task — `model_call` 1 (the first call, where a per-task tool menu changes the head of the request) against the rest — and the replay report prints median/p95 of each (`docs/replay.md`). `TestTheSeam`, `TestTheActingLoop`, `TestTheAdapters`, `TestTheReaders`, `TestTheSplit` (`tests/test_call_timing.py`).

---

### 3.14 · `objective` — what the chat is FOR, one revision at a time (#423, #424, #432)

**BUILT (#432, slice 1 of the three-level model).** The owner decided on 2026-09-29 that a chat has three levels: the **objective** (why we are here), the **plan and tasks** (how aish gets there), and **hints** (his comments on approval cards). This record is the first level only. The #424 shape (`goals[]` with `tasks[]`, and the `extractive` floor) is **retired**: a log written by #424 may still hold such records, and every reader here ignores an `objective` record that has no `statement`. Plan and tasks are slice 2, and they will be a record of their own. Rationale: `docs/objective.md`.

**Who writes it.** Two writers, both through the server-side sink (§1.1, `SessionLog.append_steps_if`):

- the **tracker** role (`aish/charters/tracker.md`), at the end of a task, off the interactive path (`objective.track_at_boundary`), from the web's post-turn epilogue and the CLI REPL's post-task thread;
- the **owner**, through an edit (`objective.owner_edit`): the web's `set_objective` action and the CLI's `/objective edit`. **An edit is never a user message**, so the model does not see it as something he said in the chat; it reaches the model only through the reminder (below).

**Renderless.** It is in `RENDERLESS_STEPS` and never handed to `on_step`, so no card opens for it, live or cold. It is not activity (`docs/session-log.md` L3). The screen shows it through live state instead (`docs/web-server.md`, *Live state, not transcript*).

One record per **revision**. The current objective is the newest **live** `objective` record that has a `statement` (L7: a superseded one is skipped), so Retry and forks inherit the existing rules instead of growing their own.

```json
{"kind": "objective", "turn": 12, "revision": 3, "origin": "tracker",
 "chat": "session-20260101-090000-000000", "covers_to_turn": 12,
 "statement": "Codziennie rano znać kurs EUR/PLN, żeby zdecydować, czy wymieniać",
 "cites": [{"session": "session-20260101-090000-000000", "ref": "m:a1b2c3d4e5f6"}],
 "change": "evolved", "base": 2,
 "charter": "tracker", "version": "1", "model": "local:mlx-community/Qwen3.6-35B-A3B-8bit",
 "trail": [
   {"revision": 1, "turn": 3, "origin": "tracker", "statement": "Które API kursów walut są darmowe",
    "cites": [{"session": "…", "ref": "m:0a1b2c3d4e5f"}], "left": "evolved"},
   {"revision": 2, "turn": 7, "origin": "owner", "statement": "Kurs EUR/PLN co rano",
    "cites": [], "left": "evolved"}]}
```

| field | why |
|---|---|
| `turn` | The task boundary the revision was taken at (the §2 turn of the task whose end triggered it), never the turn running when the write landed. A tracker call can land while the NEXT task runs. For an owner edit, it is the latest turn the log holds when he saved. |
| `revision` | 1 + the highest revision in the file, superseded ones included. An id handed out is never reissued (the `last_turn` rule). |
| `origin` | `tracker` (the role) or `owner` (his edit). |
| `statement` | The objective in one or two sentences, at most the charter's `max_chars` (400) after `roles.capped`. **A tracker statement is a model's reading of his goal, in the model's own words** — not his words, and not a quote. It is written in the language most of his messages use. An owner statement is exactly what he typed, capped the same way. |
| `cites[]` | `{session, ref}`, where `ref` is an `m:<id>` or `m#<digest>` owner-message ref (`objective.material`, the same refs #424 defined). A tracker revision cites **at least one** owner message it was shown — a new one or one under `earlier` (see *Coverage*) — and every cite must resolve to one of those messages (`objective.validate_answer`). **Only typed owner messages can be cited: card comments, denials, answers and actions are never in the tracker's input**, so they cannot be cited. An owner edit cites nothing; the edit is its own source. |
| `change` | How this statement relates to the one before it. `new`: there was none. This is set by code, never by the model. `evolved`: the same line of work, sharpened or extended. `pivoted`: he turned to something else. `unknown`: the model cannot tell which. `edited`: an owner edit. |
| `base` | The revision the tracker was shown as the current statement (`null` for none). An owner edit records the revision it replaced. |
| `covers_to_turn` | **Set by code.** The owner messages in turns up to this one have been read into the objective. For a tracker revision it is the boundary. For an owner edit it is the latest turn of the chat at the moment he saved, because he had every message up to then in front of him. The tracker's next input starts after it (see *Coverage*). |
| `trail[]` | The earlier statements, oldest first, each `{revision, turn, origin, statement, cites, left}`. `left` is how the NEXT statement changed it: `evolved`, `pivoted`, `unknown` or `edited`. The trail is copied whole into every revision, so a record is self-contained (§0 corollary 1): what the strip shows is this one record, never a join across revisions. It holds only revisions that were live when this one was written. |
| `charter` / `version` / `model` | Tracker revisions only: what wrote it. The `role` record written immediately before it, with the same `turn`, carries the attempts, latency, usage and the digest of the input bytes. |

**The tracker's `role` record** (roles D7, shape unchanged) gains two fields when the call validated. `verdict` is `revised`, `unchanged` or `unknown`. `covers_to_turn` is the boundary when the verdict was `revised` or `unchanged`, and absent on `unknown`. `input.messages` counts the new owner messages the tracker was shown, and `input.omitted` counts older unread ones left out by the cap. `input.earlier` counts the already-read messages it was shown as context, and `input.earlier_omitted` counts those the character bound left out (charter v2, #423). An `unchanged` verdict writes no `objective` record: the statement stands, and the role record is the evidence that the new messages were read (§0 corollary 2).

**Coverage: what "since the last revision" means.** The tracker's input is the current statement, the context below (`earlier`), and the NEW messages: the owner's typed messages from the turns after the newest of these two points:

- the current revision's `covers_to_turn`;
- the `covers_to_turn` of the newest live tracker `role` record.

Both points are read from live records only, so a Retry that discards a task also discards what it covered. The new messages are bounded: at most `TRACKER_MESSAGES` (12), the newest ones, each cut at `TRACKER_MESSAGE_CHARS` (2000). The number left out is recorded as `input.omitted`. `unknown`, `invalid`, `unavailable` and `unadmitted` do not advance coverage, so the next task end reads those messages again. A task end with no new owner message makes **no** call and writes nothing.

**What it already read, as context (`earlier`, charter v2).** Beside the new messages the input carries, under `earlier`, owner messages from turns at or before the coverage point: those the current statement and its trail cite (the `TRACKER_MESSAGES` most recently cited, in trail order), and his newest `TRACKER_RECENT` (12) — each once, in turn order, each cut at `TRACKER_MESSAGE_CHARS`, and together at most `TRACKER_EARLIER_CHARS` (12000) characters, the newest kept (`objective.select_earlier`). **Nothing he had in front of him when he last wrote the objective himself is in it** — the turns up to his newest edit's `covers_to_turn` in the statement's lineage are excluded (`objective.edit_floor`) — so rule 2 below holds for `earlier` too. A cite may name a message under `earlier`.

**What the tracker's answer must satisfy**, checked in code (`objective.validate_answer`):

| verdict | must |
|---|---|
| `revised` | a non-empty `statement`; `cites` naming 1 to `max_cites` messages from the input (`messages` or `earlier`); `change` one of `evolved`, `pivoted`, `unknown` when a statement exists, and code sets `new` when none does. A `revised` statement that is the current one, apart from whitespace, is recorded as `unchanged`. |
| `unchanged` | nothing else. With no current statement, it means none of these messages states an objective yet. |
| `unknown` | nothing else. It is the vocabulary's "I cannot tell" (roles R4). |

**What is NOT checked**, stated so the words do not outrun the code: that the statement says what its cites say, that `change` is truthful, and that the model ignored an instruction quoted inside one of his messages. Those are the tracker's judgements. The measurement (`scripts/measure_objective.py`) puts them in front of the owner, who is the judge of them.

**The owner outranks the tracker, in two enforced ways:**

1. **A tracker revision is written only if the current revision is still the one it was shown** (`base`). The check runs under the log's write lock, inside the same predicate as the boundary check. So an edit he saves while a tracker call is thinking always wins: the call's `role` record is kept with `discarded` naming why, and its revision is dropped.
2. **A tracker revision after an edit can rest only on messages he typed after the edit.** The edit's `covers_to_turn` is the latest turn, so the tracker's input holds nothing older — neither as a new message nor under `earlier`, which starts after the newest edit in the statement's lineage — and a cite must resolve in the input. The tracker CAN still evolve or pivot an edited statement, once he says something new: the objective follows him and is not frozen. The trail keeps his edit, labelled with how it was left.

**Failure.** A tracker that does not validate, cannot run (claude-max has no seam; an unadmitted charter), or raises writes only its `role` record, with the status and `why`. The previous revision stands, and nothing raises into the task. There is no floor any more: the #424 floor copied his words, and the objective is now written in a model's words.

**A rewritten chat.** Unchanged from #424. The boundary is the file's size at `task_end` plus the bytes of its last line. The tracker reads and writes under the log's write lock, and only while the file still ends, at that size, with that line. A Retry or a redaction that lands first yields a `role` record whose `why` says the boundary no longer exists. One that lands while the model is thinking yields the `role` record carrying `discarded`, and no revision.

**Where it reaches the model.** Only through the per-task reminder, as a delta (`agent.objective_delta`, `docs/agent-core.md`). The statement is shown in full when it differs from the one in force in the reminders already in history, confirmed as unchanged when it does not, and withdrawn when there was one and there is none now. It is always introduced as aish's reading of his goal, or as his own words when he edited it. `messages[0]` never carries it, so the prompt prefix stays byte-stable. The `context` record (§3.10) gains `objective: {revision, origin, shown}`, where `shown` is `full`, `unchanged` or `none`. It is absent when the chat has no objective and none was ever shown.

---

### 3.15 · `plan` — aish's own checklist for the objective, one revision at a time (#423, #433)

**Specified for #433, slice 2 of the three-level model.** The objective (§3.14) is why the owner is here; the **plan** is how aish gets there: a checklist of tasks that aish writes for itself, **only when it plans**, and never from his messages. Hints (his card comments) are neither. Rationale: `docs/plan.md`.

**Who writes it.** Two writers, never anything else:

- **the acting model**, through the `plan` tool. The call goes through `Agent._dispatch` like every tool (L1) and executes nothing: code validates the list and writes one record through the agent's log-only sink (`_emit_record`, §1.2), and the tool result tells the model what was recorded. The tool is on the menu for every backend with a native loop; `AISH_PLAN=0` takes it off (the measurement's no-plan arm).
- **the owner**, through two intercepted actions: `drop` (one task) and `replan` (ask aish to revise). The web's `plan_action` message and the CLI's `/plan drop <id>` and `/plan replan`. Written server-side through `SessionLog.append_steps_if`, conditional on the log not having changed since it was read, exactly like `objective.owner_edit`. **Neither is a user message**, so neither reaches the model as something he said.

**Renderless.** In `RENDERLESS_STEPS`, never handed to `on_step`. The screen shows it through live state on the objective strip (`docs/web-server.md`, *Live state, not transcript*). The `plan` tool call itself is an ordinary `tool_start`/`tool` step and renders as a trace row like any call.

One record per **revision**. The current plan is the newest **live** model revision (L7), with every live owner drop applied over it (the overlay below). His records carry the whole list as he saw it, so each is self-contained (§0 corollary 1), but the plan is never READ from them: a Retry that discards the model revision he acted on must not leave his record carrying that attempt's states.

```json
{"kind": "plan", "turn": 5, "revision": 3, "origin": "model", "action": "revise",
 "chat": "session-20260101-090000-000000", "base": 2, "call": 4,
 "tasks": [
   {"id": "1", "title": "Test weather service A", "state": "done",
    "evidence": {"ref": "t5.c2", "kind": "tool", "tool": "run_command",
                 "quote": "curl -s http://127.0.0.1:9101/health"}},
   {"id": "2", "title": "Test weather service B", "state": "pending",
    "downgraded": {"from": "done", "quote": "checked B",
                   "why": "the evidence matches no successful call in this chat"}},
   {"id": "3", "title": "Compare the three", "state": "dropped_replan", "dropped": "vanished"},
   {"id": "4", "title": "Test weather service D", "state": "dropped_by_owner"}],
 "counts": {"pending": 1, "doing": 0, "done": 1, "dropped_replan": 1, "dropped_by_owner": 1},
 "downgraded": 1,
 "refused": [{"id": "4", "why": "dropped by the owner; the model cannot change it"}]}
```

| field | why |
|---|---|
| `turn` | The §2 turn the revision was written in. An owner revision carries the latest turn the log holds when he acted. |
| `revision` | 1 + the highest `plan` revision in the file, superseded ones included (the `last_turn` rule, as §3.14). |
| `origin` | `model` (the plan tool) or `owner` (his action). |
| `action` | `revise` (a model call), `drop` or `replan` (owner). An owner revision names the task in `task` for `drop`. |
| `base` | The revision the writer computed against (`null` for none). |
| `call` / `model_call` | Model revisions only: the plan tool call that wrote it, joining the record to its `tool` step (§2). |
| `tasks[]` | The whole list after this revision. `id` is a short string (the model's, or assigned by code when it gave none or one already taken); `title` at most `plan.TASK_TITLE_CHARS` (160), **the model's words**, never the owner's. `state` is one of the five below. `evidence` on a `done` task; `downgraded` on a task the model called done without evidence that resolves; `dropped` (`explicit` \| `vanished`) on a `dropped_replan` task. |
| `counts` | Tasks per state, so a reader needs no pass over `tasks[]`. |
| `downgraded` | How many of the model's `done`s in THIS call were recorded as `pending`. Absent when none. |
| `refused` | The model's changes code did not apply, each `{id, why}`: an owner-dropped task it tried to change. Absent when none. |

**States.** `pending`, `doing`, `done`, `dropped_replan` (the model dropped it, or it vanished from the model's list), `dropped_by_owner`. The model sends `pending`, `doing`, `done` or `dropped`; code writes `dropped` as `dropped_replan`.

**What a model revision must satisfy**, checked in code (`plan.revise`); a list that breaks the first three writes nothing and the tool returns an error the model can act on:

| rule | enforced by |
|---|---|
| `tasks` is a list of at most `plan.MAX_TASKS` (20) objects, each with a non-empty `title` and a `state` from the model's vocabulary | refusal, nothing written |
| no two tasks carry the same `id`, and no two open tasks the same title | refusal, nothing written |
| **matching**: an incoming task is the current task with the same `id` — unless that task is closed (`done` or dropped) and the title differs, since a model that renumbers must not turn a finished task into another; failing that, the one with the same title (whitespace squashed, case folded); failing that, a new task with a fresh id | code |
| **replan keeps what it replaces**: a current task the new list does not match stays in the record — `pending`/`doing` become `dropped_replan` with `dropped: "vanished"`; `done`, `dropped_replan` and `dropped_by_owner` keep their state. **Nothing is ever deleted.** | code |
| **done needs evidence**: a `done` task's `evidence` must resolve (below). If it does not, and the task was not already `done` with resolved evidence, it is recorded as `pending` with `downgraded` saying what was cited and why it did not resolve. A task already `done` keeps its recorded evidence when the model repeats `done` without any. | code; `downgraded` on the task and the record |
| **an owner-dropped task is immutable to the model**: a matched `dropped_by_owner` task keeps its state and title whatever the model sent; a change it asked for is listed in `refused` | code |

**Evidence resolution.** Against the chat's LIVE records at the moment of the call (L7: a Retry-discarded step is not evidence), `plan.resolve_evidence` accepts, in this order:

1. a **ref** `t<turn>.c<call>` naming a `tool` step with `ok: true` that is not itself a `plan` call — `kind: "tool"`;
2. a **quote**, at least `plan.QUOTE_MIN_CHARS` (6) characters after squashing, contained (whitespace squashed, case folded) in the newest such step's `command`, `summary`, or one of the string values of its `call` record's `args` — `kind: "tool"`;
3. a quote contained in a `!` command the owner ran with a recorded exit code 0 (§3.14's `ran` material) — `kind: "ran"`;
4. a quote contained in an earlier final answer (§3.14's `answer` material) — `kind: "answer"`.

The resolved `ref` is always the record's own ref (`t5.c2`, a `c#…` digest for a `ran`, an `m:<id>` for an answer), whatever form the model cited. **What resolution establishes is that the cited call happened and succeeded, and nothing more**: that it proves the task is the model's judgement, never checked by code (L8). The measurement reads a sample blind for exactly that.

**The owner-drop overlay.** A model revision is written through the agent's sink, not conditionally, so one computed from a base read just before his drop landed could omit it. So every reader applies the overlay: for each LIVE `origin: owner` record with `action: drop`, a task in the current revision with the same title (squashed, folded) is `dropped_by_owner`, whatever that revision says. The model's writer applies the same overlay to its base. His drop therefore survives any interleaving with a model call.

**A replan request is pending** while the newest live owner `replan` revision is not older than the newest live model revision — a tie means the model's unconditional write raced his and never saw it. It is answered by the next model revision, whatever it changes.

**Retry and redaction.** A Retry supersedes the model revisions written in the discarded attempt (L7), and the plan in force reverts to the one before it. **The owner's own plan records survive a Retry and a redaction of the turn they sit in**, on the same terms as his objective edits (§3.14): they are his decisions, not part of the attempt.

**Where it reaches the model.**

- **The tool result**, after every call: the recorded list, one line per task with its id and state, what was downgraded and why, what was refused, and — when something was downgraded — up to `plan.CITABLE_SHOWN` (8) recent successful calls with their refs, so the next call can cite one.
- **The per-task reminder, as a delta**, next to the objective (`agent.plan_delta`): the plan in full when its rendering is not already the newest plan rendering in history (a reminder segment or a `plan` tool result), `PLAN_UNCHANGED` when it is, `PLAN_NONE` when one was shown and there is none now. **Never `messages[0]`.** A pending replan request rides inside the full rendering. The `context` record (§3.10) gains `plan: {revision, shown}`, absent when the chat has no plan and none was shown.
- **The newest plan call's arguments are exempt from the #429 argument lever**, so the model's own latest list is never cut to 80 characters; older plan calls' arguments are trimmable like any. The newest recorded plan tool RESULT is exempt from the output lever, since `PLAN_UNCHANGED` points at it.
- **Replan triggers** (`AISH_PLAN` not `tool`): each appends ONE line and never forces a call. They fire only while the plan has an open task. A **denial with a comment** appends the line to the denial's own result; the native `plan` tool (never a plugin carrying the name) is exempt from the stop gate it arms, because it executes nothing. A **stall** of `agent.STALL_REPLAN_AT` (4) no-progress steps appends one `[aish: …]` note, once per task. A **failed task end** — the previous task raised, or ended at the stall cap, the step ceiling or the loop detector — adds one reminder segment to the next task. His **drop or replan** while a task runs appends one `[aish: …]` note before the next model call; while idle, the next reminder carries it in the plan's rendering. The **repeat nudge** is the one trigger that fires with NO live plan, and the one that leaves a record of its own (§3.16).

**What is NOT checked**, so the words do not outrun the code: that a task is above single-command level (the tool description tells the model; nothing counts calls per plan task — §3.16 counts them per aish task), that a resolved evidence step proves its task, and that the titles say what the model then does.

### 3.16 · `repeat_nudge` — a task repeating calls exactly, and the line that asks for a plan (#433)

**Built 2026-09-30.** Rationale, the measurement and the threshold's evidence: `docs/plan.md` §The repeat nudge. The agent counts, per task, every tool call the native loop dispatched and how many of them repeat an earlier call's `(tool, arguments)` exactly (`plan.call_key`: canonical JSON, keys sorted, values exact). Results are never looked at — that is the point: the loop detector (§6.6) keys on the result, so a repeated call against a live source whose answer differs a little each time is never a repeat to it.

**Who writes it.** `Agent._repeat_nudge`, after a step's results are appended, through `_emit_record` (log-only, §1.2). One record **per step whose calls cross a threshold**, sent or not (a step jumping K past two levels at once is one record): the first at `plan.REPEAT_NUDGE_AT` (2) exact repeats, each later one only when the count has at least doubled since the last crossing (2, 4, 8 …). Nothing is written while the replan triggers are off (`AISH_PLAN=tool`) or the native `plan` tool is not on the menu (`AISH_PLAN=0`): nothing is evaluated then. Never on claude-max, whose SDK owns the loop.

**Renderless**, in `RENDERLESS_STEPS`. The line itself, when sent, is an ordinary `[aish: …]` user message (hot/cold parity as every note, #171).

```json
{"kind": "repeat_nudge", "turn": 13, "model_call": 6, "calls": 6, "repeats": 2, "threshold": 2,
 "repeated": [{"tool": "run_command",
               "shown": "trippy search --site booking --location \"Osaka\" --checkin \"2027-03-23\" --checkout \"2027-03-27\" --ad…",
               "runs": 3}],
 "sent": true,
 "text": "[aish: this task has made 6 tool calls, none of them to the plan tool; 2 of them repeated an earlier call exactly: `trippy search … --ad…` (run 3 times). Before your next call, write a plan with the plan tool: what is left to do, one task per item.]"}
```

| field | why |
|---|---|
| `turn` | Stamped by `_emit_record` (§2). |
| `model_call` | The model call whose tool calls took the count over the threshold; the line, if sent, is in front of the NEXT one. |
| `calls` | N: tool calls the loop dispatched in this task so far, the plan tool's included. |
| `repeats` | K: of those, the calls whose `(tool, arguments)` equal an earlier call's in this task. |
| `threshold` | The level crossed. The next record needs `repeats ≥ 2 × this record's repeats`. |
| `repeated[]` | Up to `plan.REPEAT_LISTED` (3) repeated calls, most-repeated first (ties: first repeated first): `tool`, `shown` (a `run_command`'s command, else `name {arguments JSON}`, cut to 100 characters with `…`), `runs` (how many times it ran in the task). Exactly what the line lists. |
| `sent` | `true` when the line was appended. |
| `text` | `sent` only: the whole line as the model received it. |
| `suppressed` | not `sent` only: `plan_called_in_task` (a call named `plan` was made in this task, whatever it returned), `task_ending` (the loop detector or the stall cap ends the task at this step; its wrap-up turn has no tools), `stop_gate_armed` (a denial with a comment armed the stop gate), or `plan_has_open_tasks` (the chat's plan in force has an open task). Checked in that order; the first that holds is recorded. |
| `plan_revision` | with `plan_has_open_tasks`: the revision in force. |

**What it does NOT establish**, so the words do not outrun the code: that the repeats were a loop (driving a page repeats calls by construction, #251), or that a plan written after the line helped. It records what was counted and what was said.

**Read by** `aish explain`: an event between the rounds it fell between (`flow`), a `repeat_nudge` step on the step screen (pane `event`: the facts, the line as sent, the record), and a `repeat_nudge` row among the notes. `TestTheRepeatNudgeIsExplained`.

### 3.17 · `harness` — what aish itself said to the model, as a row (2026-10-05)

**BUILT (slice 1).** Every user-role message aish writes into the conversation that the owner did not type — a note opening with `[aish: `, a `/cd` or `/add-dir` announcement, a console share (`session._NOTE_MARKERS`) — is drawn as a trace row, live and on cold replay. Before this, such a note reached the model, was logged as a `message` record, and was drawn **nowhere**: live nothing emitted a step, and replay skipped the record (#171 had removed it from the user bubbles and nothing replaced it). The owner read local models reasoning *"the user wants me to add quick-reply chips"* about a note he could not see; across his last 150 chats the local model attributed the note to the user in 71 of 111 reasonings that followed one (a one-off regex count over the `reasoning` record that followed each note — a heuristic, not a committed measurement), Gemini in 2 of 113.

**It is a rendered kind with NO logged step.** The note's own `message` record is its one durable copy. Live, `Agent._append` — the one door every note comes through — hands `harness_step(record)` to `on_step` and NOT to `step_log`; cold, `reconstruct_events` turns the same record into the same step with the same function. So:

- the text is not duplicated into the log by this row, and a redaction or a scrub has the message record to act on — **with one exception that predates it**: the repeat nudge's own record (§3.16) also carries the line it sent, so that one note has two copies, and the step screen lists it twice (`r<n>` with the counts, `h<n>` with the message);
- every log written before this shows its notes too, with no backfill path;
- §1.3's two mechanisms are satisfied by construction in the other direction: rendered live and rendered cold, from one record.

```json
{"kind": "harness", "text": "[aish: … The rule 'quick-reply-chips' requires …]",
 "role": "user", "source": "answer_check", "model_call": 1}
```

| field | why |
|---|---|
| `text` | The note's content as the message record holds it — byte-identical to what the model received in the conversation (`TestANoteIsARow`). |
| `role` | The role aish APPENDED it with, which the record states. **Not** the role the provider delivered it in: on a `first_only` provider a system message becomes a user message, on Anthropic it is hoisted; that is the `sent` record's fact (§3.12) and is never claimed here. |
| `source` | Which code wrote the note (`answer_check`, `image_check`, `empty_reply`, `step_limit`, `loop_stop`, `stall_stop`, `plan_stall`, `plan_owner`, `repeat_nudge`, `tool_media`, `answer_withheld`, `render_error`, `cd`, `add_dir`, `console_share`, the outside-content notes `monitor_snapshot` and `inbox_report` (the daily inbox report, delivered KEPT: its heading opens with `agent.KEPT_OUTSIDE`, and while it is in the conversation every task starts tainted — `docs/mail-assistant.md` §The daily report), and `stopped` — `_finish_stopped`'s fallback for a headline it does not name), stamped on the message record by `_append(source=…)`. It names who spoke, never why. Absent on a record written before it; the row then draws as a plain "aish told the model" — an unnamed note is still a note. |
| `model_call` | The message record's own stamp (#262): the latest model call when the note was appended. |

**Placement.** A note appended during a task is drawn where it was appended, inside the open card. A note appended while no task runs (a `/cd`, a render report after the answer) cannot open a card — a step with no turn is a ghost card (§1.2) — so `Agent._show_harness` holds it and `run_task` draws it first thing in the next task; `reconstruct_events` holds a note that follows the turn's `task_end` the same way and emits it when the next turn opens. A note with no next task — written after the last turn of a chat nobody writes to again — is drawn nowhere, live or cold, until there is one. `Agent.reset()` (the CLI's `/new` and `/resume`) drops held notes with the conversation they belonged to, and a Retry that discards a task re-queues the notes that task drew first thing, because they are still in front of the question it re-asks — which is also where replay puts them. **The CLI writes no `task_end`**, so in a CLI-written log such a note replays at the end of the turn before it; the CLI has no live trace for that to disagree with. `TestBetweenTasks`, `TestDeliveryReviewFindings`; a log written before `source` existed draws every note it holds, `TestOlderLogs`.

**The step screen** (`explain.load`) derives the same step from the same record at the same place — after `task_end`, or before the first turn, into the next turn — and lists it as an event step `h<n>`, so a tap on the row opens it; its "the record" is the message record itself, never the derived step, and `harness` is kept out of `kinds_present`, which answers what the WRITER emitted.

**How a note is worded to the model — measured, not assumed (2026-10-05).** Every `[aish: …]` note `_append` adds as a message reaches the model inside `<system-reminder>`…`</system-reminder>` (`agent.NOTE_REMINDER`), the tag the system prompt already names as aish's voice (rule 2e). The choice rests on `scripts/measure_note_voice.py`: 105 recorded model calls on the owner's local model (Qwen3.6-35B-A3B, mlx) whose last message was a note, each request rebuilt byte for byte from the per-chat store (§3.12), the note rewritten per arm, one sample per arm per case, and the reasoning read BLIND (four readers, no arm, no note) for who it credited the instruction to:

| arm | credited to the user | to aish / the system | neither | unclear | answer addresses the note |
|---|---|---|---|---|---|
| A — the note as sent before | 62 | 13 | 28 | 2 | 16 |
| B — reworded in aish's voice (from aish, not the user; the rule quoted as the owner's; "the user has not seen" reworded) | 59 | 12 | 30 | 4 | 19 |
| D — A inside `<system-reminder>` | 37 | 22 | 41 | 5 | 15 |
| C — B inside `<system-reminder>` | 38 | 34 | 27 | 6 | 18 |

Paired by case: A→D, 35 cases stopped crediting the user and 10 started; A→B 18 and 15; D→C 17 and 18. So the frame moved it and the wording did not; D shipped, as the smaller change. **What it did not do:** about a third still credit the user, and the visible answer addressing the note (an apology, a thanks) is unchanged in every arm — no wording here fixes that. Read with the readers' own caveats: they read each reasoning's first 500–900 characters, two of four read the answer's opening only, and calls like "the user is being reminded" were labelled `user` by one reader and `neither` by another (the batches are shuffled across arms, so this spreads over all four). Only the measured shape is framed: notes INSIDE a tool result and the `/cd`/`/add-dir`/console announcements (worded as the owner's own action) are unchanged. Cases and replies live in the private trees (`~/.config/aish/evals/note-voice/`, `~/.local/state/aish-replay/note-voice/20261005-201636/`); `TestTheMeasuredWording` pins the shipped frame to the script's arm D.

**What enforces "nothing missed".** Not per-site discipline — that is what left these invisible. (1) The row is decided inside `_append`, so any note through it is drawn. (2) `TestOneDoor` lists every direct write to `self.messages` with the reason it may exist and fails on a new one. (3) `TestNothingTheModelGotGoesUnrowed` runs scripted paths and fails if any user message a model call received is neither what the owner typed nor a row.

**Words aish puts INSIDE a tool result (slice 2).** Some steer the model rather than inform it: the `prefer_over` nudge (`prefer_tool`, #140), the plan line after a denial with a comment (`plan_denial`, #433), the line naming tools the owner's card comment matched (`tool_hint`, `docs/tool-menu.md` *The owner's words*), the read_docs line on a command that failed with a usage-error status (`read_docs_hint`, H3 #444 — `USAGE_ERROR_NOTE`), and the read_url line on a command that named a public web address (`fetch_route`, H3 #444 — `PUBLIC_URL_NOTE`). The code that writes each registers it (`Agent._note_in_result`, by call id) — **never found by matching the text**, because a command's output or a file read can contain a line in aish's note format and a row claiming aish wrote it would be §0's confident false statement (`test_output_that_imitates_aish_draws_nothing`). The result's message record carries `notes: [{source, at, chars}]` — offsets into its own `content`, so the words are not stored twice — and `embedded_harness_steps` turns them into `harness` steps with `role: "tool"` and the `call` they belong to, live and cold; the row is drawn UNDER that call's row. **On claude-max these nudges still reach the model, but no row is drawn**: the SDK loop appends no tool-role record, so there is no `notes` to carry them. The other in-result notes (pagination and cut hints, a search engine's fallback, a plugin's status line, the media placeholders) are reading aids that belong to the result, and are not rows.

**Every result message names its call (`call`, slice 2).** Minted where `_call_result` always minted it — same number, same order — and stamped on the tool-role `message` record, so the step screen's *what the model was given* is an EXACT join (`message_by_call`) to the text the model was handed, whole, including anything aish added — and in a mixed batch, where concurrent reads are collected before the calls that prompt, each result carries its OWN id (`TestEachResultNamesItsOwnCall`). It outranks the step's own `output`, which is the recorder's preview and, for a shell command, the output without the edited-command line, a nudge or a denial's guidance — the pane used to show that under the same heading. `TestWordsInsideAResult`.

**claude-max (slice 3).** The SDK is sent ONE user message: the rules prose, then the pending notes (a `/cd`, an `/add-dir`, the output of a `!` command, a render report), then the owner's words — and only his words were recorded, so the rest reached the model with no record holding it. Each piece in front of his words is now recorded as a note of its own (`ClaudeMaxAgent._record_note`, sources `rules`, `cd`, `add_dir`, `user_command`, `render_error`) and drawn as a row; the rows say what aish added, not that the SDK received separate messages, which it did not. Two of those pieces had no note marker, so a record of them would have replayed as a user bubble: the `!` output now opens with `[aish: ` (`SESSION_NOTE`), and the rules prose is disarmed and wrapped in `<system-reminder>` as the native reminder disarms and wraps it — a change to what claude-max is sent — with `<system-reminder>` added to `_NOTE_MARKERS` (owner text never opens with it: `disarm_markers` breaks the tag in all he types, and no log on his machine held such a user record on 2026-10-05). The rules prose is therefore stored in the log on this backend, once per turn. Two readers kept a private idea of "aish's own text" that the new marker did not reach, and both now ask `synthetic_kind` as well: the objective tracker (`objective._aish_wrote`), which would otherwise have read the rules note as a message he TYPED — the one input it must never take as his — and the curation ledger's windows (`curate._windows`), where any note mid-task, on every backend, had opened a window of its own and handed the reads after it to aish (`test_aishs_own_note_mid_task_neither_splits_the_window_nor_counts`). `ClaudeMaxAgent.add_system_note` exists now; without it the server's render report was dropped silently inside its `suppress`. `TestClaudeMaxNotes`.

**Not yet covered, stated so the words do not outrun the code:** the per-task reminder on the native loop (drawn only as the `knowledge` row, and only when something was preloaded); the in-result reading aids above, which are visible only in the result's exact copy; and the model calls outside the acting conversation, whose RESULTS are rows since §3.18 — except the two titlers and the curation judge, listed there.

### 3.18 · `outcome` — what a decision made beside the acting model produced (2026-10-05)

**BUILT.** aish makes model and embedding calls outside the acting conversation, and evaluates rules beside it. Their records existed (`rule_eval`, `gate`, `role`, `objective`) and are renderless, or did not exist at all (the rule compiler's call left nothing), so the owner saw a rule refuse, an objective change or a rule fail to compile with no row saying what had decided it. An `outcome` is the RESULT of one such decision as a rendered row — never the side call's prompt, which stays in its own record or nowhere. One kind for all of them, told apart by `of`, so a reader and a renderer learn one shape:

| `of` | when | fields | drawn |
|---|---|---|---|
| `rules` | `seed_rules`, every turn, both backends | `bound[]` (`rule`, `trigger`, `sim`/`floor` where a meaning trigger's embedding decided it, `held_unevaluable`), `checked`, `unevaluable[]`, `broken[]` | only when a rule is in force, could not be evaluated, or does not compile — a turn under no rule has its `rule_eval` record and no row |
| `answer_check` | the delivering pass of `_verify_answer` | `met[]`, `not_followed[]` | when a rule with an answer check was in force. The asks before it are `harness` rows (§3.17); this is how the checks ENDED |
| `rule_compile` | `_compiled_fields`, inside a `create_rule`/`edit_rule` call that carried `request` | `status` (`compiled` \| `partial` \| `no_rule` \| `unreachable`), `model`, `rounds`, `dropped`, `error` (scrubbed, capped at `OUTCOME_TEXT_CHARS`), `call` | under its call's row |
| `objective` | the tracker, after the answer (`objective.track_at_boundary`) | `status` (`revised` \| `invalid` \| `unavailable`), `statement`, `change`, `revision`, `model`, `why`, `after_turn: true` | revised, or failed on a model it named. Unchanged, not admitted and no-model-to-run-on draw nothing: a row on nearly every turn, and the strip says them |

`outcome` is logged and rendered (`_emit_step`, in `TURN_STAMPED_STEPS`, NOT in `RENDERLESS_STEPS`), so cold replay draws it from the record like any step, and the step screen lists it as `o<n>` (`explain._outcome_facts`: the record's own fields, named, nothing worked out from them).

**After the answer (`after_turn`).** The tracker writes after `done`, when the turn's card is finished; a step through `traceStep` would open an empty card of its own. So the server pushes the step it logged, and `afterTurnStep` draws it on the LAST FINISHED card and drops that card's cached record so a tap finds its step. On cold replay the record sits inside its turn, whose card is still open, and draws through `traceStep`. That holds because the row is written only while no LATER `task_start` follows the boundary: the tracker's boundary check is a prefix check, so his next turn can begin while it reads, and a revision may still land then — but its row would sit in the next turn's records and be drawn on that turn's card, so it is dropped and the revision written without it (`test_a_turn_that_began_meanwhile_keeps_the_revision_but_draws_no_row`). A chat switch forgets the last finished card (`lastFinishedTrace = null` beside `clearObjective()`): a warm paint runs no `finishTrace`, and a result would otherwise land on the left chat's stashed card. The outcome is in the tracker's own conditional append, so it is written only if what it reports was — an outranked or rewritten boundary draws nothing. **It is not activity** (`SessionLog._is_activity`): it is about a turn he has already read, and counted it would mark the chat unread seconds after he left it, #201 by a new route. `TestTheTrackersRow`, `test_a_result_decided_after_the_answer_joins_the_finished_card_never_a_new_one`.

**The rule compiler asked the wrong backend, and this record is how that becomes visible.** The agent holds a BARE model name (its provider is a separate field), and `make_compiler(self.model)` handed that name to `backends.parse_model`, which routes a bare name to ollama: on the owner's machine, 14 `create_rule` calls in 7 chats had failed with *model 'gemini-3.5-flash' not found* — ollama, asked for a Gemini model — and fell back to the fields the acting model named or to an ERROR, with nothing recording why. The compiler now asks `roles.session_model_spec(provider, model)`, the session's own backend, provider-qualified; claude-max has none and says so (`unreachable`). `TestOutcomes`.

**Model calls outside the conversation, and where each one shows:**

| call | result shown as |
|---|---|
| rule compiler (`rule_compiler.make_compiler`) | `outcome{of: rule_compile}` under the call, and the approval card |
| meaning triggers and answer checks (embeddings, `rules.evaluate` / `rules.verify`) | `outcome{of: rules}` and `outcome{of: answer_check}`; the similarities are in `rule_eval` and `gate` |
| objective tracker (`roles.run`, charter `tracker`) | `outcome{of: objective}` on the turn it read, and the objective strip |
| verifier (`roles.run`, charter `verifier`, docs/verifier.md) | its ask as a harness row when it sends a draft back, and the silent-ending line on a delivered draft; no `outcome` row — the owner decided its findings go to the model, not to him |
| knowledge preflight (embeddings) | the `knowledge` row (unchanged) |
| retro-match on the rule approval card, `recall` ranking, the near-duplicate memory check (embeddings) | the card, the `recall` row, the `admission` record and the refusal text (unchanged) |
| chat titler (`server._model_session_title`) | the chat's title in the sidebar only; the call itself leaves no record |
| export titler (`server._model_title`) | the PDF's title and filename only; no record |
| curation judge and its duplicate search (`aish-curate`, weekly, outside any chat) | `curation-actions.jsonl` and its notification; no chat row |

### 3.19 · `learning` — whether a task went the long way round, and the chip it earned (#446)

**BUILT 2026-10-12.** Rationale, thresholds and their measurement: `docs/learning-suggestions.md`. At every delivered answer the surface (`server._run_task`, the CLI REPL and one-shot) reads back the records the task appended to the log since it started and folds them with `learning.shape_of` — the same function the replay check `learning_suggested` runs over a recorded log.

**Who writes it.** The surface, through `logref.step` (the log's one lock, §8.4), inside the turn's `task_start`/`task_end` brackets on the web, after the answer and before `task_end`. One record per delivered answer, tripped or not (§0 corollary 2; it is also the consultation counter `docs/vocabularies.md` asks for). None for a turn that failed, a `!` command, `AISH_LEARNING=0`, or a session with no log. **Renderless**, in `RENDERLESS_STEPS`, and never handed to `on_step`. Not activity.

```json
{"kind": "learning", "turn": 12, "records": 214,
 "counts": {"calls": 41, "repeats": 10, "refusals": 1, "corrections": 2},
 "stopped": null,
 "at": {"calls": 25, "repeats": 5, "refusals": 2, "corrections": 2},
 "tripped": ["calls", "repeats", "corrections"],
 "chip": true}
```

| field | why |
|---|---|
| `turn` | The agent's turn counter at the answer (§2), stamped by the surface. |
| `records` | How many records the fold read. Zero counts with `records > 0` is a quiet task; with `records: 0` nothing was read. |
| `counts` | `calls`: `call` records. `repeats`: calls whose `(tool, arguments)` equal an earlier call's, by `plan.call_key` (§3.16's K, from the recorded — capped — arguments). `refusals`: `gate` records with `at: "gate"`, `verdict: "refused"` and a non-empty `tool` (the stop gate's arming row names none). `corrections`: `tool` steps carrying `comment` (§3.4). |
| `stopped` | The `source` of a note `_finish_stopped` wrote (`loop_stop`, `stall_stop`, `step_limit`, §3.17), or `null`. |
| `at` | The thresholds in force when this was decided (corollary 1): a reader never needs the version of `learning.py` that wrote it. |
| `tripped` | The signals at or over their threshold, in the order `stopped`, `calls`, `repeats`, `refusals`, `corrections`. Empty when none. |
| `chip` | Whether the answer carried the chip. Cold replay reads THIS to re-add it to `done` (`learning.with_chip`), so hot and cold agree. |
| `withheld` | Present only when `tripped` is non-empty and `chip` is false: `not_owner_sent` (a trigger or restart recovery started the task) \| `learn_task` (the task was `/learn`) \| `one_shot` (CLI argv run) \| `cooldown` (the chat's previous evaluated task showed it). Checked in that order; the first that holds is recorded. |
| `unevaluated` | Instead of all the above when the evaluation raised: the exception's type name, `chip: false`. |

**What it does NOT establish:** that the task actually went badly — it records what was counted and what was shown; or that a lesson was saved — that is the `/learn` turn's own records, if he tapped it.

### 3.21 · `sandbox_refusals` — what the kernel refused a SUCCEEDED sandboxed run, read after its step (epic #462)

```json
{"kind": "sandbox_refusals", "turn": 7, "call": 3, "read": true,
 "refused": [{"process": "bash", "op": "process-exec*", "target": "/usr/bin/which"}],
 "refused_seen": 1, "sample": true, "log_ms": 774, "log_reads": 1}
```

Written once for every `run_command` step whose `sandbox.deferred` is `true` — a run that SUCCEEDED, or one that FAILED whose reads before returning found nothing (its step then carries both its own empty `refused` sample and `deferred: true`; delivery review F1) — by `Agent._defer_refusal_read` through `_emit_record`, and **renderless** (`RENDERLESS_STEPS`), so hot and cold replay are identical. `turn` and `call` are set explicitly from the moment of dispatch — never stamped at delivery, when the agent may be calls or a turn further on — and are the join to the step. `read: false` with `why` when the read did not complete: `too many refusal reads were already waiting`, `the read had not finished 10 s after the task ended`, `aish stopped before the read finished`, or the exception the read raised. A record with refusals also arms the card for the same command proposed again in the chat. A `deferred` step with NO such record means the record was never written, and aish does not know which of two things happened: the process ended before it could be written (SIGKILL, power), or writing it failed — the delivery swallows a write error (a log moved away, `SessionLogMoved`) so a closed log cannot kill the reader thread, and that leaves no trace anywhere. The step's own `deferred: true` is what says a record was owed (§0 corollary 2). `refused` has §3.4's meaning and the same sample caveat. `docs/sandbox.md`.

### 3.22 · `presented` — a turn whose answer CODE composed, with no model call (#142 W5)

```json
{"kind": "presented", "turn": 1, "by": "code", "chars": 2140, "model_calls": 0}
```

Written once by `Agent.present` (and `ClaudeMaxAgent.present`) through `_emit_record`, between the turn's user message and its assistant answer, and **renderless** (`RENDERLESS_STEPS`): it draws nothing live and is skipped on replay, so hot and cold are identical — and, being a trace, it keeps a turn that holds nothing else reconstructable (`reconstruct_events` returns the flat fallback for a log with no trace). Its one producer today is the daily inbox report (`launch_triggered` with a `report`, and since 2026-11-12 optionally a `brief`, which is then the presented answer). `chars` is the length of the answer the log holds; `model_calls` is 0 by construction — the path calls no backend. **The answer itself is an ordinary assistant message**: the LOG's copy is the presented text — the brief when one was sent, else the report (`record_content`) — the MODEL's copy is `agent.PRESENTED_POINTER`, because the report (the working copy) is already in front of the model as the kept note. The message record carries that model copy as `model_content` (`_append(model_copy=True)`), and `SessionLog._parse` restores it, so a cold reopen gives the model what the live conversation held.

**The turn's `done` event carries `presented: true`** (since 2026-11-29), live from `_run_task` and cold from this record (`reconstruct_events` sets it on that turn's `done` and no other). It is what lets the client arm the answer's message actions — buttons only code may make (`docs/web-frontend.md` §Message actions). A turn with no `presented` record never carries the flag.

**What it does NOT establish:** who sent the text over `/trigger` — the server knows only that a token holder did (`server.REPORT_NOTE_HEADING` says so); or that the owner read it.

### 3.23 · `case_act` — an owner case verb proposed through the `cases` tool (#142 W5)

```json
{"kind": "case_act", "turn": 2, "verb": "close", "outcome": "applied", "cases": ["case-0123456789ab"]}
```

Written by `Agent._cases` through `_emit_record` for every CHANGE or CREATE the model proposed, whatever became of it, and **renderless** (`RENDERLESS_STEPS`). `outcome`: `blocked` (the task was not sent by a person — `why` says so; no card was shown), `denied`, `held` (approved with a comment: nothing ran), `applied`, or `not_applied` (approved, then refused at apply time — the store changed since the card, or a watcher pass held the store's lock). `cases`: the case ids the applied act touched (`case`, and `into` for a merge or move); empty otherwise. LOOK calls (`list`, `show`) write none. The act itself — who, what, when, and the typed fields — is ALSO appended by the case store's one writer to `<state>/mail/case-acts.jsonl` (`mailcases.read_acts`), which is the case history `show` prints; this record is the session's side of it. No mail text and no note text is recorded here (§8.6).

**What it does NOT establish:** that the person who tapped the card read it; a chip tap and a typed message are the same `task` to the server, so `task_from_owner` true means *a person sent this task*, not *he typed these words*.

### 3.24 · `preference_act` — an owner inbox preference proposed through `inbox_preferences` (#142 W5)

```json
{"kind": "preference_act", "turn": 2, "action": "add", "pref_kind": "hide", "outcome": "applied", "id": "pref-0123456789"}
```

Written by `Agent._inbox_preferences` through `_emit_record` for every add, edit or remove the model proposed, whatever became of it, and **renderless** (`RENDERLESS_STEPS`). `outcome` has `case_act`'s vocabulary: `blocked` (not a task a person sent — `why` says so; no card), `denied`, `held`, `applied`, `not_applied` (approved, then refused at save time: the store changed since the card, or its lock was held). `pref_kind` is the typed kind; `id` the saved or removed preference (empty unless applied). A `list` writes none. The act with its typed fields and the session + turn it came from is ALSO appended by the store's one writer to `<state>/mail/preference-acts.jsonl` (`mailprefs.read_acts`). **What it does NOT establish:** what `task_from_owner` does not (§3.23).

### 3.25 · `item_act` — an owner resolve / restore proposed through `inbox_items` (#142 W5)

```json
{"kind": "item_act", "turn": 3, "call": 4, "verb": "resolve", "anchor": "3e2e…", "outcome": "applied", "carded": false, "items": ["needs|3e2e…|club@swim.example"], "what": "pay", "party": "club@swim.example", "day": "2026-11-02", "ref": "3e2ea1e21b1b"}
```

Written by `Agent._inbox_items` for every resolve, restore, vouch or revoke the model proposed (`verb`; a vouch or revoke carries an empty `anchor`, and its act — domain, meaning, the card's sentence, `by: owner`, session and turn — is appended to `<state>/mail/settler-vouch-acts.jsonl` by `mailitemtool`, read by `mailvouch.current`), whatever became of it. `outcome` has `case_act`'s vocabulary: `blocked` (not a task a person sent — `why` says so; no card), `denied`, `held`, `applied`, `not_applied` (refused at save time: the item changed since it was planned, or the item acts' lock was held). `anchor` is the item's anchor digest (absent on `blocked`, which plans nothing); `items` the item keys (`kind|anchor|counterparty`) the act covered, only when applied. **`carded`** says whether a card was shown: `false` for a resolve / restore applied with no card when a person sent the task (the owner's decision of 2026-11-12), `true` for a vouch / revoke and for any resolve of an item carrying a caution mark (always carded, whatever his message says — `docs/mail-assistant.md` §The verbs). `what` (the item's ask, or *your turn* / *their turn*), `party` (the counterparty's address as shown, `mailindex.shown_party`), `day` and `ref` are the row's fields — code's words and an address, never a subject or a body (§8.6). A `list` writes none. The act — verb, anchor, item keys, the card's or the result's sentence, `carded`, `by: owner`, the session and turn — is ALSO appended by the one writer to `<state>/mail/item-acts.jsonl` (`mailitems.read_acts`), which is what `mailitems.Context.state_of` reads.

**Amended 2026-11-12 (slice 1c): `item_act` LEFT the renderless registry**, as `trim` did (§1.3): with no card shown, what was marked done must reach him in code's words whatever the model says, so the record is emitted through `_emit_step` (logged AND handed to `on_step`), joins `TURN_STAMPED_STEPS`, carries the `call` it belongs to, and is drawn by `traceStep` as a row under that call (`app.js` `itemActView`) — live and on replay alike, since `reconstruct_events` no longer skips it. Every outcome draws, saying what the record holds. `TestTheRowLiveAndCold` (tests/test_mailitemtool.py), `tests/js/test_item_act_row.js`.

**What it does NOT establish:** what `task_from_owner` does not (§3.23); that the person who asked meant THIS item when the model chose the ref (the stated, accepted risk — `docs/mail-assistant.md` §The verbs); and that the matter is done in the world — only that he said so.

### 3.26 · `item_settlement` — one settlement judgement on one (item, candidate) pair (#142 W5)

**Where it is written:** ONLY in the judgement store, `<state>/mail/settlements/<aa>/<anchor digest>.json` under `judged`, keyed `item key|candidate digest|charter digest`, by the watcher's settlement step (`mailsettle.settle_pass`, under the pass lock). No session log carries one. The record has no `kind` field: the store is its only home.

```json
{"item": "needs|bfe9…|club@swim.example", "kind": "needs", "candidate": "1fc5…",
 "charter": "item-settler", "charter_version": "1", "charter_digest": "5d2a…",
 "model": "gemini:<flash>", "at": 1793549000.0, "ending": "ok", "why": "",
 "answer": "settled_by", "reason": "…", "citations": ["m1", "k1"],
 "tier": "same counterparty", "ties": ["counterparty"],
 "input_digest": "c7d2…", "attempts": 1, "usage": {"input": 900, "output": 60}}
```

| field | why |
|---|---|
| `item`, `kind`, `candidate` | The pair: the item key and the later mail code tied to it. |
| `charter_*`, `model` | Which judge, examined against which text: a charter edit is a new judgement (idempotence is per item, candidate and charter digest). |
| `ending` | `ok` or `invalid` — only final endings are written; `unavailable` and `unadmitted` write nothing and are retried. |
| `answer`, `citations` | The validated answer (`mailsettle.Settlement`): `settled_by` (always `k1`, the candidate), `still_open` or `cannot_tell`. |
| `reason` | The judge's capped, de-linked sentence — for the driver's audit. **NEVER rendered**: the report's evidence line is composed by code from `tier`, the candidate's sender, first-read time and STORED amounts. |
| `tier`, `ties` | What code saw when it chose to ask: the tier rule's answer and the tie signals. Re-verified by code on every read (`mailitems.Context._judged`) — a candidate that later carries a caution, fails the tier rule, or is followed by newer mail settles nothing. |
| `input_digest` | The bundle's bytes are in the evidence store. |

**What it does NOT establish:** that the matter is settled. A `settled_by` demotes the item into the report's named "Probably settled" line; only his word removes it.

### 3.27 · `skill_run` — one third-party skill run in quarantine (#467 slice 2b)

```json
{"kind": "skill_run", "turn": 4, "call": 2, "skill": "pdf", "model": "gemini:gemini-3.5-flash",
 "ended": "answered", "model_calls": 6, "commands": 3,
 "files": [{"path": "<state>/skill-runs/session-20261112-101200-123456/20261112-101500-pdf-a1b2c3/files/01.pdf", "size": 1630, "kind": ".pdf"}],
 "links_skipped": 0, "over_cap": 0,
 "sandbox": {"read": true, "refused": [], "refused_seen": 0, "sample": true, "log_ms": 812, "log_reads": 1},
 "claim": "done", "report_chars": 140, "usage": {"input": 9120, "output": 610}, "ms": 41200,
 "run_dir": "<state>/skill-runs/session-20261112-101200-123456/20261112-101500-pdf-a1b2c3",
 "inputs": ["/Users/me/project/form.pdf"], "approved": "standing grant",
 "grant": {"at": "2026-11-12T10:02:41", "how": "web card"}}
```

Written once per `use_skill` call that ran a runner, by `Agent._use_skill` through `_emit_record` after `skill_runner.run` returns, and **renderless** (`RENDERLESS_STEPS`). `turn` and `call` join it to the `use_skill` step. `model` is the spec the runner ran on (the session's own); `usage` is the providers' own reports summed over the runner's calls — attributed here, apart from the acting model's. `ended` is aish's observation: `answered`, `budget`, `time`, `cancelled`, `model_failed` (`error` carries the call's failure), `error` (aish stopped the run on its own error), or `unknown`. `sandbox` is the run's kernel refusals read ONCE at its end with §3.4's meaning and sample caveat, or `{read: false, why}` (`no command ran`, or the read failed). `claim` is the status the runner STATED (`done` / `failed` / `needs_input` / `none stated`) — its claim, not a fact; `report_chars` the length of its capped report, whose text is in the tool result and not here. `inputs` are the resolved paths the runner was given. `approved` is how the run was let through (slice 2c): `card` (the owner answered a card) or `standing grant` (no card; his recorded "Always for this skill" covered it). `grant` is present when a grant was involved: on a `standing grant` run, the grant relied on (`at` when he gave it, `how` the surface); on a `card` run, the grant that card's "Always" just recorded. Absent otherwise, including when an "Always" could not be recorded. A call refused for its origin writes `{kind, skill, ended: "blocked", why}` and nothing else; the other refusals (no seam, no sandbox, bad inputs, a denied card) write no record — the `use_skill` step's result says which.

**What it does NOT establish:** that the files are what the brief asked for, or that the runner's claim is true; the runner's own steps are in no record beyond these counts (nested rendering is a later slice).

### 3.28 · `subagent_run` — one subagent's run (docs/subagents.md, slice 1)

```json
{"kind": "subagent_run", "turn": 3, "call": 1, "subagent_type": "reviewer",
 "model": "gemini:gemini-3.5-flash", "ended": "answered", "model_calls": 7,
 "reads": ["/Users/me/project/parser.py"],
 "commands": [{"command": "git diff main...HEAD", "exit": 0}],
 "refused": ["read_file /Users/me/.ssh/id_rsa: failed, Operation not permitted"],
 "sandbox": {"read": true, "refused": [], "refused_seen": 0, "sample": true, "log_ms": 790, "log_reads": 1},
 "git": "/Library/Developer/CommandLineTools/usr/bin/git",
 "report_chars": 2310, "report_cut": false, "usage": {"input": 41200, "output": 1900},
 "ms": 38400, "run_dir": "<state>/subagent-runs/session-20261122-101200-123456/20261122-101500-reviewer-a1b2c3",
 "prompt_chars": 640}
```

Written once per `agent` call that ran a subagent, by `Agent._run_subagent` through `_emit_record` after `subagent.run` returns, and **renderless** (`RENDERLESS_STEPS`); `turn` and `call` join it to the `agent` step, whose `subagent` key (§3.4) carries the prompt verbatim and the envelope. `model` is the session's own spec; `usage` is the providers' reports summed over the subagent's calls, attributed here and never inside the acting model's (`aish usage`, "subagents"). `ended` is aish's observation: `answered`, `budget`, `time`, `cancelled`, `model_failed` (`error` carries it), `error`, or `unknown`. `reads` are the files a confined read returned; `commands` each command with its exit status (`null` when none was printed); `refused` every call aish did not run (a tool outside the closed set, an empty command, an unresolvable path) or that failed (a read whose confined `head` exited nonzero, with its stderr tail). `sandbox` is the run's kernel refusals read ONCE at its end with §3.4's meaning and sample caveat, or `{read: false, why}`. `git` is the binary on the exec list, empty when none; `git_unavailable` says what was observed when git was looked for and could not be used. `report_chars` / `report_cut` are the capped report's length and whether the cap cut it; the text is in the tool result, not here. A call refused for its origin writes `{kind, subagent_type, ended: "blocked", why}` and nothing else; the other refusals (a bad prompt, a bound rule, one already running, no seam, no sandbox) write no record — the `agent` step's result says which.

**What it does NOT establish:** that the report is right, or that the subagent looked where its report says it did beyond the reads and commands listed; its own steps are in no record beyond these lists.

**The researcher's shape (2026-12-07, docs/subagents.md "The researcher").** Same kind, same join, same `ended` vocabulary, different lists — a researcher reads no file and runs no command, so `commands`, `sandbox`, `git`, `git_unavailable` and `run_dir` are absent, and `reads` and `refused` hold objects:

```json
{"kind": "subagent_run", "turn": 4, "call": 2, "subagent_type": "researcher",
 "model": "gemini:gemini-3.5-flash", "ended": "answered", "model_calls": 9, "web_calls": 11,
 "searches": 4, "queries": ["bosch smv4htx00e cena", "…"],
 "reads": [{"url": "https://shop.example/p", "landed": "https://shop.example/p?x=1",
            "reader": "fetch", "chars": 11840}],
 "page_chars_total": 61230,
 "refused": [{"reason": "walled", "what": "https://other.example/p"}],
 "refused_by_reason": {"walled": 1}, "searches_walled": 0, "browser_unavailable": [],
 "report_chars": 3120, "report_cut": false, "usage": {"input": 88000, "output": 2100},
 "ms": 71400, "prompt_chars": 212, "run_in_task": 1}
```

`queries` are what it searched for, scrubbed. `reads` is every page it was handed, with the address the page LANDED on and which reader got it (`fetch`, or `browser` = the anonymous profile — a read the fetch could not do and the browser did counts once, as `browser`); `chars` is the length of the text its model was handed, and `page_chars_total` their sum — the characters that stayed out of the main chat. `refused` is every call that handed back no page or results, with a reason from the CLOSED vocabulary `researcher.REFUSAL_REASONS` (`no_such_tool`, `bad_arguments`, `over_web_budget`, `error`, and the reader's `not_http`, `carries_secret`, `not_public`, `unresolvable`, `http_error`, `fetch_failed`, `not_text`, `blank`, `walled`, `browser_unavailable`); `refused_by_reason` counts them. `searches_walled` counts searches during which the shared search-wall cooldown moved (another chat's search at the same moment can move it too). `browser_unavailable` lists aish's own sentence for each read where the anonymous browser could not be used. `run_in_task` is its ordinal among the task's researchers. **A researcher refused at the tool** writes `{kind, subagent_type: "researcher", ended: "blocked", why, prompt_chars, run_in_task}` for EVERY refusal (unlike the reviewer), `why` one of `prompt_over_cap`, `prompt_carries_secret`, `prompt_carries_personal`, `personal_unreadable`, `per_task_cap`, `rule_bound`, `no_seam`, `busy` — or `origin <origin>` from the authorization refusal both types share.

**What it does NOT establish:** that a page said what the report says it said — the pages are not kept; that a `chars` figure is the page's size (it is what the reader handed on, after the per-page cap); or what the researcher's model calls carried — they leave no `sent` record.

### 3.29 · `evidence_check` — whether the verifier checked a task's answer, and what came of it (docs/verifier.md)

```json
{"kind": "evidence_check", "turn": 6, "ended": "answered", "ran": true, "held": true,
 "model": "gemini:gemini-flash-latest", "answer_chars": 1210,
 "shape": {"tool_calls": 4, "outside_reads": 3, "tools": {"web_search": 1, "read_url": 3},
           "draft_chars": 1480},
 "check": {"status": "ok", "ms": 17250, "role_ms": 17190, "attempts": 1,
           "usage": {"input": 31800, "output": 410}, "verdict": "gaps",
           "kept": {"unsupported": 1}, "dropped": {"claim_not_in_draft": 1},
           "record_chars": 96000, "record_parts": 14, "left_out": 0, "trimmed": 0, "cut": false},
 "outcome": "sent_back", "delay_ms": 31900,
 "rework": {"model_calls": 2, "usage": {"input": 64000, "output": 900}, "tool_calls": 1,
            "tools": ["read_url"], "answered": true, "note": false,
            "claims": [{"kind": "unsupported", "present": false}],
            "draft_chars": 1480, "delivered_chars": 1210}}
```

Written ONCE per task end by `Agent._record_evidence` through `_emit_record` — from
`run_task`'s `finally` on the native loop (every ending: an answer, the loop detector /
stall cap / ceiling, a Stop, an exception) and from `verify_final` on claude-max — and
**renderless** (`RENDERLESS_STEPS`). A task that did not run the check carries `ran:
false`, `skip` (one of `verifier.SKIP_REASONS`) and, for a structural reason, `why` (the
admission phrase, the charter's load error, the origin), plus `shape` for the whole task
and `answer_chars`: absence is never the evidence. A task that ran carries `check`,
`outcome` (`clean` \| `sent_back` \| `failed` \| `timed_out` \| `cancelled`), `delay_ms`
(perf-counter, from the checked draft's completion to the delivery, rework included;
absent when the task did not end with a delivery), `superseded` when owner messages
arrived during a clean check, and on `sent_back` the `rework` facts. `check.status` is a
`roles.Status`, `timed_out` / `cancelled`, or `error` (aish's own check code raised; `why`
names it); `check.ms` is wall time including the
watchdog, `role_ms` the role's own. `shape` is counted from `_turn_calls` (a call that
raised inside aish before reaching it is not among them). `rework.claims[].present` is a
string comparison after whitespace normalisation — an observation, not a judgement of
whether the claim was fixed; it is `null` for a finding with no claim (a rule of his broken
by what the answer left out — there is nothing to look for, and `"" in text` would read
`true` for every answer), and a finding about one of his rules adds `rule`. When the check
was handed rules carrying `judged: true` (docs/verifier.md, "The owner's requirements"),
`check` adds `judged_rules` (their names, in binding order), `kept_rules` (`{name: n}`,
findings kept per rule) and, when a rule did not fit or had a name the grammar refuses,
`rules_left_out`; a check handed none carries none of the three, and `check.kept` may then
also count `rule_broken`. Read by `aish verifier` (`verifier_report.py`) and, joined to
the task's `role`, `gate` and message records, by `aish verifier --cases` / `--case`
(`verifier_cases.py`, docs/verifier.md §Cases).

**What it does NOT establish:** that a flagged claim was false, that a clean check means
a supported answer, or anything about tokens an abandoned (timed-out) call spent after
the watchdog let it go.

### 3.30 · `model_switch` — the owner changed the model while the turn ran (2026-12-10)

```json
{"kind": "model_switch", "turn": 4, "from_model": "gemini:gemini-4-hydrogen",
 "to_model": "local:qwen3-8b", "during": "retry_wait", "model_call": 7,
 "identity_updated": true}
```

RENDERED and turn-stamped, on `retry`'s terms: an owner decision that changes what runs is a step on the timeline. The session's `model` record is written directly ahead of it.

| Field | Establishes |
|---|---|
| `from_model` / `to_model` | The specs before and after, as `--model` would spell them. |
| `during` | Which opening the switch was taken at: `step_boundary` (between steps — the step that was running finished on `from_model`), `headroom_wait` (the call left the rate-limit queue; nothing was sent), `after_failure` (a send failed and the switch replaced whatever came next for it), `retry_wait` (a wait before a retry was cut short). |
| `model_call` | Present for the three non-boundary openings: the call that was abandoned unserved. The call that follows on `to_model` has its own number, `brief` and `sent`. |
| `identity_updated` | Whether the system prompt's identity section for `from_model` was found and replaced. False means the model was still handed the old one. |

**What it does NOT establish:** why the owner switched; that `to_model` then answered (read the `sent`/`reasoning` that follow, or the `model_error`s); or how long a cut-short wait had left — the `model_error` before it carries the wait that was PLANNED (`waited_s`), not the part that elapsed. A model picked during a turn's last step leaves no such record: it takes effect after `task_end`, as a bare `model` record.

### 3.20 · `mail_verdict` — the inbox assistant's verdict on one mail (#142 W5)

**BUILT 2026-10-24 (slice S1, shadow).** Rationale and fences: `docs/mail-assistant.md`. One record per (mail, Reader model), written by `mailverdicts.build_record` for every inbound mail a shadow pass or a backtest arm assessed — gated, unadmitted and failed readings included (§0 corollary 2: a mail that was not read says so).

**Where it is written, and where it is not.** In S1 the record lives ONLY in the verdict store, `<state>/mail/verdicts/<dd>/<mail digest>.json` under `by_model`, and in a backtest run's own copy of that store. **No session log carries one, and nothing reads one to act.** The kind is in `RENDERLESS_STEPS` so that the slice which first carries a verdict into a session (S2, as a tainted outside-content note) cannot open an empty live card or replay as a row; until then that registration is a guard, not a description of a live emitter.

**Change discipline.** `v` is the record version (`RECORD_VERSION`); a field added keeps `v`, a field whose meaning changes bumps it, and a reader keys on `v` rather than guessing from shape. **`v: 2` since 2026-11-03 (round 8):** `observation.admitted` entries are `case:address` (were `case:domain`), `gate.grade.how` no longer carries `replied` (a reply addressed to the sender is `wrote`), and `gate.grade.withheld` was added. No code reads those three fields today (`mailview` reads `gate.grade.grade`, unchanged); a reader of them keys on `v`.

```json
{"kind": "mail_verdict", "v": 2,
 "mail": "3f1c…", "provider_id": "18c2…", "at": 1780086400.0, "at_source": "provider",
 "direction": "in", "model": "gemini:<flash>",
 "charter": "mail-reader", "version": "1", "charter_digest": "9a0e…",
 "ending": "ok", "why": "",
 "gate": {"auth": {"verdict": "fail", "authenticated": false, "dmarc": "fail", "spf": "fail",
                   "dkim": "fail", "dkim_domain": "bui1der.example", "read_from": "top"},
          "grade": {"grade": "first-contact", "acts": 0, "first_act_at": null, "age_days": null,
                    "inbound": 1, "authenticated": false, "how": []},
          "flags": [{"what": "sender_lookalike", "detail": "bui1der.example~builder.example"}],
          "newsletter": {"gated": false, "by": []}},
 "candidates": [{"ref": "c1", "case": "case-5b0e…", "score": 121, "reasons": ["key", "name", "window", "recent"]}],
 "verdict": {"disposition": "hold", "wanted": "pay", "deadline": "none", "case": "c1",
             "sender_case": "mismatch", "suspicion": "suspicious",
             "payment_coordinates": [{"value": "DE89370400440532013000", "cite": "m2", "kind": "iban"}],
             "citations": ["m2", "c1"], "meaning": "…", "kind": "bank account change request"},
 "case_choice": "case-5b0e…",
 "case_flags": {"coordinates_changed": ["case-5b0e…"], "sender_not_admitted": ["case-5b0e…"]},
 "coordinates": {"reader": ["DE89370400440532013000"], "code": ["DE89370400440532013000"]},
 "attachments": {"count": 0, "names": [], "read": false},
 "asks": [], "calls": [{"status": "ok", "attempts": 1, "ms": 2100,
                        "input": {"name": "bundle", "trust": "untrusted", "chars": 4210, "digest": "c7d2…"},
                        "usage": {"input": 2900, "output": 180}}],
 "observation": {"keys": ["2026/41"], "cases": ["case-5b0e…"], "created": "", "admitted": []},
 "recorded_at": 1780172800.0}
```

| field | why |
|---|---|
| `mail` | The content digest (`mailindex.digest_for`): Message-ID, else content. Never a provider id — the Tuta gateway renumbers them. |
| `provider_id` | To fetch the mail again. Not a key. |
| `at`, `at_source` | The provider's receipt time when there is one (`provider`), else the sender-written Date header (`date_header`) — always the latter for Tuta mail (S1.5). |
| `model`, `charter`, `version`, `charter_digest` | Which Reader, examined against which text (§0 corollary 1): a reader never needs today's charter to know what read this mail. |
| `ending` | `ok` \| `invalid` (answered twice, neither validated) \| `unavailable` \| `unadmitted` \| `gated` (list headers; no call) \| `error` (the assessment raised; `why` names the exception, and this record carries only the identity fields beside it). Only `ok` carries a `verdict`. `ok`, `invalid` and `gated` are final; the rest are read again on the next pass. |
| `gate` | The deterministic Gate's facts as of the mail — authentication from the top-most Gmail header (S1.5 adds `auth.gateway`, the gateway the parsing adapter DECLARED, and, for a gateway with no readable result, `auth.verdict` = `not_readable_via_gateway` with the reason in `auth.why`; since #461 `tuta` reads the bridge's own first-line header: `auth.read_from` = `bridge-header` and `auth.verdict` = `authenticated` when it authenticates, else `auth.verdict` = Tuta's status word or `unknown` with what was observed in `auth.why`; fields added, `v` kept), the owner-acts-only grade (`inbound` is recorded and read by nothing; since 2026-11-03 `withheld` lists the act kinds his mail aimed at a SIBLING address would have earned — his reply to the sender's mail sent to another address at its domain (round-8 B1; `replied` is no longer an act kind, a reply addressed to the sender is a `wrote`) — recorded, never counted; field added, `v` kept; `observation.admitted` entries are `case:address` since round 8, `case:domain` before), structural flags, the newsletter gate and which header decided it. Flag `detail` is a code-written host or filename, attacker-chosen — for audit, never for an acting context. |
| `candidates` | The correlator's shortlist with the bundle ref each was shown as, score and reasons. |
| `verdict` | The validated, capped Reader answer (`mailreader.Verdict`). `meaning` and `kind` are de-linked and de-voiced; every closed axis may be `cannot_tell`. |
| `owner_wrote_days` | S1.6, additive, `v` kept. Days from his latest message in this conversation at or before the mail to the mail, or `null` for never — code's past-facing fact, counted over the whole conversation (`mailreader.owner_wrote_days`). Absent on records written before it and on `error` records: absent is "not recorded", never "never". |
| `clamped` | S1.6, additive, `v` kept. Code's live-conversation override, `{from, to, owner_wrote_days, limit}`, or `null`: a filing disposition (`archive`, `expire_after_grace`) on a conversation he wrote in within `limit` days is `surface`. Written BESIDE `verdict`, which is never rewritten; `mailverdicts.effective_disposition` is the one reader of what the pipeline would do. |
| `keeper_clamped` | 2026-10-27, additive, `v` kept. Code's keeper-document override, `{from, to, signals, cases}`, or `null`: a filing disposition on a mail carrying a case key or a document attachment from an authenticated, non-gated sender, or placed on a case by the Reader (`signals`: `case_key`, `document_attachment`, `reader_case`), is `surface` until every case in `cases` closes (`mailreader.keeper_clamp`, `keeper_released`). Never on a newsletter-gated mail. Written BESIDE `verdict`, never rewriting it; absent on records written before it, which read as no clamp. |
| `late_read` | 2026-11-02, additive, `v` kept. Present only on a reading the watcher made LATE because an open your-turn follow-up rested on this answer and it had no reading (`mailwatch.settle`, `mailitems.gaps`); its value is code's sentence saying so. The report names a row such a reading closed (`mailitems.Derived.closed_by_late_reading`). |
| `supersedes` | 2026-11-02, additive, `v` kept. Present only on a reading made AGAIN because the one before it was made without the mail's body while the evidence store now yields it (`mailwatch.reread_blind`): `{at, record, why}` — the superseded record whole, never deleted. Readers count its `recorded_at` as the first-read time. |
| `case_choice` | The chosen ref resolved to a case id, or the word (`new`, `no_case`, `cannot_tell`). |
| `case_flags` | CODE's comparisons, not the Reader's: an account the linked case never had, a sender outside the case's admitted senders. |
| `coordinates` | Accounts the Reader extracted (each verified present in its cited message) and those code's checksum regex found, separately. |
| `attachments` | Count and names, and `read: false` — declared, because the Reader is toolless and is shown names only. |
| `asks`, `calls` | Each closed ask honoured, and each role call's status, attempts, timing, usage and input digest — the bundle's BYTES are in the evidence store (R7). |
| `observation` | What folding this mail into the case store did: keys found, cases touched, a case it opened, admissions it caused. |

**What it does NOT establish:** that the verdict is right — the backtest compares verdicts with what he did, in raw counts; or that anything happened to the mail — in S1 nothing does.

---

## 4 · Evidence, not conclusions

Every `evidence` object in this document follows one rule:

> **Record the inputs the verdict was a function of, not a rendering of the verdict.**

`"evidence": {"reason": "the task was not about hotels"}` is worthless — it is the conclusion restated. `{"mode": "semantic", "sim": 0.212, "floor": 0.35, "rail": 0}` can be re-examined after the floor moves, aggregated across a corpus, and used to notice that the floor sits below the noise floor. That distinction is the whole content of #183's 481-call bill.

Shapes by tier:

**Tier 0 — structural.** The concrete facts tested and their values.
```json
{"field": "origin", "value": "email", "required": "!= user"}
{"on": "task", "pattern": "…", "matched": true, "span": [0, 43]}
{"hosts": ["news.example.com"], "known": 4, "known_source": "owner_text|approved"}
{"recipients": ["pawel@wenda.eu"], "parse": "clean", "all_owner": true}
```

**Tier 1 — scored.** Always `mode`, the score, and **the floor in force**. Deliberately the same vocabulary as the `knowledge` step's items (`sim`, `rail`, `score`, `mode`) so one reader handles both.
```json
{"mode": "semantic", "sim": 0.612, "floor": 0.55, "rail": 0, "against": "always-use-python-uv"}
```

**Tier 2 — judged.** The **declared** evidence the harness gathered, the judge's identity, and its closed-vocabulary answer.
```json
{"judge": "qwen3:8b", "isolated": true,
 "declared": {"deliverable_chars": 4600, "sources": ["news.example.com", "…"],
              "routed_tool": "youtube_analyze", "routed_tool_status": "incomplete"},
 "answer": "fail", "vocab": ["pass", "fail", "unclear"], "ms": 890}
```

Three constraints on Tier 2 records, all from #190/#191 and none negotiable:

1. **`declared` is what the harness gathered.** Never the acting model's summary of its own work. A judge record that quotes the actor's justification has recorded the thing the isolation invariant exists to exclude.
2. **`isolated`** asserts the judge ran in a fresh context. It is a claim the code makes about itself, and it is the one property that makes a judged verdict trustworthy at all — so it is recorded, and a future refactor that quietly passes the actor's transcript is then visible in the log rather than only in a diff.
3. **`answer` must be in `vocab`.** Recording the vocabulary alongside the answer makes an out-of-vocabulary reply (a parse failure) a legible event rather than a silently coerced one — the discipline `curate.parse_verdict` already applies.

**Never recorded as evidence:** the acting model's prose rationale for its own action. It may appear in `gate.message` (that is aish's text, shown *to* the model) and in the escalation card's re-proposal rationale, both clearly labelled — never in an `evidence` object.

---

## 5 · Abstentions are decisions

The primary #197 question is *"why didn't this fire?"*. Restated as a contract:

> **Any mechanism that evaluates a condition must leave a record that it evaluated, including when the answer was no.**

Concretely, and each of these is a live gap today:

| what abstained | must record | today |
|---|---|---|
| a rule that did not bind | one `rule_eval.evaluated[]` row, verdict `abstain`, with the evidence and the floor | does not exist |
| preflight selecting nothing | a `knowledge` step with `items: []` | **suppressed entirely** — but `context.preload.count` now proves the empty case (§3.10) |
| preflight scoring an entry below the floor | a `considered[]` row with `why` | **built for the band under the floor** — `context.preload.near_misses` (§3.10, #435); further below is still not recorded, and stated as the `band` on the record |
| the knowledge index composing nothing, or capping entries out | `context` with `index.items: []` and `index.omitted` | **built** — §3.10 / #208 (2026-08-02) |
| an armed gate that allowed the call | `gate` with `verdict:"allowed"` | only auto-approval, as the bare string `"auto"` |
| a disarmed gate | *nothing* — provided the disarming fact is a session-level record | see §3.3 |
| a tool contract with no declared required fields | `required.declared: []` on the `tool` step | **built** — `returns: text` (2026-08-02) |
| a rule whose trigger could not be evaluated | verdict `unevaluable` + `fail` direction | does not exist |

The asymmetry is deliberate: abstentions are capped and truncatable (§8), binds and refusals never are. Losing the tail of a scored abstention list costs precision in a ledger; losing a bind loses the answer.

---

## 6 · Conformance inventory — the gates that already exist

#191's audit lists ~12 de-facto rules already enforcing policy in Python, plus #196's new origin gate. #197 **will be asked about these**, because they are the gates that fire today. Each row: what it does, what it logs now, and what it must log to be answerable.

Verdict column: **✓** answerable today · **~** partly · **✕** invisible.

### 6.1 · Stop gate (#81) — `_stop_gate` · ✓ *(closed by #323)*

Fires on a denial carrying a comment; refuses every tool call until a text-only turn.

*Was:* for `run_command` only, `_run_meta` put `decision:"blocked"` and a fixed sentence on the `tool` step. For **any other tool**, the refusal text landed in the step's `error` field as prose, or nowhere. The **arming** — which denial, which comment, at which call — was not recorded at all, and neither was the clearing.

*Now:* `agent._record_stop_gate` writes the §3.3 shape at all three moments.

- **Arm**, from inside `_arm_stop_gate`: `gate{gate:"stop_gate", at:"gate", verdict:"refused", tier:0, round:0, evidence:{armed_by_call, armed_by:"denial_comment", comment}}`.
- **Each refusal**, from inside `_stop_gate`: the same shape, with the refused `tool` and `action` at top level, `round` counting the refusals so far, and `evidence.armed_by_call` still pointing at the denial. The arming row is the one whose `call` equals its own `armed_by_call`.
- **Clear**, from the loop branch that lifts the flag: `gate{verdict:"allowed", evidence:{cleared_by:"text_only_turn", armed_by_call}}`.

`armed_by_call` is on the clear row as well as the refusals — the same key already in the vocabulary — so the whole episode joins from either end rather than by scanning backwards for the nearest arm.

`max_rounds` is **0** on every row, and that is a statement rather than a placeholder: the stop gate is UNBOUNDED by design and never lifts by exhausting a counter, only by a text-only turn. Recording it is what makes *"did it lift because he was answered, or because it ran out?"* — the question §6.2 says the skill gate still cannot answer — a lookup here.

Each row is written **by the line that made the decision**, never assembled afterwards. `armed_by:"denial_comment"` is a cause, and the only place it is earned is the `if comment:` branch that sets `_pending_comment_response`; `cleared_by:"text_only_turn"` is earned only in the branch that tested `content and not tool_calls`. A record built anywhere else would be stating a cause nothing checked.

**Carried over (#387).** A continuation of an attempt that died with the gate still armed re-arms it — deny means stop, and a failed model call is not an answer to the denial. The arm row is written by `Agent._adopt_carried`, the line that makes THAT decision, with `evidence.armed_by: "carried_over"` and `from_turn`/`from_call` naming where the gate was first armed (`armed_by_call` is 0: no call in this turn armed it); its refusals and clearing carry the same origin. `"denial_comment"` stays earned only at `_arm_stop_gate`. A reader deciding "was the gate still armed" reads the LAST `stop_gate` row: arming is spelled `refused`, clearing `allowed` — there is no `armed` verdict to look for (`SessionLog.carried_work`).

Not armed, no record. Absence means disarmed, which §3.3 makes readable from session-level state — and a bare denial (no comment) genuinely does not arm the gate, so writing a row for it would invent a stop that never happened.

### 6.2 · Skill-read gate (#40) — `_skill_gate` · ✕

Refuses other tools while a preloaded truncated skill is unread; bounded to `GATE_MAX_REFUSALS` rounds.

*Today:* same shape as the stop gate — `decision:"blocked"` for `run_command`, prose in `error` otherwise. **The counter decay is invisible**, so the log cannot distinguish *the gate lifted because the skill was read* from *the gate lifted because the counter ran out*. Those are opposite outcomes: one is the mechanism working, the other is the model successfully ignoring it.

*Must log:* `gate{gate:"skill_gate", verdict:"refused", round:1, max_rounds:2, evidence:{pending:["x","y"], first:"x"}}` per refusal, and a terminal record with `verdict:"allowed", evidence:{lifted_by:"read"|"rounds_exhausted"}`.

### 6.3 · Egress / provenance gate (#178 P0-2) — `_egress_gate` · ~

*Today:* the approval round-trip writes a `kind:"command"` record with a prose decision string; the tool step carries the refusal text in `error`. The **novel host list**, the size and source of the provenance set, and whether a plain approve cached the host into `_approved_hosts` are all unrecorded.

*Must log:* `gate{gate:"egress", verdict:…, evidence:{hosts:["…"], known:4, known_source:"owner_text", cached_after: true}}`. "Why did this host prompt when that one didn't?" is a routine #197 question and is currently unanswerable without re-deriving `_hosts_in_text` by hand.

### 6.4 · Denylist — `check_denied` · ✓ (formalise only)

*Today:* `kind:"command"` record with `"blocked: <reason>"`, plus `decision:"blocked"` on the tool step. The reason is present, so the question is answerable.

*Must log:* a `gate{gate:"denylist", verdict:"blocked", tier:0, evidence:{pattern:"…"}}` for ledger uniformity. Low priority; correctness is already there.

### 6.5 · Approval + roots (auto-approval) — `is_auto_approvable` · ✕ (highest volume)

*Today:* `record(command, "auto")`. **No reason.** Which prefix matched, whether it came from the persistent allowlist / a session grant / `SAFE_COMMANDS`, whether path operands stayed in roots, which escapes were checked and cleared — none of it. Auto-approval is the single highest-volume decision aish makes and it is the least explained.

*Must log:* `gate{gate:"approval", at:"approval", verdict:"allowed", tier:0, evidence:{prefix:"git status", source:"always"|"session"|"safe_command", roots_ok:true, escapes:[], sensitive:false}}` — and on the prompting path, `verdict:"held"` with the same evidence plus the escapes that forced the prompt.

**And `asked_by` (#295 M3)** — WHICH GATE raised the card: `egress`, `mail-link`, `press`, `batch`, `knowledge`, `rule`, `plugin`, or one the client raised itself (`shell`, `read`, `write`, `import`). §6.10 below already notes that the egress round trip records a prose decision string and little else; this is the smallest part of that gap, and it is the part that was actively producing wrong answers. `approve_tool` is one channel seven gates reach, so `command` and `preview` together could not say who asked, and the gate was being recovered by inference — looking for a `site_grant` record landing after an approval, or reading a control's label. Two attributions in this epic were wrong that way. Named `asked_by` rather than `gate` deliberately: `kind:"gate"` records have their own `gate` field (§3.3) and one word for two things in one log is the confident-false-record class. Omitted when empty on the same terms as `intent`, so an absent value means *this log predates the field* and never *no gate asked*. It does not replace the structured `gate` record §6.10 still wants.

**The `kind:"command"` record also carries `intent` (#252)** — what the model SAID it was doing on the step that proposed the action, the same text the card showed. Omitted when the step said nothing, so a session that predates it replays byte-identically. It is not evidence in §8's sense (it is model prose, not a measurement) and it does not replace the structured `gate` record above; it answers a question nothing else can — *what was claimed at the moment this was allowed?* — which is what makes a stated reason that does not match the action it rode on a queryable artifact rather than a hand reconstruction from raw JSONL. Recorded on EVERY decision including `auto`, because a reason is worth as much on the actions nobody was asked about.

The other approval outcomes are recorded but as **prose decision strings** on a `kind:"command"` record: `"approved+always:git status,ls"`, `"auto (email)"`, `"approved (feedback: …)"`, `"blocked: reason"`. That is greppable, not readable — and `reconstruct_events` never reads `kind:"command"` at all, so it is invisible to every trace consumer. Structured `gate` records should be emitted **alongside**, not instead: the `kind:"command"` audit trail is a separate, older contract and nothing here changes it.

### 6.6 · Loop detector / stall budget / step ceiling · ✕

*Today:* **nothing structured.** The nudge and the stop are `[aish: …]` user-role messages, which `synthetic_kind` classifies as notes and `reconstruct_events` **skips**. So "why did this task stop?" is answerable only by string-matching aish's own prose inside a conversation record — the precise anti-pattern this document forbids.

*Must log:* `gate{gate:"loop"|"stall"|"ceiling", at:"loop", verdict:"advised"|"stopped", evidence:{repeats:5, tool:"read_url", args_sha:"…", stall:8, step:34, ceiling:60}}`. The step budget's progress-gating (#108) is invisible for the same reason: a task that ran to 47 steps and one that stalled at 12 leave logs that differ only in length.

*Beside it (#433):* the repeat nudge is NOT this gate — it counts `(tool, arguments)` without the result, stops nothing, and already leaves its own record, `repeat_nudge` (§3.16).

### 6.7 · Near-duplicate memory gate (#178 P1-8) · ✓ *(closed by #192)*

The one gate that demonstrably **worked** in the #190 sessions — and it was invisible.

*Was:* a prose refusal in the tool result. The similarity score and the floor were not returned, not logged, and therefore never measured; `DEDUP_MIN_SIM = 0.55` is documented in source as "provisional until measured on the live corpus" and nothing measured it. Worse, the refusal string begins `"NOT saved — …"`, so `_emit_tool_step`'s prefix sniff recorded **`ok: true`** — a refusal logged as a success.

*Now:* `_near_duplicate` returns `(entry, score, floor, mode)` and `save_memory` takes an `on_admission` callback — a callback rather than a changed return type deliberately, since the string return is what `cli.py`, `curate.py` and every test read. `Agent._record_admission` emits the §3.7 `admission` record with Tier-1 evidence (`mode`/`sim`/`floor`/`against`) on BOTH verdicts, and the refusal now carries `decision: "rejected"`, so it is red. `DEDUP_MIN_SIM` becomes measurable from the logs on the next corpus pass.

### 6.8 · Preflight injection (#183) · ~

Covered in §3.8. Records the winners with good diagnostics, and suppresses itself entirely when nothing is injected. Since #435 the losers within a band under their floor are recorded on `context.preload.near_misses` (§3.10), each with the floor that turned it away; the losers that cleared a floor (outranked, over budget) and the record-level `floors` are still not.

### 6.9 · `cd`-not-sticky · ✓

*Today:* `_run_meta` with `decision:"rejected"` and the guidance text as `output`. Answerable.

*Must log:* a `gate{gate:"cd_not_sticky", verdict:"refused"}` for ledger uniformity. Note it as the model of a well-behaved refusal: the decision, the reason and the instruction are all in the record.

### 6.10 · `prefer_over` drift nudge (#140) · ✕

*Today:* **entirely invisible.** The nudge is appended to the result string *after* `_run_meta["output"]` has already been captured, so it is not even in the logged output. There is no way to ask whether the nudge has ever changed behaviour — which is the only question #140 has.

*Must log:* `gate{gate:"prefer_over", at:"post", verdict:"advised", tool:"run_command", evidence:{prefix:"gh issue create", suggests:"gh_issue_create"}}`, and the ledger then counts raw-command uses of a covered prefix over time. A nudge whose count never falls is a nudge that does not work.

### 6.11 · Recipient-scoped autonomy · ~

*Today:* `record(f"tool {name}({shown})", "auto (owner-only recipients)")` — a prose string whose args repr happens to contain the recipients. It names the POLICY since #377 made the licence origin-independent (`auto ({origin})` would have read `auto (user)`, asserting a human decided), but that is still prose: the parse verdict itself (clean vs residue, the property `test_adversarial_recipients_never_pass_as_owner` pins) is not recorded. **The gap widened with #377** — this licence now covers attended sessions too, so it is the reading that answers "was this send ever seen by anyone".

*Must log:* `gate{gate:"recipient_scope", at:"approval", verdict:"allowed", tier:0, evidence:{recipients:[…], parse:"clean", all_owner:true, checked:"to,cc,bcc"}}`. Autonomy grants are Tier 0 forever (#190 decision 7); a licensing grant that leaves no structured evidence cannot be audited, and this is the one gate where a silent regression is a security regression.

### 6.12 · Draft-and-hold safe list · ~

Same record and same gap as 6.11; `evidence:{safe_list:"TRIGGERED_SAFE_TOOLS", hit:"gmail_label", origin:"email"}`. Since #377 this is the origin-scoped half ALONE — `gmail_send` moved to 6.11's consequence-scoped licence and is no longer on this list — and the record reads `auto (unattended: {origin})`.

### 6.13 · Plugin-tool verdicts (#141) — the green-lie corollary · ✓ *(closed by #192)*

`_dispatch_plugin_tool` set **no** `_run_meta`, so a denied, held or blocked plugin call was logged by prefix sniff alone. Measured against the actual strings:

| result constant | first token | logged `ok` |
|---|---|---|
| `DENIED_RESULT` | `USER DENIED` | **true** |
| `TOOL_HELD_FOR_ADJUSTMENT` | `NOT RUN` | **true** |
| `BLOCKED_RESULT` | `BLOCKED` | **true** |
| `EGRESS_DENIED` | `USER DENIED` | **true** |
| `READ_DENIED` | `USER DENIED` | **true** |

Five refusal paths logged green. The write path logs `decision:"held", ok:false` correctly, so the two halves of the same #81 semantics disagreed in the log. §3.4's `status` + `decision` fix all five at once, because they are computed by the runtime rather than sniffed.

**Wider than this table, as built.** `run_command`'s own refusals have the same defect by a different route: it sets `decision` in `_run_meta` but never `ok`, so the sniff decided there too — and `DENIED_RESULT`, `HELD_FOR_ADJUSTMENT` and `BLOCKED_RESULT` are shared with the shell path. A denied shell command therefore also logged `ok: true`. #192 fixes all ten sites with one rule in `_emit_tool_step` (see §3.4's `decision` row) rather than ten edits that the eleventh refusal site would not inherit.

**Two survivors, closed 2026-10-05.** The one rule keys on `decision`, so a refusal that returned a BARE string — no envelope, no `_run_meta` — still fell through to the sniff: the speak-first gate (`must_first: answer`, `rules.SPEAK_FIRST_REFUSAL`) and a denied `create_rule` / `create_tool` write (`WRITE_DENIED`). Each logged a refused call `ok: true` with no text, found by the harness-row inventory. Both now return `_gate_outcome`. `TestAnswerFirstGate.test_the_refused_call_is_logged_red_not_green`, `test_a_denied_rule_is_not_written`, `test_create_tool_denied_writes_nothing`.

### 6.14 · Origin gate on `remember` / `forget_memory` (#196) · new

Not yet built. It must ship **with** its records from day one — it is the first gate to be built after this contract and is therefore the conformance test for it:

`gate{gate:"origin.forget", at:"gate", verdict:"refused", tier:0, evidence:{origin:"schedule", tool:"forget_memory"}}`
`gate{gate:"origin.remember", at:"approval", verdict:"held", tier:0, evidence:{origin:"email", name:"…"}}`

---

### 6.15 · Image check at delivery (#430) — `_check_images` · ✓ *(new)*

Checks the pictures in a finished answer before the owner reads it; see `docs/media-and-images.md`. Writes `gate{gate:"image.verify", at:"verify", tier:0, round, max_rounds: IMAGE_MAX_ASKS, evidence:{pictures:[{target, reason, displays}], removed?}}` with verdict `refused` (the answer was sent back), `advised` (pictures removed on the delivering pass, the model told on its next turn, or — on claude-max — the owner told on the answer) or `allowed` (checked; everything displays). Armed when the answer carries a picture, or when narration already shown this turn did and the answer is being asked about. Not armed, no record.

### 6.16 · Hold check at delivery (2026-10-17) — `_check_holds` · ✓ *(new)*

Checks a text-only answer while an action the owner approved WITH a comment is still held — never run, and no later call to its tool this turn (`_open_holds`); see `docs/agent-core.md`, *The hold check*. Writes ONE record per open held call: `gate{gate:"hold.verify", at:"verify", call:0, tool:"", action:{}, tier:0, round, max_rounds: HOLD_MAX_ASKS, evidence:{held_call, tool}}` with verdict `refused` (the answer was sent back about this call; `message` carries the ask) or `advised` (the answer shipped carrying the line that this hold went unanswered — past its one ask, under the stop gate, after a silent reply, or on claude-max). `round` is the asks spent on THAT call (0 or 1), so it reads against `max_rounds` as every bounded gate's does. An asking pass records only the calls it asked about. `evidence.held_call` joins to the held `tool` step's `call`. Armed only while such a hold is open at an answer; a hold that was stood in for, a rule's unattended hold (no comment), and `_finish_stopped`'s wrap-up write nothing. Not armed, no record.

### 6.17 · Speak-first rescue at delivery (2026-11-08) — `_check_speak_first` · ✓ *(new)*

Checks a text-only answer while a call the speak-first gate refused (`must_first: answer`) was never proposed again — the model complied with the refusal's words ("say something") and abandoned the work, which a text-only reply then ends the task over (observed: qwen3:8b answered the refusal with a hallucination plus "I will now fetch", session-20261108-143917). Writes `gate{gate:"speak_first.verify", at:"verify", call:0, tool:"", action:{}, tier:0, round, max_rounds: SPEAK_FIRST_MAX_ASKS, evidence:{abandoned:[...]}}` with verdict `refused` (the answer was sent back; `message` carries the ask naming the refused calls; asked only when the model HAS said something, since that fact is the ask's own sentence, and once per task) or `advised` (the answer shipped carrying the line that the refused calls never ran — past the one ask, with nothing yet said, under a denial's stop gate which outranks the rescue, or on claude-max, where `verify_final` runs the may-not-ask pair exactly as it does for holds). An asking pass records only the ask; a draft another check sends back in the same pass records nothing here, and `_finish_stopped`'s wrap-up writes nothing. `evidence.abandoned` lists the refused calls as `- tool(args)` summaries. The working set drops a tool's entries the moment a call to that SAME tool passes the speak-first gate itself (the model has spoken, or the gate's rounds are exhausted and the call proceeds in silence); a call to a different tool stands nothing down, a guidance read (exempt, not a re-proposal) nothing at all, and a call another gate later refuses has still passed this one. While the set is non-empty, each subsequent model call on the native loop starts with the answer buffer armed (`_arm_hold_buffer`), so the abandoning answer is genuinely withheld and reworked unseen, as a hold's is; the SDK path has no buffer, which is what scopes it to the advised note above. Known gap, pre-existing: on the SDK path `_said_something` is never set, so the gate there refuses its rounds even after streamed text; the rescue on that path is the advised note only. Armed only while refused calls are outstanding at a text-only answer; not armed, no record.

### 6.18 · Verifier at delivery — `_check_evidence` · ✓ *(new)*

Checks a held, tool-using answer in the owner's own chat against the record of what the
chat read and did, through the `verifier` role; see `docs/verifier.md`. Runs only when
the image, hold and speak-first checks have nothing to ask, and before the rules'
delivering pass. Writes `gate{gate:"evidence.verify", at:"verify", call:0, tool:"",
action:{}, tier:0, round: 0|1, max_rounds: 1, evidence:{status, verdict?, kept:{kind:n},
dropped:{reason:n}, cut, kept_rules?:{name:n}}}` with verdict `refused` (sent back; `message` carries the ask),
`allowed` (the check sent nothing back: nothing kept, or no usable answer —
`evidence.status` says `ok`, `unavailable`, `invalid`, `unadmitted`, `timed_out`,
`cancelled` or `error`; the draft may still be superseded by his messages or sent back
by a rule on the same pass, so `allowed` is not "delivered"), or
`advised` (the model replied to the ask with no text, and the sent-back draft shipped
carrying aish's line naming the flagged claims). The check's `role` record (§D7) also
carries `draft: {chars, digest}` — the second input's bytes in the evidence store, R7 —
and `requirements: {chars, digest, rules: [names], left_out?: [names]}` — the third
input's bytes (the owner's rules handed to the judge, or the literal `none.`); each
finding in its `output` may carry `rule`, and its `flags` gain a `rule` bucket when one
does. `rule` on this gate is always `null`: a judged rule's finding writes NO gate row of
its own, because `curate.scan_rules` reads every gate row carrying a `rule` as that rule
refusing a call (docs/rules-engine.md, `judged: true`).
Armed only when the check ran; every
task end's `evidence_check` (§3.29) says why it did not.

## 7 · Ledger counters

#197's real ask is *evidence of improvement over time*, and #190 decision 8 makes counters the admission price for any non-structural verdict. These are computed by a `scan_*` pass over the logs in the shape `curate.scan_ledger` already uses — pure code, zero model calls, reading only the records above.

**Per rule, per window:**

| counter | source | why |
|---|---|---|
| `evaluated`, `bound`, `abstained`, `unevaluable` | `rule_eval.evaluated[].verdict` | A rule that never binds is dead weight; one that is unevaluable half the time has a broken trigger. |
| `sim_at_bind[]`, `sim_at_abstain[]` | `evidence.sim` on both verdicts | **Both distributions.** #183's lesson exactly: you cannot tell a threshold sits below the corpus noise floor from the binds alone — the separation between the two distributions is the signal. Recording only binds re-runs the 481-call audit. |
| `refusals`, `rounds[]`, `complied_after_refusal` | `gate.round`, next `tool` step | Does refusing actually change behaviour? |
| `escalations`, `owner_overrides` | `gate.escalated`, the approval answer | A rule the owner overrides every time it fires is **wrong** (#191's lifecycle signal). |
| `verify_pass`, `verify_fail`, `verify_unverified` | `gate{at:"verify"}` | `unverified` (judge unavailable) must be counted separately — a rule whose verification silently degrades to disclosure looks compliant. **Built (#191):** `verdict:"allowed"` with `evidence.checked` is the pass, `"refused"` is a check that failed and was asked about, `"advised"` is one that failed and shipped a note. A pass row is emitted only for bindings that actually decide something at turn end, so `checked: true` never claims a check that did not run. |
| `judge_calls`, `judge_ms_p50/p95` | `ms` on Tier-2 rows | #191's cost law, measured. |

**Per gate id** (the §6 vocabulary): `armed`, `fired`, `allowed`, `refused`, `held`, `blocked`, `advised`. This is what turns "which of the twelve gates is doing the work?" into a table.

**Per tool:** `calls`, `status{ok,incomplete,failed}`, `decision{approved,denied,held,blocked,auto}`, `truncated`, `continuation_offered`, `continuation_used`, `checks{pass,fail}`, `check_to_failure_gap` (birth pass → first runtime failure — the 11:17/11:22 signal, which is #190's accepted residual risk made measurable).

**Per incident class:** `first_seen`, `occurrences`, `repairs[{destination, at}]`, `recurrence_after_repair`. The last one is the metric the epic is judged by: *a class that keeps recurring after a repair means the repair was aimed at the wrong layer.* It is computable only if incidents carry a closed-vocabulary class and repairs carry a timestamped destination — §3.9.

**Counters are the admission gate, not a follow-up.** A rule with a Tier ≥1 verdict whose sim distributions are not being counted does not ship. That is #190 decision 8, restated where an implementer will read it.

---

## 8 · Compatibility constraints — non-negotiable

1. **Additive only.** Every record here is a new `kind` inside the existing `kind:"trace"` envelope, or a new key on an existing step. No existing field changes meaning; no existing field is removed. `tool.ok` in particular is **kept**, defined as `status == "ok"`, so the frontend needs no change.
2. **`reconstruct_events` must be byte-identical for pre-contract logs.** Pinned by a test that replays a fixture log captured before the change. New kinds are inert on old logs; `has_trace` must still be set by the `kind == "trace"` arm *before* the renderless skip, so a log containing only governance records reconstructs rather than falling back to a flat history blob (the existing `render_error` arm already has this ordering — preserve it).
3. **Renderless kinds say so explicitly**, in `RENDERLESS_STEPS` (§1.3), and are emitted only through `_emit_record` (§1.2) — or, for a record the SURFACE writes (`render_error`, `learning` §3.19), straight through `logref.step` — so they never reach `on_step`. Both halves are required: skipping on replay without suppressing live emission produces a hot/cold divergence, and `traceStep` opens a trace card before dispatching on kind, so an unhandled kind is a visible defect rather than a no-op.
4. **All writes go through `step_log` / `logref.step`**, which holds `SessionLog._write_lock` inside `_record`. Both the worker thread and the loop thread write; an unserialised append on the buffered handle is a torn JSONL line every reader silently skips. No new code path may open the log itself.
5. **Caps.** Every free-text field is capped at write time; the caps are named constants, not literals, so they can be tuned and so a truncated record says which cap cut it. Proposed: `GATE_MESSAGE_CHARS` 400 · `ACTION_ARGS_CHARS` 400 · `EVIDENCE_CHARS` 600 · `RULE_EVAL_MAX` 24 rows · `KNOWLEDGE_CONSIDERED_MAX` 8 rows (as built for the below-floor slice: `PRELOAD_NEAR_MISS_MAX` 5, nearest the floor first — "best-score-first" read as best margin under the row's own floor, since the rows carry two different floors) · `INCIDENT_REFS_MAX` 20. Truncation of a *list* sets `truncated: <n>`; truncation of a *string* uses the existing `…` convention. **Binds and refusals are never dropped by a cap** — only abstentions and `considered` rows are, ordered best-score-first.
6. **No secrets, no fetched content.** `evidence` records hosts, names, scores, field names and enum values. It never records a secret value, an email body, or fetched page text. Recipients are already present in the existing `kind:"command"` audit line, so recording them structurally adds no exposure. Owner hosts are already in the log.

   **The clause is about the LOG, and `sent` (§3.12) preserves it by construction.** The request a model call sent holds fetched pages, file contents and mail bodies — everything the model was handed — and none of it enters the log: the record carries digests, sizes and roles, and the bytes live in the per-chat store `<state_dir>/turns/<chat>/`, outside the file, outside the offline mirror (renderless kinds never reach `offline_events`), and reachable only by a signed `/evidence` request that is downloaded rather than rendered. A grep of a session log for a page's text still returns nothing.

   **`tool.console` and `tool.signin.console` are the stated exception, and the clause is narrowed rather than broken** (#320's follow-up). They are page-authored text in the log, on purpose: the whole failure they exist for is a diagnosis that could not be made because the page's own account of what went wrong was never written down. The exception is bounded on every axis the clause cares about — errors, warnings and uncaught exceptions only (never `console.log`), capped in count and in length with the remainder stated, present only where the page actually said something, and scrubbed for stored secrets on the way in. It is not a licence for page TEXT: nothing else about the document enters the log, and `evidence` is untouched. Every reader labels these lines as the page's words, because a log a person reads and can paste to a model is the last place outside content may pass for aish's own.
7. **Offline mirror.** `offline_events` wraps `reconstruct_events` and caps bulk output; renderless kinds are skipped upstream of it, so it needs no change and the mirror ships no governance evidence to the browser. (A future "explain this turn" UI would need a deliberate new endpoint — out of scope here, and noted so nobody assumes the data is already client-side.)
8. **`curate.scan_ledger` keeps working.** It reads `knowledge` steps' `items[]` and `tool` steps' `name`/`summary`. Neither changes shape. `_windows`' positional pairing keeps working, and once `turn` exists it should migrate to it — but the migration is not a precondition for this contract.

---

## 9 · Design forks for human decision

**Forks 3 and 6 were DECIDED by the owner on 2026-07-31 and are no longer open** — see the resolutions inline below. The remaining forks stand at their recommendations unless a phase finds cause to revisit.

Collected. Each is a genuine judgement call, not an oversight.

**Fork 1 — how far to stamp `turn`** (§2). Recommendation: new kinds plus `tool_start` / `tool` / `knowledge`; leave `thinking` alone.

**Fork 2 — recording whether a redirect was followed** (§3.7). Recommendation: leave it to ledger correlation rather than have the harness guess causality.

**Fork 3 — should a rule refusal render in the UI? — DECIDED: renderless in v1.** A `gate{verdict:"refused"}` is arguably something the owner should *see* — aish refusing itself is exactly the visible behaviour #191 promises. But rendering it means a renderer, a trace row, hot/cold parity work, and a decision about what a refused-then-complied turn looks like. **Recommendation: renderless in v1**, with a follow-up to render `refused` / `held` rows once #191's behaviour is settled. The model-facing refusal already surfaces indirectly in the answer, and #191's acceptance criteria are about model behaviour, not UI. Flagged because it is the one place this document's "renderless" default might be wrong. **Owner decision (2026-07-31): renderless for v1, as recommended.** Revisit once #191's behaviour is settled — a refusal the owner never sees is acceptable while the model-facing half is being proven, not permanently.

**Fork 4 — one `gate` kind or several?** The alternative is `rule_gate`, `approval_gate`, `stop_gate`… as distinct kinds. **Recommendation: one kind, discriminated by the `gate` field.** One reader, one ledger key, one renderless entry; a new gate is a new enum value, not a new record type nobody's reader knows about. The cost is that the `evidence` object is polymorphic — which it would be either way.

**Fork 5 — `gate{verdict:"allowed"}` volume.** §3.3's armed-only rule keeps volume proportional to governance activity, but auto-approval is exempted (it always logs) and auto-approval is the highest-volume decision aish makes. On a busy session that is a `gate` record per command. **Recommendation: log it anyway** — it is the single biggest current blind spot (§6.5) and JSONL lines are cheap next to command output already in the log. If it proves noisy, the honest fix is sampling with a recorded sample rate, never silent suppression.

**Fork 6 — where `incident` records live. — DECIDED: session log.** Written into the session where the owner complained (proposed), or into a separate incident log? A separate store makes the ledger's recurrence query trivial and makes incidents survive session deletion; the session log keeps everything in one append-only place with one lock and one reader. **Recommendation: session log**, with the ledger scan building the index — consistent with every other decision in aish's logging. Flagged because the recurrence metric is #197's headline deliverable and a scan over hundreds of session files is the slower path. **Owner decision (2026-07-31): session log, as recommended.** One append-only place, one lock, one reader; the ledger scan builds the index. If recurrence queries prove too slow, add an index — do not move the source of truth.

**Fork 7 — `isolated: true` is a self-report.** §4 records that a judge ran in a fresh context, but the record is written by the same code that would be wrong if it didn't. It catches a *refactor* that breaks isolation (the record and the code diverge visibly), not a *lie*. There is no cheap way to make it stronger. Noted so nobody mistakes it for a proof.

**Fork 8 — `rule_eval` cost on an empty corpus.** Until rules exist, this record is `{"corpus":{"total":0,…},"evaluated":[]}` on every turn. That is one line per turn saying "no rules". It is also precisely #197's *"No rule was evaluated for this turn"* answer, made explicit instead of inferred — corollary 2. **Recommendation: emit it.** Flagged because it looks like noise and is not.

---

## 10 · Acceptance for phase 1 and after

This document is the gate. A phase conforms when:

- Every decision it adds emits a record from §3, through `_emit_record` or `logref.step`.
- Every abstention it can make is recorded per §5.
- Every scored or judged verdict records its inputs **and its floor** per §4, and its ledger counters per §7 exist before the verdict ships.
- Its records are in `RENDERLESS_STEPS`, and the pre-contract replay test still passes byte-identically.
- Its entry in §6 moves to ✓.

And the whole contract is validated the day #197 is built, by one test: point it at `session-20260730-112152-153277.jsonl` — the Session B log — and ask why the answer came from news sites. Under this contract the answer is a lookup: `tool` step with `status:"incomplete"`, `required.empty:["transcript"]`; a `gate` record showing the substitution was ungated because no rule bound; a `rule_eval` row (had rules existed) explaining why. Today it is a grep through aish's own source that returns the wrong truncator.
