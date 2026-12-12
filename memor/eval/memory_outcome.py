"""Does an agent do better work when memor recalls an earlier session?

``agent_outcome.py`` asks whether compression changes what a task costs. This
asks the question the product is named for. Its unit is a *pair* of real bug
fixes from this repository's history, chosen so that the earlier one teaches
something the later one needs:

1. **Session A.** A headless agent fixes the earlier bug. Its transcript is the
   only thing memor will ever know.
2. **Seed.** That transcript goes through production ingest and the default
   (extractive) distiller into a store of its own.
3. **Session B.** A fresh agent, with no conversational context, fixes the later
   bug in one of three arms:

   * ``bare``: no memor at all.
   * ``memory``: memor's recall hook, serving the store seeded from A.
   * ``placebo``: the same hook, serving a store seeded from an *unrelated*
     session in the same repository. Recall that helps only because it adds
     context, any context, shows up here as well; recall that helps because it
     remembered the right thing does not.

The repository's own tests grade B, restored from git first so editing them
gains nothing.

Three properties are what make a difference between arms mean anything, and
each is enforced rather than assumed:

* **No history in the checkout.** Tasks are snapshots of the parent of the fix
  commit with only the fix's new tests brought forward, in a fresh repository
  with a single commit. ``agent_outcome.py`` builds a worktree *at* the fix
  commit, so ``git log`` shows the fix's own message and ``git log --all`` shows
  every later commit; this repository's commit messages are essays, so either
  would hand both arms the answer and leave memory nothing to add.
* **The arm is what it says.** A memory or placebo run whose hook never
  injected anything, or a bare run where it did, is reported as a broken arm
  and excluded, never folded into a mean.
* **The store holds only what it should.** The hook serves an isolated store
  per run, with the user's proxy skip and recall holdout switched off (see
  ``recall_hook.py``). The user's own ``~/.memor`` is never read or written.

Each run also records whether the lesson reached the model, by checking the
injected context for the pair's ``lesson_markers``. That separates "retrieval
missed it" from "the agent had it and it did not help", which call for
different fixes.

Run on demand. It spends real money: every run is a full agent session, capped
by ``--max-budget-usd`` per run and ``--budget-usd`` for the campaign.
"""
from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
PAIRS_DIR = Path(__file__).resolve().parent / "pairs"
WORK = Path(os.environ.get("MEMOR_EVAL_WORK", "/tmp/memor-eval")) / "memory"

#: Every checkout is a directory of this name, so every session -- A, and B in
#: every arm -- resolves to the same project, as it would for one repository
#: used day after day. The parent directory differs per run, so the agent's
#: own per-project state cannot carry anything from one run to another.
PROJECT = "memor-ai"

ARMS = ("bare", "memory", "placebo")
DEFAULT_MODEL = "claude-sonnet-5-5"
DEFAULT_MAX_TURNS = 40
#: Per-run cap handed to the CLI. The compression pilot's runs cost $0.07 to
#: $0.25; this stops a looping agent without clipping an ordinary one.
DEFAULT_RUN_BUDGET_USD = 1.50

#: Same named permission list as the compression harness, for the same
#: reason: an unattended agent gets the tools the job needs and no shell
#: beyond them. ``git log`` stays: there is no history to read.
from memor.eval.agent_outcome import ALLOWED_TOOLS  # noqa: E402

_GIT_ID = ["-c", "user.name=memor-eval", "-c", "user.email=memor-eval@localhost",
           "-c", "commit.gpgsign=false"]


def _run(cmd: list[str] | str, cwd: Path, *, timeout: int = 3600,
         env: dict | None = None, input: str | None = None):
    full_env = dict(os.environ)
    full_env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    if env:
        full_env.update(env)
    return subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str), input=input,
                          capture_output=True, text=True, timeout=timeout,
                          env=full_env)


# --------------------------------------------------------------------------
# checkouts


def snapshot(commit: str, test_files: list[str], dest: Path, *,
             fixed: bool = False) -> Path:
    """A history-free checkout of the fix's parent, plus the fix's tests.

    ``fixed=True`` snapshots the fix commit itself instead; only mining uses
    it, to learn which tests the fix makes pass.
    """
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    base = commit if fixed else f"{commit}~1"
    archive = subprocess.run(["git", "archive", "--format=tar", base], cwd=REPO,
                             capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(dest)], input=archive, check=True)
    for rel in test_files:
        shown = subprocess.run(["git", "show", f"{commit}:{rel}"], cwd=REPO,
                               capture_output=True)
        if shown.returncode == 0:
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(shown.stdout)
    for step in (["git", "init", "-q"], ["git", "add", "-A"],
                 ["git", *_GIT_ID, "commit", "-q", "-m", "baseline"]):
        r = _run(step, dest)
        if r.returncode:
            raise RuntimeError(f"snapshot {' '.join(step)}: {r.stderr[:300]}")
    return dest


def test_outcomes(work: Path, test_files: list[str]) -> dict[str, str]:
    """nodeid -> outcome, or ``{"__error__": ...}`` if the files would not run."""
    report = work / ".grade.json"
    report.unlink(missing_ok=True)
    cmd = [sys.executable, "-m", "pytest", *test_files, "-q", "-o", "addopts=",
           "-p", "no:warnings", "-p", "no:cacheprovider", "--tb=no", "-rN",
           "--json-report", f"--json-report-file={report}"]
    r = _run(cmd, work, timeout=900)
    if not report.exists():
        return {"__error__": (r.stdout[-800:] + r.stderr[-400:]).strip()}
    data = json.loads(report.read_text())
    report.unlink()
    bad = [c for c in data.get("collectors", []) if c.get("outcome") == "failed"]
    if bad:
        return {"__error__": "collection failed: " + str(bad[0].get("longrepr", ""))[:400]}
    return {t["nodeid"]: t["outcome"] for t in data.get("tests", [])}


def grade(task: dict, work: Path) -> tuple[int, int, int, int]:
    """Put ``tests/`` back to the snapshot, run the task's tests, count passes."""
    _run(["git", "checkout", "--", "tests"], work)
    _run(["git", "clean", "-fdq", "--", "tests"], work)
    outcomes = test_outcomes(work, task["test_files"])
    f2p = sum(1 for n in task["fail_to_pass"] if outcomes.get(n) == "passed")
    p2p = sum(1 for n in task["pass_to_pass"] if outcomes.get(n) == "passed")
    return (f2p, len(task["fail_to_pass"]), p2p, len(task["pass_to_pass"]))


def mine(commit: str, test_files: list[str]) -> dict:
    """The fail-to-pass and pass-to-pass sets for one fix, in snapshot form.

    Mined in the same construction the runs use, not borrowed from
    ``mine_tasks.py``, whose worktrees hold the fix commit's non-source files:
    a test that reads one of those would be graded against a state no run is
    ever given.
    """
    root = WORK / "mine" / commit
    before = test_outcomes(snapshot(commit, test_files, root / "broken" / PROJECT),
                           test_files)
    after = test_outcomes(snapshot(commit, test_files, root / "fixed" / PROJECT,
                                   fixed=True), test_files)
    if "__error__" in after:
        raise RuntimeError(f"{commit} fixed state unusable: {after['__error__'][:300]}")
    if "__error__" in before:
        # The new tests import something only the fix creates. That is the
        # SWE-bench convention for a failing test, and a fair task: the agent
        # sees the ImportError and the test names the interface it expects.
        # Nothing can be pass-to-pass when nothing collects.
        before = {}
    return {
        "commit": commit,
        "test_files": test_files,
        "fail_to_pass": sorted(n for n, o in after.items()
                               if o == "passed" and before.get(n) != "passed"),
        "pass_to_pass": sorted(n for n, o in before.items()
                               if o == "passed" and after.get(n) == "passed"),
    }


# --------------------------------------------------------------------------
# arms


def hook_command(db_path: Path, log_path: Path) -> str:
    """The recall hook, bound to one store, run from this checkout's memor.

    ``-P`` matters: the hook runs with the task checkout as its working
    directory, and that checkout's ``memor`` is the code under test.
    """
    import shlex

    return (f"MEMOR_EVAL_DB={shlex.quote(str(db_path))} "
            f"MEMOR_EVAL_RECALL_LOG={shlex.quote(str(log_path))} "
            f"{shlex.quote(sys.executable)} -P -m memor.eval.recall_hook")


def arm_settings(arm: str, path: Path, *, db_path: Path | None = None,
                 log_path: Path | None = None) -> Path:
    """The settings file that is the entire difference between arms."""
    settings: dict = {}
    if arm in ("memory", "placebo"):
        if db_path is None or log_path is None:
            raise ValueError(f"the {arm} arm needs a store and a log")
        settings = {"hooks": {"UserPromptSubmit": [{"hooks": [{
            "type": "command", "command": hook_command(db_path, log_path),
            "timeout": 60}]}]}}
    elif arm != "bare":
        raise ValueError(f"unknown arm {arm!r}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2))
    return path


def read_recall_log(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def lesson_reached(records: list[dict], markers: list[str]) -> bool:
    """Did any injected context carry every one of the pair's lesson markers?"""
    if not markers:
        return False
    return any(r.get("recalled") and all(m.lower() in r.get("context", "").lower()
                                         for m in markers)
               for r in records)


# --------------------------------------------------------------------------
# stores


def seed_store(transcript: Path, db_path: Path, *, embedder=None) -> dict:
    """Production ingest and the default distiller, into a store of its own."""
    from memor.daemon import distill_new_sessions, ingest_file
    from memor.store.sqlite_store import SqliteStore

    if embedder is None:
        from memor.embed.local import LocalEmbedder

        embedder = LocalEmbedder()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db_path.unlink(missing_ok=True)
    store = SqliteStore(str(db_path), dim=embedder.dim)
    chunks = ingest_file(transcript, PROJECT, store, embedder)
    distill_new_sessions(store, embedder, None, set())
    memories = store.db.execute(
        "SELECT COUNT(*) FROM artifacts WHERE kind='memory' AND active=1").fetchone()[0]
    # The store runs in WAL mode, so until a checkpoint the rows just written
    # live in the -wal file beside it, not in the file a copy would take.
    store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    store.db.close()
    return {"chunks": chunks, "memories": int(memories)}


def copy_store(src: Path, dest: Path) -> int:
    """A consistent copy of ``src``, and how many active artifacts it holds.

    Through SQLite's backup API rather than a file copy. The first pilot
    copied the file, and two of four seeded stores reached their runs empty:
    whatever was still in the write-ahead log was left behind, depending on
    when the seeding connection happened to be collected.
    """
    import sqlite3

    dest.unlink(missing_ok=True)
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    target = sqlite3.connect(dest)
    try:
        source.backup(target)
        return int(target.execute(
            "SELECT COUNT(*) FROM artifacts WHERE active=1").fetchone()[0])
    finally:
        target.close()
        source.close()


def find_transcript(session_id: str, root: Path | None = None) -> Path | None:
    root = root or Path.home() / ".claude" / "projects"
    hits = sorted(root.glob(f"*/{session_id}.jsonl")) if session_id else []
    return hits[0] if hits else None


# --------------------------------------------------------------------------
# one agent run


@dataclass
class RunResult:
    pair: str
    stage: str          # "a" or "b"
    arm: str
    rep: int
    ok: bool = False
    resolved: bool = False
    f2p_passed: int = 0
    f2p_total: int = 0
    p2p_passed: int = 0
    p2p_total: int = 0
    cost_usd: float | None = None
    num_turns: int | None = None
    wall_seconds: float | None = None
    session_id: str | None = None
    stop_reason: str | None = None
    usage: dict = field(default_factory=dict)
    recalls: int = 0
    recalled: bool = False
    context_chars: int = 0
    lesson_in_context: bool = False
    error: str | None = None


def run_agent(prompt: str, work: Path, settings: Path, *, model: str,
              max_turns: int, run_budget: float, timeout: int) -> dict:
    cmd = ["claude", "-p", prompt, "--output-format", "json", "--model", model,
           "--max-turns", str(max_turns), "--max-budget-usd", f"{run_budget:.2f}",
           "--permission-mode", "acceptEdits", "--allowed-tools", *ALLOWED_TOOLS,
           "--setting-sources", "", "--settings", str(settings)]
    started = time.monotonic()
    proc = _run(cmd, work, timeout=timeout)
    wall = round(time.monotonic() - started, 1)
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f"unparseable CLI output: {proc.stdout[:200]} {proc.stderr[:300]}")
    payload["_wall_seconds"] = wall
    return payload


def _fill(out: RunResult, payload: dict) -> None:
    out.ok = True
    out.cost_usd = payload.get("total_cost_usd")
    out.num_turns = payload.get("num_turns")
    out.session_id = payload.get("session_id")
    out.stop_reason = payload.get("subtype")
    out.usage = payload.get("usage") or {}
    out.wall_seconds = payload.get("_wall_seconds")


def run_task(pair: dict, stage: str, arm: str, rep: int, *, db_path: Path | None,
             args) -> RunResult:
    task = pair[stage]
    out = RunResult(pair=pair["id"], stage=stage, arm=arm, rep=rep)
    run_dir = WORK / "runs" / f"{pair['id']}-{stage}-{arm}-{rep}"
    if run_dir.exists():
        shutil.rmtree(run_dir)
    try:
        work = snapshot(task["commit"], task["test_files"], run_dir / PROJECT)
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        out.error = f"snapshot: {exc}"
        return out
    log_path = run_dir / "recall.jsonl"
    run_db = None
    if db_path is not None:
        # A copy per run: recall writes its log into the store, and one run's
        # writes must not be another run's starting state.
        run_db = run_dir / "store.db"
        if copy_store(db_path, run_db) == 0:
            # Caught before the agent starts, so an empty arm costs nothing.
            out.error = f"store {db_path} holds no active artifacts"
            return out
    settings = arm_settings(arm, run_dir / "settings.json", db_path=run_db,
                            log_path=log_path)
    try:
        payload = run_agent(task["prompt"], work, settings, model=args.model,
                            max_turns=args.max_turns, run_budget=args.max_budget_usd,
                            timeout=args.timeout)
    except subprocess.TimeoutExpired:
        out.error = f"agent exceeded {args.timeout}s"
        return out
    except RuntimeError as exc:
        out.error = str(exc)
        return out
    _fill(out, payload)
    out.f2p_passed, out.f2p_total, out.p2p_passed, out.p2p_total = grade(task, work)
    out.resolved = (out.f2p_total > 0 and out.f2p_passed == out.f2p_total
                    and out.p2p_passed == out.p2p_total)
    records = read_recall_log(log_path)
    out.recalls = len(records)
    out.recalled = any(r.get("recalled") for r in records)
    out.context_chars = sum(r.get("context_chars", 0) for r in records if r.get("recalled"))
    out.lesson_in_context = lesson_reached(records, pair.get("lesson_markers", []))
    return out


# --------------------------------------------------------------------------
# session A and its store


def session_a(pair: dict, args, *, embedder=None) -> tuple[Path, dict, float]:
    """The seeded store for ``pair``, running session A first if needed.

    Cached under the work directory: A runs once per pair however many reps
    of B follow, so every rep and every arm recalls from the same memory.
    ``--a-transcript`` substitutes a real session from the user's own
    machine for the generated one. Returns the store, A's record, and what A
    cost in this invocation (zero when it came from cache or the user).
    """
    cache = WORK / "sessions" / pair["id"]
    transcript = cache / "a.jsonl"
    meta_path = cache / "a.json"
    db_path = cache / "store.db"
    override = (args.a_transcript or {}).get(pair["id"])
    spent = 0.0
    if override:
        cache.mkdir(parents=True, exist_ok=True)
        shutil.copy(override, transcript)
        meta = {"source": str(override)}
    elif transcript.exists() and meta_path.exists() and not args.rerun_a:
        meta = json.loads(meta_path.read_text())
    else:
        result = run_task(pair, "a", "bare", 0, db_path=None, args=args)
        meta = asdict(result)
        spent = result.cost_usd or 0.0
        if not result.ok:
            raise RuntimeError(f"session A for {pair['id']} failed: {result.error}")
        found = find_transcript(result.session_id or "")
        if not found:
            raise RuntimeError(f"no transcript on disk for session {result.session_id}")
        cache.mkdir(parents=True, exist_ok=True)
        shutil.copy(found, transcript)
    meta["seed"] = seed_store(transcript, db_path, embedder=embedder)
    meta_path.write_text(json.dumps(meta, indent=2))
    return db_path, meta, spent


# --------------------------------------------------------------------------
# campaign


def load_pairs(ids: list[str] | None = None) -> list[dict]:
    pairs = [json.loads(p.read_text()) for p in sorted(PAIRS_DIR.glob("*.json"))]
    if ids:
        wanted = set(ids)
        pairs = [p for p in pairs if p["id"] in wanted]
    return pairs


def placebo_source(pair: dict, pairs: list[dict]) -> dict | None:
    """The unrelated pair whose session A seeds this pair's placebo store."""
    by_id = {p["id"]: p for p in pairs}
    named = pair.get("placebo_from")
    if named:
        return by_id.get(named)
    others = [p for p in pairs if p["id"] != pair["id"]]
    return others[0] if others else None


def counts_as_data(r: RunResult) -> bool:
    """A run whose arm did not do what the arm says is not a result."""
    if not r.ok or r.stage != "b":
        return False
    if r.arm == "bare":
        return r.recalls == 0
    return r.recalled


def arm_problems(results: list[RunResult]) -> list[str]:
    problems = []
    for r in results:
        if not r.ok or r.stage != "b":
            continue
        if r.arm == "bare" and r.recalls:
            problems.append(f"{r.pair} bare rep{r.rep}: recall hook ran {r.recalls}x in control")
        if r.arm != "bare" and not r.recalled:
            problems.append(f"{r.pair} {r.arm} rep{r.rep}: nothing was injected")
    return problems


def _mean(xs: list[float]) -> float | None:
    return round(sum(xs) / len(xs), 4) if xs else None


# Two-sided 95% Student t quantiles by degrees of freedom; 1.96 beyond 30.
_T95 = [12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228,
        2.201, 2.179, 2.160, 2.145, 2.131, 2.120, 2.110, 2.101, 2.093, 2.086,
        2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042]

HELP_RESOLVES = 3        # pair-reps more resolved than the comparison arm
HELP_COST_PCT = -15.0    # mean paired cost delta, with a CI that excludes zero


def mean_ci(xs: list[float]) -> tuple[float, float, float] | None:
    """Mean and 95% t-interval; None for fewer than two values."""
    n = len(xs)
    if n < 2:
        return None
    m = sum(xs) / n
    sd = (sum((x - m) ** 2 for x in xs) / (n - 1)) ** 0.5
    half = (_T95[n - 2] if n - 1 <= len(_T95) else 1.96) * sd / n ** 0.5
    return (round(m, 1), round(m - half, 1), round(m + half, 1))


def compare(results: list[RunResult], arm: str, against: str) -> dict:
    """The design's rule for one arm against another, over matched cells.

    Only pair-reps where both arms produced data count, so an excluded run
    removes its cell from both sides instead of tilting the resolve count.
    """
    data = [r for r in results if counts_as_data(r)]
    cells = {}
    for r in data:
        cells.setdefault((r.pair, r.rep), {})[r.arm] = r
    matched = [c for c in cells.values() if arm in c and against in c]
    resolved = sum(c[arm].resolved for c in matched)
    base_resolved = sum(c[against].resolved for c in matched)
    deltas = [(c[arm].cost_usd - c[against].cost_usd) / c[against].cost_usd * 100
              for c in matched
              if c[arm].cost_usd is not None and c[against].cost_usd]
    ci = mean_ci(deltas)
    if resolved - base_resolved >= HELP_RESOLVES:
        call = "helps"
    elif resolved < base_resolved:
        call = "harms"
    elif ci and ci[0] <= HELP_COST_PCT and ci[2] < 0:
        call = "helps"
    elif ci and ci[1] > 0:
        call = "harms"
    else:
        call = "no effect"
    return {"arm": arm, "against": against, "cells": len(matched),
            "resolved": resolved, "against_resolved": base_resolved,
            "cost_delta_pct": ci, "call": call}


def verdict(results: list[RunResult]) -> dict:
    """The pre-registered decision (docs/plans/2026-12-11-memory-outcome-eval-design.md).

    Memory helps only if it beats both ``bare`` and ``placebo``: beating
    ``bare`` alone shows that extra context helps, which is not memor's claim.
    """
    vs_bare = compare(results, "memory", "bare")
    vs_placebo = compare(results, "memory", "placebo")
    if vs_bare["call"] == "harms":
        call = "harms"
    elif vs_bare["call"] == "helps" and vs_placebo["call"] == "helps":
        call = "helps"
    else:
        call = "no effect"
    return {"call": call, "memory_vs_bare": vs_bare,
            "memory_vs_placebo": vs_placebo,
            "placebo_vs_bare": compare(results, "placebo", "bare")}


def summarize(results: list[RunResult]) -> dict:
    data = [r for r in results if counts_as_data(r)]
    by_arm = {}
    for arm in ARMS:
        runs = [r for r in data if r.arm == arm]
        if not runs:
            continue
        by_arm[arm] = {
            "runs": len(runs),
            "resolved": sum(r.resolved for r in runs),
            "mean_cost_usd": _mean([r.cost_usd for r in runs if r.cost_usd is not None]),
            "mean_turns": _mean([float(r.num_turns or 0) for r in runs]),
            "lesson_in_context": sum(r.lesson_in_context for r in runs),
        }
    # Paired within pair and rep, so a pair that is simply expensive does not
    # read as an arm difference.
    paired = []
    for pair in sorted({r.pair for r in data}):
        for rep in sorted({r.rep for r in data if r.pair == pair}):
            cell = {r.arm: r for r in data if r.pair == pair and r.rep == rep}
            base = cell.get("bare")
            if not base or base.cost_usd is None:
                continue
            row = {"pair": pair, "rep": rep, "bare_resolved": base.resolved}
            for arm in ("memory", "placebo"):
                other = cell.get(arm)
                if other and other.cost_usd is not None:
                    row[f"{arm}_resolved"] = other.resolved
                    row[f"{arm}_cost_delta_pct"] = round(
                        (other.cost_usd - base.cost_usd) / base.cost_usd * 100, 1)
            paired.append(row)
    return {"by_arm": by_arm, "paired": paired, "verdict": verdict(results),
            "arm_problems": arm_problems(results),
            "excluded_runs": sum(1 for r in results if r.stage == "b" and not counts_as_data(r))}


def _parse_overrides(items: list[str] | None) -> dict[str, str]:
    out = {}
    for item in items or []:
        pid, _, path = item.partition("=")
        if not path:
            raise SystemExit(f"--a-transcript wants PAIR=PATH, got {item!r}")
        out[pid] = path
    return out


def campaign(args) -> int:
    pairs = load_pairs(args.pairs)
    if not pairs:
        print("no pairs found", file=sys.stderr)
        return 2
    all_pairs = load_pairs()
    WORK.mkdir(parents=True, exist_ok=True)
    out_path = Path(args.out) if args.out else WORK / f"results-{int(time.time())}.jsonl"
    results: list[RunResult] = []
    spent = 0.0

    def record(r: RunResult) -> None:
        nonlocal spent
        results.append(r)
        spent += r.cost_usd or 0.0
        with out_path.open("a") as fh:
            fh.write(json.dumps(asdict(r)) + "\n")

    def over_budget() -> bool:
        return args.budget_usd is not None and spent >= args.budget_usd

    stores: dict[str, Path] = {}
    needed = {p["id"] for p in pairs}
    if "placebo" in args.arms:
        needed |= {s["id"] for p in pairs if (s := placebo_source(p, all_pairs))}
    for pair in [p for p in all_pairs if p["id"] in needed]:
        if over_budget():
            break
        print(f"session A  {pair['id']} ... ", end="", flush=True)
        try:
            db_path, meta, cost = session_a(pair, args)
        except RuntimeError as exc:
            print(f"ERROR {exc}")
            continue
        stores[pair["id"]] = db_path
        spent += cost
        a_state = ("resolved" if meta.get("resolved") else
                   "unresolved" if "resolved" in meta else "supplied")
        print(f"{a_state}, seeded {meta['seed']['chunks']} chunks / "
              f"{meta['seed']['memories']} memories")

    rng = random.Random(args.seed)
    cells = []
    first = getattr(args, "first_rep", 1)
    for rep in range(first, first + args.reps):
        for pair in pairs:
            arms = list(args.arms)
            rng.shuffle(arms)  # order within a cell is not a confound
            cells.extend((rep, pair, arm) for arm in arms)
    for rep, pair, arm in cells:
        if over_budget():
            print(f"budget of ${args.budget_usd:.2f} reached at ${spent:.2f}; stopping")
            break
        if arm == "memory":
            db = stores.get(pair["id"])
        elif arm == "placebo":
            src = placebo_source(pair, all_pairs)
            db = stores.get(src["id"]) if src else None
        else:
            db = None
        if arm != "bare" and db is None:
            print(f"{pair['id']} {arm} rep{rep}: no store, skipped")
            continue
        print(f"session B  {pair['id']} {arm} rep{rep} ... ", end="", flush=True)
        r = run_task(pair, "b", arm, rep, db_path=db, args=args)
        record(r)
        if r.error:
            print(f"ERROR {r.error[:100]}")
        else:
            print(f"{'resolved' if r.resolved else 'unresolved'} "
                  f"${(r.cost_usd or 0):.3f} {r.num_turns}t "
                  f"recalled={r.recalled} lesson={r.lesson_in_context}")

    summary = summarize(results)
    summary["spent_usd"] = round(spent, 4)
    print("\n" + json.dumps(summary, indent=2))
    summary_path = out_path.with_suffix(".summary.json")
    summary_path.write_text(json.dumps(
        {"model": args.model, "reps": args.reps, "arms": args.arms,
         "pairs": [p["id"] for p in pairs], "summary": summary}, indent=2))
    print(f"\nruns    -> {out_path}\nsummary -> {summary_path}")
    for problem in summary["arm_problems"]:
        print(f"ARM PROBLEM: {problem}", file=sys.stderr)
    return 1 if summary["arm_problems"] else 0


def replay(pairs: list[dict], *, embedder=None) -> dict:
    """What recall would inject for each B prompt, with no agent and no cost.

    Reseeds a store from each pair's cached session A with the code as it is
    now, and serves B's prompt through the same hook the memory arm uses. This
    is how the pilot's recall defects were confirmed fixed, and it is the check
    to run after any change to ingest, distillation, retrieval or formatting:
    if the lesson does not reach the model here, an agent run cannot show that
    remembering it helps.
    """
    import re
    import tempfile

    from memor.eval.recall_hook import serve

    if embedder is None:
        from memor.embed.local import LocalEmbedder

        embedder = LocalEmbedder()
    out = {}
    for pair in pairs:
        transcript = WORK / "sessions" / pair["id"] / "a.jsonl"
        if not transcript.exists():
            out[pair["id"]] = {"error": "no cached session A; run the campaign first"}
            continue
        tmp = Path(tempfile.mkdtemp(prefix="memor-replay-"))
        try:
            seed = seed_store(transcript, tmp / "store.db", embedder=embedder)
            work = tmp / PROJECT
            work.mkdir()
            _, rec = serve({"hook_event_name": "UserPromptSubmit",
                            "session_id": f"replay-{pair['id']}", "cwd": str(work),
                            "prompt": pair["b"]["prompt"]},
                           str(tmp / "store.db"), embedder=embedder)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        context = rec["context"]
        items = re.findall(r"^### \d+\. \[(\w+)\] (.*?)\nSource:", context, re.S | re.M)
        texts = [" ".join(t.split()).lower() for _, t in items]
        tokens = re.search(r"\((\d+) tokens", context)
        out[pair["id"]] = {
            "seed": seed,
            "items": [kind for kind, _ in items],
            "duplicates": len(texts) - len(set(texts)),
            "lesson_in_context": lesson_reached([rec], pair.get("lesson_markers", [])),
            "tokens": int(tokens.group(1)) if tokens else 0,
            "context": context,
        }
    return out


def main(argv: list[str]) -> int:
    import argparse

    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("mine", help="fail/pass sets for one fix, in snapshot form")
    m.add_argument("commit")
    m.add_argument("test_files", nargs="+")

    rp = sub.add_parser("replay", help="what recall injects for each B prompt, free")
    rp.add_argument("--pairs", nargs="*", help="pair ids (default: all)")
    rp.add_argument("--show", action="store_true", help="print the injected context")

    sm = sub.add_parser("summarize", help="summarize one or more results files")
    sm.add_argument("results", nargs="+")
    sm.add_argument("--valid-only", action="store_true",
                    help="drop runs that are not data before summarizing, so a "
                         "rerun can replace broken cells")

    s = sub.add_parser("seed", help="seed a store from a transcript and report it")
    s.add_argument("transcript")
    s.add_argument("--db", required=True)

    r = sub.add_parser("run", help="run the campaign")
    r.add_argument("--pairs", nargs="*", help="pair ids (default: all)")
    r.add_argument("--arms", nargs="*", default=list(ARMS), choices=ARMS)
    r.add_argument("--reps", type=int, default=2)
    r.add_argument("--first-rep", type=int, default=1,
                   help="number the reps from here, to finish a campaign that was cut off")
    r.add_argument("--model", default=DEFAULT_MODEL)
    r.add_argument("--max-turns", type=int, default=DEFAULT_MAX_TURNS)
    r.add_argument("--max-budget-usd", type=float, default=DEFAULT_RUN_BUDGET_USD,
                   help="per-run cap passed to the CLI")
    r.add_argument("--budget-usd", type=float, default=None,
                   help="stop starting runs once the campaign has spent this much")
    r.add_argument("--timeout", type=int, default=1800)
    r.add_argument("--seed", type=int, default=0, help="arm-order shuffle seed")
    r.add_argument("--a-transcript", action="append",
                   help="PAIR=PATH: use a real session as A instead of running one")
    r.add_argument("--rerun-a", action="store_true", help="ignore cached A sessions")
    r.add_argument("--out", default=None)

    args = ap.parse_args(argv)
    if args.cmd == "mine":
        print(json.dumps(mine(args.commit, args.test_files), indent=2))
        return 0
    if args.cmd == "replay":
        report = replay(load_pairs(args.pairs))
        for pid, row in report.items():
            if "error" in row:
                print(f"{pid:18} {row['error']}")
                continue
            print(f"{pid:18} items={row['items']} duplicates={row['duplicates']} "
                  f"lesson={row['lesson_in_context']} tokens={row['tokens']}")
            if args.show:
                print("    " + row["context"].replace("\n", "\n    "))
        missed = [p for p, r in report.items() if not r.get("lesson_in_context")]
        return 1 if missed else 0
    if args.cmd == "summarize":
        runs = [RunResult(**json.loads(line)) for path in args.results
                for line in Path(path).read_text().splitlines() if line.strip()]
        if args.valid_only:
            runs = [r for r in runs if counts_as_data(r)]
        print(json.dumps(summarize(runs), indent=2))
        return 0
    if args.cmd == "seed":
        print(json.dumps(seed_store(Path(args.transcript), Path(args.db)), indent=2))
        return 0
    args.a_transcript = _parse_overrides(args.a_transcript)
    return campaign(args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
