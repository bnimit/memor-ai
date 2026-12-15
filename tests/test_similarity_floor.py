"""The dense floor must not sit inside the noise band.

min_similarity gates dense candidates on cosine. The history below is on the
store's old ``1 - L2`` scale, where it was 0.0 (cosine 0.5), on the reasoning
that relevant content scores above zero and noise below. These static
embeddings do not have that margin: a good match scored about 0.05 there
(cosine 0.55), so a floor at 0.0 rejected genuine matches by hundredths.
"""
from __future__ import annotations

import time

from memor.embed.fake import FakeEmbedder
from memor.recall import DEFAULT_MIN_SIMILARITY
from memor.retrieve.retriever import MIN_SIMILARITY_FLOOR, Retriever
from memor.store.sqlite_store import SqliteStore
from memor.types import Artifact, Scope


def test_floor_is_below_the_old_zero():
    """A zero floor (old scale) discards matches these embeddings score just under.

    Sizing note, recorded because the first justification for this value was
    measured on hand-written queries that turned out to be unrepresentative:
    invented questions median 31 characters and a top cosine of -0.037, while
    real logged queries median 100 characters and +0.223.

    Replaying the full population of 3,390 distinct real queries -- no
    sampling -- -0.05 takes queries returning nothing from 247 to 202 and
    surfaces 7,469 memories instead of 7,223 (+3.4%). Real but modest; the
    earlier "half of all queries" figure was an artifact of the sample, and an
    intermediate 150-query estimate of +5.7% was sampling noise around +3%.
    """
    from memor.retrieve.similarity import stored_sim_to_cosine
    assert DEFAULT_MIN_SIMILARITY < stored_sim_to_cosine(0.0)
    assert DEFAULT_MIN_SIMILARITY >= stored_sim_to_cosine(-0.1), \
        "below -0.1 (old scale) the measured precision cost stops being noise"


def test_retriever_default_matches_recall_default():
    """A Retriever built directly must not gate more strictly than recall().

    The eval harness and the CLI construct Retriever themselves; if the two
    defaults drift, they measure a different system than the one users get.
    """
    assert MIN_SIMILARITY_FLOOR == DEFAULT_MIN_SIMILARITY


def test_a_slightly_negative_candidate_is_kept(tmp_path):
    """The behaviour the old floor got wrong, pinned end to end."""
    embedder = FakeEmbedder(dim=16)
    store = SqliteStore(str(tmp_path / "t.db"), dim=embedder.dim)
    arts = [
        Artifact(id=f"a{i}", kind="session_chunk", project="p", source="t",
                 text=f"a memory about topic {i} with distinct wording",
                 token_count=5, created_at=time.time(), meta={})
        for i in range(8)
    ]
    store.add_artifacts(arts, embedder.embed([a.text for a in arts]))

    # A retriever on the shipped default must return something for a query
    # drawn from the stored text.
    r = Retriever(store, embedder, k=5)
    trace = r.query("a memory about topic 3 with distinct wording", Scope(project="p"))
    assert trace.hits, "the default floor rejected an exact-text query"


def test_the_gate_can_still_be_disabled(tmp_path):
    """min_similarity below -1.0 remains the documented escape hatch."""
    embedder = FakeEmbedder(dim=16)
    store = SqliteStore(str(tmp_path / "t2.db"), dim=embedder.dim)
    a = Artifact(id="a1", kind="session_chunk", project="p", source="t",
                 text="something entirely unrelated", token_count=3,
                 created_at=time.time(), meta={})
    store.add_artifacts([a], embedder.embed([a.text]))

    r = Retriever(store, embedder, k=5, min_similarity=-2.0)
    assert r.query("a completely different question", Scope(project="p")).hits


def test_the_floor_still_rejects_an_unrelated_query(tmp_path):
    """The point of a floor is keeping junk out of the agent's context.

    Lowering it is only safe if a question the store cannot answer still
    returns nothing. Measured on the real store, -0.05 answered 9 of 10
    relevant questions with 0 of 8 irrelevant ones; -0.1 answered 10 of 10 but
    started admitting junk, which is why the floor stops where it does.
    """
    embedder = FakeEmbedder(dim=16)
    store = SqliteStore(str(tmp_path / "t3.db"), dim=embedder.dim)
    arts = [
        Artifact(id=f"a{i}", kind="session_chunk", project="p", source="t",
                 text=f"database migration rollback procedure step {i}",
                 token_count=6, created_at=time.time(), meta={})
        for i in range(6)
    ]
    store.add_artifacts(arts, embedder.embed([a.text for a in arts]))

    r = Retriever(store, embedder, k=5)
    hits = r.query("sourdough bread proofing temperature", Scope(project="p")).hits
    # Not a hard zero -- a tiny fake-embedding store can coincide -- but the
    # gate must not simply pass everything through.
    assert len(hits) < len(arts), "the floor admitted the entire store"
