"""The outcome harness must not report a compression result from a broken arm."""
from __future__ import annotations

from memor.eval.agent_outcome import RunResult, main, summarize


def _run(arm: str, *, cost: float, firings: int, rep: int = 1) -> RunResult:
    return RunResult(
        task="t", arm=arm, rep=rep, ok=True, cost_usd=cost, resolved=True,
        hook_firings=firings,
        hook_tokens_before=100 if firings else 0,
        hook_tokens_after=40 if firings else 0,
    )


def test_a_treatment_run_whose_hook_never_fired_is_not_a_result():
    summary = summarize([_run("bare", cost=1.0, firings=0),
                         _run("memor", cost=0.5, firings=0)])
    assert summary["by_arm"]["memor"]["runs"] == 0
    assert summary["by_arm"]["bare"]["runs"] == 1
    assert summary["paired_cost"] == []
    assert summary["arm_problems"] == ["t memor rep1: hook never fired"]


def test_a_pair_where_the_hook_fired_is_counted():
    summary = summarize([_run("bare", cost=1.0, firings=0),
                         _run("memor", cost=0.8, firings=2)])
    assert summary["by_arm"]["memor"]["runs"] == 1
    assert summary["by_arm"]["memor"]["hook_tokens_saved"] == 60
    assert summary["paired_cost"] == [{
        "task": "t", "rep": 1, "bare": 1.0, "memor": 0.8, "delta_pct": -20.0,
    }]
    assert summary["arm_problems"] == []


def test_main_fails_when_an_arm_did_not_do_what_it_says(monkeypatch, tmp_path):
    from memor.eval import agent_outcome as ao

    monkeypatch.setattr(ao, "WORK", tmp_path)
    monkeypatch.setattr(ao, "load_tasks", lambda ids=None: [{"id": "t"}])
    monkeypatch.setattr(
        ao, "run_one",
        lambda task, arm, rep, **kwargs: _run(arm, cost=1.0, firings=0, rep=rep),
    )
    assert main(["--reps", "1", "--out", str(tmp_path / "out.jsonl")]) == 1
