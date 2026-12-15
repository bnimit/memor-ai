"""Pre-task workspaces and hidden-test grading for agent runs.

The first harness built the agent's workspace by checking out the *fix* commit
and reverting only ``memor/``. That left the answer in reach three ways: the
fix commit's tests, including the ones that grade the run, sat in ``tests/``;
``git log -p`` showed the fix; and ``git diff`` -- on the agent's allowed tool
list -- printed the revert, which is the fix with its signs flipped. Anything
outside ``memor/`` (the changelog, docs) was also the post-fix version. A
pilot in which both arms solved every task cannot be told apart from one in
which both arms read the answer.

This module separates what the agent sees from what grades it:

* **Workspace.** The parent commit's tree, exported without history, as a
  fresh repository with one commit. ``git diff`` there shows the agent its own
  edits and nothing else. Task manifests are removed.
* **Grader.** A second, clean copy of the same tree. Only the agent's edits
  under the task's source roots are applied to it, then the fix commit's tests
  are laid over it and run. Edits elsewhere (tests, configuration, conftest)
  are recorded but never applied, so they cannot change the verdict.
* **Home.** Each run gets its own ``HOME``. The agent's native state
  (``~/.claude``: settings, memory files, transcripts), memor's store, ledger
  and recall sidecar all live there, so one run cannot feed another and the
  developer's live daemon never ingests an experiment.

``check_task`` drives the same pipeline with two agents that need no model: a
no-op, which must not resolve the task, and an oracle that applies the fix's
own source change, which must. A task that fails either is a setup failure,
not a data point.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent

#: Paths removed from every workspace. Task manifests name the grading tests
#: and, for later tasks, sit inside the very tree the agent is given.
SCRUB = ("memor/eval/tasks",)

#: Where the agent's edits are taken from unless the task says otherwise.
DEFAULT_SOURCE_ROOTS = ("memor",)

#: Variables that would point a sandboxed process back at the developer's own
#: configuration, whatever ``HOME`` says.
_REDIRECTING_ENV = ("CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                    "XDG_STATE_HOME", "XDG_CACHE_HOME", "MEMOR_DB")

#: What a run may authenticate with once its ``HOME`` holds no login.
AUTH_ENV = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")

_GIT_ID = {"GIT_AUTHOR_NAME": "memor-eval", "GIT_AUTHOR_EMAIL": "eval@localhost",
           "GIT_COMMITTER_NAME": "memor-eval", "GIT_COMMITTER_EMAIL": "eval@localhost",
           "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
           "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"}


def _git(args: list[str], cwd: Path = REPO, *, input: bytes | None = None,
         check: bool = True) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.update(_GIT_ID)
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    r = subprocess.run(["git", *args], cwd=cwd, input=input,
                       capture_output=True, env=env)
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(args[:3])}: "
                           f"{r.stderr.decode(errors='replace')[:300]}")
    return r


def _reset(dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)


def export_tree(rev: str, dest: Path, paths: list[str] | None = None) -> None:
    """Write ``rev``'s tree (or some paths of it) into ``dest``. No history."""
    data = _git(["archive", "--format=tar", rev, *(paths or [])]).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(dest, filter="data")


def parent_of(task: dict) -> str:
    return f"{task['commit']}~1"


def source_roots(task: dict) -> list[str]:
    return list(task.get("source_roots") or DEFAULT_SOURCE_ROOTS)


# --------------------------------------------------------------------------
# workspace


def build_workspace(task: dict, dest: Path) -> str:
    """The pre-task tree, as a one-commit repository. Returns its base sha.

    ``dest``'s directory name is what project resolution sees, so callers name
    it after the real project; a store snapshot is keyed by that name.
    """
    _reset(dest)
    export_tree(parent_of(task), dest)
    for rel in SCRUB:
        shutil.rmtree(dest / rel, ignore_errors=True)
    _git(["init", "-q"], dest)
    _git(["add", "-A"], dest)
    _git(["commit", "-q", "--no-verify", "-m", "pre-task snapshot"], dest)
    return _git(["rev-parse", "HEAD"], dest).stdout.decode().strip()


def leak_problems(task: dict, workspace: Path) -> list[str]:
    """Ways the workspace could hand the agent the answer. Empty is clean.

    Every file the fix commit changed must be in its pre-fix state, the
    repository must hold one commit, and no task manifest may be present.
    """
    problems = []
    count = _git(["rev-list", "--count", "HEAD"], workspace, check=False)
    if count.returncode or count.stdout.decode().strip() != "1":
        problems.append("workspace has git history beyond its snapshot")
    for rel in SCRUB:
        if (workspace / rel).exists():
            problems.append(f"task manifests present: {rel}")
    changed = _git(["diff", "--name-only", parent_of(task), task["commit"]]
                   ).stdout.decode().split()
    for rel in changed:
        fixed = _git(["show", f"{task['commit']}:{rel}"], check=False)
        if fixed.returncode:
            continue  # deleted by the fix
        path = workspace / rel
        if path.is_file() and path.read_bytes() == fixed.stdout:
            problems.append(f"post-fix version visible: {rel}")
    return problems


def agent_patch(workspace: Path, base: str, roots: list[str]) -> tuple[bytes, list[str]]:
    """The agent's edits under ``roots`` as a binary patch, and the paths it
    changed elsewhere (reported, never applied)."""
    _git(["add", "-A"], workspace)
    patch = _git(["diff", "--cached", "--binary", base, "--", *roots], workspace).stdout
    names = _git(["diff", "--cached", "--name-only", base], workspace
                 ).stdout.decode().split()
    outside = [n for n in names
               if not any(n == r or n.startswith(r.rstrip("/") + "/") for r in roots)]
    return patch, outside


def oracle_patch(task: dict) -> bytes:
    """The fix commit's own change under the source roots."""
    return _git(["diff", "--binary", parent_of(task), task["commit"], "--",
                 *source_roots(task)]).stdout


# --------------------------------------------------------------------------
# grading


@dataclass
class Grade:
    f2p_passed: int = 0
    f2p_total: int = 0
    p2p_passed: int = 0
    p2p_total: int = 0
    #: nodeid -> outcome for the tests the task asks to see on their own.
    focus: dict = field(default_factory=dict)
    error: str | None = None

    @property
    def resolved(self) -> bool:
        return (self.error is None and self.f2p_total > 0
                and self.f2p_passed == self.f2p_total
                and self.p2p_passed == self.p2p_total)


def hidden_test_outcomes(task: dict, patch: bytes, dest: Path) -> dict[str, str]:
    """Apply ``patch`` to a clean pre-task tree, lay the fix commit's tests over
    it and run ``task["test_files"]``. Returns nodeid -> outcome, or
    ``{"__error__": reason}``."""
    _reset(dest)
    export_tree(parent_of(task), dest)
    if patch.strip():
        r = _git(["apply", "--whitespace=nowarn", "-"], dest, input=patch, check=False)
        if r.returncode:
            return {"__error__": "patch did not apply: "
                    + r.stderr.decode(errors="replace")[:200]}
    shutil.rmtree(dest / "tests", ignore_errors=True)
    export_tree(task["commit"], dest, ["tests"])

    report = dest / ".grade.json"
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    # The tree under test must be the one imported, never an installed copy.
    env["PYTHONPATH"] = str(dest) + os.pathsep + env.get("PYTHONPATH", "")
    r = subprocess.run([sys.executable, "-m", "pytest", *map(str, task["test_files"]),
                        "-q", "-o", "addopts=", "-p", "no:warnings", "-p", "no:cacheprovider",
                        "--tb=no", "-rN", "--json-report", f"--json-report-file={report}"],
                       cwd=dest, capture_output=True, text=True, env=env, timeout=1800)
    if not report.exists():
        if "--json-report" in r.stderr:
            return {"__error__": "pytest-json-report is not installed "
                                 "(pip install -e '.[dev]')"}
        return {"__error__": "pytest produced no report: " + r.stderr.strip()[-200:]}
    return {t["nodeid"]: t["outcome"]
            for t in json.loads(report.read_text()).get("tests", [])}


def grade_patch(task: dict, patch: bytes, dest: Path) -> Grade:
    """Grade an agent's source patch against the task's hidden tests."""
    g = Grade(f2p_total=len(task["fail_to_pass"]), p2p_total=len(task["pass_to_pass"]))
    outcomes = hidden_test_outcomes(task, patch, dest)
    if "__error__" in outcomes:
        g.error = outcomes["__error__"]
        return g
    g.f2p_passed = sum(outcomes.get(n) == "passed" for n in task["fail_to_pass"])
    g.p2p_passed = sum(outcomes.get(n) == "passed" for n in task["pass_to_pass"])
    g.focus = {n: outcomes.get(n, "missing") for n in task.get("report_separately", [])}
    return g


def derive_test_lists(task: dict, work: Path) -> tuple[list[str], list[str]]:
    """fail_to_pass and pass_to_pass for a task, from the no-op and the oracle.

    fail_to_pass: fails before the fix, passes after. pass_to_pass: passes in
    both. Anything else (fails after the fix too, or is flaky) is left out.
    """
    before = hidden_test_outcomes(task, b"", work / "before")
    after = hidden_test_outcomes(task, oracle_patch(task), work / "after")
    for o in (before, after):
        if "__error__" in o:
            raise RuntimeError(o["__error__"])
    f2p = sorted(n for n, o in after.items() if o == "passed" and before.get(n) != "passed")
    p2p = sorted(n for n, o in after.items() if o == "passed" and before.get(n) == "passed")
    return f2p, p2p


def imported_from(dest: Path) -> str:
    """Where the grader's ``import memor`` resolves: must be inside ``dest``."""
    env = dict(os.environ, PYTHONPATH=str(dest))
    r = subprocess.run([sys.executable, "-c", "import memor, sys; sys.stdout.write(memor.__file__)"],
                       cwd=dest, capture_output=True, text=True, env=env)
    return r.stdout.strip()


# --------------------------------------------------------------------------
# home


def run_env(home: Path) -> dict:
    """Environment for one sandboxed run: its own HOME and nothing pointing out."""
    from memor.recall_experiment import ENV_VAR as HOLDOUT_ENV

    env = dict(os.environ)
    for key in _REDIRECTING_ENV:
        env.pop(key, None)
    env["HOME"] = str(home)
    env[HOLDOUT_ENV] = "0"  # a withheld recall would be a third, unplanned arm
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def prepare_home(home: Path, memory_db: Path | None = None) -> None:
    """A fresh HOME, with a private copy of the frozen store if one is given."""
    _reset(home)
    (home / ".memor").mkdir()
    if memory_db is not None:
        shutil.copy2(memory_db, home / ".memor" / "memor.db")


def stop_sidecar(home: Path) -> None:
    """Stop a recall sidecar the run started under its own HOME."""
    pid_file = home / ".memor" / "hook.pid"
    try:
        pid = int(pid_file.read_text().strip())
    except (OSError, ValueError):
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass


def auth_problem() -> str | None:
    """Why a sandboxed run could not log in, or None."""
    if any(os.environ.get(k) for k in AUTH_ENV):
        return None
    return ("a sandboxed HOME holds no login: export ANTHROPIC_API_KEY, or "
            "CLAUDE_CODE_OAUTH_TOKEN from `claude setup-token`")


# --------------------------------------------------------------------------
# health check


@dataclass
class TaskCheck:
    task: str
    leaks: list = field(default_factory=list)
    noop: Grade | None = None
    oracle: Grade | None = None
    imports: str = ""
    problems: list = field(default_factory=list)


def check_task(task: dict, work: Path) -> TaskCheck:
    """Validate a task's sandbox without a model.

    The no-op agent changes nothing: every fail_to_pass test must fail and
    every pass_to_pass test pass. The oracle applies the fix's source change:
    every test must pass. Either failing means the task, not an agent, is
    broken -- and a pilot run on it would be counted as a result.
    """
    out = TaskCheck(task=task["id"])
    ws = work / "workspace" / task.get("project", REPO.name)
    base = build_workspace(task, ws)
    out.leaks = leak_problems(task, ws)
    out.problems += out.leaks

    patch, outside = agent_patch(ws, base, source_roots(task))
    if patch or outside:
        out.problems.append("a fresh workspace already differs from its snapshot")

    grader = work / "grade"
    out.noop = grade_patch(task, b"", grader)
    out.imports = imported_from(grader)
    if not out.imports.startswith(str(grader)):
        out.problems.append(f"grader imports memor from {out.imports or '?'}")
    if out.noop.error:
        out.problems.append(f"no-op: {out.noop.error}")
    else:
        if out.noop.f2p_passed:
            out.problems.append(
                f"no-op passes {out.noop.f2p_passed}/{out.noop.f2p_total} fail_to_pass")
        if out.noop.p2p_passed != out.noop.p2p_total:
            out.problems.append(
                f"no-op fails {out.noop.p2p_total - out.noop.p2p_passed} pass_to_pass")

    out.oracle = grade_patch(task, oracle_patch(task), grader)
    if not out.oracle.resolved:
        out.problems.append(
            f"oracle does not resolve: f2p {out.oracle.f2p_passed}/{out.oracle.f2p_total}, "
            f"p2p {out.oracle.p2p_passed}/{out.oracle.p2p_total}"
            + (f" ({out.oracle.error})" if out.oracle.error else ""))
    return out
