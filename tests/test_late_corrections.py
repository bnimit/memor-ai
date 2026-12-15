"""A decision reversed later in a session must replace the earlier one.

Sessions used to be distilled once, on first sight, and never again. A later
"actually, switch to Postgres" reached raw search while the distilled memory
kept recommending Redis. The scenario is an outside review's: a first poll
with a tentative choice, a second with the reversal, a third unchanged. The
current decision must be served once, with its evidence.
"""
from __future__ import annotations

import json

from memor import daemon as d
from memor.daemon import DistillState, REDISTILL_IDLE_SECONDS, distill_new_sessions
from memor.embed.fake import FakeEmbedder
from memor.store.sqlite_store import SqliteStore
from memor.types import Artifact

T0 = 1_000_000.0
REDIS = "Cache layer: Redis, picked for its latency"
POSTGRES = "Postgres now backs the cache; Redis was dropped after flaky evictions"


class DecisionLLM:
    """Distils whichever decision the session text currently supports."""

    def __init__(self):
        self.calls = 0

    def complete(self, prompt, *, max_tokens=1024):
        self.calls += 1
        text = POSTGRES if "switch the cache to Postgres" in prompt else REDIS
        return json.dumps({"memories": [{"type": "decision", "text": text}]})


def _chunk(store, e, ord_, text, at):
    a = Artifact(id=f"s1:{ord_}", kind="session_chunk", project="p",
                 source="claude_code", text=text, token_count=20,
                 created_at=at, meta={"session_id": "s1", "ord": ord_})
    store.add_artifacts([a], e.embed([a.text]))


def _active_memories(store):
    return store.db.execute(
        "SELECT id, text FROM artifacts WHERE kind='memory' AND active=1").fetchall()


def test_a_reversal_replaces_the_tentative_decision(tmp_path):
    e = FakeEmbedder(dim=64)
    s = SqliteStore(str(tmp_path / "m.db"), dim=e.dim)
    llm = DecisionLLM()

    # Poll 1: the tentative choice, distilled on first sight as before.
    _chunk(s, e, 0, "we decided to use Redis for the cache because of latency", T0)
    state = distill_new_sessions(s, e, llm, DistillState(), now=T0 + 5)
    assert [r["text"] for r in _active_memories(s)] == [REDIS]

    # Poll 2: the reversal arrives while the session is still going. Waiting
    # costs nothing; re-distilling on every poll would cost an LLM call each.
    _chunk(s, e, 1, "actually we decided to switch the cache to Postgres, "
                    "Redis evictions were flaky", T0 + 60)
    state = distill_new_sessions(s, e, llm, state, now=T0 + 65)
    assert llm.calls == 1
    assert state.awaiting == {"s1"}

    # Poll 3: nothing new, but the session has gone quiet: reconcile.
    state = distill_new_sessions(s, e, llm, state, now=T0 + 60 + REDISTILL_IDLE_SECONDS)
    rows = _active_memories(s)
    assert [r["text"] for r in rows] == [POSTGRES]
    assert state.awaiting == set()

    # With its evidence: the reversal chunk it was distilled from.
    edges = {r["dst_id"] for r in s.db.execute(
        "SELECT dst_id FROM edges WHERE src_id=? AND type='derived_from'",
        (rows[0]["id"],)).fetchall()}
    assert "s1:1" in edges

    # The overturned memory is retired, not deleted: provenance survives.
    old = s.db.execute(
        "SELECT active FROM artifacts WHERE text=?", (REDIS,)).fetchone()
    assert old["active"] == 0

    # Poll 4: unchanged and settled. No further work.
    distill_new_sessions(s, e, llm, state, now=T0 + 2 * REDISTILL_IDLE_SECONDS)
    assert llm.calls == 2
    assert [r["text"] for r in _active_memories(s)] == [POSTGRES]


def test_a_reproduced_conclusion_survives_its_own_dedup(tmp_path):
    """Re-distilling re-derives the same memory, which dedups against itself.
    That must count as kept, not as dropped."""
    e = FakeEmbedder(dim=64)
    s = SqliteStore(str(tmp_path / "m.db"), dim=e.dim)
    llm = DecisionLLM()
    _chunk(s, e, 0, "we decided to use Redis for the cache because of latency", T0)
    state = distill_new_sessions(s, e, llm, DistillState(), now=T0 + 5)
    _chunk(s, e, 1, "added a metrics dashboard for cache hit rates", T0 + 60)
    distill_new_sessions(s, e, llm, state, now=T0 + 60 + REDISTILL_IDLE_SECONDS)
    assert [r["text"] for r in _active_memories(s)] == [REDIS]


def test_an_empty_pass_retires_nothing(tmp_path):
    e = FakeEmbedder(dim=64)
    s = SqliteStore(str(tmp_path / "m.db"), dim=e.dim)
    llm = DecisionLLM()
    _chunk(s, e, 0, "we decided to use Redis for the cache because of latency", T0)
    state = distill_new_sessions(s, e, llm, DistillState(), now=T0 + 5)

    class Empty:
        def complete(self, prompt, *, max_tokens=1024):
            return json.dumps({"memories": []})

    _chunk(s, e, 1, "more talk", T0 + 60)
    distill_new_sessions(s, e, Empty(), state, now=T0 + 60 + REDISTILL_IDLE_SECONDS)
    assert [r["text"] for r in _active_memories(s)] == [REDIS]


def test_upgrading_does_not_redistill_history(tmp_path):
    """Sessions in the old list format adopt their revision; only later
    changes trigger a pass."""
    e = FakeEmbedder(dim=64)
    s = SqliteStore(str(tmp_path / "m.db"), dim=e.dim)
    _chunk(s, e, 0, "we decided to use Redis for the cache because of latency", T0)
    llm = DecisionLLM()
    state = distill_new_sessions(s, e, llm, {"s1"}, now=T0 + 10 ** 6)
    assert llm.calls == 0
    assert state["s1"] is not None


def test_state_round_trips_and_reads_the_old_format(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "STATE_DIR", tmp_path)
    monkeypatch.setattr(d, "DISTILLED_FILE", tmp_path / "distilled.json")

    (tmp_path / "distilled.json").write_text(json.dumps(["a", "b"]))
    legacy = d.load_distilled_state()
    assert dict(legacy) == {"a": None, "b": None}

    state = DistillState({"a": "3:2"}, awaiting={"a"})
    d.save_distilled_state(state)
    back = d.load_distilled_state()
    assert dict(back) == {"a": "3:2"} and back.awaiting == {"a"}


def test_a_waiting_session_is_checked_on_quiet_polls(tmp_path):
    """run_poll_cycle must call the distiller with no new ingest while a
    session waits to settle, or the reversal would wait for unrelated work."""
    e = FakeEmbedder(dim=16)
    s = SqliteStore(str(tmp_path / "m.db"), dim=e.dim)
    seen = []

    def fake(store, emb, llm, distilled):
        seen.append(set(distilled.awaiting))
        distilled.awaiting.clear()
        return distilled

    import pytest
    mp = pytest.MonkeyPatch()
    mp.setattr(d, "distill_new_sessions", fake)
    mp.setattr(d, "scan_all_sources", lambda **kw: [])
    try:
        d.run_poll_cycle({}, s, e, tmp_path, distilled=DistillState(awaiting={"s1"}))
        d.run_poll_cycle({}, s, e, tmp_path, distilled=DistillState())
    finally:
        mp.undo()
    assert seen == [{"s1"}]
