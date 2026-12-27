"""Reranking the candidates of a search the model asked for."""
from __future__ import annotations

import time

import pytest

from memor.embed.fake import FakeEmbedder
from memor.recall import recall
from memor.retrieve import rerank
from memor.store.sqlite_store import SqliteStore
from memor.types import Artifact


@pytest.fixture
def db(tmp_path):
    path, e = str(tmp_path / "m.db"), FakeEmbedder(dim=16)
    texts = [f"deploy note number {i} about the staging cluster" for i in range(20)]
    arts = [Artifact(f"s:{i}", "memory" if i == 7 else "session_chunk", "p", "x", t, 8,
                     time.time(), {"session_id": "s"}) for i, t in enumerate(texts)]
    SqliteStore(path, dim=16).add_artifacts(arts, e.embed(texts))
    return path, e


def _recall(db, **kw):
    return recall("deploy note", "p", db[0], embedder=db[1], k=4, threshold=-9, min_similarity=-2,
                  **kw).hit_ids


class Model:
    def __init__(self, want):
        self.want = want

    def score(self, query, texts):
        return [float(f"number {self.want} " in t) for t in texts]


def test_the_best_reading_match_comes_first(db, monkeypatch):
    monkeypatch.setattr(rerank, "available", lambda: True)
    before = _recall(db)
    want = next(i for i in range(20) if f"s:{i}" not in before)
    monkeypatch.setattr(rerank, "load", lambda: Model(want))
    ids = _recall(db, rerank=True)
    assert ids[0] == f"s:{want}" and len(ids) == 4
    assert "s:7" in ids  # the slot kept for distilled memories
    assert _recall(db) == before  # and only when asked


def test_without_the_model_recall_still_answers(db, monkeypatch, capsys):
    def broken():
        raise OSError("offline")
    monkeypatch.setattr(rerank, "available", lambda: True)
    monkeypatch.setattr(rerank, "load", broken)
    assert len(_recall(db, rerank=True)) == 4
    out = capsys.readouterr()
    assert "offline" in out.err and not out.out  # stdout is the MCP protocol
    monkeypatch.undo()
    monkeypatch.setenv("MEMOR_RERANK", "0")
    assert not rerank.available()
    assert _recall(db, rerank=True) == _recall(db)
