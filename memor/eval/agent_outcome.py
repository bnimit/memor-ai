"""Run an agent at a real task, with and without memor, and score the work.

Every other harness in this package scores retrieval or compression in
isolation: how much smaller a payload got, how often the right memory came
back. None of them runs an agent at a task and checks whether it succeeded, so
memor can say what it saves and not whether the saving costs the user anything.

This one does. Each run happens in a sandbox (``memor/eval/sandbox.py``): the
agent gets the tree as it stood before a bug was fixed, with no history, no
grading tests and no task manifests, under a ``HOME`` of its own. Afterwards
only its source edits are applied to a clean copy of that tree, the fix
commit's tests are laid over it, and they decide the outcome. The arms differ
in exactly one thing, the settings file the run is given:

* ``bare``: no hooks.
* ``memor``: the PostToolUse compression hook.
* ``recall``: the UserPromptSubmit recall hook, the production path, reading a
  private copy of a frozen memory store (``--memory-db``).
* ``evidence``: hand-selected evidence from before the fix, delivered through
  the same hook event, budget and rendering as recall
  (``memor/eval/evidence.py``). Run only for tasks that list evidence; with
  none it would duplicate ``bare``.

``--setting-sources ''`` and the private ``HOME`` detach every run from the
developer's own ``~/.claude`` and ``~/.memor``, so nothing else leaks in and
nothing leaks out: no run can see another's transcript, ledger or sidecar, and
the live daemon never ingests an experiment.

Properties the comparison depends on, all checked rather than assumed:

* **The answer is out of reach.** ``--check`` builds every task's sandbox and
  runs a no-op agent (must not resolve) and an oracle agent applying the fix's
  own source change (must resolve), with no model. Campaigns run it first and
  skip a task that fails it.
* **The agent's edits decide the outcome**, and only its edits to source:
  test or configuration changes are recorded and never applied.
* **The hook is not the code under test.** It runs from this checkout, so a
  task that breaks ``memor`` cannot disable the thing being measured. A
  treatment run whose hook never ran is a setup failure, reported loudly; for
  recall, a run where the hook ran and found nothing is an abstention and stays
  in the denominator.

Billed cost comes from the CLI's own ``total_cost_usd``. Tokens are recorded
too but are not the headline: a token served from the provider's cache costs
about a tenth of a fresh one, so a token count flatters any compressor.

Run on demand. It spends real money.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path

from memor.eval import sandbox

REPO = Path(__file__).resolve().parent.parent.parent
TASKS_DIR = Path(__file__).resolve().parent / "tasks"
WORK = Path(os.environ.get("MEMOR_EVAL_WORK", "/tmp/memor-eval"))

#: Hook binaries the treatment arms register. Resolved from PATH so the arm
#: file names the same command a user's install would.
HOOK_BIN = "memor-posttool-compress"
RECALL_HOOK_BIN = "memor-hook"

ARMS = ("bare", "memor", "recall", "evidence")

#: Appended to every task's symptom. It says how the work is judged without
#: saying which tests judge it: the agent sees the pre-task tree only.
PROMPT_SUFFIX = (
    "\n\nChange the source to fix this. Hidden tests decide whether it is "
    "fixed; anything you change under tests/ is not graded, though you may add "
    "tests to check your work. Do not change unrelated behaviour.")

#: A run that has not finished by here is not going to produce a usable data
#: point, and an agent in a loop is the most expensive way to learn nothing.
DEFAULT_MAX_TURNS = 40
DEFAULT_MODEL = "claude-sonnet-5-5"

#: What the task agent may do, named rather than waived. A headless run needs
#: its permissions settled up front, and the obvious way to do that -- waiving
#: them entirely -- would hand an unattended agent a shell it does not need.
#: These cover reading the repository, editing its source, and running its
#: tests, which is the whole job. Both arms get exactly this list, so the
#: permission surface is not part of what is being compared.
ALLOWED_TOOLS = [
    "Read", "Edit", "MultiEdit", "Write", "Grep", "Glob", "TodoWrite",
    "Bash(python -m pytest:*)",
    "Bash(python:*)",
    "Bash(git diff:*)", "Bash(git status:*)", "Bash(git log:*)",
    "Bash(ls:*)", "Bash(cat:*)", "Bash(head:*)", "Bash(tail:*)",
    "Bash(grep:*)", "Bash(rg:*)", "Bash(find:*)", "Bash(wc:*)",
]


# --------------------------------------------------------------------------
# arms


def arm_settings(arm: str, path: Path) -> Path:
    """Write the settings file that is the entire difference between arms."""
    settings: dict = {}
    if arm == "memor":
        sys.path.insert(0, str(REPO))
        from memor.cli import _ci_pattern
        from memor.posttool_compress import (
            COMPRESSIBLE_TOOLS, LOSSLESS_TOOL_NAMES, MCP_TOOL_PATTERN,
        )

        hook = shutil.which(HOOK_BIN)
        if not hook:
            raise SystemExit(
                f"{HOOK_BIN} is not on PATH; install this checkout first "
                f"(pip install -e .) so the treatment arm has a hook to run.")
        settings = {"hooks": {"PostToolUse": [{
            "matcher": _ci_pattern(COMPRESSIBLE_TOOLS | LOSSLESS_TOOL_NAMES,
                                   extra=(MCP_TOOL_PATTERN,)),
            "hooks": [{"type": "command", "command": hook, "timeout": 10}],
        }]}}
    elif arm == "recall":
        hook = shutil.which(RECALL_HOOK_BIN)
        if not hook:
            raise SystemExit(
                f"{RECALL_HOOK_BIN} is not on PATH; install this checkout first "
                f"(pip install -e .) so the recall arm has a hook to run.")
        # As ``memor install-hook`` writes it for Claude Code.
        settings = {"hooks": {"UserPromptSubmit": [{
            "matcher": "",
            "hooks": [{"type": "command", "command": hook, "timeout": 5000}],
        }]}}
    elif arm == "evidence":
        # Same event and timeout as the recall arm; only the selection differs.
        # -P: hooks run in the workspace, and ``-m`` would otherwise import
        # memor from the code under test rather than this checkout.
        settings = {"hooks": {"UserPromptSubmit": [{
            "matcher": "",
            "hooks": [{"type": "command",
                       "command": f"{sys.executable} -P -m memor.eval.evidence",
                       "timeout": 5000}],
        }]}}
    elif arm != "bare":
        raise SystemExit(f"unknown arm {arm!r}; expected one of {ARMS}")
    path.write_text(json.dumps(settings, indent=2))
    return path


# --------------------------------------------------------------------------
# one run


@dataclass
class RunResult:
    task: str
    arm: str
    rep: int
    ok: bool = False
    #: Did every fail_to_pass test pass, with no pass_to_pass test regressing?
    resolved: bool = False
    f2p_passed: int = 0
    f2p_total: int = 0
    p2p_passed: int = 0
    p2p_total: int = 0
    cost_usd: float | None = None
    num_turns: int | None = None
    wall_seconds: float | None = None
    session_id: str | None = None
    usage: dict = field(default_factory=dict)
    #: What the hook did during this run, read back from memor's own ledger.
    hook_firings: int = 0
    hook_tokens_before: int = 0
    hook_tokens_after: int = 0
    #: Prompts the recall hook handled, and how many of those injected
    #: anything. A run with calls but no hits abstained; one with no calls
    #: never reached memor and is a setup failure.
    recall_calls: int = 0
    recall_hits: int = 0
    #: What actually reached the agent, after budget and formatting: artifact
    #: ids for recall, evidence ids for the evidence arm. A served id is not a
    #: used one, but an id that was never served cannot have helped.
    delivered_ids: list = field(default_factory=list)
    evidence_calls: int = 0
    evidence_tokens: int = 0
    #: Paths the agent changed outside the source roots: recorded, not graded.
    outside_edits: list = field(default_factory=list)
    #: Tests the task asks to see on their own: nodeid -> outcome.
    focus: dict = field(default_factory=dict)
    error: str | None = None


def prompt_for(task: dict) -> str:
    return task["symptom"].strip() + PROMPT_SUFFIX


def ledger_rows_for(session_id: str, home: Path) -> tuple[int, int, int]:
    """(firings, tokens_before, tokens_after) the hook recorded for this run.

    Read from the run's own ledger under its sandboxed HOME, so no other run,
    and none of the developer's own traffic, can be counted here.
    """
    import sqlite3

    db = home / ".memor" / "memor.db"
    if not db.exists() or not session_id:
        return (0, 0, 0)
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        row = con.execute(
            "SELECT COUNT(*), COALESCE(SUM(tokens_before),0), "
            "COALESCE(SUM(tokens_after),0) FROM proxy_savings "
            "WHERE provider='hook' AND session_id=?", (session_id,)).fetchone()
        con.close()
        return (int(row[0]), int(row[1]), int(row[2]))
    except sqlite3.Error:
        return (0, 0, 0)


def recall_rows_for(home: Path, after_id: int = 0) -> tuple[int, int, list[str], int]:
    """(calls, calls that injected something, ids delivered, last log id) in
    the run's private store, counting only rows after ``after_id``.

    By row id rather than session id: the session id the hook records is not
    guaranteed to be the CLI's, and a frozen store may carry its source's
    history, which the baseline taken before the run excludes.
    """
    import sqlite3

    db = home / ".memor" / "memor.db"
    if not db.exists():
        return (0, 0, [], after_id)
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        calls, hits, last = con.execute(
            "SELECT COUNT(*), COALESCE(SUM(hits_count > 0), 0), MAX(id) "
            "FROM recall_log WHERE id > ?", (after_id,)).fetchone()
        try:
            ids = [r[0] for r in con.execute(
                "SELECT artifact_id FROM recall_outcomes WHERE recall_id > ? "
                "ORDER BY recall_id, rowid", (after_id,))]
        except sqlite3.Error:
            ids = []
        con.close()
        return (int(calls), int(hits), ids, int(last or after_id))
    except sqlite3.Error:
        return (0, 0, [], after_id)


def snapshot_problems(task: dict, db: Path) -> list[str]:
    """Ways a frozen store could hold the answer to ``task``.

    Necessary, not sufficient: a store rebuilt from inputs before the cutoff is
    the only clean one, because filtering a live store by date keeps later
    edits, feedback and summaries. This catches the obvious cases -- anything
    created after the fix, or naming one of its grading tests.
    """
    import sqlite3

    when = sandbox._git(["log", "-1", "--format=%at", task["commit"]]).stdout
    cutoff = float(when.decode().strip() or 0)
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        problems = []
        late = con.execute("SELECT COUNT(*) FROM artifacts WHERE created_at >= ?",
                           (cutoff,)).fetchone()[0]
        if late:
            problems.append(f"{late} artifacts created at or after the fix")
        for node in task["fail_to_pass"]:
            name = node.split("::")[-1]
            n = con.execute("SELECT COUNT(*) FROM artifacts WHERE text LIKE ?",
                            (f"%{name}%",)).fetchone()[0]
            if n:
                problems.append(f"{n} artifacts name grading test {name}")
        return problems
    finally:
        con.close()


def run_one(task: dict, arm: str, rep: int, *, model: str,
            max_turns: int, timeout: int, memory_db: Path | None = None) -> RunResult:
    out = RunResult(task=task["id"], arm=arm, rep=rep)
    run_dir = WORK / "runs" / f"{task['id']}-{arm}-{rep}"
    # Named after the real project: project resolution, and so recall, keys
    # on the workspace's directory name.
    work = run_dir / task.get("project", REPO.name)
    home = run_dir / "home"
    try:
        base = sandbox.build_workspace(task, work)
        sandbox.prepare_home(home, memory_db)
        recall_before = recall_rows_for(home)[3]
        env = sandbox.run_env(home)
        if arm == "evidence":
            from memor.eval import evidence
            items = evidence.load_items(task, memory_db)
            ev_file = run_dir / "evidence.json"  # beside the workspace, not in it
            evidence.write_run_file(items, ev_file)
            env[evidence.ENV_FILE] = str(ev_file)
    except (RuntimeError, OSError, ValueError) as exc:
        out.error = f"sandbox: {exc}"
        return out

    settings = arm_settings(arm, run_dir / "settings.json")
    cmd = [
        "claude", "-p", prompt_for(task),
        "--output-format", "json",
        "--model", model,
        "--max-turns", str(max_turns),
        "--permission-mode", "acceptEdits",
        "--allowed-tools", *ALLOWED_TOOLS,
        "--setting-sources", "",
        "--settings", str(settings),
    ]
    started = time.monotonic()
    try:
        proc = subprocess.run(cmd, cwd=work, capture_output=True, text=True,
                              timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        out.error = f"agent exceeded {timeout}s"
        return out
    finally:
        sandbox.stop_sidecar(home)
    out.wall_seconds = round(time.monotonic() - started, 1)

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        out.error = f"unparseable CLI output: {proc.stdout[:200]} {proc.stderr[:200]}"
        return out
    out.cost_usd = payload.get("total_cost_usd")
    out.num_turns = payload.get("num_turns")
    out.session_id = payload.get("session_id")
    out.usage = payload.get("usage") or {}
    out.ok = True

    patch, out.outside_edits = sandbox.agent_patch(work, base, sandbox.source_roots(task))
    g = sandbox.grade_patch(task, patch, run_dir / "grade")
    out.f2p_passed, out.f2p_total = g.f2p_passed, g.f2p_total
    out.p2p_passed, out.p2p_total = g.p2p_passed, g.p2p_total
    out.focus = g.focus
    out.resolved = g.resolved
    if g.error:
        out.error = f"grade: {g.error}"
    out.hook_firings, out.hook_tokens_before, out.hook_tokens_after = (
        ledger_rows_for(out.session_id or "", home))
    out.recall_calls, out.recall_hits, recall_ids, _ = recall_rows_for(home, recall_before)
    from memor.eval import evidence
    out.evidence_calls, evidence_ids, out.evidence_tokens = evidence.delivered(home)
    out.delivered_ids = recall_ids + evidence_ids
    return out


# --------------------------------------------------------------------------
# campaign


def load_tasks(ids: list[str] | None = None) -> list[dict]:
    tasks = [json.loads(p.read_text()) for p in sorted(TASKS_DIR.glob("*.json"))]
    if ids:
        wanted = set(ids)
        tasks = [t for t in tasks if t["id"] in wanted]
    return tasks


def _arm_problem(r: RunResult) -> str | None:
    """Why a run's arm did not do what the arm says, or None."""
    if r.arm == "memor" and r.hook_firings == 0:
        return "hook never fired"
    if r.arm == "recall" and r.recall_calls == 0:
        return "recall hook never ran"
    if r.arm != "memor" and r.hook_firings:
        return f"compression hook fired {r.hook_firings}x outside its arm"
    if r.arm != "recall" and r.recall_calls:
        return f"recall ran {r.recall_calls}x outside its arm"
    if r.arm == "evidence" and r.evidence_calls == 0:
        return "evidence hook never ran"
    if r.arm != "evidence" and r.evidence_calls:
        return f"evidence hook ran {r.evidence_calls}x outside its arm"
    return None


def check_arms(results: list[RunResult]) -> list[str]:
    """Complaints about the arms themselves, not about the agent.

    A treatment run whose hook never ran, or a control run where one did, is
    not a data point; it is a broken experiment, and it has to be loud.
    """
    problems = []
    for r in results:
        if r.ok:
            why = _arm_problem(r)
            if why:
                problems.append(f"{r.task} {r.arm} rep{r.rep}: {why}")
    return problems


def _counts_as_data(result: RunResult) -> bool:
    """A run whose arm did not do what the arm says is not a result.

    ``ok`` only means the CLI returned JSON. A recall run where the hook ran
    and found nothing *is* a result -- an abstention, which the shipped path
    would also have produced -- so it stays in the denominator.
    """
    return result.ok and _arm_problem(result) is None


def _mean(xs):
    return sum(xs) / len(xs) if xs else None


def summarize(results: list[RunResult]) -> dict:
    arms = [a for a in ARMS if any(r.arm == a for r in results)]
    by_arm: dict[str, dict] = {}
    for arm in arms:
        runs = [r for r in results if r.arm == arm and _counts_as_data(r)]
        costs = [r.cost_usd for r in runs if r.cost_usd is not None]
        by_arm[arm] = {
            "runs": len(runs),
            "resolved": sum(1 for r in runs if r.resolved),
            "cost_usd": round(sum(costs), 4),
            "mean_cost_usd": round(_mean(costs), 4) if costs else None,
            "mean_turns": (round(_mean([r.num_turns or 0 for r in runs]), 1)
                           if runs else None),
            "mean_wall_seconds": (round(_mean([r.wall_seconds or 0 for r in runs]), 1)
                                  if runs else None),
            "hook_firings": sum(r.hook_firings for r in runs),
            "hook_tokens_saved": sum(r.hook_tokens_before - r.hook_tokens_after
                                     for r in runs),
            "recall_calls": sum(r.recall_calls for r in runs),
            "recall_abstentions": sum(1 for r in runs
                                      if r.recall_calls and not r.recall_hits),
            "runs_with_outside_edits": sum(1 for r in runs if r.outside_edits),
            "runs_delivering_nothing": sum(1 for r in runs if r.arm in ("recall", "evidence")
                                           and not r.delivered_ids),
        }
    tasks = sorted({r.task for r in results})
    # Paired on the task: the same task in every arm, so a task that is simply
    # expensive does not read as an arm difference.
    paired = []
    for arm in arms:
        if arm == "bare":
            continue
        for task in tasks:
            for rep in sorted({r.rep for r in results if r.task == task}):
                a = next((r for r in results if r.task == task and r.rep == rep
                          and r.arm == "bare" and _counts_as_data(r)
                          and r.cost_usd is not None), None)
                b = next((r for r in results if r.task == task and r.rep == rep
                          and r.arm == arm and _counts_as_data(r)
                          and r.cost_usd is not None), None)
                if a and b:
                    paired.append({"task": task, "rep": rep, "bare": a.cost_usd,
                                   arm: b.cost_usd,
                                   "delta_pct": round((b.cost_usd - a.cost_usd)
                                                      / a.cost_usd * 100, 1)})
    # Outcome, paired by task with repetitions averaged within it: wins,
    # losses and ties against bare. Raw counts, not a rate -- at these sample
    # sizes a percentage invites more precision than the data has.
    def _paired(arm_a: str, arm_b: str) -> dict:
        """Wins/losses/ties of arm_b over arm_a, per task, reps averaged."""
        w = l = t = 0
        for task in tasks:
            a = _mean([r.resolved for r in results if r.task == task
                       and r.arm == arm_a and _counts_as_data(r)])
            b = _mean([r.resolved for r in results if r.task == task
                       and r.arm == arm_b and _counts_as_data(r)])
            if a is None or b is None:
                continue
            if b > a:
                w += 1
            elif b < a:
                l += 1
            else:
                t += 1
        return {"wins": w, "losses": l, "ties": t}

    outcome = {arm: _paired("bare", arm) for arm in arms if arm != "bare"}
    # The diagnostic pair: does the shipped path deliver what a person would?
    if "recall" in arms and "evidence" in arms:
        outcome["recall_vs_evidence"] = _paired("evidence", "recall")
    return {"by_arm": by_arm, "paired_cost": paired,
            "paired_outcome_vs_bare": outcome,
            "arm_problems": check_arms(results)}


def run_checks(tasks: list[dict]) -> tuple[list[dict], list[str]]:
    """Validate every task's sandbox with the no-op and oracle agents.

    Returns (usable tasks, problems). No model is called.
    """
    usable, problems = [], []
    for task in tasks:
        c = sandbox.check_task(task, WORK / "check" / task["id"])
        status = "ok" if not c.problems else "BROKEN"
        print(f"  {task['id']}: {status}  no-op f2p {c.noop.f2p_passed}/{c.noop.f2p_total} "
              f"p2p {c.noop.p2p_passed}/{c.noop.p2p_total} | oracle f2p "
              f"{c.oracle.f2p_passed}/{c.oracle.f2p_total} "
              f"p2p {c.oracle.p2p_passed}/{c.oracle.p2p_total}")
        for prob in c.problems:
            problems.append(f"{task['id']}: {prob}")
            print(f"    {prob}")
        if not c.problems:
            usable.append(task)
    return usable, problems


def main(argv: list[str]) -> int:
    import argparse

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tasks", nargs="*", help="task ids (default: all)")
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--max-turns", type=int, default=DEFAULT_MAX_TURNS)
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--arms", nargs="*", default=["bare", "memor"])
    ap.add_argument("--memory-db", type=Path, default=None,
                    help="frozen store; each run gets a private copy")
    ap.add_argument("--check", action="store_true",
                    help="validate the task sandboxes and exit; calls no model")
    ap.add_argument("--skip-check", action="store_true",
                    help="run without validating the sandboxes first")
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    tasks = load_tasks(args.tasks)
    if not tasks:
        print("no tasks found", file=sys.stderr)
        return 2
    if args.check:
        print("checking task sandboxes (no model calls)")
        _, problems = run_checks(tasks)
        return 1 if problems else 0

    if "recall" in args.arms:
        if args.memory_db is None:
            print("the recall arm needs --memory-db", file=sys.stderr)
            return 2
        for task in tasks:
            for prob in snapshot_problems(task, args.memory_db):
                print(f"{task['id']}: memory snapshot: {prob}", file=sys.stderr)
                return 2
    if "evidence" in args.arms:
        from memor.eval import evidence
        for task in tasks:
            if not task.get("evidence"):
                continue
            try:
                items = evidence.load_items(task, args.memory_db)
            except ValueError as exc:
                print(f"{task['id']}: evidence: {exc}", file=sys.stderr)
                return 2
            cutoff = float(sandbox._git(["log", "-1", "--format=%at", task["commit"]]
                                        ).stdout.decode().strip())
            for prob in evidence.problems(task, items, cutoff,
                                          sandbox.oracle_patch(task)):
                print(f"{task['id']}: evidence: {prob}", file=sys.stderr)
                return 2
    if not args.skip_check:
        print("checking task sandboxes (no model calls)")
        tasks, problems = run_checks(tasks)
        if problems:
            print(f"skipping {len(problems)} broken task check(s)", file=sys.stderr)
        if not tasks:
            return 1
    why = sandbox.auth_problem()
    if why:
        print(why, file=sys.stderr)
        return 2

    WORK.mkdir(parents=True, exist_ok=True)
    out_path = Path(args.out) if args.out else WORK / f"results-{int(time.time())}.jsonl"
    results: list[RunResult] = []

    def arms_for(task: dict) -> list[str]:
        # Without evidence the evidence arm is the bare arm again: skip it.
        return [a for a in args.arms if a != "evidence" or task.get("evidence")]

    skipped = [t["id"] for t in tasks if "evidence" in args.arms and not t.get("evidence")]
    if skipped:
        print(f"evidence arm skipped (no evidence listed): {', '.join(skipped)}")
    total = sum(len(arms_for(t)) for t in tasks) * args.reps
    done = 0
    for rep in range(1, args.reps + 1):
        for task in tasks:
            for arm in arms_for(task):
                done += 1
                print(f"[{done}/{total}] {task['id']} {arm} rep{rep} ... ",
                      end="", flush=True)
                result = run_one(task, arm, rep, model=args.model,
                                 max_turns=args.max_turns, timeout=args.timeout,
                                 memory_db=args.memory_db)
                results.append(result)
                with out_path.open("a") as fh:
                    fh.write(json.dumps(asdict(result)) + "\n")
                if result.error:
                    print(f"ERROR {result.error[:80]}")
                else:
                    print(f"{'resolved' if result.resolved else 'unresolved'} "
                          f"${result.cost_usd:.3f} {result.num_turns}t "
                          f"hook={result.hook_firings} recall={result.recall_calls} "
                          f"delivered={len(result.delivered_ids)}")

    summary = summarize(results)
    print("\n" + json.dumps(summary, indent=2))
    summary_path = out_path.with_suffix(".summary.json")
    summary_path.write_text(json.dumps(
        {"model": args.model, "reps": args.reps,
         "tasks": [t["id"] for t in tasks], "summary": summary}, indent=2))
    print(f"\nruns  -> {out_path}\nsummary -> {summary_path}")
    for problem in summary["arm_problems"]:
        print(f"ARM PROBLEM: {problem}", file=sys.stderr)
    return 1 if summary["arm_problems"] else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
