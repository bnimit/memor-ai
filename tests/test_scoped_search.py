"""Vector search must answer within the caller's scope, exactly.

``vec0`` returns the nearest N across the whole table and the scope used to
be applied afterwards, so the question asked was "which of the global nearest
N are in my project". A project sharing the store with a closer or larger one
got fewer results than it asked for, or none, and lexical retrieval was then
skipped too because it waited on a non-empty dense channel. Reproduced by an
outside review: one memory in project A, 201 rows in B holding the exact query,
and recall in A returned nothing.
"""
from __future__ import annotations

import time

import pytest

from memor.embed.fake import FakeEmbedder
from memor.store.sqlite_store import SqliteStore
from memor.types import Artifact, Scope

QUERY = "checkout retry idempotency"


def _art(aid, project, text, kind="memory", created=None, meta=None):
    return Artifact(id=aid, kind=kind, project=project, source="t", text=text,
                    token_count=5, created_at=created or time.time(),
                    meta=meta or {})


@pytest.fixture
def store(tmp_path):
    e = FakeEmbedder(dim=128)
    s = SqliteStore(str(tmp_path / "m.db"), dim=e.dim)
    return s, e


def _crowd(s, e, n, project="B", text=QUERY):
    arts = [_art(f"b{i}", project, f"{text}", kind="session_chunk")
            for i in range(n)]
    s.add_artifacts(arts, e.embed([a.text for a in arts]))


def test_a_crowded_neighbour_cannot_hide_a_projects_own_memory(store):
    s, e = store
    a = _art("a1", "A", QUERY + " key")
    s.add_artifacts([a], e.embed([a.text]))
    _crowd(s, e, 201)

    got = s.search(e.embed([QUERY])[0], Scope(project="A"), k=4)
    assert [x.id for x, _ in got] == ["a1"]


def test_recall_returns_it_end_to_end(store, tmp_path):
    """The reviewer's exact case, through the production recall path."""
    from memor.recall import recall

    s, e = store
    a = _art("a1", "A", QUERY + " key")
    s.add_artifacts([a], e.embed([a.text]))
    _crowd(s, e, 201)
    result = recall(QUERY, "A", str(tmp_path / "m.db"), embedder=e, k=4,
                    threshold=0.0)
    assert result.hit_ids and "a1" in result.hit_ids


def test_unrelated_projects_never_change_a_projects_results(store):
    """The invariant, past sqlite-vec's 4096-row KNN cap: identical ids and
    similarities before and after a large neighbour arrives."""
    s, e = store
    own = [_art(f"a{i}", "A", f"note {i} about retry and checkout flows",
                kind="session_chunk") for i in range(12)]
    s.add_artifacts(own, e.embed([a.text for a in own]))
    qv = e.embed([QUERY])[0]
    before = [(x.id, round(sim, 6)) for x, sim in s.search(qv, Scope(project="A"), k=8)]
    assert len(before) == 8

    _crowd(s, e, 4200)  # more than the KNN cap, all closer to the query
    after = [(x.id, round(sim, 6)) for x, sim in s.search(qv, Scope(project="A"), k=8)]
    assert after == before


def test_kind_and_window_are_applied_before_the_top_k(store):
    s, e = store
    old = _art("m-old", "A", QUERY, created=1000.0)
    new = _art("m-new", "A", QUERY + " now", created=5000.0)
    chunk = _art("c", "A", QUERY, kind="session_chunk", created=5000.0)
    s.add_artifacts([old, new, chunk], e.embed([old.text, new.text, chunk.text]))
    _crowd(s, e, 300)
    got = s.search(e.embed([QUERY])[0],
                   Scope(project="A", kinds=["memory"], since=2000.0), k=3)
    assert [x.id for x, _ in got] == ["m-new"]


def test_exclusions_free_their_slot_instead_of_emptying_it(store):
    s, e = store
    arts = [_art("mine", "A", QUERY, meta={"session_id": "live"}),
            _art("served", "A", QUERY + " again"),
            _art("fresh", "A", QUERY + " elsewhere")]
    s.add_artifacts(arts, e.embed([a.text for a in arts]))
    got = s.search(e.embed([QUERY])[0],
                   Scope(project="A", exclude_ids=frozenset({"served"}),
                         exclude_session="live"), k=1)
    assert [x.id for x, _ in got] == ["fresh"]


def test_key_search_and_fact_dedup_are_scoped_too(store):
    s, e = store
    mine = _art("mem-a", "A", "value text")
    s.add_artifacts([mine], e.embed([mine.text]))
    s.add_keys("mem-a", [("fact", QUERY + " key")], e.embed([QUERY + " key"]))
    for i in range(300):
        other = _art(f"mem-b{i}", "B", "value text")
        s.add_artifacts([other], e.embed([other.text]))
        s.add_keys(other.id, [("fact", QUERY)], e.embed([QUERY]))

    qv = e.embed([QUERY])[0]
    assert [m for m, _ in s.search_keys(qv, Scope(project="A"), k=2)] == ["mem-a"]
    # Fact dedup asks the same question of project A only.
    assert s.find_similar_fact(e.embed([QUERY + " key"])[0], "A") == "mem-a"
    assert s.find_similar_fact(qv, "C") is None
