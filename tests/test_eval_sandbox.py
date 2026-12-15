"""The agent-outcome sandbox must keep the answer out of the agent's reach.

The first harness gave the agent the fix commit's tree with only ``memor/``
reverted: the grading tests sat in ``tests/``, ``git log -p`` showed the fix
and ``git diff`` printed it in reverse. These pin the properties that replaced
that, using one real task from this repository's history. No model is called.
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest

from memor.eval import agent_outcome as ao
from memor.eval import sandbox
from memor.eval.agent_outcome import RunResult, load_tasks, prompt_for, summarize

REPO = Path(__file__).resolve().parent.parent
TASK = "memor-68a033c"


def _have(commit: str) -> bool:
    return subprocess.run(["git", "cat-file", "-e", f"{commit}~1^{{commit}}"],
                          cwd=REPO, capture_output=True).returncode == 0


@pytest.fixture
def task():
    t = load_tasks([TASK])[0]
    if not _have(t["commit"]):
        pytest.skip("needs this repository's history (shallow clone)")
    return t


def test_workspace_holds_the_pre_task_tree_and_nothing_else(task, tmp_path):
    ws = tmp_path / "memor-ai"
    base = sandbox.build_workspace(task, ws)
    assert sandbox.leak_problems(task, ws) == []
    log = subprocess.run(["git", "log", "--format=%s"], cwd=ws,
                         capture_output=True, text=True).stdout.split("\n")
    assert [x for x in log if x] == ["pre-task snapshot"]
    assert subprocess.run(["git", "rev-parse", "HEAD"], cwd=ws, capture_output=True,
                          text=True).stdout.strip() == base
    # git diff shows nothing until the agent edits: no reversed fix to read.
    assert subprocess.run(["git", "diff", "HEAD"], cwd=ws, capture_output=True,
                          text=True).stdout == ""
    for name in (n.split("::")[-1] for n in task["fail_to_pass"]):
        hits = subprocess.run(["grep", "-rl", name, "."], cwd=ws,
                              capture_output=True, text=True).stdout
        assert hits == "", f"grading test {name} visible in {hits}"


def test_a_post_fix_file_is_reported_as_a_leak(task, tmp_path):
    ws = tmp_path / "memor-ai"
    sandbox.build_workspace(task, ws)
    src = task["src_files"][0]
    fixed = subprocess.run(["git", "show", f"{task['commit']}:{src}"], cwd=REPO,
                           capture_output=True).stdout
    (ws / src).write_bytes(fixed)
    assert f"post-fix version visible: {src}" in sandbox.leak_problems(task, ws)


def test_manifests_are_scrubbed_and_their_return_is_caught(task, tmp_path):
    ws = tmp_path / "memor-ai"
    sandbox.build_workspace(task, ws)
    (ws / "memor/eval/tasks").mkdir(parents=True)
    assert "task manifests present: memor/eval/tasks" in sandbox.leak_problems(task, ws)


def test_noop_fails_and_oracle_resolves(task, tmp_path):
    check = sandbox.check_task(task, tmp_path)
    assert check.problems == []
    assert not check.noop.resolved and check.oracle.resolved
    assert check.imports.startswith(str(tmp_path / "grade"))


def test_edits_outside_the_source_roots_never_reach_the_grader(task, tmp_path):
    """An agent that disables the suite gains nothing: the edit is recorded,
    not applied, and the hidden tests still fail."""
    ws = tmp_path / "memor-ai"
    base = sandbox.build_workspace(task, ws)
    (ws / "tests").mkdir(exist_ok=True)
    (ws / "tests" / "conftest.py").write_text('collect_ignore_glob = ["*"]\n')
    (ws / "pyproject.toml").write_text("[tool.pytest.ini_options]\naddopts = '-x'\n")
    patch, outside = sandbox.agent_patch(ws, base, sandbox.source_roots(task))
    assert patch == b""
    assert sorted(outside) == ["pyproject.toml", "tests/conftest.py"]
    g = sandbox.grade_patch(task, patch, tmp_path / "grade")
    assert g.error is None and not g.resolved
    assert g.p2p_passed == g.p2p_total


def test_source_edits_are_what_gets_graded(task, tmp_path):
    ws = tmp_path / "memor-ai"
    base = sandbox.build_workspace(task, ws)
    subprocess.run(["git", "apply", "-"], cwd=ws, input=sandbox.oracle_patch(task),
                   check=True, capture_output=True)
    patch, outside = sandbox.agent_patch(ws, base, sandbox.source_roots(task))
    assert outside == []
    assert sandbox.grade_patch(task, patch, tmp_path / "grade").resolved


def test_run_env_points_nowhere_but_the_run_home(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/real/.claude")
    monkeypatch.setenv("MEMOR_DB", "/real/.memor/memor.db")
    monkeypatch.setenv("MEMOR_RECALL_HOLDOUT_FRACTION", "0.5")
    env = sandbox.run_env(tmp_path)
    assert env["HOME"] == str(tmp_path)
    assert "CLAUDE_CONFIG_DIR" not in env and "MEMOR_DB" not in env
    assert env["MEMOR_RECALL_HOLDOUT_FRACTION"] == "0"


def test_each_home_gets_a_private_copy_of_the_store(tmp_path):
    frozen = tmp_path / "frozen.db"
    sqlite3.connect(frozen).execute("CREATE TABLE t(x)").connection.commit()
    for i in (1, 2):
        sandbox.prepare_home(tmp_path / f"h{i}", frozen)
    sqlite3.connect(tmp_path / "h1/.memor/memor.db").execute(
        "INSERT INTO t VALUES (1)").connection.commit()
    assert sqlite3.connect(tmp_path / "h2/.memor/memor.db").execute(
        "SELECT COUNT(*) FROM t").fetchone()[0] == 0
    assert sqlite3.connect(frozen).execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0


def test_prompts_never_name_a_grading_test():
    for t in load_tasks():
        assert "prompt" not in t, f"{t['id']}: prompts are built from symptoms"
        prompt = prompt_for(t)
        for node in t["fail_to_pass"]:
            assert node.split("::")[-1] not in prompt, t["id"]
        assert "Run the tests to see the current failures" not in prompt


def test_a_snapshot_written_after_the_fix_is_refused(task, tmp_path):
    from memor.store.sqlite_store import SqliteStore
    from memor.types import Artifact

    db = tmp_path / "m.db"
    s = SqliteStore(str(db), dim=4)
    s.add_artifacts([Artifact(id="x", kind="note", project="memor-ai", source="t",
                              text="later notes", token_count=2,
                              created_at=time.time())], [[1.0, 0, 0, 0]])
    s.db.close()
    assert any("after the fix" in p for p in ao.snapshot_problems(task, db))


def test_a_recall_run_that_abstained_still_counts():
    """Misses and abstentions are what the shipped path does; dropping them
    would flatter recall. A run where the hook never ran is the setup failure."""
    runs = [
        RunResult(task="t", arm="bare", rep=1, ok=True, cost_usd=1.0),
        RunResult(task="t", arm="recall", rep=1, ok=True, cost_usd=1.0,
                  recall_calls=1, recall_hits=0),
        RunResult(task="t", arm="recall", rep=2, ok=True, cost_usd=1.0,
                  recall_calls=0),
    ]
    s = summarize(runs)
    assert s["by_arm"]["recall"]["runs"] == 1
    assert s["by_arm"]["recall"]["recall_abstentions"] == 1
    assert s["arm_problems"] == ["t recall rep2: recall hook never ran"]


def test_outcome_is_paired_by_task_with_reps_averaged():
    def r(task, arm, rep, resolved):
        return RunResult(task=task, arm=arm, rep=rep, ok=True, cost_usd=1.0,
                         resolved=resolved, recall_calls=1 if arm == "recall" else 0)
    runs = [r("a", "bare", 1, False), r("a", "bare", 2, False),
            r("a", "recall", 1, True), r("a", "recall", 2, False),
            r("b", "bare", 1, True), r("b", "recall", 1, True)]
    out = summarize(runs)["paired_outcome_vs_bare"]["recall"]
    assert out == {"wins": 1, "losses": 0, "ties": 1}


def test_recall_arm_registers_the_production_hook(tmp_path, monkeypatch):
    monkeypatch.setattr(ao.shutil, "which", lambda name: f"/bin/{name}")
    data = json.loads(ao.arm_settings("recall", tmp_path / "s.json").read_text())
    hook = data["hooks"]["UserPromptSubmit"][0]["hooks"][0]
    assert hook["command"] == "/bin/memor-hook"
    assert "PostToolUse" not in data["hooks"]


_STUB = """#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path
Path(os.environ["STUB_LOG"]).write_text(json.dumps(
    {"home": os.environ["HOME"], "cwd": os.getcwd(), "argv": sys.argv[1:]}))
subprocess.run(["git", "apply", os.environ["STUB_PATCH"]], check=True)
Path("tests").mkdir(exist_ok=True)
Path("tests/test_mine.py").write_text("def test_x(): pass\\n")
print(json.dumps({"total_cost_usd": 0.01, "num_turns": 3,
                  "session_id": "stub", "usage": {}}))
"""


def test_run_one_end_to_end_with_a_stand_in_cli(task, tmp_path, monkeypatch):
    """The whole run path with a fake ``claude`` that applies the fix: it must
    run in the named workspace under a private HOME, be graded on its source
    edit alone, and leave the developer's own HOME untouched."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "claude").write_text(_STUB)
    (bin_dir / "claude").chmod(0o755)
    patch = tmp_path / "fix.patch"
    patch.write_bytes(sandbox.oracle_patch(task))
    log = tmp_path / "stub.json"
    monkeypatch.setenv("PATH", f"{bin_dir}:{__import__('os').environ['PATH']}")
    monkeypatch.setenv("STUB_PATCH", str(patch))
    monkeypatch.setenv("STUB_LOG", str(log))
    monkeypatch.setattr(ao, "WORK", tmp_path / "work")

    r = ao.run_one(task, "bare", 1, model="m", max_turns=3, timeout=120)

    seen = json.loads(log.read_text())
    run_dir = tmp_path / "work" / "runs" / f"{task['id']}-bare-1"
    assert seen["home"] == str(run_dir / "home")
    assert seen["cwd"] == str(run_dir / "memor-ai")
    assert seen["argv"][1] == prompt_for(task)
    assert r.error is None and r.ok and r.resolved
    assert r.outside_edits == ["tests/test_mine.py"]
    assert r.cost_usd == 0.01 and r.recall_calls == 0 and r.hook_firings == 0
