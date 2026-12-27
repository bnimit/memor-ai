"""Two dashboard tabs at once must read the same figures as one.

FastAPI runs each endpoint on a worker thread, and the page asks for a dozen at
a time. They used to share one SQLite connection, whose statements are not
isolated between threads: a second tab made endpoints fail, or worse, answer
with another query's rows and status 200.
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from memor.embed.fake import FakeEmbedder
from memor.store.sqlite_store import SqliteStore
from memor.types import Artifact

PATHS = ("/api/summary", "/api/projects", "/api/recalls?limit=50",
         "/api/agent-breakdown", "/api/cross-tool", "/api/efficiency",
         "/api/recall-trend?days=30", "/api/quality", "/api/memories",
         "/api/savings-periods?days=365", "/api/savings-value?days=30",
         "/api/agent-desk?agent=claude")


def _seed(path: str) -> None:
    s = SqliteStore(path, dim=16)
    now = time.time()
    arts = [Artifact(id=f"m{i}", kind="memory", project=f"p{i % 7}", source="distill",
                     text=f"memory number {i}", token_count=5, created_at=now - i * 600,
                     meta={"mem_type": "fact"}) for i in range(200)]
    s.add_artifacts(arts, FakeEmbedder(dim=16).embed([a.text for a in arts]))
    for i in range(300):
        rid = s.log_recall(f"p{i % 7}", f"q{i}", 1, 0.8, 50, 20.0, "ok", f"s{i}",
                           agent=("claude", "cursor", "codex")[i % 3])
        s.record_recall_candidates(rid, [f"m{i % 200}"])
        s.resolve_outcomes([(rid, f"m{i % 200}", ("used", "unused")[i % 2], "ngram")])
        s.record_proxy_savings({
            "timestamp": now - i * 3600, "agent": "claude", "provider": "hook",
            "session_id": f"s{i}", "tokens_before": 1000 + i, "tokens_after": 400,
            "content_types": {"log": 1}, "passthrough": 0})
    s.db.close()


def test_two_tabs_read_what_one_tab_reads(tmp_path):
    path = str(tmp_path / "tabs.db")
    _seed(path)
    from memor.dashboard.server import create_app

    with TestClient(create_app(path), raise_server_exceptions=False) as client:
        def get(p):
            r = client.get(p)
            return r.status_code, json.dumps(r.json(), sort_keys=True) if r.status_code == 200 else r.text

        alone = {p: get(p) for p in PATHS}
        assert all(code == 200 for code, _ in alone.values())
        wrong = []
        with ThreadPoolExecutor(12) as pool:
            for _ in range(12):
                both = [p for p in PATHS for _ in (0, 1)]
                for p, got in zip(both, pool.map(get, both)):
                    if got != alone[p]:
                        wrong.append((p, got[0]))
    assert wrong == []


def test_first_load_from_two_tabs_opens_the_store_once(tmp_path, monkeypatch):
    """Opening runs migrations. Two threads doing that together can collide."""
    path = str(tmp_path / "cold.db")
    _seed(path)
    from memor.dashboard import server

    opened = []

    class Counted(SqliteStore):
        def __init__(self, *args, **kwargs):
            opened.append(1)
            time.sleep(0.05)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(server, "SqliteStore", Counted)
    with TestClient(server.create_app(path)) as client, ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda p: client.get(p).status_code, PATHS))
    assert set(codes) == {200}
    assert len(opened) == 1


def test_a_second_connection_sees_the_same_store(tmp_path):
    path = str(tmp_path / "two.db")
    _seed(path)
    first = SqliteStore(path, dim=16)
    second = first.another_connection()
    assert second.db is not first.db
    first.log_recall("p9", "written by the first", 0, 0.0, 0, 1.0, "no_hits", "s")
    assert second.get_recent_recalls(limit=1)[0]["query_preview"] == "written by the first"
    vec = FakeEmbedder(dim=16).embed(["memory number 3"])[0]
    from memor.types import Scope
    assert second.search(vec, Scope(project="p3", kinds=["memory"]), k=1)
    second.db.close()
    assert first.get_recent_recalls(limit=1)
