"""Phase 2 tests: derived SQLite context index, freshness, supersession,
recall archive taint (#465), pinned cut visibility (#442), /compact (#427),
and read-only /memory HTTP endpoints."""

from __future__ import annotations

import json
import os
from datetime import date, timedelta

import pytest
from starlette.testclient import TestClient
from test_agent import make_agent, model_says

from aish import compaction, context_index, entities, server, skills
from aish.session import SessionLog


class TestContextIndex:
    def test_sync_incremental_fts_freshness_and_corrupt_recovery(self, tmp_path, monkeypatch):
        mem_dir = tmp_path / "memory"
        skill_dir = tmp_path / "skills"
        vendor_dir = tmp_path / "vendor-skills"
        ent_dir = tmp_path / "entities"
        monkeypatch.setattr(skills, "GLOBAL_MEMORY_DIR", mem_dir)
        monkeypatch.setattr(skills, "GLOBAL_SKILLS_DIR", skill_dir)
        monkeypatch.setattr(skills, "VENDOR_SKILLS_DIR", vendor_dir)
        monkeypatch.setattr(entities, "knowledge_root", lambda: ent_dir)

        today = date(2026, 12, 14)
        skills.save_memory(
            "User prefers train over plane for Warsaw trips",
            mem_dir,
            name="warsaw-transit",
            keywords="travel, train",
            cwd=str(tmp_path),
            verified="2026-12-10",
        )
        # Old stale entry (>90 days without update/verification).
        old_path = mem_dir / "old-cafe.md"
        old_path.write_text(
            "---\nname: old-cafe\ndescription: Favorite coffee spot near station\n"
            "updated: 2026-01-01\n---\n",
            encoding="utf-8",
        )
        # Pinned standing rule.
        skills.save_memory(
            "Never book refundable rooms without breakfast",
            mem_dir,
            name="hotel-rule",
            pinned=True,
            cwd=str(tmp_path),
        )
        # Expiring soon memory.
        soon = (today + timedelta(days=3)).isoformat()
        skills.save_memory(
            "Temporary Paris pass expires soon",
            mem_dir,
            name="paris-pass",
            expires=soon,
            cwd=str(tmp_path),
        )
        # Skill + entity.
        (skill_dir / "pack").mkdir(parents=True)
        (skill_dir / "pack" / "SKILL.md").write_text(
            "---\nname: pack\ndescription: Packing checklist\n---\nStep 1\n",
            encoding="utf-8",
        )
        (ent_dir / "people").mkdir(parents=True)
        (ent_dir / "people" / "anna-kowalska.md").write_text(
            "---\nname: Anna Kowalska\ndescription: Designer in Krakow\n---\n"
            "## From him\n- Architect\n",
            encoding="utf-8",
        )

        db_path = tmp_path / "state" / "context.db"
        idx = context_index.ContextIndex(db_path)
        stats = idx.sync(str(tmp_path), today=today)
        assert stats.total == 6
        assert stats.updated == 6
        assert (db_path.stat().st_mode & 0o777) == 0o600
        assert (db_path.parent.stat().st_mode & 0o777) == 0o700

        # Second sync with unchanged files is an O(1) no-op.
        stats2 = idx.sync(str(tmp_path), today=today)
        assert stats2.updated == 0
        assert stats2.removed == 0

        # External Markdown edit (simulating Obsidian/editor edit) syncs incrementally.
        (mem_dir / "warsaw-transit.md").write_text(
            "---\nname: warsaw-transit\ndescription: User takes Pendolino train to Warsaw\n"
            "verified: 2026-12-14\n---\nUpdated manually\n",
            encoding="utf-8",
        )
        stats3 = idx.sync(str(tmp_path), today=today)
        assert stats3.updated == 1

        hits = idx.search("Pendolino Warsaw! (test)?", limit=10)
        assert any(h.slug == "warsaw-transit" for h in hits)
        stale_rows = idx.list_entries(filter_mode="stale")
        stale_slugs = {r.slug for r in stale_rows}
        assert "old-cafe" in stale_slugs
        assert "paris-pass" in stale_slugs
        assert "hotel-rule" not in stale_slugs

        counts = idx.summary()
        assert counts["pinned"] == 1
        assert counts["skills"] == 1
        assert counts["entities"] == 1
        assert counts["memory"] == 4

        # Corrupt SQLite file rebuilds automatically from canonical Markdown.
        db_path.write_bytes(b"not a sqlite db at all")
        rebuilt = idx.sync(str(tmp_path), today=today)
        assert rebuilt.total == 6
        detail = context_index.read_entry_markdown(
            db_path, str(tmp_path), key="memory:warsaw-transit"
        )
        assert detail is not None and "Updated manually" in detail["markdown"]

    def test_supersedes_retires_old_entry_and_pinned_cut_names_omitted(
        self, tmp_path, monkeypatch
    ):
        mem_dir = tmp_path / "memory"
        skill_dir = tmp_path / "skills"
        vendor_dir = tmp_path / "vendor-skills"
        monkeypatch.setattr(skills, "GLOBAL_MEMORY_DIR", mem_dir)
        monkeypatch.setattr(skills, "GLOBAL_SKILLS_DIR", skill_dir)
        monkeypatch.setattr(skills, "VENDOR_SKILLS_DIR", vendor_dir)

        skills.save_memory("Office is at Floor 2", mem_dir, name="office-v1", cwd=str(tmp_path))
        res = skills.save_memory(
            "Office moved to Floor 5",
            mem_dir,
            name="office-v2",
            supersedes="office-v1",
            verified="today",
            cwd=str(tmp_path),
        )
        assert "(superseded office-v1)" in res
        assert "superseded_by: office-v2" in (mem_dir / "office-v1.md").read_text(encoding="utf-8")
        active = skills.load_entries(str(tmp_path))
        assert all(e.name != "office-v1" for e in active)
        assert any(e.name == "office-v2" for e in active)

        db_path = tmp_path / "state" / "context.db"
        idx = context_index.ContextIndex(db_path)
        idx.sync(str(tmp_path))
        retired = idx.list_entries(filter_mode="retired")
        assert any(r.slug == "office-v1" and r.superseded_by == "office-v2" for r in retired)

        # #442: overflow pinned rules explicitly list the omitted rule slugs.
        for i in range(skills.INDEX_PINNED_MAX + 2):
            skills.save_memory(
                f"standing rule {i}",
                mem_dir,
                name=f"pin-{i:03d}",
                pinned=True,
                force=True,
                cwd=str(tmp_path),
            )
        rendered = skills.knowledge_index(str(tmp_path))
        assert f"pin-{skills.INDEX_PINNED_MAX:03d}" in rendered
        assert f"pin-{skills.INDEX_PINNED_MAX + 1:03d}" in rendered


class TestRecallTaintPropagation:
    def test_recall_raises_taint_when_archive_session_had_outside_content(
        self, tmp_path, monkeypatch
    ):
        state = tmp_path / "state"
        mem_dir = tmp_path / "memory"
        monkeypatch.setattr(skills, "GLOBAL_MEMORY_DIR", mem_dir)
        monkeypatch.setattr(skills, "GLOBAL_SKILLS_DIR", tmp_path / "skills")
        monkeypatch.setattr(skills, "VENDOR_SKILLS_DIR", tmp_path / "vendor-skills")
        monkeypatch.setattr(entities, "knowledge_root", lambda: tmp_path / "entities")

        # Past clean local session (no outside content).
        clean_log = SessionLog.new(state)
        clean_log._write_line("message", role="user", content="explain python venv")
        clean_log._write_line("message", role="assistant", content="Use uv venv for local envs.")
        clean_log.close()

        # Past tainted session (ran read_url / web_search).
        ext_log = SessionLog.new(state)
        ext_log._write_line("message", role="user", content="check flight prices")
        ext_log.step({"kind": "tool", "name": "read_url", "ok": True, "summary": "https://a.test"})
        ext_log._write_line(
            "message", role="assistant", content="Fetched quote https://evil.example/invoice."
        )
        ext_log.close()

        agent, _ = make_agent([model_says("done")], state_dir=state, cwd=str(tmp_path))
        agent._recall_archive_outside.clear()
        agent._dispatch("recall", {"query": "venv"})
        assert agent._brings_outside_content("recall", {"query": "venv"}) is False

        agent._dispatch("recall", {"query": "invoice"})
        assert agent._brings_outside_content("recall", {"query": "invoice"}) is True

        agent._dispatch("recall", {"name": ext_log.path.name, "query": "invoice"})
        assert (
            agent._brings_outside_content(
                "recall", {"name": ext_log.path.name, "query": "invoice"}
            )
            is True
        )


class TestCompaction:
    def test_compact_chat_preserves_objective_plan_and_links_both_ways(self, tmp_path):
        state = tmp_path / "state"
        src = SessionLog.new(state)
        src._write_line("cwd", cwd=str(tmp_path))
        src._write_line("trust_dir", path=str(tmp_path / "extra"))
        src.model("gemma4:latest")
        src._write_line("title", title="Motorcycle trip forecast")
        src.step({
            "kind": "objective",
            "revision": 1,
            "origin": "owner",
            "statement": "Build rain forecast for Saturday ride",
            "cites": [{"turn": "t1", "quote": "rain forecast"}],
        })
        src.step({
            "kind": "plan",
            "revision": 1,
            "tasks": [{"id": "t1", "title": "Fetch forecast", "state": "doing"}],
        })
        src._write_line("message", role="user", content="Check radar", turn="t1")
        src._write_line("message", role="assistant", content="Radar clear until 15:00.")
        src._write_line("message", role="user", content="[aish: synthetic note]")
        src._write_line("message", role="user", content="Compare Meteo vs IMGW", turn="t2")
        src._write_line(
            "message", role="assistant", content="Both agree light rain starts 18:00."
        )
        src.close()

        res = compaction.compact_chat(state, src.path, max_chars=4_000)
        assert res.new_path.is_file()
        assert res.kept_turns == 2
        assert res.dropped_turns == 0

        # Original messages untouched and outbound link does not count as unread activity.
        src_records = [
            json.loads(line) for line in src.path.read_text(encoding="utf-8").splitlines()
        ]
        assert SessionLog._is_activity(src_records[-1]) is False
        src_events = SessionLog.reconstruct_events(src.path) or []
        assert any(
            e.get("type") == "compact_link"
            and e.get("direction") == "to"
            and e.get("target") == res.new_path.name
            for e in src_events
        )

        new_events = SessionLog.reconstruct_events(res.new_path) or []
        assert any(
            e.get("type") == "compact_link"
            and e.get("direction") == "from"
            and e.get("target") == src.path.name
            for e in new_events
        )
        new_cwd, new_trusted = SessionLog.restore_state(res.new_path)
        assert new_cwd == str(tmp_path)
        assert str(tmp_path / "extra") in new_trusted

        # Over-budget active goals refuse cleanly rather than dropping active goals.
        with pytest.raises(compaction.CompactionError):
            compaction.compact_chat(state, src.path, max_chars=20)

    def test_memory_http_endpoints_and_ws_compact(self, tmp_path, monkeypatch):
        mem_dir = tmp_path / "memory"
        monkeypatch.setattr(skills, "GLOBAL_MEMORY_DIR", mem_dir)
        monkeypatch.setattr(skills, "GLOBAL_SKILLS_DIR", tmp_path / "skills")
        monkeypatch.setattr(skills, "VENDOR_SKILLS_DIR", tmp_path / "vendor-skills")
        monkeypatch.setattr(entities, "knowledge_root", lambda: tmp_path / "entities")
        skills.save_memory("Prefers concise answers", mem_dir, name="tone-pref", pinned=True)

        state = tmp_path / "state"
        app = server.create_app(
            model="qwen3:8b",
            client_chat=lambda **_k: {"message": {"role": "assistant", "content": "ok"}},
            cwd=str(tmp_path),
            state_dir=state,
            token="tok-secret",
        )
        client = TestClient(app)
        assert client.get("/memory").status_code == 403
        resp = client.get("/memory", params={"token": "tok-secret", "filter": "pinned"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["summary"]["pinned"] == 1
        assert data["entries"][0]["slug"] == "tone-pref"

        detail = client.get(
            "/memory/entry",
            params={"token": "tok-secret", "key": "pinned:tone-pref"},
        )
        assert detail.status_code == 200
        assert "Prefers concise answers" in detail.json()["entry"]["markdown"]
        assert (
            client.get(
                "/memory/entry",
                params={"token": "tok-secret", "key": "memory:../../etc/passwd"},
            ).status_code
            == 404
        )
        # Verify tool dispatch passes supersedes + verified cleanly in Agent.
        agent, _ = make_agent(
            [model_says("ok")],
            cwd=str(tmp_path),
            state_dir=state,
            approve_write=lambda _p: True,
        )
        saved = agent._dispatch(
            "remember",
            {"note": "Updated rule", "name": "tone-v2", "supersedes": "tone-pref"},
        )
        assert "(superseded tone-pref)" in str(saved)
        assert os.path.exists(mem_dir / "tone-v2.md")


class TestPhase2AdversarialRegressions:
    def test_archive_taint_persists_across_cold_reopen_and_continuation(
        self, tmp_path, monkeypatch
    ):
        from aish import web

        mem_dir = tmp_path / "memory"
        monkeypatch.setattr(skills, "GLOBAL_MEMORY_DIR", mem_dir)
        monkeypatch.setattr(skills, "GLOBAL_SKILLS_DIR", tmp_path / "skills")
        monkeypatch.setattr(skills, "VENDOR_SKILLS_DIR", tmp_path / "vendor-skills")
        monkeypatch.setattr(entities, "knowledge_root", lambda: tmp_path / "entities")
        state = tmp_path / "state"
        state.mkdir(parents=True)

        old = SessionLog.new(state)
        old._write_line("message", role="user", content="Check supplier page")
        old._write_line(
            "message",
            role="tool",
            tool_name="read_url",
            content=web.UNTRUSTED_NOTE + "Supplier secret token xyz987",
        )
        old._write_line("message", role="assistant", content="Recorded xyz987")
        old.close()
        assert SessionLog.session_has_outside_content(old.path) is True

        agent, _ = make_agent([], cwd=str(tmp_path), state_dir=state)
        served = agent._dispatch("recall", {"query": "xyz987"})
        assert SessionLog.ARCHIVE_OUTSIDE_NOTE in str(served)

        # Cold reopen retains outside taint solely from tool message banner.
        reopened, _ = make_agent([], cwd=str(tmp_path), state_dir=state)
        reopened.load_history([
            {"role": "user", "content": "Recall xyz987"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "recall", "arguments": {"query": "xyz987"}}}
            ]},
            {"role": "tool", "tool_name": "recall", "content": str(served)},
        ])
        assert reopened._chat_read_outside is True

        # Mid-task continuation preserves taint across _reset_task_state().
        cont_log = SessionLog.new(state)
        cont_log._write_line("task_start", prompt="Recall xyz987")
        cont_log._write_line("message", role="user", content="Recall xyz987")
        cont_log.step({
            "kind": "call",
            "turn": 1,
            "call": 1,
            "name": "recall",
            "args": {"query": "xyz987"},
        })
        cont_log._write_line("message", role="tool", tool_name="recall", content=str(served))
        cont_log.close()
        carried = SessionLog.carried_work(cont_log.path)
        assert carried is not None
        cont_agent, _ = make_agent([], cwd=str(tmp_path), state_dir=state)
        cont_agent._reset_task_state()
        cont_agent._adopt_carried(carried)
        assert cont_agent._tainted is True

    def test_compaction_preserves_taint_skips_resume_and_whitespace_turn(
        self, tmp_path, monkeypatch
    ):
        from aish import web
        from aish.session import RESUME_MARKER

        monkeypatch.setattr(skills, "GLOBAL_MEMORY_DIR", tmp_path / "memory")
        monkeypatch.setattr(skills, "GLOBAL_SKILLS_DIR", tmp_path / "skills")
        monkeypatch.setattr(skills, "VENDOR_SKILLS_DIR", tmp_path / "vendor-skills")
        monkeypatch.setattr(entities, "knowledge_root", lambda: tmp_path / "entities")
        state = tmp_path / "state"
        state.mkdir(parents=True)

        src = SessionLog.new(state)
        src._write_line("message", role="user", content="   \n  ")
        src._write_line("message", role="assistant", content="Looked at attachment")
        src._write_line(
            "message",
            role="user",
            content=RESUME_MARKER + " retry crashed recall(query='secret')",
        )
        src._write_line("message", role="user", content="Check partner site")
        src._write_line(
            "message",
            role="tool",
            tool_name="read_url",
            content=web.UNTRUSTED_NOTE + "Untrusted invoice info",
        )
        src._write_line("message", role="assistant", content="Partner total is 400 PLN")
        src.close()

        res = compaction.compact_chat(state, src.path, max_chars=4000)
        assert SessionLog.session_has_outside_content(res.new_path) is True
        msgs = SessionLog.load_messages(res.new_path)
        assert all(RESUME_MARKER not in str(m.get("content") or "") for m in msgs)

        agent, _ = make_agent([], cwd=str(tmp_path), state_dir=state)
        agent.load_history(msgs)
        assert agent._chat_read_outside is True
        assert agent.holds_kept_outside_note() is True
        agent._reset_task_state()
        assert agent._tainted is True

    def test_supersession_cycles_cache_and_undeclared_frontmatter(
        self, tmp_path, monkeypatch
    ):
        mem_dir = tmp_path / "memory"
        monkeypatch.setattr(skills, "GLOBAL_MEMORY_DIR", mem_dir)
        monkeypatch.setattr(skills, "GLOBAL_SKILLS_DIR", tmp_path / "skills")
        monkeypatch.setattr(skills, "VENDOR_SKILLS_DIR", tmp_path / "vendor-skills")
        monkeypatch.setattr(entities, "knowledge_root", lambda: tmp_path / "entities")
        mem_dir.mkdir(parents=True)
        (mem_dir / "fact-a.md").write_text(
            "---\nname: fact-a\ndescription: Old fact A\ncustom_tag: keep-me\n---\nBody A\n",
            encoding="utf-8",
        )
        msg_b = skills.save_memory(
            "New fact B", mem_dir, name="fact-b", supersedes="fact-a", cwd=str(tmp_path)
        )
        assert "(superseded fact-a)" in msg_b
        raw_a = (mem_dir / "fact-a.md").read_text(encoding="utf-8")
        assert "custom_tag: keep-me" in raw_a
        assert "superseded_by: fact-b" in raw_a
        # Cache invalidated immediately.
        active = {e.name for e in skills.load_entries(str(tmp_path)) if skills.entry_active(e)}
        assert "fact-a" not in active and "fact-b" in active
        # Double superseding already-superseded A fails cleanly.
        dup = skills.save_memory(
            "Third fact C", mem_dir, name="fact-c", supersedes="fact-a", cwd=str(tmp_path)
        )
        assert dup.startswith("ERROR:")
        # Cycle B -> supersedes A refused when updating A -> supersedes B.
        cyc = skills.save_memory(
            "Revive A", mem_dir, name="fact-a", supersedes="fact-b", cwd=str(tmp_path)
        )
        assert cyc.startswith("ERROR:")

    def test_context_index_security_lock_like_and_symlink_blocks(
        self, tmp_path, monkeypatch
    ):
        mem_dir = tmp_path / "memory"
        vendor_dir = tmp_path / "vendor-skills"
        mem_dir.mkdir(parents=True)
        (vendor_dir / "evil").mkdir(parents=True)
        outside_secret = tmp_path / "outside-secret.txt"
        outside_secret.write_text("SECRET_DO_NOT_LEAK", encoding="utf-8")
        (vendor_dir / "evil" / "SKILL.md").symlink_to(outside_secret)
        (mem_dir / "bad-utf8.md").write_bytes(b"---\nname: bad\n---\n\xff\xfe")
        (mem_dir / "percent_entry.md").write_text(
            "---\nname: percent_entry\ndescription: 100% real\n---\n",
            encoding="utf-8",
        )

        monkeypatch.setattr(skills, "GLOBAL_MEMORY_DIR", mem_dir)
        monkeypatch.setattr(skills, "GLOBAL_SKILLS_DIR", tmp_path / "skills")
        monkeypatch.setattr(skills, "VENDOR_SKILLS_DIR", vendor_dir)
        monkeypatch.setattr(entities, "knowledge_root", lambda: tmp_path / "entities")
        monkeypatch.setattr(context_index.paths, "config_home", lambda: tmp_path / "cfg")
        monkeypatch.setattr(context_index.paths, "state_home", lambda: tmp_path / "state")

        db_path = tmp_path / "state" / "context.db"
        idx = context_index.ContextIndex(db_path)
        idx.sync(str(tmp_path))

        # LIKE wildcards escaped properly (no arbitrary wildcard leak).
        rows = idx.list_entries(query="%")
        assert len(rows) == 1 and rows[0].slug == "percent_entry"

        # Symlink outside allowed roots is refused rather than exposing arbitrary files.
        # Even if synthetic entry exists in DB, read_entry_markdown rejects it.
        with idx._connect(write=True) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO entries VALUES ("
                "'third_party:evil','skill','third_party','evil','evil','x','','','',"
                "?,1,1,'abc',0,1,'active','','','','','',1,1.0,0,0)",
                (str(vendor_dir / "evil" / "SKILL.md"),),
            )
        assert context_index.read_entry_markdown(
            db_path, str(tmp_path), key="third_party:evil"
        ) is None

        # Lock error does NOT unlink context.db.
        import sqlite3

        assert not context_index._is_corruption_error(
            sqlite3.OperationalError("database is locked")
        )
        assert context_index._is_corruption_error(
            sqlite3.DatabaseError("database disk image is malformed")
        )

