"""Phase 3 tests: unified mail.db (sync, FTS5 search, leases, feedback),
shadow-gated Zone C actuation (`mailactor`), stale case closure, and zero-false-positive
backtest safety invariants."""

from __future__ import annotations

import json
import sqlite3

import pytest
from mail_fixtures import (
    DAY,
    OWNER,
    T0,
    FakeMailbox,
    ScriptedReader,
    gmail,
    verdict_json,
)
from test_mailwatch import run

from aish import (
    cli,
    mailactor,
    mailcases,
    maildb,
    mailindex,
    mailprefs,
    mailverdicts,
    mailview,
)


def _add_gmail_with_verdict(
    state_dir,
    gid: str,
    *,
    frm: str,
    subject: str,
    at: float,
    body: str = "Body text",
    labels: tuple[str, ...] = ("INBOX",),
    disposition: str = "surface",
    wanted: str = "nothing",
    kind: str = "notice",
    meaning: str = "Notice",
    suspicion: str = "none",
    sender_case: str = "consistent",
    gated: bool = False,
    auth: bool = True,
    attachments: tuple[str, ...] = (),
    in_reply_to: str = "",
    message_id: str = "",
    flags: list[dict] | None = None,
    keeper: bool = False,
    ending: str = "ok",
) -> mailindex.Header:
    msg = gmail(
        gid,
        frm=frm,
        to=OWNER,
        subject=subject,
        body=body,
        at=at,
        message_id=message_id or f"{gid}@msg.example",
        in_reply_to=in_reply_to,
        labels=labels,
        attachments=attachments,
        list_id="<list.example>" if gated else "",
    )
    parsed = mailindex.from_gmail(msg, frozenset({OWNER}))
    assert parsed is not None
    idx = mailindex.MailIndex(state_dir)
    idx.add(parsed.header, parsed.body)
    maildb.MailDB(state_dir).sync(
        index=idx,
        labels_by_digest={parsed.header.digest: labels},
    )
    rec = {
        "kind": "mail_verdict",
        "v": 2,
        "mail": parsed.header.digest,
        "provider_id": gid,
        "at": at,
        "at_source": "provider",
        "direction": "in",
        "model": "ollama:gemma4",
        "ending": "gated" if gated else ending,
        "gate": {
            "auth": {"authenticated": auth, "verdict": "dmarc=pass" if auth else "none"},
            "grade": {"grade": "known"},
            "flags": flags or [],
            "newsletter": {"gated": gated, "by": ["List-Id"] if gated else []},
        },
        "case_flags": {},
        "verdict": None
        if gated or ending != "ok"
        else {
            "disposition": disposition,
            "wanted": wanted,
            "kind": kind,
            "meaning": meaning,
            "deadline": "none",
            "suspicion": suspicion,
            "sender_case": sender_case,
        },
        "attachments": {"count": len(attachments), "names": list(attachments), "read": False},
        "keeper_clamped": (
            {"from": disposition, "to": "surface", "signals": ["case_key"], "cases": []}
            if keeper
            else None
        ),
        "recorded_at": at + 10,
    }
    mailverdicts.VerdictStore(state_dir).write(rec)
    return parsed.header


class TestMailDBSyncSearchAndLease:
    def test_sync_fts5_permissions_feedback_and_leases(self, tmp_path, capsys):
        h1 = _add_gmail_with_verdict(
            tmp_path,
            "m1",
            frm="billing@electric.example",
            subject="Electricity Invoice FV-100",
            body="Please pay 250 PLN for meter 100% reading.",
            at=T0,
            disposition="surface",
            wanted="pay",
            kind="invoice",
            meaning="Pay 250 PLN",
        )
        _add_gmail_with_verdict(
            tmp_path,
            "m2",
            frm="promo@shop.example",
            subject="Weekend deal 50% off",
            body="Flash sale ends tonight.",
            at=T0 + DAY,
            disposition="expire_after_grace",
            kind="newsletter",
        )
        # Owner correction feedback saved via mailprefs.
        p = mailprefs.plan(
            tmp_path,
            {"action": "add", "kind": "correction", "mail": h1.digest, "label": "needed_action"},
        )
        assert mailprefs.apply(tmp_path, p, source={"chat": "test"}, now=T0 + 20).ok

        db = maildb.MailDB(tmp_path)
        summary = db.sync()
        assert summary.messages == 2
        assert (db.path.stat().st_mode & 0o777) == 0o600
        assert (db.path.parent.stat().st_mode & 0o777) == 0o700

        hits = db.search("Pendolino? Electricity! FV")
        assert len(hits) == 1 and hits[0].digest == h1.digest

        fb = db.sender_feedback("billing@electric.example")
        assert fb.needed_action == 1
        assert fb.protected is True

        # Single-leader advisory lease prevents overlapping passes.
        assert db.acquire_lease("mailwatch", "worker-a", ttl_s=60.0, now=T0)
        assert not db.acquire_lease("mailwatch", "worker-b", ttl_s=60.0, now=T0 + 10)
        # Expired lease can be taken over safely.
        assert db.acquire_lease("mailwatch", "worker-b", ttl_s=60.0, now=T0 + 61)
        db.release_lease("mailwatch", "worker-b")

        # Lock errors never delete mail.db; genuine corruption auto-rebuilds.
        assert not maildb._is_corruption_error(sqlite3.OperationalError("database is locked"))
        assert maildb._is_corruption_error(
            sqlite3.DatabaseError("database disk image is malformed")
        )
        db.path.write_bytes(b"corrupt")
        assert db.sync().messages == 2

        # /mail search sanitises output cleanly.
        cli.show_mail("/mail search Electricity", tmp_path, now=T0 + DAY)
        out = capsys.readouterr().out
        assert "billing@electric.example" in out

        # Hostile strings in DB pass cleanly through clean() in mailview.search_lines.
        seen: list[str] = []
        lines = mailview.search_lines(
            tmp_path, "Electricity", clean=lambda s: (seen.append(s), "«c»")[1]
        )
        assert any("«c»" in text for _st, text in lines)
        assert seen


class TestMailActorSafetyAndShadow:
    def test_shadow_default_and_closed_allowlist(self, tmp_path, monkeypatch):
        now = T0 + 20 * DAY
        assert mailactor.actuation_enabled() is False

        h_exp = _add_gmail_with_verdict(
            tmp_path,
            "exp1",
            frm="alerts@carrier.example",
            subject="Your parcel was delivered 10 days ago",
            at=T0,
            disposition="expire_after_grace",
            kind="delivery confirmation",
        )
        h_star = _add_gmail_with_verdict(
            tmp_path,
            "star1",
            frm="alerts@carrier.example",
            subject="Starred expired notice",
            at=T0,
            labels=("INBOX", "STARRED"),
            disposition="expire_after_grace",
            kind="delivery confirmation",
        )
        h_need = _add_gmail_with_verdict(
            tmp_path,
            "need1",
            frm="vendor@service.example",
            subject="Invoice 42",
            at=T0 + 18 * DAY,
            disposition="archive",  # misclassified by Reader, wants pay!
            wanted="pay",
            kind="invoice",
        )
        h_att = _add_gmail_with_verdict(
            tmp_path,
            "att1",
            frm="store@shop.example",
            subject="Warranty card",
            at=T0,
            disposition="expire_after_grace",
            attachments=("warranty.pdf",),
        )
        h_arch = _add_gmail_with_verdict(
            tmp_path,
            "arch1",
            frm="news@updates.example",
            subject="Monthly newsletter",
            at=T0 + 10 * DAY,
            disposition="archive",
            gated=True,
        )

        # Shadow mode records dry-run proposals without invoking gws.
        res = mailactor.run_actuation(tmp_path, now=now)
        assert res.enabled is False
        assert res.executed == 0
        assert res.shadow > 0

        by_digest: dict[str, list[dict]] = {}
        for act in res.actions:
            by_digest.setdefault(act["digest"], []).append(act)

        assert any(a["action"] == "trash" for a in by_digest[h_exp.digest])
        assert not any(
            a["action"] in ("archive", "trash") for a in by_digest.get(h_star.digest, [])
        )
        assert not any(
            a["action"] in ("archive", "trash") for a in by_digest.get(h_need.digest, [])
        )
        assert not any(a["action"] == "trash" for a in by_digest.get(h_att.digest, []))
        assert any(a["action"] == "archive" for a in by_digest[h_arch.digest])
        assert (tmp_path / "mail" / mailactor.SHADOW_JSONL_NAME).is_file()

        # Closed GwsActor allowlist refuses send/delete unconditionally.
        calls: list[list[str]] = []

        def fake_runner(args, _env):
            calls.append(list(args))
            if args[:4] == ["gmail", "users", "labels", "list"]:
                return {"labels": []}
            if args[:4] == ["gmail", "users", "labels", "create"]:
                return {"id": "LBL_1"}
            return {"id": "ok"}

        actor = mailactor.GwsActor({}, runner=fake_runner)
        with pytest.raises(mailactor.ActionNotAllowed):
            actor._call(["gmail", "users", "messages", "send"])
        with pytest.raises(mailactor.ActionNotAllowed):
            actor._call(["gmail", "users", "messages", "delete"])

        # Drafts reject header injection in recipient, strip Subject CRLF, and never send.
        with pytest.raises(ValueError):
            actor.create_draft(
                to_addr="friend@example.com\r\nBcc: evil@attacker.example",
                subject="Hello",
                body_text="Nope",
            )
        draft_id = actor.create_draft(
            to_addr="friend@example.com",
            subject="Hello\r\nX-Test: injected",
            body_text="Draft body",
        )
        assert draft_id == "ok"
        assert calls[-1][:4] == ["gmail", "users", "drafts", "create"]

        # Opt-in live mode executes idempotently and never repeats acted digests.
        monkeypatch.setenv("AISH_MAIL_ACTUATE", "1")
        live = mailactor.run_actuation(tmp_path, actor=actor, now=now)
        assert live.enabled is True
        assert live.executed > 0
        repeat_clean = mailactor.run_actuation(tmp_path, actor=actor, now=now)
        assert repeat_clean.executed == 0
        # Even if stale INBOX labels are re-supplied, already_acted fails closed.
        repeat_stale = mailactor.run_actuation(
            tmp_path,
            actor=actor,
            now=now,
            labels_by_digest={
                h_exp.digest: ("INBOX",),
                h_arch.digest: ("INBOX",),
            },
        )
        assert repeat_stale.executed == 0
        assert repeat_stale.skipped > 0

    def test_stale_case_autoclose_respects_open_obligations(self, tmp_path):
        now = T0 + 45 * DAY
        h_old = _add_gmail_with_verdict(
            tmp_path,
            "old1",
            frm="orders@shop.example",
            subject="Order ORD-991",
            at=T0,
            disposition="archive",
        )
        h_open_pay = _add_gmail_with_verdict(
            tmp_path,
            "pay1",
            frm="billing@util.example",
            subject="Bill INV-222 due",
            at=T0,
            disposition="surface",
            wanted="pay",
        )
        store = mailcases.CaseStore(tmp_path)
        c_done = store.act(
            mailcases.CREATE, {"title": "Old completed order"}, by="test", now=T0
        )["case"]
        c_open = store.act(
            mailcases.CREATE, {"title": "Unpaid utility bill"}, by="test", now=T0
        )["case"]
        store.cases[c_done].mails.append((T0, h_old.digest))
        store._save(store.cases[c_done])
        store.cases[c_open].mails.append((T0, h_open_pay.digest))
        store._save(store.cases[c_open])

        cands = mailactor.plan_stale_case_closures(tmp_path, now=now, stale_days=30)
        cand_ids = {c["case"] for c in cands}
        assert c_done in cand_ids
        assert c_open not in cand_ids

        closed, _ = mailactor.close_stale_cases(tmp_path, now=now, stale_days=30, apply=True)
        assert closed == 1
        reloaded = mailcases.CaseStore(tmp_path)
        assert reloaded.cases[c_done].status == mailcases.CLOSED
        assert reloaded.cases[c_open].status == mailcases.OPEN

    def test_mailwatch_run_once_coordinates_and_respects_lease(self, tmp_path, capsys):
        box = FakeMailbox([
            gmail("g1", frm="promo@club.example", subject="Promo", at=T0, list_id="<promo.ex>")
        ])
        res = run(tmp_path, box, ScriptedReader(lambda b: verdict_json()))
        assert res.listed == 1
        assert maildb.db_path(tmp_path).is_file()

        cli.show_mail("/mail actions", tmp_path, now=T0 + 100)
        out = capsys.readouterr().out
        assert "shadow mode" in out


class TestMailActorBacktestSafety:
    def test_zero_destructive_actions_on_kept_owner_mail(self, tmp_path):
        now = T0 + 30 * DAY
        kept_digests: list[str] = []

        # 1. Replied conversation (even if Reader mis-tagged expire_after_grace) must never trash
        h_replied = _add_gmail_with_verdict(
            tmp_path,
            "rep1",
            frm="ania@friends.example",
            subject="Dinner?",
            at=T0,
            message_id="rep1@friends.example",
            disposition="expire_after_grace",
        )
        out_msg = gmail(
            "rep1_out",
            frm=OWNER,
            to="ania@friends.example",
            subject="Re: Dinner?",
            at=T0 + DAY,
            in_reply_to="rep1@friends.example",
            labels=("SENT",),
        )
        p_out = mailindex.from_gmail(out_msg, frozenset({OWNER}))
        assert p_out is not None
        mailindex.MailIndex(tmp_path).add(p_out.header, p_out.body)

        # 2. Starred mail marked expire_after_grace
        h_starred = _add_gmail_with_verdict(
            tmp_path,
            "st1",
            frm="vip@partner.example",
            subject="Contract",
            at=T0,
            labels=("INBOX", "STARRED"),
            disposition="expire_after_grace",
        )
        kept_digests.append(h_starred.digest)

        # 3. Keeper-clamped document email
        h_keeper = _add_gmail_with_verdict(
            tmp_path,
            "kp1",
            frm="bank@bank.example",
            subject="Statement",
            at=T0,
            disposition="archive",
            attachments=("statement.pdf",),
            keeper=True,
        )
        kept_digests.append(h_keeper.digest)

        # 4. Protected by owner needed_action correction
        h_corr = _add_gmail_with_verdict(
            tmp_path,
            "co1",
            frm="team@client.example",
            subject="Followup",
            at=T0,
            disposition="expire_after_grace",
        )
        kept_digests.append(h_corr.digest)
        pref = mailprefs.plan(
            tmp_path,
            {
                "action": "add",
                "kind": "correction",
                "mail": h_corr.digest,
                "label": "needed_action",
            },
        )
        assert mailprefs.apply(tmp_path, pref, source={"chat": "test"}, now=T0 + 5).ok

        # 5. Legitimate disposable expired confirmation past grace window
        h_disp = _add_gmail_with_verdict(
            tmp_path,
            "ok_exp",
            frm="noreply@courier.example",
            subject="Parcel picked up",
            at=T0,
            disposition="expire_after_grace",
            kind="delivery confirmation",
        )

        # Unlabelled offline mail fails closed (no archive/trash).
        h_unlabeled = _add_gmail_with_verdict(
            tmp_path,
            "unlab1",
            frm="noreply@other.example",
            subject="Unknown labels",
            at=T0,
            labels=(),
            disposition="expire_after_grace",
        )

        planned = mailactor.plan_actions(tmp_path, now=now)
        destructive = {
            a.digest: a.action for a in planned if a.action in ("archive", "trash")
        }
        assert destructive.get(h_replied.digest) != "trash"
        for d in kept_digests:
            assert d not in destructive, f"destructive action planned on kept digest {d}"
        assert destructive.get(h_disp.digest) == "trash"
        assert h_unlabeled.digest not in destructive

        # CLI --plan returns valid JSON in shadow mode cleanly
        assert json.dumps([mailactor.asdict(a) for a in planned])


class TestPhase3AdversarialHardening:
    def test_live_label_abort_shadow_dedup_and_readonly_view(self, tmp_path, monkeypatch):
        now = T0 + 25 * DAY
        # Missing mail.db stays missing when mailview.search_lines runs.
        assert not maildb.db_path(tmp_path).is_file()
        missing_lines = mailview.search_lines(tmp_path, "anything", clean=lambda s: s)
        assert "not been built yet" in missing_lines[0][1]
        assert not maildb.db_path(tmp_path).is_file()

        h = _add_gmail_with_verdict(
            tmp_path,
            "live1",
            frm="alerts@carrier.example",
            subject="Delivered weeks ago",
            at=T0,
            disposition="expire_after_grace",
            kind="delivery confirmation",
        )
        # Shadow repeat ticks deduplicate identical proposals (label + trash).
        first = mailactor.run_actuation(tmp_path, now=now)
        second = mailactor.run_actuation(tmp_path, now=now + 60)
        assert first.shadow == 2
        assert second.shadow == 0
        assert second.skipped == 2

        # Quarantine corrupt mail.db and verify shadow-actions.jsonl replays on sync.
        db = maildb.MailDB(tmp_path)
        db.path.write_bytes(b"corrupt")
        assert db.sync().messages == 1
        assert list((tmp_path / "mail").glob("mail.db.corrupt.*"))
        assert db.recent_actions(limit=10)

        # Live label refresh aborts mutation if Gmail now reports STARRED.
        monkeypatch.setenv("AISH_MAIL_ACTUATE", "1")
        calls: list[list[str]] = []

        def star_runner(args, _env):
            calls.append(list(args))
            if args[:4] == ["gmail", "users", "messages", "get"]:
                return {"id": "live1", "labelIds": ["INBOX", "STARRED"]}
            return {"id": "ok"}

        actor = mailactor.GwsActor({}, runner=star_runner)
        live = mailactor.run_actuation(
            tmp_path,
            actor=actor,
            now=now,
            labels_by_digest={h.digest: ("INBOX",)},
        )
        assert not any(a["action"] == "trash" and a["executed"] for a in live.actions)
        assert any(a["status"] == "aborted_live_guard" for a in live.actions)
        assert not any(c[:4] == ["gmail", "users", "messages", "trash"] for c in calls)
        assert "STARRED" in db.labels_map().get(h.digest, ())

    def test_stale_autoclose_fences_and_pass_lock_reentrancy(self, tmp_path, monkeypatch):
        now = T0 + 90 * DAY
        # AISH_MAIL_AUTOCLOSE_STALE=1 without AISH_MAIL_ACTUATE=1 must stay disabled.
        monkeypatch.setenv("AISH_MAIL_AUTOCLOSE_STALE", "1")
        monkeypatch.delenv("AISH_MAIL_ACTUATE", raising=False)
        assert mailactor.stale_autoclose_enabled() is False

        h_old_pay = _add_gmail_with_verdict(
            tmp_path,
            "oldpay",
            frm="billing@old.example",
            subject="Old unpaid invoice",
            at=T0,
            disposition="surface",
            wanted="pay",
        )
        h_done = _add_gmail_with_verdict(
            tmp_path,
            "done_old",
            frm="news@done.example",
            subject="Old closed newsletter",
            at=T0,
            disposition="archive",
            gated=True,
        )
        store = mailcases.CaseStore(tmp_path)
        c_old_pay = store.act(
            mailcases.CREATE, {"title": "Old pay >60d"}, by="test", now=T0
        )["case"]
        c_remind = store.act(
            mailcases.CREATE, {"title": "Remind case"}, by="test", now=T0
        )["case"]
        c_stale = store.act(
            mailcases.CREATE, {"title": "Actually stale"}, by="test", now=T0
        )["case"]
        store.cases[c_old_pay].mails.append((T0, h_old_pay.digest))
        store._save(store.cases[c_old_pay])
        store.cases[c_remind].mails.append((T0, h_done.digest))
        store._save(store.cases[c_remind])
        store.cases[c_stale].mails.append((T0, h_done.digest))
        store._save(store.cases[c_stale])

        rem = mailprefs.plan(
            tmp_path,
            {
                "action": "add",
                "kind": "remind",
                "case": c_remind,
                "due": "2099-01-01",
                "note": "keep open",
            },
        )
        assert mailprefs.apply(tmp_path, rem, source={"chat": "test"}, now=T0 + 5).ok

        cands = mailactor.plan_stale_case_closures(tmp_path, now=now, stale_days=30)
        cand_ids = {c["case"] for c in cands}
        assert c_old_pay not in cand_ids
        assert c_remind not in cand_ids
        assert c_stale in cand_ids

        # run_actuation(..., execute=False) (shadow) never closes cases even with AUTOCLOSE=1.
        shadow_run = mailactor.run_actuation(tmp_path, now=now, execute=False)
        assert shadow_run.stale_closed == 0
        assert shadow_run.stale_shadow >= 1
        assert mailcases.CaseStore(tmp_path).cases[c_stale].status == mailcases.OPEN

        # Re-entrant holds_lock=True succeeds inside pass_lock without deadlock.
        with mailwatch_lock(tmp_path):
            closed_live, _ = mailactor.close_stale_cases(
                tmp_path, now=now, stale_days=30, apply=True, holds_lock=True
            )
            assert closed_live == 1

        # stale_auto closure must never release keeper clamps for mailactor.
        h_keeper = _add_gmail_with_verdict(
            tmp_path,
            "keep_stale",
            frm="acct@vendor.example",
            subject="Statement",
            at=T0,
            disposition="archive",
            keeper=True,
        )
        store2 = mailcases.CaseStore(tmp_path)
        store2.cases[c_stale].mails.append((T0, h_keeper.digest))
        store2._save(store2.cases[c_stale])
        planned = mailactor.plan_actions(tmp_path, now=now)
        assert not any(
            a.digest == h_keeper.digest and a.action in ("archive", "trash") for a in planned
        )

    def test_auth_subdomain_untrust_pref_delete_and_gated_attachment(self, tmp_path):
        now = T0 + 25 * DAY
        # 1. Unauthenticated mail never trashed/archived
        h_unauth = _add_gmail_with_verdict(
            tmp_path,
            "unauth1",
            frm="spoof@carrier.example",
            subject="Delivered",
            at=T0,
            disposition="expire_after_grace",
            auth=False,
        )
        # 2. Gated newsletter WITH attachment never trashed/archived
        h_g_att = _add_gmail_with_verdict(
            tmp_path,
            "gatt1",
            frm="news@digest.example",
            subject="Monthly PDF",
            at=T0,
            gated=True,
            attachments=("issue.pdf",),
        )
        # 3. Important domain matches subdomain sender (mail.bank.example matches bank.example)
        h_sub = _add_gmail_with_verdict(
            tmp_path,
            "sub1",
            frm="alerts@mail.bank.example",
            subject="Notice",
            at=T0,
            disposition="expire_after_grace",
        )
        imp = mailprefs.plan(
            tmp_path,
            {"action": "add", "kind": "important", "domain": "bank.example", "meaning": "anything"},
        )
        r_imp = mailprefs.apply(tmp_path, imp, source={"chat": "test"}, now=T0 + 1)
        assert r_imp.ok

        # 4. Deleted preference no longer protects sender
        h_tmp = _add_gmail_with_verdict(
            tmp_path,
            "tmp1",
            frm="temp@ephemeral.example",
            subject="Temp",
            at=T0,
            disposition="expire_after_grace",
        )
        p_tmp = mailprefs.plan(
            tmp_path,
            {
                "action": "add",
                "kind": "correction",
                "mail": h_tmp.digest,
                "label": "needed_action",
            },
        )
        r_tmp = mailprefs.apply(tmp_path, p_tmp, source={"chat": "test"}, now=T0 + 2)
        assert r_tmp.ok
        maildb.MailDB(tmp_path).sync()
        assert maildb.MailDB(tmp_path).sender_feedback("temp@ephemeral.example").protected is True

        p_del = mailprefs.plan(tmp_path, {"action": "remove", "id": r_tmp.pref_id})
        assert mailprefs.apply(tmp_path, p_del, source={"chat": "test"}, now=T0 + 3).ok
        maildb.MailDB(tmp_path).sync()
        assert maildb.MailDB(tmp_path).sender_feedback("temp@ephemeral.example").protected is False

        # 5. Trust followed by untrust revokes trusted_on_case
        cid = mailcases.CaseStore(tmp_path).act(
            mailcases.CREATE, {"title": "T"}, by="test", now=T0
        )["case"]
        mailcases.CaseStore(tmp_path).act(
            mailcases.TRUST,
            {"case": cid, "address": "partner@firm.example"},
            by="test",
            now=T0 + 1,
        )
        mailcases.CaseStore(tmp_path).act(
            mailcases.UNTRUST,
            {"case": cid, "address": "partner@firm.example"},
            by="test",
            now=T0 + 2,
        )
        maildb.MailDB(tmp_path).sync()
        fb_partner = maildb.MailDB(tmp_path).sender_feedback("partner@firm.example")
        assert fb_partner.trusted_on_case is False

        planned = mailactor.plan_actions(tmp_path, now=now)
        destructive = {a.digest: a.action for a in planned if a.action in ("archive", "trash")}
        assert h_unauth.digest not in destructive
        assert h_g_att.digest not in destructive
        assert h_sub.digest not in destructive
        assert destructive.get(h_tmp.digest) == "trash"

    def test_backdated_date_header_cannot_bypass_trash_grace_and_overdue_reminders_stay_open(
        self, tmp_path
    ):
        # 1. Non-provider mail with a backdated Date header 30 days ago but first_seen 1h ago
        #    must NOT be planned for Trash (`TRASH_MIN_AGE_DAYS`).
        now = T0 + 35 * DAY
        backdated = _add_gmail_with_verdict(
            tmp_path,
            "backdated1",
            frm="promo@brand.example",
            subject="Backdated Newsletter",
            at=T0,
            disposition="expire_after_grace",
        )
        # Rewrite header as non-provider (`date_header`) and record verdict first_seen
        # at now - 3600.
        h_path = mailindex.header_path(tmp_path, backdated.digest)
        raw_h = json.loads(h_path.read_text())
        raw_h["at_source"] = "date_header"
        h_path.write_text(json.dumps(raw_h))
        v_path = mailverdicts.VerdictStore(tmp_path)._path(backdated.digest)
        raw_v = json.loads(v_path.read_text())
        for rec in raw_v["by_model"].values():
            rec["recorded_at"] = now - 3600
        v_path.write_text(json.dumps(raw_v))

        planned = mailactor.plan_actions(tmp_path, now=now)
        assert not any(
            a.digest == backdated.digest and a.action == "trash" for a in planned
        )

        # 2. Case with overdue reminder OR amountless pay mail never auto-closes as stale.
        store = mailcases.CaseStore(tmp_path)
        c_overdue = store.act(mailcases.CREATE, {"title": "Overdue"}, by="test", now=T0)["case"]
        store.cases[c_overdue].reminders.append(
            {"at": T0, "due": "2020-01-01", "text": "Follow up"}
        )
        store._save(store.cases[c_overdue])

        h_pay_no_amt = _add_gmail_with_verdict(
            tmp_path,
            "paynoamt",
            frm="utility@billing.example",
            subject="Bill ready",
            at=T0,
            wanted="pay",
            disposition="surface",
        )
        c_pay = store.act(mailcases.CREATE, {"title": "Amountless bill"}, by="test", now=T0)["case"]
        store.cases[c_pay].mails.append((T0, h_pay_no_amt.digest))
        store._save(store.cases[c_pay])

        cands = {
            c["case"]
            for c in mailactor.plan_stale_case_closures(tmp_path, now=now, stale_days=10)
        }
        assert c_overdue not in cands
        assert c_pay not in cands


def mailwatch_lock(state_dir):
    from aish import mailwatch

    return mailwatch.pass_lock(state_dir)
