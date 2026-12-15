"""Interactive remote-view browser capture, viewport sizing, input replay, and failure reporting.

Extracted from `browser.py` so phone-driven view frames, detail patches,
CDP passkey suppression, dialog/upload handling, and redacted failure/console
capture live in a focused module.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import itertools
import json
import math
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from . import browse as browse_mod
from . import signin as signin_mod

if TYPE_CHECKING:
    from .browser import _Owner

VIEW_WIDTH = 1024
VIEW_HEIGHT = 1400
VIEW_JPEG_QUALITY = 50
VIEW_SCALE = 2

VIEW_DETAIL_MAX_SCALE = 4.0
VIEW_DETAIL_QUALITY = 60
VIEW_DETAIL_MAX_PIXELS = 12_000_000

_NO_NATIVE_CREDENTIAL_UI = """
try {
  delete window.PublicKeyCredential;
  Object.defineProperty(navigator, 'credentials', { get: () => undefined });
} catch (e) { /* a site that froze navigator keeps its passkeys; nothing to do */ }
"""

VIEW_SUPPRESS_PASSKEYS = True


async def _no_native_passkey_ui(owner: _Owner, page: Any) -> None:
    """Turn off native WebAuthn passkey UI at the browser domain, falling back to page script."""
    try:
        session = await page.context.new_cdp_session(page)
        await session.send("WebAuthn.enable", {"enableUI": False})
        owner.view_webauthn = session
        owner.view_passkeys = "browser"
    except Exception:  # noqa: BLE001 — degrade, do not dead-end
        await page.add_init_script(_NO_NATIVE_CREDENTIAL_UI)
        owner.view_passkeys = "page-script"


VIEW_DESKTOP_WIDTH = 1280

VIEW_MIN_W, VIEW_MAX_W = 320, 1920
VIEW_MIN_H, VIEW_MAX_H = 400, 2400


def view_size(width: object, height: object) -> tuple[int, int]:
    """Scale stage aspect ratio up to `VIEW_DESKTOP_WIDTH` within view bounds."""
    try:
        stage_w = int(float(str(width or 0))) or VIEW_WIDTH
        stage_h = int(float(str(height or 0))) or VIEW_HEIGHT
    except (TypeError, ValueError):
        stage_w, stage_h = VIEW_WIDTH, VIEW_HEIGHT
    stage_w = max(1, stage_w)
    w = VIEW_DESKTOP_WIDTH
    h = round(w * (stage_h / stage_w))
    return (
        max(VIEW_MIN_W, min(VIEW_MAX_W, w)),
        max(VIEW_MIN_H, min(VIEW_MAX_H, h)),
    )


VIEW_DRAG_MAX_POINTS = 400
VIEW_DRAG_MAX_SECONDS = 6.0


def drag_steps(path: object) -> list[tuple[float, float, float]]:
    """Convert `[x, y, ms]` samples into `(x, y, wait_seconds)` steps for pointer replay."""
    if not isinstance(path, list) or len(path) < 2:
        raise ValueError("a drag needs at least two points")
    points: list[tuple[float, float, float]] = []
    for item in path:
        if (
            not isinstance(item, (list, tuple))
            or len(item) != 3
            or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in item)
            or not all(math.isfinite(v) for v in item)
        ):
            raise ValueError("a drag point is [x, y, ms]")
        x, y, ms = (float(v) for v in item)
        if points and ms < points[-1][2]:
            raise ValueError("a drag's times must not go backwards")
        points.append((x, y, ms))
    if len(points) > VIEW_DRAG_MAX_POINTS:
        stride = len(points) / (VIEW_DRAG_MAX_POINTS - 1)
        released = points[-1]
        points = [points[int(i * stride)] for i in range(VIEW_DRAG_MAX_POINTS - 1)]
        points.append(released)
    total = max(0.0, (points[-1][2] - points[0][2]) / 1000)
    squeeze = VIEW_DRAG_MAX_SECONDS / total if total > VIEW_DRAG_MAX_SECONDS else 1.0
    steps = [(points[0][0], points[0][1], 0.0)]
    for (_, _, before), (x, y, ms) in itertools.pairwise(points):
        steps.append((x, y, max(0.0, (ms - before) / 1000) * squeeze))
    return steps


@dataclass
class Frame:
    """One rendered look at the page the owner is driving."""

    jpeg: bytes
    url: str
    title: str
    width: int = VIEW_WIDTH
    height: int = VIEW_HEIGHT
    error: str = ""
    focus: dict | None = None
    nav: int = 0
    signin: str = ""
    saved: str = ""
    asks_password: bool = False
    gen: int = -1
    settled: bool = False
    failures: list[dict] = field(default_factory=list)
    console: list[str] = field(default_factory=list)


async def _frame(
    owner: _Owner,
    click: tuple[float, float] | None = None,
    *,
    settle: bool = True,
) -> Frame:
    """Capture one viewport frame plus focus, failure, and password-ask metadata."""
    from . import browser as _browser

    _settle = _browser._settle
    _view_eval = _browser._view_eval
    _WATCH_JS = _browser._WATCH_JS
    FIRST_FRAME_MS = _browser.FIRST_FRAME_MS

    page = owner.view
    if settle:
        await _settle(page, probe=lambda: _view_eval(owner, page, _WATCH_JS))
    else:
        await page.wait_for_timeout(FIRST_FRAME_MS)
    waited = 0.0
    while owner.view_failures_pending > 0 and waited < VIEW_FAILURE_WAIT_S:
        await asyncio.sleep(0.05)
        waited += 0.05
    size = page.viewport_size or {"width": VIEW_WIDTH, "height": VIEW_HEIGHT}
    gen = await _view_eval(owner, page, _WATCH_JS)
    gen = gen if isinstance(gen, dict) else None
    asks_for_a_password = await _browser._has_password_field(page)
    if asks_for_a_password and (host := _browser.host_of(page.url or "")):
        owner.password_hosts.add(host)
    frame = Frame(
        jpeg=await page.screenshot(type="jpeg", quality=VIEW_JPEG_QUALITY),
        url=page.url or "",
        title=(await page.title()) or "",
        width=size["width"],
        height=size["height"],
        focus=await _browser._focus_info(
            page, click, lambda js: _view_eval(owner, page, js, quiet=False)
        ),
        nav=owner.navigations,
        gen=-1 if gen is None else int(gen.get("gen", -1)),
        asks_password=asks_for_a_password,
        settled=_browser._frame_count(page) <= 1 and _browser.already_finished(
            activity=gen, requests_in_flight=owner.view_requests
        ),
        failures=list(owner.view_failures),
        console=owner.view_console.shown(tuple(owner.view_secret_needles)),
    )
    if owner.navigations != owner.recorded_nav:
        owner.recorded_nav = owner.navigations
        _browser.remember_page(frame.url, frame.title, cold=owner.view_cold)
    return frame


def _note_visit(owner: _Owner, url: str) -> None:
    """Remember a visited host for recent-sites UI."""
    from . import browser as _browser

    host = _browser.host_of(url)
    if host:
        owner.view_hosts.add(host)


def view_open(
    url: str,
    *,
    width: object = None,
    height: object = None,
    cold: bool = False,
    handoff_key: str = "",
    timeout: float = 120.0,
) -> Frame:
    """Start a remote view at `url` (or adopt a live `handoff_key` browse tab)."""
    from . import browser as _browser

    reason = _browser.unavailable_reason()
    if reason:
        raise _browser.BrowserUnavailable(reason)
    url = "" if (handoff_key and not str(url or "").strip()) else _browser.as_address(url)
    w, h = view_size(width, height)

    async def job(owner: _Owner) -> Frame:
        if handoff_key:
            return await _browser._open_view(
                owner, url, w, h, cold=cold, handoff_key=handoff_key
            )
        return await _browser._open_view(owner, url, w, h, cold=cold)

    return _browser._submit(job, timeout)


def _count_navigation(owner: _Owner, page: Any, frame: Any) -> None:
    """Track main-frame navigations while `page` is the active remote view."""
    if not getattr(page, "_aish_view_active", True):
        return
    try:
        if frame == page.main_frame:
            owner.navigations += 1
    except Exception:  # noqa: BLE001 — torn-down page counts nothing
        pass


def _count_requests(owner: _Owner, page: Any) -> None:
    """Keep a running count of in-flight requests from Playwright events (#223)."""
    owner.view_requests = 0

    def started(_request: Any) -> None:
        if getattr(page, "_aish_view_active", True):
            owner.view_requests += 1

    def ended(_request: Any) -> None:
        if getattr(page, "_aish_view_active", True):
            owner.view_requests = max(0, owner.view_requests - 1)

    page.on("request", started)
    page.on("requestfinished", ended)
    page.on("requestfailed", ended)


VIEW_FAILURE_EXCERPT = 300
VIEW_FAILURES_KEPT = 5
VIEW_FAILURE_WAIT_S = 1.5
WITHHELD_REPLY = "[withheld: the reply contained what you typed]"

VIEW_SHAPE_MAX = 400
TYPED_PASSWORD = "[typed password]"
VIEW_CONSOLE_KEPT = 8
WITHHELD_CONSOLE = "[withheld: the message contained what you typed]"


class ViewConsole(browse_mod.ConsoleLog):
    """Rolling view console messages, withholding lines carrying typed secrets."""

    __slots__ = ()

    def note(self, level: str, text: str) -> None:
        super().note(level, text)
        del self.lines[:-VIEW_CONSOLE_KEPT]

    def shown(self, needles: tuple[str, ...]) -> list[str]:
        return [
            WITHHELD_CONSOLE if needles and signin_mod.carries_secret(line, needles)
            else line
            for line in self.lines
        ]


def header_shape(headers: dict, needles: tuple[str, ...]) -> str:
    """Header names and value lengths (`x-*` first) without revealing values."""
    if not headers:
        return "none"

    def secret(text: str) -> bool:
        return bool(needles) and signin_mod.carries_secret(text, needles)

    names = sorted(headers, key=lambda n: (not str(n).lower().startswith("x-"), str(n)))
    shape = "{" + ", ".join(
        f"{'[withheld]' if secret(str(n)) else n}: "
        f"{TYPED_PASSWORD if secret(str(headers[n])) else f'text({len(str(headers[n]))})'}"
        for n in names
    ) + "}"
    if len(shape) > VIEW_SHAPE_MAX:
        shape = shape[: VIEW_SHAPE_MAX - 1] + "…"
    return shape


def request_shape(body: str | None, content_type: str, needles: tuple[str, ...]) -> str:
    """Field names, kinds, and lengths of a request body without ever exposing values."""
    if not body:
        return "no body"

    def secret(text: str) -> bool:
        return bool(needles) and signin_mod.carries_secret(text, needles)

    def kind(value: Any, depth: int) -> str:
        if isinstance(value, str):
            return TYPED_PASSWORD if secret(value) else f"text({len(value)})"
        if isinstance(value, bool):
            return "bool"
        if isinstance(value, (int, float)):
            return "number"
        if value is None:
            return "null"
        if isinstance(value, list):
            return f"list({len(value)})"
        if isinstance(value, dict):
            if depth >= 3:
                return f"object({len(value)})"
            return "{" + ", ".join(
                f"{'[withheld]' if secret(str(k)) else k}: {kind(v, depth + 1)}"
                for k, v in value.items()
            ) + "}"
        return type(value).__name__

    shape = ""
    if "json" in content_type or body.lstrip().startswith(("{", "[")):
        try:
            shape = kind(json.loads(body), 0)
        except ValueError:
            shape = ""
    if not shape and "x-www-form-urlencoded" in content_type:
        fields = urllib.parse.parse_qsl(body, keep_blank_values=True)
        shape = "{" + ", ".join(
            f"{'[withheld]' if secret(k) else k}: {kind(v, 1)}" for k, v in fields
        ) + "}"
    if not shape:
        shape = f"{len(body)} bytes of {content_type or 'unknown type'}"
    if len(shape) > VIEW_SHAPE_MAX:
        shape = shape[: VIEW_SHAPE_MAX - 1] + "…"
    return shape


def failure_report(
    method: str, url: str, status: int, body: str, needles: tuple[str, ...],
    sent: str = "", headers: str = "",
) -> dict:
    """Build a redacted error report for the owner's remote view."""
    parsed = urllib.parse.urlsplit(url)
    where = f"{parsed.scheme}://{parsed.netloc}{parsed.path}" if parsed.netloc else ""
    said = " ".join(body.split())[:VIEW_FAILURE_EXCERPT]
    if needles and (
        signin_mod.carries_secret(said, needles) or signin_mod.carries_secret(body, needles)
    ):
        said = WITHHELD_REPLY
    return {
        "method": method, "where": where, "status": int(status), "said": said,
        "sent": sent, "headers": headers,
    }


def _site(host: str) -> str:
    return ".".join(host.split(".")[-2:])


def keep_failures(failures: list[dict], page_url: str) -> list[dict]:
    """Keep up to `VIEW_FAILURES_KEPT` failure reports, evicting third-party trackers first."""
    from . import browser as _browser

    kept = list(failures)
    own = _site(_browser.host_of(page_url) or "")
    while len(kept) > VIEW_FAILURES_KEPT:
        foreign = [
            i for i, f in enumerate(kept)
            if _site(_browser.host_of(f["where"]) or "") != own
        ]
        del kept[foreign[0] if foreign else 0]
    return kept


def _watch_failures(owner: _Owner, page: Any) -> None:
    """Observe HTTP >= 400 responses on document/xhr/fetch for the owner's view."""
    from . import browser as _browser

    def note(response: Any) -> Any:
        async def _inner() -> None:
            try:
                request = response.request
                try:
                    body = await response.text()
                except Exception:  # noqa: BLE001 — status alone is still evidence
                    body = ""
                needles = tuple(owner.view_secret_needles)
                try:
                    sent = request_shape(
                        request.post_data,
                        str((request.headers or {}).get("content-type", "")),
                        needles,
                    )
                except Exception:  # noqa: BLE001
                    sent = "body could not be read"
                try:
                    headers = header_shape(await request.all_headers(), needles)
                except Exception:  # noqa: BLE001
                    headers = "headers could not be read"
                report = failure_report(
                    request.method, response.url, response.status, body, needles,
                    sent=sent if request.method != "GET" else "", headers=headers,
                )
                owner.view_failures = keep_failures(
                    [*owner.view_failures, report], page.url or ""
                )
            except Exception:  # noqa: BLE001
                pass
            finally:
                owner.view_failures_pending = max(0, owner.view_failures_pending - 1)
        return _inner()

    def seen(response: Any) -> None:
        if not getattr(page, "_aish_view_active", True):
            return
        with contextlib.suppress(Exception):
            if response.status >= 400 and (
                response.request.resource_type in _browser.VIEW_FAILURE_KINDS
            ):
                owner.view_failures_pending += 1
                asyncio.ensure_future(note(response))

    page.on("response", seen)


async def _note_dialog(owner: _Owner, page: Any, dialog: Any) -> None:
    if getattr(page, "_aish_view_active", True):
        owner.notice = f"the page said: {dialog.message[:200]}"
    try:
        await dialog.dismiss()
    except Exception:  # noqa: BLE001 — already gone
        pass


async def _refuse_upload(owner: _Owner, page: Any, chooser: Any) -> None:
    if getattr(page, "_aish_view_active", True):
        owner.notice = (
            "this page asked to upload a file — the picker is a native dialog on "
            "the Mac and cannot be shown here, so it was cancelled"
        )
    try:
        await chooser.set_files([])
    except Exception:  # noqa: BLE001 — cancelling dead chooser is fine
        pass


async def _open_view(
    owner: _Owner,
    url: str,
    w: int,
    h: int,
    *,
    cold: bool = False,
    handoff_key: str = "",
) -> Frame:
    from . import browser as _browser

    viewport = {"width": w, "height": h}
    clean_handoff = str(handoff_key or "").strip()
    if clean_handoff:
        if cold:
            raise _browser.BrowserUnavailable(
                "handoff cannot use the search profile — close or use owner profile"
            )
        session = owner.browse_pages.get(clean_handoff)
        if session is None:
            raise _browser.BrowserUnavailable(
                f"browse session {clean_handoff!r} is no longer open for handoff"
            )
        try:
            closed = session.page.is_closed()
        except Exception:  # noqa: BLE001
            closed = True
        if closed:
            owner.browse_pages.pop(clean_handoff, None)
            raise _browser.BrowserUnavailable(
                f"browse session {clean_handoff!r} tab was already closed"
            )
        prior_key = getattr(owner, "view_handoff_key", "")
        if prior_key and prior_key != clean_handoff:
            prior = owner.browse_pages.get(prior_key)
            if prior is not None:
                prior.paused_for_view = False
                prior.pause_reason = ""
                prior.paused_at = 0.0
                if prior.saved_viewport is not None:
                    with contextlib.suppress(Exception):
                        await prior.page.set_viewport_size(prior.saved_viewport)
                    prior.saved_viewport = None
        adopted = True
        page = session.page
        if session.saved_viewport is None:
            vp = getattr(page, "viewport_size", None)
            session.saved_viewport = dict(vp) if isinstance(vp, dict) else None
        prev_paused = session.paused_for_view
        prev_paused_at = session.paused_at
        try:
            with contextlib.suppress(Exception):
                await page.set_viewport_size(viewport)
            now = time.monotonic()
            session.paused_for_view = True
            session.paused_at = now
            session.touched = now
            owner.view_handoff_key = clean_handoff
            owner.view_cold = False
        except Exception:
            session.paused_for_view = prev_paused
            session.paused_at = prev_paused_at
            owner.view_handoff_key = ""
            raise
    else:
        adopted = False
        session = None
        await owner.close_now()
        args = [f"--window-size={w},{h}", "--window-position=-4000,-4000"]
        open_context = owner.cold_context if cold else owner.context
        context = await open_context(
            args=args, viewport=viewport, device_scale_factor=VIEW_SCALE
        )
        owner.view_cold = cold
        owner.view_handoff_key = ""
        page = await context.new_page()

    owner.navigations = 0
    owner.view_failures = []
    owner.view_failures_pending = 0
    owner.view_secret_needles = []
    owner.view_console = ViewConsole()
    owner.view_requests = 0
    owner.view = page
    with contextlib.suppress(Exception):
        page._aish_view_active = True
    owner.view_hosts = set()
    owner.view_touched = time.monotonic()

    if not (adopted and session is not None and session.view_listeners_attached):
        page.on("framenavigated", lambda f: _count_navigation(owner, page, f))
        page.on("dialog", lambda d: asyncio.ensure_future(_note_dialog(owner, page, d)))
        page.on("filechooser", lambda c: asyncio.ensure_future(_refuse_upload(owner, page, c)))
        _count_requests(owner, page)
        _watch_failures(owner, page)
        _browser._watch_console(
            page,
            lambda p=page: owner.view_console if getattr(p, "_aish_view_active", True) else None,
        )
        if VIEW_SUPPRESS_PASSKEYS:
            _no_native_passkey_ui = _browser._no_native_passkey_ui
            with contextlib.suppress(Exception):
                await _no_native_passkey_ui(owner, page)
        if adopted and session is not None:
            session.view_listeners_attached = True

    failed = ""
    current_url = str(getattr(page, "url", "") or "")
    target_url = str(url or "").strip()
    if target_url and not (adopted and current_url and current_url != "about:blank"):
        try:
            await page.goto(
                target_url, wait_until="domcontentloaded", timeout=_browser.NAV_TIMEOUT_MS
            )
        except Exception as exc:  # noqa: BLE001 — reported, never silently blank
            failed = f"could not open {target_url} ({type(exc).__name__})"
    owner.view_touched = time.monotonic()
    _note_visit(owner, page.url)
    try:
        frame = await _browser._frame(owner)
    except Exception:
        if adopted and session is not None:
            session.paused_for_view = False
            session.paused_at = 0.0
            owner.view = None
            owner.view_handoff_key = ""
            if session.saved_viewport is not None:
                with contextlib.suppress(Exception):
                    await page.set_viewport_size(session.saved_viewport)
                session.saved_viewport = None
        raise
    frame.error = failed
    return frame


def view_activity(timeout: float = 10.0) -> dict | None:
    """Cheap poll of the active view's generation, request count, and frame count."""
    from . import browser as _browser

    if _browser._no_browser_yet():
        return None

    _view_eval = _browser._view_eval
    _WATCH_JS = _browser._WATCH_JS

    async def job(owner: _Owner) -> dict | None:
        page = owner.view
        if page is None:
            return None
        state = await _view_eval(owner, page, _WATCH_JS)
        if not isinstance(state, dict):
            return None
        state["nav"] = owner.navigations
        state["frames"] = _browser._frame_count(page)
        owner.view_touched = time.monotonic()
        return state

    try:
        return _browser._submit(job, timeout)
    except Exception:  # noqa: BLE001 — failing probe reports cannot tell
        return None


def view_settled_frame(timeout: float = 30.0) -> Frame | None:
    """Capture again once the page has gone quiet, or None if there is no view."""
    from . import browser as _browser

    if _browser._no_browser_yet():
        return None

    async def job(owner: _Owner) -> Frame | None:
        if owner.view is None:
            return None
        return await _browser._frame(owner)

    try:
        return _browser._submit(job, timeout)
    except Exception:  # noqa: BLE001 — follow-up failure drops gracefully
        return None


@dataclass
class Detail:
    """A high-DPI capture of one rectangle of the remote-view viewport (#227)."""

    jpeg: bytes
    x: int
    y: int
    width: int
    height: int
    scale: float = 1.0
    nav: int = 0


def detail_request(
    x: object, y: object, width: object, height: object, scale: object,
    view_w: int, view_h: int,
) -> tuple[int, int, int, int, float]:
    """Clamp a detail clip rect and pixel budget to the viewport."""
    def num(v: object, fallback: float = 0.0) -> float:
        try:
            return float(str(v))
        except (TypeError, ValueError):
            return fallback

    s = max(1.0, min(VIEW_DETAIL_MAX_SCALE, num(scale, 1.0)))
    w = max(16.0, min(float(view_w), num(width, view_w)))
    h = max(16.0, min(float(view_h), num(height, view_h)))
    rx = max(0.0, min(float(view_w) - w, num(x)))
    ry = max(0.0, min(float(view_h) - h, num(y)))
    if w * h * s * s > VIEW_DETAIL_MAX_PIXELS:
        s = max(1.0, (VIEW_DETAIL_MAX_PIXELS / (w * h)) ** 0.5)
    return int(rx), int(ry), int(w), int(h), s


def view_detail(
    x: object, y: object, width: object, height: object, scale: object,
    timeout: float = 30.0,
) -> Detail | None:
    """Capture a sharper CDP clip of the open view without settling or interaction."""
    from . import browser as _browser

    async def job(owner: _Owner) -> Detail | None:
        page = owner.view
        if page is None:
            return None
        size = page.viewport_size or {"width": VIEW_WIDTH, "height": VIEW_HEIGHT}
        rx, ry, w, h, s = detail_request(
            x, y, width, height, scale, size["width"], size["height"]
        )
        owner.view_touched = time.monotonic()
        session = await page.context.new_cdp_session(page)
        try:
            shot = await session.send(
                "Page.captureScreenshot",
                {
                    "format": "jpeg",
                    "quality": VIEW_DETAIL_QUALITY,
                    "clip": {"x": rx, "y": ry, "width": w, "height": h, "scale": s},
                },
            )
        finally:
            with contextlib.suppress(Exception):
                await session.detach()
        return Detail(
            jpeg=base64.b64decode(shot["data"]),
            x=rx, y=ry, width=w, height=h, scale=s,
            nav=owner.navigations,
        )

    try:
        return _browser._submit(job, timeout)
    except Exception:  # noqa: BLE001 — no patch, no error
        return None


def view_act(action: str, **kwargs: Any) -> Frame:
    """Apply one owner interaction to the open remote view and return a Frame."""
    from . import browser as _browser

    async def job(owner: _Owner) -> Frame:
        page = owner.view
        if page is None:
            target = str(kwargs.get("url") or owner.last_url or "")
            if not target:
                raise _browser.BrowserUnavailable(
                    "the browser has nothing open — type an address above"
                )
            if not target.startswith(("http://", "https://")):
                target = "https://" + target
            vw, vh = view_size(kwargs.get("width"), kwargs.get("height"))
            frame = await _browser._open_view(owner, target, vw, vh)
            return frame
        clicked: tuple[float, float] | None = None
        if action == "click":
            clicked = (float(kwargs["x"]), float(kwargs["y"]))
            await page.mouse.click(*clicked)
        elif action in ("fill", "clear"):
            await page.keyboard.press("ControlOrMeta+a")
            if action == "clear":
                await page.keyboard.press("Delete")
            else:
                text = str(kwargs.get("text", ""))
                if text:
                    await page.keyboard.type(text, delay=12)
                else:
                    await page.keyboard.press("Delete")
                if kwargs.get("secret"):
                    owner.view_secret_needles.extend(signin_mod.secret_needles(text))
                    owner.pending_signin = _browser.host_of(page.url)
                    owner.pending_nav = owner.navigations
                    _browser._hold_credential(owner, page.url, text, kwargs.get("remember"))
                else:
                    _browser._hold_identifier(owner, page.url, text)
                if kwargs.get("submit"):
                    await page.keyboard.press("Enter")
        elif action == "type":
            await page.keyboard.type(str(kwargs.get("text", "")), delay=12)
        elif action == "key":
            await page.keyboard.press(str(kwargs.get("key", "Enter")))
        elif action == "choose":
            await page.select_option(":focus", str(kwargs.get("value", "")))
        elif action == "resize":
            rw, rh = view_size(kwargs.get("width"), kwargs.get("height"))
            await page.set_viewport_size({"width": rw, "height": rh})
        elif action == "scroll":
            at = kwargs.get("at")
            if (
                isinstance(at, (list, tuple)) and len(at) == 2
                and all(isinstance(v, (int, float)) and not isinstance(v, bool)
                        and math.isfinite(v) for v in at)
            ):
                await page.mouse.move(float(at[0]), float(at[1]))
            await page.mouse.wheel(0, float(kwargs.get("dy", 600)))
        elif action == "drag":
            steps = drag_steps(kwargs.get("path"))
            x, y, _ = steps[0]
            await page.mouse.move(x, y)
            await page.mouse.down()
            try:
                for x, y, wait in steps[1:]:
                    if wait:
                        await asyncio.sleep(wait)
                    await page.mouse.move(x, y)
            finally:
                await page.mouse.up()
        elif action == "back":
            try:
                await page.go_back(wait_until="domcontentloaded", timeout=_browser.NAV_TIMEOUT_MS)
            except Exception:  # noqa: BLE001 — nothing to go back to is not an error
                pass
        elif action == "goto":
            target = _browser.as_address(str(kwargs.get("url", "")))
            await page.goto(
                target, wait_until="domcontentloaded", timeout=_browser.NAV_TIMEOUT_MS
            )
        elif action == "refresh":
            await page.reload(wait_until="domcontentloaded", timeout=_browser.NAV_TIMEOUT_MS)
        else:
            raise ValueError(f"unknown view action {action!r}")
        owner.view_touched = time.monotonic()
        owner.last_url = page.url or owner.last_url
        _note_visit(owner, page.url)
        frame = await _browser._frame(owner, clicked, settle=False)
        if (
            owner.pending_signin
            and owner.navigations > owner.pending_nav
            and not frame.asks_password
        ):
            frame.signin = owner.pending_signin
            _browser._note_view_sign_in(owner, page.url)
            owner.signed_in_here.add(owner.pending_signin)
            owner.password_hosts.discard(owner.pending_signin)
            owner.pending_signin = ""
            frame.saved = _browser._save_held_credential(owner)
        if owner.notice:
            frame.error = owner.notice
            owner.notice = ""
        return frame

    return _browser._submit(job, 120.0)
