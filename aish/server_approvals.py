"""WebSocket bridge, streaming/status helpers, and browser approval callbacks for `aish-web`.

Extracted from `server.py` so the thread-to-event-loop `Bridge`, stdout
coalescing, status throttling, push/autonomy helpers, and `make_web_approvers`
live in a focused module.
"""

from __future__ import annotations

import contextlib
import os
import queue
import threading
import time
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from . import recipients

if TYPE_CHECKING:
    from . import scheduler as scheduling
    from .approval import AlwaysForSkill, Approved, Blocked, Denied, Licensed
    from .server import Session


class Bridge:
    """Bridges one session's agent worker thread to the event loop."""

    def __init__(self, get_loop, on_wait=None, session: str | None = None):
        self._get_loop = get_loop
        self.session = session
        self.viewers: set = set()
        self.pending: dict[str, queue.Queue] = {}
        self.transcript: list[dict] = []
        self.truncated = False
        self.total = 0
        self.on_wait = on_wait
        self.on_hold: Callable[[], Any] | None = None
        self.on_release: Callable[[], Any] | None = None

    def emit(self, event: dict, record: bool = True) -> None:
        loop = self._get_loop()
        if loop is None:
            self._put(event, record)
            return
        loop.call_soon_threadsafe(self._put, event, record)

    def record(self, event: dict) -> None:
        """Loop-thread-only synchronous record."""
        self._put(event, True)

    def _put(self, event: dict, record: bool) -> None:
        from . import server as _server

        if record:
            last = self.transcript[-1] if self.transcript else None
            if event["type"] == "token" and last and last["type"] == "token":
                last["text"] += event["text"]
            else:
                self.transcript.append(dict(event))
                self.total += 1
                if len(self.transcript) > _server.TRANSCRIPT_MAX:
                    del self.transcript[: len(self.transcript) - _server.TRANSCRIPT_KEEP]
                    self.truncated = True
        if self.session is not None and "session" not in event:
            event = {**event, "session": self.session}
        for client in self.viewers:
            client.outbox.put_nowait(event)

    def ask(self, event: dict) -> dict:
        """Emit an approval_request and block the worker until answer() responds."""
        event["id"] = uid = uuid.uuid4().hex
        slot: queue.Queue = queue.Queue(maxsize=1)
        self.pending[uid] = slot
        asked_at = time.monotonic()
        viewers_at_ask = len(self.viewers)
        self.emit(event)
        if self.on_hold is not None:
            loop = self._get_loop()
            if loop is not None:
                loop.call_soon_threadsafe(self.on_hold)
        if self.on_wait is not None:
            try:
                self.on_wait(event, bool(self.viewers))
            except Exception:  # noqa: BLE001 — notification must not break approval
                pass
        try:
            decided = dict(slot.get())
            decided["held_ms"] = round((time.monotonic() - asked_at) * 1000)
            decided["viewers_at_hold"] = viewers_at_ask
            return decided
        finally:
            self.pending.pop(uid, None)
            if self.on_release is not None:
                loop = self._get_loop()
                if loop is not None:
                    with contextlib.suppress(RuntimeError):
                        loop.call_soon_threadsafe(self.on_release)

    def answer(self, uid: str, value: dict) -> bool:
        slot = self.pending.get(uid)
        if slot is None:
            return False
        try:
            slot.put_nowait(value)
        except queue.Full:
            return False
        return True


class StreamCoalescer:
    """Batch run_command per-line output into larger WebSocket `stream` events (#109)."""

    MAX_LINES = 50
    MAX_BYTES = 16 * 1024
    MAX_DELAY = 0.1

    def __init__(self, emit_text: Callable[[str], None]) -> None:
        self._emit_text = emit_text
        self._buf: list[str] = []
        self._bytes = 0
        self._timer: threading.Timer | None = None
        self._lock = threading.Lock()

    def line(self, text: str) -> None:
        with self._lock:
            self._buf.append(text)
            self._bytes += len(text) + 1
            if len(self._buf) >= self.MAX_LINES or self._bytes >= self.MAX_BYTES:
                self._flush_locked()
            elif self._timer is None:
                self._timer = threading.Timer(self.MAX_DELAY, self._flush)
                self._timer.daemon = True
                self._timer.start()

    def flush(self) -> None:
        with self._lock:
            self._flush_locked()

    def _flush(self) -> None:
        with self._lock:
            self._flush_locked()

    def _flush_locked(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if not self._buf:
            return
        text = "\n".join(self._buf)
        self._buf = []
        self._bytes = 0
        self._emit_text(text)


class WebStatus:
    """Live-ticker sink: phase changes forwarded as unrecorded status events."""

    THROTTLE_SECS = 0.5

    def __init__(self, bridge: Bridge):
        self.bridge = bridge
        self._label = ""
        self._tokens = 0
        self._last = 0.0
        self._note_text = ""
        self._note_last = 0.0

    def start(self, label: str) -> None:
        self._label = label
        self._tokens = 0
        self._last = time.monotonic()
        self._note_text = ""
        self._note_last = 0.0
        self.bridge.emit({"type": "status", "state": "working", "label": label}, record=False)

    def note(self, text: str) -> None:
        now = time.monotonic()
        if text == self._note_text or now - self._note_last < self.THROTTLE_SECS:
            return
        self._note_text = text
        self._note_last = now
        self.bridge.emit(
            {"type": "status", "state": "working", "label": self._label, "note": text},
            record=False,
        )

    def add_tokens(self, count: int) -> None:
        self._tokens += count
        now = time.monotonic()
        if now - self._last >= self.THROTTLE_SECS:
            self._last = now
            self.bridge.emit(
                {
                    "type": "status",
                    "state": "working",
                    "label": self._label,
                    "tokens": self._tokens,
                },
                record=False,
            )

    def stop(self) -> None:
        self.bridge.emit({"type": "status", "state": "idle"}, record=False)


TRIGGERED_SAFE_TOOLS = frozenset({"gmail_label"})

OWNER_ADDRESSES = recipients.OWNER_ADDRESSES
_parse_recipients = recipients.parse
_all_recipients_owner = recipients.all_owner


def _host_arg(event: dict) -> str:
    url = str((event.get("args") or {}).get("url") or "")
    if not url:
        return ""
    try:
        return urlsplit(url).netloc
    except Exception:  # noqa: BLE001 — unparseable url has no host
        return ""


def _monitor_push(
    spec: scheduling.MonitorSpec,
    outcome: scheduling.MonitorOutcome | None,
    *,
    default: tuple[str, str],
) -> tuple[str, str] | None:
    """Completion push title/body for a monitor run (#5 S3), or None for silence."""
    from . import server as _server

    if outcome is None:
        return default
    status = outcome.status
    if spec.notify == _server.schedule.NOTIFY_NEVER:
        return None
    title = f"aish monitor {spec.task_id}"
    if status == _server.schedule.CHANGED:
        return (
            f"{title}: changed",
            outcome.summary[:300] or "the run reported a change and gave no one-line summary",
        )
    if spec.notify != _server.schedule.NOTIFY_ALWAYS:
        if outcome.cardless and status in (
            _server.schedule.UNCHANGED, _server.schedule.BASELINE
        ):
            reported = "no change" if status == _server.schedule.UNCHANGED else "its baseline"
            return (
                f"{title}: {status}, with changes attempted without a card",
                f"the run reported {reported} and attempted or made {outcome.cardless} "
                "change(s) "
                "without a card — the chat lists them",
            )
        return None
    if status == _server.schedule.UNREADABLE:
        return None if outcome.malfunction_pushed else (f"{title}: no verdict", outcome.detail)
    if status == _server.schedule.UNCHANGED:
        return (f"{title}: unchanged", "the run reported no change")
    if status == _server.schedule.BASELINE:
        return (
            f"{title}: baseline saved",
            "the first run saved the baseline to compare against",
        )
    return default


def _describe_hold(event: dict, *, terse: bool = False) -> str:
    """Short phrase describing a held approval_request for push notifications (#163, #348)."""
    kind = event.get("kind")
    if kind == "tool":
        tool = event.get("tool", "a tool")
        if terse:
            return f"{tool} on {host}" if (host := _host_arg(event)) else str(tool)
        if event.get("preview"):
            return f"{tool}: {event['preview']}"
        args = event.get("args") or {}
        detail = ", ".join(f"{k}={v!r}" for k, v in list(args.items())[:2])
        return f"{tool}({detail})" if detail else tool
    if kind == "command":
        command = str(event.get("command", ""))
        if terse:
            return f"run: {command.split()[0]}" if command.split() else "run a command"
        return f"run: {command}"
    if kind == "write":
        verb = event.get("verb", "write")
        return str(verb) if terse else f"{verb} {event.get('target', 'a file')}"
    if kind == "import":
        return "import a skill" if terse else f"import skill {event.get('skill', '')}"
    return "an action"


def _task_sender(session: Session) -> bool:
    """True when the session's task originated with the owner."""
    if session.last_task_from_owner is not None:
        return session.last_task_from_owner
    return session.origin == "user"


def _auto_safe(
    name: str, args: dict, origin: str, *, kept_outside: bool = False,
    scratch: os.PathLike | str | None = None,
) -> str | None:
    """Policy name authorizing a cardless tool call, or None when a card is needed (#377)."""
    from . import server as _server

    if _server.recipients.owner_scoped_send(name, args):
        return _server.recipients.OWNER_ONLY
    if policy := _server.vault_writes.owner_opted_write(name, args, scratch=scratch):
        return policy
    if origin != "user" and not kept_outside and name in _server.TRIGGERED_SAFE_TOOLS:
        return f"unattended: {origin}"
    return None


def card_latency(answer: dict) -> dict:
    """Extract non-negative card timing telemetry fields (#306, #348)."""
    timing: dict[str, int] = {}
    for field in ("held_ms", "shown_ms", "viewers_at_hold"):
        value = answer.get(field)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if value >= 0:
                timing[field] = int(value)
    return timing


def make_web_approvers(
    bridge, logref, allow_path, deny_path, ask_all, get_scope, trust_dir,
    get_origin=None, get_session_prefixes=None, get_intent=None,
    get_gate=None, get_card_reason=None, get_kept_outside=None,
    get_offer=None, get_scratch=None,
):
    """Build the five browser-backed approval callbacks for a web `Agent`."""
    from . import server as _server

    own_prefixes: set[str] = set()

    def session_prefixes() -> set[str]:
        return get_session_prefixes() if get_session_prefixes else own_prefixes

    def known_prefixes() -> frozenset:
        return frozenset(_server.load_prefixes(allow_path)) | session_prefixes()

    def origin_now() -> str:
        if get_origin is None:
            return "user"
        return get_origin() or "unknown"

    def consulted_prefixes() -> frozenset:
        if origin_now() != "user":
            return frozenset(session_prefixes())
        return known_prefixes()

    def intent() -> str:
        return (get_intent() if get_intent else "") or ""

    def gate() -> str:
        return (get_gate() if get_gate else "") or ""

    def carry_intent(request: dict) -> None:
        if said := intent():
            request["intent"] = said

    def record(
        command: str,
        decision: str,
        preview: str = "",
        card: dict | None = None,
        asked_by: str = "",
    ) -> None:
        logref.command(
            command,
            decision,
            intent(),
            preview,
            **card_latency(card or {}),
            asked_by=asked_by,
        )

    def resolve(uid: str, decision: str, comment: str = "") -> None:
        event = {"type": "approval_resolved", "id": uid, "decision": decision}
        if comment:
            event["comment"] = comment
        bridge.emit(event)

    def blocked(command: str, reason: str) -> Blocked:
        bridge.emit({"type": "echo", "text": f"✗ blocked ({reason}): {command}"})
        return _server.Blocked(reason)

    def ask_approval(command: str):
        reason = _server.check_denied(command, _server.load_prefixes(deny_path))
        if reason:
            record(command, f"blocked: {reason}", asked_by=_server.ASKED_BY_SHELL)
            return blocked(command, reason)

        cwd, roots = get_scope()
        must_ask = (get_card_reason() if get_card_reason else "") or ""
        if not ask_all and not must_ask and _server.is_auto_approvable(
            command, consulted_prefixes(), cwd=cwd, roots=roots
        ):
            bridge.emit({"type": "echo", "text": f"✓ auto-approved: {command}"})
            record(command, "auto", asked_by=_server.ASKED_BY_SHELL)
            return _server.AutoApproved(command, by_rule=not _server.is_read_only(command))

        def card_record(command: str, decision: str, **kw) -> None:
            record(command, decision, preview=must_ask, **kw)

        suggestions = _server.prefix_suggestions(command, consulted_prefixes())
        escapes = _server.escaping_dirs(command, cwd, roots) if cwd and roots else []
        request: dict[str, Any] = {
            "type": "approval_request",
            "kind": "command",
            "command": command,
            "destructive": _server.looks_destructive(command),
            "prefixes": suggestions,
            "escapes": escapes,
        }
        if must_ask:
            request["sandbox_note"] = must_ask
        carry_intent(request)
        answer = bridge.ask(request)
        action = answer.get("action")
        comment = str(answer.get("comment") or "").strip()

        def tagged(decision: str) -> str:
            return f"{decision} (feedback: {comment})" if comment else decision

        def granted(final: str = command):
            return _server.Approved(comment, final) if comment else final

        if action == "approve":
            card_record(
                command, tagged("approved"), card=answer, asked_by=_server.ASKED_BY_SHELL
            )
            resolve(request["id"], "approved", comment)
            return granted()
        if action == "approve_trust" and escapes:
            notes = [trust_dir(directory) for directory in escapes]
            bridge.emit({"type": "echo", "text": "✓ " + "; ".join(notes)})
            card_record(
                command,
                tagged(f"approved+trusted:{','.join(escapes)}"),
                card=answer,
                asked_by=_server.ASKED_BY_SHELL,
            )
            resolve(request["id"], "approved", comment)
            return granted()
        if action == "approve_session":
            session_prefixes().update(suggestions)
            bridge.emit(
                {"type": "echo", "text": f"✓ chat-allowed: {', '.join(suggestions)}"}
            )
            card_record(
                command,
                tagged("approved+session"),
                card=answer,
                asked_by=_server.ASKED_BY_SHELL,
            )
            resolve(request["id"], "approved", comment)
            return granted()
        if action == "approve_always":
            for prefix in suggestions:
                _server.save_prefix(allow_path, prefix)
            if origin_now() != "user":
                session_prefixes().update(suggestions)
            bridge.emit(
                {"type": "echo", "text": f"✓ always-allowed: {', '.join(suggestions)}"}
            )
            card_record(
                command,
                tagged(f"approved+always:{','.join(suggestions)}"),
                card=answer,
                asked_by=_server.ASKED_BY_SHELL,
            )
            resolve(request["id"], "approved", comment)
            return granted()
        if action == "edit":
            edited = str(answer.get("command") or "").strip()
            if edited:
                reason = _server.check_denied(edited, _server.load_prefixes(deny_path))
                if reason:
                    card_record(
                        f"{command} => {edited}",
                        f"blocked: {reason}",
                        card=answer,
                        asked_by=_server.ASKED_BY_SHELL,
                    )
                    resolve(request["id"], "denied")
                    return blocked(edited, reason)
                card_record(
                    f"{command} => {edited}",
                    tagged("edited"),
                    card=answer,
                    asked_by=_server.ASKED_BY_SHELL,
                )
                resolve(request["id"], "edited", comment)
                return granted(edited)
        card_record(command, tagged("denied"), card=answer, asked_by=_server.ASKED_BY_SHELL)
        resolve(request["id"], "denied", comment)
        return _server.Denied(comment) if comment else None

    def approve_write(plan) -> bool | Approved | Denied:
        verb = (
            "delete"
            if getattr(plan, "remove", False)
            else "create" if plan.is_new else "edit"
        )
        request: dict[str, Any] = {
            "type": "approval_request",
            "kind": "write",
            "verb": verb,
            "target": str(plan.target),
            "diff": plan.diff,
            "note": plan.note,
            "rule": plan.rule,
            "rule_verb": plan.rule_verb,
            "added": plan.added,
            "removed": plan.removed,
        }
        carry_intent(request)
        answer = bridge.ask(request)
        approved = answer.get("action") == "approve"
        comment = str(answer.get("comment") or "").strip()
        decision = "approved" if approved else "denied"
        record(
            f"{verb} {plan.target}",
            f"{decision} (feedback: {comment})" if comment else decision,
            card=answer,
            asked_by=_server.ASKED_BY_WRITE,
        )
        resolve(request["id"], decision, comment)
        if approved:
            return _server.Approved(comment) if comment else True
        return _server.Denied(comment) if comment else False

    def approve_read(path: str, reason: str = "sensitive") -> bool:
        directory = os.path.dirname(os.path.expanduser(path)) or "."
        escapes = [directory] if reason == "outside" else []
        request: dict[str, Any] = {
            "type": "approval_request",
            "kind": "read",
            "path": path,
            "reason": reason,
            "escapes": escapes,
        }
        carry_intent(request)
        answer = bridge.ask(request)
        action = answer.get("action")
        if action == "approve_trust" and escapes:
            bridge.emit({"type": "echo", "text": f"✓ {trust_dir(directory)}"})
            record(
                f"read {path}",
                f"approved+trusted:{directory}",
                card=answer,
                asked_by=_server.ASKED_BY_READ,
            )
            resolve(request["id"], "approved")
            return True
        approved = action == "approve"
        record(
            f"read {path}",
            "approved" if approved else "denied",
            card=answer,
            asked_by=_server.ASKED_BY_READ,
        )
        resolve(request["id"], "approved" if approved else "denied")
        return approved

    def approve_tool(
        name: str, args: dict, preview: str | None = None
    ) -> bool | Approved | Denied | Licensed | AlwaysForSkill:
        origin = origin_now()
        kept = bool(get_kept_outside()) if get_kept_outside is not None else False
        scratch = get_scratch() if get_scratch is not None else None
        auto = (
            None
            if gate() == _server.ASKED_BY_RULE
            else _server._auto_safe(name, args, origin, kept_outside=kept, scratch=scratch)
        )
        if auto:
            shown = ", ".join(f"{k}={v!r}" for k, v in args.items())
            record(f"tool {name}({shown})", f"auto ({auto})", asked_by=gate())
            bridge.emit({"type": "echo", "text": f"✓ auto-approved ({auto}): {name}"})
            return _server.Licensed(auto)
        request: dict[str, Any] = {
            "type": "approval_request",
            "kind": "tool",
            "tool": name,
            "args": args,
        }
        if preview:
            request["preview"] = preview
        offer = get_offer() if get_offer is not None else None
        offered = offer.skill if offer is not None else ""
        if offer is not None:
            request["always"] = offer.wire()
        carry_intent(request)
        answer = bridge.ask(request)
        action = answer.get("action")
        always = offer is not None and action == "approve_always_skill"
        approved = action == "approve" or always
        comment = str(answer.get("comment") or "").strip()
        decision = "approved" if approved else "denied"
        if always and not comment:
            decision = "approved+always-skill"
        elif always:
            bridge.emit({"type": "echo", "text": (
                f"Always for {offered} was not recorded: a comment holds the run"
            )})
        shown = ", ".join(f"{k}={v!r}" for k, v in args.items())
        record(
            f"tool {name}({shown})",
            f"{decision} (feedback: {comment})" if comment else decision,
            preview or "",
            card=answer,
            asked_by=gate(),
        )
        resolve(request["id"], "approved" if approved else "denied", comment)
        if always and not comment:
            return _server.AlwaysForSkill("web card")
        if approved:
            return _server.Approved(comment) if comment else True
        return _server.Denied(comment) if comment else False

    def approve_import(
        name, description, files, skipped, flags, dest, audit=None, update=None
    ):
        request: dict[str, Any] = {
            "type": "approval_request",
            "kind": "import",
            "skill": name,
            "description": description,
            "files": files,
            "skipped": skipped,
            "flags": flags,
            "dest": dest,
        }
        if audit is not None:
            request["audit"] = audit
        if update is not None:
            request["update"] = update
        carry_intent(request)
        answer = bridge.ask(request)
        approved = answer.get("action") == "approve"
        comment = str(answer.get("comment") or "").strip()
        decision = "approved" if approved else "denied"
        record(
            f"{'update' if update is not None else 'import'} skill {name}",
            f"{decision} (feedback: {comment})" if comment else decision,
            card=answer,
            asked_by=_server.ASKED_BY_IMPORT,
        )
        resolve(request["id"], decision, comment)
        if approved:
            return _server.Approved(comment) if comment else True
        return _server.Denied(comment) if comment else False

    return ask_approval, approve_write, approve_read, approve_tool, approve_import
