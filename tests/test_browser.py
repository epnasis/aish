"""The persistent browser reader, and the gate on reading as a signed-in owner.

Nothing here launches Chrome: `browser.read` / `open_for_login` are patched,
and conftest's `no_real_browser` makes any escape from that fail loudly.
"""

import asyncio
import inspect
import os
import pathlib
import time
import urllib.error

import pytest

from aish import browser
from aish import web as web_module


def _run(coro):
    """Drive one owner-loop coroutine to completion."""
    return asyncio.new_event_loop().run_until_complete(coro)


def _resolved(value):
    async def done(*a, **kw):
        return value

    return done()


def _owner_on(page, *, epoch=0):
    """An owner whose one keyless chat is already on `page`.

    A browse session is a dict entry now, not a slot: every chat gets its own
    tab (#272), and a caller with no chat shares the "" key."""
    owner = browser._Owner()
    session = browser._Session(page)
    session.epoch = epoch
    owner.browse_pages[""] = session
    return owner


def run_job(owner):
    """Stand-in for browser._submit: jobs are coroutines on the browser loop,
    so a test drives one directly instead of pretending it is a function."""
    return lambda job, timeout: asyncio.new_event_loop().run_until_complete(job(owner))



# A real listing runs to tens of thousands of characters — the measured
# allegro.pl case is 403 WITH 23 000 chars of prices. Test bodies must be
# page-sized, or they read as a block screen (browser.is_challenge).
def page_sized(text):
    return text + "\n" + "\n".join(
        f"oferta {i} — 42,00 zl" for i in range(browser.CHALLENGE_MAX_CHARS // 20 + 10)
    )


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
    return tmp_path


def _http_error(code):
    def boom(url):
        raise urllib.error.HTTPError(url, code, "Forbidden", {}, None)

    return boom


class TestProfileLocation:
    def test_profile_lives_under_state_not_config(self, state):
        """A profile is live session cookies. `~/.config/aish` is auto-committed
        and PUSHED to a git remote on a timer — a profile there would publish
        the owner's logins."""
        assert browser.profile_dir() == state / "browser" / "profile"
        assert ".config" not in str(browser.profile_dir())

    def test_the_signed_in_hint_sits_beside_the_profile(self, state):
        assert browser.seen_file() == state / "browser" / "signed-in-seen.txt"


class TestTheHintIsWrittenByObservation:
    """What replaced `logins.txt`.

    That file was a list the OWNER asserted, and it was wrong in both
    directions at once: it held sites he had merely browsed past — measured,
    `netflix.com`, `airbnb.com` and a typo'd `imbd.com` — each costing a Chrome
    launch and an approval card on every later read, while sites he really was
    signed into were missing, so a read of one fetched the logged-out page and
    handed it back as his account.

    Three separate incidents are on record of that list being written wrongly.
    They share one cause: a human fact guessed at by a heuristic, then stored as
    though it had been established. So the store stayed and the WRITER changed."""

    def test_host_of_strips_www_and_lowercases(self):
        assert browser.host_of("https://WWW.Allegro.PL/oferta/1") == "allegro.pl"
        assert browser.host_of("not a url") == ""

    def test_a_page_that_came_back_signed_in_is_remembered(self, state):
        browser.note_signed_in("https://allegro.pl/moje")
        assert browser.seen_signed_in() == {"allegro.pl"}

    def test_a_page_that_asks_for_a_password_demotes_itself(self, state):
        """The hint corrects itself, which is what stops it rotting into the
        thing it replaced. A page asking for a password is proof."""
        browser.note_signed_in("https://allegro.pl/moje")
        browser.note_signed_out("https://allegro.pl/login")
        assert browser.seen_signed_in() == set()

    def test_it_is_exact_and_not_a_suffix_match(self, state):
        """Its predecessor matched subdomains, because a claim about an ACCOUNT
        reasonably covers a whole site. An observation covers only the page it
        was made on — and being wrong here costs a wasted launch, never a
        wrong claim, so there is nothing to be lenient for."""
        browser.note_signed_in("https://allegro.pl/x")
        assert "moje.allegro.pl" not in browser.seen_signed_in()
        assert "evilallegro.pl" not in browser.seen_signed_in()

    def test_nothing_is_written_for_an_unreadable_address(self, state):
        browser.note_signed_in("not a url")
        assert browser.seen_signed_in() == set()

    def test_forget_drops_the_hint_and_the_routing(self, state):
        browser.note_signed_in("https://allegro.pl/x")
        browser.note_signed_in("https://x-kom.pl/x")
        browser.BROWSER_HOSTS.add("allegro.pl")
        assert browser.forget_login("allegro.pl") is True
        assert browser.seen_signed_in() == {"x-kom.pl"}
        assert "allegro.pl" not in browser.BROWSER_HOSTS
        assert browser.forget_login("allegro.pl") is False

    def test_forgetting_does_not_stop_aish_noticing_next_time(self, state):
        """The point of a hint rather than a record: if he is still signed in,
        the very next read sees it and the entry comes back. The page is the
        truth and this file is only a memory of what the page last said."""
        browser.note_signed_in("https://allegro.pl/x")
        browser.forget_login("allegro.pl")
        browser.note_signed_in("https://allegro.pl/x")
        assert browser.seen_signed_in() == {"allegro.pl"}


class TestCommand:
    def test_status_names_the_profile_and_the_logins(self, state):
        browser.note_signed_in("https://allegro.pl/")
        out = browser.command("")
        assert str(browser.profile_dir()) in out
        assert "allegro.pl" in out

    def test_status_says_when_nothing_is_signed_in(self, state):
        assert "(nothing yet)" in browser.command("")

    def test_forget_reports_what_it_did(self, state):
        browser.note_signed_in("https://allegro.pl/")
        assert "no longer treated as signed in" in browser.command("forget allegro.pl")

    def test_a_url_records_what_the_owner_visited(self, state, monkeypatch):
        monkeypatch.setattr(browser, "open_for_login", lambda url: ["allegro.pl"])
        assert "allegro.pl" in browser.command("https://allegro.pl")


class TestVisitingIsNotSigningIn:
    """Closing the remote view used to mark every host visited as signed in, so
    browsing to allegro.pl claimed an account there — and every later read of
    the site the feature exists for then wanted approval. Friction on the main
    path, and a claim about the owner's account that was untrue."""

    def test_visiting_records_nothing(self, state):
        owner = browser._Owner()
        browser._note_visit(owner, "https://allegro.pl/oferta/x")
        assert owner.view_hosts == {"allegro.pl"}
        assert browser.seen_signed_in() == set()   # nothing written

    def test_nor_does_a_page_that_merely_asked_for_a_password(self, state):
        """Being SHOWN a login form is not signing in. It is what made the
        close-time question a question at all, and the question is gone: only a
        password going in and the page then no longer asking counts."""
        owner = browser._Owner()
        owner.password_hosts.add("allegro.pl")
        assert browser.seen_signed_in() == set()


class TestReadUrlEscalation:
    """The escalation itself: what makes a blocked or empty page readable."""

    def test_a_403_escalates_to_the_browser(self, monkeypatch):
        monkeypatch.setattr(web_module, "_fetch", _http_error(403))
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text=page_sized("37,80 zl"), title="Allegro", images=[], url=url,
                status=403,
            ),
        )
        out = web_module.read_url("https://allegro.pl/listing?string=x")
        assert "37,80 zl" in out
        assert "rendered in the browser" in out

    def test_a_403_that_still_carries_the_page_is_a_success(self, monkeypatch):
        """Measured on allegro.pl: status 403, full listing in the body. The
        read is judged on TEXT, never on the status code — judging on the code
        would throw away the very page this feature exists to get."""
        monkeypatch.setattr(web_module, "_fetch", _http_error(403))
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text=page_sized("prices"), title="", images=[], url=url, status=403
            ),
        )
        assert not web_module.read_url("https://allegro.pl/x").startswith("ERROR")

    def test_a_javascript_shell_escalates_to_the_browser(self, monkeypatch):
        """The commonest win by far: the fetch SUCCEEDS and returns an empty
        shell, which used to be a dead end ('returned no readable text')."""
        monkeypatch.setattr(
            web_module, "_fetch", lambda url: ("<html><body></body></html>", "text/html", url)
        )
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text="rendered", title="", images=[], url=url, status=200
            ),
        )
        out = web_module.read_url("https://spa.example/x")
        assert "rendered" in out

    def test_no_browser_falls_back_to_the_old_message(self, monkeypatch):
        """Playwright absent must not break read_url — it degrades to exactly
        what it did before."""
        monkeypatch.setattr(web_module, "_fetch", _http_error(403))

        def unavailable(url, **kw):
            raise browser.BrowserUnavailable("not installed")

        monkeypatch.setattr(browser, "read", unavailable)
        out = web_module.read_url("https://allegro.pl/x")
        assert out.startswith("ERROR")
        assert "403" in out

    def test_a_browser_crash_never_escapes_read_url(self, monkeypatch):
        monkeypatch.setattr(web_module, "_fetch", _http_error(403))

        def boom(url, **kw):
            raise RuntimeError("chrome died")

        monkeypatch.setattr(browser, "read", boom)
        assert web_module.read_url("https://allegro.pl/x").startswith("ERROR")

    def test_a_401_escalates_to_the_browser(self, monkeypatch):
        """ticketmaster.pl answers a plain fetch for an EVENT page with
        `401 {"response":"identify"}` — a bot wall wearing an auth code, and the
        only 4xx in this family that is not 403. The escalation set omitted it,
        so eight event reads failed in 0.2s apiece without Chrome ever starting,
        while the same URL pasted into /browser rendered dates, prices and
        resale seats in full (#257). Search pages on the same host are served
        to a fetcher normally, which is why it looked like a partial outage
        rather than a wall."""
        monkeypatch.setattr(web_module, "_fetch", _http_error(401))
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text=page_sized("PLN 253,34 each"), title="OMD", images=[], url=url,
                status=200,
            ),
        )
        out = web_module.read_url("https://www.ticketmaster.pl/event/omd-tickets/559325393")
        assert "PLN 253,34 each" in out
        assert "rendered in the browser" in out

    def test_the_two_halves_of_the_read_path_agree_on_what_a_wall_is(self):
        """One fact, one list. `is_challenge` (the browser's verdict on a page
        it rendered) and read_url's escalation trigger (the fetch's verdict on a
        status it got) are the same question asked from opposite ends, and they
        drifted: 401 and 405 were a wall to one and an ordinary error to the
        other. A second copy is how the ticketmaster gap opened, so the copy is
        gone rather than corrected."""
        assert web_module._BLOCKED_CODES is browser.BLOCK_STATUS
        for code in (401, 403, 405, 429, 503):
            assert browser.is_challenge("short body", code)
            assert code in web_module._BLOCKED_CODES

    def test_a_404_does_not_escalate(self, monkeypatch):
        """The browser is for blocks and shells, not for every failure — a
        genuinely missing page must not cost a 2s Chrome launch."""
        calls = []
        monkeypatch.setattr(web_module, "_fetch", _http_error(404))
        monkeypatch.setattr(browser, "read", lambda url, **kw: calls.append(url))
        assert "404" in web_module.read_url("https://example.com/gone")
        assert calls == []

    def test_a_shell_of_invisible_characters_escalates_too(self, monkeypatch):
        """The shape that got past the emptiness test entirely.

        claude.ai/code serves its shell with a body of exactly one ZERO WIDTH
        SPACE, which Python does not count as whitespace — so `text.strip()`
        judged the page NON-empty and the browser never ran. Four reads in one
        session (2026-08-17) returned 408 bytes of nothing, each in 0.15s,
        while the owner was signed in to that very page in this very browser
        and said so three times.
        """
        monkeypatch.setattr(
            web_module,
            "_fetch",
            lambda url: ("<html><body>​</body></html>", "text/html", url),
        )
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text="the session transcript", title="", images=[], url=url, status=200
            ),
        )
        out = web_module.read_url("https://claude.ai/code/session_01BvzQ")
        assert "the session transcript" in out
        assert "rendered in the browser" in out

    def test_a_short_page_is_not_a_shell(self, monkeypatch):
        """Empty means empty. A character floor was written here to catch a
        spinner's 'Loading' and withdrawn: a false empty verdict costs a Chrome
        launch AND writes the host into BROWSER_HOSTS, routing every later read
        of it through the browser first."""
        calls = []
        monkeypatch.setattr(web_module, "BROWSER_HOSTS", set())
        monkeypatch.setattr(
            web_module, "_fetch",
            lambda url: ("<html><body>Loading…</body></html>", "text/html", url),
        )
        monkeypatch.setattr(browser, "read", lambda url, **kw: calls.append(url))
        assert "Loading" in web_module.read_url("https://thin.example/x")
        assert calls == []
        assert web_module.BROWSER_HOSTS == set()

    def test_a_browser_page_of_invisible_characters_is_still_an_error(self, monkeypatch):
        """The same test, one layer up: a rendered page a person would see
        nothing of must not be handed back as content either."""
        monkeypatch.setattr(web_module, "_fetch", _http_error(403))
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text="​\n﻿", title="", images=[], url=url, status=200
            ),
        )
        assert web_module.read_url("https://allegro.pl/x").startswith("ERROR")

    def test_a_browser_page_with_no_text_is_still_an_error(self, monkeypatch):
        monkeypatch.setattr(web_module, "_fetch", _http_error(403))
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text="   \n  ", title="", images=[], url=url, status=403
            ),
        )
        assert web_module.read_url("https://allegro.pl/x").startswith("ERROR")

    def test_a_rendered_page_keeps_its_images_and_topic_filter(self, monkeypatch):
        """The browser path goes through the SAME presentation as a fetch, so
        og:image and `topic` do not quietly stop working on exactly the pages
        that needed rendering."""
        monkeypatch.setattr(web_module, "_fetch", _http_error(403))
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text="alpha line\nbeta line",
                title="Shop",
                images=["https://allegro.pl/p.jpg"],
                url=url,
                status=200,
            ),
        )
        out = web_module.read_url("https://allegro.pl/x", topic="beta")
        assert "beta line" in out
        assert "https://allegro.pl/p.jpg" in out

    def test_rendered_text_is_used_verbatim_not_reparsed_as_html(self, monkeypatch):
        """The bug that cost a whole listing: `page.content()` serializes the
        LIGHT DOM only, so a site rendering into shadow DOM handed back 362 KB
        of HTML containing the word "zł" zero times while the rendered text
        held 23 000 characters and every price. Feeding browser output back
        through the HTML extractor re-loses exactly that. Text that an HTML
        parser would strip to nothing must survive."""
        monkeypatch.setattr(web_module, "_fetch", _http_error(403))
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text=page_sized("Zawiesie wężowe\n37,80 zł"), title="", images=[],
                url=url, status=403,
            ),
        )
        out = web_module.read_url("https://allegro.pl/listing")
        assert "37,80 zł" in out
        assert "Zawiesie wężowe" in out

    def test_page_title_from_the_browser_is_recorded(self, monkeypatch):
        """Sources are cited by name after a task (agent.task_sources), and a
        rendered page must not lose its title on the way."""
        monkeypatch.setattr(web_module, "_fetch", _http_error(403))
        monkeypatch.setattr(web_module, "PAGE_TITLES", {})
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text="body", title="Niska cena na Allegro", images=[],
                url=url, status=200,
            ),
        )
        web_module.read_url("https://allegro.pl/listing")
        assert web_module.PAGE_TITLES["https://allegro.pl/listing"] == (
            "Niska cena na Allegro"
        )


class TestChallengeDetection:
    """A wall HAS text, so "the browser produced text" is not the same as "the
    browser produced the page" (#221).

    This is the original failure rebuilt one layer up: the session that
    prompted this feature drowned in `Warning: This page maybe requiring
    CAPTCHA`, and handing such a screen back as content would have the model
    report a challenge's wording as the shop's, and invent from it."""

    def test_the_measured_403_with_a_full_listing_is_not_a_challenge(self):
        """The case the whole feature exists for: allegro.pl answers 403 and
        still serves 23 000 characters of real prices. Length wins over status,
        or the detector would throw away the exact page this is here to get."""
        listing = "\n".join(f"oferta {i} — 42,00 zl" for i in range(2000))
        assert len(listing) >= browser.CHALLENGE_MAX_CHARS
        assert browser.is_challenge(listing, 403) is False

    def test_a_short_body_with_a_block_status_is_a_challenge(self):
        assert browser.is_challenge("Access denied", 403) is True
        assert browser.is_challenge("slow down", 429) is True

    def test_a_wall_is_caught_by_its_wording_even_on_a_200(self):
        """Anti-bot vendors serve the interstitial with a 200 routinely."""
        for wording in (
            "Please verify you are human",
            "Checking your browser before accessing",
            "zweryfikuj, że jesteś człowiekiem",
            "Powered by DataDome",
        ):
            assert browser.is_challenge(wording, 200) is True, wording

    def test_a_search_engine_wall_is_caught_too(self):
        """Neither search engine says "captcha", and a search fallback reads
        exactly these two hosts.

        Bing's is measured, not imagined: 105 characters with a 200 on
        2026-08-21, scored as content by the detector as it then stood."""
        for wording in (
            "One last step Please solve the challenge below to continue",
            "Our systems have detected unusual traffic from your computer network.",
            "Nietypowy ruch z Twojej sieci komputerowej",
        ):
            assert browser.is_challenge(wording, 200) is True, wording

    def test_a_short_ordinary_page_is_not_a_challenge(self):
        """A brief article must not be discarded just for being brief."""
        assert browser.is_challenge("A short but real note about hammocks.", 200) is False

    def test_a_long_page_is_content_whatever_it_says(self):
        """`captcha` appears on plenty of real pages — a help article about
        them, for one. Length is the guard against that false positive."""
        long_page = "how to solve a captcha " * 400
        assert len(long_page) >= browser.CHALLENGE_MAX_CHARS
        assert browser.is_challenge(long_page, 200) is False

    def test_read_url_reports_a_challenge_as_an_error_not_as_the_page(self, monkeypatch):
        monkeypatch.setattr(web_module, "_fetch", _http_error(403))
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text="Verify you are human", title="", images=[], url=url, status=403
            ),
        )
        out = web_module.read_url("https://allegro.pl/x")
        assert out.startswith("ERROR")
        assert "Verify you are human" not in out
        # …and it must say the BROWSER met a wall, not "the site may block
        # simple fetchers — retry via Jina". That message sent the model to a
        # datacenter fetcher with no session; it burned two calls (one a 22s
        # timeout) and it concluded Allegro was unreadable.
        assert "verification wall" in out
        # The reader is NAMED here, but to forbid it — a bare "don't" that does
        # not say what not to do is the hint the model ignores.
        assert "Do NOT retry this through r.jina.ai" in out
        assert "you may retry ONCE via read_url on https://r.jina.ai/" not in out


class TestViewAndReadShareOneBrowser:
    def test_a_read_refuses_while_the_owner_is_driving(self, monkeypatch):
        """One browser, one profile. A read during a hand-driven view would be
        made at the PHONE's viewport — a mobile layout returned as if it were
        the page — and would steal the tab they are mid-login on."""
        owner = browser._Owner()
        owner.view = object()
        monkeypatch.setattr(browser, "_submit", run_job(owner))
        with pytest.raises(browser.BrowserUnavailable, match="driven by hand"):
            browser.read("https://example.com")


class TestPreviewFence:
    """`scripts/aish-preview.sh` points preview at PROD's state dir on purpose,
    so preview shares this profile — the owner's LIVE signed-in sessions."""

    def test_preview_gets_no_browser(self, monkeypatch):
        monkeypatch.setenv("AISH_PREVIEW", "1")
        assert "preview" in browser.unavailable_reason()

    def test_production_is_unaffected(self, monkeypatch):
        monkeypatch.delenv("AISH_PREVIEW", raising=False)
        assert browser.unavailable_reason() == ""

    def test_a_preview_read_falls_back_instead_of_using_the_profile(self, monkeypatch):
        """The fence must hold at the READ, not merely in a status string —
        preview is exactly where experimental branches meet hostile content."""
        monkeypatch.setenv("AISH_PREVIEW", "1")
        monkeypatch.setattr(web_module, "_fetch", _http_error(403))
        called = []
        monkeypatch.setattr(browser, "_submit", lambda fn, timeout: called.append(fn))
        out = web_module.read_url("https://allegro.pl/x")
        assert out.startswith("ERROR")
        assert called == []


class TestUnresponsiveHostEscalates:
    """The bug that cost the feature its first live test (2026-08-14).

    Escalation was wired only to HTTPError 403/429/503. Allegro answers a plain
    fetch with a prompt 403 *usually* — but after a hand-rolled script hammered
    the address it simply stopped answering, the read died on a socket timeout,
    and the generic handler returned the error without ever trying the browser.
    The whole session shows zero browser renders. A host that stops ANSWERING a
    plain fetcher is the same problem as one that refuses out loud."""

    def _timeout_fetch(self, exc):
        def boom(url):
            raise exc

        return boom

    def _rendered(self, monkeypatch):
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text=page_sized("37,80 zl"), title="Allegro", images=[], url=url,
                status=200,
            ),
        )

    def test_a_read_timeout_escalates(self, monkeypatch):
        monkeypatch.setattr(web_module, "_fetch", self._timeout_fetch(TimeoutError("timed out")))
        self._rendered(monkeypatch)
        out = web_module.read_url("https://allegro.pl/listing?string=x")
        assert "rendered in the browser" in out
        assert "37,80 zl" in out

    def test_a_dropped_connection_escalates(self, monkeypatch):
        monkeypatch.setattr(
            web_module, "_fetch", self._timeout_fetch(ConnectionResetError("reset"))
        )
        self._rendered(monkeypatch)
        assert not web_module.read_url("https://allegro.pl/x").startswith("ERROR")

    def test_a_urlerror_wrapping_a_timeout_escalates(self, monkeypatch):
        """What urllib actually raises in the wild — the reason is nested."""
        monkeypatch.setattr(
            web_module,
            "_fetch",
            self._timeout_fetch(urllib.error.URLError(TimeoutError("timed out"))),
        )
        self._rendered(monkeypatch)
        assert not web_module.read_url("https://allegro.pl/x").startswith("ERROR")

    def test_a_dns_failure_does_NOT_launch_a_browser(self, monkeypatch):
        """There is no host to render. Launching Chrome to prove a typo is a
        typo costs seconds for a certainty."""
        import socket

        monkeypatch.setattr(
            web_module,
            "_fetch",
            self._timeout_fetch(urllib.error.URLError(socket.gaierror("no such host"))),
        )
        calls = []
        monkeypatch.setattr(browser, "read", lambda url, **kw: calls.append(url))
        assert web_module.read_url("https://nope.invalid/x").startswith("ERROR")
        assert calls == []



    def test_a_refused_connection_does_NOT_launch_a_browser(self, monkeypatch):
        """Nothing is listening, so Chrome meets the same closed door. The
        match is a short allowlist rather than OSError, which is broad enough
        to swallow this and every DNS failure with it."""
        monkeypatch.setattr(
            web_module, "_fetch", self._timeout_fetch(ConnectionRefusedError("refused"))
        )
        calls = []
        monkeypatch.setattr(browser, "read", lambda url, **kw: calls.append(url))
        assert web_module.read_url("https://down.example/x").startswith("ERROR")
        assert calls == []


class TestKnownBlockingHostsSkipTheDoomedFetch:
    def test_a_host_that_needed_the_browser_goes_there_first_next_time(self, monkeypatch):
        monkeypatch.setattr(web_module, "BROWSER_HOSTS", set())
        monkeypatch.setattr(web_module, "_fetch", _http_error(403))
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text=page_sized("prices"), title="", images=[], url=url, status=403
            ),
        )
        web_module.read_url("https://allegro.pl/a")
        assert "allegro.pl" in web_module.BROWSER_HOSTS

        # Second read: the plain fetch must not even be attempted.
        def must_not_run(url):
            raise AssertionError("the plain fetch ran for a known-blocking host")

        monkeypatch.setattr(web_module, "_fetch", must_not_run)
        assert not web_module.read_url("https://allegro.pl/b").startswith("ERROR")

    def test_an_ordinary_host_is_never_remembered(self, monkeypatch):
        monkeypatch.setattr(web_module, "BROWSER_HOSTS", set())
        monkeypatch.setattr(web_module, "_fetch", lambda url: ("<p>hello</p>", "text/html", url))
        web_module.read_url("https://example.com/x")
        assert web_module.BROWSER_HOSTS == set()


class TestAThinPageGetsASecondChance:
    """Reads serialise through one browser thread, so the third in a turn
    starts on a busy machine. A half-painted listing is SHORT, which is exactly
    what a wall looks like — and it was rejected as one, live, on the owner's
    second test (14.3s, ok=False, while its two siblings rendered fine)."""

    def test_a_page_that_fills_in_late_is_read_not_rejected(self, monkeypatch):
        pages = iter(["thin", "the full listing " * 400])

        class FakePage:
            url = "https://allegro.pl/x"

            async def goto(self, *a, **k):
                return type("R", (), {"status": 403})()

            async def wait_for_timeout(self, ms):
                pass

            async def inner_text(self, sel):
                return next(pages)

            async def title(self):
                return "Allegro"

            async def evaluate(self, js, *args):
                return []

            async def close(self):
                pass

        class FakeContext:
            async def new_page(self):
                return FakePage()

        class FakeOwner(browser._Owner):
            # The REAL owner, so a test double cannot quietly diverge from the
            # bookkeeping `read` depends on (download stashes, page ownership).
            view = None

            async def context(self, **k):
                return FakeContext()

        monkeypatch.setattr(browser, "_submit", run_job(FakeOwner()))
        page = browser.read("https://allegro.pl/x")
        assert len(page.text) > browser.CHALLENGE_MAX_CHARS
        assert browser.is_challenge(page.text, page.status) is False


class TestLinksSurviveTheRender:
    """A rendered page used to arrive as TEXT ONLY, and on a shop that throws
    away the answer: the model could read that an offer costs 34,99 zl and had
    no way to say where it was. It fell back to web_search'ing `site:allegro.pl`
    for the URL of a title it had already read — 66 of 113 searches in one
    session (session-20260814-131203), against a system prompt that forbids
    exactly that. Measured on that listing: 72 cards, 0 URLs recovered."""

    def _read(self, monkeypatch, *, body, links=(), main="", declared=()):
        class FakePage:
            url = "https://allegro.pl/listing?string=x"

            async def goto(self, *a, **k):
                return type("R", (), {"status": 403})()

            async def wait_for_timeout(self, ms):
                pass

            async def inner_text(self, sel):
                return body

            async def title(self):
                return "Allegro"

            async def evaluate(self, js, *args):
                if js is browser._MAIN_JS:
                    return main
                if js is browser._LINKS_JS:
                    return links
                if js is browser._LD_JSON:
                    return declared
                return []

            async def close(self):
                pass

        class FakeContext:
            async def new_page(self):
                return FakePage()

        class FakeOwner(browser._Owner):
            # The REAL owner, so a test double cannot quietly diverge from the
            # bookkeeping `read` depends on (download stashes, page ownership).
            view = None

            async def context(self, **k):
                return FakeContext()

        monkeypatch.setattr(browser, "_submit", run_job(FakeOwner()))
        return browser.read("https://allegro.pl/listing?string=x")

    def test_an_offers_url_arrives_on_its_own_line(self, monkeypatch):
        page = self._read(
            monkeypatch,
            body=page_sized("ZAWIESIE CZARNE WEZOWE\n34,99 zl"),
            links=[["ZAWIESIE CZARNE WEZOWE", "https://allegro.pl/oferta/zawiesie-1"]],
        )
        out = web_module.merge_links(page.text, page.links)
        assert "ZAWIESIE CZARNE WEZOWE → https://allegro.pl/oferta/zawiesie-1" in out

    def test_a_click_tracker_is_reduced_to_the_offer(self, monkeypatch):
        """Every sponsored card on the measured listing linked to
        allegro.pl/events/clicks?…&redirect=<the offer>&sig=… — citing the ad
        system instead of the product, at 250 characters a link."""
        tracker = (
            "https://allegro.pl/events/clicks?emission_id=abc&type=OFFER"
            "&redirect=https%3A%2F%2Fallegro.pl%2Foferta%2Fzawiesie-r1-14486087002"
            "%3Fbi_s%3Dads%26bi_m%3Dproductlisting&sig=2a79c17b81"
        )
        page = self._read(
            monkeypatch, body=page_sized("ZAWIESIE R1"), links=[["ZAWIESIE R1", tracker]]
        )
        out = web_module.merge_links(page.text, page.links)
        assert "ZAWIESIE R1 → https://allegro.pl/oferta/zawiesie-r1-14486087002" in out
        assert "events/clicks" not in out
        assert "bi_s" not in out

    def test_main_narrows_the_page_so_the_links_fit_the_budget(self, monkeypatch):
        """A read is capped, and on a shop the leading kilobytes are category
        navigation — so the cap fell inside the chrome. Measured: body 13 473
        chars vs <main> 10 966, which is 25 linked offers in budget, not 15."""
        main = page_sized("oferta")
        body = "NAV JUNK " * 80 + "\n" + main    # ~19% chrome, as measured
        page = self._read(monkeypatch, body=body, main=main)
        assert "NAV JUNK" not in page.text
        assert "oferta" in page.text

    def test_a_fragmentary_main_is_refused_rather_than_losing_the_page(self, monkeypatch):
        """A <main> holding a sliver means the site puts its content elsewhere.
        Preferring it would DROP content silently, which costs more than
        carrying some chrome."""
        body = page_sized("the whole listing")
        page = self._read(monkeypatch, body=body, main="a crumb")
        assert page.text == body

    def test_the_wall_check_still_sees_the_whole_body(self, monkeypatch):
        """<main> is applied to what is handed back, never to what is JUDGED.
        Narrowing the text a wall is detected in would move thresholds this
        module measured on whole bodies, and a page wrongly called a wall is
        the expensive failure here."""
        body = page_sized("real prices")
        page = self._read(monkeypatch, body=body, main="short")
        assert browser.is_challenge(page.text, page.status) is False

    def test_a_page_with_no_links_is_unchanged(self, monkeypatch):
        page = self._read(monkeypatch, body=page_sized("an article"), links=[])
        assert page.links == []
        assert "→" not in web_module.merge_links(page.text, page.links)

    def test_the_page_hands_back_what_it_DECLARES_about_itself(self, monkeypatch):
        """schema.org lives in a <script>, so `inner_text` cannot see it and
        never could — the reader takes what a PERSON sees and this is the half
        written for indexers. That blindness is why a price could only be
        inferred from position, which is how an advert's figure reached an
        answer. Measured live on the real offer: price 63.19, OutOfStock."""
        declared = ['{"@type": "Product", "offers": {"price": "63.19"}}']
        page = self._read(monkeypatch, body=page_sized("oferta"), declared=declared)
        assert page.declared == declared

    def test_an_enormous_declaration_is_refused_at_the_source(self, monkeypatch):
        """A page can declare a 500 KB @graph. The cap is in the JS, where the
        size is known and before any of it is carried anywhere."""
        assert "max" in browser._LD_JSON and "length <= max" in browser._LD_JSON
        page = self._read(monkeypatch, body=page_sized("oferta"), declared=[])
        assert page.declared == []

    def test_an_unusable_evaluate_never_breaks_the_read(self, monkeypatch):
        """Link extraction is an upgrade to a read, never a dependency of one:
        an old Chrome or a hostile page must still yield its text."""

        class Boom:
            async def evaluate(self, js, *args):
                raise RuntimeError("no")

        assert asyncio.new_event_loop().run_until_complete(
            browser._content_links(Boom())
        ) == []
        assert asyncio.new_event_loop().run_until_complete(
            browser._main_text(Boom(), "body")
        ) == ""

    def test_a_walled_page_is_never_annotated(self, monkeypatch):
        """Annotating a challenge screen's links would only make a block page
        look more like a page."""
        monkeypatch.setattr(web_module, "_fetch", _http_error(403))
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text="Verify you are human", title="", images=[], url=url, status=403,
                links=[("Verify you are human", "https://allegro.pl/oferta/x")],
            ),
        )
        out = web_module.read_url("https://allegro.pl/listing?string=x")
        assert out.startswith("ERROR")
        assert "oferta" not in out


class TestTheReadingContract:
    """What the system prompt must keep saying about reading pages (#221).

    Pinned as text because every clause here was written to stop a SPECIFIC
    thing the model did in the owner's live tests, and a well-meaning tidy-up
    of the prompt would silently bring each one back. Since H3 (#444) the core
    says each in fewer words, and the shop clause lives in the shop-search
    skill retrieval preloads on shopping tasks."""

    def _prompt(self):
        from aish.agent import SYSTEM_PROMPT_TEMPLATE

        return " ".join(SYSTEM_PROMPT_TEMPLATE.split())

    def test_no_hand_rolled_fetchers_in_any_language(self):
        """It wrote its own Python fetcher and ran it — curl with extra steps,
        on a page read_url handles. The owner has denied that shape three
        times across two sessions."""
        prompt = self._prompt()
        # "a script" is any language — the Python fetcher included.
        assert "MUST NOT fetch a page any other way (curl, wget, a script)" in prompt

    def test_a_shop_is_read_at_its_own_listing_url(self):
        """Twelve `site:allegro.pl` searches returned the search engine's index
        instead of today's prices."""
        repo = pathlib.Path(__file__).resolve().parent.parent
        skill = repo / "docs" / "shipped-skills" / "shop-search.md"
        text = skill.read_text(encoding="utf-8")
        assert "site:allegro.pl" in text
        assert "listing?string=" in text
        assert "MUST NOT use web_search with a `site:` filter" in text

    def test_success_must_not_be_reported_as_failure(self):
        """The one that actually cost the owner an answer: it read three
        Allegro pages, then told him Allegro blocks automated reading and
        answered from other shops — throwing away data it already had."""
        prompt = self._prompt()
        assert "Answer from what you read or observed in THIS task" in prompt
        assert "if it failed, was cut or does not contain the answer, say exactly that" in prompt


class TestASignedInHostIsReadAsTheOwner:
    """#236 — the login gate promised a session-carrying read and read_url made
    an anonymous one.

    Escalation everywhere else is wired to a FAILURE: a block status, a timeout,
    an empty shell. A login wall is none of those — it is 200 with a full page of
    text — so the fetch "succeeded" and Chrome never launched for exactly the
    class of page the persistent profile exists to read.
    """

    # A server-rendered login wall, as a plain fetch receives it. The password
    # field is the evidence; the Polish is the corpus this was measured on.
    LOGIN_HTML = (
        "<html><body><h1>Mój E.ON</h1><form>"
        '<input type="email" name="login">'
        '<input type="password" name="haslo">'
        "<button>Zaloguj się</button>"
        "<a href='/PrzypomnienieHasla'>Nie pamiętasz hasła?</a>"
        "</form></body></html>"
    )

    def _no_fetch(self, monkeypatch):
        """A fetch on this path is the bug — record it instead of allowing it."""
        fetched = []

        def fetch(url):
            fetched.append(url)
            return (self.LOGIN_HTML, "text/html", url)

        monkeypatch.setattr(web_module, "_fetch", fetch)
        return fetched

    def test_a_signed_in_name_that_resolves_inside_the_lan_never_reaches_chrome(
        self, state, monkeypatch
    ):
        """This branch hands the address to Chrome before any fetch, so the
        fetch's guard never saw it — and Chrome has none. A host on the sign-in
        list that resolves to a private address was rendered unchecked."""
        browser.note_signed_in("https://panel.example/")
        monkeypatch.setattr(
            web_module.socket,
            "getaddrinfo",
            lambda *a, **k: [(2, 1, 6, "", ("192.168.10.20", 0))],
        )
        rendered = []
        monkeypatch.setattr(
            browser, "read", lambda url, **kw: rendered.append(url) or None
        )
        fetched = self._no_fetch(monkeypatch)
        result = web_module._read_url("https://panel.example/status")
        assert rendered == [], "an internal address was handed to Chrome"
        assert fetched == []
        assert "192.168.10.20" in result and "public internet hosts" in result

    def test_the_eon_session_reads_the_account_not_the_login_form(
        self, state, monkeypatch
    ):
        """The exact shape of session-20260818-174527: eon.pl signed in, the
        owner approves a card saying the read carries his session, and the fetch
        would hand back the login screen with HTTP 200."""
        browser.note_signed_in("https://eon.pl/")
        fetched = self._no_fetch(monkeypatch)
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text=page_sized("Faktura 09/2026 — Kraków, ul. Długa 5 — 214,60 zł"),
                title="Mój E.ON",
                images=[],
                url=url,
                status=200,
            ),
        )
        out = web_module.read_url("https://eon.pl/mojeon")
        assert "214,60 zł" in out
        assert "rendered in the browser" in out
        assert fetched == []  # the anonymous fetch never happened

    def test_a_host_with_no_account_still_goes_straight_to_the_fetch(
        self, state, monkeypatch
    ):
        """The cost fence. Routing on the login record means a ~2s Chrome launch,
        so it must apply to signed-in hosts ONLY — every other read stays on the
        0.3s path it was on."""
        browser.note_signed_in("https://eon.pl/")
        launched = []
        monkeypatch.setattr(
            web_module, "_fetch", lambda url: ("<html><body>news</body></html>", "text/html", url)
        )
        monkeypatch.setattr(browser, "read", lambda url, **kw: launched.append(url))
        assert "news" in web_module.read_url("https://example.com/article")
        assert launched == []

    def test_a_subdomain_is_reached_by_the_PAGE_not_by_the_hint(
        self, state, monkeypatch
    ):
        """The hint is exact, where its predecessor matched subdomains — a
        claim about an ACCOUNT reasonably covers a whole site, an observation
        covers the page it was made on. Nothing is lost: the fetch of the
        subdomain meets the login wall, and THAT is the escalation. One extra
        fetch, and the answer is the same."""
        browser.note_signed_in("https://eon.pl/")
        fetched = self._no_fetch(monkeypatch)
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text=page_sized("dashboard"), title="", images=[], url=url, status=200
            ),
        )
        assert "dashboard" in web_module.read_url("https://moje.eon.pl/faktury")
        assert fetched == ["https://moje.eon.pl/faktury"]
        assert "moje.eon.pl" in browser.seen_signed_in()

    def test_an_expired_session_says_so_instead_of_serving_the_login_page(
        self, state, monkeypatch
    ):
        """The browser DID render it, as the owner, and the site asked for a
        password anyway. That is a lapsed session, and it is the one thing the
        model cannot work out for itself — the page is a valid 200 either way."""
        browser.note_signed_in("https://eon.pl/")
        self._no_fetch(monkeypatch)
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text="Zaloguj się\nWpisz hasło",
                title="Mój E.ON",
                images=[],
                url=url,
                status=200,
                signin=True,
            ),
        )
        out = web_module.read_url("https://eon.pl/mojeon")
        assert "that session has expired" in out
        assert "/browser https://eon.pl" in out
        # The page is NOT discarded: a wall is worth nothing, a sign-in page is
        # worth knowing you are looking at one.
        assert "Wpisz hasło" in out

    def test_the_provenance_note_sits_above_the_untrusted_banner(
        self, state, monkeypatch
    ):
        """aish's own statement about WHO made the read must not sit under a
        banner declaring everything below it to be page data."""
        browser.note_signed_in("https://eon.pl/")
        self._no_fetch(monkeypatch)
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text="Zaloguj się", title="", images=[], url=url, status=200, signin=True
            ),
        )
        out = web_module.read_url("https://eon.pl/mojeon")
        assert out.index("[aish:") < out.index("untrusted web content")

    def test_a_working_signed_in_read_says_nothing_extra(self, state, monkeypatch):
        """No false alarms: the note exists for the case that went wrong, and a
        page that came back as the owner must read exactly as it did before."""
        browser.note_signed_in("https://eon.pl/")
        self._no_fetch(monkeypatch)
        monkeypatch.setattr(
            browser,
            "read",
            lambda url, **kw: browser.Page(
                text=page_sized("Faktura 09/2026"), title="", images=[], url=url,
                status=200, signin=False,
            ),
        )
        assert "[aish:" not in web_module.read_url("https://eon.pl/mojeon")

    def test_no_browser_says_the_read_was_made_anonymously(self, state, monkeypatch):
        """Falling back to the fetch is right — plenty of a signed-in host is
        public. Falling back SILENTLY is the bug: the model then reports a
        stranger's view of the site as the owner's account."""
        browser.note_signed_in("https://eon.pl/")
        monkeypatch.setattr(
            web_module,
            "_fetch",
            lambda url: ("<html><body>public tariff page</body></html>", "text/html", url),
        )

        def unavailable(url, **kw):
            raise browser.BrowserUnavailable("playwright is not installed")

        monkeypatch.setattr(browser, "read", unavailable)
        out = web_module.read_url("https://eon.pl/cennik")
        assert "fetched ANONYMOUSLY" in out
        assert "playwright is not installed" in out   # the reason, not just the fact
        assert "public tariff page" in out
        assert "sign-in form" not in out              # this page was not one

    def test_an_anonymous_read_that_lands_on_a_login_form_says_that_too(
        self, state, monkeypatch
    ):
        """Anonymous AND walled: the page carries no account content at all, so
        the model must not mine it for one."""
        browser.note_signed_in("https://eon.pl/")
        monkeypatch.setattr(
            web_module, "_fetch", lambda url: (self.LOGIN_HTML, "text/html", url)
        )

        def unavailable(url, **kw):
            raise browser.BrowserUnavailable("the browser is being driven by hand")

        monkeypatch.setattr(browser, "read", unavailable)
        out = web_module.read_url("https://eon.pl/mojeon")
        assert "fetched ANONYMOUSLY" in out
        assert "This page is a sign-in form" in out
        assert "driven by hand" in out

    def test_the_browser_is_launched_at_most_once_per_read(self, state, monkeypatch):
        """The pre-fetch route and the failure routes are the same escalation. A
        signed-in host that 403s used to reach `_browser_read` twice."""
        browser.note_signed_in("https://eon.pl/")
        launches = []

        def once(url, **kw):
            launches.append(url)
            raise browser.BrowserUnavailable("not installed")

        monkeypatch.setattr(browser, "read", once)
        monkeypatch.setattr(web_module, "_fetch", _http_error(403))
        assert web_module.read_url("https://eon.pl/mojeon").startswith("ERROR")
        assert len(launches) == 1


class TestAskingForAPassword:
    """`asks_to_sign_in` — the fetch path's evidence that a page is a door.

    The FIELD, never the wording: "Zaloguj się" / "Sign in" sits in the nav of
    half the logged-in web, and matching words would need maintaining per
    language on a corpus that is mostly Polish."""

    @pytest.mark.parametrize(
        "html",
        [
            '<input type="password" name="x">',
            "<input type=password>",
            "<INPUT TYPE='PASSWORD'>",
            '<input class="field" type = "password" required>',
        ],
    )
    def test_a_password_field_in_any_spelling(self, html):
        assert browser.asks_to_sign_in(html) is True

    @pytest.mark.parametrize(
        "html",
        [
            "",
            "<p>Zaloguj się</p>",                       # the word alone is not a form
            '<a href="/login">Sign in</a>',             # a nav link is not a form
            '<input type="email"><input type="text">',
            "the word password in prose",
        ],
    )
    def test_everything_else_is_not_a_sign_in_page(self, html):
        assert browser.asks_to_sign_in(html) is False


class TestSheddingASouredReputation:
    """A wall on a warm profile is usually the SCORE, not the page (#221).

    Measured on allegro.pl: an offer page returning 7 833 characters on a cold
    profile returned ZERO on a warm one, and dropping `datadome` alone took it
    back to 7 874. Without this the browser was WEAKER than it should be, and
    aish gave up on a page it could read — which is what the owner reported."""

    class FakeContext:
        def __init__(self, cookies):
            self._cookies = list(cookies)
            self.cleared = []

        async def cookies(self):
            return self._cookies

        async def clear_cookies(self, *, name=None, domain=None, path=None):
            self.cleared.append((name, domain))
            self._cookies = [
                c for c in self._cookies
                if not (c["name"] == name and c["domain"] == domain)
            ]

    def _run(self, coro):
        return asyncio.new_event_loop().run_until_complete(coro)

    def test_the_scoring_cookie_is_dropped(self):
        ctx = self.FakeContext([{"name": "datadome", "domain": ".allegro.pl"}])
        assert self._run(browser._shed_reputation(ctx, "https://allegro.pl/oferta/x")) is True
        assert ("datadome", ".allegro.pl") in ctx.cleared

    def test_a_login_cookie_is_NEVER_dropped(self):
        """The same jar holds the sessions the owner signed in for by hand —
        the entire reason the profile persists. Clearing those to fix a scrape
        would trade the feature for the workaround."""
        ctx = self.FakeContext([
            {"name": "datadome", "domain": ".allegro.pl"},
            {"name": "QXLSESSID", "domain": ".allegro.pl"},
            {"name": "wdctx", "domain": ".allegro.pl"},
        ])
        self._run(browser._shed_reputation(ctx, "https://allegro.pl/oferta/x"))
        survivors = {c["name"] for c in self._run(ctx.cookies())}
        assert "QXLSESSID" in survivors
        assert "wdctx" in survivors
        assert "datadome" not in survivors
        assert all(name in browser._REPUTATION_COOKIES for name, _ in ctx.cleared)

    def test_a_pass_token_is_kept(self):
        """`cf_clearance` is EVIDENCE a challenge was already solved. Dropping
        it would throw away a good thing and invite the challenge back."""
        assert "cf_clearance" not in browser._REPUTATION_COOKIES
        ctx = self.FakeContext([{"name": "cf_clearance", "domain": ".shop.example"}])
        assert self._run(browser._shed_reputation(ctx, "https://shop.example/x")) is False

    def test_nothing_is_shed_for_an_unparseable_url(self):
        ctx = self.FakeContext([{"name": "datadome", "domain": ".allegro.pl"}])
        assert self._run(browser._shed_reputation(ctx, "not a url")) is False
        assert ctx.cleared == []

    def test_only_this_host_is_touched(self):
        ctx = self.FakeContext([{"name": "datadome", "domain": ".other.example"}])
        self._run(browser._shed_reputation(ctx, "https://allegro.pl/x"))
        assert all(domain.endswith("allegro.pl") for _, domain in ctx.cleared)


class TestPasswordsAreNeverReadBack:
    """The JPEG already carries everything VISIBLE, so pre-filling an ordinary
    field adds nothing. A password field shows dots — the pixels have never
    carried the value — so reading `input[type=password].value` would be
    strictly NEW exposure, of a credential Chrome's own profile may have
    autofilled and aish never saw typed. Rendering it masked on the phone does
    not undo transmitting it."""

    def test_the_probe_refuses_a_password_value(self):
        js = browser._FOCUS_JS
        assert "type === 'password'" in js
        assert "!secret" in js   # value is read only when NOT secret

    def test_a_revealed_password_is_still_refused(self):
        """Sites flip type=password to type=text for their own eye button.
        Keying only on the momentary type would let tapping that first launder
        the value into the read-back path."""
        js = browser._FOCUS_JS
        assert "current-password" in js
        assert "new-password" in js

    def test_the_page_text_is_never_used_as_a_field_value(self):
        """An early probe fell back to innerText for non-fields and returned
        the WHOLE PAGE as a "field value"."""
        assert "innerText" not in browser._FOCUS_JS.split("const value")[1]


class TestAFieldInsideAnIframeIsTheFocus:
    """booksy.com's sign-in is a cross-origin iframe. Tapping its e-mail box
    left the main document reporting the IFRAME as focused, the probe stopped
    at that first answer, and the owner's view offered no keyboard — the child
    frame holding the focused input was never asked."""

    class Frame:
        def __init__(self, answer, box=None):
            self.answer, self.box = answer, box

        async def evaluate(self, js):
            return self.answer

        async def frame_element(self):
            frame = self

            class Element:
                async def bounding_box(self):
                    return frame.box

            return Element()

    @staticmethod
    def _field(tag, editable, x, y):
        return {"tag": tag, "editable": editable, "kind": "text" if editable else "other",
                "rect": {"x": x, "y": y, "w": 300, "h": 40}}

    def _probe(self, frames, click):
        import asyncio

        class Page:
            main_frame = frames[0]

        Page.frames = frames
        return asyncio.new_event_loop().run_until_complete(browser._focus_info(Page(), click))

    def test_the_field_in_the_child_frame_wins_over_the_iframe_holding_it(self):
        main = self.Frame(self._field("iframe", False, 500, 180))
        child = self.Frame(self._field("input", True, 16, 145), box={"x": 528, "y": 183})
        info = self._probe([main, child], click=(700, 350))
        assert info["tag"] == "input" and info["editable"]
        assert info["rect"]["x"] == 544 and info["rect"]["y"] == 328
        assert info["tapped"] is True

    def test_an_unreadable_child_still_leaves_the_iframe_as_the_answer(self):
        main = self.Frame(self._field("iframe", False, 500, 180))
        silent = self.Frame(None)
        info = self._probe([main, silent], click=(600, 200))
        assert info["tag"] == "iframe" and info["tapped"] is True

    def test_a_blank_aria_label_does_not_hide_the_visible_label(self):
        assert "(a.getAttribute('aria-label') || '').trim()" in browser._FOCUS_JS


class TestEditingUsesRealKeystrokes:
    def test_fill_selects_all_then_types(self):
        """Playwright fill() dispatches ONE input event and no key events, so
        keystroke-listening widgets break — and 2FA code boxes break outright:
        six one-character inputs that advance on each keyup would receive
        "123456" in box one. This feature's primary scenario is logins."""
        import inspect

        source = inspect.getsource(browser.view_act)
        assert "ControlOrMeta+a" in source
        assert "keyboard.type" in source
        assert ".fill(" not in source


class TestNativeDialogsAreDeadEnds:
    """A native dialog is browser CHROME, not page content, so `screenshot`
    cannot see it and the owner has nothing to tap (#221).

    Passkeys are the case that bit: Google's sign-in uses WebAuthn conditional
    UI, which fires the moment an email field is focused. The owner reported
    the page going grey after entering his email, with the password step never
    arriving and Back not recovering it — a prompt he could not see. Measured
    in this browser before the fix: WebAuthn available, conditional mediation
    available."""

    def test_passkey_dialogs_are_turned_off_in_the_browser_not_the_page(self):
        """booksy.com challenged every sign-in made in the view and none in the
        owner's own tab of the same Chrome; the view deleted the WebAuthn API
        from every frame, hCaptcha's included. Chrome's WebAuthn domain keeps
        the API and removes only the dialogs."""
        import asyncio

        sent, scripts = [], []

        class Session:
            async def send(self, method, params):
                sent.append((method, params))

        class Context:
            async def new_cdp_session(self, page):
                return Session()

        class Page:
            context = Context()

            async def add_init_script(self, script):
                scripts.append(script)

        owner = browser._Owner()
        asyncio.new_event_loop().run_until_complete(
            browser._no_native_passkey_ui(owner, Page())
        )
        assert sent == [("WebAuthn.enable", {"enableUI": False})]
        assert scripts == [] and owner.view_passkeys == "browser"
        assert owner.view_webauthn is not None   # held: detaching restores the dialogs

    def test_a_refused_domain_falls_back_to_the_page_script_and_says_so(self):
        import asyncio

        scripts = []

        class Context:
            async def new_cdp_session(self, page):
                raise RuntimeError("Target closed")

        class Page:
            context = Context()

            async def add_init_script(self, script):
                scripts.append(script)

        owner = browser._Owner()
        asyncio.new_event_loop().run_until_complete(
            browser._no_native_passkey_ui(owner, Page())
        )
        assert scripts == [browser._NO_NATIVE_CREDENTIAL_UI]
        assert owner.view_passkeys == "page-script"

    def test_the_view_turns_them_off_before_navigating(self):
        import inspect

        source = inspect.getsource(browser._open_view)
        assert "if VIEW_SUPPRESS_PASSKEYS:" in source
        assert "_no_native_passkey_ui(owner, page)" in source
        assert "add_init_script(_NO_NATIVE_CREDENTIAL_UI)" not in source
        assert source.index("_no_native_passkey_ui") < source.index("page.goto")

    def test_suppression_is_on(self):
        """Off was an experiment; booksy.com refused the sign-in all the same,
        and off is the Google passkey dead end."""
        assert browser.VIEW_SUPPRESS_PASSKEYS is True

    def test_a_native_dialog_is_reported_rather_than_silently_dismissed(self):
        """Playwright dismisses dialogs by DEFAULT, silently — so a login that
        alerts an error would vanish without trace."""
        import inspect

        assert "filechooser" in inspect.getsource(browser._open_view)
        assert "cannot be shown here" in inspect.getsource(browser._refuse_upload)


class TestDetailIsFetchedForWhatHeIsLookingAt:
    """A frame is an OVERVIEW; sharpness past its density is fetched (#227).

    The owner met a blurred page above a 2.5x zoom, and no density setting fixes
    it: zoom goes to 4x, and a frame is sharp only to `zoom == density`, so
    serving 4x from the frame would mean a 1.3 MB, 228 ms capture on EVERY
    glance and scroll. A patch of the visible rectangle is 90 KB and 18 ms at
    that zoom — and gets cheaper the further in he goes, because the region
    shrinks as fast as the scale grows. Detail is O(screen); density is O(page).
    """

    def test_a_frame_is_still_dense_enough_for_ordinary_zooming(self):
        """Density was dropped to 1.5 to save bytes, which was the wrong target
        — this JPEG never reaches the model, so its only cost is Mac -> phone,
        about 90 ms of a 1-3 s trip. It buys sharpness he noticed at once."""
        assert browser.VIEW_SCALE >= 2

    def test_the_scale_is_capped_at_what_a_screen_can_show(self):
        _, _, _, _, scale = browser.detail_request(0, 0, 400, 600, 99, 1280, 1950)
        assert scale == browser.VIEW_DETAIL_MAX_SCALE
        _, _, _, _, floor = browser.detail_request(0, 0, 400, 600, 0.1, 1280, 1950)
        assert floor == 1.0

    def test_a_rect_off_the_page_is_pulled_BACK_not_refused(self):
        """A rounding error at the edge of a zoomed page should cost a few
        pixels of coverage, not the capture."""
        x, y, w, h, _ = browser.detail_request(2000, 3000, 400, 600, 2, 1280, 1950)
        assert (x, y, w, h) == (880, 1350, 400, 600)
        assert x + w <= 1280 and y + h <= 1950

    def test_a_rect_bigger_than_the_page_becomes_the_page(self):
        x, y, w, h, _ = browser.detail_request(-50, -50, 9999, 9999, 2, 1280, 1950)
        assert (x, y, w, h) == (0, 0, 1280, 1950)

    def test_junk_from_the_socket_does_not_reach_chrome(self):
        x, y, w, h, scale = browser.detail_request(
            {"x": 1}, None, "abc", [], "nope", 1280, 1950
        )
        assert (x, y) == (0, 0)
        assert 16 <= w <= 1280 and 16 <= h <= 1950
        assert 1.0 <= scale <= browser.VIEW_DETAIL_MAX_SCALE

    def test_an_oversized_ask_loses_SCALE_and_never_coverage(self):
        """Shrinking the rect would silently cover less of what he is looking
        at; shrinking the scale only means the patch is less sharp than his
        screen could show, which he can see past."""
        x, y, w, h, scale = browser.detail_request(0, 0, 1280, 1950, 4, 1280, 1950)
        assert (w, h) == (1280, 1950)
        assert w * h * scale * scale <= browser.VIEW_DETAIL_MAX_PIXELS
        assert scale < 4

    def test_a_screenful_stays_a_screenful_however_far_he_zooms(self):
        """The reason this scales where density does not: at 2x the visible
        region is half the page, at 4x a quarter — and the pixel count of the
        capture barely moves, because scale rises exactly as the region falls."""
        counts = []
        for zoom in (2, 2.5, 3, 4):
            w = 1280 / zoom
            h = 1950 / zoom
            _, _, cw, ch, s = browser.detail_request(0, 0, w, h, zoom, 1280, 1950)
            counts.append(cw * s * ch * s)
        assert max(counts) / min(counts) < 1.05


class TestTheViewIsDesktopSoOneFrameCarriesMore:
    """ROUND TRIPS ARE THE SCARCE RESOURCE; zoom is free.

    The view was briefly given a mobile identity, because serving the phone's
    web to a phone-shaped viewport looked obviously right. It was wrong for
    this UI, and the owner's screenshot settled it: allegro.pl's mobile home
    page filled the whole frame with an app-install coupon, a logo, a promo
    strip and a nav bar — no content at all — so reaching anything cost scroll
    after scroll, one round trip each.

    Measured on allegro.pl: a 430-wide viewport yields ~7 000 characters and 61
    prices; 1280-wide yields ~16 400 and 114. Nearly triple the page per round
    trip, and the owner zooms into it locally for nothing."""

    def test_the_page_is_asked_for_at_desktop_width(self):
        assert browser.VIEW_DESKTOP_WIDTH >= 1024
        width, _height = browser.view_size(430, 717)
        assert width == browser.VIEW_DESKTOP_WIDTH

    def test_the_stage_SHAPE_is_preserved_so_nothing_is_letterboxed(self):
        """object-fit: contain wastes whatever does not match. A frame shaped
        like the stage is all page."""
        for stage_w, stage_h in ((430, 717), (390, 560), (820, 500)):
            width, height = browser.view_size(stage_w, stage_h)
            assert abs((height / width) - (stage_h / stage_w)) < 0.02

    def test_there_is_no_mobile_identity_left_to_split_the_session(self):
        """Reads must stay desktop (allegro.pl answers ANY mobile identity with
        403 and zero text), so a mobile view meant a session created as a phone
        and read as a desktop — the mismatch bot-scoring exists to catch."""
        assert not hasattr(browser, "MOBILE_UA")
        assert not hasattr(browser, "view_identity")

    def test_junk_still_falls_back_rather_than_dividing_by_zero(self):
        assert browser.view_size(0, 0) == browser.view_size(None, None)
        assert browser.view_size("x", "y")[0] == browser.VIEW_DESKTOP_WIDTH


class TestFramesWaitForThePageToSettle:
    """The owner PROVED this with paired screenshots: a partly-rendered page,
    then the finished one, with no navigation between — only another frame. The
    picture had been wrong, not the page. A fixed sleep cannot fix it, because
    "loaded" is a property of the page, not a duration."""

    def test_a_frame_can_settle_before_capturing(self):
        import inspect

        source = inspect.getsource(browser._frame)
        assert "if settle:" in source
        # With the VIEW's probe: its counters live in an isolated world.
        assert "await _settle(page, probe=lambda: _view_eval(owner, page, _WATCH_JS))" in source

    def test_the_first_frame_does_NOT_wait_for_the_settle(self):
        """Waiting for quiet before showing ANYTHING read as nothing
        happening. The quick frame goes out, then one correction if the page
        moved — "it's fine to show two screenshots… needs to be just once"."""
        import inspect

        source = inspect.getsource(browser._frame)
        assert "FIRST_FRAME_MS" in source
        assert browser.FIRST_FRAME_MS < browser.SETTLE_MAX_MS

    def test_settling_is_bounded(self):
        """A page that never goes quiet — a ticker, a spinner — must still
        produce a frame rather than hanging the view."""
        import inspect

        source = inspect.getsource(browser._settle)
        assert "SETTLE_MAX_MS" in source
        assert source.count("except") >= 2   # every wait degrades, none raises


class TestTheWatcherKeepsLookingAfterTheFirstCorrection:
    """One correction fixed the common case and missed the two that cost the
    owner most: a SPINNER, whose DOM is perfectly still while the page is
    plainly unfinished, and a SCROLL, whose lazily loaded images arrived with no
    correction scheduled at all. Both left him tapping the page to force a
    frame. The policy is pure so every one of these cases — each of which only
    shows up on a real site at a real speed — is decidable with no browser."""

    def _step(self, **over):
        args = dict(
            moved=False, quiet_ms=9_999, ready=True, elapsed_ms=1_000,
            since_capture_ms=9_999, captured=0,
        )
        args.update(over)
        return browser.watch_step(**args)

    def test_a_finished_page_is_let_go_of(self):
        """Nothing moved, the page is complete and still: stop looking. This is
        the ordinary case and it must cost ONE probe, not a capture — which is
        the inversion of #223, where every interaction paid for a second full
        capture and then threw it away when the bytes matched."""
        assert self._step() == "stop"

    def test_a_spinner_is_not_mistaken_for_a_finished_page(self):
        """The case the settle test cannot see. `ready` is true and the DOM has
        been still for a second — the page is a CSS donut going round — so the
        old predicate called this done. It is only let go of once nothing has
        CHANGED since the frame on screen; here something has."""
        assert self._step(moved=True, quiet_ms=9_999) == "capture"

    def test_a_page_still_being_written_into_is_waited_for(self):
        """Moved, but not yet still: capturing now would photograph a half-drawn
        page and spend the capture budget doing it."""
        assert self._step(moved=True, quiet_ms=10) == "wait"

    def test_an_unfinished_page_is_not_let_go_of_while_it_is_quiet(self):
        """A skeleton pauses between arriving and being filled in. Stillness
        alone is not done — `readyState` has to agree, or the watcher would quit
        in the gap that the whole feature exists to cover."""
        assert self._step(ready=False) == "wait"

    def test_a_momentarily_quiet_page_is_not_taken_for_a_finished_one(self):
        """The bug the first version of this shipped with, caught against real
        Chrome. Letting go the instant a page went still meant the watcher quit
        ~2.6s after a spinner appeared and the contents landed at 3s — the exact
        failure it was built to fix. Stillness NOW says nothing about stillness
        later, because the whole premise here is that arrival is late."""
        assert self._step(quiet_ms=400) == "wait"
        assert self._step(quiet_ms=browser.WATCH_SETTLED_MS) == "stop"
        assert browser.WATCH_SETTLED_MS > browser.WATCH_QUIET_MS

    def test_captures_are_rate_limited(self):
        """A page can change continuously; the owner's phone should not receive
        continuously. Movement inside the gap waits rather than capturing."""
        assert self._step(moved=True, since_capture_ms=50) == "wait"

    def test_an_animated_page_costs_a_bounded_number_of_frames(self):
        """What answers #223. A carousel never stops moving, so the cap is what
        stands between a few extra frames and an open-ended stream — and it caps
        CAPTURES, not sends, or identical bytes would loop for free."""
        assert self._step(moved=True, captured=browser.WATCH_MAX_CAPTURES) == "stop"

    def test_the_watch_ends_even_if_the_page_never_does(self):
        """A ticker is not an interaction. Past the ceiling the watcher takes one
        last look, so the freshest picture is what stays on screen, and lets go."""
        assert self._step(moved=True, elapsed_ms=browser.WATCH_MAX_MS) == "last"
        assert self._step(moved=False, elapsed_ms=browser.WATCH_MAX_MS) == "stop"

    def test_a_page_that_will_not_answer_is_captured_rather_than_assumed_done(self):
        """"Cannot tell" must never be read as "nothing happened". A page
        mid-navigation cannot run the probe, and that is exactly the moment a
        frame is most likely to be wrong — so it falls back to what the code did
        before there was a probe, and captures."""
        assert self._step(unknown=True, moved=False) == "capture"
        assert self._step(unknown=True, since_capture_ms=50) == "wait"

    def test_the_probe_watches_the_network_as_well_as_the_dom(self):
        """A lazily loaded image changes an existing `src` and adds no node at
        all, so a DOM-only watcher is blind to the entire scroll half of this
        bug. A completed response is the signal that catches it — and the same
        one that fires when a spinner's contents arrive."""
        assert "PerformanceObserver" in browser._WATCH_JS
        assert "MutationObserver" in browser._WATCH_JS

    def test_the_probe_reinstalls_itself_after_a_navigation(self):
        """It is installed by the probe rather than by `add_init_script`, so a
        new document — which has no `window.__aish_watch` — gets counters again
        instead of silently reporting a page that never changes."""
        assert "let w = window.__aish_watch;" in browser._WATCH_JS
        assert "if (!w)" in browser._WATCH_JS

    def test_a_frame_carries_the_generation_it_was_captured_at(self, monkeypatch):
        """"Has anything happened since the picture they are LOOKING AT?" is the
        only comparison that answers whether the screen is still true. Comparing
        against the last poll instead would absorb whatever arrived between the
        capture and the first probe — which is the narrow window this whole
        feature is about."""
        import asyncio

        # The view reads its probe in an isolated world (`_view_eval`); these
        # fakes answer through `evaluate`, so route the seam to them.
        async def through_evaluate(owner, page, js, *, quiet=True):
            return await page.evaluate(js)

        monkeypatch.setattr(browser, "_view_eval", through_evaluate)

        class Page:
            url = "https://x.pl/"
            viewport_size = {"width": 1280, "height": 2134}
            main_frame = None
            frames = ()

            async def evaluate(self, js):
                if "__aish_watch" in js:
                    return {"gen": 41, "quiet": 800, "ready": True}
                return None

            async def screenshot(self, **k):
                return b"\xff\xd8"

            async def title(self):
                return "T"

            async def wait_for_timeout(self, ms):
                pass

        owner = browser._Owner()
        owner.view = Page()
        owner.navigations = 2
        frame = asyncio.new_event_loop().run_until_complete(
            browser._frame(owner, settle=False)
        )
        assert (frame.nav, frame.gen) == (2, 41)

    def test_a_page_that_will_not_run_the_probe_still_yields_a_frame(self):
        """The generation is a convenience for the watcher, never a condition of
        the picture. A page with no scripting must still be shown."""
        import asyncio

        class Mute:
            url = "https://x.pl/"
            viewport_size = {"width": 1280, "height": 2134}
            main_frame = None
            frames = ()

            async def evaluate(self, js):
                raise RuntimeError("Execution context was destroyed")

            async def screenshot(self, **k):
                return b"\xff\xd8"

            async def title(self):
                return "T"

            async def wait_for_timeout(self, ms):
                pass

        owner = browser._Owner()
        owner.view = Mute()
        frame = asyncio.new_event_loop().run_until_complete(
            browser._frame(owner, settle=False)
        )
        assert frame.jpeg == b"\xff\xd8" and frame.gen == -1

    def test_watching_never_starts_a_browser(self):
        """A poll that launched the thing it is polling would bring Chrome up on
        a machine nobody asked. With no browser thread there is no page, and the
        honest answer about what it is doing is nothing."""
        assert browser._no_browser_yet() is True
        assert browser.view_activity() is None
        assert browser.view_settled_frame() is None


class TestAnAlreadyQuietPageNeedsNoCorrection:
    """#223, fix 1. Most interactions used to ship two frames of a few hundred
    KB over a mobile connection, and the second one is worth nothing when the
    page had already finished before the shutter fell.

    The whole question is what "already finished" is allowed to mean. The bar
    is the WATCHER'S OWN letting-go window and never lower — believing a
    momentarily quiet page is the bug that shipped once and was caught only
    against real Chrome — plus the half stillness alone cannot supply: nothing
    on the wire."""

    def _quiet(self, **over):
        state = {"gen": 3, "quiet": browser.WATCH_SETTLED_MS, "ready": True}
        state.update(over)
        return state

    def test_an_inert_page_is_finished(self):
        assert browser.already_finished(
            activity=self._quiet(), requests_in_flight=0
        ) is True

    def test_a_request_on_the_wire_means_something_is_still_coming(self):
        """The half the issue named, and the one that makes the rest safe.
        Stillness is measured from the page's last mutation, which may predate
        the interaction entirely — a click that fires a request and mutates
        nothing yet reads as quiet-for-ten-seconds. The wire says otherwise."""
        assert browser.already_finished(
            activity=self._quiet(), requests_in_flight=1
        ) is False

    def test_a_momentarily_quiet_page_is_not_finished(self):
        """The same bar `watch_step` lets go on, deliberately. A lower one here
        would rebuild the spinner bug one layer up: the watcher would never be
        started, so nothing would be left to catch the late arrival."""
        assert browser.already_finished(
            activity=self._quiet(quiet=400), requests_in_flight=0
        ) is False
        assert browser.WATCH_SETTLED_MS > browser.WATCH_QUIET_MS

    def test_a_document_still_parsing_is_not_finished(self):
        assert browser.already_finished(
            activity=self._quiet(ready=False), requests_in_flight=0
        ) is False

    def test_a_page_that_would_not_answer_is_never_called_finished(self):
        """"Cannot tell" must never be read as "nothing more is coming" — the
        same asymmetry `watch_step` keeps, resolved the same way."""
        assert browser.already_finished(
            activity=None, requests_in_flight=0
        ) is False

    def test_the_frame_reports_what_it_observed_at_the_shutter(self, monkeypatch):
        """Not which code path ran. `_settle` returns on a timeout and on three
        unanswered probes as well as on a finished page, so "we called settle"
        is not evidence of anything; the probe read beside the screenshot is."""
        import asyncio

        # The view reads its probe in an isolated world (`_view_eval`); these
        # fakes answer through `evaluate`, so route the seam to them.
        async def through_evaluate(owner, page, js, *, quiet=True):
            return await page.evaluate(js)

        monkeypatch.setattr(browser, "_view_eval", through_evaluate)

        class Page:
            url = "https://x.pl/"
            viewport_size = {"width": 1280, "height": 2134}
            main_frame = None
            frames = ()

            def __init__(self, quiet):
                self._quiet = quiet

            async def evaluate(self, js):
                if "__aish_watch" in js:
                    return {"gen": 5, "quiet": self._quiet, "ready": True}
                return None

            async def screenshot(self, **k):
                return b"\xff\xd8"

            async def title(self):
                return "T"

            async def wait_for_timeout(self, ms):
                pass

        def frame_for(quiet, in_flight=0):
            owner = browser._Owner()
            owner.view = Page(quiet)
            owner.view_requests = in_flight
            return asyncio.new_event_loop().run_until_complete(
                browser._frame(owner, settle=False)
            )

        assert frame_for(browser.WATCH_SETTLED_MS).settled is True
        assert frame_for(100).settled is False
        assert frame_for(browser.WATCH_SETTLED_MS, in_flight=2).settled is False

    def test_the_count_comes_from_chrome_and_not_from_the_page(self):
        """Wrapping `window.fetch` would answer the same question and would make
        `fetch.toString()` report non-native code — a bot-detection signal on
        exactly the sites this browser exists to read. So the count is read
        from Playwright's request events, and nothing is injected."""
        import inspect

        source = inspect.getsource(browser._count_requests)
        assert 'page.on("request"' in source
        assert 'page.on("requestfinished"' in source
        assert 'page.on("requestfailed"' in source
        assert "evaluate" not in source and "add_init_script" not in source

    def test_the_count_is_wrong_only_in_the_safe_direction(self):
        """A leaked count — a long poll, a request neither finished nor failed
        — leaves the number too HIGH, which answers `False` and buys the
        watcher that would have run anyway. It can never go negative and read
        as quiet on a page that is not."""

        class Page:
            def __init__(self):
                self.handlers = {}

            def on(self, event, fn):
                self.handlers.setdefault(event, []).append(fn)

            def fire(self, event):
                for fn in self.handlers.get(event, []):
                    fn(None)

        owner = browser._Owner()
        page = Page()
        browser._count_requests(owner, page)
        page.fire("requestfinished")
        assert owner.view_requests == 0
        page.fire("request")
        page.fire("request")
        assert owner.view_requests == 2
        page.fire("requestfailed")
        assert owner.view_requests == 1


class TestSelectsAndNativePickers:
    """Chrome draws a <select> with NATIVE UI, which `page.screenshot` cannot
    capture — so a tapped select produced a frame that looked completely inert.
    Same dead end as the passkey prompt, and the same answer: the capability is
    brought into the page rather than left to browser chrome."""

    def test_a_select_reports_its_options(self):
        js = browser._FOCUS_JS
        assert "tag === 'select'" in js
        assert "a.options" in js
        assert "chosen: o.selected" in js

    def test_choosing_uses_select_option_not_typing(self):
        """`select_option` fires `change`, which is what a site listens for.
        Typing into a <select> does nothing at all."""
        import inspect

        source = inspect.getsource(browser.view_act)
        assert "select_option" in source

    def test_date_inputs_are_typed_rather_than_left_to_a_native_calendar(self):
        """A date input opens Chrome's own picker, invisible for the same
        reason — but it accepts typed text, so it is treated as editable."""
        js = browser._FOCUS_JS
        for kind in ("'date'", "'time'", "'month'"):
            assert kind in js


class TestEveryActionActuallyRuns:
    """EXECUTES each view action against a fake page.

    A total interaction outage shipped while 68 tests passed: a new `if` block
    was inserted mid-chain, splitting one if/elif/else into two, so `click`,
    non-secret `fill` and `clear` fell through to `raise ValueError("unknown
    view action")` — after the click had already been performed on the page.
    Every tap would have errored.

    It passed because the input-contract tests read `inspect.getsource` and
    never call anything. Source inspection cannot see control flow; this can."""

    class FakePage:
        url = "https://example.com/"

        def __init__(self):
            self.did = []
            self.mouse = self._Mouse(self)
            self.keyboard = self._Keyboard(self)

        class _Mouse:
            def __init__(self, page):
                self.page = page

            async def click(self, x, y):
                self.page.did.append(("click", x, y))

            async def wheel(self, dx, dy):
                self.page.did.append(("wheel", dy))

            async def move(self, x, y):
                self.page.did.append(("move", x, y))

            async def down(self):
                self.page.did.append(("down",))

            async def up(self):
                self.page.did.append(("up",))

        class _Keyboard:
            def __init__(self, page):
                self.page = page

            async def press(self, key):
                self.page.did.append(("press", key))

            async def type(self, text, delay=None):
                self.page.did.append(("type", text))

        async def goto(self, *a, **k):
            self.did.append(("goto", a[0] if a else None))
            return type("R", (), {"status": 200})()

        async def reload(self, **k):
            self.did.append(("reload",))

        async def go_back(self, **k):
            self.did.append(("back",))

        async def set_viewport_size(self, size):
            self.did.append(("viewport", size["width"]))

        async def select_option(self, sel, value):
            self.did.append(("select", value))

        async def wait_for_timeout(self, ms):
            pass

        async def screenshot(self, **k):
            return b"\xff\xd8"

        async def title(self):
            return "T"

        async def inner_text(self, sel):
            return "text"

        async def evaluate(self, js):
            return [] if "meta" in js else None

        @property
        def viewport_size(self):
            return {"width": 1280, "height": 2134}

        @property
        def frames(self):
            return []

        @property
        def main_frame(self):
            return None

    def _owner(self):
        owner = browser._Owner()
        owner.view = self.FakePage()
        return owner

    def _run(self, owner, monkeypatch, action, **kwargs):
        import asyncio

        def drive(job, timeout):
            return asyncio.new_event_loop().run_until_complete(job(owner))

        monkeypatch.setattr(browser, "_submit", drive)
        monkeypatch.setattr(browser, "_settle", lambda page: asyncio.sleep(0))
        return browser.view_act(action, **kwargs)

    @pytest.mark.parametrize(
        "action,kwargs",
        [
            ("click", {"x": 10, "y": 20}),
            ("fill", {"text": "hello", "submit": False}),
            ("fill", {"text": "secret", "secret": True, "submit": True}),
            ("clear", {}),
            ("key", {"key": "Enter"}),
            ("scroll", {"dy": 400}),
            ("drag", {"path": [[1, 2, 0], [3, 4, 0]]}),
            ("back", {}),
            ("refresh", {}),
            ("goto", {"url": "https://example.com/x"}),
            ("choose", {"value": "two"}),
            ("resize", {"width": 430, "height": 717}),
        ],
    )
    def test_the_action_runs_and_returns_a_frame(self, action, kwargs, monkeypatch):
        owner = self._owner()
        frame = self._run(owner, monkeypatch, action, **kwargs)
        assert isinstance(frame, browser.Frame)
        assert owner.view.did, f"{action} did nothing to the page"

    def test_a_drag_presses_moves_along_the_path_and_releases(self, monkeypatch):
        """His gesture, in order: down at the start, every sampled point,
        up at the end. A teleport between endpoints is not what a slider
        check watches for."""
        owner = self._owner()
        self._run(
            owner, monkeypatch, "drag",
            path=[[10, 20, 0], [30, 21, 0], [60, 25, 0]],
        )
        mouse = [d for d in owner.view.did if d[0] in ("move", "down", "up")]
        assert mouse == [
            ("move", 10.0, 20.0), ("down",),
            ("move", 30.0, 21.0), ("move", 60.0, 25.0), ("up",),
        ]

    def test_a_scroll_wheels_where_the_finger_was(self, monkeypatch):
        """A wheel lands on what is under the mouse, and the mouse sat where
        the last tap left it — so a swipe over a widget's own scrolling panel
        scrolled something else."""
        owner = self._owner()
        self._run(owner, monkeypatch, "scroll", dy=300, at=[210, 330])
        mouse = [d for d in owner.view.did if d[0] in ("move", "wheel")]
        assert mouse == [("move", 210.0, 330.0), ("wheel", 300.0)]

    @pytest.mark.parametrize("at", [None, [1], ["1", "2"], [True, 2], [float("inf"), 1]])
    def test_a_scroll_without_a_usable_point_does_not_move_the_mouse(self, at, monkeypatch):
        owner = self._owner()
        self._run(owner, monkeypatch, "scroll", dy=300, at=at)
        assert [d for d in owner.view.did if d[0] == "move"] == []

    def test_a_drag_never_leaves_the_button_held(self, monkeypatch):
        """A down with no up makes every later tap part of the same drag."""
        owner = self._owner()
        page = owner.view

        async def broken_move(x, y):
            page.did.append(("move", x, y))
            if len([d for d in page.did if d[0] == "move"]) > 1:
                raise RuntimeError("target closed")

        page.mouse.move = broken_move
        with pytest.raises(RuntimeError):
            self._run(owner, monkeypatch, "drag", path=[[1, 1, 0], [2, 2, 0]])
        assert page.did[-1] == ("up",)

    def test_a_frame_carries_the_view_console(self, monkeypatch):
        owner = self._owner()
        owner.view_console.note("warn", "Failed to fetch hCaptcha token")
        frame = self._run(owner, monkeypatch, "scroll", dy=100)
        assert frame.console == ["warning: Failed to fetch hCaptcha token"]

    def test_every_frame_carries_the_views_refusals_none_is_drained(
        self, monkeypatch
    ):
        """Draining into one frame lost the report whenever that frame was
        never sent — the watcher drops a frame whose picture did not change."""
        owner = self._owner()
        refused = {"method": "POST", "where": "https://x.pl/l", "status": 400, "said": "no"}
        owner.view_failures = [refused]
        assert self._run(owner, monkeypatch, "scroll", dy=100).failures == [refused]
        assert self._run(owner, monkeypatch, "scroll", dy=100).failures == [refused]

    def test_a_reply_still_being_read_makes_it_into_the_frame(self, monkeypatch):
        """A page that already looks finished gets no follow-up frame, so a
        refusal whose body is mid-read at the shutter must be waited for."""
        import asyncio

        owner = self._owner()
        refused = {"method": "POST", "where": "https://x.pl/l", "status": 400, "said": "late"}
        owner.view_failures_pending = 1

        async def lands_late(page_job):
            async def arrive():
                await asyncio.sleep(0.2)
                owner.view_failures = [refused]
                owner.view_failures_pending = 0

            task = asyncio.ensure_future(arrive())
            frame = await page_job(owner)
            await task
            return frame

        def drive(job, timeout):
            return asyncio.new_event_loop().run_until_complete(lands_late(job))

        monkeypatch.setattr(browser, "_submit", drive)
        monkeypatch.setattr(browser, "_settle", lambda page: asyncio.sleep(0))
        assert browser.view_act("scroll", dy=100).failures == [refused]

    def test_the_detail_capture_really_reaches_chrome(self, monkeypatch):
        """EXECUTED, not read. `view_detail` goes straight to CDP because
        Playwright's screenshot() has no per-clip scale — a path nothing else
        here uses, so nothing else here would notice it breaking."""
        import asyncio
        import base64

        sent = []

        class FakeCDP:
            async def send(self, method, params):
                sent.append((method, params))
                return {"data": base64.b64encode(b"\xff\xd8patch").decode()}

            async def detach(self):
                sent.append(("detach", None))

        class FakeContext:
            async def new_cdp_session(self, page):
                return FakeCDP()

        owner = self._owner()
        owner.view.context = FakeContext()

        def drive(job, timeout):
            return asyncio.new_event_loop().run_until_complete(job(owner))

        monkeypatch.setattr(browser, "_submit", drive)
        patch = browser.view_detail(300, 460, 512, 780, 2.5)

        assert isinstance(patch, browser.Detail)
        assert patch.jpeg == b"\xff\xd8patch"
        method, params = sent[0]
        assert method == "Page.captureScreenshot"
        assert params["clip"] == {
            "x": 300, "y": 460, "width": 512, "height": 780, "scale": 2.5
        }
        assert params["format"] == "jpeg"
        # The scale CAPTURED rides back, so the client can tell a clamped patch
        # from the one it asked for.
        assert patch.scale == 2.5
        assert ("detach", None) in sent, "a CDP session was left on the target"

    def test_a_detail_with_no_view_open_is_nothing_rather_than_an_error(
        self, monkeypatch
    ):
        """A missing patch is a blurry patch, not a failure: the frame under it
        is still the page."""
        import asyncio

        owner = browser._Owner()
        owner.view = None
        monkeypatch.setattr(
            browser, "_submit",
            lambda job, timeout: asyncio.new_event_loop().run_until_complete(job(owner)),
        )
        assert browser.view_detail(0, 0, 100, 100, 2) is None

    def test_a_detail_capture_never_waits_for_the_page_to_settle(self, monkeypatch):
        """The page has not been touched — this is the same paint at more
        pixels. Settling would turn a sharpening into an interaction, and the
        owner is sitting there having stopped moving."""
        import inspect

        source = inspect.getsource(browser.view_detail)
        assert "_settle" not in source

    def test_a_click_really_clicks(self, monkeypatch):
        owner = self._owner()
        self._run(owner, monkeypatch, "click", x=11, y=22)
        assert ("click", 11.0, 22.0) in owner.view.did

    def test_a_password_fill_is_remembered_before_it_submits(self, monkeypatch):
        """Recorded after the Enter press, a fast navigation could increment the
        counter first and silently lose the sign-in question."""
        owner = self._owner()
        self._run(owner, monkeypatch, "fill", text="pw", secret=True, submit=True)
        assert owner.pending_signin == "example.com"
        assert owner.pending_nav == owner.navigations

    def _sign_in_watched(self, monkeypatch, tmp_path, *, cold):
        """A password went in, the page moved, and it stopped asking — the
        whole observation, through `view_act`, not through the record helper."""
        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        owner = self._owner()
        owner.view_cold = cold
        self._run(owner, monkeypatch, "fill", text="pw", secret=True, submit=True)
        assert owner.pending_signin == "example.com"
        owner.navigations = owner.pending_nav + 1
        frame = self._run(owner, monkeypatch, "key", key="Enter")
        assert frame.signin == "example.com", "the sign-in was not observed"

    def test_a_sign_in_watched_in_the_anon_view_never_routes_the_owners_reads(
        self, monkeypatch, tmp_path
    ):
        """The owner's record routes his `read_url` into his own profile. A
        sign-in made as nobody landed there and left the search profile's
        record empty: every earlier test of this drove the record helper
        directly, so the view path was never asked."""
        self._sign_in_watched(monkeypatch, tmp_path, cold=True)
        assert browser.search_logged_in_hosts() == {"example.com"}
        assert browser.seen_signed_in() == set()

    def test_a_sign_in_watched_in_his_own_view_is_still_his(
        self, monkeypatch, tmp_path
    ):
        self._sign_in_watched(monkeypatch, tmp_path, cold=False)
        assert browser.seen_signed_in() == {"example.com"}
        assert browser.search_logged_in_hosts() == set()


class TestTheSearchProfile:
    """The second identity, and the fence that keeps it at two (#264).

    Reading a results page needs a browser but must never need the owner's
    SESSION (#263) — a signed-in read is what `_login_gate` exists to stop, and
    a profile that has signed into nothing answers that gate's question by
    construction. Measured 2026-08-21: same IP, same minute, the signed-in
    profile got 200 and full results while this one got 429 and `/sorry`. The
    cost is real; carrying his session to dodge it is not the trade."""

    def test_the_search_profile_is_never_the_owners(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        search = browser.search_profile_dir()
        assert search != browser.profile_dir()
        assert browser.profile_dir() not in search.parents
        assert tmp_path in search.parents

    def test_the_search_profile_is_not_in_the_git_backed_config_tree(
        self, tmp_path, monkeypatch
    ):
        """The same reason the owner's profile is not: `~/.config/aish` is
        auto-committed and pushed, and a profile directory is made of cookies."""
        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        assert ".config" not in browser.search_profile_dir().parts

    def test_a_cold_context_opens_the_search_profile_and_nothing_else(self):
        import asyncio

        owner = browser._Owner()
        opened = []

        async def drive():
            owner._lock = asyncio.Lock()

            async def fake_open(profile, **kwargs):
                opened.append(profile)
                return object()

            owner._open = fake_open  # type: ignore[method-assign]
            await owner.cold_context()
            await owner.cold_context()  # a second caller reuses it

        asyncio.run(drive())
        assert opened == [browser.search_profile_dir()]
        assert owner._context is None  # the owner's browser was never launched

    def test_read_cold_is_the_only_thing_that_asks_for_the_cold_profile(
        self, monkeypatch
    ):
        seen = {}
        monkeypatch.setattr(
            browser, "read", lambda url, **kw: seen.update(kw) or "page"
        )
        browser._real_read_cold("https://example.com")  # conftest stubs the name
        assert seen["cold"] is True


class TestSigningInTheSearchProfile:
    """`/browser search <url>` — the only way that profile can get a session.

    Copying Google's cookies across from the owner's profile would be the
    obvious shortcut and it is the thing rule 3 of this design forbids: a
    session must be created in the browser that will later use it. So the
    remote view — the same one the owner signs in with — is pointed at the
    other profile instead."""

    def test_a_search_sign_in_never_changes_what_a_read_url_may_do(
        self, tmp_path, monkeypatch
    ):
        """The load-bearing separation.

        The owner's record is what ROUTES a read into his cookie-carrying
        profile. If a sign-in made in the search browser landed there, signing
        THAT profile into Google would start sending the owner's own reads of
        Google through a session he never established — a profile nobody reads
        with changing how another profile is read."""
        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        browser._remember_logins({"google.com"}, cold=True)
        assert browser.search_logged_in_hosts() == {"google.com"}
        assert browser.seen_signed_in() == set()
        assert "google.com" not in browser.seen_signed_in()

    def test_the_owners_sign_ins_do_not_make_the_search_browser_look_signed_in(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        browser.note_signed_in("https://allegro.pl/")
        assert browser.search_logged_in_hosts() == set()

    def test_a_cold_view_is_recorded_against_the_cold_profile(
        self, tmp_path, monkeypatch
    ):
        """The owner confirms a sign-in AFTER closing the view, so which record
        it lands in cannot be re-derived from the hosts — it is what the owner
        thread kept."""
        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        monkeypatch.setattr(browser, "_view_was_cold", lambda: True)
        browser._remember_logins({"accounts.google.com"}, cold=True)
        assert browser.search_logged_in_hosts() == {"accounts.google.com"}
        assert browser.seen_signed_in() == set()

    def test_a_warm_view_is_recorded_against_the_owners_profile(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        monkeypatch.setattr(browser, "_view_was_cold", lambda: False)
        browser._remember_logins({"eon.pl"}, cold=False)
        assert browser.seen_signed_in() == {"eon.pl"}
        assert browser.search_logged_in_hosts() == set()

    def test_the_view_opens_the_profile_it_was_asked_for(self, monkeypatch):
        asked = {}

        def fake_submit(job, timeout):
            class FakeOwner:
                view_cold = False

                async def close_now(self):
                    pass

                async def context(self, **kw):
                    asked["profile"] = "owner"
                    raise browser.BrowserUnavailable("stop here")

                async def cold_context(self, **kw):
                    asked["profile"] = "search"
                    raise browser.BrowserUnavailable("stop here")

            import asyncio

            try:
                asyncio.run(job(FakeOwner()))
            except browser.BrowserUnavailable:
                pass

        monkeypatch.setattr(browser, "_submit", fake_submit)
        monkeypatch.setattr(browser, "unavailable_reason", lambda: "")
        browser.view_open("https://accounts.google.com", cold=True)
        assert asked["profile"] == "search"
        browser.view_open("https://accounts.google.com")
        assert asked["profile"] == "owner"

    def test_a_bare_host_from_the_web_actually_opens(self, monkeypatch):
        """Measured broken, not imagined: `view_open("example.com")` came back
        `about:blank` with "could not open example.com (Error)".

        The web app sends the typed line straight to `view_open`, and only the
        CLI normalised the scheme first — so the surface the owner actually uses
        was the one that never worked."""
        seen = {}

        def fake_submit(job, timeout):
            import asyncio

            class FakeOwner:
                view_cold = False

                async def close_now(self):
                    pass

                async def context(self, **kw):
                    raise browser.BrowserUnavailable("stop here")

            async def note(owner, url, w, h, cold=False):
                seen["url"] = url

            monkeypatch.setattr(browser, "_open_view", note)
            asyncio.run(job(FakeOwner()))

        monkeypatch.setattr(browser, "_submit", fake_submit)
        monkeypatch.setattr(browser, "unavailable_reason", lambda: "")
        browser.view_open("example.com")
        assert seen["url"] == "https://example.com"
        browser.view_open("http://example.com")
        assert seen["url"] == "http://example.com"

    def test_browser_search_says_what_that_profile_is_for(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        text = browser.command("anon")
        assert "search-profile" in text
        assert "nothing" in text  # signed into nothing, and it says so
        assert "/browser anon <url>" in text

    def test_the_bare_listing_points_at_it(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        assert "/browser anon" in browser.command("")


class TestTheAddressBar:
    """`as_address` — the location box takes an address OR a search.

    It took only addresses, so typing `krzyżacy 1960 obsada` became
    `https://krzyżacy 1960 obsada`, Chrome refused it, and the view came back
    blank. Searching from aish's own browser meant typing a google.com/search
    URL by hand. Deciding between the two is a heuristic and there is no version
    that is not; these are Chrome's rules, and the DEFAULT is what matters — an
    unrecognised single word is far more often something to look up than a host
    to visit."""

    def test_an_explicit_scheme_is_taken_at_its_word(self):
        assert browser.as_address("https://x.pl/a?b=1") == "https://x.pl/a?b=1"
        assert browser.as_address("http://x.pl") == "http://x.pl"

    def test_anything_with_a_space_in_it_is_a_search(self):
        """No address has a space, so this needs no cleverness at all."""
        for typed in ("krzyżacy 1960 obsada", "site:python.org tutorial", "2 + 2"):
            assert "google.com/search" in browser.as_address(typed), typed

    def test_a_dotted_host_is_an_address(self):
        assert browser.as_address("python.org") == "https://python.org"
        assert browser.as_address("eon.pl/mojeon") == "https://eon.pl/mojeon"

    def test_a_bare_word_is_a_search_not_a_hostname(self):
        """The default, and the reason the whole thing is usable: `nbp` is a
        thing to look up, not a machine to visit."""
        assert "google.com/search" in browser.as_address("nbp")
        assert "google.com/search" in browser.as_address("anon")

    def test_a_number_with_a_dot_is_not_a_host(self):
        """`3.14` is shaped like a host and is never one — the last label has
        to start with a letter."""
        assert "google.com/search" in browser.as_address("3.14")

    def test_the_lan_gets_http_because_nothing_there_serves_tls(self):
        """His Home Assistant and aish's own web app are both plain http, and
        https there fails rather than falling back."""
        assert browser.as_address("localhost:8899") == "http://localhost:8899"
        assert browser.as_address("192.168.10.20:8787") == "http://192.168.10.20:8787"

    def test_nothing_typed_is_nothing_to_open(self):
        assert browser.as_address("   ") == ""


class TestRecentPages:
    """Where the view has been, so reopening is a tap (#264)."""

    def test_one_row_per_site_newest_first(self, tmp_path, monkeypatch):
        """The owner's own framing: search from here a few times and the ten
        most recent PAGES are ten google.com rows, pushing off the list the
        address he opened it to find."""
        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        browser.remember_page("https://eon.pl/a", "E.ON")
        browser.remember_page("https://google.com/search?q=1", "one")
        browser.remember_page("https://google.com/search?q=2", "two")
        rows = browser.recent_pages()
        assert [r["host"] for r in rows] == ["google.com", "eon.pl"]
        assert rows[0]["url"].endswith("q=2")  # the newest visit to that site

    def test_it_remembers_which_profile_the_page_was_open_in(
        self, tmp_path, monkeypatch
    ):
        """Reopening a page in the wrong browser silently swaps which sessions
        are attached to it."""
        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        browser.remember_page("https://x.pl/", "X", cold=True)
        assert browser.recent_pages()[0]["profile"] == "search"

    def test_it_is_bounded(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        for i in range(browser.RECENT_MAX + 10):
            browser.remember_page(f"https://site{i}.example/", f"n{i}")
        assert len(browser.recent_pages()) == browser.RECENT_MAX

    def test_a_page_that_is_not_a_page_is_not_remembered(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        for junk in ("about:blank", "", "chrome://newtab", "data:text/html,x"):
            browser.remember_page(junk, "junk")
        assert browser.recent_pages() == []

    def test_a_corrupt_file_costs_the_frame_nothing(self, tmp_path, monkeypatch):
        """This runs alongside a screenshot; it may never raise into it."""
        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        path = browser.recent_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        assert browser.recent_pages() == []
        browser.remember_page("https://x.pl/", "X")
        assert browser.recent_pages()[0]["host"] == "x.pl"

    def test_forgetting_a_site_drops_only_that_one(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        browser.remember_page("https://a.pl/", "A")
        browser.remember_page("https://b.pl/", "B")
        assert [r["host"] for r in browser.forget_page("a.pl")] == ["b.pl"]


class TestTheThingApprovedIsTheThingPressed:
    """#251. A name is a better handle than a number because it survives the
    re-render a number never did — but only if it is checked against the page
    as it is NOW. A framework that reuses a row's DOM node for a different row
    hands the same tag to different content, and pressing it would be the right
    element and the wrong flight."""

    def _drive(self, monkeypatch, live, target="Wybierz", mutating=False,
               action="click", expect=None):
        from aish import browse as browse_mod

        pressed = []
        snaps = []

        class FakePage:
            url = "https://lot.com/"

            def is_closed(self):
                return False

            @property
            def context(self):
                return type("C", (), {"pages": []})()

            async def wait_for_load_state(self, *a, **k):
                pass

        page = FakePage()
        owner = _owner_on(page)

        async def snapshot(_owner, _session, *, problem="", notice="", asked="",
                           match="", started_work=False, covered=None):
            snaps.append(problem or notice)
            return browse_mod.Snapshot(
                url=page.url, title="", text="", problem=problem, notice=notice
            )

        monkeypatch.setattr(
            browser, "_enumerate", lambda p, m="": _done((live, [], len(live), 0, 0, ""))
        )
        monkeypatch.setattr(browser, "_snapshot", snapshot)
        monkeypatch.setattr(browser, "_find", lambda p, n: _done((f"locator-{n}", True)))
        monkeypatch.setattr(browser, "_reachable_now", lambda t: _done(""))
        monkeypatch.setattr(browser, "_centre", lambda t: _done(None))
        monkeypatch.setattr(browser, "_dismiss_consent", lambda p: _done(None))
        monkeypatch.setattr(
            browser, "_adopt_new_tab", lambda o, k, p, b: _done(p)
        )

        async def press(_page, target, *, mutating, href, **_kw):
            pressed.append((target, mutating, href))
            return browse_mod.Pressed()

        monkeypatch.setattr(browser, "_press", press)
        monkeypatch.setattr(browser, "unavailable_reason", lambda: "")
        monkeypatch.setattr(browser, "_submit", run_job(owner))
        browser.browse_act(target, action, mutating=mutating, expect=expect)
        return pressed, snaps

    def test_a_live_control_that_now_goes_elsewhere_is_not_pressed(self, monkeypatch):
        """The reused-DOM-node case: the address still resolves, but the live
        control points somewhere the owner did not approve. `expect` (the
        identity recorded when shown) no longer matches → refused."""
        live = [{"n": 3, "kind": "link", "name": "Otwórz",
                 "href": "https://x/NOW", "detail": "https://x/NOW"}]
        expect = {"address": "Otwórz", "kind": "link", "to": "https://x/THEN"}
        pressed, snaps = self._drive(monkeypatch, live, target="Otwórz", expect=expect)
        assert pressed == []
        assert "not the control that was approved" in snaps[0]

    def test_a_live_control_matching_its_recorded_identity_is_pressed(self, monkeypatch):
        live = [{"n": 3, "kind": "link", "name": "Otwórz",
                 "href": "https://x/SAME?t=2", "detail": "https://x/SAME?t=2"}]
        # origin+path recorded; a query token differs but that is not a repoint.
        expect = {"address": "Otwórz", "kind": "link", "to": "https://x/SAME"}
        pressed, _ = self._drive(monkeypatch, live, target="Otwórz", expect=expect)
        assert pressed and pressed[0][0] == "locator-3"

    def test_the_name_is_pressed_where_it_is_now_not_where_it_was(self, monkeypatch):
        """The page re-rendered and 'Wybierz' moved from [3] to [9]. The old
        number would have pressed whatever took its place."""
        live = [{"n": 9, "kind": "button", "name": "Wybierz"}]
        pressed, _ = self._drive(monkeypatch, live)
        assert pressed == [("locator-9", False, "")]

    def test_a_control_that_now_needs_approval_is_not_pressed(self, monkeypatch):
        """Whatever the owner said yes to, it was not this. The gate classified
        a plain button; the page has since turned it into 'Zapłać'."""
        live = [{"n": 3, "kind": "button", "name": "Zapłać"}]
        pressed, snaps = self._drive(monkeypatch, live, target="Zapłać")
        assert pressed == []
        assert "not the control that was approved" in snaps[0]

    def test_a_stale_snapshot_that_lands_on_a_live_buy_button_is_not_pressed(
        self, monkeypatch
    ):
        """The interleaving that decided how #342 was built.

        The gate approved a benign control; between the card and the press the
        page turned it into a JavaScript "Kup teraz" that submits no form. Had
        the commit verbs simply LEFT `_MUTATING_WORDS` for the refusal list,
        the live control would classify as not-mutating, this fence would find
        nothing to disagree with, and a path that ends in a refusal today would
        end in a buy. They are in both lists, so it holds — and the assertion
        that matters is the second one: Chrome was never asked to click."""
        live = [{"n": 3, "kind": "button", "name": "Kup teraz"}]
        pressed, snaps = self._drive(monkeypatch, live, target="Kup teraz")
        assert pressed == []
        assert "not the control that was approved" in snaps[0]

    def test_a_password_field_is_never_typed_however_it_is_reached(self, monkeypatch):
        live = [{"n": 1, "kind": "password", "name": "Hasło"}]
        pressed, snaps = self._drive(monkeypatch, live, target="Hasło")
        assert pressed == []
        assert "not the control that was approved" in snaps[0]

    def test_a_name_that_no_longer_resolves_returns_the_page(self, monkeypatch):
        live = [{"n": 1, "kind": "button", "name": "Anuluj"}]
        pressed, snaps = self._drive(monkeypatch, live, target="Wybierz")
        assert pressed == []
        assert "no control on this page is called 'Wybierz'" in snaps[0]

    def test_reading_touches_nothing(self, monkeypatch):
        """`action="read"` is how the model gets the whole page back without
        navigating to it — a goto to the same URL resets an SPA's state, so
        "let me look properly" must not be a round trip through the address
        bar."""
        live = [{"n": 1, "kind": "button", "name": "Wybierz"}]
        pressed, snaps = self._drive(monkeypatch, live, action="read")
        assert pressed == []


def _done(value):
    """A coroutine already holding its answer — for patching an awaited helper."""

    async def ready():
        return value

    return ready()


class TestTheNeedleDoesNotMoveTheControlItPresses:
    """The Ananasowa mis-press, at the browser boundary (session-20260908).

    Every other `_enumerate` fake in this file IGNORES its `match` argument, so
    the one interaction that caused the bug — the needle reordering the page
    that the target is then resolved against — was structurally unreachable in
    the suite. This fake HONOURS it, exactly as `CONTROLS_JS` does: needle hits
    go first (`wanted.concat(rest)`) and the page is renumbered in that order.
    """

    def _page(self):
        # Reading order: the account switcher's five accounts. "Garaż" sits at
        # 17; several rows carry the digits "17" in their account numbers, so a
        # needle of "17" hoists them and shifts "Garaż" to a neighbour.
        base = [
            {"n": i, "kind": "button", "name": f"row-{i}", "row": [f"800017{i:02d}"]}
            for i in range(16)
        ]
        base.append({"n": 16, "kind": "link", "name": "Ananasowa",
                     "href": "https://eon.pl/set?ku=80001360847"})
        base.append({"n": 17, "kind": "link", "name": "Garaż Bluszczańska",
                     "href": "https://eon.pl/set?ku=80500120852"})
        return base

    def _drive(self, monkeypatch, address, needle):
        from aish import browse as browse_mod

        base = self._page()
        pressed = []
        captured = {}

        def enumerate_honouring_needle(page, m=""):
            fold = (m or "").lower()

            def hit(c):
                return bool(fold) and (
                    fold in c["name"].lower()
                    or fold in c.get("href", "").lower()
                    or fold in " ".join(c.get("row", [])).lower()
                )

            ordered = ([c for c in base if hit(c)] + [c for c in base if not hit(c)]
                       if fold else list(base))
            live = [dict(c, n=i) for i, c in enumerate(ordered)]
            # Keep the live numbering so `_find` can hand back the control that
            # now sits at the resolved n — the identity is what the test asserts.
            captured["live"] = live
            return _done((live, [], len(live), 0, 0, "", "", {}))

        class FakePage:
            url = "https://eon.pl/mojeon/Faktury-i-platnosci"

            def is_closed(self):
                return False

            @property
            def context(self):
                return type("C", (), {"pages": []})()

            async def wait_for_load_state(self, *a, **k):
                pass

        page = FakePage()
        owner = _owner_on(page)

        async def snapshot(_o, _s, *, problem="", notice="", asked="", match="",
                           started_work=False, covered=None):
            return browse_mod.Snapshot(url=page.url, title="", text="",
                                       problem=problem, notice=notice)

        monkeypatch.setattr(browser, "_enumerate", enumerate_honouring_needle)
        monkeypatch.setattr(browser, "_snapshot", snapshot)
        # `_find` hands back the live control that now sits at the resolved n,
        # so the press is asserted by IDENTITY (its href), not by a number — a
        # number is meaningless once the page reorders, which is the whole bug.
        monkeypatch.setattr(
            browser, "_find", lambda page, n: _done((captured["live"][n], True))
        )
        monkeypatch.setattr(browser, "_reachable_now", lambda t: _done(""))
        monkeypatch.setattr(browser, "_centre", lambda t: _done(None))
        monkeypatch.setattr(browser, "_dismiss_consent", lambda p: _done(None))
        monkeypatch.setattr(browser, "_adopt_new_tab", lambda o, k, p, b: _done(p))

        async def press(_page, target, **_kw):
            pressed.append(target["href"])
            return browse_mod.Pressed()

        monkeypatch.setattr(browser, "_press", press)
        monkeypatch.setattr(browser, "unavailable_reason", lambda: "")
        monkeypatch.setattr(browser, "_submit", run_job(owner))
        snap = browser.browse_act(address, "click", needle=needle)
        return pressed, snap

    def test_pressing_the_garage_link_by_name_lands_on_the_garage(self, monkeypatch):
        # web.py hands the resolved control's address + name as the needle.
        pressed, snap = self._drive(
            monkeypatch, address="Garaż Bluszczańska", needle="Garaż Bluszczańska"
        )
        assert pressed == ["https://eon.pl/set?ku=80500120852"], (
            "the named control is pressed, whatever number the render gives it"
        )
        # The trace records what was ACTUALLY pressed, off the live control.
        assert snap.pressed["label"] == "Garaż Bluszczańska"
        assert snap.pressed["kind"] == "link"

    def test_a_numeric_address_does_not_reorder_the_page(self, monkeypatch):
        # act_needle("17") == "": document order is preserved, so the 17th
        # control is still Garaż — the reorder that moved it never happens.
        pressed, snap = self._drive(monkeypatch, address="17", needle="")
        assert pressed == ["https://eon.pl/set?ku=80500120852"]
        assert snap.pressed["label"] == "Garaż Bluszczańska"


class TestFillingAFormAsOneAct:
    """#251. `fill` is the compound verb the batch exists for: on the form this
    was built for, a destination box is not a text field — typing opens a list
    that did not exist when the batch was composed, so the model cannot name
    the option it will need."""

    def _drive(self, monkeypatch, passes, steps, mutating=False, urls=None,
               press=None):
        from aish import browse as browse_mod

        did = []
        snaps = {}
        rounds = iter(passes)
        places = iter(urls or [])

        class FakePage:
            @property
            def url(self):
                return next(places, "https://lot.com/")

            def is_closed(self):
                return False

            @property
            def context(self):
                return type("C", (), {"pages": []})()

            async def wait_for_load_state(self, *a, **k):
                pass

        page = FakePage()
        owner = _owner_on(page)

        async def snapshot(_owner, _session, *, problem="", notice="", asked="",
                           match="", started_work=False, covered=None):
            snaps["problem"] = problem
            return browse_mod.Snapshot(
                url="https://lot.com/", title="", text="", problem=problem,
                covered=covered or browse_mod.Cover(),
            )

        async def enumerate_(_page, _match=""):
            return (next(rounds), [], 0, 0, 0, "")

        monkeypatch.setattr(browser, "_enumerate", enumerate_)
        monkeypatch.setattr(browser, "_snapshot", snapshot)
        monkeypatch.setattr(browser, "_find", lambda p, n: _done((f"el-{n}", True)))
        monkeypatch.setattr(browser, "_reachable_now", lambda t: _done(""))
        monkeypatch.setattr(browser, "_centre", lambda t: _done(None))
        monkeypatch.setattr(browser, "unavailable_reason", lambda: "")

        async def typed(_page, target, *, text, submit):
            did.append(("type", target, text))
            return browse_mod.Pressed()

        async def pressed(_page, target, *, mutating, href, **_kw):
            did.append(("press", target))
            return browse_mod.Pressed()

        monkeypatch.setattr(browser, "_type", typed)
        #  lets a test drive the ladder's own failure into the batch
        # (a covered control, #321) without a second harness for it.
        monkeypatch.setattr(browser, "_press", press or pressed)
        monkeypatch.setattr(browser, "_submit", run_job(owner))
        out = browser.browse_fill(steps, mutating=mutating)
        return out, did, snaps

    FIELD = {"n": 1, "kind": "field", "name": "Dokąd"}
    SUGGESTIONS = [
        {"n": 5, "kind": "button", "name": "Paryż (CDG)", "option": True},
        {"n": 6, "kind": "button", "name": "Paryż Orly (ORY)", "option": True},
    ]

    def test_typing_a_destination_presses_the_suggestion_it_opened(self, monkeypatch):
        held = dict(self.FIELD, detail="currently: Paryż (CDG)")
        out, did, _ = self._drive(
            monkeypatch,
            passes=[
                [self.FIELD],                       # the batch resolves its target
                [self.FIELD] + self.SUGGESTIONS,    # the list the page opened
                [held],                             # read back after the press
            ],
            steps=[{"target": "Dokąd", "do": "fill", "value": "CDG"}],
        )
        assert ("type", "el-1", "CDG") in did
        assert ("press", "el-5") in did          # the matching suggestion, not the other
        # What it HOLDS, read back — not the value that was asked for.
        assert out.ledger[0] == (
            "1. 'Dokąd' ← 'Paryż (CDG)' (picked 'Paryż (CDG)' from 2 suggestions)"
        )

    def test_a_suggestion_it_cannot_tell_apart_stops_the_batch(self, monkeypatch):
        """Deliberately not fuzzy, for the reason `match_option` is not: the
        thing being auto-picked here feeds a submit the owner approved."""
        out, did, _ = self._drive(
            monkeypatch,
            passes=[
                [self.FIELD, {"n": 9, "kind": "button", "name": "Szukaj", "submits": True}],
                [self.FIELD] + self.SUGGESTIONS,
            ],
            steps=[
                {"target": "Dokąd", "do": "fill", "value": "Paryż"},
                {"target": "Szukaj", "do": "click"},
            ],
            mutating=True,
        )
        assert not [d for d in did if d[0] == "press"]
        assert "matches 2 options" in out.ledger[-2]
        assert "approved press in them was NOT made" in out.ledger[-1]

    def test_a_plain_field_needs_no_suggestion(self, monkeypatch):
        held = dict(self.FIELD, detail="currently: Warszawa")
        out, did, _ = self._drive(
            monkeypatch,
            passes=[[self.FIELD], [held]],
            steps=[{"target": "Dokąd", "do": "fill", "value": "Warszawa"}],
        )
        assert out.ledger == ["1. 'Dokąd' ← 'Warszawa'"]

    def test_a_control_that_now_needs_approval_stops_the_batch(self, monkeypatch):
        """The live fence, per step: the page changed under a batch the owner
        approved for something else."""
        out, did, _ = self._drive(
            monkeypatch,
            passes=[[{"n": 2, "kind": "button", "name": "Zapłać"}]],
            steps=[{"target": "Zapłać", "do": "click"}],
        )
        assert not did
        assert "needs approval of its own" in out.ledger[0]

    def test_a_stopped_batch_that_set_a_date_says_the_picker_may_be_half_set(
        self, monkeypatch
    ):
        """Re-running a fill is one fill; re-running a DATE is not. A range
        picker takes the first press as the start and the second as the end, so
        a retry composed as though nothing had happened sets the wrong half of
        somebody's trip."""

        picked = []

        async def pick(page, control, value, before):
            picked.append(value)
            return f"{control.address!r} ← {value!r}"

        monkeypatch.setattr(browser, "_pick_date", pick)
        out, _did, _ = self._drive(
            monkeypatch,
            passes=[
                [{"n": 1, "kind": "field", "name": "Wylot"}],
                [{"n": 2, "kind": "button", "name": "Zapłać"}],
            ],
            steps=[
                {"target": "Wylot", "do": "date", "value": "2026-09-07"},
                {"target": "Powrót", "do": "date", "value": "2026-09-14"},
            ],
        )
        assert picked == ["2026-09-07"]
        assert "picker may be holding half a range" in "\n".join(out.ledger)

    def test_a_stopped_fill_carries_no_such_warning(self, monkeypatch):
        """Typing IS idempotent — `_type` overwrites — so the warning must not
        appear where it would only add doubt to a retry that is perfectly
        safe."""
        out, _did, _ = self._drive(
            monkeypatch,
            passes=[
                [self.FIELD],
                [dict(self.FIELD, detail="currently: Paryż")],
                [{"n": 9, "kind": "button", "name": "Zapłać"}],
            ],
            steps=[
                {"target": "Dokąd", "do": "fill", "value": "Paryż"},
                {"target": "Zapłać", "do": "click"},
            ],
        )
        assert "half a range" not in "\n".join(out.ledger)

    def test_a_control_something_covers_stops_the_batch_and_NAMES_it(
        self, monkeypatch
    ):
        """#321. A consent wall rendering mid-batch is a case this file already
        names, and it used to arrive here as a bare `Exception` with an empty
        message — "could not click it (Stuck: )". The batch now gets the same
        account of it a single action does, and the fact reaches the snapshot
        so it can reach the trace."""
        from aish import browse as browse_mod

        async def stuck(_page, _target, *, mutating, href, **_kw):
            raise browser.Stuck(browse_mod.Cover(by="clb clb-container"))

        out, _did, snaps = self._drive(
            monkeypatch,
            passes=[
                [{"n": 9, "kind": "button", "name": "Zapłać"}],
            ],
            steps=[{"target": "Zapłać", "do": "click"}],
            mutating=True,
            press=stuck,
        )
        assert "clb clb-container" in snaps["problem"]
        assert out.covered.record() == {"by": "clb clb-container", "dismissed": False}
        # And the unspent approval is still stated: nothing was pressed.
        assert "STOPPED" in "\n".join(out.ledger)

    def test_a_control_that_is_stuck_with_nothing_over_it_says_so(
        self, monkeypatch
    ):
        """The boundary. A press that reached the right element and achieved
        nothing leaves no interception to report, and the batch must not imply
        one."""
        from aish import browse as browse_mod

        async def stuck(_page, _target, *, mutating, href, **_kw):
            raise browser.Stuck()

        out, _did, snaps = self._drive(
            monkeypatch,
            passes=[[{"n": 9, "kind": "button", "name": "Zapłać"}]],
            steps=[{"target": "Zapłać", "do": "click"}],
            mutating=True,
            press=stuck,
        )
        assert "Nothing was found covering it" in snaps["problem"]
        assert out.covered.record() == {}
        assert isinstance(out.covered, browse_mod.Cover)

    def test_navigating_mid_batch_stops_it(self, monkeypatch):
        """The remaining steps were composed against a document that no longer
        exists."""
        out, did, _ = self._drive(
            monkeypatch,
            passes=[
                [self.FIELD, {"n": 9, "kind": "button", "name": "Dalej"}],
                [self.FIELD],
            ],
            steps=[
                {"target": "Dokąd", "do": "fill", "value": "x"},
                {"target": "Dalej", "do": "click"},
            ],
            urls=["https://lot.com/", "https://lot.com/wyniki"],
        )
        assert "the page navigated" in out.ledger[-2]
        assert "2–2 were not attempted" in out.ledger[-1]


class TestALedgerNeverStatesWhatItDidNotRead:
    """`_held` returning nothing meant two different things, and the ledger
    reported both as success: "the field holds X" and "aish typed X and the
    control says nothing back" are different claims, and only the first is
    evidence. A date "field" on a booking site is very often a button showing
    text — `detailOf` gives it no `currently:`, so the asked value was being
    echoed back as if verified, in aish's own voice, above the banner."""

    def test_a_readable_field_is_quoted_as_what_it_holds(self):
        from aish import browse as browse_mod

        controls = browse_mod.controls_from(
            [{"n": 1, "kind": "field", "name": "Dokąd", "detail": "currently: Paryż"}]
        )
        assert browser._readback(controls, controls[0], "CDG") == "'Dokąd' ← 'Paryż'"

    def test_an_unreadable_control_says_so_instead_of_echoing_the_ask(self):
        from aish import browse as browse_mod

        controls = browse_mod.controls_from(
            [{"n": 1, "kind": "button", "name": "Wylot"}]
        )
        said = browser._readback(controls, controls[0], "2026-09-07")
        assert "'2026-09-07'" in said
        assert "shows nothing readable back" in said

    def test_unreadable_and_empty_are_not_the_same_answer(self):
        from aish import browse as browse_mod

        readable = browse_mod.controls_from(
            [{"n": 1, "kind": "field", "name": "Dokąd"}]
        )
        unreadable = browse_mod.controls_from(
            [{"n": 1, "kind": "button", "name": "Dokąd"}]
        )
        assert browser._held(readable, "Dokąd") is None or browser._held(readable, "Dokąd") == ""
        assert browser._held(unreadable, "Dokąd") is None


class TestABatchIsNoMoreConfidentThanTheActItIsMadeOf:
    """`_press` escalates below a real click and `_took` reports whether the
    page took it. `browse_act` showed that note; a `fill` step DROPPED it and
    reported a flat "pressed 'X'".

    Measured on lot.com: the same disabled 'Potwierdź' came back as *"the click
    would not land, so aish dispatched the event straight to the control,
    though aish could not check whether the page took it"* through `browse_act`
    and as *"pressed 'Potwierdź'"* inside a batch. The model believed the
    batch, told the owner the dates were set, and the form still read *Wybierz
    datę*."""

    def _step(self, monkeypatch, note):
        from aish import browse as browse_mod

        control = browse_mod.controls_from(
            [{"n": 1, "kind": "button", "name": "Potwierdź"}]
        )[0]
        control.address = "Potwierdź"
        monkeypatch.setattr(browser, "_find", lambda page, n: _resolved((object(), True)))
        monkeypatch.setattr(browser, "_reachable_now", lambda t: _resolved(""))
        monkeypatch.setattr(browser, "_centre", lambda t: _resolved(None))
        monkeypatch.setattr(
            browser,
            "_press",
            lambda *a, **kw: _resolved(browse_mod.Pressed(note=note)),
        )
        return _run(browser._run_step(object(), control, "click", "", []))

    def test_the_caveat_travels_into_the_step_ledger(self, monkeypatch):
        said = self._step(
            monkeypatch,
            "the click would not land, so aish dispatched the event straight to "
            "the control, though aish could not check whether the page took it",
        )
        assert "pressed 'Potwierdź'" in said
        assert "could not check whether the page took it" in said

    def test_a_plain_click_still_reads_as_a_plain_click(self, monkeypatch):
        """A real click has no note, and nothing is added to say so."""
        assert self._step(monkeypatch, "") == "pressed 'Potwierdź'"


class TestAPageAnotherChatTookIsNotActedOn:
    """One page, several chats, and the epoch is what tells them apart (#272).

    aish-web runs every chat in one process and the browser holds ONE page, so
    a second chat's `browse(url)` navigates the page the first is mid-flow on.
    On 2026-08-22 a chat searching for flights to the Maldives spent 225
    seconds typing into another chat's IMDb ratings page, and a `choose` four
    calls later landed on that chat's search results."""

    def _page(self):
        class Page:
            url = "https://www.qatarairways.com/en-pl/homepage.html"

            def is_closed(self):
                return False

        return Page()

    def _blank(self, monkeypatch):
        """A page with no controls, so the act reaches its ordinary refusal."""
        async def snapshot(owner, session, match="", **kw):
            # A _Session, not a page (#272): every chat drives its own tab now,
            # and the page is what the session HOLDS.
            return browser.browse_mod.Snapshot(
                url=session.page.url, title="", text="", **kw
            )

        async def nothing(page, match=""):
            return [], [], 0, 0, 0, ""

        monkeypatch.setattr(browser, "_enumerate", nothing)
        monkeypatch.setattr(browser, "_snapshot", snapshot)

    def _owner(self, monkeypatch, *, epoch):
        owner = _owner_on(self._page(), epoch=epoch)
        monkeypatch.setattr(browser, "_submit", run_job(owner))
        return owner

    def test_an_act_on_a_page_someone_else_drove_is_refused(self, monkeypatch):
        """The chat carries the epoch of the page it was SHOWN. Another chat's
        navigation moves the live one past it, and that gap is the bug."""
        self._owner(monkeypatch, epoch=9)
        with pytest.raises(browser.BrowserUnavailable) as caught:
            browser.browse_act("To", "type", text="Maldives", expect_epoch=4)
        assert "another chat navigated this browser" in str(caught.value)
        assert "Nothing was pressed" in str(caught.value)

    def test_filling_a_form_is_fenced_the_same_way(self, monkeypatch):
        """A batch presses a control the owner approved. It must not carry that
        yes onto a page that arrived after the card was drawn."""
        self._owner(monkeypatch, epoch=9)
        with pytest.raises(browser.BrowserUnavailable, match="another chat"):
            browser.browse_fill([{"target": "To", "value": "MLE"}], expect_epoch=4)

    def test_the_refusal_never_carries_the_other_chat_s_page(self, monkeypatch):
        """Every other ending in browse_act is a snapshot, because a bare error
        leaves the model holding no page. This one is deliberately not: the
        page on the far side of the fence belongs to another chat and may be
        any account the owner is signed into."""
        self._owner(monkeypatch, epoch=9)
        with pytest.raises(browser.BrowserUnavailable) as caught:
            browser.browse_act("To", "type", text="Maldives", expect_epoch=4)
        said = str(caught.value)
        assert "imdb" not in said.lower()
        assert "qatarairways" not in said.lower()

    def test_the_fence_is_checked_before_the_page_is_read(self, monkeypatch):
        """Inside the owner loop, before enumeration. The gate ran on another
        thread; the page can move between the card and the press."""
        owner = self._owner(monkeypatch, epoch=9)
        looked = []

        async def watched(page, match=""):
            looked.append(page)
            return [], [], 0, 0, 0, ""

        monkeypatch.setattr(browser, "_enumerate", watched)
        with pytest.raises(browser.BrowserUnavailable):
            browser.browse_act("To", "click", expect_epoch=4)
        assert looked == [], "the page was enumerated before the fence ran"
        assert owner.browse_pages[""].epoch == 9, (
            "a refused act must not count as a document"
        )

    def test_a_chat_still_on_its_own_page_acts_normally(self, monkeypatch):
        """The fence must not cost the ordinary case anything — one chat
        browsing alone is every session that has ever worked."""
        self._owner(monkeypatch, epoch=4)
        self._blank(monkeypatch)
        snap = browser.browse_act("Nieznany", "click", expect_epoch=4)
        assert "no controls listed" in snap.problem

    def test_a_caller_that_names_no_epoch_is_not_fenced(self, monkeypatch):
        """The CLI and the verify script drive the browser with no chat behind
        them. They get the old single-view behaviour rather than a refusal."""
        self._owner(monkeypatch, epoch=9)
        self._blank(monkeypatch)
        snap = browser.browse_act("Nieznany", "click")
        assert "no controls listed" in snap.problem


class TestAChatGetsItsOwnTab:
    """Slice 2 of #272: the page stops being shared at all.

    Slice 1 stopped a chat ACTING on another chat's page. It could not stop the
    page being taken — `browse(url)` still navigated the one document, so the
    loser was told to reopen and the two chats took turns. Now each chat opens
    its own tab and neither notices the other."""

    def _pages(self, monkeypatch):
        opened = []

        class Page:
            def __init__(self):
                self.url = ""
                self.closed = False
                opened.append(self)

            def is_closed(self):
                return self.closed

            async def close(self):
                self.closed = True

        class Context:
            async def new_page(self):
                return Page()

        owner = browser._Owner()
        monkeypatch.setattr(
            type(owner), "context", lambda self, **kw: _resolved(Context())
        )
        return owner, opened

    def test_two_chats_get_two_pages(self, monkeypatch):
        owner, opened = self._pages(monkeypatch)
        a = _run(browser._session(owner, "chat-a", opening=True))
        b = _run(browser._session(owner, "chat-b", opening=True))
        assert a.page is not b.page
        assert len(opened) == 2
        assert set(owner.browse_pages) == {"chat-a", "chat-b"}

    def test_a_chat_keeps_its_own_page_between_calls(self, monkeypatch):
        owner, opened = self._pages(monkeypatch)
        first = _run(browser._session(owner, "chat-a", opening=True))
        again = _run(browser._session(owner, "chat-a", opening=False))
        assert again is first
        assert len(opened) == 1

    def test_each_chat_counts_its_own_documents(self, monkeypatch):
        """The epoch is per session now. Shared, every other chat's act would
        look to this one like the page had changed under it — the slice 1
        fence would fire constantly and correctly-refuse nothing."""
        owner, _ = self._pages(monkeypatch)
        a = _run(browser._session(owner, "chat-a", opening=True))
        b = _run(browser._session(owner, "chat-b", opening=True))
        a.epoch += 5
        assert b.epoch == 0

    def test_a_keyless_caller_shares_one_tab(self, monkeypatch):
        """The CLI and verify_browse.py have no chat. They get the single
        session this used to be for everybody, not a tab per call."""
        owner, opened = self._pages(monkeypatch)
        _run(browser._session(owner, "", opening=True))
        _run(browser._session(owner, "", opening=False))
        assert len(opened) == 1

    def test_a_dead_page_is_reopened_for_the_same_chat(self, monkeypatch):
        owner, opened = self._pages(monkeypatch)
        first = _run(browser._session(owner, "chat-a", opening=True))
        first.page.closed = True
        again = _run(browser._session(owner, "chat-a", opening=True))
        assert again is not first
        assert len(opened) == 2

    def test_a_dead_page_is_not_silently_reopened_for_an_act(self, monkeypatch):
        """An index from the old document means nothing on a fresh one."""
        owner, _ = self._pages(monkeypatch)
        session = _run(browser._session(owner, "chat-a", opening=True))
        session.page.closed = True
        with pytest.raises(browser.BrowserUnavailable, match="nothing is open"):
            _run(browser._session(owner, "chat-a", opening=False))

    def test_the_tab_count_is_bounded(self, monkeypatch):
        """A tab per chat is the point; a tab per chat the owner ever opened is
        not. This box runs a HA VM and Colima under a 16 GB roof."""
        owner, opened = self._pages(monkeypatch)
        for i in range(browser.MAX_BROWSE_PAGES + 3):
            _run(browser._session(owner, f"chat-{i}", opening=True))
        assert len(owner.browse_pages) == browser.MAX_BROWSE_PAGES
        assert sum(p.closed for p in opened) == 3

    def test_the_least_recently_used_chat_is_the_one_evicted(self, monkeypatch):
        owner, _ = self._pages(monkeypatch)
        for i in range(browser.MAX_BROWSE_PAGES):
            _run(browser._session(owner, f"chat-{i}", opening=True))
        owner.browse_pages["chat-0"].touched = time.monotonic() - 1
        for session in owner.browse_pages.values():
            session.touched = max(session.touched, time.monotonic())
        owner.browse_pages["chat-0"].touched = time.monotonic() - 60
        _run(browser._session(owner, "newcomer", opening=True))
        assert "chat-0" not in owner.browse_pages
        assert "newcomer" in owner.browse_pages

    def test_an_evicted_chat_is_told_to_reopen(self, monkeypatch):
        owner, _ = self._pages(monkeypatch)
        _run(browser._session(owner, "loser", opening=True))
        owner.browse_pages["loser"].touched = time.monotonic() - 60
        for i in range(browser.MAX_BROWSE_PAGES):
            _run(browser._session(owner, f"chat-{i}", opening=True))
        with pytest.raises(browser.BrowserUnavailable, match="nothing is open"):
            _run(browser._session(owner, "loser", opening=False))

    def test_closing_one_chat_leaves_the_others_alone(self, monkeypatch):
        owner, _ = self._pages(monkeypatch)
        a = _run(browser._session(owner, "chat-a", opening=True))
        b = _run(browser._session(owner, "chat-b", opening=True))
        _run(browser._drop(owner, "chat-a"))
        assert a.page.closed is True
        assert b.page.closed is False
        assert set(owner.browse_pages) == {"chat-b"}

    def test_a_download_goes_to_the_chat_whose_page_took_it(self, monkeypatch):
        """One listener on the CONTEXT, several chats. A snapshot used to drain
        everything that was not a read's page, which with two tabs open would
        have handed one chat's invoice to whichever snapshotted next."""
        owner, _ = self._pages(monkeypatch)
        a = _run(browser._session(owner, "chat-a", opening=True))
        b = _run(browser._session(owner, "chat-b", opening=True))
        owner.downloads = [(a.page, "faktura-a"), (b.page, "faktura-b")]
        assert owner.take_downloads(browse_page=a.page) == ["faktura-a"]
        assert owner.take_downloads(browse_page=b.page) == ["faktura-b"]

    def test_an_ephemeral_popup_still_counts_for_the_chat_that_opened_it(
        self, monkeypatch
    ):
        """The target=_blank download tab Chrome closes the instant the
        transfer starts belongs to no chat and no read (#246). It must still
        arrive — just not in a stranger's chat."""
        owner, _ = self._pages(monkeypatch)
        a = _run(browser._session(owner, "chat-a", opening=True))
        popup = object()
        owner.downloads = [(popup, "faktura")]
        assert owner.take_downloads(browse_page=a.page) == ["faktura"]

    def test_the_browser_is_held_while_any_chat_is_mid_flow(self, monkeypatch):
        owner, _ = self._pages(monkeypatch)
        _run(browser._session(owner, "reading", opening=True))
        _run(browser._session(owner, "idle", opening=True))
        owner.browse_pages["idle"].touched = (
            time.monotonic() - browser.BROWSE_MAX_IDLE - 1
        )
        assert owner.held() is True, "one live chat holds the browser"
        owner.browse_pages["reading"].touched = (
            time.monotonic() - browser.BROWSE_MAX_IDLE - 1
        )
        assert owner.held() is False, "every chat idle collects it"


class TestAReadsTabIsNotAdopted:
    """#291. A `read` opens its own page on the SAME context and closes it in
    its `finally`. `_adopt_new_tab` excluded nothing, so a read landing inside
    a press window moved the chat onto the reader's tab — and the read then
    closed it, leaving the chat pointing at a page that no longer exists and
    answering NOTHING_OPEN on its next act.

    The interleaving is the test: the tab appears BETWEEN the press and the
    adopt, which is the only window in which it is indistinguishable from a
    tab the press itself opened."""

    class Context:
        def __init__(self):
            self.pages = []

    class FakePage:
        def __init__(self, context, url="https://eon.pl/mojeon"):
            self.url = url
            self.closed = False
            self._context = context
            context.pages.append(self)

        def is_closed(self):
            return self.closed

        @property
        def context(self):
            return self._context

        async def wait_for_load_state(self, *a, **k):
            pass

        async def close(self):
            self.closed = True

    def _drive(self, monkeypatch, during):
        """One click, with `during` running between the press and the adopt."""
        from aish import browse as browse_mod

        context = self.Context()
        page = self.FakePage(context)
        owner = _owner_on(page)

        async def snapshot(_owner, session, *, problem="", notice="", asked="",
                           match="", started_work=False, covered=None):
            return browse_mod.Snapshot(
                url=session.page.url, title="", text="", problem=problem
            )

        async def press(_page, _target, *, mutating, href, **_kw):
            during(owner, context)
            return browse_mod.Pressed()

        live = [{"n": 1, "kind": "button", "name": "Pobierz e-fakturę"}]
        monkeypatch.setattr(
            browser, "_enumerate", lambda p, m="": _done((live, [], 1, 0, 0, ""))
        )
        monkeypatch.setattr(browser, "_snapshot", snapshot)
        monkeypatch.setattr(browser, "_find", lambda p, n: _done((f"locator-{n}", True)))
        monkeypatch.setattr(browser, "_reachable_now", lambda t: _done(""))
        monkeypatch.setattr(browser, "_centre", lambda t: _done(None))
        monkeypatch.setattr(browser, "_dismiss_consent", lambda p: _done(None))
        monkeypatch.setattr(browser, "_press", press)
        monkeypatch.setattr(browser, "unavailable_reason", lambda: "")
        monkeypatch.setattr(browser, "_submit", run_job(owner))
        browser.browse_act("Pobierz e-fakturę", "click")
        return owner, page, context

    def test_the_chat_keeps_its_page_when_a_read_opens_one_mid_press(
        self, monkeypatch
    ):
        reads = []

        def a_read_starts(owner, context):
            read_page = self.FakePage(context, url="https://imdb.com/ratings")
            owner.read_pages.add(read_page)
            reads.append(read_page)

        owner, page, _ = self._drive(monkeypatch, a_read_starts)
        assert owner.browse_pages[""].page is page

        # …and the read ends the way every read ends: it closes its page.
        owner.read_pages.discard(reads[0])
        _run(reads[0].close())
        session = _run(browser._session(owner, "", opening=False))
        assert session.page is page, "the chat was left on the page a read closed"

    def test_a_tab_the_press_itself_opened_is_still_adopted(self, monkeypatch):
        """The behaviour the adopt exists for (#246): the e-invoice opens
        beside the page, and reporting the page it was already on reads as
        "nothing happened"."""
        opened = []

        def a_popup_opens(owner, context):
            opened.append(self.FakePage(context, url="https://eon.pl/faktura.pdf"))

        owner, page, _ = self._drive(monkeypatch, a_popup_opens)
        assert owner.browse_pages[""].page is opened[0]

    def test_another_chats_new_tab_is_not_adopted_either(self, monkeypatch):
        """Same exclusion, the other half of it: a chat that opened its own tab
        inside this press window owns that tab (#272)."""
        def another_chat_opens(owner, context):
            other = self.FakePage(context, url="https://qatarairways.com/")
            owner.browse_pages["chat-b"] = browser._Session(other)

        owner, page, _ = self._drive(monkeypatch, another_chat_opens)
        assert owner.browse_pages[""].page is page


class TestOneDefinitionOfAFinishedPage:
    """#251. The owner's screen and the model's read ask the same question —
    "has this page finished?" — and used to answer it separately: a watcher
    polling an activity probe on one side, a one-shot MutationObserver inside
    `_settle` on the other. Two definitions in one file, and only one of them
    could be right."""

    def test_both_channels_decide_with_the_same_rule(self):
        """`watch_step`'s letting-go branch IS `page_is_done`, so the view
        cannot call a page finished while a read is still waiting on it."""
        for quiet, ready in ((10_000, True), (100, True), (10_000, False)):
            verdict = browser.watch_step(
                moved=False, quiet_ms=quiet, ready=ready, elapsed_ms=1_000,
                since_capture_ms=5_000, captured=0,
            )
            done = browser.page_is_done(quiet_ms=quiet, ready=ready)
            assert (verdict == "stop") is done, (quiet, ready)

    def test_a_document_still_parsing_is_not_a_finished_page(self):
        """`ready` is load-bearing, not decoration: however still it looks."""
        assert not browser.page_is_done(quiet_ms=60_000, ready=False)

    def test_the_bar_is_the_parameter_and_the_rule_is_not(self):
        """What differs between the two channels is how long stillness must
        last before it is believed — the view can afford seconds because
        waiting costs it only polls; a read of a page that finished long ago
        cannot pay that on every read of the day."""
        assert browser.page_is_done(quiet_ms=400, ready=True, still_for=350)
        assert not browser.page_is_done(quiet_ms=400, ready=True, still_for=5_000)

    def test_a_read_after_an_action_waits_for_a_finished_page(self):
        """A press is exactly the moment a page is most likely to be BUSY
        rather than finished — this is the read that lands on the results page
        a search is still fetching."""
        source = pathlib.Path(browser.__file__).read_text()
        for site in (
            'notice=pressed.note,\n            started_work=True,',
            'snapshot = await _snapshot(owner, session, match=topic, started_work=True)',
            'return await shot(owner, session, started_work=True)',
        ):
            assert site in source, site


class TestLookingOnceIsWhatASpinnerDefeats:
    """Quiescence stands in for "finished", and a spinner is precisely where
    those part company: the page states it is unfinished while its DOM sits
    perfectly still and the animation runs in CSS."""

    def _page(self, states):
        rounds = iter(states)

        class FakePage:
            waited = 0

            async def wait_for_load_state(self, *a, **k):
                pass

            async def evaluate(self, *a, **k):
                state = next(rounds, None)
                if state is None:
                    raise RuntimeError("no more")
                return state

            async def wait_for_timeout(self, ms):
                FakePage.waited += ms

        return FakePage()

    def test_it_keeps_asking_while_the_page_is_still_arriving(self):
        """Every arrival resets the bar, so a page that loads in stages is
        followed rather than snapshotted mid-way."""
        page = self._page([
            {"gen": 1, "quiet": 100, "ready": True},
            {"gen": 2, "quiet": 100, "ready": True},
            {"gen": 3, "quiet": 400, "ready": True},
        ])
        asyncio.new_event_loop().run_until_complete(
            browser._settle(page, still_for=350, timeout_ms=5_000)
        )
        assert type(page).waited >= browser.WATCH_POLL_MS * 2

    def test_a_page_that_will_not_answer_is_not_waited_on_forever(self):
        """"Cannot tell" is the page with no scripting — server-rendered,
        already whole, and never about to spin. The VIEW reads silence as
        "capture anyway"; a read has the opposite fallback."""
        class Silent:
            waited = 0

            async def wait_for_load_state(self, *a, **k):
                pass

            async def evaluate(self, *a, **k):
                raise RuntimeError("no scripting")

            async def wait_for_timeout(self, ms):
                Silent.waited += ms

        page = Silent()
        asyncio.new_event_loop().run_until_complete(
            browser._settle(page, timeout_ms=60_000)
        )
        assert Silent.waited <= browser.WATCH_POLL_MS * browser.SETTLE_UNKNOWN_TRIES




class TestWhatCountsAsEvidenceOfASession:
    """The hint's writer, and the mistake it nearly repeated.

    Recording every browser render as a sign-in treats the ABSENCE of a login
    form as evidence of having gone through one. Most of the web has no login
    form: allegro.pl rendered for a bot wall has none, and half of booking.com
    is readable signed-out. That is the same error as the list it replaced —
    a claim stored as though it had been established — one layer down."""

    def _fetch_sees_a_wall(self, monkeypatch):
        monkeypatch.setattr(
            web_module, "_fetch",
            lambda url: (
                "<html><body><h1>Zaloguj sie</h1>"
                + "<p>Wpisz haslo aby kontynuowac.</p>" * 40
                + '<form><input type="password"></form></body></html>',
                "text/html",
                url,
            ),
        )

    def _renders(self, monkeypatch, text, *, signin=False):
        monkeypatch.setattr(
            browser, "read",
            lambda url, **kw: browser.Page(
                text=page_sized(text), title="", images=[], url=url, status=200,
                signin=signin,
            ),
        )

    def test_a_wall_anonymously_and_content_as_him_IS_evidence(
        self, state, monkeypatch
    ):
        """The only positive signal: the same address met a password box as a
        stranger and did not as him, so the one thing that changed is the
        session."""
        self._fetch_sees_a_wall(monkeypatch)
        self._renders(monkeypatch, "your invoices")
        assert "your invoices" in web_module.read_url("https://eon.pl/faktury")
        assert browser.seen_signed_in() == {"eon.pl"}

    def test_a_page_with_no_login_form_is_not_evidence(self, state, monkeypatch):
        """The bug this class exists for. A bot wall escalates to the browser
        and renders fine; that says nothing about a session."""
        browser.BROWSER_HOSTS.add("allegro.pl")
        self._renders(monkeypatch, "37,80 zl")
        assert "37,80 zl" in web_module.read_url("https://allegro.pl/oferta/1")
        assert browser.seen_signed_in() == set()

    def test_a_rendered_page_still_asking_for_a_password_demotes(
        self, state, monkeypatch
    ):
        """The negative signal IS sound, and it is the demotion that keeps the
        hint from rotting: asking for a password as him is proof of no
        session."""
        browser.note_signed_in("https://eon.pl/")
        browser.BROWSER_HOSTS.add("eon.pl")
        self._renders(monkeypatch, "sign in to continue", signin=True)
        web_module.read_url("https://eon.pl/faktury")
        assert browser.seen_signed_in() == set()


class TestTheEvidenceFrame:
    """#289 slice 1. aish drives real pages the owner cannot see, so when it
    reports what a page said there has been no way to check. A frame is a
    picture of the page AT THE MOMENT THE MODEL WAS SHOWN IT — not a claim
    about what the model saw, which is text and a control list.

    It is a RECORD and therefore detection, never protection: nothing anywhere
    is permitted, widened or checked less carefully because a frame exists.
    """

    JPEG = b"\xff\xd8\xff\xe0" + b"pretend jpeg bytes" * 8

    def _page(self, *, shots=None, url="https://eon.pl/mojeon"):
        taken = []

        class FakePage:
            def __init__(self):
                self.url = url

            async def screenshot(self, **kw):
                taken.append(kw)
                if shots is not None:
                    return shots()
                return TestTheEvidenceFrame.JPEG

        return FakePage(), taken

    def test_a_frame_is_stored_in_its_own_store_and_pointed_at(self, state):
        page, taken = self._page()
        path, why = _run(browser._evidence_frame(browser._Owner(), page))
        assert why == ""
        assert pathlib.Path(path).read_bytes() == self.JPEG
        # Its own store (#318) — not the media store it shared until then, and
        # not the evidence store (whose address is the sha256 of UTF-8 text and
        # which reads back with read_text). Bulk bytes never enter the log; the
        # record points at them.
        assert pathlib.Path(path).parent == browser.frames_dir()
        assert pathlib.Path(path).parent.name == "frames"
        assert taken[0]["type"] == "jpeg"

    def test_the_same_page_twice_is_one_file(self, state):
        """Content-addressed, so a retry costs nothing and a flow that reads
        the same page twice does not fill the store with duplicates."""
        page, _ = self._page()
        first, _ = _run(browser._evidence_frame(browser._Owner(), page))
        second, _ = _run(browser._evidence_frame(browser._Owner(), page))
        assert first == second
        assert len(list(browser.frames_dir().iterdir())) == 1

    def test_a_login_page_IS_pictured_now(self, state):
        """#320 reversed this. A password box used to refuse the capture, on
        the argument that a screenshot of a login form is the artifact that
        must not exist — but aish never types a password on the browse path,
        so the refused frame was an EMPTY form. Nothing was protected, and a
        sign-in that did not work is exactly when he needs to see the screen."""
        page, taken = self._page(url="https://eon.pl/mojeon/Logowanie")
        path, why = _run(browser._evidence_frame(browser._Owner(), page))
        assert why == ""
        assert pathlib.Path(path).read_bytes() == self.JPEG
        assert taken and taken[0]["type"] == "jpeg"

    def test_a_page_that_would_not_say_no_longer_decides_anything(self, state):
        """The could-not-tell refusal existed only to resolve the password-box
        question safely. With that question gone it had no job, and a branch
        that looks load-bearing and is not is worse than no branch: the capture
        does not ask the page what it is at all."""
        asked = []

        class Silent:
            url = "https://eon.pl/mojeon"

            async def query_selector(self, sel):
                asked.append(sel)
                raise RuntimeError("Execution context was destroyed")

            async def screenshot(self, **_kw):
                return TestTheEvidenceFrame.JPEG

        path, why = _run(browser._evidence_frame(browser._Owner(), Silent()))
        assert why == "" and pathlib.Path(path).read_bytes() == self.JPEG
        assert asked == []

    def test_the_retired_words_still_READ(self, state):
        """Two reasons stopped being written and stayed in the vocabulary:
        they are in logs already on disk, and a reader that cannot render a
        word an older writer emitted turns a recorded fact into a blank."""
        from aish import browse as browse_mod

        assert browse_mod.NO_FRAME_PASSWORD in browse_mod.NO_FRAME_REASONS
        assert browse_mod.NO_FRAME_UNKNOWN in browse_mod.NO_FRAME_REASONS
        assert browse_mod.NO_FRAME_UNKNOWN != browse_mod.NO_FRAME_FAILED
        assert browse_mod.NO_FRAME_WRITTEN == {
            browse_mod.NO_FRAME_HANDS, browse_mod.NO_FRAME_FAILED
        }

    def test_no_frame_while_the_owner_has_his_hands_on_the_browser(self, state):
        owner = browser._Owner()
        owner.view = object()
        page, taken = self._page()
        path, why = _run(browser._evidence_frame(owner, page))
        assert (path, why) == ("", browser.browse_mod.NO_FRAME_HANDS)
        assert taken == []

    def test_a_failed_capture_costs_the_snapshot_nothing(self, state):
        """The frame is an extra, never a dependency: a screenshot that times
        out or throws must still leave the model holding its page."""

        def boom():
            raise RuntimeError("Timeout 5000ms exceeded")

        page, _ = self._page(shots=boom)
        assert _run(browser._evidence_frame(browser._Owner(), page)) == (
            "",
            browser.browse_mod.NO_FRAME_FAILED,
        )

    def test_bytes_that_are_not_an_image_are_reported_not_raised(self, state):
        """`media.store` refuses anything that is not a displayable image, and
        that refusal must land as "no picture", not in the model's face."""
        page, _ = self._page(shots=lambda: b"<html>not a jpeg</html>")
        _, why = _run(browser._evidence_frame(browser._Owner(), page))
        assert why == browser.browse_mod.NO_FRAME_FAILED

    def test_every_reason_is_one_the_record_vocabulary_knows(self, state):
        """The reason is written into a trace record and read back by two
        renderers, so it is a closed vocabulary rather than a sentence."""
        from aish import browse as browse_mod

        assert browse_mod.NO_FRAME_REASONS == {
            browse_mod.NO_FRAME_PASSWORD,
            browse_mod.NO_FRAME_UNKNOWN,
            browse_mod.NO_FRAME_HANDS,
            browse_mod.NO_FRAME_FAILED,
        }

    def test_a_page_that_will_not_answer_is_unknown_and_not_False(self, state):
        """The seam the whole fix rests on. `query_selector` raises on a page
        navigating or closing under it, and one boolean cannot carry two
        opposite defaults."""

        class Wobbling:
            url = "https://eon.pl/mojeon"

            async def query_selector(self, _sel):
                raise RuntimeError("Execution context was destroyed")

        assert _run(browser._password_field_state(Wobbling())) is None
        # …and what the MODEL is told is unchanged: not a wall.
        assert _run(browser._has_password_field(Wobbling())) is False

    def _snapshot_of(self, monkeypatch, *, screenshot, password=False,
                     query_selector=None):
        from aish import browse as browse_mod

        class FakePage:
            url = "https://eon.pl/mojeon"

            async def title(self):
                return "Moje eON"

            async def screenshot(self, **kw):
                return screenshot()

            async def query_selector(self, sel):
                if query_selector is not None:
                    return query_selector(sel)
                return object() if password else None

        page = FakePage()
        owner = _owner_on(page)
        monkeypatch.setattr(
            browser, "_settled_text", lambda p, **kw: _resolved(("the page", browser.Settled()))
        )
        monkeypatch.setattr(
            browser, "_without_option_floods", lambda p, t: _resolved(t)
        )
        monkeypatch.setattr(
            browser, "_enumerate", lambda p, m="": _resolved(([], [], 0, 0, 0, "", "", {}))
        )
        monkeypatch.setattr(
            browser, "_save_downloads", lambda o, **kw: _resolved([])
        )
        # The real password check runs against the fake page, deliberately: the
        # defect this class exists to pin is in how its answer is resolved.
        snapshot = _run(browser._snapshot(owner, owner.browse_pages[""]))
        assert isinstance(snapshot, browse_mod.Snapshot)
        return snapshot

    def test_the_snapshot_carries_the_frame_it_captured(self, state, monkeypatch):
        snapshot = self._snapshot_of(monkeypatch, screenshot=lambda: self.JPEG)
        assert snapshot.frame_skipped == ""
        assert pathlib.Path(snapshot.frame).read_bytes() == self.JPEG

    def test_a_wall_is_reported_AND_photographed(self, state, monkeypatch):
        """#320, end to end through the real password check: the model is still
        told the page is a wall, and the picture is now taken. Those two facts
        used to be one observation with opposite resolutions; the capture no
        longer has an opinion about what the page is."""
        snapshot = self._snapshot_of(
            monkeypatch, screenshot=lambda: self.JPEG, password=True
        )
        assert snapshot.signin is True
        assert snapshot.frame_skipped == ""
        assert pathlib.Path(snapshot.frame).read_bytes() == self.JPEG

    def test_a_page_that_would_not_say_is_still_not_a_wall_and_is_pictured(
        self, state, monkeypatch
    ):
        """A page that will not answer the password query is not called a wall
        — that resolution is unchanged and is a claim about his account. What
        changed is that it no longer costs the picture."""

        def raises(_sel):
            raise RuntimeError("Execution context was destroyed")

        snapshot = self._snapshot_of(
            monkeypatch, screenshot=lambda: self.JPEG, query_selector=raises
        )
        assert snapshot.signin is False   # what the model is told: unchanged
        assert snapshot.frame_skipped == ""
        assert pathlib.Path(snapshot.frame).read_bytes() == self.JPEG

    def test_a_failed_capture_still_yields_the_page(self, state, monkeypatch):
        def boom():
            raise RuntimeError("nope")

        snapshot = self._snapshot_of(monkeypatch, screenshot=boom)
        assert snapshot.text == "the page"
        assert snapshot.url == "https://eon.pl/mojeon"
        assert snapshot.frame_skipped == browser.browse_mod.NO_FRAME_FAILED

    def test_frames_land_outside_every_directory_the_model_may_read(
        self, tmp_path, monkeypatch
    ):
        """This assertion was the opposite of itself until #318.

        It read: a frame is only evidence if it can be SEEN, and what makes it
        displayable is that it lands inside `Agent.workspace_roots` — so
        `frames_dir()` IS `agent.media_dir`. The second half of that is what
        made a picture of a driven page nameable to `show_image`, which since
        #215 attaches the bytes to the conversation: a hostile page's pixels in
        the model's own context, bannerless, unattributed and untainted.

        So the store moved out, and being displayable is now the job of
        `/frame` — an endpoint authorised for exactly these bytes — rather than
        of a boundary that also governs what the model may read. The agreement
        this test still pins is the one that made the old arrangement work at
        all: `frames_dir()` resolves AISH_STATE_DIR itself, several layers
        below any agent, and aish-web exports it from the value it hands the
        Agent (#290), so `Agent._is_evidence_frame` can ask this function and
        get the directory the capture really wrote to."""
        from aish.agent import Agent

        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        agent = Agent(
            model="fake",
            approve=lambda *a, **k: True,
            client_chat=lambda **kw: {},
            state_dir=tmp_path,
        )
        assert browser.frames_dir() != agent.media_dir
        roots = [pathlib.Path(r) for r in agent.workspace_roots()]
        assert browser.frames_dir() not in roots
        # …while the store show_image writes to stays inside it: a picture the
        # model ASKED for is what that boundary's justification covers.
        assert agent.media_dir in roots
        frame = browser.frames_dir() / "abc123-browse-eon-pl.jpg"
        assert agent._is_evidence_frame(str(frame))


class TestThePagesConsoleIsCapturedPerAction:
    """The half of the console capture that needs a page.

    `browse.ConsoleLog` holds the caps and the vocabulary with no browser
    anywhere near it; what is pinned here is the wiring — that the page is
    actually subscribed to, that both Playwright events are, and that what a
    press provoked lands on the snapshot that press produced."""

    class FakePage:
        """A page that dispatches its own events, as Chrome would."""

        url = "https://eon.pl/mojeon/Logowanie"

        def __init__(self) -> None:
            self.handlers: dict = {}

        def on(self, event, fn):
            self.handlers.setdefault(event, []).append(fn)

        def emit(self, event, payload):
            for fn in self.handlers.get(event, []):
                fn(payload)

        def is_closed(self):
            return False

        async def title(self):
            return "Zaloguj"

        async def screenshot(self, **_kw):
            return b"\xff\xd8\xff\xe0" + b"frame" * 8

        async def query_selector(self, _sel):
            return None

    class Message:
        def __init__(self, type_, text):
            self.type = type_
            self.text = text

    def _quiet(self, monkeypatch):
        monkeypatch.setattr(
            browser, "_settled_text", lambda p, **kw: _resolved(("the page", browser.Settled()))
        )
        monkeypatch.setattr(
            browser, "_without_option_floods", lambda p, t: _resolved(t)
        )
        monkeypatch.setattr(
            browser, "_enumerate", lambda p, m="": _resolved(([], [], 0, 0, 0, "", "", {}))
        )
        monkeypatch.setattr(
            browser, "_save_downloads", lambda o, **kw: _resolved([])
        )

    def test_both_events_are_subscribed_to(self):
        """Two events because they are two things, and the second is the one
        that matters most: a handler that THREW wrote nothing to `console` at
        all, and that is exactly the eon.pl case."""
        page = self.FakePage()
        browser._Session(page)
        assert {"console", "pageerror"} <= set(page.handlers)
        # The traffic listeners arrived with #348 and are a different fact —
        # asserted here rather than by widening this set to an equality nobody
        # would notice going stale.
        assert {"request", "requestfinished", "requestfailed"} <= set(page.handlers)

    def test_listening_injects_NOTHING_into_the_page(self):
        """Watch mode is careful about this for the opposite reason — its own
        probe installs observers INTO the document — so it is worth pinning
        that listening does not. `page.on` is a protocol subscription: no
        script, no init script, no evaluate. The page cannot tell."""
        touched: list = []

        class Watchful(self.FakePage):
            def __getattr__(self, name):
                touched.append(name)
                raise AssertionError(f"listening reached for {name}")

        browser._watch_console(Watchful(), browser.browse_mod.ConsoleLog())
        assert touched == []

    def test_a_property_that_is_a_METHOD_is_still_read(self):
        """`type` and `text` are properties in Playwright's Python API and
        methods in its JavaScript one. A bound method stringifies to something
        no level matches, so getting this wrong would drop every message with
        nothing anywhere saying why."""
        page = self.FakePage()
        session = browser._Session(page)

        class JsStyle:
            def type(self):
                return "error"

            def text(self):
                return "the JS-shaped message object"

        page.emit("console", JsStyle())
        assert session.console.drain() == ["error: the JS-shaped message object"]

    def test_what_the_press_provoked_lands_on_the_press_that_provoked_it(
        self, state, monkeypatch
    ):
        page = self.FakePage()
        owner = _owner_on(page)
        self._quiet(monkeypatch)
        page.emit("console", self.Message("error", "Failed to load resource"))
        page.emit("pageerror", RuntimeError("ReferenceError: grecaptcha is not defined"))
        page.emit("console", self.Message("log", "rendering tile 12"))
        snapshot = _run(browser._snapshot(owner, owner.browse_pages[""]))
        assert snapshot.console == [
            "error: Failed to load resource",
            "uncaught: ReferenceError: grecaptcha is not defined",
        ]

    def test_the_next_action_starts_from_empty(self, state, monkeypatch):
        """`_session` is the one place all three browse verbs obtain a session,
        so it is the one place a call begins — a rule each entry point had to
        remember is a rule one of them would not."""
        page = self.FakePage()
        owner = _owner_on(page)
        self._quiet(monkeypatch)
        page.emit("console", self.Message("error", "from the last press"))
        again = _run(browser._session(owner, "", opening=False))
        assert again.console.drain() == []

    def test_a_page_that_cannot_be_subscribed_to_still_browses(self):
        """A console message is an extra and must never cost the action it
        describes. A page object with no `on` gets no console, never a failed
        browse."""

        class Deaf:
            url = "https://eon.pl/mojeon"

            def __getattr__(self, name):
                raise AssertionError(f"nothing here answers {name}")

        session = browser._Session(Deaf())
        assert session.console.drain() == []

    def test_a_handler_that_throws_never_reaches_the_page(self):
        """It runs on the owner loop from Playwright's own dispatch, where a
        raised exception is one nothing is waiting for."""
        page = self.FakePage()
        session = browser._Session(page)

        class Hostile:
            type = "error"

            @property
            def text(self):
                raise RuntimeError("the message object is gone")

        page.emit("console", Hostile())
        assert session.console.drain() == []

    def test_a_tab_the_session_moves_to_is_listened_to_as_well(self, state):
        """A control that opens a new tab moves the session to it, and a
        console recorded on the document nobody is driving is a console
        recording nothing."""
        first, second = self.FakePage(), self.FakePage()
        session = browser._Session(first)
        session.adopt(second)
        second.emit("console", self.Message("error", "on the new tab"))
        assert session.console.drain() == ["error: on the new tab"]


class TestWatchingTheTabTheModelIsDriving:
    """#289 slice 2 — the live half of the picture slice 1 stored.

    A window onto THIS CHAT's own tab, read-only, for an owner whose only
    account of what aish did on a page was a developer's Chrome.

    The structural fact everything here is built around: opening the remote
    view relaunches the context view-shaped and `close_now()` empties
    `browse_pages`, so `/browser` destroys every chat's page. Watch mode must
    not do that, so it photographs the tab where it stands.
    """

    JPEG = b"\xff\xd8\xff\xe0" + b"a live look at the page" * 4

    def _page(self, *, url="https://eon.pl/mojeon", title="Moje eON", closed=False):
        seen = {"shots": 0, "titles": 0, "other": []}

        class FakePage:
            def __init__(self) -> None:
                self.url = url

            def is_closed(self):
                return closed

            async def screenshot(self, **kw):
                seen["shots"] += 1
                seen["kw"] = kw
                return TestWatchingTheTabTheModelIsDriving.JPEG

            async def title(self):
                seen["titles"] += 1
                return title

            # Anything else the watcher might reach for MUST be a failure, not
            # a silent success: this is the class of bug the read-only claim is
            # about, and a fake that answers everything cannot catch it.
            def __getattr__(self, name):
                seen["other"].append(name)
                raise AssertionError(
                    f"watch mode touched the page: {name}. Read-only means the "
                    "page is never touched — no resize, no scroll, no click, "
                    "no keyboard, and nothing injected."
                )

        return FakePage(), seen

    def test_a_watch_frame_is_a_screenshot_and_nothing_else(self, state, monkeypatch):
        """The whole read-only guarantee, stated as narrowly as the code keeps
        it: watch mode takes a picture and reads the address and the title.

        Not "the page is never touched" in the abstract — the fake raises on
        every other attribute, so any verb this ever grows fails here first."""
        page, seen = self._page()
        owner = _owner_on(page)
        # The ledger is about what WATCH MODE touched, so it starts from what
        # the page had already been asked for by the time watching began. A
        # session subscribes to the page's console when it adopts it, which is
        # setup and not a watch verb — attributing it here would make the claim
        # this test pins wider than the thing it is pinning.
        seen["other"].clear()
        monkeypatch.setattr(browser, "_submit", run_job(owner))
        monkeypatch.setattr(browser, "_no_browser_yet", lambda: False)
        frame, why = browser.browse_watch_frame("")
        assert why == ""
        assert frame is not None
        assert frame.jpeg == self.JPEG
        assert frame.url == "https://eon.pl/mojeon"
        assert frame.title == "Moje eON"
        assert seen["shots"] == 1 and seen["titles"] == 1
        assert seen["other"] == []
        # No width/height on the frame at all. The remote view carries them so a
        # tap can be mapped into page coordinates; carrying none is the cheapest
        # possible statement that nothing here can address a point on the page.
        assert not hasattr(frame, "width")

    def test_a_live_frame_is_never_stored(self, state, monkeypatch):
        """Slice 1 stores one frame per snapshot into a store with its own cap
        (1000 files, #318). A watch stream at a frame a second would turn that
        store over in minutes, so these bytes go to the socket and nowhere
        else — the store directory is not even created."""
        page, _ = self._page()
        owner = _owner_on(page)
        monkeypatch.setattr(browser, "_submit", run_job(owner))
        monkeypatch.setattr(browser, "_no_browser_yet", lambda: False)
        monkeypatch.setattr(
            browser.media,
            "store",
            lambda *a, **k: pytest.fail("a watch frame reached the frame store"),
        )
        for _ in range(3):
            frame, why = browser.browse_watch_frame("")
            assert frame is not None and why == ""
        assert not browser.frames_dir().exists()

    def test_watching_never_keeps_a_tab_alive(self, state, monkeypatch):
        """Watching consents to nothing and changes nothing — including how
        long the reaper leaves the page open. `_snapshot` touches the session
        because the MODEL acted; a picture is not an act."""
        page, _ = self._page()
        owner = _owner_on(page)
        owner.browse_pages[""].touched = 1234.0
        monkeypatch.setattr(browser, "_submit", run_job(owner))
        monkeypatch.setattr(browser, "_no_browser_yet", lambda: False)
        browser.browse_watch_frame("")
        assert owner.browse_pages[""].touched == 1234.0

    def test_never_while_the_owners_hands_are_on_the_browser(self, state, monkeypatch):
        """The one refusal here that is a safety property, and it is ONE line
        at the capture rather than an ordering the callers have to keep.

        #320 removed the password-box refusal from the browse path on purpose —
        a login page is photographed deliberately now, because the owner needs
        to see it — and nothing here reintroduces it. What is refused is the
        state where the picture is not aish's to take."""
        page, seen = self._page(url="https://eon.pl/mojeon/Logowanie")
        owner = _owner_on(page)
        owner.view = object()   # his own /browser view has the browser
        monkeypatch.setattr(browser, "_submit", run_job(owner))
        monkeypatch.setattr(browser, "_no_browser_yet", lambda: False)
        frame, why = browser.browse_watch_frame("")
        assert frame is None
        assert why == browser.WATCH_HANDS
        assert seen["shots"] == 0

    def test_a_chat_with_no_tab_is_told_so_rather_than_shown_anothers(
        self, state, monkeypatch
    ):
        """The key is the chat (#272). A watcher on a chat that never opened a
        page must not fall back to whatever document happens to be loaded —
        that is the same rule `BrowseView` keeps for the model."""
        page, seen = self._page()
        owner = _owner_on(page)          # the "" chat has a tab
        monkeypatch.setattr(browser, "_submit", run_job(owner))
        monkeypatch.setattr(browser, "_no_browser_yet", lambda: False)
        frame, why = browser.browse_watch_frame("another-chat")
        assert frame is None
        assert why == browser.WATCH_NO_PAGE
        assert seen["shots"] == 0

    def test_a_closed_tab_reads_as_no_page(self, state, monkeypatch):
        page, seen = self._page(closed=True)
        owner = _owner_on(page)
        monkeypatch.setattr(browser, "_submit", run_job(owner))
        monkeypatch.setattr(browser, "_no_browser_yet", lambda: False)
        frame, why = browser.browse_watch_frame("")
        assert (frame, why) == (None, browser.WATCH_NO_PAGE)
        assert seen["shots"] == 0

    def test_a_watcher_never_launches_chrome(self, state, monkeypatch):
        """A poll that started the thing it polls would bring Chrome up on a
        machine nobody asked — the rule `_no_browser_yet` already keeps for the
        remote view's probe, and the reason this answers "no page" rather than
        opening one."""
        monkeypatch.setattr(browser, "_no_browser_yet", lambda: True)
        monkeypatch.setattr(
            browser,
            "_submit",
            lambda *a, **k: pytest.fail("a watch poll reached the browser"),
        )
        assert browser.browse_watch_frame("") == (None, browser.WATCH_NO_PAGE)

    def test_a_failed_capture_says_which_absence(self, state, monkeypatch):
        """Four closed reasons, because they route to different repairs and a
        blank reads as the wrong one. Same discipline as `NO_FRAME_*`."""
        monkeypatch.setattr(browser, "_no_browser_yet", lambda: False)

        def boom(job, timeout):
            raise RuntimeError("the browser went away")

        monkeypatch.setattr(browser, "_submit", boom)
        assert browser.browse_watch_frame("") == (None, browser.WATCH_FAILED)

    def test_a_disabled_browser_says_so(self, state, monkeypatch):
        monkeypatch.setenv("AISH_BROWSER", "0")
        monkeypatch.setattr(
            browser,
            "_submit",
            lambda *a, **k: pytest.fail("a watch poll reached a disabled browser"),
        )
        assert browser.browse_watch_frame("") == (None, browser.WATCH_NO_BROWSER)

    def test_the_count_of_what_opening_the_view_will_close(self, state, monkeypatch):
        """`/browser` outranks watch mode and must say what it kills. This is
        the number behind that sentence — counted BEFORE the open, because
        afterwards there is nothing left to count."""
        first, _ = self._page()
        second, _ = self._page()
        dead, _ = self._page(closed=True)
        owner = browser._Owner()
        owner.browse_pages = {
            "a": browser._Session(first),
            "b": browser._Session(second),
            "c": browser._Session(dead),
        }
        monkeypatch.setattr(browser, "_submit", run_job(owner))
        monkeypatch.setattr(browser, "_no_browser_yet", lambda: False)
        assert browser.browse_tab_count() == 2

    def test_counting_never_launches_chrome_either(self, monkeypatch):
        monkeypatch.setattr(browser, "_no_browser_yet", lambda: True)
        monkeypatch.setattr(
            browser,
            "_submit",
            lambda *a, **k: pytest.fail("counting tabs reached the browser"),
        )
        assert browser.browse_tab_count() == 0


class TestARenewedSessionOnlyCLAIMSOneWhenTheReReadAgrees:
    """The same false claim as the sign-in's own `ok`, one seam up.

    `_browser_read` attached *"aish signed in again as the user — what follows
    IS their account"* to whatever the re-read produced, without ever asking
    the re-read whether it was still a login page. A note in aish's own voice,
    above the untrusted-content banner, telling the model that a signed-out
    page is the owner's data.

    Fixing `sign_in`'s claim makes this rare rather than impossible: the
    session was confirmed at this URL a moment earlier, so a wall here is a
    disagreement aish cannot explain — and "I do not know why" is what it
    says, rather than picking a story or letting the renewed note stand."""

    def _read(self, monkeypatch, *, walled_again, ok=True):
        from aish import browser as browser_module

        pages = []

        def read(url, **_kw):
            pages.append(url)
            return browser_module.Page(
                text=page_sized("Zaloguj sie" if walled_again else "Faktury"),
                title="", images=[], url=url, status=200,
                signin=len(pages) == 1 or walled_again,
            )

        monkeypatch.setattr(browser, "read", read)
        monkeypatch.setattr(
            web_module, "_renew_session",
            lambda _u, *, seen=None: browser_module.SignInResult(ok=ok),
        )
        return web_module._browser_read("https://eon.pl/faktury")

    def test_a_re_read_that_still_walls_is_not_reported_as_the_account(
        self, monkeypatch
    ):
        (result, _why) = self._read(monkeypatch, walled_again=True)
        note = result[4]
        assert "SIGNED-OUT page" in note and "not their account" in note
        assert "What follows IS their account" not in note
        # It states both observations and stops there. Naming a cause is the
        # class of sentence this whole area is being repaired from.
        assert "cannot tell why" in note

    def test_a_re_read_that_came_back_as_him_says_so(self, monkeypatch):
        (result, _why) = self._read(monkeypatch, walled_again=False)
        assert "What follows IS their account" in result[4]
        assert result[3] is False


class TestWhereADrivenActionsSecondsGo:
    """#348. A driven action costs 5-13 seconds and the trace recorded ONE
    number for the whole call, so "why is this slow?" was unanswerable from a
    log and every proposal to speed it up was an argument about which phase was
    slow rather than a measurement of it.

    The load-bearing field is `last_arrival_ms`. It says how long after the wait
    began the page LAST MOVED — so it states, per real page, what a shorter
    release bar would have cost. It is measured and never acted on: the bar it
    would license is not lowered by the wait that measures it."""

    class Page:
        """A page whose activity counter is scripted poll by poll."""

        def __init__(self, states):
            self.states = list(states)
            self.polls = 0

        async def wait_for_load_state(self, *a, **kw):
            return None

        async def wait_for_timeout(self, ms):
            return None

        async def evaluate(self, *a, **kw):
            self.polls += 1
            index = min(self.polls - 1, len(self.states) - 1)
            return self.states[index]

    @staticmethod
    def _state(gen, quiet, ready=True):
        return {"gen": gen, "quiet": quiet, "ready": ready}

    def test_a_page_that_was_already_still_releases_at_the_first_poll(self):
        page = self.Page([self._state(1, 9_000)])
        seen = _run(browser._settle(page, still_for=5_000))
        assert seen.released == "quiet"
        assert seen.polls == 1
        assert seen.first_quiet_ms == 9_000
        # Nothing moved while we watched, and that is NOT the same fact as
        # "it moved at 0ms" — which is why the sentinel is -1 and not 0.
        assert seen.last_arrival_ms == -1

    def test_a_late_arrival_is_recorded_as_the_thing_a_shorter_bar_would_miss(self):
        """The whole reason this field exists. The page is quiet at the first
        poll — a 350ms bar would have let go — and then moves."""
        page = self.Page([
            self._state(4, 400),      # quiet enough for a short bar
            self._state(4, 750),
            self._state(5, 0),        # …and then the answer lands
            self._state(5, 6_000),
        ])
        seen = _run(browser._settle(page, still_for=5_000))
        assert seen.released == "quiet"
        assert seen.first_quiet_ms == 400   # a short bar WOULD have released here
        # …and this is what it would have missed. Asserted against the SENTINEL
        # rather than against a duration: these polls cost no wall-clock, so the
        # honest reading of 0 here is "it arrived", which is exactly the fact
        # -1 has to stay distinguishable from.
        assert seen.last_arrival_ms >= 0

    def test_the_ceiling_is_recorded_as_a_ceiling_and_never_as_a_settle(self):
        """A wait that ended because it ran out of time and a wait that ended
        because the page went quiet are different facts. Reading the first as
        the second is how a timeout comes to be reported as a finished page."""
        page = self.Page([self._state(n, 0) for n in range(200)])
        seen = _run(browser._settle(page, still_for=5_000, timeout_ms=1_400))
        assert seen.released == "timeout"

    def test_a_page_that_stops_answering_says_so(self):
        page = self.Page([None])
        seen = _run(browser._settle(page, still_for=5_000))
        assert seen.released == "unknown"

    def test_the_snapshot_carries_the_phases(self, state, monkeypatch):
        snapshot = TestTheEvidenceFrame()._snapshot_of(
            monkeypatch, screenshot=lambda: TestTheEvidenceFrame.JPEG
        )
        phases = snapshot.phases
        for key in ("settle_ms", "enumerate_ms", "frame_ms", "bar_ms", "settle"):
            assert key in phases, key
        # The BAR is recorded beside the wait, because "waited 5s" only means
        # something next to what it was waiting for.
        assert phases["bar_ms"] == browser.SETTLE_QUIET_MS
        assert set(phases["settle"]) == {
            "waited_ms", "polls", "idle_ms", "first_quiet_ms",
            "last_arrival_ms", "last_meaningful_ms", "traffic_waited_ms",
            "kinds", "released",
        }

    def test_the_record_reaches_the_tool_step(self):
        """It has to survive `sealed`, which is the last thing that touches the
        value — a string operation on a ToolOutcome silently drops the envelope,
        so this is the join that would go quiet without a test."""
        from aish import web as web_module

        out = web_module.sealed("a page", None, phases={"settle_ms": 5100})
        assert out.meta["phases"] == {"settle_ms": 5100}
        # And a call with nothing to say says nothing, rather than an empty dict
        # that a reader cannot tell from a log written before this existed.
        assert not hasattr(web_module.sealed("a page", None), "meta")


class TestASuggestionThePageDrewAsAButton:
    """#348. `fill` is documented as "type, and press the matching suggestion",
    and on lot.com it could not do the second half for ANY input — the
    destination suggestion is a plain `<button>`, and the candidate set was
    `role=option` only. So it typed, recognised nothing, and reported the text
    back as though the field were an ordinary one.

    That read like a matching failure and was a KIND failure, which is why the
    session that motivated this spent three round trips per airport field:
    `'Lot do:' ← 'NRT'` on one call, and the model pressing the suggestion
    itself on the next.

    The fence that was always doing the work is unchanged: a candidate is
    something the page put there IN RESPONSE to the typing. What follows is
    what makes widening past the declared role safe."""

    def _controls(self, specs):
        from aish import browse as browse_mod

        made = [
            browse_mod.Control(
                n=i + 1, kind=spec.get("kind", "button"), name=spec["name"],
                option=spec.get("option", False),
                submits=spec.get("submits", False),
                mutating=spec.get("mutating", False),
                detail=spec.get("detail", ""),
            )
            for i, spec in enumerate(specs)
        ]
        # The address is what identity is compared on, and `address_controls`
        # is what assigns it — a fake with none would make every control look
        # like every other.
        browse_mod.address_controls(made)
        return made

    def _commit(self, monkeypatch, before, after, value, pressed=None):
        from aish import browse as browse_mod

        control = before[0] if before else self._controls([{"name": "Lot do:"}])[0]
        monkeypatch.setattr(browser, "_settle", lambda p, **kw: _resolved(browser.Settled()))
        monkeypatch.setattr(browser, "_enumerate",
                            lambda p, m="": _resolved(([], [], 0, 0, 0, "", "", {})))
        monkeypatch.setattr(browse_mod, "controls_from", lambda raw: after)
        monkeypatch.setattr(browser, "_find", lambda p, n: _resolved((object(), True)))
        monkeypatch.setattr(browser, "_centre", lambda t: _resolved(None))
        monkeypatch.setattr(browser, "_read_calendar", lambda p, n: _resolved({}))

        def press(page, target, **kw):
            (pressed if pressed is not None else []).append(target)
            return _resolved(browse_mod.Pressed())

        monkeypatch.setattr(browser, "_press", press)
        return _run(browser._commit_suggestion(object(), control, value, before))

    def test_a_button_the_page_opened_in_response_is_now_pressed(self, monkeypatch):
        """lot.com's own labels. NOT the measured call: the session typed `NRT`,
        and `NRT` is not the whole label, so strict matching still misses it and
        falls to the readback. What this pins is the KIND barrier coming down —
        a `<button>` suggestion can now be committed at all, which it could not
        be for any input before."""
        before = self._controls([{"name": "Lot do:", "kind": "field"}])
        after = before + self._controls([{"name": "Tokio (NRT) Japonia"}])
        pressed: list = []
        said = self._commit(monkeypatch, before, after, "Tokio (NRT) Japonia", pressed)
        assert pressed, "the suggestion was never pressed"
        assert "picked 'Tokio (NRT) Japonia'" in said

    def test_an_undeclared_candidate_must_match_the_WHOLE_label(self, monkeypatch):
        """The substring rung is where an undeclared candidate set could press
        the wrong neighbour, so it is dropped for one. `match_option`'s Iran /
        Iraq law is about choosing among options the page DECLARED; this is the
        same law applied where the declaration is missing."""
        before = self._controls([{"name": "Lot do:", "kind": "field"}])
        after = before + self._controls([
            {"name": "Tokio (NRT) Japonia"},
            {"name": "Tokio (HND) Japonia"},
        ])
        pressed: list = []
        said = self._commit(monkeypatch, before, after, "Tokio", pressed)
        assert pressed == [], "an ambiguous undeclared candidate was pressed"
        assert "←" in said

    def test_a_miss_against_UNDECLARED_candidates_is_not_a_failure(self, monkeypatch):
        """The regression this widening could have shipped. Typing into a
        search box very often makes a clear ✕ appear inside the field — before
        the widening it was never a candidate and the step fell through to the
        readback; it must still do that, or fills that work today become
        stopped batches.

        The widening may only ever ADD a commit that could not happen before."""
        before = self._controls([{"name": "Lot do:", "kind": "field"}])
        after = before + self._controls([{"name": "✕"}])
        pressed: list = []
        said = self._commit(monkeypatch, before, after, "NRT", pressed)
        assert pressed == [], "a stray control was pressed as a suggestion"
        assert "←" in said and "NRT" in said

    def test_declared_options_do_not_shadow_an_undeclared_suggestion(self, monkeypatch):
        """lot.com's actual shape, and the flaw in the first version of this.

        Its destination panel renders two STATIC declared options beside the
        real suggestion drawn as a button (log line 2374: 'Dowolny kierunek',
        'Siatka połączeń'). A rule that simply preferred declared options would
        have stopped at those two, missed the button, and bought nothing on the
        site the change was written for."""
        before = self._controls([{"name": "Lot do:", "kind": "field"}])
        after = before + self._controls([
            {"name": "Dowolny kierunek", "option": True},
            {"name": "Siatka połączeń", "option": True},
            {"name": "Tokio (NRT) Japonia"},
        ])
        pressed: list = []
        said = self._commit(monkeypatch, before, after, "Tokio (NRT) Japonia", pressed)
        assert pressed, "the declared options shadowed the real suggestion"
        assert "picked 'Tokio (NRT) Japonia'" in said

    def test_the_declared_list_keeps_its_own_terms_when_it_DOES_match(self, monkeypatch):
        """The other side of the two-stage rule: a page that declared its list
        is matched on that list first, substring rung intact, exactly as before
        this change. The undeclared rung is a fallback and never a competitor."""
        before = self._controls([{"name": "Kraj", "kind": "field"}])
        after = before + self._controls([
            {"name": "Polska (PL)", "option": True},
            {"name": "Polska — coś jeszcze"},
        ])
        pressed: list = []
        said = self._commit(monkeypatch, before, after, "Polska (PL)", pressed)
        assert "picked 'Polska (PL)'" in said

    def test_a_miss_against_a_DECLARED_list_is_still_reported(self, monkeypatch):
        """The other half. A page that marked its list `role=option` SAID these
        are the choices, so not matching one is a real problem and the model
        needs to hear it rather than get a soft readback."""
        before = self._controls([{"name": "Kraj", "kind": "field"}])
        after = before + self._controls([
            {"name": "Polska", "option": True},
            {"name": "Portugalia", "option": True},
        ])
        with pytest.raises(browser._StepFailed) as exc:
            self._commit(monkeypatch, before, after, "Niemcy")
        assert "Nothing was chosen" in str(exc.value)

    def test_a_declared_option_list_keeps_the_substring_rung(self, monkeypatch):
        """Nothing was taken away from the pages that already worked."""
        before = self._controls([{"name": "Country", "kind": "field"}])
        after = before + self._controls([{"name": "Poland (PL)", "option": True}])
        pressed: list = []
        said = self._commit(monkeypatch, before, after, "Poland", pressed)
        assert pressed and "picked 'Poland (PL)'" in said

    def test_a_candidate_that_would_SEND_the_form_is_never_pressed(self, monkeypatch):
        """The one irreversible thing on the page, reached by a rung that
        exists to choose a word. A form being filled is not finished."""
        before = self._controls([{"name": "Lot do:", "kind": "field"}])
        after = before + self._controls([{"name": "Szukaj", "submits": True}])
        pressed: list = []
        said = self._commit(monkeypatch, before, after, "Szukaj", pressed)
        assert pressed == [], "a submit was pressed from the suggestion rung"
        # It falls back to the readback rather than raising: nothing appeared
        # that was a suggestion, which is the ordinary "no list opened" case.
        assert "←" in said

    def test_a_candidate_needing_its_own_approval_is_still_refused(self, monkeypatch):
        before = self._controls([{"name": "Lot do:", "kind": "field"}])
        after = before + self._controls([{"name": "Kup teraz", "mutating": True}])
        with pytest.raises(browser._StepFailed) as exc:
            self._commit(monkeypatch, before, after, "Kup teraz")
        assert "approval of its own" in str(exc.value)


class TestTheLedgerSaysWhatItDidNotCheck:
    """#348. A readback proves what the INPUT holds and nothing about what the
    FORM has taken, and on a field with a picker open over it those two
    routinely disagree. On 2026-09-01 the ledger read `'Wybierz datę…' ←
    '19-03-2027'` while lot.com's picker stood open with its *Potwierdź* button
    disabled. The model read a verified value, said the dates were set, and
    spent three more calls finding out they were not."""

    def _line(self, *, picker_open):
        from aish import browse as browse_mod

        control = browse_mod.Control(n=1, kind="field", name="Wybierz datę wylot")
        controls = [
            browse_mod.Control(
                n=1, kind="field", name="Wybierz datę wylot",
                detail="currently: 19-03-2027",
            )
        ]
        browse_mod.address_controls(controls)
        browse_mod.address_controls([control])
        return browser._readback(
            controls, control, "19-03-2027", picker_open=picker_open
        )

    def test_an_open_picker_makes_the_line_say_what_was_not_checked(self):
        line = self._line(picker_open=True)
        assert "19-03-2027" in line          # what was seen
        assert "still open" in line          # what else was seen
        assert "not something aish checked" in line   # and what was not

    def test_it_does_not_diagnose(self):
        """An open picker over a field that HAS taken the value is an ordinary
        thing for a page to do. 'The page rejected it' would be a guess, and a
        guess written here is the one the model reads as aish's own finding."""
        line = self._line(picker_open=True)
        for guess in ("rejected", "refused", "failed", "did not take", "invalid"):
            assert guess not in line.lower(), guess

    def test_an_ordinary_fill_is_unchanged(self):
        assert self._line(picker_open=False) == "'Wybierz datę wylot' ← '19-03-2027'"


class TestAStoppedBatchIsStillTimed:
    """#348. A batch that stopped part-way is the case whose timings matter
    most — it is where a form-fill spends its seconds and then has nothing to
    show for them. The completed path stamps `act_ms` after `_snapshot`
    returns, which the stop path never reaches, so `act_ms` would have been
    absent on exactly the slow failures."""

    def test_the_stop_path_records_the_act_clock_and_where_it_stopped(
        self, state, monkeypatch
    ):
        import time as time_module

        from aish import browse as browse_mod

        class FakePage:
            url = "https://www.lot.com/pl/pl"

            async def title(self):
                return "LOT"

            async def screenshot(self, **kw):
                return TestTheEvidenceFrame.JPEG

            async def query_selector(self, sel):
                return None

        owner = _owner_on(FakePage())
        monkeypatch.setattr(
            browser, "_settled_text",
            lambda p, **kw: _resolved(("the page", browser.Settled())),
        )
        monkeypatch.setattr(browser, "_without_option_floods", lambda p, t: _resolved(t))
        monkeypatch.setattr(
            browser, "_enumerate", lambda p, m="": _resolved(([], [], 0, 0, 0, "", "", {}))
        )
        monkeypatch.setattr(browser, "_save_downloads", lambda o, **kw: _resolved([]))

        snapshot = _run(
            browser._stop(
                owner, owner.browse_pages[""], ["1. pressed 'Dodaj +'"],
                2, 6, "the control left the page",
                act_began=time_module.perf_counter() - 1.5,
            )
        )
        assert isinstance(snapshot, browse_mod.Snapshot)
        assert snapshot.phases["act_ms"] >= 1_400
        assert snapshot.phases["steps"] == 6
        # WHERE it stopped, not just that it did — a batch that died on step 2
        # of 6 and one that died on step 6 of 6 spent their time differently.
        assert snapshot.phases["stopped_at"] == 2

    def test_a_stop_with_no_clock_claims_no_timing(self):
        """Absent, never zero: a caller that had no clock and a batch that took
        no time are different facts (contract corollary 2)."""
        source = inspect.getsource(browser._stop)
        assert "if act_began is not None:" in source


class TestWaitingOnTrafficNeverShortensAWait:
    """#348. The in-flight counter is the piece most easily turned into the bug
    this file already fixed once — "quiet right now and nothing on the wire,
    therefore done" is a SHORTER bar wearing evidence. It is used in one
    direction only, and these are the properties that say so."""

    class Page(TestWhereADrivenActionsSecondsGo.Page):
        pass

    @staticmethod
    def _state(gen, quiet, ready=True):
        return {"gen": gen, "quiet": quiet, "ready": ready}

    def test_traffic_cannot_make_a_settle_finish_sooner(self):
        """The same page, settled, with and without a busy counter: the version
        that sees traffic must never poll FEWER times."""
        script = [self._state(1, 9_000)] * 40
        quiet_only = _run(browser._settle(self.Page(script), still_for=5_000))
        with_traffic = _run(
            browser._settle(self.Page(script), still_for=5_000, inflight=lambda: 2)
        )
        assert with_traffic.polls >= quiet_only.polls

    def test_the_grace_is_bounded_so_a_long_poll_cannot_own_the_page(self):
        """An SSE stream or an analytics beacon never completes. Without a
        bound, every settle on such a page would run to its ceiling."""
        seen = _run(
            browser._settle(
                self.Page([self._state(1, 9_000)] * 200),
                still_for=5_000, timeout_ms=60_000, inflight=lambda: 1,
            )
        )
        assert seen.released == "quiet_with_traffic"
        # The grace is a floor checked once per poll, so it overshoots by at
        # most one poll — bounded is the property, and the number recorded is
        # what was actually waited rather than the constant it was aiming at.
        assert seen.traffic_waited_ms < browser.TRAFFIC_GRACE_MS + browser.WATCH_POLL_MS
        # …and nowhere near the 60s ceiling it was given.
        assert seen.traffic_waited_ms < 3_000

    def test_a_counter_that_cannot_answer_degrades_to_the_old_behaviour(self):
        """Fails toward NOT waiting: an unreadable counter must never produce a
        wait that hangs on a number nothing can produce."""
        def boom() -> int:
            raise RuntimeError("no page")

        seen = _run(
            browser._settle(
                self.Page([self._state(1, 9_000)]), still_for=5_000, inflight=boom
            )
        )
        assert seen.released == "quiet"
        assert seen.traffic_waited_ms == 0

    def test_a_page_that_starts_moving_again_ends_as_an_ordinary_timeout(self):
        """`quiet_with_traffic` claims the bar was met. If the page moves again
        afterwards, the last thing SEEN was movement, and a ceiling from there
        must not inherit the earlier stillness."""
        script = [self._state(1, 9_000), self._state(2, 0)] + [
            self._state(n, 0) for n in range(3, 200)
        ]
        seen = _run(
            browser._settle(
                self.Page(script), still_for=5_000, timeout_ms=2_100,
                inflight=lambda: 1,
            )
        )
        assert seen.released == "timeout"


class TestWhatTheSettleWasWaitingFor:
    """#351. The settle is 69% of a driven action's time (153s of 221s on the
    2026-09-02 flight search), and every wait was `last_arrival_ms + 5000`. So
    the whole question is what that last arrival WAS — a fare table finishing,
    or a carousel ticking — and `_WATCH_JS` could not tell: any mutation and any
    resource reset the clock equally.

    `last_meaningful_ms` and `kinds` are the measurement that would answer it.
    They are RECORDED AND NEVER READ, on the same terms as `last_arrival_ms`:
    the bar they might one day license must not be shortened by the wait that
    measured them."""

    def test_the_probe_separates_content_from_decoration(self):
        js = browser._WATCH_JS
        # Nodes arriving and text changing are content; an attribute changing is
        # very often a class on something animating.
        assert "r.type === 'childList' ? 'childList'" in js
        assert "const content = k !== 'attributes';" in js
        # A fetch answering is the page getting its content; an image or a
        # beacon landing is not what a read is waiting for.
        assert "t === 'xmlhttprequest' || t === 'fetch'" in js

    def test_counting_the_noise_does_not_make_the_page_wait_longer(self):
        """The regression the first cut of this shipped. Attributes were not
        observed AT ALL before #351, so a class toggling never reset the quiet
        clock; letting the new observer bump it took an animated fixture from
        7.2s to the full 15.8s ceiling.

        `counts` (is this MOVEMENT?) and `real` (was it CONTENT?) are therefore
        separate arguments — the first is behaviour and the second is a record,
        and conflating them is how a measurement becomes a change."""
        js = browser._WATCH_JS
        assert "const bump = (k, counts, real) =>" in js
        assert "if (counts) { w.gen++; w.at = Date.now(); }" in js
        # Attributes tally and never count…
        assert "bump(k, content, content);" in js
        # …and every resource still counts, exactly as it did before.
        assert "bump('res:' + t, true," in js

    def test_it_decides_nothing(self):
        """The property that matters most. `page_is_done` is the one gate on
        releasing a settle, and it must keep taking only `quiet_ms`, `ready` and
        the bar — a shortcut through `meaningful` would be exactly the bug this
        measurement exists to avoid committing."""
        import inspect

        gate = inspect.getsource(browser.page_is_done)
        assert "meaningful" not in gate and "kinds" not in gate
        settle = inspect.getsource(browser._settle)
        # It is written down…
        assert "last_meaningful_ms" in settle
        # …and never consulted to leave the loop.
        for line in settle.splitlines():
            if "break" in line or "page_is_done" in line:
                assert "meaningful" not in line, line

    def test_kinds_is_a_delta_over_THIS_wait(self):
        """`_WATCH_JS` lives as long as the document, so its running totals
        would attribute every earlier action's churn to the latest one — a
        number that looks per-wait and is not. A page driven for ten actions
        would report the tenth as the noisiest by construction."""

        class Page(TestWhereADrivenActionsSecondsGo.Page):
            pass

        # Already still, so the bar is met at once; the counts are whatever the
        # document accumulated before this wait began.
        page = Page([
            {"gen": 9, "quiet": 9_000, "ready": True,
             "kinds": {"attributes": 400, "childList": 12}},
        ])
        seen = _run(browser._settle(page, still_for=5_000))
        assert seen.kinds == {}, "the document's history is not this wait's churn"

        # And a wait that DOES see movement reports only what it saw.
        page = Page([
            {"gen": 9, "quiet": 0, "ready": True,
             "kinds": {"attributes": 400, "childList": 12}},
            {"gen": 10, "quiet": 0, "ready": True,
             "kinds": {"attributes": 403, "childList": 13}},
            {"gen": 10, "quiet": 9_000, "ready": True,
             "kinds": {"attributes": 405, "childList": 13}},
        ])
        seen = _run(browser._settle(page, still_for=5_000))
        assert seen.kinds == {"attributes": 5, "childList": 1}

    def test_the_act_clock_no_longer_overlaps_the_settle(self):
        """`act_ms` used to be stamped after `_snapshot` returned, so it
        included the closing settle and `settle_ms + act_ms` exceeded the call's
        own `secs`. A record that contradicts itself is worse than one that is
        missing."""
        import inspect

        source = inspect.getsource(browser.browse_act)
        stamp = source.index('act_ms = round(')
        snap = source.index("snapshot = await _snapshot(*a, match=topic, **kw)")
        assert stamp < snap, "act_ms must be taken BEFORE the closing snapshot"


class TestAKeyboardOrderRowIsPressedEnterFirst:
    """#372 slice C, the press half. A row's box is a composite: a centre
    click lands on whichever CHILD sits there — measured on LinkedIn, the
    profile link, not the conversation — so for a `focus_row` control the
    ladder inverts: the tab-order gesture the page advertises (verified
    focus, then Enter) is the real thing and the click is the fallback."""

    def _fakes(self, *, focus_lands=True):
        calls = []

        class Target:
            async def click(self, timeout=None):
                calls.append("click")

            async def evaluate(self, js, *a):
                if "el.focus()" in js:
                    calls.append("focus")
                    return focus_lands
                return "state"

            async def dispatch_event(self, name):
                calls.append("dispatch")

        class Keyboard:
            async def press(self, key):
                calls.append(f"key:{key}")

        class Page:
            keyboard = Keyboard()

            def __init__(self, moves):
                self._moves = moves
                self._sig = 0

            async def wait_for_timeout(self, ms):
                pass

            async def evaluate(self, js):
                if self._moves:
                    self._sig += 1
                return f"sig{self._sig}"

        return Page(self.page_moves), Target(), calls

    page_moves = True

    def test_a_row_is_focused_and_entered_never_centre_clicked(self):
        page, target, calls = self._fakes()
        pressed = _run(
            browser._press(page, target, mutating=False, href="", enter_first=True)
        )
        assert calls[:2] == ["focus", "key:Enter"]
        assert "click" not in calls
        assert "aish focused it and pressed Enter" in pressed.note

    def test_an_enter_nothing_reacted_to_escalates_to_the_real_click(self):
        """The first live session's defect: LinkedIn rows take focus, swallow
        the Enter, and serve their click listener only — the first draft
        stopped at the Enter, four presses, four dead ends. When neither the
        control's readback nor the page-level signature moved, the click is
        the honest next rung, and the note reports the whole ladder."""
        self.page_moves = False
        try:
            page, target, calls = self._fakes()
            pressed = _run(
                browser._press(
                    page, target, mutating=False, href="", enter_first=True
                )
            )
        finally:
            self.page_moves = True
        assert calls[:2] == ["focus", "key:Enter"]
        assert "click" in calls
        assert "nothing reacted, so aish clicked it" in pressed.note

    def test_a_page_that_moved_suppresses_the_click_escalation(self):
        """A row's press usually changes the pane BESIDE it, not the row —
        the page signal is what keeps a row that did react from being
        activated a second time by the click."""
        page, target, calls = self._fakes()
        _run(browser._press(page, target, mutating=False, href="", enter_first=True))
        assert "click" not in calls

    def test_a_row_whose_focus_does_not_take_falls_back_to_the_click(self):
        """Focus is verified before Enter for the reason the keyboard rung
        always has: a blind Enter goes to the document. A row that will not
        focus gets the ordinary ladder, where the click may still land on
        its listener."""
        page, target, calls = self._fakes(focus_lands=False)
        pressed = _run(
            browser._press(page, target, mutating=False, href="", enter_first=True)
        )
        assert calls[0] == "focus"
        assert "key:Enter" not in calls
        assert "click" in calls
        assert pressed.note == ""

    def test_an_ordinary_control_still_clicks_first(self):
        page, target, calls = self._fakes()
        pressed = _run(browser._press(page, target, mutating=False, href=""))
        assert calls == ["click"]
        assert pressed.note == ""


class TestARevealedPressGoesThroughTheFlipDoorOnly:
    """#372 slice B. A hidden control is the canonical bot honeypot, so the
    press path for one has exactly one door: perform the gesture the page's
    own signal named, re-measure, and press only on a measured flip — a real
    click or a real Enter, never the synthetic-event or link-destination
    rungs, and every refusal states what was done, never a cause."""

    def _control(self, reveal, revealer=""):
        from aish import browse as browse_mod

        return browse_mod.controls_from(
            [{"n": 7, "kind": "button", "name": "Open the options list",
              "reveal": reveal, "revealer": revealer}]
        )[0]

    def _fakes(self, *, flips=True, focus_lands=True, revealer_found=True):
        calls = []

        class Revealer:
            async def hover(self, timeout=None):
                calls.append("hover")

        class Handle:
            def as_element(self):
                return Revealer() if revealer_found else None

        class Target:
            def __init__(self):
                self.revealed = False

            async def evaluate_handle(self, js):
                calls.append("derive-revealer")
                return Handle()

            async def evaluate(self, js, *a):
                if "el.focus()" in js:
                    calls.append("focus")
                    if focus_lands:
                        self.revealed = True
                    return focus_lands
                if "return unreachable(el)" in js:
                    if "hover" in calls:
                        self.revealed = flips
                    return "" if (self.revealed and flips) else "invisible"
                return "state"

            async def click(self, timeout=None):
                calls.append("click")

            async def dispatch_event(self, name):
                calls.append("dispatch")

        class Keyboard:
            async def press(self, key):
                calls.append(f"key:{key}")

        class Page:
            keyboard = Keyboard()

            async def wait_for_timeout(self, ms):
                pass

        return Page(), Target(), calls

    def test_a_hover_reveal_that_flips_is_clicked_for_real(self):
        page, target, calls = self._fakes(flips=True)
        pressed = _run(
            browser._press_revealed(page, target, self._control("hover", "cssrow"))
        )
        assert "hover" in calls and "click" in calls
        assert calls.index("hover") < calls.index("click")
        assert "dispatch" not in calls
        assert "aish hovered 'cssrow'" in pressed.note
        assert "became pressable" in pressed.note

    def test_a_hover_reveal_that_does_not_take_presses_nothing(self):
        page, target, calls = self._fakes(flips=False)
        with pytest.raises(browser.Refused) as caught:
            _run(
                browser._press_revealed(
                    page, target, self._control("hover", "cssrow")
                )
            )
        assert "click" not in calls and "key:Enter" not in calls
        said = str(caught.value)
        assert "aish hovered 'cssrow'" in said
        assert "stayed out of reach (invisible)" in said
        assert "Nothing was pressed" in said

    def test_a_missing_live_revealer_presses_nothing(self):
        page, target, calls = self._fakes(revealer_found=False)
        with pytest.raises(browser.Refused, match="no longer names one"):
            _run(
                browser._press_revealed(page, target, self._control("hover"))
            )
        assert "hover" not in calls and "click" not in calls

    def test_a_focus_reveal_that_flips_presses_enter(self):
        page, target, calls = self._fakes(flips=True)
        pressed = _run(
            browser._press_revealed(page, target, self._control("focus"))
        )
        assert "focus" in calls and "key:Enter" in calls
        assert "click" not in calls and "dispatch" not in calls
        assert "aish focused it" in pressed.note

    def test_a_focus_that_does_not_land_presses_nothing(self):
        page, target, calls = self._fakes(focus_lands=False)
        with pytest.raises(browser.Refused, match="would not take focus"):
            _run(
                browser._press_revealed(page, target, self._control("focus"))
            )
        assert "key:Enter" not in calls


class TestChromePrefersPdfDownload:
    """#3. A driven-browser PDF must be SAVED, not opened in Chrome's viewer:
    eon serves invoices as inline application/pdf, and the file is the
    deliverable (downloads dir, read_pdf, handed to the owner). The pref is
    merged into the profile's Preferences, never overwritten."""

    def test_the_pref_is_written_into_a_fresh_profile(self, tmp_path):
        browser._prefer_pdf_download(tmp_path)
        import json
        prefs = json.loads((tmp_path / "Default" / "Preferences").read_text())
        assert prefs["plugins"]["always_open_pdf_externally"] is True

    def test_it_merges_and_never_overwrites_existing_settings(self, tmp_path):
        import json
        default = tmp_path / "Default"
        default.mkdir(parents=True)
        (default / "Preferences").write_text(json.dumps({
            "profile": {"name": "Pawel"},
            "plugins": {"something_else": 1},
        }))
        browser._prefer_pdf_download(tmp_path)
        prefs = json.loads((default / "Preferences").read_text())
        assert prefs["profile"]["name"] == "Pawel", "existing settings preserved"
        assert prefs["plugins"]["something_else"] == 1
        assert prefs["plugins"]["always_open_pdf_externally"] is True

    def test_a_corrupt_preferences_file_is_not_fatal(self, tmp_path):
        default = tmp_path / "Default"
        default.mkdir(parents=True)
        (default / "Preferences").write_text("{ not json")
        browser._prefer_pdf_download(tmp_path)  # must not raise
        import json
        prefs = json.loads((default / "Preferences").read_text())
        assert prefs["plugins"]["always_open_pdf_externally"] is True


class TestTheBrowserSelfHealsADeadDriver:
    """session-20260909-132410. A Playwright driver started once per browser
    thread and cached on `self._playwright` was never restarted when it died
    (killed under memory pressure, crashed) — so one death made every later
    launch fail identically ("Connection closed while reading from the driver")
    for the life of the service. `_open` now restarts the driver once, the same
    shape as the stale-lock recovery beside it."""

    def test_driver_is_dead_matches_a_closed_connection_only(self):
        assert browser._driver_is_dead(
            Exception("launch_persistent_context: Connection closed while "
                      "reading from the driver"))
        assert browser._driver_is_dead(
            Exception("Target page, context or browser has been closed"))
        # A missing executable is a different failure and must NOT be retried
        # as a dead driver — it would retry pointlessly and mask the real cause.
        assert not browser._driver_is_dead(Exception("Executable doesn't exist at /x"))

    def test_a_dead_driver_is_restarted_and_the_launch_retried(
        self, monkeypatch, tmp_path
    ):
        owner = browser._Owner()
        owner._playwright = object()  # a driver already started — now a corpse
        calls = {"launch": 0, "restart": 0}

        class FakeCtx:
            pages: list = []

            def on(self, *a, **k):
                pass

        async def fake_launch(pw, **kw):
            calls["launch"] += 1
            if calls["launch"] == 1:
                raise Exception("Connection closed while reading from the driver")
            return FakeCtx()

        async def fake_restart():
            calls["restart"] += 1
            owner._playwright = object()  # a fresh driver

        monkeypatch.setattr(browser, "_launch", fake_launch)
        monkeypatch.setattr(browser, "_prefer_pdf_download", lambda p: None)
        owner._restart_driver = fake_restart  # type: ignore[method-assign]

        ctx = asyncio.run(owner._open(tmp_path / "profile"))
        assert isinstance(ctx, FakeCtx), "the retry after restart returns a context"
        assert calls == {"launch": 2, "restart": 1}

    def test_a_non_driver_launch_error_is_raised_not_retried(
        self, monkeypatch, tmp_path
    ):
        owner = browser._Owner()
        owner._playwright = object()
        calls = {"launch": 0}

        async def fake_launch(pw, **kw):
            calls["launch"] += 1
            raise Exception("Executable doesn't exist at /x")

        monkeypatch.setattr(browser, "_launch", fake_launch)
        monkeypatch.setattr(browser, "_prefer_pdf_download", lambda p: None)

        with pytest.raises(Exception, match="Executable"):
            asyncio.run(owner._open(tmp_path / "profile"))
        assert calls["launch"] == 1, "a non-driver error is not retried"


class TestDragSteps:
    """The owner's drag, validated off the WebSocket and bounded in time."""

    def test_his_timing_is_kept(self):
        steps = browser.drag_steps([[0, 0, 100], [5, 0, 150], [9, 1, 400]])
        assert steps == [(0.0, 0.0, 0.0), (5.0, 0.0, 0.05), (9.0, 1.0, 0.25)]

    @pytest.mark.parametrize(
        "path",
        [None, [], [[1, 2, 0]], [[1, 2]], [[1, 2, 0], "x"],
         [[1, 2, 0], [float("nan"), 2, 5]], {"x": 1},
         [["1", "2", "0"], [3, 4, 5]], [[True, 2, 0], [3, 4, 5]],
         # Backwards time would let one step's wait escape the time bound.
         [[0, 0, 0], [1, 1, 3.6e9], [2, 2, 100]]],
    )
    def test_a_malformed_path_is_refused(self, path):
        with pytest.raises(ValueError):
            browser.drag_steps(path)

    def test_a_long_path_is_thinned_but_still_ends_where_he_let_go(self):
        path = [[i, i, i] for i in range(browser.VIEW_DRAG_MAX_POINTS * 3)]
        steps = browser.drag_steps(path)
        assert len(steps) == browser.VIEW_DRAG_MAX_POINTS
        assert steps[0][:2] == (0.0, 0.0)
        assert steps[-1][:2] == (float(path[-1][0]), float(path[-1][1]))

    def test_a_slow_drag_is_compressed_into_the_time_bound(self):
        steps = browser.drag_steps([[0, 0, 0], [5, 5, 30_000], [9, 9, 60_000]])
        total = sum(wait for _, _, wait in steps)
        assert total == pytest.approx(browser.VIEW_DRAG_MAX_SECONDS)
        assert steps[1][2] == pytest.approx(steps[2][2])


class TestWhatTheSiteRefused:
    """A site's on-page error can say less than its reply: booksy.com renders
    "Request malformed - Hcaptcha" and nothing else, and the frame could not
    show what the server actually answered. These are shown to him alone."""

    def test_the_report_keeps_the_path_and_drops_the_query(self):
        report = browser.failure_report(
            "POST", "https://api.x.pl/v2/login?token=abc&email=a%40b.pl#f", 400,
            '{"error":  "hcaptcha",\n "code": "expired"}', (),
        )
        assert report == {
            "method": "POST", "where": "https://api.x.pl/v2/login", "status": 400,
            "said": '{"error": "hcaptcha", "code": "expired"}', "sent": "",
            "headers": "",
        }

    def test_the_reply_is_cut_to_an_excerpt(self):
        report = browser.failure_report("GET", "https://x.pl/", 500, "a" * 5000, ())
        assert len(report["said"]) == browser.VIEW_FAILURE_EXCERPT

    @pytest.mark.parametrize(
        "body",
        ['{"password": "S3cr3t!pw"}', "password=S3cr3t%21pw&x=1",
         " " * 400 + "S3cr3t!pw"],  # past the excerpt still counts
    )
    def test_a_reply_that_echoes_his_password_is_withheld(self, body):
        from aish import signin

        report = browser.failure_report(
            "POST", "https://x.pl/login", 400, body, signin.secret_needles("S3cr3t!pw")
        )
        assert report["said"] == browser.WITHHELD_REPLY

    def _watched(self, owner):
        handlers = {}

        class Page:
            url = "https://x.pl/sign-in"

            def on(self, event, handler):
                handlers[event] = handler

        browser._watch_failures(owner, Page())
        return handlers["response"]

    def _response(self, status, kind, body="nope", sent='{"a": "bc"}'):
        async def all_headers(self):
            return {"content-type": "application/json", "x-hcaptcha-token": "t" * 9}

        request = type("Q", (), {
            "method": "POST", "resource_type": kind, "post_data": sent,
            "headers": {"content-type": "application/json"},
            "all_headers": all_headers,
        })()

        class Response:
            url = "https://x.pl/api?secret=1"

            async def text(self):
                return body

        response = Response()
        response.status = status
        response.request = request
        return response

    def test_only_refused_page_requests_are_collected(self):
        import asyncio

        owner = browser._Owner()
        owner.view_failures = []

        async def drive():
            seen = self._watched(owner)
            seen(self._response(400, "xhr"))
            seen(self._response(404, "image"))     # a missing picture says nothing
            seen(self._response(200, "fetch"))     # not a refusal
            seen(self._response(503, "document"))
            for _ in range(3):
                await asyncio.sleep(0)

        asyncio.new_event_loop().run_until_complete(drive())
        assert [(f["status"], f["where"]) for f in owner.view_failures] == [
            (400, "https://x.pl/api"), (503, "https://x.pl/api"),
        ]

    def test_the_shape_names_fields_and_sizes_and_never_a_value(self):
        from aish import signin

        body = (
            '{"email": "me@x.pl", "password": "hunter2", "hcaptcha": "P1_' + "e" * 2000
            + '", "remember": true, "meta": {"v": 2, "tags": ["a", "b"]}}'
        )
        shape = browser.request_shape(
            body, "application/json", signin.secret_needles("hunter2")
        )
        assert shape == (
            "{email: text(7), password: [typed password], hcaptcha: text(2003), "
            "remember: bool, meta: {v: number, tags: list(2)}}"
        )
        for value in ("me@x.pl", "hunter2", "P1_"):
            assert value not in shape

    def test_an_empty_or_missing_field_is_visible_as_such(self):
        assert browser.request_shape(
            "user=a&h-captcha-response=&pw=x",
            "application/x-www-form-urlencoded", (),
        ) == "{user: text(1), h-captcha-response: text(0), pw: text(1)}"
        assert browser.request_shape(None, "", ()) == "no body"
        assert browser.request_shape("\x00\x01", "multipart/form-data", ()) == (
            "2 bytes of multipart/form-data"
        )

    def test_without_needles_a_password_still_shows_only_its_length(self):
        """Construction, not filtering: a password typed into a field the view
        did not recognise has no needle, and still no value can appear."""
        shape = browser.request_shape('{"pw": "hunter2"}', "application/json", ())
        assert shape == "{pw: text(7)}"

    def test_a_long_shape_is_cut(self):
        body = "{" + ", ".join(f'"k{i}": 1' for i in range(500)) + "}"
        shape = browser.request_shape(body, "application/json", ())
        assert len(shape) == browser.VIEW_SHAPE_MAX and shape.endswith("…")

    def test_the_report_carries_what_the_request_sent(self):
        import asyncio

        owner = browser._Owner()
        owner.view_failures = []

        async def drive():
            self._watched(owner)(self._response(400, "xhr"))
            for _ in range(3):
                await asyncio.sleep(0)

        asyncio.new_event_loop().run_until_complete(drive())
        assert owner.view_failures[0]["sent"] == "{a: text(2)}"
        assert owner.view_failures[0]["headers"] == (
            "{x-hcaptcha-token: text(9), content-type: text(16)}"
        )

    def test_headers_are_names_and_lengths_with_the_pages_own_first(self):
        from aish import signin

        shape = browser.header_shape(
            {"accept": "*/*", "cookie": "sid=abc", "x-api-key": "k" * 32,
             "x-pw": "hunter2"},
            signin.secret_needles("hunter2"),
        )
        assert shape == (
            "{x-api-key: text(32), x-pw: [typed password], accept: text(3), "
            "cookie: text(7)}"
        )
        assert "abc" not in shape and "hunter2" not in shape
        assert browser.header_shape({}, ()) == "none"

    def test_the_rolling_console_stays_below_the_cap_it_inherits(self):
        """At the parent's cap `ConsoleLog` stops appending, so the NEWEST
        line — the one this subclass exists to keep — would be the one lost."""
        from aish import browse

        assert browser.VIEW_CONSOLE_KEPT < browse.CONSOLE_MAX_MESSAGES
        log = browser.ViewConsole()
        for i in range(browse.CONSOLE_MAX_MESSAGES * 3):
            log.note("error", f"line {i}")
        assert log.lines[-1] == f"error: line {browse.CONSOLE_MAX_MESSAGES * 3 - 1}"
        assert log.dropped == 0

    def test_a_header_name_carrying_his_password_is_withheld_too(self):
        from aish import signin

        shape = browser.header_shape({"hunter2": "v"}, signin.secret_needles("hunter2"))
        assert shape == "{[withheld]: text(1)}"

    def test_the_view_console_keeps_the_latest_and_withholds_his_password(self):
        from aish import signin

        log = browser.ViewConsole()
        for i in range(browser.VIEW_CONSOLE_KEPT + 3):
            log.note("warn", f"noise {i}")
        log.note("info", "not a level worth keeping")
        log.note("warning", "Failed to fetch hCaptcha token due to: challenge-closed")
        log.note("error", "echo hunter2")
        shown = log.shown(signin.secret_needles("hunter2"))
        assert len(shown) == browser.VIEW_CONSOLE_KEPT
        assert shown[-2] == (
            "warning: Failed to fetch hCaptcha token due to: challenge-closed"
        )
        assert shown[-1] == browser.WITHHELD_CONSOLE
        assert "noise 0" not in " ".join(shown)
        assert log.shown(signin.secret_needles("hunter2")) == shown   # not drained

    def test_keeping_evicts_another_sites_refusals_before_the_pages_own(self):
        """Five tracker failures must not push the login's out unseen."""
        login = {"method": "POST", "where": "https://api.x.pl/login", "status": 400, "said": ""}
        noise = [
            {"method": "GET", "where": f"https://t{i}.tracker.com/p", "status": 404, "said": ""}
            for i in range(browser.VIEW_FAILURES_KEPT)
        ]
        kept = browser.keep_failures([login, *noise], "https://x.pl/sign-in")
        assert len(kept) == browser.VIEW_FAILURES_KEPT
        assert kept[0] is login
        own = [dict(login, status=s) for s in range(400, 400 + browser.VIEW_FAILURES_KEPT + 2)]
        assert browser.keep_failures(own, "https://x.pl/")[-1]["status"] == own[-1]["status"]

    def test_a_typed_password_is_withheld_even_after_the_sign_in_looked_done(self):
        """`pending_credential` is cleared when a sign-in LOOKS done, and an
        interstitial looks done — the login's error can arrive after that."""
        import asyncio

        from aish import signin

        owner = browser._Owner()
        owner.view_failures = []
        owner.pending_credential = {}
        owner.view_secret_needles = list(signin.secret_needles("hunter2"))

        async def drive():
            self._watched(owner)(self._response(400, "xhr", body='{"pw":"hunter2"}'))
            for _ in range(3):
                await asyncio.sleep(0)

        asyncio.new_event_loop().run_until_complete(drive())
        assert owner.view_failures[0]["said"] == browser.WITHHELD_REPLY


class TestAWidgetInsideAFrameIsNotInvisible:
    """The probe watches the top document only, so a challenge widget's next
    screen — inside its own iframe — moved nothing it could see, the watcher
    let go, and the owner aimed at the previous screen (hCaptcha on booksy.com:
    three `challenge-closed`). Reproduced with a cross-origin iframe whose step
    changes 900 ms after its request ends; these pin the repair."""

    def _step(self, **over):
        args = dict(
            moved=False, quiet_ms=9_999, ready=True, elapsed_ms=1_000,
            since_capture_ms=9_999, captured=0,
        )
        args.update(over)
        return browser.watch_step(**args)

    def test_a_still_page_with_child_frames_is_looked_at_not_let_go(self):
        assert self._step() == "stop"                 # no frames: unchanged
        assert self._step(blind=True) == "capture"
        assert self._step(blind=True, since_capture_ms=200) == "wait"

    def test_looking_is_still_bounded_by_the_capture_cap_and_the_clock(self):
        assert self._step(blind=True, captured=browser.WATCH_MAX_CAPTURES) == "stop"
        assert self._step(blind=True, elapsed_ms=browser.WATCH_MAX_MS) == "stop"


class TestTheOwnersOwnChromeOnTheScreen:
    """`/browser screen`: a plain Chrome on aish's profile, on the Mac's display,
    for Screen Sharing. booksy.com refused every sign-in through the automated
    browser and accepted the same one in Safari."""

    class FakeProc:
        def __init__(self):
            self.running, self.terminated = True, False

        def poll(self):
            return None if self.running else 0

        def terminate(self):
            self.terminated, self.running = True, False

        def wait(self, timeout=None):
            return 0

    def _open(self, monkeypatch, url="booksy.com"):
        spawned = []
        proc = self.FakeProc()

        def spawn(argv):
            spawned.append(argv)
            return proc

        monkeypatch.setattr(browser, "_spawn_screen", spawn)
        monkeypatch.setattr(browser, "unavailable_reason", lambda: "")
        monkeypatch.setattr(browser, "shutdown", lambda: browser.close_screen())
        monkeypatch.setattr(browser, "SCREEN_CHROME", __file__)   # any existing path
        return browser.command(f"screen {url}"), spawned, proc

    def test_it_is_a_plain_chrome_on_aishs_profile_and_nothing_automates_it(
        self, monkeypatch
    ):
        reply, spawned, _ = self._open(monkeypatch)
        argv = spawned[0]
        assert f"--user-data-dir={browser.profile_dir()}" in argv
        assert argv[-1] == "https://booksy.com"
        assert not any("automation" in a.lower() or "remote-debugging" in a for a in argv)
        # Playwright's own cookie encryption, or aish cannot read the session
        # he makes here (measured: see `_SCREEN_ARGS`).
        assert "--use-mock-keychain" in argv and "--password-store=basic" in argv
        assert "Screen Sharing" in reply and "⌘Q" in reply

    def test_aish_will_not_launch_on_the_profile_while_his_chrome_holds_it(
        self, monkeypatch
    ):
        import asyncio

        _, _, proc = self._open(monkeypatch)
        assert browser.screen_holds_profile() == browser.SCREEN_HOLDS
        with pytest.raises(browser.BrowserUnavailable, match="Chrome window on the Mac"):
            asyncio.new_event_loop().run_until_complete(
                browser._Owner()._open(browser.profile_dir())
            )
        proc.running = False   # he quit it
        assert browser.screen_holds_profile() == ""

    def test_close_quits_his_chrome_too(self, monkeypatch):
        _, _, proc = self._open(monkeypatch)
        assert "your Chrome window on the Mac" in browser.command("close")
        assert proc.terminated and browser.screen_holds_profile() == ""

    def test_a_second_screen_while_one_is_open_is_refused(self, monkeypatch):
        self._open(monkeypatch)
        assert browser.command("screen x.pl").startswith("cannot open Chrome on the Mac")


class TestALiveChromesLockIsNeverCleared:
    """Clearing a lock its holder still holds, then launching, is two Chromes on
    one profile — the owner's logins. With `/browser screen` a live holder is
    an ordinary state, not a crash."""

    def test_liveness_reads_the_pid_in_the_lock(self):
        import subprocess
        import sys

        assert browser.lock_holder_alive(f"mm-{os.getpid()}")
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        assert not browser.lock_holder_alive(f"mm-{dead.pid}")
        assert browser.lock_holder_alive("garbage")      # unreadable errs alive

    def test_a_live_holders_lock_is_left_alone_and_a_dead_ones_cleared(
        self, monkeypatch, tmp_path
    ):
        import subprocess
        import sys

        monkeypatch.setattr(browser, "profile_dir", lambda: tmp_path)
        error = RuntimeError("Failed to create a ProcessSingleton for your profile")
        os.symlink(f"mm-{os.getpid()}", tmp_path / "SingletonLock")
        assert browser._clear_stale_lock(error) is False
        assert os.path.islink(tmp_path / "SingletonLock")
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        os.unlink(tmp_path / "SingletonLock")
        os.symlink(f"mm-{dead.pid}", tmp_path / "SingletonLock")
        assert browser._clear_stale_lock(error) is True
        assert not os.path.lexists(tmp_path / "SingletonLock")

    def test_playwrights_wording_of_the_lock_failure_matches(
        self, monkeypatch, tmp_path
    ):
        """The exact launch error observed 2026-10-15 (session-20261015-204130):
        Playwright's wrap says "profile is already in use", not Chrome's own
        "profile appears to be in use", and the recovery never ran — the miss
        the ship warning surfaced (browser._LOCK_MARKERS, 1 asked / 0
        matched)."""
        import subprocess
        import sys

        monkeypatch.setattr(browser, "profile_dir", lambda: tmp_path)
        error = RuntimeError(
            "BrowserType.launch_persistent_context: Opening in existing "
            "browser session. This usually means that the profile is already "
            "in use by another instance of Chromium."
        )
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        os.symlink(f"mm-{dead.pid}", tmp_path / "SingletonLock")
        assert browser._clear_stale_lock(error) is True
        assert not os.path.lexists(tmp_path / "SingletonLock")

class TestTheViewsProbesRunWhereThePageCannotSeeThem:
    """booksy.com challenged every sign-in made through the view and none made
    by hand in another tab of the same Chrome. The watcher put a global and
    observers into the page's own JavaScript, where hCaptcha's loader runs."""

    def _owner_with(self, answers, sent):
        class Session:
            async def send(self, method, params=None):
                sent.append(method)
                return answers[method]

        owner = browser._Owner()
        owner.view_webauthn = Session()
        return owner

    def test_a_probe_runs_in_an_isolated_world_and_returns_its_value(self):
        import asyncio

        sent = []
        owner = self._owner_with({
            "Page.getFrameTree": {"frameTree": {"frame": {"id": "F1"}}},
            "Page.createIsolatedWorld": {"executionContextId": 7},
            "Runtime.evaluate": {"result": {"value": {"gen": 3}}},
        }, sent)

        class Page:
            async def evaluate(self, js):
                raise AssertionError("ran in the page's own world")

        value = asyncio.new_event_loop().run_until_complete(
            browser._view_eval(owner, Page(), browser._WATCH_JS)
        )
        assert value == {"gen": 3}
        assert sent == ["Page.getFrameTree", "Page.createIsolatedWorld", "Runtime.evaluate"]

    def test_a_probe_that_cannot_run_there_is_could_not_tell_never_the_page(self):
        import asyncio

        owner = self._owner_with({
            "Page.getFrameTree": {"frameTree": {"frame": {"id": "F1"}}},
            "Page.createIsolatedWorld": {"executionContextId": 7},
            "Runtime.evaluate": {"exceptionDetails": {"text": "x"}},
        }, [])

        class Page:
            async def evaluate(self, js):
                raise AssertionError("fell back into the page")

        loop = asyncio.new_event_loop()
        assert loop.run_until_complete(browser._view_eval(owner, Page(), "() => 1")) is None
        with pytest.raises(RuntimeError):
            loop.run_until_complete(browser._view_eval(owner, Page(), "() => 1", quiet=False))

    def test_the_view_paths_never_evaluate_the_watcher_in_the_page(self):
        import inspect

        for fn in (browser.view_activity, browser._frame):
            source = inspect.getsource(fn)
            assert "_activity(page)" not in source
            assert "_view_eval(owner, page, _WATCH_JS)" in source


class TestTheBareLaunchExperiment:
    """booksy.com refuses the token from a challenge the owner solves in aish's
    Chrome and accepts it in a plain Chrome on the same profile. The hook
    launches without Playwright's optional, feature-disabling switches."""

    def _launch(self, monkeypatch, tmp_path, spec):
        import asyncio
        import json

        monkeypatch.setenv("AISH_STATE_DIR", str(tmp_path))
        if spec is not None:
            browser.launch_experiment_path().parent.mkdir(parents=True, exist_ok=True)
            browser.launch_experiment_path().write_text(
                spec if isinstance(spec, str) else json.dumps(spec)
            )
        seen = {}

        class Chromium:
            async def launch_persistent_context(self, profile, **kw):
                seen.update(kw, profile=profile)
                return object()

        pw = type("PW", (), {"chromium": Chromium()})()
        asyncio.new_event_loop().run_until_complete(
            browser._launch(pw, args=["--window-position=-4000,-4000"])
        )
        return seen

    def test_absent_means_the_launch_is_unchanged(self, monkeypatch, tmp_path):
        seen = self._launch(monkeypatch, tmp_path, None)
        assert seen["ignore_default_args"] is not True
        assert "--remote-debugging-pipe" not in seen["args"]

    def test_bare_keeps_the_profile_its_cookies_and_named_switches(self, monkeypatch, tmp_path):
        seen = self._launch(
            monkeypatch, tmp_path,
            {"bare": True, "keep": ["--disable-features=ThirdPartyStoragePartitioning", "nope"]},
        )
        args = seen["args"]
        assert seen["ignore_default_args"] is True
        assert f"--user-data-dir={browser.profile_dir()}" in args
        assert "--remote-debugging-pipe" in args
        assert "--use-mock-keychain" in args and "--password-store=basic" in args
        assert "--disable-features=ThirdPartyStoragePartitioning" in args
        assert "nope" not in args and args[-1] == "about:blank"
        assert "--window-position=-4000,-4000" in args

    def test_a_broken_file_is_no_experiment(self, monkeypatch, tmp_path):
        for spec in ("{not json", {"bare": "yes"}):
            seen = self._launch(monkeypatch, tmp_path, spec)
            assert seen["ignore_default_args"] is not True

    def test_browser_status_says_when_it_is_on(self, monkeypatch, tmp_path):
        self._launch(monkeypatch, tmp_path, {"bare": True})
        monkeypatch.setattr(browser, "unavailable_reason", lambda: "")
        assert "launch experiment: ON" in browser.command("")
