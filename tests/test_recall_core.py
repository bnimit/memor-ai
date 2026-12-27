from memor.recall import recall, RecallResult
from memor.store.sqlite_store import SqliteStore
from memor.embed.fake import FakeEmbedder
from memor.types import Artifact


def _seed_store(tmp_path, project="testproj"):
    e = FakeEmbedder(dim=16)
    s = SqliteStore(str(tmp_path / "m.db"), dim=16)
    arts = [
        Artifact(id="a1", kind="memory", project=project, source="distill",
                 text="we decided to use argon2 for password hashing in the auth module",
                 token_count=12, created_at=100.0,
                 meta={"mem_type": "decision", "session_id": "s1"}),
        Artifact(id="a2", kind="memory", project=project, source="distill",
                 text="the root cause of the login bug was a race condition in token refresh",
                 token_count=14, created_at=200.0,
                 meta={"mem_type": "bugfix", "session_id": "s2"}),
    ]
    s.add_artifacts(arts, e.embed([a.text for a in arts]))
    return s, e


def test_recall_returns_hits(tmp_path):
    s, e = _seed_store(tmp_path)
    result = recall("password hashing", "testproj", str(tmp_path / "m.db"),
                    embedder=e, k=8, threshold=0.0, min_similarity=-2.0)
    assert isinstance(result, RecallResult)
    assert result.hits_count > 0
    assert result.status == "ok"
    assert result.tokens_injected > 0


def test_recall_threshold_filters_low_scores(tmp_path):
    s, e = _seed_store(tmp_path)
    result = recall("completely unrelated quantum physics topic", "testproj",
                    str(tmp_path / "m.db"), embedder=e, k=8, threshold=0.99)
    assert result.status == "no_hits"
    assert result.hits_count == 0


def test_recall_empty_project(tmp_path):
    e = FakeEmbedder(dim=16)
    SqliteStore(str(tmp_path / "m.db"), dim=16)
    result = recall("anything", "nonexistent", str(tmp_path / "m.db"),
                    embedder=e, k=8, threshold=0.0)
    assert result.status == "no_hits"


def test_recall_no_db(tmp_path):
    e = FakeEmbedder(dim=16)
    result = recall("anything", "proj", str(tmp_path / "nope.db"), embedder=e)
    assert result.status == "empty_db"


def test_recall_extractive_only_status(tmp_path):
    e = FakeEmbedder(dim=16)
    s = SqliteStore(str(tmp_path / "m.db"), dim=16)
    art = Artifact(id="m1", kind="memory", project="p", source="distill",
                   text="extracted chunk about authentication patterns and security",
                   token_count=10, created_at=100.0,
                   meta={"mem_type": "extract", "session_id": "s1"})
    s.add_artifacts([art], e.embed([art.text]))
    result = recall("authentication", "p", str(tmp_path / "m.db"),
                    embedder=e, k=8, threshold=0.0, min_similarity=-2.0)
    assert result.status == "extractive_only"


def test_recall_result_has_formatted_context(tmp_path):
    s, e = _seed_store(tmp_path)
    result = recall("password hashing", "testproj", str(tmp_path / "m.db"),
                    embedder=e, k=8, threshold=0.0, min_similarity=-2.0)
    assert "## Recalled Memories" in result.formatted_context
    assert "Memor:" in result.status_message


def test_recall_max_tokens_cap(tmp_path):
    e = FakeEmbedder(dim=16)
    s = SqliteStore(str(tmp_path / "m.db"), dim=16)
    arts = [
        Artifact(id=f"a{i}", kind="memory", project="p", source="distill",
                 text=f"memory number {i} about auth patterns and security decisions " * 5,
                 token_count=200, created_at=100.0 + i,
                 meta={"mem_type": "decision", "session_id": f"s{i}"})
        for i in range(5)
    ]
    s.add_artifacts(arts, e.embed([a.text for a in arts]))
    result = recall("auth", "p", str(tmp_path / "m.db"),
                    embedder=e, k=8, threshold=0.0, max_tokens=500)
    assert result.tokens_injected <= 500
    assert result.hits_count < 5


def test_recall_max_tokens_zero_disables_cap(tmp_path):
    s, e = _seed_store(tmp_path)
    result = recall("password hashing", "testproj", str(tmp_path / "m.db"),
                    embedder=e, k=8, threshold=0.0, max_tokens=0, min_similarity=-2.0)
    assert result.hits_count > 0


def test_recall_max_tokens_always_includes_first_hit(tmp_path):
    e = FakeEmbedder(dim=16)
    s = SqliteStore(str(tmp_path / "m.db"), dim=16)
    art = Artifact(id="big", kind="memory", project="p", source="distill",
                   text="a very large memory " * 100,
                   token_count=2000, created_at=100.0,
                   meta={"mem_type": "decision", "session_id": "s1"})
    s.add_artifacts([art], e.embed([art.text]))
    result = recall("large memory", "p", str(tmp_path / "m.db"),
                    embedder=e, k=8, threshold=0.0, max_tokens=500)
    assert result.hits_count == 1


def test_recall_filters_current_session(tmp_path):
    e = FakeEmbedder(dim=16)
    s = SqliteStore(str(tmp_path / "m.db"), dim=16)
    arts = [
        Artifact(id="a1", kind="memory", project="p", source="distill",
                 text="auth pattern from old session about login security",
                 token_count=10, created_at=100.0,
                 meta={"mem_type": "decision", "session_id": "old-sess"}),
        Artifact(id="a2", kind="memory", project="p", source="distill",
                 text="auth pattern from current session about login security",
                 token_count=10, created_at=200.0,
                 meta={"mem_type": "decision", "session_id": "current-sess"}),
    ]
    s.add_artifacts(arts, e.embed([a.text for a in arts]))
    result = recall("auth login", "p", str(tmp_path / "m.db"),
                    embedder=e, k=8, threshold=0.0, session_id="current-sess")
    ids = [line for line in result.formatted_context.split("\n") if "session" in line.lower()]
    assert "current-sess" not in " ".join(ids) or result.hits_count == 1


def test_recall_exclude_ids(tmp_path):
    e = FakeEmbedder(dim=16)
    s = SqliteStore(str(tmp_path / "m.db"), dim=16)
    arts = [
        Artifact(id="a1", kind="memory", project="p", source="distill",
                 text="auth pattern about login security and password hashing",
                 token_count=10, created_at=100.0,
                 meta={"mem_type": "decision", "session_id": "s1"}),
        Artifact(id="a2", kind="memory", project="p", source="distill",
                 text="database migration strategy for postgres upgrade path",
                 token_count=10, created_at=200.0,
                 meta={"mem_type": "decision", "session_id": "s2"}),
    ]
    s.add_artifacts(arts, e.embed([a.text for a in arts]))
    result_all = recall("auth login", "p", str(tmp_path / "m.db"),
                        embedder=e, k=8, threshold=0.0, min_similarity=-2.0)
    result_excluded = recall("auth login", "p", str(tmp_path / "m.db"),
                             embedder=e, k=8, threshold=0.0,
                             exclude_ids={"a1"}, min_similarity=-2.0)
    assert result_all.hits_count > result_excluded.hits_count
    assert "a1" not in (result_excluded.hit_ids or [])


def test_a_lone_relevant_memory_is_recalled(tmp_path):
    """Min-max over a pool of one gave it the worst score, under the threshold."""
    e = FakeEmbedder(dim=16)
    s = SqliteStore(str(tmp_path / "m.db"), dim=16)
    a = Artifact(id="a", kind="session_chunk", project="p", source="claude_code",
                 text="password hashing uses argon2", token_count=5, created_at=100.0, meta={})
    s.add_artifacts([a], e.embed([a.text]))
    r = recall("password hashing uses argon2", "p", str(tmp_path / "m.db"), embedder=e)
    assert r.hit_ids == ["a"]


_FILLER = "Background detail about the ledger service and its tables. "


def test_excerpt_reaches_an_answer_at_the_end():
    from memor.recall import excerpt
    text = ("We decided on the ledger design. " + _FILLER * 40
            + "The root cause of the outage was the retry_guard flag being off.")
    out = excerpt(text, "what was the root cause of the ledger outage")
    assert out.startswith("We decided on the ledger design.")
    assert "retry_guard flag being off." in out
    assert len(out) <= 610


def test_excerpt_keeps_the_opening_unless_something_beats_it():
    from memor.recall import excerpt
    text = "The outage came from retry_guard. " + _FILLER * 40
    opening = text[:600] + "..."
    assert excerpt(text, "retry_guard outage") == opening
    assert excerpt(text, "ledger tables") == opening
    assert excerpt(text, "") == opening
    assert excerpt("short", "anything") == "short"


def test_injected_tokens_count_the_excerpt_actually_sent(tmp_path):
    from memor.recall import render_context
    from memor.tokencount import count_tokens
    from memor.types import Hit
    text = _FILLER * 40 + "The root cause was the retry_guard flag."
    a = Artifact(id="a", kind="session_chunk", project="p", source="x", text=text,
                 token_count=9999, created_at=1.0, meta={})
    out, tokens, _, _ = render_context([Hit(a, 1.0, {})], "p", "ok", query="root cause")
    sent = out.split("[session_chunk] ")[1].split("\nSource:")[0]
    assert "retry_guard" in sent and tokens == count_tokens(sent)
