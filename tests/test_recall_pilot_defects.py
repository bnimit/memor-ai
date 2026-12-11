"""The three recall defects the memory pilot found, pinned.

docs/evals/2026-12-11-memory-pilot-results.md: on a store seeded from one
session, every recall served each finding twice, ranked the session's own
opening request as its top memory, and in one pair cut the agent's summary off
at "a genuine match scores around 0...." before the cause.
"""
from __future__ import annotations

import time
import uuid

from memor.distill.distiller import ExtractiveDistiller
from memor.embed.fake import FakeEmbedder
from memor.recall import _TEXT_TRUNCATE_LEN, recall
from memor.retrieve.retriever import Retriever, collapse_identical
from memor.store.sqlite_store import SqliteStore
from memor.types import Artifact, Hit, Scope


def _art(kind: str, text: str, *, aid: str | None = None, meta: dict | None = None,
         tokens: int = 10) -> Artifact:
    return Artifact(id=aid or str(uuid.uuid4()), kind=kind, project="p", source="t",
                    text=text, token_count=tokens, created_at=time.time(),
                    meta=meta or {})


# -- 1. a memory and the chunk it was copied from are one result --------------------


def test_identical_texts_collapse_and_the_memory_survives_at_the_better_rank():
    chunk = _art("session_chunk", "The cause was the floor.")
    memory = _art("memory", "the cause was   the floor.")   # case and spacing folded
    other = _art("session_chunk", "Something else entirely.")
    out = collapse_identical([Hit(chunk, 0.9), Hit(other, 0.5), Hit(memory, 0.3)])
    assert [h.artifact.id for h in out] == [memory.id, other.id]
    assert out[0].score == 0.9
    assert out[0].components["collapsed"] == chunk.id


def test_distinct_texts_are_left_alone():
    hits = [Hit(_art("session_chunk", t), s) for t, s in (("a b", 0.9), ("a b c", 0.8))]
    assert collapse_identical(hits) == hits


def test_a_young_store_no_longer_serves_each_finding_twice(tmp_path):
    """Two findings, each stored as a chunk and as its extractive memory.

    MMR pushes the copy below everything else but cannot drop it, and with
    fewer distinct texts than k there is nothing else to fill the slot.
    """
    emb = FakeEmbedder()
    st = SqliteStore(str(tmp_path / "t.db"), dim=emb.dim)
    texts = ["the proxy skip left the hook with no memory at all",
             "the hook now defers only when the proxy recorded a recall"]
    arts = [_art(kind, t) for t in texts for kind in ("session_chunk", "memory")]
    st.add_artifacts(arts, emb.embed([a.text for a in arts]))
    hits = Retriever(st, emb, k=8, min_similarity=-2.0).query(
        "why did the hook stop recalling when the proxy was configured", Scope(project="p")).hits
    shown = [" ".join(h.artifact.text.split()).lower() for h in hits]
    assert len(shown) == len(set(shown)) == 2
    assert all(h.artifact.kind == "memory" for h in hits)


# -- 2. a request is not a memory --------------------------------------------------


def _chunk(i: int, text: str, role: str) -> Artifact:
    return Artifact(id=f"s1:{i}", kind="session_chunk", project="p", source="cc",
                    text=text, token_count=60, created_at=100.0 + i,
                    meta={"session_id": "s1", "role": role, "ord": i})


def _distill(tmp_path, chunks):
    e = FakeEmbedder(dim=16)
    s = SqliteStore(str(tmp_path / "m.db"), dim=16)
    s.add_artifacts(chunks, e.embed([c.text for c in chunks]))
    ExtractiveDistiller(s, e).distill_session("s1", chunks, project="p")
    return [r["text"] for r in s.db.execute("SELECT text FROM artifacts WHERE kind='memory'")]


def test_the_opening_request_is_not_distilled_into_a_memory(tmp_path):
    request = ("The dashboard shows Codex activity on a machine where Codex has never "
               "been used. Find the cause and fix it. The tests are in test_hook.py.")
    finding = ("The root cause: the Codex check keyed on permission_mode, which Claude "
               "Code sends on every hook input, so every Claude prompt read as Codex. "
               "The fix is to key on model and turn_id instead.")
    memories = _distill(tmp_path, [_chunk(0, request, "user"), _chunk(1, finding, "assistant")])
    assert request not in memories
    assert finding in memories


def test_a_user_turn_that_states_a_decision_is_still_kept(tmp_path):
    decision = ("We decided to keep the proxy opt-in instead of enabling it on install, "
                "because subscription users never route through it and would lose memory.")
    memories = _distill(tmp_path, [_chunk(0, decision, "user")])
    assert decision in memories


# -- 3. nothing is cut when nothing competes for the budget -------------------------


SUMMARY = ("The similarity-floor tests now pass (4 of 4). Six other tests in the full "
           "suite fail, and I didn't confirm whether they failed before my change. "
           + "They look unrelated to retrieval. " * 12
           + "\n\n**Cause:** the dense gate used a raw-cosine floor of 0.0. With these "
           "static embeddings a genuine match scores around 0.05, so real hits fell under it.")


def _one_long_memory(tmp_path):
    e = FakeEmbedder(dim=16)
    s = SqliteStore(str(tmp_path / "m.db"), dim=16)
    a = _art("memory", SUMMARY, aid="m1", meta={"mem_type": "bugfix", "session_id": "s1"},
             tokens=200)
    s.add_artifacts([a], e.embed([a.text]))
    return str(tmp_path / "m.db"), e


def test_a_hit_that_fits_the_budget_is_injected_whole(tmp_path):
    assert len(SUMMARY) > _TEXT_TRUNCATE_LEN
    db, e = _one_long_memory(tmp_path)
    r = recall("why does recall miss similarity floor matches", "p", db, embedder=e,
               threshold=0.0, min_similarity=-2.0, max_tokens=1500)
    assert "around 0.05" in r.formatted_context
    assert r.tokens_injected == 200


def test_a_contended_budget_still_gets_the_600_character_cut(tmp_path):
    """Busy stores keep exactly the items they had before."""
    db, e = _one_long_memory(tmp_path)
    r = recall("why does recall miss similarity floor matches", "p", db, embedder=e,
               threshold=0.0, min_similarity=-2.0, max_tokens=100)
    assert "around 0.05" not in r.formatted_context
    assert SUMMARY[:_TEXT_TRUNCATE_LEN] + "..." in r.formatted_context
    assert r.tokens_injected < 200
