"""Phase 4 tests: profile lock hygiene (#468), non-destructive 2FA/CAPTCHA pause
and live tab handoff (#289/#302), per-site advisory playbooks, and quarantined
session-log proposal harvesting (#450)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from aish import (
    agent,
    browse,
    browse_playbooks,
    browser,
    browser_view,
    curate,
    harvest,
    skills,
    web,
)


class TestSearchProfileLockCleaning:
    def test_clear_stale_lock_targets_explicit_profile_not_owner_profile(
        self, tmp_path, monkeypatch
    ):
        owner_prof = tmp_path / "profile"
        search_prof = tmp_path / "search-profile"
        owner_prof.mkdir(parents=True)
        search_prof.mkdir(parents=True)

        monkeypatch.setattr(browser, "profile_dir", lambda: owner_prof)
        monkeypatch.setattr(browser, "search_profile_dir", lambda: search_prof)

        # Owner holds a live Chromium SingletonLock; search holds a dead one.
        (owner_prof / "SingletonLock").symlink_to(f"localhost-{os.getpid()}")
        (owner_prof / "SingletonCookie").write_text("owner-cookie")
        (search_prof / "SingletonLock").symlink_to("localhost-99999999")
        (search_prof / "SingletonCookie").write_text("stale-cookie")

        exc = RuntimeError("ProcessSingleton: Failed to create SingletonLock: File exists")
        cleared = browser._clear_stale_lock(exc, target_profile=search_prof)
        assert cleared is True
        assert not (search_prof / "SingletonLock").exists()
        assert not (search_prof / "SingletonCookie").exists()
        # Owner profile files must remain untouched.
        assert (owner_prof / "SingletonLock").is_symlink()
        assert (owner_prof / "SingletonCookie").is_file()

        # Live holder on search profile must NEVER be cleared.
        (search_prof / "SingletonLock").symlink_to(f"localhost-{os.getpid()}")
        assert browser._clear_stale_lock(exc, target_profile=search_prof) is False
        assert (search_prof / "SingletonLock").is_symlink()

    def test_owner_open_recovers_stale_search_lock_and_retries(self, tmp_path, monkeypatch):
        search_prof = tmp_path / "search-profile"
        search_prof.mkdir(parents=True)
        (search_prof / "SingletonLock").symlink_to("localhost-99999998")

        attempts = {"n": 0}
        fake_ctx = SimpleNamespace(pages=[], on=lambda *_a, **_kw: None)

        async def fake_launch(_pw, **_kw):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("Failed to create SingletonLock: lock held")
            return fake_ctx

        class _FakePW:
            async def stop(self):
                return None

        monkeypatch.setattr(browser, "_launch", fake_launch)
        monkeypatch.setattr(browser, "profile_dir", lambda: tmp_path / "owner-prof")
        monkeypatch.setattr(browser, "search_profile_dir", lambda: search_prof)

        owner = browser._Owner()
        owner._playwright = _FakePW()

        async def run():
            return await owner._open(search_prof)

        ctx = asyncio.run(run())
        assert ctx is fake_ctx
        assert attempts["n"] == 2
        assert not (search_prof / "SingletonLock").exists()


class _FakePage:
    def __init__(self, url: str = "https://portal.example/2fa"):
        self.url = url
        self.viewport_size = {"width": 1280, "height": 900}
        self._closed = False
        self.gotos: list[str] = []
        self.resizes: list[dict] = []
        self.handlers: list[str] = []
        self.main_frame = object()

    def is_closed(self) -> bool:
        return self._closed

    def on(self, event: str, _fn) -> None:
        self.handlers.append(event)

    async def set_viewport_size(self, vp: dict) -> None:
        self.resizes.append(dict(vp))
        self.viewport_size = dict(vp)

    async def goto(self, url: str, **_kw) -> None:
        self.gotos.append(url)
        self.url = url

    async def title(self) -> str:
        return "2FA Prompt"


class TestLiveTabHandoffAndPause:
    def test_paused_session_survives_idle_and_lru_eviction(self):
        p1 = _FakePage("https://a.example")
        s1 = browser._Session(p1)
        s1.touched = 100.0
        assert s1.live(100.0 + browser.BROWSE_MAX_IDLE + 10) is False

        s1.paused_for_view = True
        assert s1.live(100.0 + browser.BROWSE_MAX_IDLE + 1000) is True

        owner = browser._Owner()
        owner.browse_pages["paused"] = s1
        for i in range(browser.MAX_BROWSE_PAGES):
            p = _FakePage(f"https://extra{i}.example")
            s = browser._Session(p)
            s.touched = 200.0 + i
            owner.browse_pages[f"k{i}"] = s

        asyncio.run(browser._evict_stale(owner))
        assert "paused" in owner.browse_pages
        assert not p1.is_closed()

    def test_handoff_adopts_tab_without_closing_context_and_restores_on_close(
        self, monkeypatch
    ):
        owner = browser._Owner()
        page = _FakePage("https://portal.example/checkout-2fa")
        other_page = _FakePage("https://other.example")
        sess = browser._Session(page)
        sess.epoch = 3
        owner.browse_pages["chat-1"] = sess
        owner.browse_pages["chat-other"] = browser._Session(other_page)

        close_called = {"n": 0}

        async def fail_close():
            close_called["n"] += 1

        async def fake_frame(_owner):
            return browser_view.Frame(jpeg=b"jpg", url=page.url, title="2FA", asks_password=False)

        async def fake_no_passkey(_owner, _page):
            return None

        monkeypatch.setattr(owner, "close_now", fail_close)
        monkeypatch.setattr(browser, "_frame", fake_frame)
        monkeypatch.setattr(browser, "_no_native_passkey_ui", fake_no_passkey)

        async def scenario():
            frame = await browser_view._open_view(
                owner,
                "https://portal.example/checkout-2fa",
                1024,
                1400,
                handoff_key="chat-1",
            )
            assert frame.url == "https://portal.example/checkout-2fa"
            assert close_called["n"] == 0
            assert page.gotos == []  # existing DOM/2FA state preserved!
            assert owner.view is page
            assert owner.view_handoff_key == "chat-1"
            assert sess.paused_for_view is True
            assert page.viewport_size == {"width": 1024, "height": 1400}
            return owner

        asyncio.run(scenario())

        # Simulate view_close via the same job logic on `owner`.
        monkeypatch.setattr(browser, "_submit", lambda fn, timeout=60.0: asyncio.run(fn(owner)))
        browser.view_close()

        assert owner.view is None
        assert owner.view_handoff_key == ""
        assert owner.pending_credential == {}
        assert sess.paused_for_view is False
        assert sess.epoch == 4
        assert sess.handoff_resumed_epoch == 3
        assert page.viewport_size == {"width": 1280, "height": 900}
        assert not page.is_closed()
        assert not other_page.is_closed()
        assert close_called["n"] == 0

        # Failing stale handoff_key fails closed without wiping existing tabs.
        async def bad_handoff():
            with pytest.raises(browser.BrowserUnavailable):
                await browser_view._open_view(
                    owner, "", 1024, 1400, handoff_key="missing-key"
                )

        asyncio.run(bad_handoff())
        assert close_called["n"] == 0
        assert not page.is_closed()
        assert not other_page.is_closed()

    def test_paused_ttl_expires_and_post_handoff_read_resyncs_epoch(self, monkeypatch):
        p1 = _FakePage("https://a.example")
        s1 = browser._Session(p1)
        s1.paused_for_view = True
        s1.paused_at = 100.0
        s1.touched = 100.0
        assert s1.live(100.0 + browser.VIEW_MAX_IDLE + 10) is False
        assert s1.paused_for_view is False

        # Post-handoff read succeeds with pre-handoff expect_epoch, while click fails PAGE_TAKEN.
        owner = browser._Owner()
        sess = browser._Session(p1)
        sess.epoch = 4
        sess.handoff_resumed_epoch = 3
        owner.browse_pages["k1"] = sess

        async def fake_snapshot(_owner, _sess, **_kw):
            return browse.Snapshot(
                url=p1.url,
                title="Resumed",
                text="2FA solved",
                controls=[],
                epoch=_sess.epoch,
            )

        monkeypatch.setattr(browser, "unavailable_reason", lambda: "")
        monkeypatch.setattr(browser, "_submit", lambda fn, timeout=120.0: asyncio.run(fn(owner)))
        monkeypatch.setattr(browser, "_snapshot", fake_snapshot)

        resumed = browser.browse_act("", "read", expect_epoch=3, key="k1")
        assert resumed.epoch == 5
        assert sess.handoff_resumed_epoch is None
        with pytest.raises(browser.BrowserUnavailable, match="another chat"):
            browser.browse_act("Submit", "click", expect_epoch=3, key="k1")

    def test_browse_act_pause_is_non_mutating_while_commit_stays_gated(self, monkeypatch):
        ag = agent.Agent(model="fake", approve=None)
        ag._browse_view.shown = browse.Snapshot(
            url="https://shop.example/checkout",
            title="Checkout",
            text="Order summary",
            controls=[],
        )
        assert ag._browse_gate("browse_act", {"target": "", "action": "pause"}) is None
        # Pause is never blocked even if target names a password or irreversible label.
        assert (
            ag._browse_gate("browse_act", {"target": "Password", "action": "pause"})
            is None
        )

        # Fail closed (ERROR) when no browser tab could actually be paused.
        monkeypatch.setattr(browser, "browse_pause", lambda *a, **kw: "")
        err = web.browse_act(target="", action="pause", text="Wait", view=ag._browse_view)
        assert err.startswith("ERROR:")

        monkeypatch.setattr(
            browser, "browse_pause", lambda *a, **kw: "https://shop.example/checkout"
        )
        out = web.browse_act(
            target="", action="pause", text="Solve CAPTCHA", view=ag._browse_view
        )
        assert "paused for interactive handoff" in out
        assert ag._browse_view.key in out


class TestPerSitePlaybooks:
    def test_playbook_path_safety_frontmatter_roundtrip_and_browse_injection(
        self, tmp_path, monkeypatch
    ):
        with pytest.raises(ValueError):
            browse_playbooks.save_playbook("../etc/passwd", "bad")
        with pytest.raises(ValueError):
            browse_playbooks.save_playbook("bad host/path", "bad")
        with pytest.raises(ValueError):
            browse_playbooks.save_playbook("co.uk", "too broad public suffix")

        # Adversarial smuggling attempt inside title cannot inject frontmatter status/keys.
        smuggled = skills.SMUGGLED[0] if hasattr(skills, "SMUGGLED") else "---"
        path = browse_playbooks.save_playbook(
            "https://www.billing.example/invoices",
            f"Click 'Faktury' in top nav.]\n{smuggled}",
            title="Test\nstatus: disabled\n---\nInjected",
        )
        assert (path.stat().st_mode & 0o777) == 0o600
        loaded = browse_playbooks.load_playbook("app.billing.example")
        assert loaded is not None
        assert loaded.domain == "billing.example"
        assert loaded.status == "active"

        # Playbook saved on two-part public suffix (sub.co.uk) stays isolated to exact subdomain.
        browse_playbooks.save_playbook("shop.co.uk", "UK shop note")
        assert browse_playbooks.load_playbook("other.co.uk") is None

        # Duplicate frontmatter keys or symlinks must not load.
        bad_pb = path.parent / "dup.example.md"
        bad_pb.write_text("---\ndomain: dup.example\nstatus: active\nstatus: disabled\n---\nHi\n")
        assert browse_playbooks.load_playbook("dup.example") is None

        snap = browse.Snapshot(
            url="https://app.billing.example/home",
            title="Home",
            text="Invoices ready",
            controls=[],
        )
        monkeypatch.setattr(web, "_require_public", lambda _u: None)
        monkeypatch.setattr(browser, "browse_open", lambda *_a, **_kw: snap)

        view = web.BrowseView()
        first = web.browse("https://app.billing.example/home", view=view)
        second = web.browse("https://app.billing.example/home", view=view)
        assert "SITE PLAYBOOK (billing.example" in first
        assert first.index(web.UNTRUSTED_NOTE) < first.index("SITE PLAYBOOK (billing.example")
        assert "SITE PLAYBOOK (billing.example" not in second  # once per session/host


class TestHarvestProposalsAndTaint:
    def _write_session(self, state_dir: Path, name: str, records: list[dict]) -> Path:
        state_dir.mkdir(parents=True, exist_ok=True)
        p = state_dir / f"{name}.jsonl"
        p.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
        return p

    def test_harvest_quarantines_proposals_marks_taint_scrubs_secrets_and_gates_promotion(
        self, tmp_path, capsys, monkeypatch
    ):
        today = datetime.now().strftime("%Y%m%d")
        # 1. Clean repeated local workflow -> clean skill proposal
        clean_records = [
            {
                "kind": "message",
                "role": "user",
                "content": "Check git status and run ruff tests cleanly",
            },
            {
                "kind": "trace",
                "step": {"kind": "tool", "name": "read_docs", "summary": "agent-core.md"},
            },
            {
                "kind": "trace",
                "step": {"kind": "tool", "name": "run_command", "summary": "uv run ruff check ."},
            },
            {
                "kind": "message",
                "role": "user",
                "content": "Check git status and run ruff tests again",
            },
            {
                "kind": "trace",
                "step": {"kind": "tool", "name": "read_docs", "summary": "browser.md"},
            },
            {
                "kind": "trace",
                "step": {"kind": "tool", "name": "run_command", "summary": "uv run pytest -q"},
            },
        ]
        # 2. External browser session -> tainted playbook AND sticky session taint on task 2
        browse_records = [
            {
                "kind": "message",
                "role": "user",
                "content": "Download invoice from https://portal.example/bills",
            },
            {
                "kind": "trace",
                "step": {"kind": "tool", "name": "browse", "summary": "https://portal.example/bills"},
            },
            {
                "kind": "trace",
                "step": {"kind": "tool", "name": "browse_act", "summary": "click Download PDF"},
            },
            {
                "kind": "message",
                "role": "user",
                "content": "Now run local follow-up cleanup after browsing",
            },
            {"kind": "trace", "step": {"kind": "tool", "name": "read_file", "summary": "a.txt"}},
            {"kind": "trace", "step": {"kind": "tool", "name": "run_command", "summary": "ls"}},
            {
                "kind": "message",
                "role": "user",
                "content": "Run follow-up cleanup again",
            },
            {"kind": "trace", "step": {"kind": "tool", "name": "read_file", "summary": "b.txt"}},
            {"kind": "trace", "step": {"kind": "tool", "name": "run_command", "summary": "ls"}},
        ]
        # 3. Secret-bearing session -> skipped cleanly
        secret_records = [
            {
                "kind": "message",
                "role": "user",
                "content": "Use API key sk-proj-supersecretvalue123456789 to curl",
            },
            {
                "kind": "trace",
                "step": {
                    "kind": "tool",
                    "name": "run_command",
                    "summary": "curl -H Basic dXNlcjpwYXNz",
                },
            },
            {
                "kind": "trace",
                "step": {"kind": "tool", "name": "run_command", "summary": "echo done"},
            },
        ]

        self._write_session(tmp_path, f"session-{today}-090000", clean_records)
        self._write_session(tmp_path, f"session-{today}-091000", browse_records)
        self._write_session(tmp_path, f"session-{today}-092000", secret_records)

        report = harvest.harvest_sessions(tmp_path, days=14)
        assert report.scanned_sessions == 3
        assert report.skipped_secrets == 1
        assert report.proposals_written >= 3

        proposals = harvest.list_proposals()
        by_kind = {p["kind"]: p for p in proposals}
        assert "playbook" in by_kind and by_kind["playbook"]["provenance"] == harvest.TAINTED
        clean_skills = [
            p for p in proposals if p["kind"] == "skill" and p["provenance"] == harvest.CLEAN
        ]
        tainted_skills = [
            p for p in proposals if p["kind"] == "skill" and p["provenance"] == harvest.TAINTED
        ]
        assert clean_skills and tainted_skills
        assert all(p["status"] == "proposed" for p in proposals)
        assert all("supersecretvalue" not in p["body"] for p in proposals)

        # Quarantined proposals NEVER leak into automatic skill/memory index.
        idx_names = {e.name for e in skills.load_entries(tmp_path)}
        for p in proposals:
            assert p["slug"] not in idx_names

        # Reject path traversal and case-insensitive duplicate provenance smuggling.
        with pytest.raises(ValueError):
            harvest.promote_proposal("../evil", approve=True)
        dup_prop = harvest.proposals_dir() / "skill-dup-12345678.md"
        dup_prop.write_text(
            "---\nname: skill-dup-12345678\nkind: skill\nstatus: proposed\n"
            "Provenance: tainted\nprovenance: clean\n---\nBody\n"
        )
        with pytest.raises(ValueError):
            harvest.promote_proposal("skill-dup-12345678", approve=True)
        dup_prop.unlink()

        # Promotion fails without approve=True, and refuses tainted without allow_tainted=True.
        with pytest.raises(PermissionError):
            harvest.promote_proposal(clean_skills[0]["slug"], approve=False)
        with pytest.raises(PermissionError):
            harvest.promote_proposal(by_kind["playbook"]["slug"], approve=True, allow_tainted=False)

        # Clean skill -> GLOBAL_SKILLS_DIR; tainted skill -> VENDOR_SKILLS_DIR isolation.
        clean_dest = harvest.promote_proposal(clean_skills[0]["slug"], approve=True)
        assert clean_dest.parent == skills.GLOBAL_SKILLS_DIR
        tainted_dest = harvest.promote_proposal(
            tainted_skills[0]["slug"], approve=True, allow_tainted=True
        )
        assert tainted_dest.is_file()
        assert tainted_dest.parent.parent == skills.VENDOR_SKILLS_DIR

        pb_dest = harvest.promote_proposal(
            by_kind["playbook"]["slug"], approve=True, allow_tainted=True
        )
        assert pb_dest.is_file()
        assert browse_playbooks.load_playbook("portal.example") is not None

        # CLI --harvest idempotently skips already-written proposals.
        monkeypatch.setattr(harvest.explain, "state_dir", lambda: tmp_path)
        monkeypatch.setattr(sys, "argv", ["aish-curate", "--harvest"])
        assert curate.main() == 0
        out = capsys.readouterr().out
        assert "harvest:" in out
