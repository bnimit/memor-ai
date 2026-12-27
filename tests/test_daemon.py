"""Tests for the daemon state tracking and polling logic (not the infinite loop)."""
from __future__ import annotations

import json
import time
from pathlib import Path

from memor.daemon import (
    _project_name_from_dir,
    load_state,
    save_state,
    load_distilled_state,
    save_distilled_state,
    scan_transcripts,
    run_poll_cycle,
    ingest_file,
    distill_new_sessions,
)


# -- project name extraction --------------------------------------------------

def _encode(path) -> str:
    """Mimic Claude's directory encoding: every separator becomes a dash."""
    return str(path).replace("/", "-")


def test_project_name_simple(tmp_path):
    repo = tmp_path / "plirin"
    repo.mkdir()
    assert _project_name_from_dir(_encode(repo)) == "plirin"


def test_project_name_nested(tmp_path):
    """A dash inside the directory name must survive the round trip.

    This assertion used to hardcode a path on one developer's machine, so it
    passed there and failed anywhere else: decoding walks the real filesystem to
    resolve dash ambiguity, and on a CI runner the path does not exist, so the
    naive fallback split "reearth-flow" into two segments and the project became
    "flow". Building the directory makes the test true everywhere.
    """
    repo = tmp_path / "Eukarya" / "reearth-flow"
    repo.mkdir(parents=True)
    assert _project_name_from_dir(_encode(repo)) == "reearth-flow"


def test_project_name_worktree(tmp_path):
    worktree = tmp_path / "ygo" / ".claude" / "worktrees" / "musing-haibt-701a57"
    worktree.mkdir(parents=True)
    (tmp_path / "ygo" / ".git").mkdir()
    assert _project_name_from_dir(_encode(worktree)) == "ygo"

def test_project_name_passthrough():
    assert _project_name_from_dir("simple") == "simple"


# -- state persistence ---------------------------------------------------------

def test_load_state_missing(tmp_path, monkeypatch):
    monkeypatch.setattr("memor.daemon.STATE_FILE", tmp_path / "nonexistent.json")
    assert load_state() == {}

def test_save_and_load_state(tmp_path, monkeypatch):
    state_file = tmp_path / "state" / "ingested.json"
    state_dir = tmp_path / "state"
    monkeypatch.setattr("memor.daemon.STATE_FILE", state_file)
    monkeypatch.setattr("memor.daemon.STATE_DIR", state_dir)
    data = {"/some/path.jsonl": 1717430000.0}
    save_state(data)
    assert state_file.exists()
    monkeypatch.setattr("memor.daemon.STATE_FILE", state_file)
    assert load_state() == data

def test_load_state_corrupt(tmp_path, monkeypatch):
    state_file = tmp_path / "ingested.json"
    state_file.write_text("not json{{{")
    monkeypatch.setattr("memor.daemon.STATE_FILE", state_file)
    assert load_state() == {}


# -- scan_transcripts ----------------------------------------------------------

def test_scan_transcripts(tmp_path):
    # Set up a fake projects dir
    proj_dir = tmp_path / "-Users-nimit-Documents-Projects-myproj"
    proj_dir.mkdir()
    (proj_dir / "abc.jsonl").write_text('{"type":"user","timestamp":"2026-05-01T10:00:00Z","message":{"role":"user","content":"hello"}}\n')
    (proj_dir / "def.jsonl").write_text('{"type":"user","timestamp":"2026-05-01T10:00:00Z","message":{"role":"user","content":"world"}}\n')
    # Non-jsonl should be ignored
    (proj_dir / "memory").mkdir()

    results = scan_transcripts(tmp_path)
    assert len(results) == 2
    paths = [str(p) for p, _ in results]
    projects = [proj for _, proj in results]
    assert all(proj == "myproj" for proj in projects)
    assert any("abc.jsonl" in p for p in paths)
    assert any("def.jsonl" in p for p in paths)

def test_scan_transcripts_empty(tmp_path):
    assert scan_transcripts(tmp_path / "nonexistent") == []


# -- ingest_file ---------------------------------------------------------------

def test_ingest_file(tmp_path):
    from memor.embed.fake import FakeEmbedder
    from memor.store.sqlite_store import SqliteStore

    db = str(tmp_path / "test.db")
    embedder = FakeEmbedder(dim=16)
    store = SqliteStore(db, dim=embedder.dim)

    transcript = tmp_path / "sess1.jsonl"
    transcript.write_text(
        '{"type":"user","timestamp":"2026-05-01T10:00:00Z","message":{"role":"user","content":"fix the auth refresh loop in the login handler"}}\n'
        '{"type":"assistant","timestamp":"2026-05-01T10:00:05Z","message":{"role":"assistant","content":[{"type":"text","text":"The loop is caused by re-issuing the token on 401 without checking the retry count. Here is the fix."}]}}\n'
    )

    count = ingest_file(transcript, "testproj", store, embedder)
    assert count == 2


# -- run_poll_cycle ------------------------------------------------------------

def test_poll_cycle_ingests_new_files(tmp_path):
    from memor.embed.fake import FakeEmbedder
    from memor.store.sqlite_store import SqliteStore

    db = str(tmp_path / "test.db")
    embedder = FakeEmbedder(dim=16)
    store = SqliteStore(db, dim=embedder.dim)

    proj_dir = tmp_path / "projects" / "-Users-x-myproj"
    proj_dir.mkdir(parents=True)
    t = proj_dir / "sess1.jsonl"
    t.write_text(
        '{"type":"user","timestamp":"2026-05-01T10:00:00Z","message":{"role":"user","content":"fix the auth refresh loop in the login handler"}}\n'
    )

    state = {}
    state, _, counts = run_poll_cycle(state, store, embedder, tmp_path / "projects")
    assert str(t) in state
    assert state[str(t)] == t.stat().st_mtime
    assert counts.get("claude", 0) >= 1

def test_poll_cycle_skips_already_ingested(tmp_path):
    from memor.embed.fake import FakeEmbedder
    from memor.store.sqlite_store import SqliteStore

    db = str(tmp_path / "test.db")
    embedder = FakeEmbedder(dim=16)
    store = SqliteStore(db, dim=embedder.dim)

    proj_dir = tmp_path / "projects" / "-Users-x-myproj"
    proj_dir.mkdir(parents=True)
    t = proj_dir / "sess1.jsonl"
    t.write_text(
        '{"type":"user","timestamp":"2026-05-01T10:00:00Z","message":{"role":"user","content":"fix the auth refresh loop in the login handler"}}\n'
    )

    # Pre-populate state with current mtime
    state = {str(t): t.stat().st_mtime}
    state_after, _, counts = run_poll_cycle(state, store, embedder, tmp_path / "projects")
    # State should be unchanged (file was skipped)
    assert state_after == state
    assert counts == {}

def test_poll_cycle_reingests_modified_file(tmp_path):
    from memor.embed.fake import FakeEmbedder
    from memor.store.sqlite_store import SqliteStore

    db = str(tmp_path / "test.db")
    embedder = FakeEmbedder(dim=16)
    store = SqliteStore(db, dim=embedder.dim)

    proj_dir = tmp_path / "projects" / "-Users-x-myproj"
    proj_dir.mkdir(parents=True)
    t = proj_dir / "sess1.jsonl"
    t.write_text(
        '{"type":"user","timestamp":"2026-05-01T10:00:00Z","message":{"role":"user","content":"fix the auth refresh loop in the login handler"}}\n'
    )

    # Pre-populate state with an older mtime
    state = {str(t): t.stat().st_mtime - 100}
    state_after, _, _ = run_poll_cycle(state, store, embedder, tmp_path / "projects")
    # State should now reflect the current mtime
    assert state_after[str(t)] == t.stat().st_mtime

def test_poll_cycle_handles_bad_file(tmp_path):
    from memor.embed.fake import FakeEmbedder
    from memor.store.sqlite_store import SqliteStore

    db = str(tmp_path / "test.db")
    embedder = FakeEmbedder(dim=16)
    store = SqliteStore(db, dim=embedder.dim)

    proj_dir = tmp_path / "projects" / "-Users-x-myproj"
    proj_dir.mkdir(parents=True)
    bad = proj_dir / "bad.jsonl"
    bad.write_text("not valid json at all\n")
    good = proj_dir / "good.jsonl"
    good.write_text(
        '{"type":"user","timestamp":"2026-05-01T10:00:00Z","message":{"role":"user","content":"fix the auth refresh loop in the login handler"}}\n'
    )

    state = {}
    state, _, _ = run_poll_cycle(state, store, embedder, tmp_path / "projects")
    # The good file is ingested and recorded as usual.
    assert str(good) in state
    # The bad file is recorded too, even though it failed. Leaving it unset
    # meant a permanently corrupt file was re-read on every 30s poll forever,
    # and each retry re-ran the whole post-ingest pipeline -- which is what
    # pinned the daemon at ~90% CPU. A retry only helps once the file changes,
    # and a changed mtime brings it back on its own.
    assert str(bad) in state
    assert state[str(bad)] == bad.stat().st_mtime


def test_poll_cycle_missing_goose_db_does_not_crash(tmp_path):
    from memor.embed.fake import FakeEmbedder
    from memor.store.sqlite_store import SqliteStore

    db = str(tmp_path / "test.db")
    embedder = FakeEmbedder(dim=16)
    store = SqliteStore(db, dim=embedder.dim)
    state, _, counts = run_poll_cycle(
        {},
        store,
        embedder,
        tmp_path / "projects",
        kimi_sessions_dir=tmp_path / "no-kimi",
        kimi_code_sessions_dir=tmp_path / "no-kimi-code",
        goose_db_path=tmp_path / "missing" / "sessions.db",
    )
    assert state == {}
    assert counts == {}


# -- distilled state -----------------------------------------------------------

def test_distilled_state_roundtrip(tmp_path, monkeypatch):
    state_file = tmp_path / "distilled.json"
    state_dir = tmp_path
    monkeypatch.setattr("memor.daemon.DISTILLED_FILE", state_file)
    monkeypatch.setattr("memor.daemon.STATE_DIR", state_dir)
    save_distilled_state({"sess1", "sess2"})  # the old set form still saves
    assert state_file.exists()
    loaded = load_distilled_state()
    assert set(loaded) == {"sess1", "sess2"}

def test_distilled_state_missing(tmp_path, monkeypatch):
    monkeypatch.setattr("memor.daemon.DISTILLED_FILE", tmp_path / "nope.json")
    loaded = load_distilled_state()
    assert len(loaded) == 0 and loaded.awaiting == set()


# -- auto-distill --------------------------------------------------------------

def test_distill_new_sessions_with_fake_llm(tmp_path):
    import json as _json
    from memor.embed.fake import FakeEmbedder
    from memor.store.sqlite_store import SqliteStore
    from memor.types import Artifact

    db = str(tmp_path / "test.db")
    embedder = FakeEmbedder(dim=16)
    store = SqliteStore(db, dim=embedder.dim)

    # Ingest a chunk
    art = Artifact(id="s1:0", kind="session_chunk", project="p", source="cc",
                   text="we decided to use argon2 for password hashing in the auth module",
                   token_count=15, created_at=100.0,
                   meta={"session_id": "s1", "ord": 0})
    store.add_artifacts([art], embedder.embed([art.text]))

    class FakeLLM:
        def complete(self, prompt, *, max_tokens=1024):
            return _json.dumps({"memories": [
                {"type": "decision", "text": "Use argon2 for password hashing"}
            ]})

    distilled = set()
    distilled = distill_new_sessions(store, embedder, FakeLLM(), distilled)
    assert "s1" in distilled
    mems = store.db.execute("SELECT COUNT(*) FROM artifacts WHERE kind='memory'").fetchone()[0]
    assert mems == 1

def test_distill_skips_already_distilled(tmp_path):
    import json as _json
    from memor.embed.fake import FakeEmbedder
    from memor.store.sqlite_store import SqliteStore
    from memor.types import Artifact

    db = str(tmp_path / "test.db")
    embedder = FakeEmbedder(dim=16)
    store = SqliteStore(db, dim=embedder.dim)

    art = Artifact(id="s1:0", kind="session_chunk", project="p", source="cc",
                   text="we decided to use argon2 for password hashing in the auth module",
                   token_count=15, created_at=100.0,
                   meta={"session_id": "s1", "ord": 0})
    store.add_artifacts([art], embedder.embed([art.text]))

    call_count = 0
    class CountingLLM:
        def complete(self, prompt, *, max_tokens=1024):
            nonlocal call_count; call_count += 1
            return _json.dumps({"memories": []})

    distilled = {"s1"}  # already distilled
    distill_new_sessions(store, embedder, CountingLLM(), distilled)
    assert call_count == 0  # LLM never called
