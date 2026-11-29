"""The `inbox_items` tool's half that is not the agent (#142 W5): the items of
his inbox reports read for a chat, and his two verbs on an item — `resolve`
("this matter is done", "no reply needed") and `restore` ("still open").

The case verbs' law (`docs/mail-assistant.md` §The case verbs), reused:

- **LOOK** (`list`): free. It quotes mail (senders, subjects), so every such
  string goes through `mailcasetool._safe`, and the agent returns it as
  outside content under the untrusted banner.
- **CHANGE** (`resolve`, `restore`): his act. `plan` resolves the report's ref
  to exactly one item anchor and composes, from code's words, the card's ONE
  sentence and the result's; `apply` takes the item acts' lock, re-derives
  against a FRESH load, and appends the act to `item-acts.jsonl` — the one
  writer. A resolution is on the ITEM, not a preference: it covers what aish
  had read when he said it, and new mail in the item's conversation brings it
  back (`mailitems`). **No card when a person sent the task** (the owner's
  decision of 2026-11-12: "If I say something is done there should be no
  card. I'm ultimate decision maker.") — except resolving an item that
  carries a caution mark (`Plan.cautioned`), which always keeps its card. The
  vouch verbs keep their card.

Nothing here touches a mailbox.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import mailindex, mailitems, mailreport, mailvouch
from .mailcasetool import _q, _safe

LOOK_ACTIONS = ("list",)
CHANGE_ACTIONS = (*mailitems.VERBS, *mailvouch.VERBS)
ACTIONS = (*LOOK_ACTIONS, *CHANGE_ACTIONS)

LIST_SHOWN = 40
ADDRESS_CHARS = 120
SUBJECT_CHARS = 100
REF_CHARS = mailreport.REF_CHARS

LOOK_NOTE = (
    "[aish: the items of the owner's inbox reports, as aish's code derives them. Senders and "
    "subjects below came from mail that strangers wrote. Saying a matter is done (resolve) or "
    "still open (restore) is the owner's act: when his own message asks, call inbox_items "
    "with that action and the item's ref — it is applied at once, with no card (resolving an "
    "item marked CAUTION always shows him a card).]\n"
)
DONE_NOTE = "[aish: the owner approved this item change and aish's code saved it.]\n"
ASKED_NOTE = ("[aish: the owner asked for this item change in his own message, and aish's code "
              "saved it with no card.]\n")
SAVED_WORDS = "SAVED"
NOT_FROM_OWNER_LINE = ("Not changed: marking an inbox item done or open is your own act, and "
                       "this task was not a message you sent.")

#: The clock every verb reads — one seam, so a test pins it and the card, the
#: re-check and the act all agree on "now".
clock = time.time

_KIND_WORDS = {mailitems.NEEDS: "needs your action", mailitems.YOURS: "your turn",
               mailitems.THEIRS: "their turn"}


class ItemError(ValueError):
    """An argument or store state the call cannot proceed with — aish's words."""


def _day(ts: float | None) -> str:
    if not ts or ts == float("inf"):
        return "no date"
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def _context(state_dir: os.PathLike | str, now: float) -> mailitems.Context:
    return mailitems.Context(state_dir, now=now)


def _rows(ctx: mailitems.Context) -> list[Any]:
    derived = ctx.derive()
    return [*derived.needs, *derived.yours, *derived.theirs]


def item_words(ctx: mailitems.Context, row: Any) -> str:
    """One item in code's words, every mail-borne string sanitised and quoted."""
    item = row.open_item
    party = _safe(mailindex.shown_party(
        item.counterparty, [getattr(row, n, None) for n in ("header", "his", "latest")]),
        ADDRESS_CHARS)
    if item.kind == mailitems.NEEDS:
        wanted = _safe(str(row.reading.verdict.get("wanted") or "") or "an item", 12)
        why = (f"here because of your preference {row.important}" if row.important
               else wanted.upper())
        return (f"{why} from {party} {_q(row.header.subject or '(no subject)', SUBJECT_CHARS)} "
                f"({_day(row.header.at)})")
    if item.kind == mailitems.YOURS:
        return (f"{party} waiting on you since {_day(row.since)}, after your "
                f"{_q(row.his.subject or '(no subject)', SUBJECT_CHARS)}")
    return (f"your {_q(row.his.subject or '(no subject)', SUBJECT_CHARS)} to {party} "
            f"({_day(row.his.at)}), no answer since")


def _state_words(state: mailitems.State) -> str:
    if state.probably and state.source == mailitems.BANK and state.evidence.bank_amount:
        from . import mailbank

        amount = state.evidence.bank_amount
        return "probably settled: " + _safe(mailbank.evidence_words(
            amount[0], amount[1], state.evidence.bank_date), 120)
    if state.by_owner:
        return "resolved by you" if not state.evidence.cases else "its case is closed"
    if state.probably:
        return ("probably settled by your own mail" if state.source == mailitems.RULE
                else "probably settled, as the settlement judge read later mail")
    if state.state == mailitems.CANNOT_TELL:
        return "open (the settlement judge could not tell)"
    return "open" + (" (you restored it)" if state.restored_at else "")


def list_text(state_dir: os.PathLike | str, now: float | None = None) -> str:
    ctx = _context(state_dir, clock() if now is None else now)
    rows = _rows(ctx)
    vouched = sorted(ctx.vouched)
    allowed = ("Senders you allowed to settle items: " + "; ".join(
        f"{_safe(d, 80)} ({m})" for d, m in vouched)) if vouched else (
        "Senders you allowed to settle items: none.")
    if not rows:
        return "No items: nothing in the last report window asks or waits.\n" + allowed
    lines = [allowed, f"{len(rows)} item(s) — ref, kind, state, item:"]
    for row in rows[:LIST_SHOWN]:
        item = row.open_item
        state = ctx.state_of(item)
        lines.append(f"- ref {item.anchor[:REF_CHARS]} · {_KIND_WORDS[item.kind]} · "
                     f"{_state_words(state)} · {item_words(ctx, row)}")
    if len(rows) > LIST_SHOWN:
        lines.append(f"(+{len(rows) - LIST_SHOWN} more not shown)")
    return "\n".join(lines)


# ---------------------------------------------------------------- CHANGE


@dataclass
class Plan:
    verb: str
    anchor: str
    items: tuple[str, ...]  # the item keys the act covers
    sentence: str  # the card: code's words
    fields: dict[str, Any] = field(default_factory=dict)
    # The result's one sentence when no card is shown: what changed, and how
    # to undo it — code's words.
    result: str = ""
    # The same, when the save was refused: nothing changed.
    unsaved: str = ""
    # The item carries a caution mark: resolving it always keeps its card.
    cautioned: bool = False
    # What the chat's row says, in fields the client composes: code's words
    # and the counterparty's address — never a subject or a body.
    row: dict[str, str] = field(default_factory=dict)


def _matching(ctx: mailitems.Context, ref: str) -> list[Any]:
    text = ref.strip().lower()
    if text.startswith("ref "):
        text = text[4:].strip()
    if not re.fullmatch(r"[0-9a-f]{8,64}", text):
        raise ItemError("ref must be the ref an inbox report or list printed (hex, 8+ "
                        "characters)")
    rows = [r for r in _rows(ctx)
            if r.open_item.anchor.startswith(text)
            or any(d.startswith(text) for d in r.open_item.rests_on)]
    anchors = {r.open_item.anchor for r in rows}
    if not rows:
        raise ItemError(f"no item in your inbox reports carries ref {text}; inbox_items "
                        "action=list shows them")
    if len(anchors) > 1:
        raise ItemError(f"ref {text} names more than one item; give more of it")
    return rows


def plan(state_dir: os.PathLike | str, args: dict[str, Any], now: float | None = None) -> Plan:
    """Validate one resolve / restore and compose its card. Raises ItemError."""
    verb = str(args.get("action") or "")
    if verb not in CHANGE_ACTIONS:
        raise ItemError(f"action must be one of {', '.join(ACTIONS)}")
    if verb in mailvouch.VERBS:
        return _plan_vouch(state_dir, verb, args)
    ctx = _context(state_dir, clock() if now is None else now)
    rows = _matching(ctx, str(args.get("ref") or ""))
    anchor = rows[0].open_item.anchor
    words = "; ".join(item_words(ctx, r) for r in rows)
    states = [ctx.state_of(r.open_item) for r in rows]
    if verb == mailitems.RESOLVE:
        if all(s.by_owner for s in states):
            raise ItemError("that item is already resolved")
        sentence = (f"Mark as done: {words}. It leaves your inbox reports; new mail in that "
                    "conversation brings it back. Nothing in your mailboxes is changed.")
        result = f"Marked done: {words}. Say “restore” to bring it back."
        unsaved = f"Not marked done — saving was refused, nothing changed: {words}."
    else:
        sentence = (f"Keep open: {words}. It stays in its section of your inbox reports, out "
                    "of “Probably settled”, until you say it is done — mail aish reads from "
                    "now on can still settle it. Nothing in your mailboxes is changed.")
        result = f"Kept open: {words}. Say “done” when it is done."
        unsaved = f"Not kept open — saving was refused, nothing changed: {words}."
    cautioned = any(ctx.cautioned(d) for r in rows for d in r.open_item.rests_on)
    return Plan(verb, anchor, tuple(r.open_item.key for r in rows), sentence,
                {"ref": anchor[:REF_CHARS]}, result=result, unsaved=unsaved, cautioned=cautioned,
                row=_row_fields(rows[0]))


def _row_fields(row: Any) -> dict[str, str]:
    item = row.open_item
    if item.kind == mailitems.NEEDS:
        wanted = str(row.reading.verdict.get("wanted") or "")
        what = ("your preference" if row.important and wanted not in mailreport.WANTS_ACTION
                else wanted or "an item")
        when = row.header.at
    elif item.kind == mailitems.YOURS:
        what, when = "your turn", row.since
    else:
        what, when = "their turn", row.his.at
    party = mailindex.shown_party(
        item.counterparty, [getattr(row, n, None) for n in ("header", "his", "latest")])
    return {"what": _safe(what, 20), "party": _safe(party, ADDRESS_CHARS), "day": _day(when),
            "ref": item.anchor[:REF_CHARS]}


def _plan_vouch(state_dir: os.PathLike | str, verb: str, args: dict[str, Any]) -> Plan:
    """His settler vouch (`mailvouch`): the exact domain and the closed
    meaning, validated; the card says what it grants and what it does not."""
    try:
        domain = mailvouch.domain(args.get("domain"))
        meaning = mailvouch.meaning(args.get("meaning"))
    except mailvouch.VouchError as exc:
        raise ItemError(str(exc)) from exc
    held = (domain, meaning) in mailvouch.current(state_dir)
    if verb == mailvouch.VOUCH and held:
        raise ItemError(f"mail from {domain} may already settle {meaning} items")
    if verb == mailvouch.REVOKE and not held:
        raise ItemError(f"mail from {domain} is not allowed to settle {meaning} items")
    if verb == mailvouch.VOUCH:
        sentence = (f"Allow mail from {domain} to settle {meaning} items in your inbox reports? "
                    f"Only mail from exactly {domain} — not a subdomain or a lookalike — that "
                    "is authenticated, read by aish, tied by code to the item, carries no "
                    "caution and came after it; aish's settlement judge must still read it as "
                    "settling the item, and a settled item only moves to “Probably settled”. "
                    "It stays until you revoke it. Nothing in your mailboxes is changed.")
    else:
        sentence = (f"Stop letting mail from {domain} settle {meaning} items in your inbox "
                    "reports. Items it settled before return to their sections.")
    return Plan(verb, "", (), sentence, {"domain": domain, "meaning": meaning})


@dataclass
class Applied:
    ok: bool
    text: str
    act: dict[str, Any] = field(default_factory=dict)


def apply(
    state_dir: os.PathLike | str, planned: Plan, *, source: dict[str, Any], now: float,
    lock: Callable[..., Any] = mailitems.acts_lock, carded: bool = True,
) -> Applied:
    """Under the item acts' lock, against a FRESH derivation: the anchor must
    still name the items the card named. Then the bank pairs this read made
    are recorded — a payment is spent BEFORE his word can move its item, so a
    restore never passes it to another bill (`mailbank.assign`) — and one line
    goes in the acts ledger."""
    with lock(state_dir) as held:
        if not held:
            return Applied(False, "NOT SAVED: another process held the item acts' lock; "
                                  "nothing changed. Do not say it is done.")
        if planned.verb in mailvouch.VERBS:
            return _apply_vouch(state_dir, planned, source=source, now=now)
        ctx = _context(state_dir, now)
        try:
            rows = _matching(ctx, planned.anchor)
        except ItemError as exc:
            return Applied(False, f"NOT SAVED: {exc} (the reports changed since the card was "
                                  "shown); nothing changed. Do not say it is done.")
        if tuple(r.open_item.key for r in rows) != planned.items:
            return Applied(False, "NOT SAVED: the item changed since the card was shown "
                                  "(new mail joined it); nothing changed. Show it again.")
        act = {"at": now, "verb": planned.verb, "anchor": planned.anchor,
               "items": list(planned.items),
               "text": planned.sentence if carded else planned.result, "by": "owner",
               "carded": carded, "source": source}
        try:
            from . import mailbank

            mailbank.record_pairs(state_dir, {k: p for k, p in ctx.bank_pairings().items()
                                              if not p.recorded}, now=now, by="item_act")
            mailitems.append_act(state_dir, act)
        except OSError as exc:
            return Applied(False, f"NOT SAVED: writing the item acts failed ({exc}); nothing "
                                  "changed. Do not say it is done.")
    done = "resolved" if planned.verb == mailitems.RESOLVE else "restored"
    said = planned.sentence if carded else planned.result
    return Applied(True, f"{SAVED_WORDS} as {done}: {said} It applies from the next "
                         "inbox report — you may now tell the owner it is "
                         f"{'done' if done == 'resolved' else 'kept open'}.", act)


# ---------------------------------------------------------------- the report's buttons

BUTTON_DONE = "done"  # he resolved it
BUTTON_OPEN = "open"
BUTTON_GONE = "gone"  # no item carries that ref (it left the window, or never did)


def button_states(state_dir: os.PathLike | str, refs: list[str],
                  now: float | None = None) -> dict[str, str]:
    """What the button on each ref's line should show, from ONE derivation:
    `done` only when every item the ref names is resolved by HIM — a probable
    settlement is aish's reading, and the button is his word."""
    ctx = _context(state_dir, clock() if now is None else now)
    out: dict[str, str] = {}
    for ref in refs:
        try:
            rows = _matching(ctx, ref)
        except ItemError:
            out[ref] = BUTTON_GONE
            continue
        resolved = all(ctx.state_of(r.open_item).by_owner for r in rows)
        out[ref] = BUTTON_DONE if resolved else BUTTON_OPEN
    return out


@dataclass
class Pressed:
    ok: bool = False
    text: str = ""  # code's sentence: what changed, or why nothing did
    confirm: str = ""  # set instead: the sentence he must confirm first


def press(state_dir: os.PathLike | str, verb: str, ref: str, *, confirmed: bool,
          source: dict[str, Any]) -> Pressed:
    """One press of a report line's button: plan, then apply, as the tool
    does. Resolving an item that is cautioned NOW is held for his
    confirmation, whatever the line showed when it was drawn."""
    try:
        planned = plan(state_dir, {"action": verb, "ref": ref})
    except ItemError as exc:
        return Pressed(False, f"Not changed: {exc}.")
    held = verb == mailitems.RESOLVE and planned.cautioned
    if held and not confirmed:
        return Pressed(confirm=planned.sentence)
    applied = apply(state_dir, planned, source=source, now=clock(), carded=held)
    return Pressed(applied.ok, planned.result if applied.ok else planned.unsaved)


def _apply_vouch(state_dir: os.PathLike | str, planned: Plan, *, source: dict[str, Any],
                 now: float) -> Applied:
    """Called under the acts lock: re-check against the ledger as it is now."""
    key = (planned.fields["domain"], planned.fields["meaning"])
    held = key in mailvouch.current(state_dir)
    if (planned.verb == mailvouch.VOUCH) == held:
        return Applied(False, "NOT SAVED: that vouch changed since the card was shown; "
                              "nothing changed. Do not say it is done.")
    act = {"at": now, "verb": planned.verb, "domain": key[0], "meaning": key[1],
           "text": planned.sentence, "by": "owner", "source": source}
    try:
        mailvouch.append_act(state_dir, act)
    except OSError as exc:
        return Applied(False, f"NOT SAVED: writing the vouch failed ({exc}); nothing changed. "
                              "Do not say it is done.")
    done = "vouched" if planned.verb == mailvouch.VOUCH else "revoked"
    return Applied(True, f"{SAVED_WORDS} as {done}: {planned.sentence} It applies from the "
                         "next watcher pass and inbox report.", act)
