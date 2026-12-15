"""Exclusions and scope must hold before the top k, and after edge expansion."""
from __future__ import annotations

import time

from memor.embed.fake import FakeEmbedder
from memor.recall import recall
from memor.retrieve.retriever import Retriever
from memor.store.sqlite_store import SqliteStore
from memor.types import Artifact, Scope

Q = "how do we rotate the auth refresh token"


def _art(aid, project="p", text=Q, kind="session_chunk", sid=None):
    return Artifact(id=aid, kind=kind, project=project, source="t", text=text,
                    token_count=5, created_at=time.time(),
                    meta={"session_id": sid} if sid else {})


def test_own_session_and_served_hits_do_not_cost_slots(tmp_path):
    """The live session's chunks rank first (they quote the question). With k=2
    they used to fill both slots and then be filtered out, leaving nothing."""
    db = str(tmp_path / "m.db")
    e = FakeEmbedder(dim=64)
    s = SqliteStore(db, dim=e.dim)
    arts = [_art("live0", text=Q, sid="live"), _art("live1", text=Q + " ok", sid="live"),
            _art("served", text=Q + " before", sid="old"),
            _art("answer", text=Q + " via the rotation job", sid="old")]
    s.add_artifacts(arts, e.embed([a.text for a in arts]))

    r = recall(Q, "p", db, embedder=e, k=2, threshold=0.0, min_similarity=-2.0,
               session_id="live", exclude_ids={"served"})
    assert r.hit_ids == ["answer"]


def test_edge_expansion_cannot_leave_the_scope(tmp_path):
    e = FakeEmbedder(dim=64)
    s = SqliteStore(str(tmp_path / "m.db"), dim=e.dim)
    seed = _art("seed", project="p", kind="memory")
    foreign = _art("foreign", project="other", text="unrelated", kind="session_chunk")
    mine = _art("mine-src", project="p", text="unrelated too", sid="live")
    s.add_artifacts([seed, foreign, mine], e.embed([seed.text, foreign.text, mine.text]))
    s.add_edge("seed", "foreign", "derived_from")
    s.add_edge("seed", "mine-src", "derived_from")

    r = Retriever(s, e, k=8, min_similarity=-2.0)
    ids = [h.artifact.id for h in r.query(Q, Scope(project="p", exclude_session="live")).hits]
    assert ids == ["seed"]
