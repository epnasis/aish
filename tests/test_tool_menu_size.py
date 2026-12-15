"""Keep the native tool menu the imperative floor, not an essay collection.

The menu rides on EVERY model call (byte-frozen call to call — #404's prefix
stability), so on a local model it is paid in attention far more than in
tokens: measured 2026-09-23 (request digest 712c7b86efe5…), the full menu was
80k chars — 20k tokens, 57% of a 35k-token request whose user message was 52
chars, with the native half at 39.7k chars. The cut to ~31.6k kept every
MUST/NEVER and one example per tool and moved the narrative WHY to the system
prompt and docs/ (the doctrine comment above TOOL_SCHEMAS in aish/tools.py).
These budgets are what stops the essays growing back one helpful sentence at a
time; `aish tooluse` is where a cut that breaks CALLING — failures, gate
refusals, calls to tools not on the menu — would show up. Whether the RIGHT
tool was chosen is in no record, and neither these budgets nor that report
claim it.
"""

from __future__ import annotations

import json

from aish import tools

# The whole native menu, in compact JSON. NOT the same unit as the sizes
# `aish tooluse` reads back: the brief records the menu with spaced separators
# and with plugin tools included (`Agent._record_brief`), so its numbers run a
# couple of percent higher plus the plugins. This fence bounds growth; it does
# not predict that report's figure.
#
# Raised 34,000 -> 34,400 on 2026-10-06 (H3, epic #444), and the trade is
# stated so it is never mistaken for drift: the from-scratch core moved the
# browse consent and mechanics clauses and the knowledge-findability clause
# out of the system prompt and onto the tools they govern, +808 chars here
# (33,516 -> 34,324), while the system prompt fell 45,351 -> 4,893 chars on the
# web and 42,350 -> 5,001 in the terminal (gemini identity in place) — about
# -40k for +0.8k, both paid on every call.
#
# Raised 34,400 -> 35,600 on 2026-10-15 (epic #142 W2, S1) for ONE new tool,
# schedule_task (+1,185 chars: 34,395 -> 35,580). It is a new capability rather
# than an essay — the description is 365 chars, its MUST and one example — and
# the alternative, making the model say "come back after 10pm", is the failure
# the slice exists to remove. Under the per-task menu (#444 H1) it is sent only
# to tasks that select it; the full-menu path pays it on every call.
#
# Raised 35,600 -> 35,800 on 2026-10-16 (epic #142 W2, S3) for schedule_task's
# `kind` and `notify` arguments (+179 chars: 35,600 -> 35,779) — two enums and a
# 46-char description, no essay. The monitor protocol itself rides the run's
# prompt, which only a monitor run pays for, never this menu.
#
# Raised 35,800 -> 36,000 on 2026-10-20 (epic #142 W2, S5, #456) for
# schedule_task's `until` argument (+163 chars: 35,794 -> 35,957) — one string
# and its MUST. The alternative is the defect the slice removes: with no field
# to put an end in, the model wrote "expires after Nov 14" into the card's prose
# and the prompt, where nothing enforces it.
#
# Raised 36,000 -> 36,200 on 2026-10-20 (epic #142 W2, S6, #457) for
# schedule_task's `from` argument (+166 chars: 35,957 -> 36,123) — until's
# mirror, one string and its MUST. Without it a named start ("od 7 listopada")
# had nowhere to go but the prompt's prose, the same defect at the other edge.
#
# Raised 36,200 -> 36,900 on 2026-10-24 (#459) for managing an existing
# automation (+720 chars: 36,123 -> 36,843): ONE new read tool, `automations`
# (its description says to read it rather than search the disk), and
# schedule_task's `clear`, `enabled` and `delete` (two booleans and an enum
# list). The alternative is the session that filed it: with no way to read
# one, the model grepped ~/.config and ~/.local for 120 s and re-sent the
# whole task to change one field.
#
# Raised 36,900 -> 37,500 on 2026-10-25 for ONE new tool, make_report (+499
# chars: 36,872 -> 37,371). A new capability rather than an essay: the session
# that asked for a PDF report spent five approval cards and fifteen minutes
# hand-building one with a script, and never delivered it.
#
# Raised 37,500 -> 37,800 on 2026-10-26 for ONE new tool, processes (+389
# chars: 37,341 -> 37,730, measured). Epic #462 S1 runs every cardless command in a
# sandbox, and the kernel refuses `ps` (setuid) inside any sandbox; without
# aish's own read-only check, "is X running" becomes an approval card.
# Raised 37,800 -> 38,900 on 2026-10-31 for ONE new tool, cases (+1,115 chars;
# epic #142 W5): the owner's mail cases read and changed from the report chat,
# where the model otherwise searched mail and shell-probed the state dir.
# Raised 38,900 -> 40,200 on 2026-10-31 for ONE new tool, inbox_preferences
# (+1,259 chars; epic #142 W5): in session-20261031-191100-732487 the report
# chat promised to ignore a sender and had no way to make that true.
# Raised 40,200 -> 41,100 on 2026-11-02 for ONE new tool, inbox_items (+812
# chars measured, 40,200 budget -> 41,012; epic #142 W5 settlement design):
# in session-20261101-073003-003960 the owner said a follow-up was done and the
# only verb was a per-sender preference, which he refused as a local patch.
# Raised 41,100 -> 41,300 on 2026-11-02 for inbox_items vouch / revoke (+245 chars
# measured, 41,012 -> 41,257): the settler vouch is how a courier the owner never
# writes to may settle an item (F4) without loosening the tier history rule.
# Raised 41,300 -> 41,350 on 2026-11-03 for the cases tool's trust verb (round-8
# B3; measured 41,330 after trimming its example and leaving its field without
# a description): admission became exact, and his trust of a second address at
# a company is the one way it can be widened — by his act, never by a count.
# Raised 41,350 -> 41,900 on 2026-11-12 for ONE new tool, use_skill (+583 chars
# measured, 41,282 -> 41,865; epic #467 slice 2b). It replaces reading a
# third-party skill, which the acting model may no longer do at all: without it
# an installed skill would be listed with no way to use it.
# Raised 41,900 -> 42,300 on 2026-11-12 for remember's `about` and `aliases`
# (+410 chars; measured 42,275 with use_skill merged in; slice 2 of
# assistant-next): no new tool — the files on people, organisations, accounts
# and interests are written through remember, and `about` is what tells the
# writer which file and section.
# Raised 42,300 -> 42,900 on 2026-11-12 for ONE new tool, find_skill (+596 chars
# measured, 42,290 -> 42,886; epic #467 slice 4a). The owner asked aish to find
# him a skill and then propose installing it; without a tool the model could
# only guess repository paths for import_skill, or browse GitHub as web pages.
# Raised 42,900 -> 43,300 on 2026-11-13 for ONE new tool, update_skill (+337 chars
# measured, 42,886 -> 43,223; epic #467 slice 4c). Without it a newer version of
# an installed skill is taken only by the owner deleting it by hand and the
# model importing it again — with no diff against what he reviewed before.
# Raised 43,300 -> 44,300 on 2026-11-22 for ONE new tool, agent (+1,052 chars
# measured, 43,223 -> 44,275; docs/subagents.md). The owner asked for an
# independent review he can request in his chat; the description carries the
# MUST, what a self-contained prompt holds (there are no separate fields to
# fill) and one example, and the menu measurement there is with this text.
# Raised 44,300 -> 44,600 on 2026-12-07 for the agent tool's second type,
# researcher (+253 chars measured, 44,275 -> 44,528; docs/subagents.md). No new
# tool: the enum gains a value and the description its MUST, the prompt cap and
# one example — trimmed to stay under the per-description budget, which cost
# the reviewer's own example (the core prompt's SECOND OPINION keeps one).
# Raised 44,600 -> 45,300 on 2026-12-14 for ONE new tool, workspace (+~590 chars;
# #462 Phase 1): allows cardless edits/tests inside an isolated Copy-on-Write
# workspace clone and one consolidated diff card on apply.
# Raised 45,300 -> 45,550 on 2026-12-14 (#423/#444 Phase 2) for remember's
# `supersedes` and `verified` lifecycle fields.
MAX_MENU_CHARS = 45_550

# One tool's description. The longest survivor of the cut (read_media) is 771;
# a description that needs more than this is an essay wanting to be a doc.
MAX_DESCRIPTION_CHARS = 900

# One parameter's description — fenced separately because that is where the
# biggest removed essays lived (create_tool's returns/preview/wrapper), and an
# aggregate budget alone leaves ~2.4k of headroom for them to grow back into.
# The longest survivor of the cut is 433.
MAX_PARAM_DESCRIPTION_CHARS = 550


def _param_descriptions(properties: dict) -> list[tuple[str, int]]:
    out = []
    for name, prop in properties.items():
        out.append((name, len(prop.get("description", ""))))
        items = prop.get("items")
        if isinstance(items, dict):
            out.extend(_param_descriptions(items.get("properties") or {}))
    return out


def test_the_native_menu_stays_inside_its_budget() -> None:
    size = sum(len(json.dumps(s, separators=(",", ":"))) for s in tools.TOOL_SCHEMAS)
    assert size <= MAX_MENU_CHARS, (
        f"TOOL_SCHEMAS serializes to {size} chars, over the {MAX_MENU_CHARS} "
        "budget. Descriptions are the imperative floor — a MUST and one "
        "example; new rationale belongs in the system prompt or docs/, not on "
        "every model call."
    )


def test_no_single_description_grows_back_into_an_essay() -> None:
    over = {
        s["function"]["name"]: len(s["function"].get("description", ""))
        for s in tools.TOOL_SCHEMAS
        if len(s["function"].get("description", "")) > MAX_DESCRIPTION_CHARS
    }
    assert not over, (
        f"tool descriptions over the {MAX_DESCRIPTION_CHARS}-char budget: "
        f"{over}. Keep the MUSTs, move the WHY to docs/."
    )


def test_no_parameter_description_grows_back_into_an_essay() -> None:
    over = {
        f"{s['function']['name']}.{param}": chars
        for s in tools.TOOL_SCHEMAS
        for param, chars in _param_descriptions(
            s["function"].get("parameters", {}).get("properties") or {}
        )
        if chars > MAX_PARAM_DESCRIPTION_CHARS
    }
    assert not over, (
        f"parameter descriptions over the {MAX_PARAM_DESCRIPTION_CHARS}-char "
        f"budget: {over}. Keep the MUSTs, move the WHY to docs/."
    )
