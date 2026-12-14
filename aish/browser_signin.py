"""Automatic sign-in replay, origin credential fence, and failure classification.

Extracted from `browser.py` so saved sign-in replay, Playwright request routing,
CAPTCHA/rejection inspection, and remote-view credential holding live in one
focused module (`_BODY_METHODS` stays in `browser.py`).
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import browse as browse_mod

if TYPE_CHECKING:
    from .browser import _Owner


def _b() -> Any:
    from . import browser as _browser

    return _browser


SIGNIN_VIS_JS = """
  const vis = (el) => {
    if (!el || el.disabled) return false;
    const r = el.getBoundingClientRect();
    return r.width > 1 && r.height > 1 && el.checkVisibility?.({
      checkOpacity: true, checkVisibilityCSS: true,
    }) !== false;
  };
"""

VISIBLE_PASSWORDS_JS = (
    "() => {" + browse_mod.DEEP_JS + SIGNIN_VIS_JS
    + "  return deepAll('input[type=password]').filter(vis).length;\n}"
)

SIGNIN_FORM_JS = "(expected) => {" + browse_mod.DEEP_JS + """
  // The origin is checked HERE, against the origin the credential was saved
  // for, and in the SAME step that tags the fields. Doing it in Python before
  // this call left a gap: the page could navigate in between, and the tags
  // would land on whatever arrived.
  if (location.origin !== expected) {
    return {ok: false, why: 'the page moved to ' + location.origin};
  }
""" + SIGNIN_VIS_JS + """
  // Through shadow roots, like `_has_password_field` already is: a login form
  // inside a web component used to read as "no password field on the page",
  // which fails closed — aish refuses to fill a credential it could have
  // filled — but is still a page the owner cannot sign into (#273).
  const pw = deepAll('input[type=password]').filter(vis);
  if (pw.length === 0) return {ok: false, why: 'no password field on the page'};
  if (pw.length > 1) return {ok: false, why: 'more than one password field'};
  const secret = pw[0];
  // A <form> is OPTIONAL, and requiring one is what broke this on the first
  // real site it met: linkedin.com renders its login as a React app with no
  // form element at all, which is the ordinary shape of a modern login page
  // rather than an edge case. Where a form DOES exist its declared
  // destination is still checked — it is a cheap early out — but the fence
  // that actually holds is at the network layer, because a form can be
  // submitted by JavaScript to anywhere regardless of its action.
  const form = secret.form;
  let target = '';
  if (form) {
    if ((form.getAttribute('method') || 'get').toLowerCase() !== 'post') {
      return {ok: false, why: 'the form is a GET, which would put the password in the URL'};
    }
    try { target = new URL(form.action, document.baseURI).origin; }
    catch (e) { return {ok: false, why: 'the form has no readable destination'}; }
    if (target !== expected) return {ok: false, why: 'the form sends to ' + target};
  }
  // Scope for the identifier: the form when there is one, otherwise the
  // nearest ancestor that holds the password field and a button. Never the
  // whole document — a page-wide search finds the newsletter box.
  let scope = form;
  if (!scope) {
    scope = secret.parentElement;
    while (scope && scope !== document.body &&
           !scope.querySelector('button, input[type=submit]')) {
      scope = scope.parentElement;
    }
    // The field's OWN root, never the document body. Inside a shadow root the
    // walk above runs out at the root — a ShadowRoot is not an Element, so
    // `parentElement` is null well before `document.body` — and falling back
    // to the body is precisely the page-wide search the comment above
    // forbids: it would tag the newsletter box as the identifier and type the
    // owner's username into it.
    scope = scope || secret.getRootNode();
  }
  const TEXTY = ['text', 'email', 'tel', 'number', ''];
  const ident = [...scope.querySelectorAll('input')].filter(
    (el) => TEXTY.includes((el.getAttribute('type') || '').toLowerCase()) && vis(el)
  )[0];
  secret.setAttribute('data-aish-signin', 'password');
  // The identifier is OPTIONAL. A "welcome back, <name>, enter your password"
  // page has no e-mail field at all — which is exactly the page linkedin.com
  // served — and refusing it would refuse the easiest sign-in there is.
  if (ident) ident.setAttribute('data-aish-signin', 'identifier');
  // Only a form's own submit button is ever pressed. With no form the submit
  // is the ENTER key, deliberately: choosing a button by its words on a login
  // page is how the model ended up pressing "Continue with Google".
  //
  // A genuine submit control is always preferred. Where the form has NONE,
  // the fallback is COUNTING and never reading: a form whose only visible
  // button is `type="button"` has exactly one thing that can be pressed, and
  // pressing it is the only gesture that submits anything. eon.pl is that
  // shape — `<button type="button" onclick="submitForm()">` is the whole of
  // its `#login-form`'s buttons — and excluding it left the replay with no
  // target at all, falling through to an Enter that is a NO-OP there: a POST
  // form with no default button and two text-entry fields performs no
  // implicit submission (WHATWG). Nothing was ever sent, on any attempt.
  //
  // The "Continue with Google" protection is preserved BY CONSTRUCTION and
  // not by vocabulary: a form carrying an SSO button beside its login button
  // has TWO buttons, so the count fails and the submit stays Enter, exactly
  // as before. No word list, no button text, no test id — those are the
  // things that made the model guess in the first place.
  //
  // And the count runs only where ENTER IS DEMONSTRABLY A NO-OP. WHATWG's
  // implicit submission performs no submission at all when a form has no
  // default button and MORE THAN ONE field that blocks implicit submission —
  // which is the eon.pl shape exactly, and the reason its Enter sent nothing.
  // Where the form has ONE such field, Enter submits it, so there is nothing
  // for a press to fix and the button is left alone: this can only ever
  // SUBTRACT presses, never add one, which is the only direction a heuristic
  // that picks a control without reading it may move in.
  //
  // The blocking set is the spec's own list, and a missing `type` is Text
  // (hence the '' entry) — the same reason TEXTY carries one. Counted through
  // the form's descendants rather than `form.elements`, so a field associated
  // by the `form=` attribute from outside is not counted: that undercounts,
  // which falls back to Enter, which is the safe side of this gate.
  const BLOCKS_IMPLICIT_SUBMISSION = [
    'text', 'search', 'url', 'tel', 'email', 'password', 'date', 'month',
    'week', 'time', 'datetime-local', 'number', '',
  ];
  let submit = null;
  if (form) {
    const pressable = [...form.querySelectorAll('button, input[type=submit]')].filter(
      (el) => vis(el) && (el.getAttribute('type') || '').toLowerCase() !== 'reset'
    );
    submit = pressable.filter(
      (el) => (el.getAttribute('type') || '').toLowerCase() !== 'button'
    )[0] || null;
    if (!submit && pressable.length === 1) {
      const blocking = [...form.querySelectorAll('input')].filter(
        (el) => BLOCKS_IMPLICIT_SUBMISSION.includes(
          (el.getAttribute('type') || '').toLowerCase()
        )
      );
      if (blocking.length > 1) submit = pressable[0];
    }
  }
  if (submit) submit.setAttribute('data-aish-signin', 'submit');
  return {
    ok: true, posts_to: target, page_origin: location.origin,
    identifier: !!ident, submit: !!submit, form: !!form,
  };
}
"""

# Read again immediately before the press. The tag survives a SAME-DOCUMENT
# change, so a page that rewrites `form.action` after it was checked would be
# submitted to the new destination with the credential already typed into it.
# This is the same fence `browse_act` keeps for an approved control: the thing
# that was checked has to be the thing that happens.
SIGNIN_STILL_OURS_JS = "(expected) => {" + browse_mod.DEEP_JS + """
  if (location.origin !== expected) return 'the page moved to ' + location.origin;
  // The SAME reach as the pass that wrote this tag. A writer that can see
  // into a shadow root and a reader that cannot is how the calendar came to
  // lose the field it had itself tagged (#273) — here it would have been
  // worse than useless: aish would tag the password field and then refuse to
  // type into it, reporting that the field was gone.
  const secret = deepOne('[data-aish-signin="password"]');
  if (!secret) return 'the password field is gone';
  const form = secret.form;
  if (form) {
    if ((form.getAttribute('method') || 'get').toLowerCase() !== 'post') {
      return 'the form stopped being a POST';
    }
    let target;
    try { target = new URL(form.action, document.baseURI).origin; }
    catch (e) { return 'the form has no readable destination'; }
    if (target !== expected) return 'the form now sends to ' + target;
  }
  return '';
}
"""

# A second factor is not a failure, and telling them apart is the difference
# between "sign in again" and "burn the one attempt on a good password".
SECOND_FACTOR_JS = "() => {" + browse_mod.DEEP_JS + """
  return deepAll('input').some((el) => {
  const auto = (el.getAttribute('autocomplete') || '').toLowerCase();
  const mode = (el.getAttribute('inputmode') || '').toLowerCase();
  const len = parseInt(el.getAttribute('maxlength') || '0', 10);
  return auto === 'one-time-code' || (mode === 'numeric' && len > 0 && len <= 8);
  });
}"""


# What a login page LOADS is what says it is protected by an anti-automation
# widget, and it says it the same way in every language (#320). This collects
# and judges nothing: addresses, class names and ids go to
# `signin.captcha_vendor`, which owns the vocabulary. Shadow roots are walked
# for the reason `SIGNIN_STILL_OURS_JS` walks them — a widget rendered into one
# is invisible to `querySelectorAll`.
CAPTCHA_MARKS_JS = "() => {" + browse_mod.DEEP_JS + """
  const marks = [];
  for (const el of deepAll('script[src], iframe[src]')) {
    const src = el.getAttribute('src') || '';
    if (src) marks.push(src.slice(0, 300));
  }
  for (const el of deepAll('[class*="captcha" i], [id*="captcha" i], [class*="turnstile" i]')) {
    // getAttribute, not .className: on an SVG element that property is an
    // SVGAnimatedString and stringifies to nothing useful.
    marks.push((el.getAttribute('class') || '') + ' ' + (el.getAttribute('id') || ''));
  }
  return marks.slice(0, 200);
}"""

# The brand name in the page's own words. `innerText`, not `textContent`, for
# the reason the link merge uses it: it is what the reader SEES, so a hidden
# template does not count as a declaration.
PAGE_TEXT_JS = "() => document.body ? document.body.innerText : ''"

# The page's own MACHINE-READABLE statement that it judged what was typed
# (#320). Both signals are ARIA, so both are the same in every language: a
# password box the page has marked `aria-invalid`, and the live regions a form
# announces an error through. Read BEFORE the submit as well as after, because
# a login page carrying an empty (or already-populated) alert region is the
# ordinary case — only what APPEARED can be an answer to what was sent.
SIGNIN_REJECTION_JS = "() => {" + browse_mod.DEEP_JS + """
  const said = [];
  for (const el of deepAll('[role="alert"], [role="alertdialog"], [aria-live="assertive"]')) {
    const text = (el.innerText || '').trim();
    if (text) said.push(text.slice(0, 200));
  }
  return {
    invalid: deepAll('input[type="password"][aria-invalid="true"]').length > 0,
    said: said,
  };
}"""


# Forced back to a PASSWORD box before the shutter, so the picture of the
# sign-in attempt renders the field as dots (#295, after #320).
#
# The danger is real and is visible in the owner's own eon.pl screenshot: a
# great many login pages carry a show-password toggle, and a toggled field is
# `type="text"` — plaintext in the picture. The site's own script may flip it
# whenever it likes. The tag aish wrote survives the flip, so the field is
# found whatever it has become.
#
# **It used to be EMPTIED, and that cost the owner the one thing the picture
# was for.** A blanked field is indistinguishable from a field that was never
# filled, so the picture could not answer *did the password get typed in at
# all* — which is the question he asks of it. Masking keeps the value and
# shows it as dots, so a filled field and an empty one look different again.
# The dot count leaks the length; his passwords are long and generated, so
# that is nothing, and it is a trade he made explicitly.
#
# What this enforces is exactly *the password is not rendered as TEXT in the
# field aish typed it into* — no wider. A page that mirrors the value into its
# own markup (a hand-rolled show-password writing into a <span>) is not a
# field, is not reachable this way, and was not reachable by the blanking
# either. The IDENTIFIER is deliberately left alone; #296 settled that the
# credential fenced here is the password and not the username.
#
# It reports what it did, because the caller REFUSES the shutter unless this
# came back clean. A field that cannot be CONFIRMED masked is an unknown about
# a document aish has typed his password into, which is a different thing from
# the browse path's unknown (there, aish has typed nothing and there is nothing
# to protect — see `_evidence_frame`).
#
# ORDERING, because a reader will wonder whether this can disturb the sign-in:
# it runs at the END of the attempt, after the form has been submitted or not
# and after the outcome has already been judged, on a page that is closed
# immediately afterwards. Setting `type` dispatches no input event and changes
# no value.
SIGNIN_MASK_JS = "() => {" + browse_mod.DEEP_JS + """
  const fields = deepAll('[data-aish-signin="password"]');
  let forced = 0;
  for (const el of fields) {
    if ((el.getAttribute('type') || '').toLowerCase() !== 'password') {
      try { el.type = 'password'; } catch (e) { return {ok: false}; }
      forced++;
    }
    // Read back from the LIVE property, never the attribute just written: an
    // element that is not an <input> at all, or one whose type the page put
    // straight back, answers here with what it really is. Fail closed.
    if ((el.type || '').toLowerCase() !== 'password') return {ok: false};
  }
  return {ok: true, fields: fields.length, forced: forced};
}"""



_SCAN_MAX_CHARS = 64_000


def _request_carriers(request: Any) -> list[str]:
    """The parts of a request that could carry a credential: its address, its
    body, its headers.

    Shared by the fence and by the capture-time watcher deliberately. A writer
    and a reader of the same fact must look in the same places — the lesson
    `SIGNIN_STILL_OURS_JS` records about shadow roots, one layer out: if
    capture cannot see a destination the fence can, the fence aborts the very
    request the owner's own sign-in makes."""
    parts: list[str] = []
    for read in (
        lambda: request.url or "",
        lambda: (request.post_data or "") if request.method.upper() in _b()._BODY_METHODS else "",
        lambda: "\n".join(str(v) for v in (request.headers or {}).values()),
    ):
        with contextlib.suppress(Exception):  # a dead request answers nothing
            if piece := read():
                parts.append(piece[:_SCAN_MAX_CHARS])
    return parts


def _carries_the_credential(request: Any, needles: Sequence[str]) -> bool:
    if not needles:
        return False
    return any(_b().signin_mod.carries_secret(part, needles) for part in _request_carriers(request))


@dataclass
class _CredentialWatch:
    """What the fence SAW of the credential itself during one sign-in (#320).

    The fence already recognises a credential-bearing request, so it is the one
    thing in this subsystem that can answer BOTH halves of *was the password
    refused?* — **did it ever leave**, and **what did the site say back**. They
    are different questions and this is deliberately one object, because the
    alternative is two observers with two definitions of "carries the
    credential", which is a second opinion about which request a status belongs
    to.

    `armed` is not decoration. `sent_to` being empty means two different things
    — nothing carrying the credential was let through, or nobody was looking —
    and only the first supports a claim about the password. Nothing may read
    `sent_to` without reading `armed`.
    """

    # Set once `page.route` has returned, so the handler below is installed.
    armed: bool = False
    # Origins of credential-bearing requests aish LET GO. Not "the site
    # received it": aish cannot see that, and this is the strongest true
    # statement available — the password left aish's hands towards this origin.
    sent_to: list[str] = field(default_factory=list)
    # Origins of credential-bearing requests aish ABORTED. A wrong-destination
    # replay: a fact about the credential, whatever the sign-in's own outcome.
    blocked: list[str] = field(default_factory=list)
    # Statuses the site ANSWERED credential-bearing requests with. A refusal
    # here is the one unambiguous "the site judged the value" there is —
    # `signin.refused_the_credential` owns which statuses count.
    answered: list[int] = field(default_factory=list)

    # Open only across the SUBMIT WINDOW — `_b()._sign_in_on` opens it immediately
    # before the press and closes it once the page has settled. Outside it
    # nothing is kept, so this is never a log of a browsing session.
    watching_traffic: bool = False
    # Method, origin and path of requests the fence did NOT recognise as
    # carrying the credential, in that window. **Diagnostic evidence about a
    # failure, and never a verdict** — see `signin.unrecognised_submission`.
    # It reaches the sentence the owner reads, and the one gesture-level brake
    # in `_press_the_button_again`, which it can only ever apply. It is not an
    # argument to `judge_a_failed_sign_in` and it sets neither `stale` nor
    # `tried`. It reaches the STORE only if some later edit makes an ending
    # that composes it also set `stale`, which is what
    # `test_no_summary_can_reach_DURABLE_storage` walks the failure table for.
    traffic: list[str] = field(default_factory=list)

    def note_sent(self, origin: str) -> None:
        if origin and origin not in self.sent_to:
            self.sent_to.append(origin)

    def note_blocked(self, origin: str) -> None:
        if origin and origin not in self.blocked:
            self.blocked.append(origin)

    def note_traffic(self, summary: str) -> None:
        """Keep one request summary, if the window is open and there is room."""
        if not self.watching_traffic or len(self.traffic) >= _b().signin_mod.REQUEST_MAX:
            return
        if summary and summary not in self.traffic:
            self.traffic.append(summary)

    @property
    def was_tried(self) -> bool:
        """Did the password actually go out? Only an ARMED watch may say yes."""
        return self.armed and bool(self.sent_to)

    @property
    def was_refused(self) -> bool:
        """Did the site answer a credential-bearing request with a refusal?"""
        return _b().signin_mod.refused_the_credential(self.answered)


async def _fence_the_origin(
    page: Any, record: Any, secret: str, watch: _CredentialWatch
) -> None:
    """Refuse, at the network, to let THE CREDENTIAL leave where it belongs.

    **This is the fence, and the DOM checks are only an early out.** A form's
    `action` is a declaration, and a login page can submit by JavaScript to
    whatever address it likes regardless of it — so checking the attribute
    answers a question the page is not obliged to answer honestly. Most modern
    login pages have no form at all (linkedin.com is a React app), which made
    the static check simultaneously too weak and, when it was mandatory, strong
    enough to refuse the ordinary case.

    What it fences is the credential and not the connection (#296). The first
    version aborted every request with a body going to another origin, which on
    a real commercial login page means the tracking pixel and the consent call
    — so it fired on virtually every site, and a page that legitimately posts
    credentials to an API subdomain had its sign-in prevented rather than
    merely misreported. aish holds the value here, so it can ask the only
    question that matters: is THIS request carrying it, and is it going
    somewhere the owner's own sign-in sent it? Everything else on the wire is
    none of the fence's business and passes unexamined and unreported.

    Only the ORIGIN of a recorded request is kept, aborted or allowed. The
    address itself may carry the credential in its query string, and these
    lists are pushed to his phone and written to the store.

    **It also reports what it let THROUGH and what came back** (#320). Both
    live here, in one `watch`, because the same look that decides whether to
    abort is the only observation of whether the password was tried at all —
    and because "carries the credential" must have exactly one definition and
    one set of needles. A second observer that matched differently would be a
    second opinion about which request a status belongs to, and it is the
    agreement between the two halves that decides whether a credential is
    retired.

    `watch` is filled in place rather than returned: the handlers outlive this
    call, and every request routed between here and the end of the sign-in is
    part of the answer."""
    needles = _b().signin_mod.secret_needles(secret)

    def carries(request: Any) -> bool:
        """Never raises: a request aish cannot read is a request it has nothing
        to say about, and a fence that hangs the page is worse than no fence."""
        try:
            return _carries_the_credential(request, needles)
        except Exception:  # noqa: BLE001
            return False

    def going_astray(request: Any) -> str:
        """The origin to refuse a credential-bearing request, or ""."""
        try:
            if _b().signin_mod.may_receive_credential(record, request.url):
                return ""
            return _b().signin_mod.origin_of(request.url) or "an unreadable address"
        except Exception:  # noqa: BLE001
            return ""

    def note_other_traffic(request: Any) -> None:
        """A request the fence did NOT recognise as carrying the credential,
        summarised to method, origin and path.

        **Only unrecognised requests, and that is a safety property rather than
        tidiness.** The summary keeps a PATH, and the path is one of the places
        `carries_secret` looks — so summarising a request that DID match could
        write the credential itself into a note. Recognised requests are
        already accounted for by `sent_to` and `blocked`, which keep origins
        and no path at all.

        The needle check afterwards can therefore only ever be redundant, which
        is exactly why it is there: this is the one place in the subsystem
        where being wrong once puts the password in front of the model."""
        with contextlib.suppress(Exception):  # a dead request describes nothing
            line = _b().signin_mod.request_summary(request.method, request.url)
            if line and not _b().signin_mod.carries_secret(line, needles):
                watch.note_traffic(line)

    async def decide(route: Any) -> None:
        # The abort and the continue are kept apart deliberately: a failed
        # abort must never fall through to letting the request go.
        carrying = carries(route.request)
        if not carrying:
            note_other_traffic(route.request)
        if carrying and (where := going_astray(route.request)):
            watch.note_blocked(where)
            with contextlib.suppress(Exception):
                await route.abort()
            return
        # Read while the request is still alive; a dead one answers nothing,
        # and the record.origin fallback keeps a send from going unrecorded
        # just because its address could not be read back.
        heading_for = record.origin
        if carrying:
            with contextlib.suppress(Exception):
                heading_for = _b().signin_mod.origin_of(route.request.url) or record.origin
        with contextlib.suppress(Exception):
            await route.continue_()
            # AFTER the continue returned, never before: a `sent_to` written
            # ahead of it would claim the password left on a request that was
            # never released. This is the whole positive signal, and the
            # ordering is what makes it true rather than probable.
            if carrying:
                watch.note_sent(heading_for)

    def note_status(response: Any) -> None:
        """The status the site gave a request that carried the credential.

        A refusal here is the one unambiguous "the site judged the value" there
        is, and it is the only reason left to retire a stored password without
        the page saying so in words."""
        with contextlib.suppress(Exception):  # a response aish cannot read says nothing
            if _carries_the_credential(response.request, needles):
                watch.answered.append(int(response.status))

    with contextlib.suppress(Exception):  # a page that takes no listener is not an error
        page.on("response", note_status)

    await page.route("**/*", decide)
    # LAST, after both observers are attached: `armed` is what licenses every
    # claim made from this watch afterwards, and a watch that is armed while
    # one of its halves is not up would license a claim nothing was watching.
    watch.armed = True


@dataclass(frozen=True)
class SignInObserved:
    """What was SEEN of one failed attempt — the inputs the failure table was a
    function of, kept as they were passed to it (#325).

    These four reached `signin.judge_a_failed_sign_in`, produced a token, and
    were then discarded: only the owner-facing SENTENCE survived, into the tool
    result and into `signins.json` as `suspect`. Prose both times. So nobody
    could check afterwards what aish had actually seen, which is the exact
    shape of the failure #320/#321 are about — a cause asserted in aish's own
    voice with no recorded observation able to contradict it.

    Every field is a thing aish OBSERVED and none of them names a cause.
    `declared_widget` in particular is a page DECLARATION: it never selected
    the outcome (`FAILED_CAPTCHA` was removed for doing exactly that) and
    recording it must not let it start.

    NO CREDENTIAL, by construction, like the result it rides on: four of the
    five are booleans, and the fifth is aish's own canonical brand name from
    `signin._CAPTCHA_TOKENS` — never a span of the page.
    """

    # The FENCE watched the value leave (`_CredentialWatch.was_tried`, which is
    # armed AND sent). An absence here is an absence from a matcher with
    # declared blind spots, never proof that nothing was sent.
    credential_seen_leaving: bool = False
    # The site answered a request the fence recognised as carrying the value
    # with a refusal status. 401 only — 403 is a bot wall.
    refusal_status: bool = False
    # The page's own machine-readable error APPEARED in answer to the submit
    # (`_said_no`): `aria-invalid`, or a live region that was not saying it
    # before. What it is a statement ABOUT is not settled by this field.
    page_said_no: bool = False
    # The anti-automation widget the login page declares about itself, or "".
    # An observation about the PAGE. It disqualifies `page_said_no` as a
    # judgement of the value and does nothing else — see `captcha_vendor`.
    #
    # Same fact as `SignInResult.captcha`, WIDER on purpose: that field carries
    # the declaration to the two sentences that speak it, and is empty on the
    # other two endings; this one is written for every judged ending, because a
    # record that described only the failures whose wording happened to want it
    # would be a selective account of what aish saw.
    declared_widget: str = ""
    # The page sent a BODY to one of the site's own origins in the submit
    # window (`signin.unrecognised_submission`, asked unconditionally here).
    # Recorded as the observation it is rather than as the derived fact the
    # wording uses: "aish could not recognise what it submitted" is this AND
    # NOT `credential_seen_leaving`, which a reader can compute and which two
    # separate fields cannot drift apart on.
    body_to_own_origin: bool = False


@dataclass
class SignInResult:
    """How an automatic sign-in went. Carries NO credential, by construction."""

    # THE SESSION CAME UP, and nothing weaker. It used to mean "the login page
    # stopped showing a password box", which a *forgot password* button and a
    # show-password toggle both produce with nothing signed in — so a wrong
    # press ended here, counted a use, and pushed "aish signed in". It is now
    # set only where the URL that walled was read afresh and stopped asking.
    ok: bool = False
    # A reason the owner can act on, or "" — never the model's to interpret
    # loosely: it is rendered verbatim above the untrusted-content banner.
    why: str = ""
    # The site asked for a code. Not a failure, and must never be recorded as
    # one: the password was almost certainly right.
    second_factor: bool = False
    # Should the stored credential stop being spent? Only when BOTH halves are
    # true (#320): aish WATCHED the password leave, and the site POSITIVELY
    # said it judged the value. Either alone was a verdict about something
    # nobody observed — see `_b()._sign_in_on`.
    stale: bool = False
    # The anti-automation widget the login page DECLARES — what it loads and
    # says about itself — when the session did not come up. An observation
    # about the page and nothing more: it is spoken as a declaration, and it
    # never selects the outcome or names the cause. It did both once, and the
    # sentence it produced — "reCAPTCHA refused the sign-in" — was said to the
    # owner for weeks about a widget that had never been given anything to
    # refuse (#321).
    #
    # **It is the same fact as `observed.declared_widget`, under a narrower
    # condition, and the two are not interchangeable.** This one is set on the
    # two endings whose SENTENCE mentions the declaration; that one is set on
    # every judged ending, because a record of what was observed may not be
    # selective about which failures it describes. Nothing in production reads
    # this field any more — the note routing that used to branch on it was
    # removed with the captcha outcome (`web.py`, both comments there) — so it
    # survives as the wording input it always was, plus the tests that pin it.
    # Retiring it is a real change and a deliberate one; do not do it by
    # noticing it here.
    captcha: str = ""
    # The form was FILLED and the submit gesture made. What separates "aish
    # got as far as pressing" from "aish stopped before typing" — the two need
    # different sentences, because "aish did not use it" is true of the second
    # and unknowable for the first once the watch may be blind.
    filled: bool = False
    # Was the credential SPENT? A refusal by the harness before the submit and
    # a refusal by the site after it call for opposite things to be said, and
    # "aish did not use it" is a false statement about the second.
    #
    # Set from what was OBSERVED, not from having reached the press: the fence
    # watched the value leave, or the SESSION CAME UP — which is proof it
    # arrived, whatever the fence saw. That second half is why it rests on the
    # confirmed ending and not on the login page moving on: a page that moved
    # on with no session behind it proves nothing about where the value went,
    # so the unconfirmed ending carries only what the fence watched.
    tried: bool = False
    url: str = ""
    # A picture of the page at the END of the attempt, success or failure
    # (#320), in the evidence-frame store — a REFERENCE, never the bytes. The
    # store is outside every workspace root (#318), which matters most here:
    # these are pictures of LOGIN PAGES. Before this
    # the replay took no snapshot at any point, so a sign-in that did not work
    # left the owner nothing to look at. `frame_skipped` says WHICH absence,
    # in the same closed vocabulary `Snapshot` uses.
    frame: str = ""
    frame_skipped: str = ""
    # What the LOGIN PAGE wrote to its own console during the attempt, bounded
    # and in the page's own words. A submit that never fired is a handler that
    # threw, and this is the only channel that carries the sentence saying so.
    #
    # It goes to the OWNER and never to the model, and that is a fence rather
    # than an oversight. The renewal note is aish's own voice ABOVE the
    # untrusted banner, where page-authored text may never be spoken; and
    # putting it below the banner instead would be a NEW INPUT SURFACE — the
    # model already reads the driven page, so that page's console is the same
    # document, but this is a different one it never asked for and cannot see.
    # A record may not become a channel. Same reasoning that keeps the picture
    # below off the browse `frame` key.
    console: list[str] = field(default_factory=list)
    # What the page was seen doing in the submit window, on a FAILED attempt:
    # method, origin and path, bounded, and only for the endings that CLAIM
    # nothing was seen leaving. Evidence about that claim, never a verdict —
    # it is composed into `why` and reaches nothing else.
    requests: list[str] = field(default_factory=list)
    # What was found sitting on top of the SIGN-IN BUTTON, when the press could
    # not land (#321). The sign-in path never asked this question at all, which
    # is why a banner over eon.pl's login button read as a credential replay
    # that mysteriously did nothing — and why four wrong diagnoses were argued
    # from page text over a day. aish's own observation, not the page's account
    # of itself, so it is spoken in aish's voice with the element's own name
    # quoted; and it rides out to the trace beside the picture.
    covered: str = ""
    # The TOKEN `signin.judge_a_failed_sign_in` returned, and the observations
    # it composed (#325). Both or neither: a token with no inputs beside it is
    # a rendering of the verdict, which is the one thing trace contract §4
    # forbids an evidence record to be.
    #
    # Set ONLY where the table actually ran — the form came back after the
    # submit. A success, a second factor, a press something covered and every
    # ending before the submit leave both empty, because no failure was judged
    # there and a token invented for them would be a verdict about an attempt
    # nothing evaluated.
    verdict: str = ""
    observed: SignInObserved | None = None


# What aish says when the form came back and nothing carrying the password was
# ever SEEN leaving the page. It is not a diagnosis of the site; it is the
# narrowest true statement aish can make about its own hands, and it is worded
# to what the fence can observe rather than to what happened — "the site never
# saw it" would be wider than the fence enforces, since a service worker or a
# value transformed in the page is invisible to it. The sentence it replaced
# ("the stored one looks stale") was a false statement about the owner's
# password, written to durable storage (#320).
#
# {gesture} names WHICH gesture was made, because the fact-the-gesture-the-
# absence is the whole report and the gesture is where the eon.pl lead was:
# "aish found no submit button" on a page whose login button the owner can
# SEE points straight at the code's own filter, where a cause-shaped sentence
# pointed away from it.
NEVER_SUBMITTED = (
    "aish filled the form, {gesture}, and never saw the password leave the "
    "page — so it could not confirm the form was submitted at all, and "
    "nothing has been learned about the saved sign-in"
)

# The two gestures a replay can make, said as what aish DID. The Enter one
# also says what aish did NOT find, because on a page whose button is
# `<button type="button">` that absence is aish's own doing and the sentence
# is where the owner can catch it.
GESTURE_CLICKED = "pressed the form's submit button"
GESTURE_ENTER = (
    "found no submit button on the form so it pressed Enter in the password "
    "field"
)

# The two observers disagree: the site answered a request that carried the
# password, and the route handler never recorded letting one go. One of them is
# wrong and there is no way to tell which, so this states the disagreement and
# acts on neither half. Saying it out loud matters — the shape it most likely
# has is a send aish cannot see (a service worker), which is exactly the blind
# spot the never-submitted verdict would otherwise hide behind.
CONTRADICTED = (
    "the site answered as though it had judged the saved password, but aish "
    "never saw the password leave the page — those cannot both be true, so "
    "nothing has been recorded about the saved sign-in"
)

# Appended to the observation when the failed page declares an
# anti-automation widget. The declaration is a real observation — the page
# loads the vendor's script and says so — and the owner needs it: it is a lead
# he can verify. What it may never be again is the stated cause. "The login
# page is protected by reCAPTCHA, which refused the sign-in" was said on every
# eon.pl attempt about a widget that was never given anything to refuse,
# because the submit never fired (#321) — a hypothesis in aish's voice,
# standing exactly where the evidence against it should have been. So the
# clause states the declaration, says in the same breath that the declaration
# is all that was observed, and stops.
DECLARED_WIDGET = (
    "; the page declares it is protected by {vendor} — a declaration aish "
    "observed on the page, not something aish saw act on this attempt"
)

# The blind-matcher case (#295): the page plainly sent a body to the site's own
# origin in the submit window, and nothing in it was recognised as carrying the
# password. Worded to what aish OBSERVED, because the honest sentence here is
# narrow: aish does not know the password was sent, and it no
# longer knows that it was not. A service worker, a WebSocket and a value
# hashed in the page are all invisible to the matcher — the blind spots
# `secret_needles` already declares — and this is the first outcome able to
# notice that one of them may have just happened.
SUBMITTED_UNRECOGNISED = (
    "aish filled the form, {gesture}, and the page then sent something "
    "to the site itself that aish did not recognise as carrying the password — "
    "so it cannot tell whether the password was submitted or not, and nothing "
    "has been learned about the saved sign-in"
)


# How many of the kept requests are SPOKEN. The full list rides on
# `SignInResult.requests` and the whole of it is what `unrecognised_submission`
# reads — a lower storage cap would let a busy SPA crowd the login POST out of
# the detection. This is a separate, smaller number because this sentence ends
# up in a Pushover body on his phone, where a dozen addresses is a wall he will
# not read; the count is named so the prose never claims to be the whole list.
_SPOKEN_REQUESTS = 5


def _submit_window(traffic: Sequence[str]) -> str:
    """The bounded account of the submit window, for the owner to read.

    Composed ONLY for the endings that claim an absence — where the password
    was observed leaving, the absence is not being asserted and this would be
    noise. Every clause names aish as the observer, because the fence sees what
    `page.route` routes and nothing else: "the page made no request" would be
    a statement about the site, and this can only ever be a statement about
    what aish saw."""
    if not traffic:
        return " (aish saw the page make no other request at all in the submit window)"
    spoken = list(traffic[:_SPOKEN_REQUESTS])
    rest = len(traffic) - len(spoken)
    more = f", and {rest} more" if rest > 0 else ""
    return (
        " (in the submit window aish saw the page make: "
        + "; ".join(spoken) + more + ")"
    )


# The fence is also the only witness, so a sign-in aish cannot watch is a
# sign-in aish will not make: with no witness there is no honest verdict
# afterwards, and the credential would be spent for nothing.
UNWATCHED = (
    "aish could not watch what the page sends, so it did not type the saved "
    "sign-in at all — the saved sign-in is untouched"
)

# A REASON CLAUSE for the ending #321 adds: the press never reached the button
# because something was on top of it, so the form was never submitted and the
# site was never asked anything. It is dropped into the HELD notes, which
# already say the saved sign-in is untouched and already name `/browser
# <host>`, so it states the reason and stops — the discipline `why` follows
# everywhere else here.
#
# The element is named because a refusal that names nothing teaches nothing:
# "aish could not press the button" is what the old ladder effectively said,
# and it is what a full day of wrong diagnosis was argued on top of. It is the
# page's own word for the element, so it is quoted and attributed.
COVERED_SUBMIT = (
    "something the page calls {by!r} was sitting on top of the sign-in button, "
    "so the press landed on that instead and the form was never submitted — a "
    "cookie or consent banner is the usual cause. The saved password never "
    "left the page, so nothing has been learned about it"
)


# The attempt ended on a page with no password box on it, and that is NOT a
# session. Two ordinary shapes reach here with nothing signed in:
#
#   THE PRESS NAVIGATED AWAY — *forgot password*, *create account*. The new
#     page has no password field, so the old test ended the attempt `ok=True`,
#     counted a use, and pushed "aish signed in" for a form that was never
#     submitted.
#   THE PRESS WAS A SHOW-PASSWORD TOGGLE — the field flips to `type="text"`,
#     so `input[type=password]` finds nothing on the very page that is still
#     sitting there asking for the password.
#
# So `ok` is earned by the SESSION, not by the login page moving on: the URL
# whose wall triggered this renewal is read again, afresh, and has to stop
# asking. Where no session exists the fresh read walls, and this is what the
# owner is told. Deliberately NOT gated on the fence having seen the credential
# leave — that would report a working sign-in as unconfirmed on every site
# inside the fence's declared blind spots (a service worker, a WebSocket, a
# value hashed in the page), which is the #296 failure by another name.
MOVED_ON_NO_SESSION = (
    "the page moved on, but the session did not come up — the page that was "
    "asking for a password is still asking for one when it is read again, so "
    "nothing has been learned about the saved sign-in"
)

# The same ending where the fresh read could not answer at all: the navigation
# failed, or the page would not say whether it holds a password box. aish saw
# no session and it also saw no wall, so it claims neither. "I do not know why"
# is an ordinary outcome here and gets ordinary words; inventing a cause is
# what this whole area is being repaired from.
COULD_NOT_CONFIRM = (
    "aish could not tell whether the session came up — the page that was "
    "asking for a password did not answer when it was read again, so nothing "
    "has been learned about the saved sign-in"
)


async def _signin_frame(owner: _Owner, page: Any) -> tuple[str, str]:
    """(stored path, reason there is none) for a picture of a sign-in attempt.

    The owner's oldest complaint about this feature is that it is invisible:
    the replay took **no snapshot at any point**, so when it failed there was
    nothing to look at, and two wrong diagnoses were argued from the page text
    alone. Same store, same reference discipline and same absence vocabulary as
    the browse frame — the bytes never enter a log, only a path does.

    **The masking is the whole difference from `_evidence_frame`.** This is the
    one page in aish that has had the owner's password typed into it, and while
    a password box renders as dots, a *field* is not obliged to still be a
    password box: a show-password toggle flips `type` to `text`. So the field
    aish tagged is forced back to `type="password"` first, and the shutter is
    refused if that could not be confirmed. That refusal is the mirror image of
    the one #320 removed from the browse path, and the difference is the point:
    there, aish had typed nothing and the unknown protected nothing; here, the
    unknown is about a document holding his credential.

    The field is masked rather than EMPTIED so the picture can still answer
    *was the password ever filled in* — dots for a filled field, nothing for an
    empty one. That question is why the owner asked for the picture.
    """
    try:
        masked = await page.evaluate(SIGNIN_MASK_JS)
    except Exception:  # noqa: BLE001 — a page that will not answer is an unknown
        masked = None
    if not (masked or {}).get("ok"):
        return "", _b().browse_mod.NO_FRAME_FAILED
    return await _b()._evidence_frame(owner, page, label="sign-in")


async def _press_the_button_again(
    page: Any, record: Any, watch: _CredentialWatch, *, was: str
) -> None:
    """A submit that did not fire gets ONE fallback gesture (#320).

    **This is not a second attempt at the credential — it is a second attempt
    at the BUTTON, and the difference is the whole justification.** The next
    reader will otherwise take it for a breach of *one attempt, never a retry*.
    That rule exists because a wrong password tried twice ticks the site's
    lockout counter; it is about the VALUE reaching the site. Here the fence
    has routed every request this page made and saw NONE of them carrying the
    password, so as far as anything can be observed the site has not seen the
    credential once and this is the first attempt at delivering it rather than
    the second. The value is already typed; only the gesture is repeated. (The
    fence's blind spots are the ones `secret_needles` already declares — a
    service worker, a WebSocket, a value transformed in the page — and on such
    a site this can be a genuine second delivery. It is bounded to one.)

    The lead this exists for is in the owner's own session logs, on this exact
    site: *"the click would not land, so aish pressed it with the keyboard, and
    nothing about that control or the address changed afterwards, so it may not
    have been registered."* Clicks not landing is documented eon.pl behaviour,
    and `element.click()` had no fallback and no verification that anything was
    sent.

    Five conditions, and every one of them is a way of being sure a first
    submission is not in flight — a double submission is the one thing this may
    not risk:

    1. **The submit was a CLICK.** With no form the submit already WAS Enter,
       and pressing it again is a repeat with no new information. Enforced by
       the caller, which only calls this when it pressed a button.

       **And where it IS a click, this gesture is worth less than it looks
       (#321).** Enter in the field submits the form the field belongs to — so
       it is a second, different route only where a form submission is what the
       button would have caused. A `<button type="button" onclick="…">` has no
       form submission behind it at ALL, and eon.pl's login button is exactly
       that: there, Enter in the field is not a weaker second attempt, it is a
       no-op. It costs nothing and is kept for the ordinary case; what actually
       stops that page is the covered report below, not this.
    2. **Nothing carrying the password has been let through, and nothing has
       come BACK.** The route handler records a send before `continue_`
       returns, so a request already on the wire is already in `sent_to` and an
       empty list is not a race. `answered` is the same guard from the other
       end and is not redundant with it: a page that got an answer to a
       credential-bearing request has plainly submitted, however that request
       left, so it closes the one gap `sent_to` has (#320).
    3. **Nothing UNRECOGNISED went to the site either** (#295). The submit
       window is open by the time the first press lands, so a body sent where
       the owner's own sign-in sends the password is visible here — and a page
       that posted to its own login endpoint has submitted, whether or not the
       matcher could read it. It covers condition 2's blind spot from the only
       other angle available. It can only ever suppress a press, never cause
       one, so it cannot make this riskier; and the eon.pl case this whole
       fallback exists for is untouched, because there the click does not land
       and the window is empty.
    4. **The page has not navigated.** A page that moved has acted on
       something, whatever the fence did or did not see.
    5. **It is still the page that was checked**, by the same fence the press
       itself asked — the tagged field present, the origin and the form's
       destination unchanged. A page that changed under us gets nothing.

    Once, by construction: straight-line code with no loop and one caller.
    """
    if watch.was_tried or watch.answered or not watch.armed:
        return
    if _b().signin_mod.unrecognised_submission(
        watch.traffic, [record.origin, *record.destinations]
    ):
        return
    try:
        if str(page.url or "") != was:
            return
        if await page.evaluate(SIGNIN_STILL_OURS_JS, record.origin):
            return
        field = await page.query_selector("[data-aish-signin='password']")
        if field is None:
            return
        # Focus the FIELD, not the button: the button already has focus from
        # the click that did not land, so Enter there would repeat the same
        # gesture. Enter in the field is the other way A FORM is submitted —
        # which is the whole reach of this fallback, and narrower than the
        # sentence that used to stand here (#321). Where the button is a
        # `<button type="button" onclick="…">` there is no form submission
        # behind it, so this is a no-op rather than a second attempt: it is
        # right for an ordinary login form and it can never rescue that one.
        # The failure it CANNOT reach is the one the covered report names.
        await field.focus()
        await page.keyboard.press("Enter")
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=_b().NAV_TIMEOUT_MS)
        except Exception:  # noqa: BLE001 — an SPA sign-in never navigates
            pass
        await page.wait_for_timeout(_b().SETTLE_MS)
    except Exception:  # noqa: BLE001 — a fallback that failed leaves the ending alone
        return


async def _sign_in_on(
    page: Any,
    record: Any,
    identifier: str,
    password: str,
    watch: _CredentialWatch,
    *,
    session_is_up: Callable[[], Awaitable[bool | None]],
) -> SignInResult:
    """Fill and submit the recorded login form on an already-open page.

    `session_is_up` is the only thing that may end this `ok`: it reads the URL
    that walled, afresh, and answers True (no password asked for), False (still
    walled) or None (it could not tell). It is handed in rather than done here
    because it needs a page of its OWN — this function has one page, the login
    page, and a login page that moved on says nothing about a session.

    `watch` is the fence's live account of the credential on the wire, and it
    is what makes the ending honest (#320). A password box on the screen
    afterwards is equally true of a rejected password, a submit that never
    fired, a bot wall, a page that has not navigated yet and a second-factor
    step that keeps the field on screen — so it decides nothing on its own.

    It carries both halves of the verdict: whether the value ever LEFT
    (`was_tried`) and what the site ANSWERED the requests that carried it
    with (`answered`). Neither alone retires a credential."""
    refused = (
        f"aish only ever types a credential at {record.origin}, the exact origin "
        "it was saved for"
    )
    if not watch.armed:
        # Before anything is typed. An unwatched sign-in cannot be judged
        # afterwards — the form coming back would be unattributable — and a
        # credential spent for an unattributable outcome is spent for nothing.
        return SignInResult(why=UNWATCHED, url=page.url or "")
    live = _b().signin_mod.origin_of(page.url or "")
    if live != record.origin:
        # A cheap early out. It is NOT the fence — the fence is inside the
        # evaluate below, which checks and tags in one step.
        return SignInResult(
            why=f"the sign-in page went to {live or 'somewhere else'} — {refused}",
            url=page.url or "",
        )
    try:
        found = await page.evaluate(SIGNIN_FORM_JS, record.origin)
    except Exception as exc:  # noqa: BLE001 — a page that will not answer
        return SignInResult(why=f"could not read the sign-in form ({exc})", url=page.url)
    if not found.get("ok"):
        return SignInResult(
            why=f"{found.get('why', 'no usable sign-in form')} — {refused}",
            url=page.url,
        )
    # REAL keystrokes, for the reason `view_act` uses them: a site that listens
    # for key events (and a great many login forms do) sees nothing from fill().
    # The identifier is skipped when the page has no field for it — a "welcome
    # back, enter your password" page is a sign-in, not a broken one.
    steps = []
    if found.get("identifier") and identifier:
        steps.append(("[data-aish-signin='identifier']", identifier))
    steps.append(("[data-aish-signin='password']", password))
    for selector, value in steps:
        element = await page.query_selector(selector)
        if element is None:
            return SignInResult(
                why=f"the sign-in page changed while it was being filled — {refused}",
                url=page.url,
            )
        await element.click(timeout=_b().ACT_TIMEOUT_MS)
        await page.keyboard.press("ControlOrMeta+a")
        await page.keyboard.type(value, delay=12)

    # Nothing has been SENT yet — typing commits nothing. So the last thing
    # before the press is to ask the live page whether it is still the page
    # that was checked. A refusal here costs an unsent form; not asking costs
    # the credential.
    try:
        changed = await page.evaluate(SIGNIN_STILL_OURS_JS, record.origin)
    except Exception as exc:  # noqa: BLE001
        changed = f"the page stopped answering ({exc})"
    if changed:
        return SignInResult(
            why=f"{changed} while the form was being filled — {refused}, and "
            "nothing was sent",
            url=page.url,
        )

    # Read BEFORE the press, so the comparison after it is about the submit and
    # nothing else: a login page that always carries an alert region — a cookie
    # notice, a maintenance banner — would otherwise read as a rejection the
    # first time it was looked at.
    before = await _rejection_marks(page)

    # Only a control `SIGNIN_FORM_JS` tagged is ever pressed, and it tags one
    # only inside a form: a genuine submit control, or — where the form has
    # none — its single visible button, counted and never read. With no form,
    # or with more than one button to choose between, the submit is Enter,
    # which is the gesture that cannot land on "Continue with Google".
    submit = await page.query_selector("[data-aish-signin='submit']")
    was = page.url
    # The SUBMIT WINDOW opens here and closes once the page has settled, so
    # what is kept is the account of one gesture and not of a browsing session
    # (#295). It is opened before the press rather than after, because the
    # request the whole thing exists to notice is the one the press makes.
    watch.watching_traffic = True
    if submit is not None:
        try:
            await submit.click(timeout=_b().ACT_TIMEOUT_MS)
        except Exception:  # noqa: BLE001 — a press that would not land
            # **The press did not reach the button, and asking WHY is the whole
            # of #321.** This path never asked: `_uncover` existed one screen
            # over on the browse ladder and the credential replay did not call
            # it, so a consent banner over eon.pl's login button surfaced as a
            # sign-in that filled the form and then did nothing, with nothing
            # anywhere naming the cause. Four confident diagnoses were argued
            # on top of that silence and all four were wrong.
            #
            # A covered control is a REPORTED FAILURE and never a licence to
            # press something else: the only thing tried again is the same
            # button, and only after the consent list has actually cleared it.
            cover = await _b()._uncover(page, submit)
            if cover.by and not cover.dismissed:
                watch.watching_traffic = False
                return SignInResult(
                    why=COVERED_SUBMIT.format(by=cover.by),
                    covered=cover.by,
                    filled=True,
                    url=page.url,
                )
            # Either nothing was covering it — in which case this failed for a
            # reason aish cannot name and the endings below say exactly that —
            # or the cover came down and the same button gets its one retry.
            with contextlib.suppress(Exception):
                await submit.click(timeout=_b().ACT_TIMEOUT_MS)
    else:
        await page.keyboard.press("Enter")
    try:
        await page.wait_for_load_state("domcontentloaded", timeout=_b().NAV_TIMEOUT_MS)
    except Exception:  # noqa: BLE001 — an SPA sign-in never navigates
        pass
    await page.wait_for_timeout(_b().SETTLE_MS)

    if submit is not None:
        await _press_the_button_again(page, record, watch, was=was)
    watch.watching_traffic = False

    if await _b()._has_password_field(page):
        # The form came back. That means THE SESSION DID NOT COME UP, and
        # nothing more (#320) — it is equally the shape of a CAPTCHA refusing
        # the automation, a submit that never fired, a bot wall and an SPA that
        # had not navigated yet. Reading it as "the site refused the value" is
        # what wrote a false statement about the owner's password onto durable
        # storage and destroyed a working credential, twice.
        #
        # Two independent observations decide what happened, and the
        # composition of them lives in `signin.judge_a_failed_sign_in` so that
        # nobody can quietly collapse it back to one test:
        #
        #   DID IT LEAVE   — the fence watched every request this page made and
        #                    knows which of them carried the value.
        #   DID THE SITE JUDGE IT — a refusal status on one of those requests,
        #                    or the page's own machine-readable error.
        #
        # A credential is retired only when BOTH are true.
        after = await _rejection_marks(page)
        vendor = await _captcha_vendor(page)
        # Three observations of THE CREDENTIAL plus the page's widget
        # declaration, which can only disqualify one of them — and the
        # submit-window traffic is deliberately not among any of it (#295).
        # Letting unrelated traffic decide whether a sign-in worked is the
        # #296 bug. Its only reach into this function is the WORDING chosen
        # below, on the endings that claim an absence; the verdict itself is
        # decided without it.
        said = _said_no(before, after)
        verdict = _b().signin_mod.judge_a_failed_sign_in(
            sent=watch.was_tried,
            refused_status=watch.was_refused,
            said_no=said,
            captcha=vendor,
        )
        # The page sent a body where the owner's own sign-in sends the
        # password. Asked unconditionally so that what is RECORDED is the
        # observation; the SENTENCE below still speaks only the derived fact,
        # which is this and nothing the fence recognised — a statement about
        # that silence, and one that sets no field on the result (not `stale`,
        # not `tried`).
        body_to_own_origin = _b().signin_mod.unrecognised_submission(
            watch.traffic, [record.origin, *record.destinations]
        )
        unrecognised = not watch.was_tried and body_to_own_origin
        observed = SignInObserved(
            credential_seen_leaving=watch.was_tried,
            refusal_status=watch.was_refused,
            page_said_no=said,
            declared_widget=vendor,
            body_to_own_origin=body_to_own_origin,
        )

        def judged(result: SignInResult) -> SignInResult:
            """Stamp the token and its inputs onto whichever ending happened.

            One stamp rather than a keyword pair per return, for the reason
            the shutter fires once in `job` and not at each of a dozen
            endings: a per-return copy is the one somebody forgets on the next
            ending added, and a failure recorded without its observations is
            precisely the state this record exists to end.
            """
            result.verdict = verdict
            result.observed = observed
            return result

        if verdict == _b().signin_mod.FAILED_REFUSED:
            # Both halves. The value went out and something said no to it —
            # one attempt, never a retry, because retrying is how an account
            # locks.
            return judged(SignInResult(
                why="the site refused the saved password, so aish will not try it again",
                stale=True,
                tried=True,
                filled=True,
                url=page.url,
            ))
        if verdict == _b().signin_mod.FAILED_CONTRADICTION:
            # The two observers disagree, and a disagreement is not a verdict.
            # `tried` is True because the answering half is the one that saw
            # something arrive: a request that got an answer was sent, however
            # it left. Nothing is written to the record either way.
            return judged(
                SignInResult(why=CONTRADICTED, tried=True, filled=True, url=page.url)
            )
        # The widget the page declares is APPENDED to the observation on the
        # two endings that end without a verdict, never made into one. There
        # used to be a FAILED_CAPTCHA verdict standing right here, selected by
        # a script tag, and its sentence — "the login page is protected by
        # reCAPTCHA, which refused the sign-in" — was a hypothesis in aish's
        # own voice: on eon.pl the widget was never given anything to refuse,
        # because the submit never fired (#321). Worse, the confident cause
        # replaced the observations (nothing left the page; the site said
        # nothing) that would have pointed at the true one. The declaration is
        # still worth saying — it is a real page fact and a lead the owner can
        # verify — so it rides along as exactly that, in `DECLARED_WIDGET`'s
        # words, which state its own evidentiary status.
        declared = DECLARED_WIDGET.format(vendor=vendor) if vendor else ""
        if verdict == _b().signin_mod.FAILED_NEVER_SENT:
            # The verdict is the same either way — nothing carrying the
            # password was recognised leaving, so the credential is untouched.
            # What changes is the sentence: a page that sent NOTHING and a page
            # that sent something aish could not read demand opposite next
            # steps, and until now both read as "never sent".
            gesture = GESTURE_CLICKED if submit is not None else GESTURE_ENTER
            return judged(SignInResult(
                why=(SUBMITTED_UNRECOGNISED if unrecognised else NEVER_SUBMITTED)
                .format(gesture=gesture)
                + _submit_window(watch.traffic)
                + declared,
                captcha=vendor,
                filled=True,
                requests=list(watch.traffic),
                url=page.url,
            ))
        # FAILED_UNEXPLAINED: it left, and nothing aish trusts judged it.
        # Saying "no reason given" plainly — rather than reaching for the most
        # plausible cause in view — is what keeps the blind spot visible: if
        # this ending is common somewhere, the instrumentation needs to say
        # more, not the sentence. Two wordings, because the observations
        # differ: `said` can be true here only on a widget-declaring page
        # (anywhere else it is a refusal), and there a fresh error message is
        # a real observation that "gave no reason" would erase — but not one
        # aish can read as being about the password, and the sentence says
        # both halves rather than picking one.
        if said:
            why = (
                "the sign-in did not go through — the page showed a new "
                "message after the submit, but aish cannot tell whether it "
                "was about the password, so the saved password was not judged "
                "and is untouched"
            )
        else:
            why = (
                "the sign-in did not go through and the site gave no reason for "
                "it — the saved password was never judged and is untouched"
            )
        return judged(SignInResult(
            why=why + declared,
            captcha=vendor,
            tried=True,
            filled=True,
            url=page.url,
        ))
    try:
        wants_code = bool(await page.evaluate(SECOND_FACTOR_JS))
    except Exception:  # noqa: BLE001
        wants_code = False
    if wants_code:
        return SignInResult(second_factor=True, tried=True, filled=True, url=page.url)

    # The page moved past the password. That is NOT the session coming up, and
    # treating it as such is what a wrong press turns into a false success:
    # *forgot password* navigates to a page with no password box, and a
    # show-password toggle leaves the same page with none either. So the claim
    # is checked where it is actually about — the URL whose wall triggered this
    # renewal, read AFRESH. No session, no unwalled read.
    #
    # `tried` follows the same evidence rule it always did, and only the
    # CONFIRMED ending may set it unconditionally: "the site advanced past the
    # password" is proof the credential arrived only once something is known to
    # be signed in. Unconfirmed, all that is known is what the fence watched.
    confirmed = await session_is_up()
    if confirmed is True:
        return SignInResult(ok=True, tried=True, filled=True, url=page.url)
    return SignInResult(
        why=MOVED_ON_NO_SESSION if confirmed is False else COULD_NOT_CONFIRM,
        tried=watch.was_tried,
        filled=True,
        url=page.url,
    )


async def _the_session_is_up(owner: _Owner, url: str) -> bool | None:
    """Read `url` on a FRESH page: True = it no longer asks for a password.

    The one question a sign-in's `ok` is allowed to rest on, asked where it is
    actually about. `url` is the address whose wall triggered the renewal — the
    model chose which URL triggers one, and it still chooses nothing about
    where the credential goes, so this adds no reach: it is the very read the
    caller is about to make anyway, made one moment earlier and thrown away.

    A page of its own, deliberately. The login page is where the wrong press
    landed, so anything read off it is a statement about that press; a new page
    at the walled URL carries the profile's cookies and nothing else, and if no
    session was established it walls exactly as it did before the attempt. It
    is also the only reader here with no blind spot to declare: a page that
    stopped answering after a press cannot make this one answer wrongly,
    because this one is a different document.

    Three values, and the third is not folded into the second: `None` is *aish
    could not tell*, which supports no claim in either direction and gets its
    own sentence at the ending. Resolving it to False would put the words "the
    session did not come up" in front of the owner on the evidence of a
    navigation timeout.

    The fence is NOT on this page and does not need to be: nothing is typed
    here, so there is no credential to fence.
    """
    try:
        context = await owner.context()
        page = await context.new_page()
    except Exception:  # noqa: BLE001 — a browser that died is not a wall either
        # And never a raise: this runs after the attempt, so throwing here
        # would cost the outcome, the picture and the console that go with it.
        return None
    # A page a read OWNS, like the login page beside it: a browse session must
    # not be able to adopt this tab, and its downloads are nobody's chat's.
    owner.read_pages.add(page)
    try:
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=_b().NAV_TIMEOUT_MS)
            await page.wait_for_timeout(_b().SETTLE_MS)
        except Exception:  # noqa: BLE001 — a read that did not happen is not a verdict
            return None
        asks = await _b()._password_field_state(page)
        return None if asks is None else not asks
    finally:
        owner.read_pages.discard(page)
        with contextlib.suppress(Exception):
            await page.close()


async def _captcha_vendor(page: Any) -> str:
    """The anti-automation widget this live page declares, or "".

    Structural on purpose: what the page LOADS and the class names it carries,
    plus the brand name in its own text. eon.pl declares reCAPTCHA in Polish,
    and the owner's pages are frequently not in English, so nothing here reads
    prose — `signin.captcha_vendor` owns the vocabulary and matches only tokens
    that survive translation."""
    marks: list[str] = []
    text = ""
    with contextlib.suppress(Exception):  # a page that will not answer declares nothing
        marks = [str(mark) for mark in (await page.evaluate(CAPTCHA_MARKS_JS)) or []]
    with contextlib.suppress(Exception):
        text = str((await page.evaluate(PAGE_TEXT_JS)) or "")
    return _b().signin_mod.captcha_vendor(marks, text)


async def _rejection_marks(page: Any) -> Any:
    """The page's machine-readable error state, or None when it will not say."""
    try:
        return await page.evaluate(SIGNIN_REJECTION_JS)
    except Exception:  # noqa: BLE001 — silence is not a rejection
        return None


def _said_no(before: Any, after: Any) -> bool:
    """Did the page declare, in answer to the submit, that it refused the value?

    Only what CHANGED counts. An alert region that was already showing was not
    provoked by the credential, and a page that will not answer either read
    says nothing at all — the safe direction, because the cost of a wrong yes
    is a working credential the owner has to re-record."""
    if not isinstance(after, dict):
        return False
    was = before if isinstance(before, dict) else {}
    if after.get("invalid") and not was.get("invalid"):
        return True
    already = {str(said) for said in was.get("said") or []}
    return any(str(said) not in already for said in after.get("said") or [])


def _signin_lines() -> list[str]:
    """The sign-ins aish can re-establish, for `/browser`.

    What it reports is what the store actually OWNS. It deliberately does not
    claim whether he is signed in right NOW: cookie presence is not session
    validity — eon.pl expires server-side in about fifteen minutes — and
    actually proving it would cost a Chrome launch and a navigation per row on
    a box that evicts the browser for memory. A row that lies is the failure
    #236 was about; a row that says less is not.

    `used Nx` therefore says what it counts and no more: sign-ins whose
    SESSION was seen to come up, since that is what `note_used` is now called
    on. It used to include attempts where a wrong button merely moved the
    login page along.

    Since #320 it also names the PICTURE of the last attempt, which is this
    subsystem's only door onto a sign-in that did not work: the replay runs
    unattended, on a Mac the owner is never sitting at, and until now it left
    nothing to look at."""
    records = _b().signin_mod.records()
    if not records:
        return []
    lines = ["", "aish can sign in to:"]
    for record in records:
        host = _b().host_of(record.origin)
        used = (
            f"used {record.used}x, last {record.last_used}"
            if record.used
            else "never used"
        )
        note = f" — NOT WORKING: {record.suspect}" if record.suspect else ""
        lines.append(f"  {host}  saved {record.saved} - {used}{note}")
        if picture := _last_attempt_line(record):
            lines.append(f"    {picture}")
    return lines


def _last_attempt_line(record: Any) -> str:
    """What to say about the picture of the last attempt, or "".

    The frame store is a bounded LRU, so a path that no longer resolves is the
    ORDINARY end of a frame's life and says **purged** — never "there was never
    a picture". Same three states `aish explain` reports for a browse frame,
    and for the same reason: absence has to say which absence."""
    if record.last_frame:
        try:
            there = Path(record.last_frame).exists()
        except OSError:  # an unreadable path is not a claim either way
            there = False
        return (
            f"picture of the last attempt: {record.last_frame}"
            if there
            else "picture of the last attempt: purged from the frame store"
        )
    if record.last_frame_skipped:
        return f"no picture of the last attempt — {record.last_frame_skipped}"
    return ""


def _hold_credential(owner: Any, url: str, password: str, remember: object) -> None:
    """Hold what he just typed into a password field, if he asked us to.

    **Consent is STICKY for the origin, for the life of this view**, and that
    is not laziness — it is the retry. A first attempt with the box ticked
    fails, the editor reopens with the box back at its default OFF, he types
    the correct password, and it would be dropped: the one attempt that
    actually worked is the one aish forgot to keep. Sticky consent makes the
    checkbox a statement about this sign-in rather than about one keystroke.

    Nothing is written here. `_b()._save_held_credential` is the only writer, and it
    runs only once the sign-in has been seen to work."""
    origin = _b().signin_mod.origin_of(url)
    if not origin:
        owner.pending_credential = {}
        return
    held = owner.pending_credential
    if held.get("origin") != origin:
        held = {"origin": origin, "identifier": "", "remember": False}
    held["url"] = url
    held["password"] = password
    if remember:
        held["remember"] = True
    owner.pending_credential = held
    if held.get("remember"):
        _b()._watch_where_the_credential_goes(owner)


def _watch_where_the_credential_goes(owner: Any) -> None:
    """Record the origins his OWN sign-in sends the password to (#296).

    The replay fence needs to know where the credential legitimately goes, and
    the only authority on that is the sign-in that worked — a login page may
    post to an API subdomain or a central identity host, and nothing the page
    declares about itself is obliged to say so. So it is watched, here, at the
    one moment aish can see it happen.

    Armed only once he has ticked the box, and it reads `pending_credential`
    on every request rather than closing over the value, so clearing that
    dict — which `_b()._save_held_credential` does — disarms it. Nothing is written
    or logged: the origins ride along with the value already being held, and
    only the origins are ever persisted."""
    page = owner.view
    if page is None or owner.credential_watch is page:
        return

    def note(request: Any) -> None:
        held = owner.pending_credential
        secret = held.get("password") or ""
        if not held.get("remember") or not secret:
            return
        if not _carries_the_credential(request, _b().signin_mod.secret_needles(secret)):
            return
        origin = _b().signin_mod.origin_of(request.url)
        seen = held.setdefault("destinations", [])
        if origin and origin not in seen:
            seen.append(origin)

    with contextlib.suppress(Exception):  # a watcher that will not attach is not an error
        page.on("request", note)
        owner.credential_watch = page


def _hold_identifier(owner: Any, url: str, value: str) -> None:
    """Remember the last ordinary field he filled at this origin.

    A password alone re-establishes nothing — the form wants an identifier, and
    in a two-step flow it was typed on a page that no longer exists by the time
    the password is. Reading it back is allowed where reading a password is
    not: the frame already ships everything visible, so an ordinary field's
    value is not new exposure."""
    origin = _b().signin_mod.origin_of(url)
    if not origin or not value.strip():
        return
    held = owner.pending_credential
    if held.get("origin") != origin:
        held = {"origin": origin, "remember": False}
    held["identifier"] = value
    owner.pending_credential = held


def _save_held_credential(owner: Any) -> str:
    """Write the held sign-in, now that it has been seen to work. Returns the
    origin saved, or "" — never raises into a frame."""
    held, owner.pending_credential = owner.pending_credential, {}
    if not held.get("remember") or not held.get("password"):
        return ""
    try:
        record = _b().signin_mod.save(
            held.get("url", ""),
            held.get("identifier", ""),
            held["password"],
            today=time.strftime("%Y-%m-%d"),
            destinations=held.get("destinations", []),
        )
    except Exception:  # noqa: BLE001 — a failed save must not cost him the frame
        return ""
    return record.origin


def sign_in(
    url: str, *, at: str = "", timeout: float = 120.0
) -> SignInResult | None:
    """Re-establish the owner's session at this URL's origin, or None when
    there is nothing stored for it.

    Never called by the model, and it takes no model-supplied argument beyond
    the URL that was already being read. The page it drives is the one the
    OWNER recorded, not the one that was asked for.

    **`at`** is the one exception, and it is bounded by the recording: an act
    that LANDED on his login page hands in the address it landed at, query and
    all, so the site's return address survives the sign-in. It is loaded on a
    fresh page by aish's own navigation exactly as `record.url` would be, and
    it is refused unless it is the same login page (`signin.same_login_page`)
    both before the load and after it settled — a same-origin redirect after
    load would otherwise put the typing on a page nobody compared.

    **`url` is also what the outcome is judged against.** A sign-in's outcome
    is whether the session came up (#296), so the ending that claims one reads
    this URL again on a fresh page and requires that it has stopped asking for
    a password — see `_b()._the_session_is_up`. Every consumer of `ok` therefore
    inherits one honest claim rather than repeating the test: `note_used`, the
    push, both renewal notes in `web.py` and the `/browser` listing's counter.
    """
    record = _b().signin_mod.find(url)
    if record is None:
        return None
    if at and not _b().signin_mod.same_login_page(at, record.url):
        return SignInResult(
            why="the page is not the login page the sign-in was saved at"
        )
    login_page = at or record.url
    pair = _b().signin_mod.credential(record.origin)
    if pair is None:
        # The record says WHY it was marked, so that is what is said — "was
        # not accepted last time" was this line's own words for every suspect
        # record, including ones marked for reasons that were not the site
        # refusing anything (a blocked destination, for one). And a record
        # that is not suspect at all reaches here only when the Keychain
        # answered nothing, which is its own fact and not a refusal by anyone.
        marked = record.suspect or (
            "aish could not read the saved password back from the Keychain"
        )
        return SignInResult(
            why=(
                f"the saved sign-in for {record.origin} is not being tried again — "
                f"{marked}. Sign in at /browser {_b().host_of(url)} and it "
                "will be saved afresh"
            )
        )
    identifier, password = pair
    # Held out here so the outcome can be recorded after the job returns. What
    # it BLOCKED is deliberately NOT consulted for whether the sign-in worked
    # (see `_b()._record_the_outcome`); what it let THROUGH and what the site
    # ANSWERED are the two halves of whether the password may be called stale
    # at all (#320).
    watch = _CredentialWatch()
    # Cleared at the TOP, not only written at the bottom — the same reason
    # `_Seen.start_call` clears the browse frame (#320). An attempt that never
    # returns (a navigation timeout, a browser that died) never reaches
    # `_b()._record_the_outcome`, and a record still holding the last picture it
    # managed to take would present an older page as this attempt's.
    _b().signin_mod.note_frame(record.origin, path="", skipped="")

    async def job(owner: _Owner) -> SignInResult:
        if owner.view is not None:
            # No page is ever opened here, so the absence is named for the
            # reason it would have been named at the shutter.
            return SignInResult(
                why=_b().DRIVEN_BY_HAND, frame_skipped=_b().browse_mod.NO_FRAME_HANDS
            )
        context = await owner.context()
        page = await context.new_page()
        # Armed BEFORE the navigation, so a script that throws while the login
        # page is still loading is caught too — on this flow that is the most
        # likely place for it, since the widget the form depends on is what
        # fails to arrive.
        console = _b().browse_mod.ConsoleLog()
        _b()._watch_console(page, console)
        owner.read_pages.add(page)
        try:
            await page.goto(login_page, wait_until="domcontentloaded", timeout=_b().NAV_TIMEOUT_MS)
            await page.wait_for_timeout(_b().SETTLE_MS)
            await _b()._dismiss_consent(page)
            # Asked of the SETTLED page. Nothing has been typed yet, so a page
            # that moved is refused at no cost to the credential. What remains
            # is an in-document path change between here and the tagging; the
            # origin check inside `SIGNIN_FORM_JS` and the network fence still
            # hold across that gap, and the path is not re-asked there.
            if at and not _b().signin_mod.same_login_page(str(page.url or ""), record.url):
                outcome = SignInResult(
                    why="the login page moved to another address before anything "
                    "was typed"
                )
                outcome.frame, outcome.frame_skipped = await _b()._signin_frame(owner, page)
                outcome.console = console.drain()
                return outcome
            # Armed BEFORE anything is typed and left up through the submit and
            # the settle, so a delayed exfiltration is caught too.
            await _b()._fence_the_origin(page, record, password, watch)
            # The confirmation is a page of its own at the URL that walled, so
            # it is handed in as a capability rather than done inside: opening
            # it costs one navigation and is spent ONLY on the ending that
            # would otherwise claim a session, never on a failure.
            outcome = await _b()._sign_in_on(
                page, record, identifier, password, watch,
                session_is_up=partial(_b()._the_session_is_up, owner, url),
            )
            # Photographed HERE and not inside `_b()._sign_in_on` (#320): that
            # function returns from a dozen places, and a capture per return
            # is a capture somebody forgets on the thirteenth. One shutter,
            # after every ending, on the page as it actually finished — and
            # before the `finally` below closes it.
            outcome.frame, outcome.frame_skipped = await _b()._signin_frame(owner, page)
            # Drained beside the shutter and for the same reason: one place,
            # after whichever of a dozen endings happened, rather than a
            # capture per return that somebody forgets on the thirteenth.
            outcome.console = console.drain()
            return outcome
        finally:
            owner.read_pages.discard(page)
            with contextlib.suppress(Exception):
                await page.close()

    result = _b()._submit(job, timeout)
    incident = _b()._record_the_outcome(
        record, result, watch, when=time.strftime("%Y-%m-%dT%H:%M")
    )
    _b()._announce(record, result, incident=incident)
    return result


def _record_the_outcome(
    record: Any, result: SignInResult, watch: _CredentialWatch, *, when: str
) -> str:
    """Write what happened to the store, and return the incident text, if any.

    **The sign-in's outcome is whether the session came up, and nothing else**
    (#296). What the fence saw on the wire used to decide it, so a blocked
    tracking beacon reported a working sign-in as a failure and sent the owner
    off to do by hand a thing that was already done. That link is severed: the
    result travels back untouched.

    An incident is a fact about the CREDENTIAL, so it lands where facts about
    the credential land — the record is marked suspect, which is what stops the
    value being spent again, and he is pushed the address it was headed for.
    That happens whether or not the session came up, and it takes precedence
    over `note_used`, which would clear the very mark being set.

    **A password box is not a verdict** (#320). `result.stale` arrives set only
    when the fence WATCHED the password go out AND the site positively said it
    judged the value, so that is what gets written here. A submit that never
    fired, a press something was COVERING (#321), and one that simply did not
    get in all
    leave the record completely alone: nothing was learned about the password,
    and marking it destroys a credential whose only repair — re-recording it —
    fixes nothing that was observed to be wrong. This function does not
    re-derive the verdict; it writes what it is handed.

    The picture of the attempt is pointed at FIRST and unconditionally, so an
    ending that returns early below still replaces whatever the previous
    attempt left behind."""
    _b().signin_mod.note_frame(
        record.origin, path=result.frame, skipped=result.frame_skipped
    )
    if watch.blocked:
        text = (
            f"the page tried to send the saved password to {', '.join(watch.blocked)}, "
            "which is not where it goes when he signs in himself"
        )
        _b().signin_mod.note_failed(record.origin, why=text)
        return text
    if result.ok:
        _b().signin_mod.note_used(record.origin, when=when)
    elif result.stale:
        _b().signin_mod.note_failed(record.origin, why=result.why)
    return ""


def _announce(record: Any, result: SignInResult, *, incident: str = "") -> None:
    """Tell him aish used his credential — on the channel that needs no answer.

    A NOTICE, not a card. He has said he will not read a card per action, and
    he is right that a card tapped blind is worse than none; a push demands no
    decision and cannot be tapped through by accident. It is also rare by
    construction — once per lapse, not once per act. Never raises: a renewal
    must not fail because a phone is unreachable."""
    host = _b().host_of(record.origin)
    if incident:
        # The loudest thing that can happen here, and it outranks whether the
        # session came up: the credential is retired either way, so the message
        # he needs is the one that tells him to replace it.
        title = f"aish held your {host} password back"
        body = (
            f"{incident}. aish stopped that request"
            + (" — the session did come up" if result.ok else "")
            + f". Sign in at /browser {host} to save it afresh"
        )
    elif result.ok:
        title, body = f"aish signed in to {host}", "the session had lapsed"
    elif result.second_factor:
        title, body = f"{host} wants a code", "aish got as far as the second factor"
    else:
        # Every failure is pushed as the OBSERVATION `why` carries, plus the
        # one step that is his either way. A dedicated CAPTCHA push used to
        # sit here titled "{host} refuses an automatic sign-in" — a claim
        # about the site that nothing checked, sent to his phone on every
        # eon.pl attempt while the actual failure was a submit that never
        # fired (#321). A cause aish verified (the 401 ending) arrives here
        # too, inside `why`, because there the code checked it.
        title = f"aish could not sign in to {host}"
        body = f"{result.why} — open /browser {host} to sign in yourself"
    if result.frame and not result.ok:
        # Appended AFTER the branches, not inside one: the picture exists for
        # every ending, and the endings that most need looking at are exactly
        # the ones somebody would forget to add it to — the CAPTCHA push was
        # written without it. It names the DOOR rather than the path, because a
        # filesystem path on a phone is nothing he can act on (#320).
        body += " — there is a picture of the attempt; run /browser to find it"
    with contextlib.suppress(Exception):
        _b().notify.pushover(title, body)
