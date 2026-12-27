"""Arm C delivers hand-picked evidence exactly as recall delivers memory.

The arm only answers its question -- is this evidence useful once delivered --
if delivery is the same as the shipped path's. These pin that, the checks that
keep the evidence from being the answer, and the harness accounting.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from memor.eval import agent_outcome as ao
from memor.eval import evidence, sandbox
from memor.eval.agent_outcome import RunResult, load_tasks, summarize
from memor.types import Artifact

REPO = Path(__file__).resolve().parent.parent
PROMPT = "why does the proxy file my Codex session under the wrong project name today"


def _art(i, text, created=1000.0, **meta):
    return Artifact(id=f"e{i}", kind="memory", project="p", source="evidence",
                    text=text, token_count=max(1, len(text.split())),
                    created_at=created, meta={"mem_type": "lesson", **meta})


def _ctx(resp):
    return resp["hookSpecificOutput"]["additionalContext"]


def test_delivery_matches_the_recall_hook_but_for_the_score(tmp_path):
    """The real hook and the evidence hook, given the same single item, must
    render the same block; only the score can differ."""
    from memor.embed.fake import FakeEmbedder
    from memor.hook_server import handle_request
    from memor.store.sqlite_store import SqliteStore

    e = FakeEmbedder(dim=32)
    db = str(tmp_path / "m.db")
    s = SqliteStore(db, dim=e.dim)
    item = Artifact(id="m1", kind="memory", project="memor-ai", source="distill",
                    text="Project directories with a space were split on the dash "
                         "the proxy codex session project name",
                    token_count=20, created_at=time.time() - 86400,
                    meta={"mem_type": "lesson"})
    s.add_artifacts([item], e.embed([item.text]))
    req = {"cwd": str(tmp_path / "memor-ai"), "prompt": PROMPT, "session_id": "x"}
    os.environ["MEMOR_MIN_SIMILARITY"] = "-2"
    try:
        real = _ctx(handle_request(req, db_path=db, embedder=e))
    finally:
        del os.environ["MEMOR_MIN_SIMILARITY"]
    ours = _ctx(evidence.respond(req, [item], set())[0])

    def norm(text):
        return re.sub(r"\d\.\d\d+ top score|score: \d\.\d+", "SCORE", text)
    assert "### 1. [lesson]" in real, "sanity: the real hook recalled the item"
    assert norm(ours) == norm(real)


def test_the_prompts_budget_applies_and_a_trivial_prompt_gets_nothing():
    from memor.query_complexity import route_query

    items = [_art(i, "word " * 400) for i in range(10)]
    _, got, tokens = evidence.respond({"prompt": PROMPT}, items, set())
    assert 0 < len(got) < len(items)
    assert tokens <= max(route_query(PROMPT).max_tokens, items[0].token_count)

    resp, got, _ = evidence.respond({"prompt": "ok"}, items, set())
    assert got == [] and "skipped" in _ctx(resp)


def test_the_hook_serves_each_item_once_per_session_and_logs_it(tmp_path):
    items = [_art(1, "first lesson about project names"), _art(2, "second lesson")]
    ev = tmp_path / "evidence.json"
    evidence.write_run_file(items, ev)
    env = dict(os.environ, HOME=str(tmp_path), **{evidence.ENV_FILE: str(ev)})
    req = json.dumps({"prompt": PROMPT, "cwd": str(tmp_path), "session_id": "s"})

    def call():
        out = subprocess.run([sys.executable, "-m", "memor.eval.evidence"], input=req,
                             capture_output=True, text=True, env=env, cwd=REPO)
        assert out.returncode == 0, out.stderr
        return _ctx(json.loads(out.stdout))

    assert "first lesson" in call()
    assert "No relevant" not in call() and "first lesson" not in call()
    calls, ids, tokens = evidence.delivered(tmp_path)
    assert calls == 3 and ids == ["e1", "e2"] and tokens > 0


def test_evidence_that_postdates_or_contains_the_fix_is_refused():
    task = {"fail_to_pass": ["tests/t.py::test_spaces_survive"]}
    fix = (b"+++ b/memor/x.py\n"
           b"+    return decode_with_spaces(tokens, joiner=' ')\n+    x = 1\n")
    items = [_art(1, "fine, from before", created=100.0),
             _art(2, "written later", created=500.0),
             _art(3, "see test_spaces_survive", created=100.0),
             _art(4, "we do return decode_with_spaces(tokens, joiner=' ') now", created=100.0)]
    probs = evidence.problems(task, items, cutoff=400.0, fix_patch=fix)
    assert probs[0] == "e2: created at or after the fix"
    assert probs[1] == "e3: names grading test test_spaces_survive"
    assert probs[2].startswith("e4: contains a line of the fix")
    assert len(probs) == 3


def test_the_starter_case_evidence_is_clean():
    t = load_tasks(["memor-1414f72"])[0]
    if subprocess.run(["git", "cat-file", "-e", "1414f72~1^{commit}"], cwd=REPO,
                      capture_output=True).returncode:
        pytest.skip("needs this repository's history")
    items = evidence.load_items(t, None)
    cutoff = float(sandbox._git(["log", "-1", "--format=%at", t["commit"]]).stdout)
    assert evidence.problems(t, items, cutoff, sandbox.oracle_patch(t)) == []


def test_artifact_evidence_is_read_from_the_frozen_store(tmp_path):
    from memor.embed.fake import FakeEmbedder
    from memor.store.sqlite_store import SqliteStore

    e = FakeEmbedder(dim=8)
    db = tmp_path / "m.db"
    s = SqliteStore(str(db), dim=8)
    s.add_artifacts([_art(9, "stored lesson")], e.embed(["stored lesson"]))
    s.db.close()
    got = evidence.load_items({"id": "t", "evidence": [{"artifact_id": "e9"}]}, db)
    assert [a.text for a in got] == ["stored lesson"]
    with pytest.raises(ValueError):
        evidence.load_items({"id": "t", "evidence": [{"artifact_id": "nope"}]}, db)


def _r(task, arm, rep, resolved, **kw):
    kw.setdefault("recall_calls", 1 if arm == "recall" else 0)
    kw.setdefault("evidence_calls", 1 if arm == "evidence" else 0)
    return RunResult(task=task, arm=arm, rep=rep, ok=True, cost_usd=1.0,
                     resolved=resolved, **kw)


def test_summary_pairs_recall_against_evidence():
    runs = [_r("a", "bare", 1, False), _r("a", "evidence", 1, True, delivered_ids=["x"]),
            _r("a", "recall", 1, False),
            _r("b", "bare", 1, True), _r("b", "evidence", 1, True, delivered_ids=["y"]),
            _r("b", "recall", 1, True, delivered_ids=["y"])]
    s = summarize(runs)
    assert s["paired_outcome_vs_bare"]["evidence"] == {"wins": 1, "losses": 0, "ties": 1}
    assert s["paired_outcome_vs_bare"]["recall_vs_evidence"] == {
        "wins": 0, "losses": 1, "ties": 1}
    assert s["by_arm"]["recall"]["runs_delivering_nothing"] == 1


def test_an_evidence_run_whose_hook_never_ran_is_a_setup_failure():
    s = summarize([_r("a", "evidence", 1, True, evidence_calls=0)])
    assert s["by_arm"]["evidence"]["runs"] == 0
    assert s["arm_problems"] == ["a evidence rep1: evidence hook never ran"]


def test_tasks_without_evidence_skip_the_arm(monkeypatch, tmp_path):
    called = []
    monkeypatch.setattr(ao, "WORK", tmp_path)
    monkeypatch.setattr(ao, "load_tasks", lambda ids=None: [
        {"id": "plain", "commit": "c"},
        {"id": "rich", "commit": "c", "evidence": [{"text": "x"}]}])
    monkeypatch.setattr(evidence, "load_items", lambda t, db: [])
    monkeypatch.setattr(evidence, "problems", lambda *a: [])
    monkeypatch.setattr(sandbox, "_git", lambda *a, **k: type(
        "R", (), {"stdout": b"0"})())
    monkeypatch.setattr(sandbox, "oracle_patch", lambda t: b"")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "dummy")

    def fake_run(task, arm, rep, **kw):
        called.append((task["id"], arm))
        return _r(task["id"], arm, rep, True)
    monkeypatch.setattr(ao, "run_one", fake_run)
    ao.main(["--reps", "1", "--skip-check", "--arms", "bare", "evidence",
             "--out", str(tmp_path / "o.jsonl")])
    assert called == [("plain", "bare"), ("rich", "bare"), ("rich", "evidence")]


_STUB = """#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
settings = json.load(open(args[args.index("--settings") + 1]))
hook = settings["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
req = {"prompt": args[1], "cwd": os.getcwd(), "session_id": "stub",
       "hook_event_name": "UserPromptSubmit"}
out = subprocess.run(hook, shell=True, input=json.dumps(req), capture_output=True,
                     text=True)
ctx = json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]
open(os.environ["STUB_SEEN"], "w").write(ctx)
print(json.dumps({"total_cost_usd": 0.02, "num_turns": 1, "session_id": "stub",
                  "usage": {}}))
"""


def test_evidence_run_end_to_end_with_a_stand_in_cli(tmp_path, monkeypatch):
    """A fake ``claude`` that fires the UserPromptSubmit hook from the settings
    it is given, as Claude Code does: the evidence must reach it, and the run
    must account for what was delivered."""
    t = load_tasks(["memor-1414f72"])[0]
    if subprocess.run(["git", "cat-file", "-e", "1414f72~1^{commit}"], cwd=REPO,
                      capture_output=True).returncode:
        pytest.skip("needs this repository's history")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "claude").write_text(_STUB)
    (bin_dir / "claude").chmod(0o755)
    seen = tmp_path / "seen.txt"
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("STUB_SEEN", str(seen))
    monkeypatch.setenv("PYTHONPATH", str(REPO))
    monkeypatch.setattr(ao, "WORK", tmp_path / "work")

    r = ao.run_one(t, "evidence", 1, model="m", max_turns=1, timeout=120)

    assert seen.exists(), r.error
    assert "Gesture App" in seen.read_text()
    assert f"## Recalled Memories (project: {REPO.name})" in seen.read_text()
    assert r.error is None and r.evidence_calls == 1
    assert r.delivered_ids == ["evidence:0e102a2:spaces"]
    assert not r.resolved  # the stub changed no source
    ws = tmp_path / "work" / "runs" / "memor-1414f72-evidence-1" / REPO.name
    assert ws.is_dir()  # or the scan below passes by finding nothing
    assert not any("0e102a2" in p.read_text(errors="ignore")
                   for p in ws.rglob("*.json")), "evidence must not be in the workspace"
