"""Turn a real bug-fix commit in this repository into a gradable task.

A task needs a state where some test fails for a reason the agent can fix, and
a way to decide afterwards whether it did. A commit that fixed a bug and added
the test for it already contains both: the parent commit is the state, and the
commit's tests, run against the agent's edits, decide. That is the SWE-bench
construction, applied to this repository's own history rather than a public
dataset, because running a downloaded project's test suite is a different kind
of risk. As in SWE-bench, the grading tests stay hidden from the agent.

The commit's subject and body are recorded for writing the task's ``symptom``:
what a reporter would have said, never which lines to change or which tests
grade it. The agent works on the pre-task tree and never sees those tests; see
``memor/eval/sandbox.py``.

Run on demand; writes task JSON for ``memor/eval/agent_outcome.py``.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
#: Where pre-task trees are built. Outside the repository: a tree inside it
#: would be collected by its own test suite.
WORK = Path(os.environ.get("MEMOR_EVAL_WORK", "/tmp/memor-eval")) / "mine"


def _run(cmd: str, cwd: Path, timeout: int = 1800) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    return subprocess.run(cmd, cwd=cwd, shell=True, capture_output=True,
                          text=True, timeout=timeout, env=env)


def mine(commit: str) -> dict | None:
    touched = _run(f"git show --name-only --format= {commit}", REPO).stdout.split()
    test_files = sorted(f for f in touched
                        if f.startswith("tests/") and f.endswith(".py"))
    src_files = sorted(f for f in touched
                       if f.startswith("memor/") and f.endswith(".py"))
    if not test_files or not src_files:
        print(f"  {commit}: needs both source and test changes")
        return None

    # Derived exactly as runs are graded (memor.eval.sandbox): the pre-task
    # tree with the fix commit's tests laid over it, before and after the
    # fix's own source change. Mining from any other construction could list
    # a test the grader then scores differently.
    from memor.eval.sandbox import derive_test_lists
    try:
        fail_to_pass, pass_to_pass = derive_test_lists(
            {"commit": commit, "test_files": test_files}, WORK / commit[:7])
    except RuntimeError as exc:
        print(f"  {commit}: unusable -- {str(exc)[:200]}")
        return None
    subject = _run(f"git log -1 --format=%s {commit}", REPO).stdout.strip()
    body = _run(f"git log -1 --format=%b {commit}", REPO).stdout.strip()
    return {
        "id": f"memor-{commit[:7]}",
        "commit": commit,
        "subject": subject,
        "body": body,
        "test_files": test_files,
        "src_files": src_files,
        "fail_to_pass": fail_to_pass,
        "pass_to_pass": pass_to_pass,
    }


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    out_path = WORK.parent / "candidates.json"
    found = []
    for commit in argv:
        print(f"mining {commit}")
        task = mine(commit)
        if task and task["fail_to_pass"]:
            print(f"  usable: {len(task['fail_to_pass'])} fail->pass, "
                  f"{len(task['pass_to_pass'])} stay passing  |  {task['subject'][:60]}")
            found.append(task)
        elif task:
            print(f"  skip: reverting the source broke nothing -- {task['subject'][:50]}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(found, indent=2))
    print(f"\n{len(found)} usable tasks -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
