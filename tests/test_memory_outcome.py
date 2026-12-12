"""The memory eval's machinery, without running an agent.

Every property the harness claims to enforce is checked here: the arms differ
only in the settings file, the recall hook serves the store it is given and
nothing else, a checkout carries no history to read the answer from, and a run
whose arm did not do its job is never counted.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from memor.eval import memory_outcome as mo
from memor.eval.memory_outcome import RunResult

REPO = Path(__file__).resolve().parent.parent

TRANSCRIPT = (
    '{"type":"user","timestamp":"2026-05-01T10:00:00Z","sessionId":"sess-a",'
    '"message":{"role":"user","content":"recall misses relevant memories about the '
    'similarity floor in the retriever"}}\n'
    '{"type":"assistant","timestamp":"2026-05-01T10:00:05Z","sessionId":"sess-a",'
    '"message":{"role":"assistant","content":[{"type":"text","text":"Root cause: the '
    'similarity floor in the retriever was 0.0, but these static embeddings score a good '
    'match near 0.05, so the floor rejected relevant memories. Lowered the floor to -0.05 '
    'and pinned every caller to the same constant."}]}}\n'
)


def _seeded(tmp_path):
    from memor.embed.fake import FakeEmbedder

    transcript = tmp_path / "a.jsonl"
    transcript.write_text(TRANSCRIPT)
    embedder = FakeEmbedder(dim=16)
    db = tmp_path / "store.db"
    seed = mo.seed_store(transcript, db, embedder=embedder)
    return db, embedder, seed


def _prompt(cwd: Path) -> dict:
    # A session id per call: the hook dedups what it already injected into a
    # session, in module state, so reusing one id across tests would starve
    # the later test. Each real hook call is its own process.
    #
    # The prompt shares words with the stored answer, because FakeEmbedder is
    # a 16-bucket bag of words: these tests are about plumbing, not ranking.
    return {"hook_event_name": "UserPromptSubmit", "session_id": f"sess-{cwd.parent.name}",
            "cwd": str(cwd),
            "prompt": "the hook rejected relevant memories: root cause the similarity floor "
                      "was 0.0 but static embeddings score a good match near 0.05"}


# -- arms ----------------------------------------------------------------------


def test_bare_arm_registers_nothing(tmp_path):
    path = mo.arm_settings("bare", tmp_path / "s.json")
    assert json.loads(path.read_text()) == {}


@pytest.mark.parametrize("arm", ["memory", "placebo"])
def test_recall_arms_register_one_prompt_hook_bound_to_their_store(tmp_path, arm):
    db, log = tmp_path / "store.db", tmp_path / "recall.jsonl"
    settings = json.loads(mo.arm_settings(arm, tmp_path / "s.json",
                                          db_path=db, log_path=log).read_text())
    assert list(settings["hooks"]) == ["UserPromptSubmit"]
    (entry,) = settings["hooks"]["UserPromptSubmit"]
    (hook,) = entry["hooks"]
    assert str(db) in hook["command"] and str(log) in hook["command"]
    # The task checkout's own memor is the code under test; -P keeps it off
    # the hook's import path.
    assert " -P -m memor.eval.recall_hook" in hook["command"]


def test_a_recall_arm_without_a_store_is_refused(tmp_path):
    with pytest.raises(ValueError):
        mo.arm_settings("memory", tmp_path / "s.json")
    with pytest.raises(ValueError):
        mo.arm_settings("treatment", tmp_path / "s.json")


# -- the store and the hook ------------------------------------------------------


def test_seeding_runs_production_ingest_and_distill(tmp_path):
    _, _, seed = _seeded(tmp_path)
    assert seed["chunks"] >= 2


def test_the_hook_serves_the_seeded_store(tmp_path):
    from memor.eval.recall_hook import serve

    db, embedder, _ = _seeded(tmp_path)
    work = tmp_path / mo.PROJECT
    work.mkdir()
    response, record = serve(_prompt(work), str(db), embedder=embedder)
    context = response["hookSpecificOutput"]["additionalContext"]
    assert record["recalled"]
    assert "0.05" in context
    assert mo.lesson_reached([record], ["0.05"])
    assert not mo.lesson_reached([record], ["0.05", "nowhere-in-the-store"])


def test_the_hook_ignores_the_users_holdout_and_proxy(tmp_path, monkeypatch):
    """Track A's holdout or a proxied config must not turn the arm off."""
    from memor import hook_server
    from memor.eval.recall_hook import serve

    db, embedder, _ = _seeded(tmp_path)
    work = tmp_path / mo.PROJECT
    work.mkdir()
    monkeypatch.setenv("MEMOR_RECALL_HOLDOUT_FRACTION", "1")
    monkeypatch.setattr("memor.config.is_proxy_agent", lambda agent: True)
    original = hook_server._proxy_is_serving_recall
    monkeypatch.setattr(hook_server, "_proxy_is_serving_recall", lambda *a, **k: True)
    patched = hook_server._proxy_is_serving_recall

    _, record = serve(_prompt(work), str(db), embedder=embedder)
    assert record["recalled"]
    # And both overrides were undone.
    import os
    assert os.environ["MEMOR_RECALL_HOLDOUT_FRACTION"] == "1"
    assert hook_server._proxy_is_serving_recall is patched is not original


def test_the_hook_never_touches_the_users_store(tmp_path, monkeypatch):
    from memor.eval.recall_hook import serve

    db, embedder, _ = _seeded(tmp_path)
    work = tmp_path / mo.PROJECT
    work.mkdir()
    home = tmp_path / "home"
    monkeypatch.setattr("memor.hook_server.DEFAULT_DB", str(home / ".memor" / "memor.db"))
    serve(_prompt(work), str(db), embedder=embedder)
    assert not (home / ".memor").exists()


# -- checkouts -------------------------------------------------------------------


def _have(commit: str) -> bool:
    return subprocess.run(["git", "cat-file", "-e", f"{commit}^{{commit}}"],
                          cwd=REPO, capture_output=True).returncode == 0


@pytest.mark.skipif(not _have("87cdd25"), reason="needs full history (shallow clone)")
def test_a_snapshot_is_the_parent_plus_the_new_tests_and_has_no_history(tmp_path):
    work = mo.snapshot("87cdd25", ["tests/test_worktree_project.py"],
                       tmp_path / mo.PROJECT)
    # The fix's tests are present; the fix is not.
    assert (work / "tests" / "test_worktree_project.py").exists()
    assert "_main_repo_root" not in (work / "memor" / "project.py").read_text()
    # One commit, no remotes, no other refs: nothing to read the answer from.
    log = subprocess.run(["git", "log", "--all", "--format=%s"], cwd=work,
                         capture_output=True, text=True).stdout.split("\n")
    assert [line for line in log if line] == ["baseline"]
    assert subprocess.run(["git", "remote"], cwd=work, capture_output=True,
                          text=True).stdout == ""
    # And it resolves to the shared project name every session uses.
    from memor.project import resolve_project
    assert resolve_project(str(work)) == mo.PROJECT


# -- what counts -----------------------------------------------------------------


def _r(arm, *, pair="p", rep=1, cost=1.0, resolved=True, recalls=0, recalled=False,
       ok=True, stage="b", lesson=False):
    return RunResult(pair=pair, stage=stage, arm=arm, rep=rep, ok=ok, cost_usd=cost,
                     resolved=resolved, recalls=recalls, recalled=recalled,
                     num_turns=10, lesson_in_context=lesson)


def test_a_recall_arm_that_injected_nothing_is_not_data():
    broken = _r("memory", recalls=1, recalled=False)
    assert not mo.counts_as_data(broken)
    assert mo.arm_problems([broken]) == ["p memory rep1: nothing was injected"]


def test_a_control_where_recall_ran_is_not_data():
    leaked = _r("bare", recalls=1)
    assert not mo.counts_as_data(leaked)
    assert "recall hook ran" in mo.arm_problems([leaked])[0]


def test_session_a_is_never_counted_as_an_arm():
    assert not mo.counts_as_data(_r("bare", stage="a"))


def test_summary_pairs_within_pair_and_rep():
    results = [
        _r("bare", cost=1.0), _r("memory", cost=0.8, recalls=1, recalled=True, lesson=True),
        _r("placebo", cost=1.1, recalls=1, recalled=True),
        _r("bare", rep=2, cost=2.0, resolved=False),
        _r("memory", rep=2, cost=1.0, recalls=1, recalled=False),  # broken: excluded
    ]
    s = mo.summarize(results)
    assert s["excluded_runs"] == 1
    assert s["by_arm"]["memory"]["runs"] == 1
    assert s["by_arm"]["memory"]["lesson_in_context"] == 1
    row1, row2 = s["paired"]
    assert row1["memory_cost_delta_pct"] == -20.0
    assert row1["placebo_cost_delta_pct"] == 10.0
    assert "memory_cost_delta_pct" not in row2


def _cells(costs, *, resolved=None):
    """One pair-rep per entry of ``costs``: (bare, memory, placebo) cost."""
    out = []
    for i, (b, m, p) in enumerate(costs):
        ok = (resolved or {}).get(i, {})
        out += [_r("bare", pair=f"p{i}", cost=b, resolved=ok.get("bare", True)),
                _r("memory", pair=f"p{i}", cost=m, recalls=1, recalled=True,
                   resolved=ok.get("memory", True)),
                _r("placebo", pair=f"p{i}", cost=p, recalls=1, recalled=True,
                   resolved=ok.get("placebo", True))]
    return out


def test_mean_ci_matches_a_hand_computed_interval():
    # mean 2, sd sqrt(2), n 2: half-width 12.706 * sqrt(2) / sqrt(2)
    assert mo.mean_ci([1.0, 3.0]) == (2.0, -10.7, 14.7)
    assert mo.mean_ci([5.0]) is None


def test_cheaper_with_a_ci_below_zero_but_not_by_15_percent_is_no_effect():
    v = mo.verdict(_cells([(1.0, 0.9, 1.0), (1.0, 0.91, 1.0), (1.0, 0.89, 1.0)]))
    assert v["memory_vs_bare"]["call"] == "no effect"
    assert v["call"] == "no effect"


def test_memory_helps_only_if_it_also_beats_placebo():
    cheap = [(1.0, 0.6, 1.0), (1.0, 0.62, 1.0), (1.0, 0.58, 1.0), (1.0, 0.61, 1.0)]
    assert mo.verdict(_cells(cheap))["call"] == "helps"
    # The placebo is just as cheap: extra context helped, memory did not.
    same = [(b, m, m) for b, m, _ in cheap]
    v = mo.verdict(_cells(same))
    assert v["memory_vs_bare"]["call"] == "helps"
    assert v["memory_vs_placebo"]["call"] == "no effect"
    assert v["call"] == "no effect"


def test_three_more_resolves_helps_and_one_fewer_harms():
    costs = [(1.0, 1.0, 1.0)] * 4
    unresolved_bare = {i: {"bare": False, "placebo": False} for i in range(3)}
    assert mo.verdict(_cells(costs, resolved=unresolved_bare))["call"] == "helps"
    one_lost = {0: {"memory": False}}
    assert mo.verdict(_cells(costs, resolved=one_lost))["call"] == "harms"


def test_a_cost_ci_above_zero_harms():
    v = mo.verdict(_cells([(1.0, 1.3, 1.0), (1.0, 1.25, 1.0), (1.0, 1.35, 1.0)]))
    assert v["memory_vs_bare"]["call"] == "harms"
    assert v["call"] == "harms"


def test_an_excluded_run_removes_its_cell_from_both_sides():
    results = _cells([(1.0, 1.0, 1.0)] * 3)
    results[1] = _r("memory", pair="p0", recalls=1, recalled=False, resolved=False)
    c = mo.compare(results, "memory", "bare")
    assert c["cells"] == 2 and c["resolved"] == 2 and c["against_resolved"] == 2


# -- the pairs themselves ------------------------------------------------------------


def test_every_pair_is_complete_and_its_placebo_is_another_pair():
    pairs = mo.load_pairs()
    ids = {p["id"] for p in pairs}
    assert len(pairs) >= 4
    for p in pairs:
        for stage in ("a", "b"):
            t = p[stage]
            assert t["fail_to_pass"], f"{p['id']} {stage} has nothing to fix"
            assert all(n.split("::")[0] in t["test_files"]
                       for n in t["fail_to_pass"] + t["pass_to_pass"])
        assert p["placebo_from"] in ids - {p["id"]}
        assert mo.placebo_source(p, pairs)["id"] == p["placebo_from"]


def test_no_b_prompt_hands_over_the_lesson():
    """If B's prompt says what A learned, memory has nothing left to add."""
    for p in mo.load_pairs():
        prompt = p["b"]["prompt"].lower()
        for marker in p["lesson_markers"]:
            assert marker.lower() not in prompt, (p["id"], marker)


def test_find_transcript(tmp_path):
    (tmp_path / "-x-memor-ai").mkdir()
    t = tmp_path / "-x-memor-ai" / "abc.jsonl"
    t.write_text("{}\n")
    assert mo.find_transcript("abc", tmp_path) == t
    assert mo.find_transcript("missing", tmp_path) is None
    assert mo.find_transcript("", tmp_path) is None


# -- copying a store -------------------------------------------------------------


def test_a_store_copy_sees_rows_still_in_the_write_ahead_log(tmp_path):
    """The first pilot copied the file and two of four arms recalled nothing."""
    from memor.daemon import ingest_file
    from memor.embed.fake import FakeEmbedder
    from memor.store.sqlite_store import SqliteStore

    transcript = tmp_path / "a.jsonl"
    transcript.write_text(TRANSCRIPT)
    src = tmp_path / "live.db"
    writer = SqliteStore(str(src), dim=16)  # left open: nothing checkpointed
    ingest_file(transcript, mo.PROJECT, writer, FakeEmbedder(dim=16))

    import shutil
    import sqlite3
    naive = tmp_path / "naive.db"
    shutil.copy(src, naive)
    try:
        lost = sqlite3.connect(naive).execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
    except sqlite3.DatabaseError:
        lost = 0
    assert lost == 0, "precondition: a file copy really does drop WAL rows"

    assert mo.copy_store(src, tmp_path / "copy.db") == 2


def test_seeding_leaves_nothing_in_the_write_ahead_log(tmp_path):
    db, _, _ = _seeded(tmp_path)
    wal = db.with_name(db.name + "-wal")
    assert not wal.exists() or wal.stat().st_size == 0
    assert mo.copy_store(db, tmp_path / "copy.db") >= 2


def test_a_run_with_an_empty_store_stops_before_the_agent(tmp_path, monkeypatch):
    import sqlite3
    empty = tmp_path / "empty.db"
    sqlite3.connect(empty).execute(
        "CREATE TABLE artifacts (id TEXT, active INTEGER)").connection.commit()
    monkeypatch.setattr(mo, "WORK", tmp_path / "work")
    monkeypatch.setattr(mo, "snapshot", lambda c, t, dest, **k: dest.mkdir(parents=True) or dest)
    monkeypatch.setattr(mo, "run_agent", lambda *a, **k: pytest.fail("agent was started"))
    pair = {"id": "p", "b": {"commit": "x", "test_files": [], "prompt": "",
                             "fail_to_pass": [], "pass_to_pass": []}}
    r = mo.run_task(pair, "b", "memory", 1, db_path=empty, args=None)
    assert not r.ok and "no active artifacts" in r.error


def test_summarize_merges_files_and_can_drop_broken_cells(tmp_path, capsys):
    from dataclasses import asdict
    first = tmp_path / "pilot.jsonl"
    first.write_text("\n".join(json.dumps(asdict(r)) for r in [
        _r("bare"), _r("memory", recalls=1, recalled=False)]) + "\n")
    rerun = tmp_path / "rerun.jsonl"
    rerun.write_text(json.dumps(asdict(_r("memory", cost=0.5, recalls=1, recalled=True))) + "\n")
    assert mo.main(["summarize", str(first), str(rerun), "--valid-only"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["arm_problems"] == [] and out["excluded_runs"] == 0
    assert out["paired"][0]["memory_cost_delta_pct"] == -50.0


def test_replay_reports_what_recall_would_inject(tmp_path, monkeypatch):
    from memor.embed.fake import FakeEmbedder

    monkeypatch.setattr(mo, "WORK", tmp_path)
    cached = tmp_path / "sessions" / "p1"
    cached.mkdir(parents=True)
    (cached / "a.jsonl").write_text(TRANSCRIPT)
    pair = {"id": "p1", "lesson_markers": ["0.05"],
            "b": {"prompt": _prompt(tmp_path / "x" / mo.PROJECT)["prompt"]}}
    missing = {"id": "p2", "lesson_markers": [], "b": {"prompt": "anything"}}
    report = mo.replay([pair, missing], embedder=FakeEmbedder(dim=16))
    assert report["p1"]["duplicates"] == 0
    assert report["p1"]["items"]
    assert "error" in report["p2"]
