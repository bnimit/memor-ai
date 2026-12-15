"""An exact identifier is found even when dense similarity finds nothing."""
from __future__ import annotations

import time

import pytest

from memor.embed.fake import FakeEmbedder
from memor.retrieve.identifiers import identifier_phrases
from memor.retrieve.retriever import Retriever
from memor.store.sqlite_store import SqliteStore
from memor.types import Artifact, Scope


@pytest.mark.parametrize("query, expected", [
    ("why does resolve_project merge two repos", ['"resolve project"']),
    ("revert 0e102a2 please", ['"0e102a2"']),
    ("look at memor/daemon.py first", ['"memor daemon py"']),
    ("the getRecallScope helper", ['"getrecallscope"']),
    ("run it with --trace off", ['"trace"']),
    ("Foo::bar and foo::bar", ['"foo bar"']),
    ("pylint says E1102 and tsc says TS2345", ['"e1102"', '"ts2345"']),
])
def test_identifiers_are_recognised(query, expected):
    assert identifier_phrases(query) == expected


@pytest.mark.parametrize("query", [
    "how do we rotate the auth refresh token",
    "e.g. the usual approach, i.e. the default",
    "version 3.5 of it in 2026",
    "a well-known re-distill step",
    "we hash with argon2, not sha256, on python3",
    "deadbeef cafe",
])
def test_plain_language_has_no_identifiers(query):
    assert identifier_phrases(query) == []


def _store(tmp_path, texts):
    e = FakeEmbedder(dim=64)
    s = SqliteStore(str(tmp_path / "m.db"), dim=e.dim)
    arts = [Artifact(id=f"d{i}", kind="session_chunk", project="p", source="t",
                     text=t, token_count=5, created_at=time.time())
            for i, t in enumerate(texts)]
    s.add_artifacts(arts, e.embed(texts))
    return s, e


def _ids(s, e, query):
    # A floor no FakeEmbedder pair reaches unless identical: dense is empty.
    r = Retriever(s, e, k=4, min_similarity=0.999)
    return [h.artifact.id for h in r.query(query, Scope(project="p")).hits]


def test_rare_identifier_is_retrieved_when_dense_is_empty(tmp_path):
    s, e = _store(tmp_path, [
        "spaces in a path silently split the project in resolve_project",
        "unrelated notes about the dashboard colours",
    ])
    assert _ids(s, e, "why does resolve_project merge two folders") == ["d0"]


def test_plain_words_still_return_nothing_when_dense_is_empty(tmp_path):
    s, e = _store(tmp_path, [
        "spaces in a path silently split the project in resolve_project",
        "the dashboard colours were chosen for contrast",
    ])
    assert _ids(s, e, "what colours does the dashboard use") == []


def test_a_common_identifier_is_not_evidence(tmp_path):
    s, e = _store(tmp_path, [f"edited main.py again, pass {i}" for i in range(60)])
    assert _ids(s, e, "what changed in main.py") == []
