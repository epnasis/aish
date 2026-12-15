"""Interactive CLI: one-shot task from argv, or a REPL keeping conversation state."""

import argparse
import datetime
import difflib
import json
import os
import re
import socket
import sqlite3
import sys
import threading
import time
import tomllib
import urllib.parse
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from . import (
    aliases,
    automation_admin,
    backends,
    browser,
    compaction,
    context_index,
    entities,
    learning,
    mailexport,
    mailprefs,
    mailview,
    objective,
    owner_ua,
    paths,
    recipients,
    roles,
    term_image,
    tools,
    turns,
    vault_writes,
    version,
)
from . import plan as checklist
from .agent import (
    ASKED_BY_IMPORT,
    ASKED_BY_READ,
    ASKED_BY_RULE,
    ASKED_BY_SHELL,
    ASKED_BY_WRITE,
    CHARS_PER_TOKEN_BUDGET,
    PROVIDER_LABELS,
    Agent,
    ModelUnavailable,
    chat_scratch_dir,
    environment_context,
    feedback_prompt,
    format_tokens,
    learn_prompt,
    remove_chat_scratch,
    remove_chat_skill_runs,
    remove_chat_subagent_runs,
    remove_chat_workspaces,
    surface_slot,
)
from .approval import (
    AlwaysForSkill,
    AutoApproved,
    Blocked,
    Licensed,
    check_denied,
    default_allowlist,
    default_denylist,
    escaping_dirs,
    is_auto_approvable,
    is_read_only,
    load_prefixes,
    looks_destructive,
    prefix_suggestions,
    save_prefix,
)
from .embeddings import SemanticIndex
from .paths import config_home, state_home
from .session import (
    TRASH_MAX_AGE_S,
    RestoreRefused,
    SessionInfo,
    SessionLog,
    SessionLogMoved,
    attachment_names,
    list_trash,
    purge_trash,
    restore_session,
    strip_attachment_notes,
    trash_session,
)

if TYPE_CHECKING:
    from .claude_max import ClaudeMaxAgent

BOLD = "\033[1m"
# Bright black, not ANSI faint (\033[2m): faint is nearly unreadable on many
# dark terminal themes, while bright black stays legible on dark and light.
DIM = "\033[90m"
YELLOW = "\033[33m"
GREEN = "\033[32m"
RED = "\033[31m"
CYAN = "\033[36m"
RESET = "\033[0m"

ECHO_PREVIEW_LINES = 12
REPLAY_TOOL_LINES = 4

# Quick-reply chips (#167): the model ends a question with markdown links of
# the form [Label](aish-reply://answer text) — the web UI renders each as a tap
# button; the CLI surfaces them as a numbered menu the user picks by number.
# The pattern mirrors app.js's INLINE_RE exactly: the label is plain text that
# may hold ONE closed bracketed run ("… OPERACYJNE [a4]", #373) and never a
# bare "[" — that keeps the match unambiguous, hence linear; the url-encoded
# payload is [^)\n]*; both are single-line. Deeper nesting is not read.
_CHIP_RE = re.compile(r"\[((?:[^\[\]\n]|\[[^\[\]\n]*\])+)\]\(aish-reply://([^)\n]*)\)")
_CHIP_MID = "(aish-reply://"  # the fixed run after the label's closing ']'
_CHIP_LABEL_MAX_DEPTH = 2  # the label's own "[" plus one inner pair, as _CHIP_RE reads it


def _decode_reply(payload: str, label: str) -> str:
    """Decode a chip payload the same way app.js's quickReplyChip does:
    trim, percent-decode, fall back to the raw payload then to the label."""
    reply = (payload or "").strip()
    try:
        decoded = urllib.parse.unquote(reply)
        if decoded:
            reply = decoded
    except Exception:
        pass
    return reply or label.strip()


def parse_reply_chips(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Split quick-reply chips out of an answer. Returns the answer with the
    chip link syntax removed and the list of (label, decoded reply) chips."""
    chips: list[tuple[str, str]] = []

    def take(match: "re.Match[str]") -> str:
        chips.append((match.group(1).strip(), _decode_reply(match.group(2), match.group(1))))
        return ""

    clean = _CHIP_RE.sub(take, text)
    # Chips usually sit on their own trailing lines; stripping them leaves blank
    # lines behind — collapse runs of blank lines and trim the tail.
    clean = re.sub(r"\n[ \t]*\n[ \t]*\n+", "\n\n", clean).rstrip()
    return clean, chips


def _chip_hold_index(buf: str) -> int:
    """Index from which the tail of `buf` might still be forming a chip (so a
    streaming caller holds it back); len(buf) when nothing could be. Only text
    from an ambiguous '[' onward is held — normal text streams unchanged."""
    start = 0
    while True:
        bracket = buf.find("[", start)
        if bracket < 0:
            return len(buf)
        if _is_chip_prefix(buf[bracket:]):
            return bracket
        start = bracket + 1


def _is_chip_prefix(s: str) -> bool:
    """True when `s` (which starts with '[') could still grow into a full chip.
    Structure: '[' label ']' '(aish-reply://' payload ')'. The label's closing
    ']' is the first one at bracket depth 0 — not the first ']' at all, which
    an inner "[a4]" would supply one character early and release the chip as
    plain text before it could complete (#373)."""
    if "\n" in s:  # chips are single-line
        return False
    depth = 0
    for idx, ch in enumerate(s):
        if ch == "[":
            depth += 1
            if depth > _CHIP_LABEL_MAX_DEPTH:  # _CHIP_RE could never match this
                return False
        elif ch == "]":
            depth -= 1
            if depth > 0:
                continue
            if idx == 1:  # empty label — the label group needs at least one char
                return False
            rest = s[idx + 1:]  # should become '(aish-reply://' + payload
            if len(rest) <= len(_CHIP_MID):
                return _CHIP_MID.startswith(rest)
            if not rest.startswith(_CHIP_MID):
                return False
            return ")" not in rest[len(_CHIP_MID):]  # a ')' would have closed the chip
    return True  # still typing the label


class ChipStream:
    """Token-stream filter that strips aish-reply chip syntax as it streams, so
    the raw link markup never flashes in the terminal. Holds back only the tail
    that could still be forming a chip; everything else prints immediately."""

    def __init__(self, emit):
        self._emit = emit
        self._buf = ""

    def feed(self, token: str) -> None:
        self._buf += token
        # Drop any complete chips, emitting the text around them.
        while True:
            match = _CHIP_RE.search(self._buf)
            if not match:
                break
            if match.start():
                self._emit(self._buf[: match.start()])
            self._buf = self._buf[match.end():]
        # Emit everything that cannot be part of a still-forming chip.
        hold = _chip_hold_index(self._buf)
        if hold:
            self._emit(self._buf[:hold])
            self._buf = self._buf[hold:]

    def close(self) -> None:
        """Flush the held tail (a chip candidate that never completed)."""
        if self._buf:
            self._emit(self._buf)
            self._buf = ""

# "/session" is the pre-#260 name for "/chat": still completed and still
# dispatched, so a script or a habit does not break on the rename.
SLASH_COMMANDS = (
    "/add-dir", "/aliases", "/browser", "/cd", "/chat", "/clear", "/compact",
    "/delete", "/dir-add", "/exit", "/feedback", "/help", "/jobs", "/learn",
    "/mail", "/memory", "/model", "/new", "/objective", "/plan", "/quit",
    "/rename", "/resume", "/runs", "/session", "/tasks", "/who",
)

SLASH_HELP = f"""{BOLD}commands{RESET} {DIM}(Tab completes; prefixes work, /res = /resume):{RESET}
  {CYAN}/resume{RESET}        switch to an earlier chat — its conversation, log file,
                 model and working directory. Type to filter by title, contents,
                 and model (exact match first, then phrase, words, fuzzy),
                 ↑/↓ select, Enter switches, Esc cancels; the chat you leave is
                 untouched and can be resumed back
  {CYAN}/resume <n>{RESET}    switch to the n-th newest chat directly
  {CYAN}/resume <text>{RESET} open the picker with the filter pre-filled
  {CYAN}/delete [n|text]{RESET} delete an earlier chat (same picker and argument forms
                 as /resume, then a y/N confirm). The conversation and its
                 command audit log move to the trash and can be put back with
                 'aish trash restore' for 30 days; the current chat cannot be
                 deleted
  {CYAN}/rename <title>{RESET} give this chat a custom title (overrides the one derived
                 from the first message; shown in /resume and the web drawer)
  {CYAN}/objective{RESET}     show this chat's objective — aish's reading of why you are
                 here, written from your messages after each task — with the
                 messages it rests on and the earlier statements it replaced
  {CYAN}/objective edit <text>{RESET} set it in your own words; aish then moves it
                 only on something you say later
  {CYAN}/plan{RESET}          show aish's own plan for the objective — its tasks, their
                 states, and the evidence each done rests on
  {CYAN}/plan drop <id>{RESET} drop a task; aish cannot bring it back
  {CYAN}/plan replan{RESET}   ask aish to revise the plan at its next task
  {CYAN}/tasks{RESET}         list your automations: what each runs, when (and when
                 next), whether it is enabled, its notify policy, and where a
                 one-shot stands (pending, fired, expired); broken files are
                 listed as problems with their error
  {CYAN}/tasks enable|disable <id>{RESET} turn one on or off — the only field this
                 changes; what an automation DOES changes only on a new card
  {CYAN}/tasks delete <id>{RESET} remove one, after a y/N confirm; there is no way
                 back short of a new automation on its own card
  {CYAN}/who [words]{RESET}   aish's files on people, organisations, accounts and
                 interests: every file matching the words (name, the other
                 forms of it, or any line), or all of them; one match opens
                 whole, what you told aish apart from what it read elsewhere.
                 Shown to you only — nothing is sent to the model
  {CYAN}/memory [q]{RESET}    inspect active/pinned/stale memories, skills, and entities
  {CYAN}/compact{RESET}       distill this chat's Objective, Plan, and key conclusions
                 into a linked new chat while leaving this log untouched
  {CYAN}/runs{RESET}          recent scheduled runs, newest first — what each did or
                 why it did not happen — marking chats you have not opened
  {CYAN}/mail [n]{RESET}      the inbox assistant's shadow results, newest first (n of
                 them, default 20): each mail's sender and subject, the Reader's
                 reading, what it WOULD have done, and the Gate's facts — under
                 the watcher's health line. Shadow mode: nothing was done to
                 any of them
  {CYAN}/mail export [path]{RESET} every recorded reading as one CSV row per (mail,
                 model), to sort and filter in a spreadsheet — into your
                 Downloads folder unless a path is given; prints the file's path
  {CYAN}/mail preferences{RESET} your saved inbox preferences — what the daily report
                 hides, shows first, stops listing or reminds you of; you add
                 and change them by asking in a report chat, on a card
  {CYAN}/new, /clear{RESET}   fresh conversation in a new chat (clears the screen;
                 plain 'clear' works too)
  {CYAN}/model [name]{RESET}  switch the model (Ollama name, or a cloud model: gemini:/
                 openai:/claude:, or local:<m> for your own OpenAI-compatible
                 server at config.toml [local] url or $AISH_LOCAL_URL — bare
                 provider name picks a default); no
                 arg opens a searchable picker of local + cloud models
                 (typing provider:model there offers that exact model);
                 add --save to persist as the startup default (config.toml),
                 /model --save alone persists the current model
  {CYAN}/cd <dir>{RESET}      move this chat to another project: changes the working
                 directory AND re-anchors the auto-approval root there
                 (Tab completes directories); !cd <dir> does the same
  {CYAN}/add-dir <dir>{RESET} allow auto-approved reads/commands in another directory
                 tree too (alias /dir-add); no arg lists current roots
  {CYAN}/learn [hint]{RESET}  distill this conversation into saved skills/memory (the
                 model searches existing knowledge first and you approve
                 each write); /learn lessons migrates the legacy lessons.md
  {CYAN}/feedback [text]{RESET} file a bug/idea as a GitHub issue on epnasis/aish —
                 aish drafts it, you approve, it creates the issue
  {CYAN}/browser [url]{RESET}  open a real Chrome window on aish's own persistent profile
                 so you can sign in to a site; the sign-in is remembered, so
                 later reads of it are made as you (and each one asks first).
                 No arg shows the profile and which sites you are signed into;
                 {CYAN}/browser forget <host>{RESET} drops one, {CYAN}/browser close{RESET}
                 shuts it down
  {CYAN}/aliases{RESET}       list command aliases (config.toml [aliases]); expanded on
                 the first word before the approval gate — {CYAN}/aliases import{RESET}
                 pulls your zsh aliases in (existing entries are kept)
  {CYAN}/jobs{RESET}          list background jobs started since aish launched
  {CYAN}/chat{RESET}          show the JSONL log file this chat is written to (+ message
                 count); /session is the old name and still works
  {CYAN}/help{RESET}          this help
  {CYAN}/quit, /exit{RESET}   quit (plain 'exit' works too)
{BOLD}input:{RESET} Enter submits · newline: Ctrl+J, end line with \\, or Option+Enter
(iTerm2: set Option=Esc+) · pasted newlines are kept · @ mentions a project
file (type to filter, Tab/Enter completes) · !<cmd> runs directly
without the model · !cd <dir> = /cd (moves the project)
{BOLD}while a command runs:{RESET} Ctrl-C cancels it · Ctrl-B detaches it to a background
job (keeps running, frees the prompt; see /jobs)"""

LOGO_LINES = ("▄▀█ █ █▀ █░█", "█▀█ █ ▄█ █▀█")


def banner(info: str) -> str:
    """Two-line half-block wordmark with a dim info line beside its base."""
    top, bottom = LOGO_LINES
    white = "\033[1;97m"
    return f"{white}{top}{RESET}\n{white}{bottom}{RESET}  {DIM}{info}{RESET}"

# BoxPrompt instance when stdin is a TTY; None means plain input() fallback.
_box = None


class LogRef:
    """Mutable indirection so /new can swap the session log everywhere at once."""

    def __init__(self, log: SessionLog):
        self.log = log
        # The id the NEXT logged user message should carry (#202). The web server
        # mints it when it emits the turn's `user` event, so the live transcript
        # and the log name the same turn and a message can be removed the moment
        # it is sent — the case the feature exists for. Unset elsewhere (the CLI,
        # a resumed history), where SessionLog.message mints its own.
        self.pending_turn: str | None = None
        # The id of the last assistant record written (#229) — what the web
        # server puts on the `done` event so a live answer's Fork button names
        # the same record a replayed one does. Reset at the start of every task,
        # so a turn that produced no answer (cancelled, failed) can never hand
        # the fork the PREVIOUS turn's id.
        self.last_answer_id: str = ""

    def message(self, message: dict) -> None:
        if message.get("role") == "user" and self.pending_turn:
            message = {**message, "turn": self.pending_turn}
            self.pending_turn = None
        written = self.log.message(message)
        # Non-empty is the same test `reconstruct_events` applies to decide what
        # counts as something the model SAID — so the id the live path publishes
        # names exactly the record a cold replay would promote to the answer.
        if message.get("role") == "assistant" and (message.get("content") or "").strip():
            self.last_answer_id = written

    def command(
        self,
        command: str,
        decision: str,
        intent: str = "",
        preview: str = "",
        held_ms: int | None = None,
        shown_ms: int | None = None,
        viewers_at_hold: int | None = None,
        asked_by: str = "",
    ) -> None:
        # The terminal draws no card, so the CLI never has the two latencies to
        # pass (#306) — the parameters are here because this is one interface
        # with three implementations, and a keyword the wrapper does not accept
        # is a TypeError inside the approval path.
        #
        # That sentence was written before `asked_by` (#295 M3) and it caught
        # it: adding the field to `SessionLog.command` alone left this wrapper
        # rejecting it, the TypeError landed inside the web approval round trip,
        # and an APPROVED command silently never ran while the card, the
        # `done` event and the log all looked normal. The suite said so in one
        # test out of 4500. Anything added to that signature is added here too.
        #
        # It caught `viewers_at_hold` the same way (#348) — and that one also
        # exposed the SECOND hazard in this shim, which the sentence above does
        # not cover: the call below used to be POSITIONAL, so a field inserted
        # anywhere but the end did not raise at all. It silently shifted every
        # argument after it, writing `asked_by`'s value into the new field. A
        # TypeError is the good outcome; that is the quiet one. Keywords now,
        # so the only way to get this wrong is to leave a field out.
        self.log.command(
            command,
            decision,
            intent=intent,
            preview=preview,
            held_ms=held_ms,
            shown_ms=shown_ms,
            viewers_at_hold=viewers_at_hold,
            asked_by=asked_by,
        )

    def set_title(self, title: str) -> None:
        self.log.set_title(title)

    def model(self, spec: str) -> None:
        self.log.model(spec)

    def origin(self, origin: str) -> None:
        self.log.origin(origin)

    def step(self, step: dict) -> None:
        self.log.step(step)

    def task_start(self, prompt: str, psu_ua: str | None = None) -> None:
        self.log.task_start(prompt, psu_ua=psu_ua)

    def task_end(self, status: str = "ok", error: str = "") -> None:
        self.log.task_end(status, error)

    def command_event(self, event: dict) -> None:
        self.log.command_event(event)

    def workspace(self, record: dict) -> None:
        self.log.workspace(record)

    def supersede_last_turn(self, by: str = "owner", bound: str = "") -> dict | None:
        return self.log.supersede_last_turn(by, bound)

    def record_retry(self, by: str = "owner") -> dict | None:
        return self.log.record_retry(by)

    def rating(self, turn: str, rating: str, comment: str = "") -> None:
        self.log.rating(turn, rating, comment)

    def redact_turn(self, turn: str):
        return self.log.redact_turn(turn)


def load_config(path: Path) -> dict:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return {}
    except tomllib.TOMLDecodeError as exc:
        print(f"{YELLOW}warning: ignoring invalid config {path}: {exc}{RESET}", file=sys.stderr)
        return {}
    return data if isinstance(data, dict) else {}


def edit_line(initial: str) -> str:
    """Line editing with the command pre-filled."""
    if _box is not None:
        return _box.edit(initial)
    try:
        import readline

        readline.set_startup_hook(lambda: readline.insert_text(initial))
        try:
            return input(f"{YELLOW}edit>{RESET} ").strip()
        finally:
            readline.set_startup_hook(None)
    except ImportError:
        return input(f"{YELLOW}edit ({initial})>{RESET} ").strip()


# Printed when 'a'/'s' has nothing to offer. A command the gate cannot model,
# or one whose paths escape the session roots, is refused BEFORE the allowlist
# is read, so a prefix saved for it would sit in allow.txt doing nothing — and
# saying so is the whole point of #265, where the button looked like it worked.
NO_PREFIX_NOTE = (
    "no saved prefix can silence this one — the gate refuses it before it "
    "reads the allowlist. Approving just this once."
)


def allow_segments_flow(command: str, allow_path: Path) -> bool:
    """'always allow' asks about each unvetted chained segment independently.
    False when there was nothing worth saving."""
    suggestions = prefix_suggestions(command, load_prefixes(allow_path))
    if not suggestions:
        print(f"{DIM}  {NO_PREFIX_NOTE}{RESET}")
        return False
    saved = False
    for suggestion in suggestions:
        answer = input(
            f"{YELLOW}always allow prefix{RESET} [{BOLD}{_plain(suggestion)}{RESET}] "
            f"(enter=yes, s=skip, or type a different prefix): "
        ).strip()
        if answer.lower() == "s":
            continue
        save_prefix(allow_path, answer or suggestion)
        print(f"{DIM}  saved: {_plain(answer or suggestion)} → {allow_path}{RESET}")
        saved = True
    return saved


def print_intent(said: str) -> None:
    """The model's stated reason, above a gate prompt (#252).

    Attributed and dimmed so it reads as a CLAIM standing beside the command,
    never as part of it — the terminal's version of the web card's separate
    section. Printed whole: the 120-character snippet the trace already keeps
    cuts this exact sentence at an abbreviation and loses the entire reason,
    which is the failure the feature exists for.
    """
    if not said:
        return
    lines = _plain(said).strip().splitlines()
    if not lines:
        return
    print(f"\n{DIM}  \u25b8 aish says: {lines[0]}{RESET}")
    for line in lines[1:]:
        print(f"{DIM}    {line}{RESET}")


def make_approver(
    ask_all: bool,
    allow_path: Path,
    log,
    deny_path: Path | None = None,
    get_scope=None,
    get_session_prefixes=None,
    trust_dir=None,
    get_intent=None,
    get_card_reason=None,
):
    """get_scope() -> (cwd, roots): the agent's live directory scope, bound
    late because the agent is constructed after its approver. When present,
    auto-approval is confined to the session roots. get_session_prefixes() ->
    the LIVE set of prefixes allowed for this session only ('c' at the prompt,
    or its pre-#260 spelling 's'),
    unioned with the persistent allowlist but never written to disk; it is owned
    by the AGENT beside roots (#176) and late-bound for the same reason, so a
    session switch resets both halves of the gate's session scope by
    construction. Unwired (no agent), the approver owns a set of its own and the
    allowance lasts exactly as long as the approver. trust_dir(path) -> note
    widens the live roots when the user answers 't' on a command that escapes
    them (also late-bound, in-memory only). get_intent() -> what the model said
    it was doing on the step that proposed this command (#252), printed above
    the prompt and recorded with the decision — the terminal gate shows the same
    reason the web card does, because the two gate identically.
    get_card_reason() -> why the agent needs a CARD for a command that would
    otherwise run with none (epic #462: aish's sandbox is unavailable, or it
    refused this very command earlier in the chat); empty when it does not.
    An auto-approval returns `AutoApproved`, never the bare string a "y"
    returns, because the agent runs the two differently."""
    deny_path = deny_path if deny_path is not None else default_denylist()
    own_prefixes: set[str] = set()

    def session_prefixes() -> set[str]:
        return get_session_prefixes() if get_session_prefixes else own_prefixes

    def known_prefixes() -> frozenset:
        return frozenset(load_prefixes(allow_path)) | session_prefixes()

    def intent() -> str:
        return (get_intent() if get_intent else "") or ""

    def record(command: str, decision: str) -> None:
        if log:
            # This approver IS the gate, so it labels its own card (#295 M3) —
            # it never asks the agent, which would answer with whichever gate
            # last happened to be open.
            log.command(command, decision, intent(), asked_by=ASKED_BY_SHELL)

    def card_reason() -> str:
        return (get_card_reason() if get_card_reason else "") or ""

    def ask_approval(command: str) -> str | AutoApproved | Blocked | None:
        # Denylist first: unrecoverable commands never reach the prompt and
        # the allowlist can never bypass this.
        reason = check_denied(command, load_prefixes(deny_path))
        if reason:
            print(f"\n{RED}✗ blocked ({reason}):{RESET}\n  {BOLD}{_plain(command)}{RESET}")
            print(f"{DIM}  run it yourself with !{_plain(command)}  if you truly mean it{RESET}")
            record(command, f"blocked: {reason}")
            return Blocked(reason)

        cwd, roots = get_scope() if get_scope else (None, None)
        must_ask = card_reason()
        if not ask_all and not must_ask and is_auto_approvable(
            command, known_prefixes(), cwd=cwd, roots=roots
        ):
            print(f"\n{GREEN}✓ auto-approved:{RESET} {BOLD}{_plain(command)}{RESET}")
            record(command, "auto")
            # Not read-only on the classifier's word ⇒ a prefix rule let it in.
            return AutoApproved(command, by_rule=not is_read_only(command))

        print_intent(intent())
        if must_ask:
            print(f"{YELLOW}  ⚠ {_plain(must_ask)}{RESET}")
        warning = f" {RED}⚠ destructive{RESET}" if looks_destructive(command) else ""
        # The thing being approved is the thing being printed, one line above
        # [y/N]: it must not be able to repaint itself (#327). The RECORD keeps
        # the raw string; only the screen is sanitised.
        print(f"\n{YELLOW}{BOLD}▶ run command?{RESET}{warning}\n  {BOLD}{_plain(command)}{RESET}")
        escapes = escaping_dirs(command, cwd, roots) if trust_dir and cwd and roots else []
        if escapes:
            print(f"{YELLOW}  ⚠ outside this chat's roots:{RESET} {_plain(', '.join(escapes))}")
        options = (
            "[y/N/a(lways)/c(hat)/t(rust dir)/e(dit)]"
            if escapes
            else "[y/N/a(lways)/c(hat)/e(dit)]"
        )
        try:
            answer = input(f"{YELLOW}{options}{RESET} ").strip().lower()
        except EOFError:
            record(command, "denied")
            return None

        if answer in ("y", "yes"):
            record(command, "approved")
            return command
        if answer == "t" and escapes:
            for directory in escapes:
                print(f"{DIM}  {_plain(trust_dir(directory))}{RESET}")
            record(command, f"approved+trusted:{','.join(escapes)}")
            return command
        if answer == "a":
            saved = allow_segments_flow(command, allow_path)
            record(command, "approved+allowlisted" if saved else "approved")
            return command
        # "s" was this key's spelling before #260 renamed the scope to CHAT;
        # it goes on working, because a rename that breaks a habit is worse
        # than the inconsistency it fixes.
        if answer in ("c", "s"):
            suggestions = prefix_suggestions(command, known_prefixes())
            if not suggestions:
                print(f"{DIM}  {NO_PREFIX_NOTE}{RESET}")
            saved = False
            for suggestion in suggestions:
                typed = input(
                    f"{YELLOW}allow prefix for THIS CHAT{RESET} "
                    f"[{BOLD}{_plain(suggestion)}{RESET}] "
                    f"(enter=yes, s=skip, or type a different prefix): "
                ).strip()
                if typed.lower() == "s":
                    continue
                session_prefixes().add(typed or suggestion)
                print(f"{DIM}  chat-allowed: {_plain(typed or suggestion)}{RESET}")
                saved = True
            # The verdict is PERSISTED and read back — by `aish explain` and by
            # every trace card replaying a log written before #260. Only the
            # wording the user reads changed; the stored token did not.
            record(command, "approved+session" if saved else "approved")
            return command
        if answer == "e":
            edited = edit_line(command)
            if edited:
                # The denylist stays authoritative even for an edit — otherwise
                # `ls` could be edited into `rm -rf /` and run unchecked.
                reason = check_denied(edited, load_prefixes(deny_path))
                if reason:
                    shown = _plain(edited)
                    print(f"\n{RED}✗ blocked ({reason}):{RESET}\n  {BOLD}{shown}{RESET}")
                    print(f"{DIM}  run it yourself with !{shown}  if you truly mean it{RESET}")
                    record(f"{command} => {edited}", f"blocked: {reason}")
                    return Blocked(reason)
                record(f"{command} => {edited}", "edited")
                return edited
            record(command, "denied")
            return None
        record(command, "denied")
        return None

    return ask_approval


def colorize_diff(diff: str) -> str:
    # The body is page/file content and sits in the same card whose note is
    # sanitised — per line, BEFORE the SGR wrapping, so the wrapping survives.
    out = []
    for line in _plain(diff).splitlines():
        if line.startswith("+++") or line.startswith("---"):
            out.append(f"{BOLD}{line}{RESET}")
        elif line.startswith("+"):
            out.append(f"{GREEN}{line}{RESET}")
        elif line.startswith("-"):
            out.append(f"{RED}{line}{RESET}")
        elif line.startswith("@@"):
            out.append(f"{CYAN}{line}{RESET}")
        else:
            out.append(f"{DIM}{line}{RESET}")
    return "\n".join(out)


# What a terminal reads as an instruction rather than as text (#327). Two
# sanitisers share these pieces and differ in exactly one thing: whether SGR
# (colour) survives. Alternation order matters — the escape-led sequences are
# tried before the lone-control class, so `ESC [ 2 A` is consumed as ONE
# cursor-up and not as an ESC marker followed by the visible text "[2A".
_CSI_SEQ = r"\x1b\[[0-?]*[ -/]*[@-~]"
# SGR proper: numeric params with `;` (and `:` for 38:2::r:g:b). The
# private-parameter forms ending in `m` are NOT colour — ESC[>4;2m re-encodes
# what the owner types at the next [y/N], ESC[?4m makes the terminal REPLY
# into stdin — so `[0-?]` would have let state changes ride in as colour.
_SGR_SEQ = r"\x1b\[[0-9;:]*m"
# OSC / DCS / SOS / PM / APC run to a terminator (BEL, ESC \, or 8-bit ST) and
# are consumed whole — a terminal shows none of an OSC 8 hyperlink's target.
# An UNTERMINATED one is deliberately not matched here: it falls through to
# `_ESC_OTHER`, which removes the introducer and leaves the payload as inert,
# visible text. A real terminal would swallow everything after it; hiding the
# rest of a card is the opposite of what a sanitiser is for.
_STRING_SEQ = r"\x1b[\]PX^_][^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"
# Every other ESC-led form (ESC 7, ESC M reverse-index, ESC ( B charset …).
_ESC_OTHER = r"\x1b[ -/]*[0-~]"
# C1 too (0x80–0x9f): 0x9b IS a CSI on a terminal reading 8-bit controls, so
# stripping only C0 leaves the single-byte form of the escape it removes.
_C0_C1_EXCEPT_TAB_LF = r"[\x00-\x08\x0b-\x1f\x7f-\x9f]"
_C0_C1_EXCEPT_TAB_LF_CR = r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]"
# Unicode format controls that reorder or re-nest rendered text (LRM/RLM, the
# embedding/override/pop set, the isolate set): the same attack on a card as a
# cursor move, in a character class no terminal escapes.
_BIDI_CONTROLS = r"[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]"
# `str.splitlines()` breaks on these two, so an unmarked one turns a single
# diff line into two — `+foo\u2028-bar` painted as an add AND a delete.
_LINE_SEPARATORS = r"[\u2028\u2029]"

_CARD_UNSAFE = re.compile(
    "|".join((_CSI_SEQ, _STRING_SEQ, _ESC_OTHER, _C0_C1_EXCEPT_TAB_LF, _BIDI_CONTROLS,
              _LINE_SEPARATORS))
)
_LIVE_UNSAFE = re.compile(
    "|".join((f"(?P<sgr>{_SGR_SEQ})", _CSI_SEQ, _STRING_SEQ, _ESC_OTHER,
              _C0_C1_EXCEPT_TAB_LF_CR))
)
_REMOVED_MARK = "\N{REPLACEMENT CHARACTER}"


def _plain(text: str) -> str:
    """Card mode: text that cannot repaint the terminal it is printed into.

    For approval-card bodies and model-authored prose — nothing there
    legitimately moves a cursor, so EVERY control goes: C0 except tab and
    newline, C1, escape sequences with their string terminators, the bidi
    controls, and the Unicode line separators `splitlines()` would break on.
    Each becomes a visible marker rather than an instruction
    to the terminal, so a card that had something stripped from it says so.
    CRLF collapses to LF first (a diff of a CRLF file is not an attack); a lone
    CR is one — `rm -rf /\\rls` paints as `ls` — and is marked.
    """
    return _CARD_UNSAFE.sub(_REMOVED_MARK, text.replace("\r\n", "\n"))


def _plain_live(text: str) -> str:
    """Live mode: a command's own output, where colour is expected to survive.

    `ls`, `git`, `rg --color` send SGR on purpose, so `ESC [ … m` is kept
    intact. Everything else a terminal would act on is marked: CSI with any
    other final byte (cursor moves, erases, scroll regions), the OSC/DCS/APC/PM
    /SOS strings (an OSC 8 hyperlink's target goes with it), the remaining
    ESC-led forms, and the lone C0/C1 controls apart from tab, newline and CR.
    CR stays: a line arrives here already split on LF, so CR can only overwrite
    within that one line (progress bars), never reach the lines above it. The
    bidi controls are left alone too — `cat` of a file with real RTL text needs
    them, and live output is not a decision surface.
    """
    return _LIVE_UNSAFE.sub(lambda m: m.group("sgr") or _REMOVED_MARK, text)


def make_write_approver(log, get_intent=None):
    def approve_write(plan) -> bool:
        verb = "delete" if getattr(plan, "remove", False) else "create" if plan.is_new else "edit"
        said = (get_intent() if get_intent else "") or ""
        print_intent(said)
        if plan.rule:
            # A rule is not a file, to the person approving it.
            head = {"Created": "new rule", "Updated": "rule change",
                    "Retired": "retire rule"}.get(plan.rule_verb, "rule")
            print(f"\n{YELLOW}{BOLD}▶ {head}?{RESET} {BOLD}{_plain(str(plan.rule))}{RESET}")
        else:
            print(f"\n{YELLOW}{BOLD}▶ {verb} file?{RESET} {BOLD}{_plain(str(plan.target))}{RESET} "
                  f"{DIM}(+{plan.added} -{plan.removed}){RESET}")
        if plan.note:
            # Above the diff, because for a rule the diff is YAML the owner did
            # not write and the note is what he is actually agreeing to.
            # Sanitised: the note quotes the model's description and the owner's
            # own past prompts (which in a triggered session came from an email),
            # and an escape sequence reaching a terminal can repaint the very
            # approval card it is printed inside. The web card is safe by
            # construction (textContent); a terminal has no such property.
            print(f"{BOLD}{_plain(plan.note)}{RESET}\n")
        if plan.diff.strip():
            print(colorize_diff(plan.diff))
        else:
            print(f"{DIM}(no textual changes){RESET}")
        try:
            answer = input(f"{YELLOW}[y/N]{RESET} ").strip().lower()
        except EOFError:
            answer = ""
        approved = answer in ("y", "yes")
        if log:
            log.command(
                f"{verb} {plan.target}", "approved" if approved else "denied", said,
                asked_by=ASKED_BY_WRITE,
            )
        return approved

    return approve_write


def print_audit(audit: dict) -> None:
    """The import auditor's block (#467 slice 3), apart from the code-computed
    flags above it: aish's headline, then each finding — a model's reading,
    with a quote that is a stranger's text and is printed as such."""
    print(f"{YELLOW}  ◇ auditor — {_plain(str(audit.get('headline', '')))}{RESET}")
    for f in audit.get("findings") or ():
        print(f"{YELLOW}    • {_plain(str(f.get('file', '')))} — "
              f"{_plain(str(f.get('label', '')))}: {_plain(str(f.get('reason', '')))}{RESET}")
        print(f"{DIM}      quoted from the skill: “{_plain(str(f.get('quote', '')))}”{RESET}")


def print_update(update: dict) -> None:
    """An update's own part of the import card (#467 slice 4c): what it
    replaces, the package delta, what is not compared, and a diff per changed
    file. File names and diffs are the publisher's text, so every field goes
    through `_plain` (colorize_diff sanitises the diff per line)."""
    print(f"{YELLOW}  ↻ {_plain(str(update.get('summary', '')))}{RESET}")
    if update.get("changes"):
        print(f"{DIM}  {_plain(str(update['changes']))}{RESET}")
    for line in update.get("packages") or ():
        print(f"{DIM}  • {_plain(str(line))}{RESET}")
    print(f"{DIM}  ({_plain(str(update.get('binaries', '')))}){RESET}")
    for d in update.get("diffs") or ():
        note = f"  ({_plain(str(d.get('note')))})" if d.get("note") else ""
        print(f"\n{CYAN}{BOLD}── {_plain(str(d.get('status', '')))}: "
              f"{_plain(str(d.get('path', '')))}{RESET}{DIM}{note}{RESET}")
        if d.get("diff"):
            print(colorize_diff(str(d["diff"])))


def make_import_approver(log, get_intent=None):
    """Consolidated review for a skill import (#139): the WHOLE skill in one
    decision — name, description, risk flags, and every file's contents — so
    untrusted code is reviewed properly, not rubber-stamped file-by-file.
    With `update` (#467 slice 4c) the same review is of an update: what it
    replaces and a diff of every changed file, then the new files whole."""

    def approve_import(
        name, description, files, skipped, flags, dest, audit=None, update=None
    ) -> bool:
        said = (get_intent() if get_intent else "") or ""
        print_intent(said)
        verb = "update skill" if update else "import skill"
        # Attacker-authored by construction — that is what this review reads.
        # Every field is sanitised, not just the file bodies (#327).
        print(f"\n{YELLOW}{BOLD}▶ {verb}?{RESET} {BOLD}{_plain(str(name))}{RESET}")
        print(f"{DIM}  {_plain(str(description))}{RESET}")
        print(f"{DIM}  → {_plain(str(dest))}  ({len(files)} files){RESET}")
        if update:
            print_update(update)
        if flags:
            print(f"{RED}  ⚠ review closely:{RESET}")
            for flag in flags:
                print(f"{RED}    • {_plain(str(flag))}{RESET}")
        if audit is not None:
            print_audit(audit)
        if skipped:
            print(f"{DIM}  (binary assets skipped: {_plain(', '.join(skipped))}){RESET}")
        for f in files:
            print(f"\n{CYAN}{BOLD}── {_plain(str(f['path']))}{RESET}"
                  f"{DIM}{'  (executable)' if f.get('executable') else ''}{RESET}")
            print(_plain(f["content"]).rstrip("\n"))
        question = "replace it with this version?" if update else "install this skill?"
        try:
            answer = input(f"\n{YELLOW}{question} [y/N]{RESET} ").strip().lower()
        except EOFError:
            answer = ""
        approved = answer in ("y", "yes")
        if log:
            log.command(
                f"{verb} {name}", "approved" if approved else "denied", said,
                asked_by=ASKED_BY_IMPORT,
            )
        return approved

    return approve_import


def scratch_of_current_chat(scratch_dir, log_path) -> Path | None:
    """The agent's scratch folder when it is the one keyed on the chat now
    being written to (`agent.chat_scratch_dir`), else None."""
    scratch = Path(scratch_dir)
    return scratch if scratch.name == Path(log_path).stem else None


def make_tool_approver(log, get_intent=None, get_gate=None, get_offer=None, get_scratch=None):
    """Gate a mutating plugin tool call (issue #141). Reuses the command
    prompt's shape — the tool name + its structured args stand in for a shell
    string — and there is no denylist. CLI stays y/N (the comment/adjust
    verdicts are web-card-only).

    Unlike the three approvers around it, this one is a CHANNEL rather than a
    gate: seven different gates in `agent.py` reach it. So it is the one that
    asks the agent who is holding the card (#295 M3), late-bound exactly as
    `get_intent` is.

    The auto-approvals are the consequence-scoped licences — a mail that can
    reach nobody but the owner (#377), an Obsidian write that can destroy
    nothing he did not opt in (#379) — the same answers `server.py` gives: an
    identical action must not need an approval here and none there, or the
    terminal simply inherits the asymmetry the web one shed. The CLI has no
    unattended origin, so the origin-scoped half of that policy has nothing
    to say here.

    `get_offer` is the agent's own offer for the card being drawn (#467 slice
    2c: "Always for this skill" on a `use_skill` card); with one, the prompt
    gains an `a` answer that chooses it — the terminal cannot supply one."""

    def approve_tool(
        name: str, args: dict, preview: "str | None" = None
    ) -> "bool | Licensed | AlwaysForSkill":
        shown = ", ".join(f"{k}={v!r}" for k, v in args.items())
        said = (get_intent() if get_intent else "") or ""
        # A rule holding the call for the owner is asking HIM: no policy may
        # answer in his place (the same fence as server.approve_tool).
        asked_by_rule = (get_gate() if get_gate else "") == ASKED_BY_RULE
        policy = None if asked_by_rule else (
            recipients.OWNER_ONLY
            if recipients.owner_scoped_send(name, args)
            else vault_writes.owner_opted_write(
                name, args, scratch=get_scratch() if get_scratch is not None else None
            )
        )
        if policy:
            print(f"\n{DIM}✓ auto-approved ({policy}): "
                  f"{_plain(name)}({_plain(shown)}){RESET}")
            if log:
                log.command(
                    f"tool {name}({shown})", f"auto ({policy})", said,
                    asked_by=(get_gate() if get_gate else "") or "",
                )
            return Licensed(policy)
        print_intent(said)
        print(f"\n{YELLOW}{BOLD}▶ run tool?{RESET} {BOLD}{_plain(name)}{RESET}({_plain(shown)})")
        if preview:
            # A plugin wrapper's raw preview stdout, on a mutating tool's card.
            print(f"{DIM}  {_plain(preview)}{RESET}")
        offer = get_offer() if get_offer else None
        if offer is not None:
            print(f"{DIM}  a = approve, and run {_plain(offer.skill)} with no card from now "
                  f"on while its {offer.wire()['files']} reviewed file(s) are unchanged{RESET}")
        options = "[y/N/a(lways for this skill)]" if offer is not None else "[y/N]"
        try:
            answer = input(f"{YELLOW}{options}{RESET} ").strip().lower()
        except EOFError:
            answer = ""
        always = offer is not None and answer == "a"
        approved = answer in ("y", "yes") or always
        if log:
            log.command(
                f"tool {name}({shown})",
                "approved+always-skill" if always else "approved" if approved else "denied",
                said,
                asked_by=(get_gate() if get_gate else "") or "",
            )
        if always:
            return AlwaysForSkill("terminal card")
        return approved

    return approve_tool


def make_read_approver(log, trust_dir=None, get_intent=None):
    """Prompt before an auto-approved read_file touches a secret-bearing path
    or one outside the session roots, so an injected read_file can't silently
    pull keys — or arbitrary files elsewhere on the machine — into context.
    For out-of-root reads, 't' trusts the file's directory for the session
    (via trust_dir, same late binding as make_approver's)."""

    def approve_read(path: str, reason: str = "sensitive") -> bool:
        said = (get_intent() if get_intent else "") or ""
        print_intent(said)
        offer_trust = reason == "outside" and trust_dir is not None
        if reason == "outside":
            print(f"\n{YELLOW}{BOLD}▶ read file outside the project?{RESET} "
                  f"{BOLD}{_plain(path)}{RESET} {DIM}(/cd or /add-dir widens the scope){RESET}")
        else:
            print(f"\n{YELLOW}{BOLD}▶ read sensitive file?{RESET} {BOLD}{_plain(path)}{RESET} "
                  f"{RED}⚠ may contain secrets{RESET}")
        options = "[y/N/t(rust dir)]" if offer_trust else "[y/N]"
        try:
            answer = input(f"{YELLOW}{options}{RESET} ").strip().lower()
        except EOFError:
            answer = ""
        if answer == "t" and offer_trust:
            directory = os.path.dirname(os.path.expanduser(path)) or "."
            print(f"{DIM}  {_plain(trust_dir(directory))}{RESET}")
            if log:
                log.command(
                    f"read {path}", f"approved+trusted:{directory}", said,
                    asked_by=ASKED_BY_READ,
                )
            return True
        approved = answer in ("y", "yes")
        if log:
            log.command(
                f"read {path}", "approved" if approved else "denied", said,
                asked_by=ASKED_BY_READ,
            )
        return approved

    return approve_read


# LiveTimer when interactive; echo prints through it so a line landing while
# the ticker runs erases the ticker frame first instead of gluing onto it.
_timer = None


def echo(text: str) -> None:
    # Chokepoint for progress notes and tool results (#327): card mode, since
    # nothing routed here is a command's live output — that goes through
    # stream_line, which keeps colour.
    lines = _plain(text).splitlines()
    shown = lines[:ECHO_PREVIEW_LINES]
    out = DIM + "\n".join(f"  {line}" for line in shown) + RESET
    if len(lines) > ECHO_PREVIEW_LINES:
        out += f"\n{DIM}  … ({len(lines) - ECHO_PREVIEW_LINES} more lines fed to model){RESET}"
    if _timer is not None:
        _timer.println(out)
    else:
        print(out)


def stream_line(line: str) -> None:
    print(f"{DIM}  {_plain_live(line)}{RESET}")


def print_answer_piece(text: str) -> None:
    """One piece of the streamed final answer, after the chip filter. Card
    mode, per piece: a sequence split across two tokens leaves a lone ESC in
    the first, which is marked, and inert text in the second."""
    print(f"{GREEN}{_plain(text)}{RESET}", end="", flush=True)


class LiveTimer:
    """One dim '✻ label… Ns · ↓ N tokens' line redrawn in place while a phase
    runs.

    start() paints immediately and spawns a ticker thread; stop() joins it and
    erases the line, so the caller may print the moment stop() returns. The
    agent guarantees stop() is called before any prompt or streamed token, and
    feeds add_tokens() as generation chunks arrive.
    """

    TICK_SECS = 0.25

    def __init__(self):
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._label = ""
        self._started = 0.0
        self._tokens = 0

    def _paint(self) -> None:
        secs = int(time.perf_counter() - self._started)
        elapsed = f"{secs}s" if secs < 60 else f"{secs // 60}m{secs % 60:02d}s"
        line = f"✻ {self._label}… {elapsed}"
        if self._tokens:
            line += f" · ↓ {format_tokens(self._tokens)} tokens"
        with self._lock:
            print(f"\r\033[K{DIM}  {line}{RESET}", end="", flush=True)

    def println(self, text: str) -> None:
        """Print a full line while the ticker may be running: erase the
        current ticker frame first so the two never share a line."""
        with self._lock:
            print(f"\r\033[K{text}")

    def start(self, label: str) -> None:
        self.stop()
        self._stop_event.clear()
        self._label = label
        self._started = time.perf_counter()
        self._tokens = 0
        self._paint()

        def tick():
            while not self._stop_event.wait(self.TICK_SECS):
                self._paint()

        self._thread = threading.Thread(target=tick, daemon=True)
        self._thread.start()

    def add_tokens(self, count: int) -> None:
        self._tokens += count

    def note(self, text: str) -> None:
        pass  # the CLI ticker shows phase + timer only; gists are a web thing

    def stop(self) -> None:
        thread = self._thread
        if thread is None:
            return
        self._thread = None
        self._stop_event.set()
        thread.join(timeout=1)
        with self._lock:
            print("\r\033[K", end="", flush=True)


def context_meter(fill: dict | None) -> str:
    """'ctx 34% · 68.0k/200.0k' for the prompt's bottom rule; '~' marks a fill
    estimated from characters (a backend that does not report its reused
    prompt prefix). "" when nothing was measured."""
    if not fill or not fill.get("window") or not fill.get("used"):
        return ""
    raw = fill["used"] / fill["window"] * 100
    pct = "<1%" if 0 < raw < 1 else f"{round(raw)}%"
    mark = "~" if fill.get("basis") == "estimated" else ""
    return (
        f"ctx {mark}{pct} · {mark}{format_tokens(fill['used'])}/{format_tokens(fill['window'])}"
    )


def read_task(cwd: str) -> str:
    """Boxed prompt (rules hugging the input, expanding with multiline entry);
    plain prompt when stdin is piped."""
    home = str(Path.home())
    display = "~" + cwd[len(home):] if cwd.startswith(home) else cwd
    if _box is None:
        return input(f"\naish:{display}> ")
    print()
    return _box.read(display)


def session_row(info: SessionInfo) -> str:
    """Picker row for a session: when, size, model (if recorded), title."""
    model = f" · {info.model}" if info.model else ""
    return f"{info.when} · {info.count:>3} msgs{model} · {info.title}"


def print_sources(agent) -> None:
    """Dim list of the pages the answer was based on (web tasks only)."""
    sources = getattr(agent, "task_sources", [])
    if not sources:
        return
    print(f"{DIM}Sources:{RESET}")
    for source in sources:
        title = source.get("title")
        line = f"{title} — {source['url']}" if title else source["url"]
        print(f"{DIM}  ↳ {_plain(line)}{RESET}")


def resolve_chip_selection(task: str, chips: list[tuple[str, str]]) -> str:
    """A bare number picks the matching quick-reply chip's answer text; any
    other input (including an out-of-range number, or when no menu is pending)
    is returned unchanged as a normal message (#167)."""
    if chips and task.isdigit() and 1 <= int(task) <= len(chips):
        return chips[int(task) - 1][1]
    return task


def print_chip_menu(chips: list[tuple[str, str]]) -> None:
    """Numbered list of quick-reply chips under an answer; the user selects one
    by typing its number at the next prompt (#167)."""
    if not chips:
        return
    print(f"{DIM}Quick replies (type a number to send):{RESET}")
    for i, (label, _reply) in enumerate(chips, 1):
        print(f"{DIM}  {i}.{RESET} {_plain(label)}")


def learning_chip_after(
    agent, logref: LogRef, span_start: int, task: str, *, one_shot: bool = False
) -> bool:
    """The learning detector at a terminal answer (#446): it reads back what
    the task wrote from `span_start`, writes its `learning` record, and says
    whether "Save this as a lesson?" joins the quick-reply menu. Every task the
    terminal runs was typed by the person at it, so it is always owner-sent."""
    return learning.at_answer(
        logref.log.path,
        span_start,
        int(getattr(getattr(agent, "inner", agent), "_turn", 0) or 0),
        logref.step,
        owner_sent=True,
        learn_task=learning.is_learn_prompt(task),
        one_shot=one_shot,
    )


def print_answer_images(agent, answer: str) -> None:
    """Show local images the answer references (![alt](/abs/path.png))
    inline, in terminals that support it (iTerm2, kitty protocol). Elsewhere
    this is a no-op — the path in the answer text is the fallback."""
    protocol = term_image.supports_images()
    if not protocol:
        return
    # The workspace boundary, not roots: show_image stores pictures in aish's own
    # media dir, which is readable but deliberately not a user-granted root (#188).
    for path in term_image.local_image_paths(answer, agent.workspace_roots()):
        term_image.emit(path, protocol)


def replay_history(messages: list[dict]) -> list[tuple[str, str]]:
    """Print a loaded conversation so the user sees what they resumed, and
    return the quick-reply chips still pending from the final answer (#167):
    a resumed session must offer the last turn's chips just like a live one,
    and its chip link syntax is stripped from the printed body, never shown raw.
    A trailing user turn consumes the chips, so it resets them to empty."""
    pending: list[tuple[str, str]] = []
    for message in messages:
        role = message.get("role")
        content = (message.get("content") or "").strip()
        if not content:
            continue
        if role == "user":
            pending = []
            # A turn that carried attachments has a line per file appended to it
            # FOR THE MODEL. Resuming a web session in the terminal printed those
            # back as if the user had typed them, absolute uploads path and all —
            # so show what was typed, and name the files as files.
            typed = _plain(strip_attachment_notes(content))
            files = [_plain(name) for name in attachment_names(content)]
            if files:
                typed = f"{typed} {DIM}[{', '.join(files)}]{RESET}" if typed \
                    else f"{DIM}[{', '.join(files)}]{RESET}"
            print(f"\n{BOLD}❯{RESET} {typed}")
        elif role == "assistant":
            content, pending = parse_reply_chips(content)
            print(f"{GREEN}{_plain(content)}{RESET}")
        else:
            lines = _plain(content).splitlines()
            print(DIM + "\n".join(f"  {line}" for line in lines[:REPLAY_TOOL_LINES]) + RESET)
            if len(lines) > REPLAY_TOOL_LINES:
                print(f"{DIM}  … ({len(lines) - REPLAY_TOOL_LINES} more lines){RESET}")
    print_chip_menu(pending)
    return pending


CATALOG_TTL = datetime.timedelta(hours=24)
CATALOG_FETCH_WAIT = 3.0  # seconds the picker will wait for provider APIs
# How soon a configured provider that the cached catalog LACKS is asked again.
CATALOG_RETRY = datetime.timedelta(minutes=10)


def cloud_model_catalog(state_dir: Path) -> dict[str, list[str]]:
    """{provider: [model ids]} from the providers' list endpoints, for every
    provider with credentials. Fetches run in parallel with a hard wait cap
    (a slow provider is just absent this time) and land in a 24h disk cache
    so the picker usually opens instantly.

    "Absent this time" must stay true: the cache is written when ANY provider
    answered, so one slow reply used to hide that provider's whole catalog for
    the cache's day (#412). A configured provider the cache lacks is asked
    again — alone, merged into the rest — at most every `CATALOG_RETRY`."""
    cache_path = state_dir / "cloud-models.json"
    configured = _configured_providers()
    now = datetime.datetime.now()
    kept: dict[str, list[str]] = {}
    kept_since: datetime.datetime | None = None
    missing: list[str] = []
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        fetched = datetime.datetime.fromisoformat(cached["fetched"])
        # A provider set up since the fetch (a new key, a local address) would
        # otherwise stay out of the picker until the cache expired a day later.
        if now - fetched < CATALOG_TTL and cached.get("configured") == configured:
            kept, kept_since = cached["models"], fetched
            missing = [name for name in configured if name not in kept]
            checked = datetime.datetime.fromisoformat(cached.get("checked", cached["fetched"]))
            if not missing or now - checked < CATALOG_RETRY:
                return kept
    except (OSError, ValueError, KeyError):
        pass

    wanted = missing if kept_since is not None else list(backends.PROVIDERS)
    catalog = {**kept, **_fetch_catalogs(wanted)}
    if catalog:
        try:
            state_dir.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(
                json.dumps(
                    {
                        # The day's clock runs from the FULL fetch; a retry of
                        # the missing ones only moves `checked`.
                        "fetched": (kept_since or now).isoformat(),
                        "checked": now.isoformat(),
                        "configured": configured,
                        "models": catalog,
                    }
                ),
                encoding="utf-8",
            )
        except OSError:
            pass
    return catalog


def _fetch_catalogs(names: list[str]) -> dict[str, list[str]]:
    """Each named provider's model ids, fetched in parallel; whoever has not
    answered within `CATALOG_FETCH_WAIT`, or failed, is simply absent."""
    results: dict[str, list[str]] = {}

    def fetch(name: str) -> None:
        try:
            ids = backends.list_models(name)
        except Exception:
            return
        if ids:
            results[name] = ids

    threads = [threading.Thread(target=fetch, args=(name,), daemon=True) for name in names]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + CATALOG_FETCH_WAIT
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    return dict(results)


def _configured_providers() -> list[str]:
    """Providers that are set up: the API key's variable is set, or for
    `local:` an address resolves (`backends.local_url`; its key is optional)."""
    configured = [
        name for name, provider in backends.PROVIDERS.items()
        if name != backends.LOCAL and os.environ.get(provider.env_key, "").strip()
    ]
    try:
        if backends.local_url():
            configured.append(backends.LOCAL)
    except backends.BackendError:
        pass  # unreadable config: not set up here; make_chat says why when chosen
    return sorted(configured)


def available_models(agent, state_dir: Path | None = None) -> list[tuple[str, str]]:
    """(name, description) pairs for the /model picker: installed Ollama
    models, the cloud providers, and — when credentials + network allow —
    each provider's actual model catalog. Ollama being down just hides the
    local ones."""
    provider_now = getattr(agent, "provider", "ollama")
    models = []
    try:
        import ollama

        listed = ollama.list().models
    except Exception:
        listed = []
    ollama_host = _ollama_host() if listed else ""
    for m in listed:
        name = getattr(m, "model", None)
        if not name:
            continue
        size = (getattr(m, "size", 0) or 0) / 1e9
        current = " · current" if provider_now == "ollama" and agent.model == name else ""
        models.append((name, f"{ollama_host} · Ollama · {size:.0f} GB{current}"))
    catalog = cloud_model_catalog(state_dir) if state_dir is not None else {}
    # A local server that lists exactly one model serves exactly that one (mi's
    # failfast lists only what it was started with), so the bare `local` row and
    # mlx-lm's alias for it name the same model as that one catalog row.
    served = catalog.get(backends.LOCAL, [])
    one_served = served[0] if len(served) == 1 else None
    for pname, provider in backends.PROVIDERS.items():
        if pname == backends.LOCAL and one_served:
            continue
        current = " · current" if provider_now == pname else ""
        if pname == backends.LOCAL:
            default = "the model it was started with"
        else:
            default = f"default {provider.default_model}"
        models.append((pname, f"{_where(pname)} · {default}{current}"))
    models.append(("claude-max", "cloud · Claude subscription (restart to switch)"))
    for pname, ids in catalog.items():
        label = PROVIDER_LABELS.get(pname, pname)
        for model_id in ids:
            chosen = {model_id}
            if pname == backends.LOCAL and model_id == one_served:
                chosen.add(backends.PROVIDERS[pname].default_model)
            current = " · current" if provider_now == pname and agent.model in chosen else ""
            models.append((f"{pname}:{model_id}", f"{_where(pname)} · {label}{current}"))
    return models


def _ollama_host() -> str:
    """The machine the Ollama rows run on: OLLAMA_HOST's host when it names
    another one (the ollama client honours the variable), else this one."""
    configured = os.environ.get("OLLAMA_HOST", "").strip()
    if configured:
        target = configured if "://" in configured else f"http://{configured}"
        host = urllib.parse.urlsplit(target).hostname
        if host and host not in {"localhost", "127.0.0.1", "0.0.0.0", "::1"}:
            return host
    return socket.gethostname().split(".")[0]


def picker_spelling(spec: str, models: list[tuple[str, str]]) -> str:
    """`spec` as the picker's rows spell it: provider-prefixed (Ollama names
    bare), and mlx-lm's `default_model` alias as the one model the local server
    lists, since the picker shows only that row for both."""
    if spec.startswith("claude-max"):
        return spec
    provider, name = backends.parse_model(spec)
    spelled = name if provider == "ollama" else f"{provider}:{name}"
    alias = f"{backends.LOCAL}:{backends.PROVIDERS[backends.LOCAL].default_model}"
    served = [row for row, _ in models if row.startswith(f"{backends.LOCAL}:")]
    return served[0] if spelled == alias and len(served) == 1 else spelled


RECENT_MODELS = 5  # rows in the picker's Recent section


def recent_models(
    used: Iterable[str],
    models: list[tuple[str, str]],
    current: str,
    limit: int = RECENT_MODELS,
) -> list[tuple[str, str]]:
    """The picker's Recent rows (#412): `used` models (most recent first) minus
    the current one and those a tap plainly could not switch to.

    A provider's model (`gemini`, `local:<id>`, …) counts when that provider is
    configured — whether or not the catalog listed the id this time, since the
    catalog is the only way those ids reach `models` and one slow fetch leaves
    them out, while `make_chat` builds the id either way. A bare provider name
    is spelled out as its default model, so it is one model, not two. An Ollama
    name counts only when listed (unlisted means gone, or Ollama down), and
    claude-max never: the web cannot switch to it without a restart."""
    listed = dict(models)
    configured = set(_configured_providers())
    current = picker_spelling(current, models)
    recent: list[tuple[str, str]] = []
    seen: set[str] = set()
    for spec in used:
        if spec.startswith("claude-max"):
            continue
        provider, name = backends.parse_model(spec)
        spec = picker_spelling(spec, models)
        if spec == current or spec in seen:
            continue
        seen.add(spec)
        if provider == "ollama":
            if spec in listed:
                recent.append((spec, listed[spec]))
        elif provider in configured:
            label = PROVIDER_LABELS.get(provider, provider)
            recent.append((spec, listed.get(spec, f"{_where(provider)} · {label}")))
        if len(recent) >= limit:
            break  # `used` is lazy: stop before it parses another chat's log
    return recent


RUNS_HERE = frozenset({"ollama", backends.LOCAL})
TOGGLE_SCAN = 50  # switchable recent models the local/cloud toggle looks through


def runs_locally(spec: str) -> bool:
    """Whether a model spec runs on the owner's own hardware (Ollama, or the
    `local:` server) rather than a cloud provider's."""
    if spec.startswith("claude-max"):
        return False
    return backends.parse_model(spec)[0] in RUNS_HERE


def last_model_elsewhere(
    used: Iterable[str], models: list[tuple[str, str]], current: str
) -> str | None:
    """The local/cloud toggle's target: the most recently used model on the
    OTHER side of `current` — cloud when it runs locally, local when it does
    not. Drawn from the picker's own Recent rules, so it never names a model
    the picker could not switch to; None when no chat has used one."""
    want_local = not runs_locally(current)
    for spec, _ in recent_models(used, models, current, limit=TOGGLE_SCAN):
        if runs_locally(spec) == want_local:
            return spec
    return None


def _where(provider_name: str) -> str:
    """The picker's first word for a provider: whose machine the chat goes to."""
    provider = backends.PROVIDERS.get(provider_name)
    if provider is None or provider.cloud:
        return "cloud"
    try:
        url = backends.local_url() if provider_name == backends.LOCAL else ""
    except backends.BackendError:
        url = ""
    host = urllib.parse.urlsplit(url).hostname if url else None
    return f"your server {host}" if host else "your server"


def rank_models(models: list[tuple[str, str]], query: str) -> list[tuple[str, str]]:
    """Deterministic picker ranking: exact name, name prefix, substring in
    name or description, then fuzzy name similarity. Ties keep list order.

    Multi-word queries match per word ("gem pro" finds gemini-3.5-pro),
    and each word may be a typo (fuzzy against the name/description
    tokens). A query that itself names a cloud model (provider:model)
    becomes a selectable row on top — the static list can't enumerate
    provider catalogs, so the exact string the user typed is the offer."""
    query_cf = " ".join(query.split()).casefold()
    if not query_cf:
        return models
    words = query_cf.split()
    ranked = []
    raw = query.strip()
    provider, sep, rest = raw.partition(":")
    provider = provider.casefold()
    if sep and rest and (provider in backends.PROVIDERS or provider == "claude-max"):
        label = PROVIDER_LABELS.get(provider, provider)
        ranked.append(
            (6, (f"{provider}:{rest}", f"{_where(provider)} · {label} · this exact model"))
        )
    for model in models:
        name_cf = model[0].casefold()
        hay = f"{name_cf} {model[1].casefold()}"
        if name_cf == query_cf:
            score = 5
        elif name_cf.startswith(query_cf):
            score = 4
        elif query_cf in hay:
            score = 3
        elif all(word in hay for word in words):
            score = 2
        else:
            tokens = frozenset(re.split(r"[^a-z0-9]+", hay)) - {""}
            if all(
                difflib.get_close_matches(word, tokens, n=1, cutoff=0.75) for word in words
            ) or difflib.SequenceMatcher(None, query_cf, name_cf).ratio() >= 0.55:
                score = 1
            else:
                continue
        ranked.append((score, model))
    ranked.sort(key=lambda pair: -pair[0])
    return [model for _, model in ranked]


def switch_model(agent, arg: str, saving: bool = False) -> bool:
    """Point the running agent at another model/backend. Returns True on
    success (so /model --save only persists a model that actually loaded)."""
    crossing_max = arg.startswith("claude-max") or (
        getattr(agent, "provider", "ollama") == "claude-max"
    )
    if crossing_max:
        print(f"{DIM}claude-max runs a different agent loop — restart aish "
              f"(aish --model {arg}) to switch{RESET}")
        return False
    try:
        chat, provider, name = backends.make_chat(arg)
    except backends.BackendError as exc:
        print(f"{RED}{exc}{RESET}")
        return False
    agent.chat = chat
    agent.model = name
    agent.provider = provider
    # No "restart to refresh" note: the system prompt's identity is the SLOT,
    # filled from these attributes at the next task's rebuild.
    if saving:
        print(f"{DIM}model switched to {arg}{RESET}")
    else:
        print(f"{DIM}model switched to {arg} (this chat — /model --save "
              f"makes it the startup default){RESET}")
    return True


def model_spec(agent) -> str:
    """The --model string that recreates the agent's current model, e.g.
    'qwen3:8b' (Ollama is the unprefixed default) or 'gemini:gemini-3.5-pro'."""
    provider = getattr(agent, "provider", "ollama")
    if provider == "ollama":
        return agent.model
    return f"{provider}:{agent.model}" if agent.model else provider


def save_default_model(config_path: Path, spec: str) -> str | None:
    """Persist `model = spec` as the startup default; returns an error string
    or None on success.

    The config is hand-edited TOML, so no TOML writer (it would drop comments):
    only the one top-level `model = ...` line is replaced in place, or inserted
    before the first [table] header. The result is re-parsed before writing so
    a bad edit can never corrupt the config."""
    try:
        text = config_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    except OSError as exc:
        return f"cannot read {config_path}: {exc}"
    lines = text.splitlines()
    new_line = f'model = "{spec}"'
    top_level_end = next(
        (i for i, line in enumerate(lines) if line.lstrip().startswith("[")), len(lines)
    )
    for i in range(top_level_end):
        if re.match(r"\s*model\s*=", lines[i]):
            lines[i] = new_line
            break
    else:
        lines.insert(top_level_end, new_line)
    new_text = "\n".join(lines) + "\n"
    try:
        parsed = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as exc:
        return f"refusing to write {config_path}: edit would produce invalid TOML ({exc})"
    if parsed.get("model") != spec:
        return f"refusing to write {config_path}: model name {spec!r} does not survive TOML"
    try:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = config_path.with_name(config_path.name + ".tmp")
        tmp_path.write_text(new_text, encoding="utf-8")
        tmp_path.replace(config_path)
    except OSError as exc:
        return f"cannot write {config_path}: {exc}"
    return None


def parse_learn(task: str, lessons_path=None) -> str | None:
    """/learn [hint] → the distillation prompt (run as a normal task so
    recall and diff approvals apply); None for any other slash input.
    Unambiguous prefixes resolve, matching handle_slash (/lea → /learn)."""
    verb = task.split()[0].lower()
    if verb != "/learn":
        matches = [c for c in SLASH_COMMANDS if c.startswith(verb)]
        if matches != ["/learn"]:
            return None
    return learn_prompt(task.partition(" ")[2], lessons_path)


def parse_feedback(task: str, block_flow: bool = False, attachments: bool = False) -> str | None:
    """/feedback [details] → the feedback-flow prompt (run as a normal task so
    the gh_issue skill, chips, and approval gate all apply); None for any other
    slash input. Unambiguous prefixes resolve, matching handle_slash. block_flow
    (web, text-only) selects the backend-owned `aish-issue` block flow (#110);
    the CLI leaves it False so the model files the issue through the gate.
    attachments (web) adds the public-upload consent rules to the classic
    prompt — the draft lists the assets for confirm/deselect (#130)."""
    verb = task.split()[0].lower()
    if verb != "/feedback":
        matches = [c for c in SLASH_COMMANDS if c.startswith(verb)]
        if matches != ["/feedback"]:
            return None
    return feedback_prompt(
        task.partition(" ")[2], block_flow=block_flow, attachments=attachments
    )


def pick_session(state_dir: Path, arg: str, exclude: set, verb: str) -> SessionInfo | None:
    """Session selection shared by /resume and /delete, so both mean the same
    thing by construction: a live-filter picker when interactive, a one-shot
    numbered flow for `<n>` arguments or piped input. Returns the chosen
    session, or None after printing why (nothing to pick / cancelled)."""
    if not arg.isdigit() and _box is not None:
        # Interactive: live-filter picker — typing re-ranks, Enter selects.
        entries = SessionLog.load_entries(state_dir, exclude=exclude)
        if not entries:
            print(f"{DIM}no earlier chat to {verb}{RESET}")
            return None
        selected = _box.pick(
            lambda query: SessionLog.rank(entries, query),
            initial=arg,
            render=session_row,
        )
        if selected is None:
            print(f"{DIM}cancelled{RESET}")
        return selected

    # `<n>` argument, or no TTY (pipes/scripts): one-shot numbered flow.
    searching = bool(arg) and not arg.isdigit()
    if searching:
        sessions = SessionLog.search_sessions(state_dir, arg, exclude=exclude)
        if not sessions:
            print(f"{DIM}no chat matches '{arg}'{RESET}")
            return None
    else:
        sessions = SessionLog.list_sessions(state_dir, exclude=exclude)
        if not sessions:
            print(f"{DIM}no earlier chat to {verb}{RESET}")
            return None

    if arg.isdigit():
        choice = int(arg)
    elif len(sessions) == 1:
        choice = 1
    else:
        default = "best match" if searching else "latest"
        for i, info in enumerate(sessions, 1):
            row = session_row(info)
            head, _, title = row.rpartition(" · ")
            print(f"{DIM}{i:>3}. {head} ·{RESET} {title}")
        try:
            answer = input(
                f"{YELLOW}{verb} which?{RESET} [1={default}] (number, q=cancel) "
            ).strip().lower()
        except EOFError:
            answer = "q"
        if answer in ("q", "quit"):
            print(f"{DIM}cancelled{RESET}")
            return None
        choice = int(answer) if answer.isdigit() else 1
    if not 1 <= choice <= len(sessions):
        print(f"{DIM}no such chat number{RESET}")
        return None
    return sessions[choice - 1]


def print_aliases(agent: "Agent | ClaudeMaxAgent") -> None:
    entries = agent.aliases
    if not entries:
        print(f"{DIM}no aliases — add an [aliases] table to config.toml, or "
              f"run /aliases import{RESET}")
        return
    width = max(len(name) for name in entries)
    for name in sorted(entries):
        print(f"  {CYAN}{name:<{width}}{RESET}  {DIM}{entries[name]}{RESET}")


def import_aliases(agent: "Agent | ClaudeMaxAgent", config_path: Path | None) -> None:
    """Pull the user's real zsh aliases into config + the live agent, keeping
    every existing entry (theirs always wins — imports only ADD)."""
    if config_path is None:
        print(f"{RED}no config path available — cannot import{RESET}")
        return
    imported = aliases.sanitize(aliases.import_from_zsh())
    if not imported:
        print(f"{DIM}nothing imported (zsh returned no parseable aliases){RESET}")
        return
    current = agent.aliases
    new = {name: value for name, value in imported.items() if name not in current}
    if not new:
        print(f"{DIM}all {len(imported)} zsh aliases are already defined — nothing "
              f"to add{RESET}")
        return
    try:
        text = config_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    except OSError as exc:
        print(f"{RED}cannot read {config_path}: {exc}{RESET}")
        return
    merged = aliases.merge_into_config_text(text, new)
    try:
        tomllib.loads(merged)  # never write a config we can't read back
    except tomllib.TOMLDecodeError as exc:
        print(f"{RED}refusing to write {config_path}: edit would produce invalid "
              f"TOML ({exc}){RESET}")
        return
    try:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = config_path.with_name(config_path.name + ".tmp")
        tmp_path.write_text(merged, encoding="utf-8")
        tmp_path.replace(config_path)
    except OSError as exc:
        print(f"{RED}cannot write {config_path}: {exc}{RESET}")
        return
    current.update(new)  # live, no restart needed
    print(f"{DIM}imported {len(new)} alias(es) into {config_path}:{RESET}")
    for name in sorted(new):
        print(f"  {CYAN}{name}{RESET}  {DIM}{new[name]}{RESET}")


def handle_slash(
    task: str,
    agent: "Agent | ClaudeMaxAgent",
    logref: LogRef,
    state_dir: Path,
    config_path: Path | None = None,
    chips_out: list[tuple[str, str]] | None = None,
) -> str:
    """Dispatch a /command; returns 'exit' or 'handled'. Unambiguous
    prefixes resolve (/res → /resume); ambiguous ones list the options.
    A /resume fills chips_out with the resumed session's pending quick-reply
    chips (#167) so the REPL loop can offer them, like a live answer."""
    command = task.split()[0].lower()
    if command not in SLASH_COMMANDS:
        matches = [c for c in SLASH_COMMANDS if c.startswith(command)]
        if len(matches) == 1:
            command = matches[0]
        elif matches:
            print(f"{DIM}ambiguous — did you mean {' or '.join(matches)}?{RESET}")
            return "handled"
    if command in ("/quit", "/exit"):
        return "exit"
    if command in ("/new", "/clear"):
        agent.reset()
        # A new chat is a new session, and trusted dirs are session property
        # (#176): it starts with only the current directory in scope. The dirs
        # the previous chat trusted (/add-dir, or "trust this directory"
        # answered at a prompt) belong to that chat and stay with it. cwd is
        # kept — you are still in that directory in this terminal.
        agent.restore_workspace(agent.cwd, [])
        logref.log = SessionLog.new(state_dir)
        logref.model(model_spec(agent))
        print("\033[2J\033[3J\033[H", end="")  # clear screen + scrollback
        print(banner(f"fresh conversation — {logref.log.path.name}"))
        return "handled"
    if command == "/resume":
        parts = task.split(maxsplit=1)
        arg = parts[1].strip() if len(parts) > 1 else ""
        selected = pick_session(state_dir, arg, {logref.log.path}, "resume")
        if selected is None:
            return "handled"
        # Resume SWITCHES this REPL to that session — the same thing `aish
        # --resume` and the web drawer mean by the word. It used to merge the
        # picked history into the current chat AND copy its messages into the
        # current log, which silently grafted one conversation onto another and
        # left a triggered session's mail thread sitting in an unrelated chat.
        messages, recorded_spec, *_ = SessionLog._parse(selected.path)
        agent.reset()
        agent.load_history(messages)
        logref.log = SessionLog(selected.path)  # keep writing where the chat lives
        # Continue on the model the session last used, like the web's cold open;
        # a model that no longer loads leaves the current one in place.
        if recorded_spec and recorded_spec != model_spec(agent):
            switch_model(agent, recorded_spec)
        logref.model(model_spec(agent))
        # …and in the workspace it left off in (issue #94), not the one the
        # session we just left happened to be sitting in. restore_workspace is
        # authoritative (#176): this REPL reuses one live Agent across the
        # switch, so the roots must become exactly the resumed session's own —
        # its recorded cwd (or the launch dir) plus the dirs it trusted, with
        # the previous chat's /add-dir grants left behind.
        restored_cwd, trusted = SessionLog.restore_state(selected.path)
        agent.restore_workspace(restored_cwd, trusted)
        agent.resume_turns(SessionLog.last_turn(selected.path))
        # ...and what this chat has already opened, so the link rule does
        # not send the model back to re-read pages that are in the
        # transcript it just resumed (#267).
        agent.restore_opened_links(SessionLog.calls_that_ran(selected.path))
        print(f"{DIM}resumed {len(messages)} messages from {selected.path.name}:{RESET}")
        chips = replay_history(messages)
        if chips_out is not None:
            chips_out[:] = chips
        return "handled"
    if command == "/delete":
        parts = task.split(maxsplit=1)
        arg = parts[1].strip() if len(parts) > 1 else ""
        # The current session is mid-append (its file handle is open) and is
        # excluded outright — /new first, then delete the old one.
        selected = pick_session(state_dir, arg, {logref.log.path}, "delete")
        if selected is None:
            return "handled"
        try:
            answer = input(
                f"{YELLOW}delete '{selected.title}' ({selected.count} msgs)?{RESET} "
                f"its history and audit log move to the trash for "
                f"{TRASH_MAX_AGE_S // 86400} days [y/N] "
            ).strip().lower()
        except EOFError:
            answer = "n"
        if answer not in ("y", "yes"):
            print(f"{DIM}cancelled{RESET}")
            return "handled"
        # The same move the web makes, from the same helper (#177) — one
        # implementation, or the two surfaces mean different things by delete.
        if trash_session(state_dir, selected.path) is None:
            print(f"{RED}cannot delete {selected.path.name}: its log file would not move{RESET}")
            return "handled"
        # The chat's evidence goes with it (#352): the chat is the only owner
        # of its directory in the per-chat store, and the trash holds the
        # conversation, not the whole footprint (see session.py).
        turns.delete_chat(state_dir, selected.path)
        # So do its skill runs (#467 slice 2c) and its scratch — the web
        # always removed the scratch here and this surface never did. The one
        # exception is the scratch this REPL's own Agent still writes to: it
        # is keyed on the log the Agent was built with, which /new and
        # /resume do not move, so the chat it was built for can be deleted
        # from under it. That folder is left for the web server's orphan
        # sweep at its next start.
        remove_chat_skill_runs(state_dir, selected.path)
        remove_chat_subagent_runs(state_dir, selected.path)
        remove_chat_workspaces(state_dir, selected.path)
        if chat_scratch_dir(state_dir, selected.path).resolve() != agent.scratch_dir:
            remove_chat_scratch(state_dir, selected.path)
        print(
            f"{DIM}deleted {selected.path.name} — put it back with "
            f"'aish trash restore {selected.path.name}'{RESET}"
        )
        return "handled"
    if command == "/objective":
        show_or_edit_objective(task, logref)
        return "handled"
    if command == "/plan":
        show_or_change_plan(task, logref)
        return "handled"
    if command == "/tasks":
        show_or_change_tasks(task, state_dir)
        return "handled"
    if command == "/runs":
        show_runs(state_dir)
        return "handled"
    if command == "/who":
        print(entities.who_text(task.partition(" ")[2].strip()))
        return "handled"
    if command == "/memory":
        q = task.partition(" ")[2].strip()
        try:
            idx = context_index.ContextIndex(state_dir / "context.db")
            idx.sync(agent.cwd)
            rows = idx.search(q, limit=25) if q else idx.list_entries(limit=25)
            counts = idx.summary()
        except sqlite3.Error as exc:
            print(f"{RED}memory index unavailable: {exc}{RESET}")
            return "handled"
        print(
            f"{DIM}context index: {counts['total_active']} active "
            f"({counts['pinned']} pinned, {counts['memory']} memory, "
            f"{counts['skills']} skills, {counts['entities']} entities, "
            f"{counts['stale']} stale/expiring){RESET}"
        )
        for row in rows:
            flags = []
            if row.pinned:
                flags.append("pinned")
            if row.stale:
                flags.append("stale")
            if row.expiring_soon:
                flags.append("expiring")
            if row.tainted:
                flags.append("outside")
            tag = f" [{' '.join(flags)}]" if flags else ""
            print(f"  {CYAN}{row.key}{RESET}{tag} — {row.description[:100]}")
        return "handled"
    if command == "/compact":
        max_chars = max(
            compaction.MIN_COMPACT_CHARS,
            int(getattr(agent, "num_ctx", 32_768)) * CHARS_PER_TOKEN_BUDGET // 4,
        )
        try:
            compacted = compaction.compact_chat(
                state_dir, logref.log.path, max_chars=max_chars
            )
        except compaction.CompactionError as exc:
            print(f"{RED}cannot compact: {exc}{RESET}")
            return "handled"
        messages, recorded_spec, *_ = SessionLog._parse(compacted.new_path)
        agent.reset()
        agent.load_history(messages)
        logref.log.close()
        logref.log = SessionLog(compacted.new_path)
        if recorded_spec and recorded_spec != model_spec(agent):
            switch_model(agent, recorded_spec)
        logref.model(model_spec(agent))
        restored_cwd, trusted = SessionLog.restore_state(compacted.new_path)
        agent.restore_workspace(restored_cwd, trusted)
        agent.resume_turns(SessionLog.last_turn(compacted.new_path))
        if chips_out is not None:
            chips_out[:] = []
        print(
            f"{DIM}compacted into {compacted.new_path.name} "
            f"(kept {compacted.kept_turns} turn(s), dropped {compacted.dropped_turns}; "
            f"seed {compacted.seed_chars:,} chars){RESET}"
        )
        return "handled"
    if command == "/mail":
        show_mail(task, state_dir)
        return "handled"
    if command == "/rename":
        parts = task.split(maxsplit=1)
        title = parts[1].strip() if len(parts) > 1 else ""
        if not title:
            print(f"{DIM}usage: /rename <new title> — gives this chat a custom name{RESET}")
            return "handled"
        logref.set_title(title)
        print(f"{DIM}renamed to '{title}'{RESET}")
        return "handled"
    if command == "/model":
        parts = task.split()[1:]
        save = "--save" in parts
        names = [p for p in parts if not p.startswith("-")]
        unknown = [p for p in parts if p.startswith("-") and p != "--save"]
        if unknown or len(names) > 1:
            print(f"{RED}usage: /model [name] [--save]{RESET}")
            return "handled"
        if names:
            if not switch_model(agent, names[0], saving=save):
                return "handled"
            logref.model(model_spec(agent))
        elif not save:
            if _box is not None:
                # Interactive: same live-filter picker as /resume, over models.
                models = available_models(agent, state_dir)
                selected = _box.pick(
                    lambda query: rank_models(models, query),
                    render=lambda model: f"{model[0]:<28} {model[1]}",
                )
                if selected is None:
                    print(f"{DIM}cancelled — still on {agent.model}{RESET}")
                elif switch_model(agent, selected[0]):
                    logref.model(model_spec(agent))
            else:
                print(f"{DIM}current model: {agent.model} — /model <name> to switch "
                      f"('ollama list' shows local models; gemini:/openai: for cloud; "
                      f"local:<m> for your own server at {backends.LOCAL_URL_WHERE}); "
                      f"--save makes it the startup default{RESET}")
            return "handled"
        if save:
            if config_path is None:
                print(f"{RED}no config path available — cannot save{RESET}")
                return "handled"
            spec = model_spec(agent)
            error = save_default_model(config_path, spec)
            if error:
                print(f"{RED}{error}{RESET}")
            else:
                print(f"{DIM}saved {spec} as the startup default ({config_path}){RESET}")
                if os.environ.get("AISH_MODEL"):
                    print(f"{YELLOW}note: $AISH_MODEL is set and overrides the config "
                          f"at startup — unset it for the saved default to apply{RESET}")
        return "handled"
    if command == "/cd":
        parts = task.split(maxsplit=1)
        if len(parts) < 2:
            roots = ", ".join(str(r) for r in agent.roots)
            print(f"{DIM}cwd: {agent.cwd} · roots: {roots} — /cd <dir> moves both{RESET}")
            return "handled"
        result = agent.rebase(parts[1].strip())  # ERROR case still echoes itself
        if not result.startswith("ERROR"):
            print(f"{DIM}→ working directory: {agent.cwd}{RESET}")
        return "handled"
    if command in ("/add-dir", "/dir-add"):
        parts = task.split(maxsplit=1)
        if len(parts) < 2:
            for root in agent.roots:
                print(f"{DIM}  root: {root}{RESET}")
            print(f"{DIM}/add-dir <dir> allows auto-approved work there too{RESET}")
            return "handled"
        result = agent.add_root(parts[1].strip())
        color = RED if result.startswith("ERROR") else DIM
        print(f"{color}{result}{RESET}")
        return "handled"
    if command == "/aliases":
        arg = task.partition(" ")[2].strip().lower()
        if arg in ("import", "import-zsh"):
            import_aliases(agent, config_path)
        elif arg:
            print(f"{DIM}usage: /aliases (list) or /aliases import{RESET}")
        else:
            print_aliases(agent)
        return "handled"
    if command == "/browser":
        print(browser.command(task.partition(" ")[2].strip()))
        return "handled"
    if command == "/jobs":
        print(f"{DIM}{tools.jobs_table()}{RESET}")
        return "handled"
    if command in ("/chat", "/session"):
        # Just the path (+ a message count), never the raw audit trail: the log
        # can be huge, and it's a local file the user greps/tails themselves.
        # The command is about the CHAT; what it prints is the FILE, and the
        # line says both rather than pretending the file is the chat (#260).
        path = logref.log.path
        count = len(SessionLog.load_messages(path)) if path.exists() else 0
        print(f"{DIM}this chat's log: {path}{RESET}")
        print(f"{DIM}{count} message(s){RESET}")
        return "handled"
    if command == "/help":
        print(SLASH_HELP)
        return "handled"
    print(f"{DIM}unknown command {command} — try /help{RESET}")
    return "handled"


def default_lessons() -> Path:
    """Call-time, through the one config-home knob — same reason as
    `approval.default_allowlist` (#390)."""
    return config_home() / "lessons.md"


def default_workspace(cwd: str) -> str:
    """Never anchor a session at $HOME itself: the session root scopes
    auto-approved reads/commands, and home puts ~/.ssh, ~/.aws, shell
    history, etc. inside that scope. Launching from home re-anchors to a
    dedicated ~/aish workspace (created on first use); any other launch
    directory is respected as-is."""
    try:
        if Path(cwd).resolve() != Path.home().resolve():
            return cwd
        workspace = Path.home() / "aish"
        workspace.mkdir(exist_ok=True)
        return str(workspace)
    except OSError:
        return cwd


def load_context_files(cwd: str) -> list[str]:
    """User-curated AISH.md files, fully loaded — deliberately static.
    Lessons/memory are NOT bulk-loaded anymore: they reach the model through
    the capped Memory index and the recall tool (relevance-scoped)."""
    parts = []
    sources = (
        Path.home() / ".config" / "aish" / "AISH.md",
        Path(cwd) / "AISH.md",
    )
    for path in sources:
        try:
            if path.is_file():
                parts.append(f"[context from {path}]\n{path.read_text(encoding='utf-8')}")
        except OSError:
            continue
    return parts


def _deny_prefixes() -> list[str]:
    """The deny list the scheduler validates task files against, so `/tasks`
    calls a file a problem exactly when aish-web does."""
    return load_prefixes(Path(os.environ.get("AISH_DENYLIST") or default_denylist()))


TASKS_USAGE = "usage: /tasks · /tasks enable <id> · /tasks disable <id> · /tasks delete <id>"


def show_or_change_tasks(task: str, state_dir: Path) -> None:
    """`/tasks` (#5 S4). Listing reads; enable/disable/delete are the owner's
    toggle and shredder (`automation_admin`) — never an author."""
    words = task.split()[1:]
    now = datetime.datetime.now()
    if not words:
        listing = automation_admin.read_listing(
            state_dir, deny_prefixes=_deny_prefixes(), now=now
        )
        lines = automation_admin.task_lines(listing, now)
        if not lines:
            print(f"{DIM}no automations — ask aish for one (\"check the portal after "
                  f"10pm\"); each comes on its own approval card{RESET}")
        for line in lines:
            color = RED if line.startswith("PROBLEM") else DIM
            print(f"{color}{line}{RESET}")
        return
    if len(words) != 2 or words[0] not in ("enable", "disable", "delete"):
        print(f"{DIM}{TASKS_USAGE}{RESET}")
        return
    verb, task_id = words
    try:
        if verb == "delete":
            path = automation_admin.automation_file(task_id)
            try:
                answer = input(
                    f"{YELLOW}delete automation '{task_id}'?{RESET} the file is removed "
                    "for good — there is no trash for it, and no way back short of "
                    "asking aish for a new one on its own approval card [y/N] "
                ).strip().lower()
            except EOFError:
                answer = "n"
            if answer not in ("y", "yes"):
                print(f"{DIM}cancelled — {path.name} is untouched{RESET}")
                return
            automation_admin.delete(task_id)
            print(f"{DIM}deleted {path.name}; aish-web drops its schedule state and any "
                  f"monitor snapshot the next time it reads the folder{RESET}")
            return
        updated, wrote = automation_admin.set_enabled(
            task_id, verb == "enable", deny_prefixes=_deny_prefixes(), now=now
        )
    except automation_admin.AdminError as exc:
        print(f"{RED}{exc}{RESET}")
        return
    if not wrote:
        print(f"{DIM}{task_id} is already {verb}d{RESET}")
    elif verb == "disable":
        print(f"{DIM}disabled {task_id} — it will not start again until /tasks enable "
              f"{task_id}; a run already in progress is not stopped{RESET}")
    else:
        stands = automation_admin.enabled_words(updated, state_dir, now)
        print(f"{DIM}enabled {task_id} — {stands}{RESET}")


def show_runs(state_dir: Path) -> None:
    """`/runs` (#5 S4): names chats, never offers to resume one — a scheduled
    run's chat is the origin that is never resumed (#187)."""
    runs, problems = automation_admin.recent_runs(state_dir)
    lines = automation_admin.run_lines(runs, problems)
    if not lines:
        print(f"{DIM}no scheduled runs yet{RESET}")
    for line in lines:
        print(f"{YELLOW if '[not opened]' in line else DIM}{line}{RESET}")


def _mail_cell(text: str) -> str:
    """`/mail`'s sanitiser: card mode, unconditionally. Every string it is
    handed came from a mail or from a model that read one."""
    return _plain(text)


def show_mail(task: str, state_dir: Path, now: float | None = None) -> None:
    """`/mail` (#142 W5 S1.5): the shadow results and the watcher's health.
    Reads only; every mail- or model-originated string is rendered through
    `_plain` — `mailview.lines` cannot be called without a sanitiser."""
    args = task.split()[1:]
    if args == ["preferences"]:
        # The owner's saved inbox preferences (#142 W5): what the daily report obeys.
        for line in mailprefs.list_text(state_dir).splitlines():
            print(f"{DIM}{_mail_cell(line)}{RESET}")
        return
    if args[:1] == ["search"]:
        query = task.split(None, 2)[2].strip() if len(task.split(None, 2)) >= 3 else ""
        if not query:
            print(f"{DIM}usage: /mail search <query>{RESET}")
            return
        styles = {"warn": YELLOW + BOLD, "head": BOLD}
        for style, text in mailview.search_lines(state_dir, query, clean=_mail_cell):
            print(f"{styles.get(style, DIM)}{text}{RESET}")
        return
    if args[:1] == ["actions"]:
        lim = (
            int(args[1])
            if len(args) == 2 and args[1].isdigit() and int(args[1]) > 0
            else mailview.MAIL_SHOWN
        )
        lim = min(lim, mailview.MAIL_LIMIT_MAX)
        for _style, text in mailview.action_lines(state_dir, clean=_mail_cell, limit=lim):
            print(f"{DIM}{text}{RESET}")
        return
    if args[:1] == ["export"] and len(args) <= 2:
        written = mailexport.export(
            state_dir, clean=_mail_cell, run=mailexport.LIVE_RUN,
            fallback_dir=mailexport.live_fallback_dir(state_dir),
            out_file=Path(args[1]) if len(args) == 2 else None, now=now)
        print(f"{DIM}{written.rows} row(s), one per (mail, model) — the review file:{RESET}")
        if written.unreadable:
            print(f"{YELLOW}{written.unreadable} verdict file(s) could not be read and are not "
                  f"in it{RESET}")
        if written.note:
            print(f"{YELLOW}{written.note}{RESET}")
        print(str(written.path))
        return
    limit = mailview.parse_limit(args)
    if limit is None:
        print(f"{DIM}usage: /mail [n] — the newest n shadow results (default "
              f"{mailview.MAIL_SHOWN}, at most {mailview.MAIL_LIMIT_MAX}); /mail export "
              f"[path] — every recorded reading as a CSV file (default: your Downloads "
              f"folder); /mail preferences — your saved inbox preferences{RESET}")
        return
    styles = {"warn": YELLOW + BOLD, "head": BOLD}
    for style, text in mailview.lines(state_dir, clean=_mail_cell, limit=limit, now=now):
        print(f"{styles.get(style, DIM)}{text}{RESET}")


def print_runs_notice(state_dir: Path) -> None:
    """The one startup line about scheduled runs he has not opened (#5 S4).
    A failure to read is no reason not to come up, so it says nothing."""
    try:
        line = automation_admin.notice(state_dir, datetime.datetime.now())
    except Exception:  # noqa: BLE001 — the prompt outranks a notice
        return
    if line:
        print(f"{YELLOW}{line}{RESET}")


def _purge_trash_at_launch(state_dir) -> None:
    """The trash's age purge (#177), on a background thread at launch.

    The web server purges at startup; without this a terminal-only user's
    trash would never expire, so the 30 days would be a promise nothing keeps.
    Off the launch path — a daemon thread, so it cannot delay the prompt and
    cannot outlive the process — and silent about a failure for the same reason
    the evidence sweep is: neither is a reason not to come up.
    """
    def run() -> None:
        try:
            purge_trash(state_dir)
        except OSError:
            pass

    threading.Thread(target=run, daemon=True).start()


# What the objective screen says about the tracker when there is no statement
# yet: what was OBSERVED about its last call, never a cause (L8).
TRACKER_SAID = {
    "unchanged": "it read your messages and found no objective stated yet",
    "unknown": "it read your messages and could not tell what you are after",
}


def objective_lines(view: dict) -> list[str]:
    """The `/objective` screen, as lines. `view` is `objective.view`'s answer."""
    revision = view.get("objective")
    if not revision:
        lines = [f"{BOLD}objective{RESET} {DIM}— none yet{RESET}"]
        tracker = view.get("tracker") or {}
        if not tracker:
            lines.append(f"{DIM}  aish has not read this chat for one yet (it does so "
                         f"after each task){RESET}")
        elif tracker.get("discarded"):
            lines.append(f"{DIM}  after turn {tracker.get('turn')}, aish's reading was "
                         f"discarded: {tracker['discarded']}{RESET}")
        elif tracker.get("status") == "ok":
            said = TRACKER_SAID.get(str(tracker.get("verdict") or ""), "it answered")
            lines.append(f"{DIM}  after turn {tracker.get('turn')}, {said}{RESET}")
        else:
            why = f": {tracker['why']}" if tracker.get("why") else ""
            lines.append(f"{DIM}  after turn {tracker.get('turn')}, the tracker did not "
                         f"produce one ({tracker.get('status')}{why}){RESET}")
        lines.append(f"{DIM}  /objective edit <text> sets it in your own words{RESET}")
        return lines
    whose = (
        "in your own words" if revision.get("origin") == "owner"
        else "aish's reading of your goal, from your messages"
    )
    lines = [
        f"{BOLD}objective{RESET} {DIM}— {whose} (revision {revision.get('revision')}, "
        f"turn {revision.get('turn')}, {revision.get('change')}){RESET}",
        f"  {revision.get('statement')}",
    ]
    for source in revision.get("sources") or ():
        text = " ".join(str(source.get("text") or "(its text is not shown)").split())
        lines.append(f"{DIM}  rests on: {text[:100]}{'…' if len(text) > 100 else ''}{RESET}")
    trail = list(revision.get("trail") or ())
    if trail:
        lines.append(f"{DIM}earlier, newest first:{RESET}")
        for entry in reversed(trail):
            who = "you" if entry.get("origin") == "owner" else "aish"
            lines.append(
                f"{DIM}  r{entry.get('revision')} · turn {entry.get('turn')} · {who} · "
                f"then {entry.get('left')}:{RESET} {entry.get('statement')}"
            )
    return lines


def show_or_edit_objective(task: str, logref: LogRef) -> None:
    """`/objective` shows the chat's objective; `/objective edit <text>` writes
    his own statement as an `origin: owner` revision — never a user message."""
    parts = task.split(maxsplit=2)
    log = logref.log
    if len(parts) > 1 and parts[1].lower() == "edit":
        text = parts[2].strip() if len(parts) > 2 else ""
        if not text:
            current = objective.read_current(log.path)
            print(f"{DIM}usage: /objective edit <the objective, in your words>{RESET}")
            if current:
                print(f"{DIM}now: {current.get('statement')}{RESET}")
            return
        try:
            objective.owner_edit(log, text)
        except ValueError as exc:
            print(f"{RED}{exc}{RESET}")
            return
        print(f"{DIM}objective set in your words — aish now moves it only on something "
              f"you say later{RESET}")
        return
    if len(parts) > 1:
        print(f"{DIM}usage: /objective, or /objective edit <text>{RESET}")
        return
    for line in objective_lines(objective.read_view(log.path)):
        print(line)


# How each state reads on the /plan screen.
PLAN_STATE_WORDS = {
    checklist.PENDING: "pending",
    checklist.DOING: "doing",
    checklist.DONE: "done",
    checklist.DROPPED_REPLAN: "dropped (replan)",
    checklist.DROPPED_BY_OWNER: "dropped by you",
}


def plan_lines(view: dict | None) -> list[str]:
    """The `/plan` screen, as lines. `view` is `plan.view`'s answer."""
    if not view:
        return [
            f"{BOLD}plan{RESET} {DIM}— none. aish writes one for itself when a piece of "
            f"work needs several steps{RESET}"
        ]
    tally = view.get("counts") or {}
    active = sum(tally.get(s, 0) for s in (checklist.PENDING, checklist.DOING, checklist.DONE))
    who = "you" if view.get("changed_by") == checklist.ORIGIN_OWNER else "aish"
    lines = [
        f"{BOLD}plan{RESET} {DIM}— aish's own checklist (revision {view.get('revision')}, "
        f"turn {view.get('turn')}, last changed by {who}); "
        f"{tally.get(checklist.DONE, 0)} of {active} done{RESET}"
    ]
    for task in view.get("tasks") or ():
        state = task.get("state")
        word = PLAN_STATE_WORDS.get(state, str(state))
        colour = DIM if state in (checklist.DROPPED_REPLAN, checklist.DROPPED_BY_OWNER) else ""
        lines.append(f"  {colour}[{task.get('id')}] {word:<16} {task.get('title')}{RESET}")
        evidence = task.get("evidence")
        if isinstance(evidence, dict):
            lines.append(
                f"{DIM}      rests on {evidence.get('ref')}: {evidence.get('quote')}{RESET}"
            )
    if view.get("replan_requested"):
        lines.append(f"{DIM}  you asked for a replan; aish has not revised it yet{RESET}")
    lines.append(f"{DIM}  /plan drop <id> drops a task · /plan replan asks aish to revise{RESET}")
    return lines


def show_or_change_plan(task: str, logref: LogRef) -> None:
    """`/plan` shows aish's plan; `/plan drop <id>` and `/plan replan` are the
    owner's two actions on it — plan revisions of his, never user messages."""
    parts = task.split()
    log = logref.log
    if len(parts) > 1:
        action = parts[1].lower()
        try:
            if action == checklist.ACTION_DROP and len(parts) == 3:
                checklist.owner_drop(log, parts[2])
                print(f"{DIM}dropped task {parts[2]} — aish will not work on it{RESET}")
            elif action == checklist.ACTION_REPLAN and len(parts) == 2:
                checklist.owner_replan(log)
                print(f"{DIM}asked aish to revise the plan — it is told at its next "
                      f"task{RESET}")
            else:
                print(f"{DIM}usage: /plan, /plan drop <id>, or /plan replan{RESET}")
                return
        except ValueError as exc:
            print(f"{RED}{exc}{RESET}")
            return
    for line in plan_lines(checklist.read_view(log.path)):
        print(line)


def track_in_background(agent, logref: LogRef, state_dir) -> threading.Thread | None:
    """Read the owner's new messages into the chat's objective (#432), on a
    daemon thread after the answer has printed — the CLI's counterpart of the
    web's post-turn epilogue.

    The boundary (the log's size and the turn) is taken HERE, synchronously,
    and the log object is bound now, so a /resume into another chat while it
    runs cannot redirect the write. It prints nothing and never raises; a
    one-shot `aish "task"` exits before it would finish, and records nothing.
    """
    if objective.disabled():
        return None
    log = logref.log
    inner = getattr(agent, "inner", agent)
    boundary = objective.boundary_of(
        log.path,
        turn=int(getattr(inner, "_turn", 0) or 0),
        model_spec=roles.session_model_spec(
            str(getattr(agent, "provider", "") or ""), str(getattr(agent, "model", "") or "")
        ),
        state_dir=str(state_dir),
    )
    if boundary is None:
        return None
    thread = threading.Thread(
        target=objective.track_at_boundary,
        args=(boundary, log),
        name="aish-objective",
        daemon=True,
    )
    thread.start()
    return thread


def stamp_terminal_owner_ua(agent, *, attended: bool | None = None) -> None:
    """Before each task: a terminal the owner is typing at is him, so a task
    carries the last browser UA aish-web saw (owner_ua) — read per task, from
    the state tree resolved now, so a browser he used since is the one used.
    Not a tty (a pipe, a script, a job) is background: the key is cleared, and
    so it is when no UA was ever seen."""
    env = getattr(agent, "plugin_env", None)
    if env is None:
        return
    if attended is None:
        attended = sys.stdin.isatty()
    ua = owner_ua.last(state_home()) if attended else None
    if ua:
        env[owner_ua.ENV_KEY] = ua
    else:
        env.pop(owner_ua.ENV_KEY, None)


def _sweep_turns(state_dir) -> None:
    """The evidence store's budget sweep (#352), after a turn. Never raises:
    a store that cannot be swept is a line on stderr, not a failed turn."""
    try:
        evicted = turns.sweep(state_dir)
    except OSError as exc:
        print(f"{DIM}[turns] could not sweep {state_dir}: {exc}{RESET}", file=sys.stderr)
        return
    if evicted:
        print(
            f"{DIM}[turns] evicted the evidence of {len(evicted)} chat(s) to fit the "
            f"store's budget: {', '.join(evicted)}{RESET}",
            file=sys.stderr,
        )


def _backend_hint(agent) -> str:
    provider = getattr(agent, "provider", "ollama")
    if provider == "ollama":
        return " — is Ollama running and not overloaded? (check `ollama ps` / system load)"
    if provider == "claude-max":
        return " — is the claude CLI installed and logged in? (run `claude` then /login)"
    if provider == backends.LOCAL:
        try:
            url = backends.local_url()
        except backends.BackendError as exc:
            return f" — {exc}"
        where = url or f"the address in {backends.LOCAL_URL_WHERE}"
        return f" — is the server at {where} running and reachable?"
    return " — check your API key, network, and the provider's rate limits"


def _automations_cli(args: list[str]) -> int:
    """`aish automations admit <id>` — bless a hand-edited automation (#451)."""
    from . import schedule

    usage = "usage: aish automations admit <ID>"
    if len(args) != 2 or args[0] != "admit":
        print(usage)
        return 2
    task_id = args[1].strip()
    try:
        path = automation_admin.automation_file(task_id)
        text = path.read_text(encoding="utf-8")
        task = schedule.validate_task(
            json.loads(text), deny_prefixes=_deny_prefixes(), as_of=datetime.datetime.now()
        )
        if task.id != path.stem:
            raise schedule.InvalidTask(
                f"id {task.id!r} does not match file name {path.name!r}"
            )
    except (automation_admin.AdminError, OSError, UnicodeDecodeError, ValueError) as exc:
        print(f"error: {exc}")
        return 1
    digest = schedule.admit_task(state_home(), task.id, text)
    print(f"admitted {task.id} ({digest[:12]})")
    return 0


def _secret_cli(args: list[str]) -> int:
    """`aish secret <set|get|list|rm> [NAME]` — manage Keychain-backed secrets
    (issue #142). `set` reads the value via getpass on a terminal, or from
    stdin when piped (never echoed, never in shell history either way). The
    pipe path exists because getpass cannot take a long value at all: the
    macOS canonical tty line buffer tops out at 1024 bytes, and a paste past
    it is discarded wholesale — Enter appears dead (measured: a 1000-byte
    line arrives, a 1024-byte line never does). A base64-encoded RSA key is
    ~4300 bytes, so `base64 < key.pem | tr -d '\\n' | aish secret set NAME`
    is the supported route. Tools reference these by name via a `secrets:`
    manifest field; the value is injected into the wrapper's env, never the
    model."""
    import getpass

    from . import secrets

    usage = "usage: aish secret <set|get|list|rm> [NAME]"
    if not args:
        print(usage)
        return 2
    cmd, rest = args[0], args[1:]
    if cmd == "list":
        try:
            found = secrets.names_strict()
        except (OSError, ValueError) as exc:
            print(
                f"error: the stored-secret index could not be read ({exc}).\n"
                f"The index is at {secrets.names_index()}."
            )
            return 1
        print("\n".join(found) if found else "(no secrets set)")
        return 0
    if cmd in ("set", "get", "rm") and rest:
        name = rest[0]
        if not secrets.valid_name(name):
            print(f"error: invalid secret name {name!r}")
            return 1
        if cmd == "set":
            if sys.stdin.isatty():
                value = getpass.getpass(f"value for {name} (hidden): ")
            else:
                value = sys.stdin.read().strip()
            if not value:
                print("aborted (empty value)")
                return 1
            try:
                secrets.put(name, value)
            except secrets.SecretError as exc:
                print(f"error: {exc}")
                return 1
            print(f"stored secret {name}")
            return 0
        if cmd == "get":
            current = secrets.get(name)
            if current is None:
                print(f"{name}: not set")
                return 1
            print(current)
            return 0
        # rm
        removed = secrets.delete(name)
        print(f"removed {name}" if removed else f"{name}: not set")
        return 0 if removed else 1
    print(usage)
    return 2


def _personal_cli(args: list[str]) -> int:
    """`aish personal <set|get|list|rm> [NAME]` — the values aish asks before
    typing (#343).

    The SAME command surface as `aish secret`, over a different Keychain
    namespace, because they are different lifecycles with the same shape: a
    declared value must not be reachable by a plugin manifest's `secrets:`
    field or by `aish secret get`, or the data this fence exists to keep off
    the wire would be injectable into a wrapper's environment by naming it.

    `set` reads the value twice via getpass, and that is not ceremony. A
    mistyped API token fails loudly the first time it is used; a mistyped home
    address fails SILENTLY — the fence simply never matches, and he is left
    believing a class is covered that is not. The confirmation is the cheapest
    thing that turns that into an error he sees."""
    import getpass

    from . import secrets

    usage = "usage: aish personal <set|get|list|rm> [NAME]"
    if not args:
        print(usage)
        return 2
    cmd, rest = args[0], args[1:]
    if cmd == "list":
        # **An index that cannot be READ is not an empty one (#353).** It used
        # to print "(no values declared)" while the gates were refusing every
        # typed value — the listing said the opposite of what the code was
        # doing, which is worse than no listing. The cause is not guessed at:
        # the exception is what is shown, because aish does not know why.
        try:
            found = secrets.personal_names()
        except (OSError, ValueError) as exc:
            print(
                "error: the list of declared values could not be read "
                f"({exc}).\naish will NOT type into any form until it can. "
                f"The index is at {secrets.personal_names_index()}."
            )
            return 1
        if not found:
            print("(no values declared)")
            return 0
        marks = {
            secrets.FENCED: "",
            secrets.TOO_SHORT: "  (too short to match — NOT fenced)",
            # NOT "not fenced": the gate does the OPPOSITE of leaving it free
            # — it refuses every typed value until this class can be read. A
            # listing that says the reverse of what the gate does is worse than
            # no listing.
            secrets.UNREADABLE: (
                "  (could not be read — aish will not type into ANY form "
                "until it can)"
            ),
        }
        for name in found:
            # The listing must not claim coverage the matcher does not give,
            # and it must not state a cause no line checked: a class the
            # Keychain refused is not one he wrote too briefly.
            print(f"{name}{marks[secrets.personal_status(name)]}")
        return 0
    if cmd in ("set", "get", "rm") and rest:
        name = rest[0]
        if not secrets.valid_name(name):
            print(f"error: invalid value name {name!r}")
            return 1
        if cmd == "set":
            value = getpass.getpass(f"value for {name} (hidden): ")
            if not value:
                print("aborted (empty value)")
                return 1
            if getpass.getpass("again, to confirm: ") != value:
                print("error: the two entries differ — nothing was stored")
                return 1
            try:
                secrets.put_personal(name, value)
            except secrets.SecretError as exc:
                print(f"error: {exc}")
                return 1
            print(
                f"declared {name} — aish will ask before typing it into a page "
                "or putting it in an address"
            )
            # The one thing that decides whether the fence sees the value at
            # all: it is matched against what aish types into ONE field (and
            # against everything typed at a site, run together), so a value
            # declared the way a form takes it is a value the fence can find.
            print(
                "declare it the way a site takes it in ONE field — the street "
                "line on its own, the phone without the country code, the "
                "e-mail as you would type it."
            )
            return 0
        if cmd == "get":
            current = secrets.get_personal(name)
            if current is None:
                print(f"{name}: not declared")
                return 1
            print(current)
            return 0
        # rm
        removed = secrets.delete_personal(name)
        print(f"removed {name}" if removed else f"{name}: not declared")
        return 0 if removed else 1
    print(usage)
    return 2


def _audit_files(name: str, files: list[tuple[str, str]]):
    """The auditor over a skill's text files from the terminal, which has no
    session log: the role's R7 record goes to its own file
    (`skillaudit.records_path`)."""
    from . import skillaudit
    from .paths import state_home

    state = state_home()
    audit, charter, result = skillaudit.audit(name, files, state_dir=state)
    record = (
        skillaudit.role_record(charter, result) if charter is not None and result is not None
        else {"kind": "role", "charter": skillaudit.AUDITOR, "status": audit.status,
              "why": audit.why, "model": audit.model}
    )
    try:
        skillaudit.append_record(state, record)
    except OSError as exc:
        print(f"{DIM}  (the auditor's record could not be written: {_plain(str(exc))}){RESET}")
    return audit


def _audit_staged(name: str, dest: Path):
    """`aish skill import`'s audit of the bytes it just staged (#467 slice 3);
    the reading waits beside the quarantine for `approve`, which records in
    the lock whether it covers what installed."""
    from . import skill_import

    audit = _audit_files(name, skill_import.staged_files(dest))
    try:
        skill_import.save_audit(name, audit)
    except OSError as exc:
        print(f"{DIM}  (the auditor's reading for `approve` could not be written: "
              f"{_plain(str(exc))}){RESET}")
    return audit


def _skill_update_cli(name: str) -> int:
    """`aish skill update NAME` (#467 slice 4c): the update card in this
    terminal — what it replaces, a diff per changed file, the new files
    whole, the flags and the auditor — and one y/N. The answer must come
    from a terminal: piped input (`echo y | aish skill update x`, which the
    model could run behind one generic command card) would approve a diff
    nobody read, so without a tty nothing is asked and nothing changes."""
    from . import skill_import, skill_update

    if not sys.stdin.isatty():
        print("error: NOT updated: the update's review is answered on a terminal, and "
              "this one has none. Nothing was changed.")
        return 1
    try:
        prepared = skill_update.prepare(name)
    except skill_import.SkillImportError as exc:
        print(f"error: {_plain(str(exc))}")
        return 1
    audit = _audit_files(prepared.name, [(rel, text) for rel, text, _x in prepared.files])
    approved = make_import_approver(None)(
        name=prepared.name, description=prepared.description,
        files=[{"path": rel, "content": text, "executable": is_exec}
               for rel, text, is_exec in prepared.files],
        skipped=prepared.skipped, flags=prepared.flags(), dest=str(prepared.folder),
        audit=audit.card(), update=prepared.card(),
    )
    if not approved:
        print(f"not updated: {prepared.name} is unchanged")
        return 1
    try:
        applied = skill_update.apply(prepared, audit)
    except skill_import.SkillImportError as exc:
        print(f"error: {_plain(str(exc))}")
        return 1
    print(f"updated {prepared.name} ({prepared.commits()}): {prepared.counts()} (third-party)")
    for note in (*applied.notes, applied.grant):
        if note:
            print(f"  {_plain(note)}")
    return 0


def _skill_cli(args: list[str]) -> int:
    """`aish skill <import|approve|list|discard|revoke|outdated|update>` — the review-in-your-editor
    path for skill imports (#139). `import` STAGES to a quarantine dir (nothing
    installed); you review the files with your own tools, then `approve` installs.
    For in-session import with an inline review card, just ask aish to import.
    `import` takes the same sources as the tool — an approved GitHub URL, never
    a local path (#467) — because `stage` decides, and both paths reach it.
    `revoke` withdraws an "Always for this skill" grant (slice 2c): it can only
    take a permission away, so it is the one write here the model may also
    reach (through a carded command) without that mattering. `outdated`
    reports which installed third-party skills changed upstream (slice 4b):
    it reads, asks the approved sources, and installs and writes nothing.
    `update` replaces one with its source's current version after a reviewed
    diff (slice 4c)."""
    from . import skill_grants, skill_import

    usage = (
        "usage: aish skill <import https://github.com/OWNER/REPO [PATH] | approve NAME "
        "| list | discard NAME | revoke NAME | outdated | update NAME>"
    )
    if not args:
        print(usage)
        return 2
    cmd, rest = args[0], args[1:]
    if cmd == "list":
        staged = skill_import.pending()
        print("\n".join(staged) if staged else "(no skills staged for review)")
        return 0
    if cmd == "import" and rest:
        try:
            sub = rest[1] if len(rest) > 1 else ""
            name, dest, flags = skill_import.stage_to_disk(rest[0], sub)
        except skill_import.SkillImportError as exc:
            print(f"error: {exc}")
            return 1
        print(f"staged {BOLD}{name}{RESET} for review at:\n  {dest}")
        if flags:
            print(f"{RED}  ⚠ review closely:{RESET}")
            for flag in flags:
                print(f"{RED}    • {_plain(str(flag))}{RESET}")
        print_audit(_audit_staged(name, dest).card())
        print(f"\nreview the files, then install with:  {BOLD}aish skill approve {name}{RESET}")
        print(f"or drop it with:                      aish skill discard {name}")
        return 0
    if cmd == "approve" and rest:
        try:
            dest, dropped, lock_note = skill_import.install(rest[0])
        except skill_import.SkillImportError as exc:
            print(f"error: {exc}")
            return 1
        print(f"installed {rest[0]} → {dest} (third-party)")
        for flag in skill_import.keywords_flag(dropped):
            print(f"  {_plain(flag)}")
        if lock_note:
            print(f"  {_plain(lock_note)}")
        return 0
    if cmd == "discard" and rest:
        ok = skill_import.discard(rest[0])
        print(f"discarded {rest[0]}" if ok else f"{rest[0]}: not staged")
        return 0 if ok else 1
    if cmd == "outdated" and not rest:
        from . import skill_outdated

        rows = skill_outdated.check()
        if not rows:
            print("(no third-party skills installed)")
            return 0
        width = max(len(row.name) for row in rows)
        for row in rows:
            print(f"{_plain(row.name.ljust(width))}  {_plain(row.line)}")
        print(f"{DIM}nothing was installed; to take a newer version: aish skill update "
              f"NAME{RESET}")
        return 0
    if cmd == "update" and len(rest) == 1:
        return _skill_update_cli(rest[0])
    if cmd == "revoke" and rest:
        before = skill_grants.last_act(rest[0])
        if not skill_grants.revoke(rest[0], "aish skill revoke"):
            print(f"error: could not write {skill_grants.skills.SKILL_GRANTS_FILE}")
            return 1
        if before == skill_grants.GRANTED:
            print(f"revoked: {rest[0]} asks on a card again from its next run")
        elif before == "unreadable":
            print(f"recorded a revocation for {rest[0]}; the grants file has lines aish "
                  "cannot read, so no grant in it is honoured until it is fixed")
        else:
            print(f"recorded a revocation for {rest[0]}; it had no standing grant")
        return 0
    print(usage)
    return 2


def _trash_cli(args: list[str]) -> int:
    """`aish trash <list|restore NAME|delete NAME>` — the terminal's way back
    from a delete (#177).

    The web has a Recently deleted section; a web-less user needs something,
    or the trash is just a slower delete. `restore` and `delete` take either
    the chat's own name or the trash entry's, because the name a person has in
    front of them is whichever one they were last shown.
    """
    from . import explain as explain_mod

    state_dir = explain_mod.state_dir()
    usage = "usage: aish trash <list | restore NAME | delete NAME>"
    cmd = args[0] if args else "list"
    rest = args[1:]
    entries = list_trash(state_dir)
    if cmd == "list":
        if not entries:
            print("(no deleted chats)")
            return 0
        for entry in entries:
            when = datetime.datetime.fromtimestamp(entry.deleted_at).strftime("%Y-%m-%d %H:%M")
            title = SessionLog._peek_title(entry.path) or "empty chat"
            print(f"{when}  {entry.name}  {title}")
        print(
            f"\n{DIM}purged {TRASH_MAX_AGE_S // 86400} days after deletion; "
            f"restore with 'aish trash restore <name>'{RESET}"
        )
        return 0
    if cmd in ("restore", "delete") and rest:
        wanted = rest[0]
        found = [e for e in entries if wanted in (e.name, e.path.name)]
        if not found:
            print(f"{wanted}: not in the trash")
            return 1
        if len(found) > 1:
            # A chat deleted, restored and deleted again holds several trash
            # entries under one chat name. Picking the newest silently would
            # restore — or destroy for good — a copy nobody named; say which
            # there are and ask for the entry's own name.
            print(f"{wanted}: {len(found)} deleted chats have that name — say which entry:")
            for entry in found:
                when = datetime.datetime.fromtimestamp(entry.deleted_at).strftime(
                    "%Y-%m-%d %H:%M"
                )
                print(f"  {when}  {entry.path.name}")
            return 1
        [entry] = found
        if cmd == "restore":
            try:
                restored = restore_session(state_dir, entry.path.name)
            except RestoreRefused as exc:
                print(f"cannot restore {entry.name}: {exc}")
                return 1
            print(f"restored {restored.name}")
            return 0
        # The one step in the trash that cannot be undone, so it asks the way
        # /delete does — same default, same shape of answer.
        title = SessionLog._peek_title(entry.path) or "empty chat"
        try:
            answer = input(
                f"{YELLOW}delete '{title}' ({entry.name}) for good?{RESET} "
                f"it will not be in the trash afterwards and nothing can bring "
                f"it back [y/N] "
            ).strip().lower()
        except EOFError:
            answer = "n"
        if answer not in ("y", "yes"):
            print(f"{DIM}cancelled{RESET}")
            return 0
        try:
            entry.path.unlink()
        except OSError as exc:
            print(f"cannot delete {entry.name}: {exc}")
            return 1
        print(f"deleted {entry.name} for good")
        return 0
    print(usage)
    return 2


def _explain_cli(args: list[str]) -> int:
    """`aish explain <chat> [turn] [--tools] [--context]` — what governed a turn (#214).

    Pure read: no model call, no rule file opened, nothing that could report how
    aish behaves TODAY instead of how it behaved then (docs/trace-contract.md §0).
    """
    from . import explain as explain_mod

    usage = "usage: aish explain <chat-name-or-log-path> [turn] [--tools] [--context]"
    flags = {"--tools", "--context"}
    show_tools = "--tools" in args
    show_context = "--context" in args
    rest = [a for a in args if a not in flags]
    if not rest:
        print(usage)
        return 2
    turn = None
    if len(rest) > 1:
        try:
            turn = int(rest[1])
        except ValueError:
            print(usage)
            return 2
    matches = explain_mod.resolve(rest[0])
    if not matches:
        print(f"no chat log matching {rest[0]!r} in {explain_mod.state_dir()}")
        return 1
    if len(matches) > 1:
        # Never guess: a diagnosis about the wrong chat is worse than no answer.
        print(f"{len(matches)} chats match {rest[0]!r} — be more specific:")
        for path in matches[-20:]:
            print(f"  {path.name}")
        return 2
    # Live mode (#327): the dossier quotes a page's own console output, and it
    # colours its own headings — so keep SGR and neutralise the cursor moves.
    print(
        _plain_live(explain_mod.explain(
            matches[0], turn, show_tools=show_tools, show_context=show_context
        ))
    )
    return 0


def _usage_cli(args: list[str]) -> int:
    """`aish usage [--days N] [--week] [--chat X] [--json]` — what was spent
    and what filled the context (#262).

    Pure read, like `aish explain`: no model call, no live process state. It
    measures RECORDED usage, which is not the same as a billing statement, and
    it says so rather than letting the first reconciliation against a provider
    console discredit it.
    """
    from . import explain as explain_mod
    from . import usage as usage_mod

    usage_line = (
        "usage: aish usage [--days N] [--week] [--chat NAME] [--window N] [--json]"
    )
    days: int | None = 7
    window = usage_mod.LOCAL_WINDOW_TOKENS
    target = ""
    as_json = "--json" in args
    period = "week" if "--week" in args else "day"
    rest = [a for a in args if a not in ("--json", "--week")]
    while rest:
        flag = rest.pop(0)
        if flag == "--days" and rest:
            value = rest.pop(0)
            if not value.isdigit():
                print(usage_line)
                return 2
            days = int(value)
        elif flag == "--window" and rest:
            value = rest.pop(0)
            if not value.isdigit():
                print(usage_line)
                return 2
            window = int(value)
        elif flag == "--all":
            days = None
        # --session is the pre-#260 spelling and stays accepted (#260).
        elif flag in ("--chat", "--session") and rest:
            target = rest.pop(0)
        else:
            print(usage_line)
            return 2
    if target:
        matches = explain_mod.resolve(target)
        if not matches:
            print(f"no chat log matching {target!r} in {explain_mod.state_dir()}")
            return 1
        if len(matches) > 1:
            # Never guess: a cost report about the wrong chat is worse than none.
            print(f"{len(matches)} chats match {target!r} — be more specific:")
            for path in matches[-20:]:
                print(f"  {path.name}")
            return 2
        one = usage_mod.scan_session(matches[0])
        print(usage_mod.json_report([one]) if as_json else usage_mod.render_session(one))
        return 0
    sessions = usage_mod.scan(days=days)
    print(
        usage_mod.json_report(sessions) if as_json
        else usage_mod.render(sessions, period, window)
    )
    return 0


def _vocab_cli(args: list[str]) -> int:
    """`aish vocab` — which word lists matched, and which went quiet (#322).

    **Its own subcommand rather than a section of `aish usage`, and the reason
    is what `usage` IS.** That report answers *what did this cost* — spend,
    context, residency, all in tokens on a bill. The isolated roles are in it
    because a role call is real money on the same key. A word-list consultation
    costs nothing and is not about spend at all; folding it in would make the
    one report two, and the `--json` document a spend document holding something
    that is not spend.

    What DOES belong in `usage` is the one-line anomaly pointer, because that is
    where he already looks — `vocab.summary_line`, silent unless something is
    anomalous.
    """
    from . import vocab as vocab_mod

    usage_line = "usage: aish vocab [--days N | --all] [--json]"
    days: int | None = 30
    as_json = "--json" in args
    rest = [a for a in args if a != "--json"]
    while rest:
        flag = rest.pop(0)
        if flag == "--days" and rest:
            value = rest.pop(0)
            if not value.isdigit():
                print(usage_line)
                return 2
            days = int(value)
        elif flag == "--all":
            days = None
        else:
            print(usage_line)
            return 2
    counters = vocab_mod.scan(days=days)
    if as_json:
        print(json.dumps(vocab_mod.json_report(counters, days), indent=2))
    else:
        print(vocab_mod.render(counters, days))
    return 0


def _tooluse_cli(args: list[str]) -> int:
    """`aish tooluse` — how each tool call came out, and how big a menu each
    model call held. The recorded baseline a change to the tool menu is judged
    against."""
    from . import tooluse as tooluse_mod

    usage_line = "usage: aish tooluse [--days N | --all] [--json]"
    days: int | None = 30
    as_json = "--json" in args
    rest = [a for a in args if a != "--json"]
    while rest:
        flag = rest.pop(0)
        if flag == "--days" and rest:
            value = rest.pop(0)
            if not value.isdigit():
                print(usage_line)
                return 2
            days = int(value)
        elif flag == "--all":
            days = None
        else:
            print(usage_line)
            return 2
    report = tooluse_mod.scan(days=days)
    if as_json:
        print(json.dumps(tooluse_mod.json_report(report, days), indent=2))
    else:
        print(tooluse_mod.render(report, days))
    return 0


def _cards_cli(args: list[str]) -> int:
    """`aish cards` — a census of approval cards per gate: how many, how they
    were answered, how long they were on screen, and how many asked a question
    the same chat had already been asked. Read off the logs as recorded; it
    cannot say why a gate asked (docs/diagnostics.md). `--state-dir PATH`
    reads logs from elsewhere than the live state tree."""
    from . import cards as cards_mod

    usage_line = "usage: aish cards [--days N | --all] [--state-dir PATH] [--json]"
    days: int | None = 30
    root: Path | None = None
    as_json = "--json" in args
    rest = [a for a in args if a != "--json"]
    while rest:
        flag = rest.pop(0)
        if flag == "--days" and rest:
            value = rest.pop(0)
            if not value.isdigit():
                print(usage_line)
                return 2
            days = int(value)
        elif flag == "--all":
            days = None
        elif flag == "--state-dir" and rest:
            root = Path(rest.pop(0)).expanduser()
        else:
            print(usage_line)
            return 2
    report = cards_mod.scan(root=root, days=days)
    if as_json:
        print(json.dumps(cards_mod.json_report(report, days), indent=2))
    else:
        print(cards_mod.render(report, days))
    return 0


def _verifier_cli(args: list[str]) -> int:
    """`aish verifier` — whether the answer check ran on each task, why not,
    how long it took and delayed the answer, what it cost and found, and what
    the rework did: raw counts from the logs, never a verdict
    (docs/verifier.md). `--cases` / `--case <id>` lay each checked answer
    out as a case — his message, the held draft, the findings, the ask, the
    rework, the delivered answer, what he did next — as recorded. The text
    quotes recorded answers, so it goes through `_plain_live`, as `explain`."""
    from . import verifier_report

    return verifier_report.main(args, clean=_plain_live)


def _paynotes_cli(args: list[str]) -> int:
    """`aish paynotes` — the payment notes index's counts, age and outcome.

    Reads the index aish-web writes; never refreshes it, because this process
    cannot open the vault (docs/payments.md). Counts only: no note content."""
    from . import paynotes as paynotes_mod

    if args:
        print("usage: aish paynotes")
        return 2
    print(paynotes_mod.summary(state_home()))
    return 0


def _paysig_cli(args: list[str]) -> int:
    """`aish paysig` — the bills learned from the bank (one per payee account)
    and the bill notes matched to them: the bills table, findings and routes
    as names and counts; `--backtest YYYY-MM` learns the bills before that
    month and matches the notes from it on; `--learn` matches and writes the
    stores under the item acts' lock (the report job does this daily). Reads
    the state tree only: no vault, bank or model (docs/payments.md §Matching
    bills to payments). No amount, no account number."""
    from . import paysig as paysig_mod

    usage = "usage: aish paysig [--backtest YYYY-MM | --learn]"
    now = datetime.datetime.now()
    if not args:
        print(paysig_mod.summary(state_home(), now))
        return 0
    if args[0] == "--backtest" and len(args) == 2 and re.fullmatch(
            r"\d{4}-(0[1-9]|1[0-2])", args[1]):
        print(paysig_mod.backtest_summary(state_home(), now, args[1]))
        return 0
    if args == ["--learn"]:
        outcome = paysig_mod.learn_and_record(state_home(), now, by="cli")
        print(json.dumps(outcome, sort_keys=True))
        return 0 if outcome.get("outcome") == "ok" else 1
    print(usage)
    return 2


def main() -> int:
    for tree in (state_home(), config_home()):
        dirs_fixed, files_fixed = paths.tighten_private_tree(tree)
        if dirs_fixed or files_fixed:
            print(
                f"[aish] tightened permissions on {tree}: "
                f"{dirs_fixed} dir(s), {files_fixed} file(s)",
                file=sys.stderr,
            )
    if len(sys.argv) > 1 and sys.argv[1] == "automations":
        return _automations_cli(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "secret":
        return _secret_cli(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "personal":
        return _personal_cli(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "skill":
        return _skill_cli(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "trash":
        return _trash_cli(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "explain":
        return _explain_cli(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "usage":
        return _usage_cli(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "vocab":
        return _vocab_cli(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "tooluse":
        return _tooluse_cli(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "cards":
        return _cards_cli(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "verifier":
        return _verifier_cli(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "paynotes":
        return _paynotes_cli(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "paysig":
        return _paysig_cli(sys.argv[2:])

    config_path = Path(
        os.environ.get("AISH_CONFIG", str(config_home() / "config.toml"))
    )
    config = load_config(config_path)

    parser = argparse.ArgumentParser(
        prog="aish",
        description="Local LLM agent that runs CLI commands (with your approval).",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"aish {version.build_info().display}",
    )
    parser.add_argument("task", nargs="*", help="task to perform; omit for interactive mode")
    default_model = os.environ.get("AISH_MODEL") or config.get("model") or "qwen3.6:35b-a3b"
    parser.add_argument(
        "--model",
        # SUPPRESS instead of the default: argparse itself then records whether
        # the flag was passed (hasattr below). Scanning sys.argv for "--model"
        # missed the abbreviations argparse accepts — `--mo gemini:x` is an
        # explicit flag, and treating it as absent let the resumed session's
        # recorded model silently override what the user asked for (#176).
        default=argparse.SUPPRESS,
        help="Ollama model name, or a cloud model: gemini:<m> / openai:<m> / "
        "claude:<m> (API keys via GEMINI_API_KEY / OPENAI_API_KEY / ANTHROPIC_API_KEY; "
        "bare provider name picks its default), or claude-max[:opus|sonnet] to run on "
        "a Claude Pro/Max subscription via the claude CLI login, or local:<m> for your "
        "own OpenAI-compatible server (e.g. mlx-lm) at config.toml's [local] url "
        "($AISH_LOCAL_URL overrides it). "
        "Default: $AISH_MODEL, config, or qwen3.6:35b-a3b",
    )
    parser.add_argument(
        "--num-ctx", type=int, default=int(config.get("num_ctx", 32768)),
        help="context window tokens",
    )
    parser.add_argument(
        "--max-steps", type=int, default=int(config.get("max_steps", 25)),
        help="max model turns per task",
    )
    parser.add_argument("--think", action="store_true", help="enable model thinking (slow)")
    parser.add_argument(
        "--vi",
        dest="vi_mode",
        action=argparse.BooleanOptionalAction,
        default=bool(config.get("vi_mode", False)),
        help="vi editing in the prompt (config key: vi_mode)",
    )
    parser.add_argument(
        "--ask-all",
        action="store_true",
        help="prompt for every command, including read-only ones",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="pick an earlier chat to continue (same picker as /resume; "
        "resumes the latest when input is piped)",
    )
    args = parser.parse_args()
    explicit_model = hasattr(args, "model")  # see the --model SUPPRESS note above
    if not explicit_model:
        args.model = default_model

    if args.model == "claude-max" or args.model.startswith("claude-max:"):
        # Claude subscription path: the Agent SDK owns the loop, so this is a
        # different agent class, not a chat backend (built below).
        chat, provider, model_name = None, "claude-max", args.model.partition(":")[2]
    else:
        try:
            chat, provider, model_name = backends.make_chat(args.model)
        except backends.BackendError as exc:
            print(f"{RED}error:{RESET} {exc}", file=sys.stderr)
            return 1

    cwd = default_workspace(os.getcwd())
    if cwd != os.getcwd():
        print(f"{DIM}started from your home directory — working in {cwd} instead "
              f"to keep personal files out of scope (/cd moves elsewhere){RESET}")
    state_dir = state_home()
    allow_path = Path(os.environ.get("AISH_ALLOWLIST") or default_allowlist())
    deny_path = Path(os.environ.get("AISH_DENYLIST") or default_denylist())
    lessons_path = Path(os.environ.get("AISH_LESSONS") or default_lessons())
    _purge_trash_at_launch(state_dir)

    global _box
    if sys.stdin.isatty():
        from .prompt import BoxPrompt

        _box = BoxPrompt(args.vi_mode, state_dir, SLASH_COMMANDS)

    history: list[dict] = []
    recorded_spec = ""  # the model the resumed session last ran on
    resumed_chips: list[tuple[str, str]] = []  # pending chips from a resumed final answer (#167)
    log: SessionLog | None = None
    if args.resume:
        chosen: Path | None = None
        if _box is not None:
            # Interactive: same live-filter picker as /resume, rather than
            # silently assuming the most recent session.
            entries = SessionLog.load_entries(state_dir)
            if not entries:
                print(f"{DIM}no previous chat found — starting fresh{RESET}")
            else:
                selected = _box.pick(
                    lambda query: SessionLog.rank(entries, query),
                    render=session_row,
                )
                if selected is None:
                    print(f"{DIM}cancelled — starting fresh{RESET}")
                else:
                    chosen = selected.path
        else:  # pipes/scripts can't pick — keep resuming the latest
            chosen = SessionLog.latest(state_dir)
            if chosen is None:
                print(f"{DIM}no previous chat found — starting fresh{RESET}")
        if chosen is not None:
            history, recorded_spec, *_ = SessionLog._parse(chosen)
            log = SessionLog(chosen)
    if log is None:
        log = SessionLog.new(state_dir)
    log.model(args.model)
    logref = LogRef(log)

    context = "\n\n".join(
        part
        for part in [
            # The terminal render of the core prompt (H3, #444). What the usage
            # notes used to carry is in the core, in the gate's own notes, or
            # in the aish-cli-help skill the core points at.
            surface_slot("cli"),
            environment_context(cwd),
            *load_context_files(cwd),
        ]
        if part
    )

    stream_answers = sys.stdout.isatty()

    global _timer
    if stream_answers:
        _timer = LiveTimer()

    # Strip quick-reply chip syntax out of the streamed body (#167): the chips
    # are surfaced as a numbered menu after the answer, not as raw markdown.
    chip_stream = ChipStream(print_answer_piece) if stream_answers else None

    def print_token(token: str) -> None:
        assert chip_stream is not None
        chip_stream.feed(token)

    # The approver needs the agent's live cwd/roots, but the agent is built
    # with the approver — so the scope binds late through this holder.
    agent_holder: list = []

    def get_scratch():
        # The scratch folder of the chat being written to NOW, or None. One
        # live Agent serves every chat this terminal opens and keeps the
        # scratch it was built with, so after /new or /resume that folder is
        # another chat's — and a licence that says "made in this chat" must
        # not be handed it.
        if not agent_holder:
            return None
        return scratch_of_current_chat(agent_holder[0].scratch_dir, logref.log.path)

    def get_scope():
        # The WORKSPACE boundary, not `roots`: a read-only command touching
        # aish's own scratch/media/document stores must auto-approve, the same
        # as writing and deleting there already does (#220).
        if agent_holder:
            return agent_holder[0].cwd, agent_holder[0].workspace_roots()
        return cwd, [Path(cwd).resolve()]

    def get_session_prefixes() -> set[str]:
        # The agent owns the 'c'/'s' allowances so a session switch drops them
        # with the roots (#176); before it exists nothing has been allowed yet.
        return agent_holder[0].session_prefixes if agent_holder else set()

    def trust_dir(path: str) -> str:
        if agent_holder:
            return agent_holder[0].trust_root(path)
        return "ERROR: agent not ready"

    def get_intent() -> str:
        # What the model said on the step that proposed the action being gated
        # (#252) — late-bound off the agent like the scope and the allowances.
        return agent_holder[0].turn_intent() if agent_holder else ""

    def get_card_reason() -> str:
        # Why the agent needs a card for a command its sandbox cannot take
        # (epic #462) — late-bound like the rest.
        return agent_holder[0].shell_card_reason() if agent_holder else ""

    def get_gate() -> str:
        # Same late binding as get_intent, and the same hazard: the gates run
        # on the agent, the log lives here.
        return agent_holder[0].asking_gate() if agent_holder else ""

    def get_offer():
        # What the card offers to remember (#467 slice 2c) — the agent's own.
        return agent_holder[0].card_offer() if agent_holder else None

    agent: Agent | ClaudeMaxAgent
    if provider == "claude-max":
        # aliased so the annotation above binds the TYPE_CHECKING import,
        # not this function-local one (F823)
        from .claude_max import ClaudeMaxAgent as _ClaudeMaxAgent
        from .claude_max import api_key_warning

        warning = api_key_warning()
        if warning:
            print(f"{YELLOW}warning: {warning}{RESET}")
        agent = _ClaudeMaxAgent(
            model=model_name,
            approve=make_approver(
                args.ask_all, allow_path, logref, deny_path, get_scope,
                get_session_prefixes, trust_dir=trust_dir, get_intent=get_intent,
                get_card_reason=get_card_reason,
            ),
            approve_write=make_write_approver(logref, get_intent),
            approve_read=make_read_approver(
                logref, trust_dir=trust_dir, get_intent=get_intent
            ),
            approve_tool=make_tool_approver(
                logref, get_intent, get_gate, get_offer,
                get_scratch=get_scratch,
            ),
            approve_import=make_import_approver(logref, get_intent),
            echo=echo,
            stream=stream_line,
            max_steps=args.max_steps,
            cwd=cwd,
            context=context,
            on_message=logref.message,
            # Persist trace steps (no on_step: the terminal keeps its own flat
            # progress lines) so a session started in the CLI still reconstructs
            # its activity trace when later opened in the web UI.
            step_log=logref.step,
            command_log=logref.command_event,
            # Persist cwd moves / dir trusts so resume restores the workspace.
            state_log=logref.workspace,
            on_token=print_token if stream_answers else None,
            job_log_dir=state_dir / "jobs",
            lessons_path=lessons_path,
            status=_timer,
            state_dir=state_dir,
            current_session=lambda: logref.log.path,
            aliases=config.get("aliases"),
        )
    else:
        assert chat is not None  # None only for claude-max, handled above
        agent = Agent(
            model=model_name,
            client_chat=chat,
            approve=make_approver(
                args.ask_all, allow_path, logref, deny_path, get_scope,
                get_session_prefixes, trust_dir=trust_dir, get_intent=get_intent,
                get_card_reason=get_card_reason,
            ),
            approve_write=make_write_approver(logref, get_intent),
            approve_read=make_read_approver(
                logref, trust_dir=trust_dir, get_intent=get_intent
            ),
            approve_tool=make_tool_approver(
                logref, get_intent, get_gate, get_offer,
                get_scratch=get_scratch,
            ),
            approve_import=make_import_approver(logref, get_intent),
            echo=echo,
            stream=stream_line,
            num_ctx=args.num_ctx,
            max_steps=args.max_steps,
            think=args.think,
            cwd=cwd,
            context=context,
            on_message=logref.message,
            # Persist trace steps (no on_step: the terminal keeps its own flat
            # progress lines) so a session started in the CLI still reconstructs
            # its activity trace when later opened in the web UI.
            step_log=logref.step,
            command_log=logref.command_event,
            # Persist cwd moves / dir trusts so resume restores the workspace.
            state_log=logref.workspace,
            on_token=print_token if stream_answers else None,
            job_log_dir=state_dir / "jobs",
            lessons_path=lessons_path,
            status=_timer,
            state_dir=state_dir,
            current_session=lambda: logref.log.path,
            semantic=SemanticIndex(state_dir),
            aliases=config.get("aliases"),
        )
        agent.provider = provider
    # The objective reaches the model through the per-task reminder (#432),
    # read through `logref` so a /resume or /new is read where it lives now.
    agent.objective_source = lambda: objective.read_current(
        logref.log.path
    )
    # The plan (#433), read from the same log.
    agent.plan_records = lambda: checklist.read_records(logref.log.path)
    agent_holder.append(agent)
    if _box is not None:
        _box.get_cwd = lambda: agent.cwd  # /cd path completion follows the agent
        _box.get_status = lambda: context_meter(
            fill() if (fill := getattr(agent, "current_context_fill", None)) else None
        )
    if history:
        agent.load_history(history)
        # Continue on the model the session last used, like /resume and the web's
        # cold open. A --model on the command line still wins: startup defaults
        # ($AISH_MODEL, config) are what the session's own model overrides, an
        # explicit flag is the user overriding the session on purpose.
        if recorded_spec and not explicit_model and recorded_spec != model_spec(agent):
            switch_model(agent, recorded_spec)
            logref.model(model_spec(agent))  # the log records what actually runs
        # Restore the workspace the session left off in (cwd + trusted dirs)
        # rather than reverting to the launch dir (issue #94).
        restored_cwd, trusted = SessionLog.restore_state(log.path)
        agent.restore_workspace(restored_cwd, trusted)
        agent.resume_turns(SessionLog.last_turn(log.path))
        agent.restore_opened_links(SessionLog.calls_that_ran(log.path))
        print(f"{DIM}resumed {len(history)} messages from {log.path.name}"
              f" · model {model_spec(agent)} · /help:{RESET}")
        resumed_chips = replay_history(history)

    if args.task:
        span_start = learning.log_size(logref.log.path)
        stamp_terminal_owner_ua(agent)
        try:
            result = agent.run_task(" ".join(args.task))
        except ModelUnavailable as exc:
            print(f"{RED}model unavailable:{RESET} {exc}{_backend_hint(agent)}")
            return 1
        # Recorded, never offered: no prompt follows a one-shot run (#446).
        learning_chip_after(agent, logref, span_start, " ".join(args.task), one_shot=True)
        if chip_stream is not None:
            chip_stream.close()
        clean, _chips = parse_reply_chips(result)
        if not stream_answers:
            print(f"{GREEN}{_plain(clean)}{RESET}")
        print_answer_images(agent, result)
        print_sources(agent)
        return 0

    if not history:  # a resumed session continues where it was — no big banner
        print(banner(f"model {args.model} · {log.path.name} · /help · Ctrl-D quits"))
    print_runs_notice(state_dir)
    # quick-reply menu from the last answer; seeded from a resumed final answer (#167)
    pending_chips: list[tuple[str, str]] = resumed_chips
    while True:
        try:
            task = read_task(agent.cwd).strip()
        except EOFError:
            print()
            return 0
        except KeyboardInterrupt:
            print(f"{DIM}(input cleared — Ctrl-D or /quit to exit){RESET}")
            continue
        # A bare number selects the matching quick-reply chip; anything else is a
        # normal message. Chips are one-shot — consumed by whatever comes next.
        selected = resolve_chip_selection(task, pending_chips)
        if selected != task:
            print(f"{BOLD}❯{RESET} {_plain(selected)}")
        task = selected
        pending_chips = []
        if task in ("exit", "quit"):
            return 0
        if task == "clear":  # parity with plain 'exit' — no slash needed
            task = "/clear"
        if not task:
            continue
        try:
            if task.startswith("/"):
                # /learn and /feedback expand to a task prompt (recall + diff
                # approvals apply); every other slash is handled inline.
                expanded = parse_learn(task, lessons_path) or parse_feedback(task)
                if expanded is None:
                    if handle_slash(
                        task, agent, logref, state_dir,
                        config_path=config_path, chips_out=pending_chips,
                    ) == "exit":
                        return 0
                    continue
                task = expanded
            if task.startswith("!"):
                command = task[1:].strip()
                if command:
                    logref.command(command, "user-direct")
                    try:
                        agent.run_user_command(command)
                    except KeyboardInterrupt:
                        print(f"\n{YELLOW}(command interrupted){RESET}")
                continue
            try:
                span_start = learning.log_size(logref.log.path)
                stamp_terminal_owner_ua(agent)
                result = agent.run_task(task)
                # Before the tracker starts writing beside it: the detector's
                # record belongs to this task (#446).
                offer_lesson = learning_chip_after(agent, logref, span_start, task)
                # After a turn ends, the evidence store is swept to its budget
                # (#352) — here as in the web server, never inside a tool call.
                _sweep_turns(state_dir)
                track_in_background(agent, logref, state_dir)
                if chip_stream is not None:
                    chip_stream.close()
                clean, pending_chips = parse_reply_chips(result)
                if offer_lesson:
                    pending_chips.append((learning.CHIP_LABEL, learning.CHIP_PAYLOAD))
                if not stream_answers:
                    print(f"\n{GREEN}{_plain(clean)}{RESET}")
                print_answer_images(agent, result)
                print_sources(agent)
                print_chip_menu(pending_chips)
            except KeyboardInterrupt:
                print(f"\n{YELLOW}(task interrupted){RESET}")
            except ModelUnavailable as exc:
                print(f"\n{RED}model unavailable:{RESET} {exc}{_backend_hint(agent)}")
        except SessionLogMoved as exc:
            # A resumed chat whose log another client trashed before this one
            # wrote anything (#177): the write was refused rather than a stub
            # created under the live name. Nothing was recorded; the prompt
            # comes back and the person decides what to do with the chat.
            print(f"\n{RED}{exc}{RESET}")


if __name__ == "__main__":
    sys.exit(main())
