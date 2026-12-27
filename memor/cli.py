from __future__ import annotations
import json
import re
import sys
from pathlib import Path
import typer
from memor.store.sqlite_store import SqliteStore
from memor.retrieve.retriever import Retriever
from memor.types import Scope
from memor.ingest.claude_code import parse_transcript

app = typer.Typer(no_args_is_help=True)
service_app = typer.Typer(help="Manage the memor daemon as a background service.")
app.add_typer(service_app, name="service")

def _db_path(db: str) -> str:
    return str(Path(db).expanduser())

def _get_dim(db_path: str) -> int:
    from memor.store.sqlite_store import read_dim
    return read_dim(db_path, 256)

def _embedder(fake: bool):
    if fake:
        from memor.embed.fake import FakeEmbedder
        return FakeEmbedder(dim=16)
    return _auto_embedder()


def _auto_embedder():
    """Local ONNX embedder by default. No API key needed for search."""
    from memor.embed.local import LocalEmbedder
    return LocalEmbedder()

HELP_TEXT = """\
memor — measured memory for coding agents

GETTING STARTED
  memor install-hook            Install the recall hook + download model
    --agent claude|codex|copilot  Choose your agent (default: claude)
  memor service install         Start the daemon + dashboard as background services
  memor dashboard               Open the web dashboard at localhost:8420

SERVICE MANAGEMENT
  memor service install     Install/start daemon + dashboard (survives reboots)
    --no-dashboard            Install only the daemon
  memor service status      Show daemon + dashboard status
  memor service restart     Restart both (use after `pipx upgrade`)
  memor service stop        Stop both services (restart on next login)
  memor service uninstall   Stop and remove both services completely
  memor daemon              Run the daemon in the foreground (alternative to service)
  (dashboard port: set MEMOR_DASHBOARD_PORT, default 8420)

QUERYING
  memor query <text>        Search memories from the command line
    --project <name>        Scope to a specific project
    --k <n>                 Number of results (default: 8)

INGESTION
  memor ingest-cc <file>           Ingest a single transcript
  memor ingest-project <dir>       Bulk ingest a project's transcripts
    --project <name>               Project name (required)
  memor ingest-doc <file>          Ingest a markdown document
    --project <name>               Project name (required)

MAINTENANCE
  memor reingest                   Wipe DB and re-ingest everything
  memor reingest --project <name>  Re-ingest only one project
  memor distill --project <name>   Run distillation manually
  memor forget-stale               Deactivate memories not recalled in 30 days
  memor backfill-disputes          Scan memories; record soft temporal disputes
  memor compact                    Rebuild vector index, reclaim space
  memor scan                       Audit DB for leaked secrets
  memor scan --purge               Redact secrets in place
  memor setup-model                Download/retry the embedding model (~60MB)
  memor version                    Print the installed version

EVALUATION
  memor eval <cases.json>              Run eval suite
  memor eval-judge --project <name>    LLM-as-judge evaluation
  memor eval-counterfactual --project  Win/tie/loss vs no-memory baseline
  memor bench-embed --project <name>   Compare embedding models
  memor eval-longmemeval               Retrieval accuracy on LongMemEval (ground truth)
  memor eval-retention                 Does compression keep what the agent used?
  memor request-anatomy                Where a request's tokens go, and the ceiling
  memor eval-proxy                     Proxy compression benchmark (release gate)

MCP TOOLS
  memor install-mcp --all          Let every agent found search and open memories
  memor install-mcp --agent <name> Just one of them
  memor uninstall-mcp --all        Remove them again

CURSOR
  memor install-proxy --agent cursor   Memory + Shell hooks + BYOK proxy
    --yes                              Accept prompts without asking
    Compression reaches Cursor through the Shell hooks, which crush tool
    output before Cursor ingests it. Dashboard: per-agent savings desks.

CONFIGURATION
  Everything works locally with zero API keys.
  No configuration needed — just install, hook, and run the daemon.

EXAMPLES
  memor install-hook && memor service install          # Claude Code (default)
  memor install-hook --agent codex && memor service install  # Codex CLI
  memor install-hook --agent copilot && memor service install # Copilot CLI
  memor query "auth flow" --project my-app
  memor reingest --project my-app -y           # refresh one project
  memor dashboard                              # see stats at localhost:8420
"""


@app.command("help")
def help_cmd():
    """Print the memor manual."""
    typer.echo(HELP_TEXT)


@app.command("setup-model")
def setup_model():
    """Download the embedding model (~60MB). Re-run to retry a failed download."""
    typer.echo("Downloading embedding model...")
    try:
        from memor.embed.local import LocalEmbedder
        embedder = LocalEmbedder()
        typer.echo(f"Model ready: potion-base-8M (dim={embedder.dim})")
    except Exception as e:
        typer.echo(f"Download failed: {e}")
        typer.echo("Check your internet connection and try again: memor setup-model")
        raise typer.Exit(1)


@app.command("ingest-cc")
def ingest_cc(path: str, project: str = typer.Option(...), db: str = typer.Option(str(Path.home() / ".memor" / "memor.db")),
              fake: bool = False, no_filter: bool = False):
    e = _embedder(fake)
    s = SqliteStore(_db_path(db), dim=e.dim)
    arts = parse_transcript(Path(path), project=project, filter_noise=not no_filter)
    s.add_artifacts(arts, e.embed([a.text for a in arts]))
    typer.echo(f"ingested {len(arts)} chunks from {path}")

@app.command("query")
def query(text: str, project: str = typer.Option(None), db: str = typer.Option(str(Path.home() / ".memor" / "memor.db")),
          k: int = 8, fake: bool = False):
    e = _embedder(fake)
    s = SqliteStore(_db_path(db), dim=e.dim)
    r = Retriever(s, e, k=k)
    trace = r.query(text, Scope(project=project))
    for h in trace.hits:
        typer.echo(f"[{h.score:.3f}] {h.artifact.id} :: {h.artifact.text[:100]}")
    typer.echo(f"-- {len(trace.hits)} hits, {trace.latency_ms:.1f}ms, "
               f"{sum(h.artifact.token_count for h in trace.hits)} tokens")

@app.command("eval")
def eval_cmd(cases_path: str, db: str = typer.Option(str(Path.home() / ".memor" / "memor.db")), k: int = 8, fake: bool = False):
    from memor.eval.dataset import EvalCase
    from memor.eval.runner import run_suite
    e = _embedder(fake); s = SqliteStore(_db_path(db), dim=e.dim)
    raw = json.loads(Path(cases_path).read_text())
    cases = [EvalCase(query=c["query"], scope_project=c["project"],
                      relevant_ids=set(c["relevant_ids"]),
                      baseline_full_tokens=c["baseline_full_tokens"]) for c in raw]
    summary = run_suite(cases, store=s, embedder=e, k=k)
    typer.echo(json.dumps(summary, indent=2))
    s.save_eval_run({"k": k, "cases": cases_path}, summary)
    typer.echo("(eval run persisted)")

@app.command("build-cases")
def build_cases(project: str = typer.Option(...), db: str = typer.Option(str(Path.home() / ".memor" / "memor.db")),
                out: str = "cases.json", fake: bool = False):
    from memor.eval.dataset import build_counterfactual_cases
    e = _embedder(fake); s = SqliteStore(_db_path(db), dim=e.dim)
    rows = s.db.execute("SELECT * FROM artifacts WHERE project=? AND kind='session_chunk'", (project,)).fetchall()
    arts = [s._row_to_artifact(r) for r in rows]
    cases = build_counterfactual_cases(arts, project=project)
    Path(out).write_text(json.dumps([{"query":c.query,"project":c.scope_project,
        "relevant_ids":sorted(c.relevant_ids),"baseline_full_tokens":c.baseline_full_tokens} for c in cases], indent=2))
    typer.echo(f"wrote {len(cases)} cases to {out}")

@app.command("eval-judge")
def eval_judge_cmd(project: str = typer.Option(...), db: str = typer.Option(str(Path.home() / ".memor" / "memor.db")),
                   k: int = 8, fake: bool = False,
                   llm_provider: str = "anthropic", llm_model: str = "claude-sonnet-4-6",
                   holdout: int = 2):
    """Run LLM-as-judge eval: measures whether recalled context is actually useful."""
    from memor.eval.judge import build_judge_cases, run_judge_suite
    e = _embedder(fake); s = SqliteStore(_db_path(db), dim=e.dim)
    rows = s.db.execute("SELECT * FROM artifacts WHERE project=? AND kind='session_chunk'",
                        (project,)).fetchall()
    arts = [s._row_to_artifact(r) for r in rows]
    cases = build_judge_cases(arts, project=project, holdout_turns=holdout)
    if not cases:
        typer.echo("No judge cases could be built — need at least 2 sessions with >= 4 turns each.")
        raise typer.Exit(1)
    typer.echo(f"Built {len(cases)} judge cases. Running evaluation...")
    if llm_provider == "anthropic":
        from memor.llm.anthropic import AnthropicLLM
        llm = AnthropicLLM(model=llm_model)
    else:
        from memor.llm.openai_compat import OpenAICompatLLM
        import os
        llm = OpenAICompatLLM(base_url=os.environ.get("OPENAI_BASE_URL", "http://localhost:11434/v1"),
                              api_key=os.environ.get("OPENAI_API_KEY", ""), model=llm_model)
    summary = run_judge_suite(cases, store=s, embedder=e, llm=llm, k=k)
    typer.echo(json.dumps(summary, indent=2))
    s.save_eval_run({"type": "judge", "k": k, "project": project, "holdout": holdout}, summary)
    typer.echo(f"Judge eval complete: mean relevance = {summary['mean_relevance']:.3f}")


@app.command("eval-counterfactual")
def eval_counterfactual_cmd(project: str = typer.Option(...), db: str = typer.Option(str(Path.home() / ".memor" / "memor.db")),
                            k: int = 8, fake: bool = False,
                            llm_provider: str = "anthropic",
                            llm_model: str = "claude-sonnet-4-6",
                            holdout: int = 2):
    """Counterfactual eval: win/tie/loss vs no-memory baseline. Requires an LLM API key."""
    from memor.eval.counterfactual import build_cases_from_store, run_suite
    e = _embedder(fake); s = SqliteStore(_db_path(db), dim=e.dim)
    cases = build_cases_from_store(s, project=project, holdout_turns=holdout)
    if not cases:
        typer.echo("No cases — need at least 2 sessions with >= 4 turns each.")
        raise typer.Exit(1)
    typer.echo(f"Built {len(cases)} counterfactual cases. Running evaluation...")
    if llm_provider == "anthropic":
        from memor.llm.anthropic import AnthropicLLM
        llm = AnthropicLLM(model=llm_model)
    else:
        from memor.llm.openai_compat import OpenAICompatLLM
        import os
        llm = OpenAICompatLLM(base_url=os.environ.get("OPENAI_BASE_URL", "http://localhost:11434/v1"),
                              api_key=os.environ.get("OPENAI_API_KEY", ""), model=llm_model)
    summary = run_suite(cases, store=s, embedder=e, llm=llm, db_path=_db_path(db), k=k)
    typer.echo(json.dumps({k: v for k, v in summary.items() if k != "cases"}, indent=2))
    typer.echo("")
    typer.echo(f"  Win:  {summary['win_count']}/{summary['n_cases']} ({summary['win_pct']}%)")
    typer.echo(f"  Tie:  {summary['tie_count']}/{summary['n_cases']} ({summary['tie_pct']}%)")
    typer.echo(f"  Loss: {summary['loss_count']}/{summary['n_cases']} ({summary['loss_pct']}%)")
    typer.echo(f"  Do-no-harm: {summary['do_no_harm_pct']}%")
    by = summary.get("by_stratum") or {}
    if by:
        dp = by.get("dispute_present") or {}
        nd = by.get("no_dispute") or {}
        typer.echo("")
        typer.echo(
            f"  Dispute-present: {dp.get('n_cases', 0)} cases · "
            f"do-no-harm {dp.get('do_no_harm_pct', 0)}%"
        )
        typer.echo(
            f"  No-dispute:      {nd.get('n_cases', 0)} cases · "
            f"do-no-harm {nd.get('do_no_harm_pct', 0)}%"
        )
    s.save_eval_run({"type": "counterfactual", "k": k, "project": project, "holdout": holdout}, summary)


@app.command("bench-embed")
def bench_embed(project: str = typer.Option(...), db: str = typer.Option(str(Path.home() / ".memor" / "memor.db")),
                k: int = 8, fake: bool = False):
    """Benchmark multiple embedding models on your data. Compares recall@k, nDCG@k, and latency."""
    from memor.eval.embed_benchmark import run_embed_benchmark, CANDIDATE_MODELS
    from memor.eval.dataset import build_counterfactual_cases
    e = _embedder(fake); s = SqliteStore(_db_path(db), dim=e.dim)
    rows = s.db.execute("SELECT * FROM artifacts WHERE project=? AND kind='session_chunk'",
                        (project,)).fetchall()
    arts = [s._row_to_artifact(r) for r in rows]
    cases = build_counterfactual_cases(arts, project=project)
    if not cases:
        typer.echo("No eval cases could be built.")
        raise typer.Exit(1)
    typer.echo(f"Running benchmark on {len(arts)} artifacts, {len(cases)} cases...")
    if fake:
        from memor.embed.fake import FakeEmbedder
        results = run_embed_benchmark(arts, cases, model_specs=[{"name":"fake","model_name":"fake"}],
                                      embedder_factory=lambda _: FakeEmbedder(dim=16),
                                      db_dir=str(Path(db).parent), k=k)
    else:
        results = run_embed_benchmark(arts, cases, db_dir=str(Path(db).parent), k=k)
    typer.echo(f"\n{'Model':<30} {'Dim':>5} {'Recall@k':>10} {'nDCG@k':>10} {'Embed ms':>10} {'Query ms':>10}")
    typer.echo("-" * 80)
    for r in results:
        typer.echo(f"{r.model_name:<30} {r.dim:>5} {r.recall_at_k:>10.3f} {r.ndcg_at_k:>10.3f} "
                   f"{r.embed_latency_ms:>10.1f} {r.retrieval_latency_ms:>10.1f}")


@app.command("request-anatomy")
def request_anatomy(
    transcripts: int = typer.Option(5, help="How many of the largest transcripts to read"),
    rate: float = typer.Option(0.433, help="Observed saving rate on tool output"),
):
    """What a request is made of, and the ceiling that puts on compression."""
    from memor.eval.request_anatomy import Anatomy, analyse, format_report, load_messages

    root = Path.home() / ".claude" / "projects"
    if not root.exists():
        typer.echo(f"No Claude Code transcripts at {root}", err=True)
        raise typer.Exit(1)

    files = sorted(root.rglob("*.jsonl"), key=lambda p: -p.stat().st_size)[:transcripts]
    combined = Anatomy()
    for f in files:
        part = analyse(load_messages(f))
        combined.tokens.update(part.tokens)
        combined.images += part.images
        combined.messages += part.messages
    typer.echo(f"Read {len(files)} transcripts\n")
    typer.echo(format_report(combined, rate=rate))


@app.command("eval-retention")
def eval_retention(
    limit: int = typer.Option(40, help="Max cases mined per transcript"),
    transcripts: int = typer.Option(10, help="How many transcripts to scan"),
):
    """Answer-critical retention: does compression keep what the agent used?

    Every compression figure is meaningless without this. Cases come from the
    agent's own behaviour -- a later edit quotes text that must have survived --
    so the ground truth is what actually happened, not a label.
    """
    from memor.compress import compress_text
    from memor.eval.answer_retention import extract_cases, format_report, score

    root = Path.home() / ".claude" / "projects"
    if not root.exists():
        typer.echo(f"No Claude Code transcripts at {root}", err=True)
        raise typer.Exit(1)

    files = sorted(root.rglob("*.jsonl"), key=lambda p: -p.stat().st_size)[:transcripts]
    cases = []
    for f in files:
        cases.extend(extract_cases(f, limit=limit))
    if not cases:
        typer.echo("No grounded cases found. Need transcripts where an edit "
                   "quotes text from a file the agent read.", err=True)
        raise typer.Exit(1)

    typer.echo(f"Mined {len(cases)} grounded cases from {len(files)} transcripts\n")

    def current(text, path):
        result = compress_text(text, file_path=path)
        return result.text if hasattr(result, "text") else str(result)

    def truncate(text, path):
        lines = text.splitlines()
        if len(lines) < 10:
            return text
        keep = max(1, int(len(lines) * 0.35) // 2)
        return "\n".join(lines[:keep] + ["... truncated ..."] + lines[-keep:])

    typer.echo(format_report("memor (current settings)", score(cases, current)))
    typer.echo("")
    typer.echo(format_report("truncate to 35% (baseline)", score(cases, truncate)))


@app.command("eval-longmemeval")
def eval_longmemeval(
    n: int = typer.Option(36, help="Number of questions (stratified across all 6 types)"),
    k: int = typer.Option(8, help="Turns retrieved per question"),
    data: str = typer.Option(None, help="Path to longmemeval_s_cleaned.json"),
):
    """Score retrieval on LongMemEval against published ground truth (no LLM, no cost)."""
    from memor.eval.longmemeval import DEFAULT_DATA, format_result, run

    path = Path(data) if data else DEFAULT_DATA
    if not path.exists():
        typer.echo(
            f"LongMemEval data not found at {path}\n\n"
            "Download it (277 MB) with:\n"
            "  mkdir -p ~/.memor/benchmarks && cd ~/.memor/benchmarks\n"
            "  curl -LO https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned"
            "/resolve/main/longmemeval_s_cleaned.json",
            err=True)
        raise typer.Exit(1)
    typer.echo(f"Scoring {n} questions from {path.name} ...")
    typer.echo(format_result(run(n=n, k=k, data_path=path)))


@app.command("eval-proxy")
def eval_proxy(fixtures_dir: str = typer.Option(None, help="Path to fixtures directory")):
    """Run the proxy compression benchmark (release gate: ≥15% mean savings on tool-rich fixtures)."""
    from memor.eval.proxy_benchmark import run_benchmark
    
    if fixtures_dir is None:
        # Packaged with memor (see memor/eval/proxy_benchmark_fixtures/).
        fixtures_dir = Path(__file__).resolve().parent / "eval" / "proxy_benchmark_fixtures"
        if not fixtures_dir.exists():
            # Dev checkout fallback: tests/fixtures/proxy_benchmark
            fixtures_dir = (
                Path(__file__).resolve().parent.parent
                / "tests" / "fixtures" / "proxy_benchmark"
            )
    else:
        fixtures_dir = Path(fixtures_dir)
    
    if not fixtures_dir.exists():
        typer.echo(f"Fixtures directory not found: {fixtures_dir}", err=True)
        raise typer.Exit(1)
    
    typer.echo(f"Running proxy benchmark on fixtures in: {fixtures_dir}")
    report = run_benchmark(fixtures_dir)
    
    # Print results
    typer.echo()
    typer.echo("=" * 80)
    typer.echo(f"{'Fixture':<25} {'Rich':<5} {'Before':>7} {'After':>7} {'Saved':>7} {'Pass':>5}")
    typer.echo("=" * 80)
    
    for task in report.tasks:
        rich = "✓" if task["tool_rich"] else " "
        passed = "✓" if task["passed"] else "✗"
        typer.echo(
            f"{task['name']:<25} {rich:<5} "
            f"{task['tokens_before']:>7} {task['tokens_after']:>7} "
            f"{task['pct_saved']:>6.1f}% {passed:>5}"
        )
    
    typer.echo("=" * 80)
    typer.echo(f"Tool-rich mean savings: {report.tool_rich_mean_pct_saved:.1f}%")
    
    # Check release gate (updated criteria)
    tool_rich_tasks = [t for t in report.tasks if t["tool_rich"]]
    tool_rich_with_savings = [t for t in tool_rich_tasks if t["pct_saved"] > 0]
    
    typer.echo()
    if report.gate_passed:
        typer.echo("✓ RELEASE GATE PASSED")
        typer.echo(f"  ✓ Mean tool-rich savings: {report.tool_rich_mean_pct_saved:.1f}% (≥15%)")
        typer.echo(f"  ✓ Tool-rich with savings: {len(tool_rich_with_savings)}/{len(tool_rich_tasks)} (≥3)")
        typer.echo(f"  ✓ All fixtures passed substring checks")
        raise typer.Exit(0)
    else:
        typer.echo("✗ RELEASE GATE FAILED", err=True)
        if report.tool_rich_mean_pct_saved < 15.0:
            typer.echo(f"  ✗ Mean savings {report.tool_rich_mean_pct_saved:.1f}% < 15%", err=True)
        else:
            typer.echo(f"  ✓ Mean savings {report.tool_rich_mean_pct_saved:.1f}% ≥ 15%", err=True)
        
        if len(tool_rich_with_savings) < 3:
            typer.echo(f"  ✗ Tool-rich with savings: {len(tool_rich_with_savings)}/{len(tool_rich_tasks)} (need ≥3)", err=True)
        else:
            typer.echo(f"  ✓ Tool-rich with savings: {len(tool_rich_with_savings)}/{len(tool_rich_tasks)}", err=True)
        
        all_passed = all(t["passed"] for t in report.tasks)
        if not all_passed:
            failed = [t["name"] for t in report.tasks if not t["passed"]]
            typer.echo(f"  ✗ Failed fixtures: {', '.join(failed)}", err=True)
        else:
            typer.echo(f"  ✓ All fixtures passed substring checks", err=True)
        
        raise typer.Exit(1)


@app.command("distill")
def distill(project: str = typer.Option(...), db: str = typer.Option(str(Path.home() / ".memor" / "memor.db")),
            fake: bool = False, llm_provider: str = "anthropic", llm_model: str = "claude-sonnet-4-6"):
    from memor.distill.distiller import Distiller
    e = _embedder(fake); s = SqliteStore(_db_path(db), dim=e.dim)
    if llm_provider == "anthropic":
        from memor.llm.anthropic import AnthropicLLM; llm = AnthropicLLM(model=llm_model)
    else:
        from memor.llm.openai_compat import OpenAICompatLLM
        import os
        llm = OpenAICompatLLM(base_url=os.environ.get("OPENAI_BASE_URL","http://localhost:11434/v1"),
                              api_key=os.environ.get("OPENAI_API_KEY",""), model=llm_model)
    d = Distiller(s, e, llm)
    rows = s.db.execute("SELECT * FROM artifacts WHERE project=? AND kind='session_chunk'", (project,)).fetchall()
    by_session: dict[str, list] = {}
    for r in rows:
        a = s._row_to_artifact(r)
        by_session.setdefault(a.meta.get("session_id","?"), []).append(a)
    total = 0
    for sid, chunks in by_session.items():
        chunks.sort(key=lambda a: a.meta.get("ord",0))
        ids = d.distill_session(sid, chunks, project=project)
        total += len(ids)
        typer.echo(f"  session {sid}: {len(ids)} memories")
    typer.echo(f"distilled {total} memories from {len(by_session)} sessions")


@app.command("redistill")
def redistill_cmd(project: str = typer.Option(...), db: str = typer.Option(str(Path.home() / ".memor" / "memor.db")),
                  questions: bool = False, yes: bool = False):
    """Re-distill a project's raw sessions with the local model (opt-in backfill)."""
    import os
    os.environ.setdefault("MEMOR_LLM_DISTILL", "1")
    from memor.daemon import _make_llm, redistill_project
    from memor.embed.local import LocalEmbedder
    from memor.store.sqlite_store import SqliteStore
    llm = _make_llm()
    if llm is None:
        typer.echo("No local model available. Install llama-cpp-python + set MEMOR_LLM_DISTILL=1.")
        raise typer.Exit(1)
    if not yes:
        typer.echo("This re-distills the whole project locally (minutes to hours "
                   "on CPU). Old distilled memories are deactivated (reversible). "
                   "Re-run with --yes to proceed.")
        raise typer.Exit(0)
    e = LocalEmbedder()
    s = SqliteStore(db, dim=e.dim)
    def prog(i, n, sid): typer.echo(f"[{i}/{n}] {sid}")
    stats = redistill_project(s, e, llm, project, gen_questions=questions, progress=prog)
    typer.echo(f"Redistill complete: {stats}")


@app.command("ingest-project")
def ingest_project(project_dir: str, project: str = typer.Option(...),
                   db: str = typer.Option(str(Path.home() / ".memor" / "memor.db")), fake: bool = False, no_filter: bool = False):
    """Recursively ingest all .jsonl transcripts (including subagent transcripts) from a Claude Code project directory."""
    e = _embedder(fake)
    s = SqliteStore(_db_path(db), dim=e.dim)
    files = sorted(Path(project_dir).rglob("*.jsonl"))
    total = 0
    for f in files:
        arts = parse_transcript(f, project=project, filter_noise=not no_filter)
        if arts:
            s.add_artifacts(arts, e.embed([a.text for a in arts]))
            total += len(arts)
            typer.echo(f"  {f.name}: {len(arts)} chunks")
    typer.echo(f"ingested {total} chunks from {len(files)} files")

@app.command("ingest-doc")
def ingest_doc(path: str, project: str = typer.Option(...), kind: str = "note",
               db: str = typer.Option(str(Path.home() / ".memor" / "memor.db")),
               fake: bool = False):
    """Import one markdown or text file, once.

    For a folder that should stay in step with its files, use
    ``memor docs watch <dir>`` instead: this command is a one-shot import and
    does not notice later edits.

    Secrets are redacted on the way in, the same as every other ingest path.
    """
    from memor.ingest.documents import parse_document
    e = _embedder(fake); s = SqliteStore(_db_path(db), dim=e.dim)
    arts = parse_document(Path(path), project=project, kind=kind)
    s.add_artifacts(arts, e.embed([a.text for a in arts]))
    typer.echo(f"ingested {len(arts)} chunks from {path}")


docs_app = typer.Typer(no_args_is_help=True, help="Watch folders of notes as memory.")
app.add_typer(docs_app, name="docs")


def _doc_dirs() -> list[str]:
    from memor.config import load_config
    return list(load_config().get("document_dirs") or [])


@docs_app.command("watch")
def docs_watch(path: str):
    """Watch a folder of notes, so the daemon keeps it ingested.

    ``ingest-doc`` imported a file once and never looked again, which made
    documents the only source a user had to remember to feed. A memory layer
    with a manual step is one the user stops using, and on this machine the
    result was zero documents against 33,367 session chunks.

    Watching is safe because chunk ids are content-hashed: an unchanged file
    costs nothing to re-read, and a chunk that no longer appears in the file is
    retired rather than left to answer questions from a deleted draft.

    Point this at notes that live outside a repo. Pointing it at a repo's own
    docs/ is allowed but usually wrong -- the agent can already open those.
    """
    from memor.config import load_config, save_config

    target = Path(path).expanduser().resolve()
    if not target.is_dir():
        typer.echo(f"not a directory: {target}", err=True)
        raise typer.Exit(1)

    cfg = load_config()
    dirs = list(cfg.get("document_dirs") or [])
    if str(target) in dirs:
        typer.echo(f"already watching {target}")
        return
    dirs.append(str(target))
    cfg["document_dirs"] = dirs
    save_config(cfg)

    from memor.ingest.document_watch import scan_document_files

    found = scan_document_files(target)
    typer.echo(f"watching {target}")
    typer.echo(f"  {len(found)} documents found; the daemon ingests them on its next poll")
    if not found:
        typer.echo("  (nothing matched .md/.markdown/.txt/.rst)")


@docs_app.command("unwatch")
def docs_unwatch(path: str):
    """Stop watching a folder. Already-ingested notes stay in the store."""
    from memor.config import load_config, save_config

    target = str(Path(path).expanduser().resolve())
    cfg = load_config()
    dirs = [d for d in (cfg.get("document_dirs") or []) if d != target]
    if len(dirs) == len(cfg.get("document_dirs") or []):
        typer.echo(f"not watching {target}")
        return
    cfg["document_dirs"] = dirs
    save_config(cfg)
    typer.echo(f"stopped watching {target}")


@docs_app.command("list")
def docs_list(db: str = typer.Option(str(Path.home() / ".memor" / "memor.db"))):
    """Show watched folders and how many notes are actually in the store."""
    dirs = _doc_dirs()
    if not dirs:
        typer.echo("No document folders watched.")
        typer.echo("  memor docs watch ~/notes")
        return

    from memor.ingest.document_watch import scan_document_files

    for d in dirs:
        found = scan_document_files(Path(d))
        typer.echo(f"{d}  ({len(found)} documents on disk)")

    path = _db_path(db)
    if Path(path).exists():
        import sqlite3
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                "SELECT project, COUNT(*) FROM artifacts "
                "WHERE kind='note' AND active=1 GROUP BY project ORDER BY 2 DESC"
            ).fetchall()
        finally:
            conn.close()
        typer.echo("")
        if rows:
            typer.echo("In the store:")
            for proj, n in rows:
                typer.echo(f"  {proj}: {n} chunks")
        else:
            typer.echo("In the store: nothing yet — run `memor backfill` or wait for the daemon.")


@app.command("reingest")
def reingest(project: str = typer.Option(None, help="Only reingest a specific project"),
             projects_dir: str = typer.Option(None, help="Override ~/.claude/projects/"),
             confirm: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation")):
    """Re-ingest transcripts. Without --project, wipes the entire DB and starts fresh.
    With --project, only clears and re-ingests that project's data."""
    from memor.daemon import (
        CLAUDE_PROJECTS_DIR, DEFAULT_DB, STATE_FILE, DISTILLED_FILE,
        run_poll_cycle, scan_transcripts, ingest_file, _make_embedder,
        save_state, save_distilled_state, load_state, load_distilled_state,
    )
    d = Path(projects_dir) if projects_dir else CLAUDE_PROJECTS_DIR

    if project:
        if not confirm:
            typer.confirm(
                f'This will clear all data for project "{project}" and re-ingest. Continue?',
                abort=True)
        db_path = str(DEFAULT_DB)
        if not DEFAULT_DB.exists():
            typer.echo("No database found. Run 'memor daemon' first.")
            raise typer.Exit(1)
        embedder = _make_embedder()
        store = SqliteStore(db_path, dim=embedder.dim)
        deleted = store.db.execute(
            "DELETE FROM artifacts WHERE project=?", (project,)).rowcount
        store.db.commit()
        typer.echo(f"  cleared {deleted} artifacts for project '{project}'")
        state = load_state()
        transcripts = scan_transcripts(d)
        count = 0
        for path, proj_name in transcripts:
            if proj_name == project:
                n = ingest_file(path, proj_name, store, embedder)
                state[str(path)] = path.stat().st_mtime
                count += n
        save_state(state)
        distilled = load_distilled_state()
        distilled.clear()
        distilled.awaiting.clear()
        save_distilled_state(distilled)
        typer.echo(f"Done: re-ingested {count} chunks for project '{project}'")
    else:
        if not confirm:
            typer.confirm(
                f"This will delete {DEFAULT_DB} and re-ingest all transcripts. Continue?",
                abort=True)
        for f in [DEFAULT_DB, STATE_FILE, DISTILLED_FILE]:
            if f.exists():
                f.unlink()
                typer.echo(f"  deleted {f}")
        embedder = _make_embedder()
        store = SqliteStore(str(DEFAULT_DB), dim=embedder.dim)
        typer.echo(f"Re-ingesting from {d}...")
        state, distilled, _ = run_poll_cycle({}, store, embedder, d)
        save_state(state)
        save_distilled_state(distilled)
        chunks = store.db.execute(
            "SELECT COUNT(*) as c FROM artifacts WHERE kind='session_chunk' AND active=1"
        ).fetchone()["c"]
        memories = store.db.execute(
            "SELECT COUNT(*) as c FROM artifacts WHERE kind='memory' AND active=1"
        ).fetchone()["c"]
        typer.echo(f"Done: {chunks} chunks, {memories} memories")


@app.command("forget-stale")
def forget_stale(days: int = typer.Option(30, help="Deactivate memories not recalled in this many days"),
                 db: str = typer.Option(str(Path.home() / ".memor" / "memor.db")),
                 confirm: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation")):
    """Deactivate memories that haven't been recalled in N days."""
    db_path = _db_path(db)
    if not Path(db_path).exists():
        typer.echo("No database found.")
        raise typer.Exit(1)
    s = SqliteStore(db_path, dim=_get_dim(db_path))
    stale = s.get_stale_memories(days)
    if not stale:
        typer.echo("No stale memories found.")
        return
    if not confirm:
        typer.confirm(f"Deactivate {len(stale)} memories not recalled in {days} days?", abort=True)
    count = s.deactivate_stale(days)
    typer.echo(f"Deactivated {count} stale memories.")


@app.command("backfill-disputes")
def backfill_disputes_cmd(
    project: str = typer.Option(None, help="Limit to one project"),
    db: str = typer.Option(str(Path.home() / ".memor" / "memor.db")),
    fake: bool = False,
):
    """Scan active memories and record soft temporal disputes (KNN, idempotent)."""
    from memor.supersession import backfill_disputes
    db_path = _db_path(db)
    if not Path(db_path).exists():
        typer.echo("No database found.")
        raise typer.Exit(1)
    e = _embedder(fake)
    s = SqliteStore(db_path, dim=e.dim)
    stats = backfill_disputes(s, e, project=project)
    typer.echo(
        f"Scanned {stats['memories_scanned']} memories; "
        f"recorded {stats['disputes_recorded']} new dispute edges."
    )


@app.command("compact")
def compact(db: str = typer.Option(str(Path.home() / ".memor" / "memor.db")),
            fake: bool = False,
            confirm: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation")):
    """Rebuild the vector index to reclaim wasted space."""
    db_path = _db_path(db)
    if not Path(db_path).exists():
        typer.echo("No database found.")
        raise typer.Exit(1)
    dim = _get_dim(db_path)
    embedder = _embedder(fake)
    if embedder.dim != dim:
        typer.echo(f"Warning: embedder dim={embedder.dim} != DB dim={dim}. Using DB dim.")
        from memor.embed.fake import FakeEmbedder
        embedder = FakeEmbedder(dim=dim)
    store = SqliteStore(db_path, dim=dim)
    chunk_count = store.db.execute("SELECT COUNT(*) as c FROM vec_artifacts_chunks").fetchone()["c"]
    active_count = store.db.execute("SELECT COUNT(*) as c FROM artifacts WHERE active=1").fetchone()["c"]
    db_size_mb = round(Path(db_path).stat().st_size / 1_048_576, 1)
    typer.echo(f"Current: {chunk_count} chunks, {active_count} active vectors, {db_size_mb} MB")
    if not confirm:
        typer.confirm("Rebuild vector index?", abort=True)
    typer.echo("Compacting...")
    result = store.rebuild_vec_index(embedder)
    db_size_after = round(Path(db_path).stat().st_size / 1_048_576, 1)
    typer.echo(f"Done: {result['vectors_reindexed']} vectors reindexed in {result['duration_ms']}ms")
    typer.echo(f"Chunks: {result['before_chunks']} -> {result['after_chunks']} (chunk_size={result['chunk_size']})")
    typer.echo(f"DB size: {db_size_mb} MB -> {db_size_after} MB")


@app.command("scan")
def scan(db: str = typer.Option(str(Path.home() / ".memor" / "memor.db")),
         purge: bool = typer.Option(False, "--purge", help="Redact secrets in place"),
         confirm: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation")):
    """Scan the memory DB for secrets (API keys, tokens, connection strings)."""
    from memor.redact import scan_artifacts, purge_secrets_from_db
    db_path = _db_path(db)
    if not Path(db_path).exists():
        typer.echo("No database found.")
        raise typer.Exit(1)
    s = SqliteStore(db_path, dim=_get_dim(db_path))
    findings = scan_artifacts(s)
    if not findings:
        typer.echo("No secrets detected in the memory store.")
        return
    typer.echo(f"Found potential secrets in {len(findings)} artifacts:")
    for f in findings[:20]:
        types = ", ".join(name for name, _ in f["secrets"])
        typer.echo(f"  [{f['kind']}] {f['artifact_id'][:30]} ({f['project']}) — {types}")
    if len(findings) > 20:
        typer.echo(f"  ... and {len(findings) - 20} more")
    if purge:
        if not confirm:
            typer.confirm(f"Redact secrets in {len(findings)} artifacts?", abort=True)
        count = purge_secrets_from_db(s)
        typer.echo(f"Redacted secrets in {count} artifacts.")
    else:
        typer.echo("Run with --purge to redact these secrets in place.")


@app.command("daemon")
def daemon(poll_interval: int = typer.Option(30, help="Seconds between polls"),
           projects_dir: str = typer.Option(None, help="Override ~/.claude/projects/")):
    """Run the auto-ingest daemon (foreground). Watches Claude, Codex, Kimi, Goose and jcode sessions."""
    from memor.daemon import run_daemon, CLAUDE_PROJECTS_DIR
    d = Path(projects_dir) if projects_dir else CLAUDE_PROJECTS_DIR
    run_daemon(poll_interval=poll_interval, projects_dir=d)


@app.command("grade-recalls")
def grade_recalls(
    db: str = typer.Option(str(Path.home() / ".memor" / "memor.db")),
):
    """Settle verdicts on recalls the daemon already passed over.

    The feedback loop grades a session as it is ingested, so recalls served
    before the loop reached every agent stay pending: their sessions will not
    be scanned again. This walks the local sources once and grades what it can.

    A recall whose session text is no longer on disk stays pending. That is the
    correct outcome, not a failure -- a verdict invented from a different
    session is worse than an honest gap.
    """
    from memor.backfill_feedback import backfill_feedback, _pending_count
    from memor.store.sqlite_store import SqliteStore, read_dim

    embedder = _auto_embedder()
    store = SqliteStore(db, dim=read_dim(db, embedder.dim))
    before = _pending_count(store)
    typer.echo(f"pending verdicts: {before:,}")
    if not before:
        typer.echo("nothing to grade.")
        return

    settled = backfill_feedback(store, embedder=embedder)
    after = _pending_count(store)
    typer.echo(f"settled {settled:,}; {after:,} still pending")
    if after:
        typer.echo("Recalls stay pending when their session text is no longer "
                   "on disk -- compacted sessions cannot be graded after the "
                   "fact. New recalls are graded as their sessions arrive.")


@app.command("backfill")
def backfill(
    projects_dir: str = typer.Option(None, help="Override ~/.claude/projects/"),
    db: str = typer.Option(str(Path.home() / ".memor" / "memor.db")),
    rescan: bool = typer.Option(
        False, "--rescan",
        help="Re-read finished sessions too, to pick up ingest fixes. Adds only what is missing."),
):
    """One-shot ingest of Claude, Codex, Cursor, Kimi, Goose and jcode sessions into the memory store."""
    from memor.daemon import (
        CLAUDE_PROJECTS_DIR, DEFAULT_DB, _configured_document_dirs,
        _make_embedder, _make_llm, default_local_source_paths, rescan_sources,
        run_backfill,
    )
    from memor.store.sqlite_store import SqliteStore

    db_path = _db_path(db) if db else str(DEFAULT_DB)
    embedder = _make_embedder()
    store = SqliteStore(db_path, dim=embedder.dim)
    claude_dir = Path(projects_dir) if projects_dir else CLAUDE_PROJECTS_DIR
    if rescan:
        typer.echo("Re-reading every local agent session...")
        counts = rescan_sources(store, embedder, **{
            **default_local_source_paths(),
            "claude_projects_dir": claude_dir,
            "document_dirs": _configured_document_dirs(),
        })
    else:
        typer.echo("Backfilling local agent sessions (Claude + Codex + Cursor + Kimi + Goose)...")
        counts = run_backfill(
            store,
            embedder,
            projects_dir=claude_dir,
            llm=_make_llm(),
        )
    if counts:
        for agent, n in sorted(counts.items()):
            typer.echo(f"  {agent}: {n} chunks")
    else:
        typer.echo("  nothing new to ingest")
    chunks = store.db.execute(
        "SELECT COUNT(*) as c FROM artifacts WHERE kind='session_chunk' AND active=1"
    ).fetchone()["c"]
    memories = store.db.execute(
        "SELECT COUNT(*) as c FROM artifacts WHERE kind='memory' AND active=1"
    ).fetchone()["c"]
    typer.echo(f"Store now: {chunks} chunks, {memories} memories")


def _install_hook_logic(settings_path: Path, hook_command: str) -> None:
    """Core logic for install-hook, separated for testing."""
    if settings_path.exists():
        data = json.loads(settings_path.read_text())
    else:
        data = {}
    hooks = data.setdefault("hooks", {})
    prompt_hooks = hooks.setdefault("UserPromptSubmit", [])
    hook_cmd = {"type": "command", "command": hook_command, "timeout": 5000}
    entry = {"matcher": "", "hooks": [hook_cmd]}
    existing_idx = None
    for i, group in enumerate(prompt_hooks):
        for h in group.get("hooks", []):
            if "memor-hook" in h.get("command", ""):
                existing_idx = i
                break
        if existing_idx is not None:
            break
    if existing_idx is not None:
        prompt_hooks[existing_idx] = entry
    else:
        prompt_hooks.append(entry)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps(data, indent=2))


def codex_legacy_hooks_path(home: Path | None = None) -> Path:
    """Where memor used to write the Codex hook. Codex never read it."""
    return (home or Path.home()) / ".codex" / "hooks" / "hooks.json"


def _without_memor_hook(groups: list) -> list:
    """Hook groups minus memor's handler, keeping everyone else's.

    Handles both shapes: Codex's nested groups, and the flat entries memor
    itself once wrote.
    """
    kept = []
    for group in groups:
        if not isinstance(group, dict):
            kept.append(group)
            continue
        if "memor-hook" in str(group.get("command", "")):
            continue
        handlers = group.get("hooks")
        if isinstance(handlers, list):
            others = [h for h in handlers if not (
                isinstance(h, dict) and "memor-hook" in str(h.get("command", "")))]
            if len(others) != len(handlers):
                if not others:
                    continue
                group = {**group, "hooks": others}
        kept.append(group)
    return kept


def _install_hook_logic_codex(hooks_path: Path, hook_command: str) -> None:
    """Register the recall hook in Codex's ``~/.codex/hooks.json``.

    Codex takes matcher groups holding typed handlers, as Claude Code does,
    and drops any other shape without a warning.
    """
    if hooks_path.exists():
        data = json.loads(hooks_path.read_text())
    else:
        data = {}
    hooks = data.setdefault("hooks", {})
    hooks["UserPromptSubmit"] = _without_memor_hook(
        hooks.get("UserPromptSubmit") or []) + [
        {"hooks": [{"type": "command", "command": hook_command, "timeout": 5}]}]
    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    hooks_path.write_text(json.dumps(data, indent=2))


def _read_prompt_hooks(hooks_path: Path) -> tuple[dict, list]:
    """The file's data and its UserPromptSubmit groups; empty if unusable."""
    try:
        data = json.loads(hooks_path.read_text())
        groups = data["hooks"]["UserPromptSubmit"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}, []
    return (data, groups) if isinstance(groups, list) else ({}, [])


def _has_memor_hook(hooks_path: Path) -> bool:
    _, groups = _read_prompt_hooks(hooks_path)
    return len(_without_memor_hook(groups)) != len(groups)


def _remove_legacy_codex_hook(hooks_path: Path) -> None:
    """Take memor's entry out of the old file; drop the file if it was all ours."""
    data, groups = _read_prompt_hooks(hooks_path)
    kept = _without_memor_hook(groups)
    if len(kept) == len(groups):
        return
    if kept:
        data["hooks"]["UserPromptSubmit"] = kept
    else:
        del data["hooks"]["UserPromptSubmit"]
    if data == {"hooks": {}}:
        hooks_path.unlink()
    else:
        hooks_path.write_text(json.dumps(data, indent=2))


#: Marker identifying our PostToolUse handler inside a settings file.
POSTTOOL_HOOK_MARKER = "memor-posttool-compress"


def _ci_pattern(names, extra: tuple[str, ...] = ()) -> str:
    """Case-insensitive alternation that a JavaScript regex engine accepts.

    Claude Code compiles ``matcher`` with JavaScript's ``RegExp``, which has no
    inline-flag syntax: ``(?i)`` is not "ignore case" there, it is a syntax
    error, and the whole group fails to compile. A matcher that does not
    compile matches nothing, silently -- the hook is registered, the settings
    file looks right, and no tool output is ever compressed. That is exactly
    how this path went 13 days without recording a single saving while every
    service reported healthy.

    Per-character classes (``[Bb][Aa][Ss][Hh]``) say the same thing in the
    subset both engines share, so the pattern keeps working whichever agent
    reads it.
    """
    def one(name: str) -> str:
        return "".join(
            f"[{c.upper()}{c.lower()}]" if c.isalpha() else re.escape(c)
            for c in name
        )

    # ``extra`` holds alternatives already written in that shared subset, such
    # as the MCP prefix, which is lowercase by construction and must keep its
    # ``.*`` rather than have it escaped.
    return "^(" + "|".join([one(n) for n in sorted(names)] + list(extra)) + ")$"


def _install_posttool_compress(settings_path: Path, hook_command: str) -> None:
    """Register the PostToolUse output compressor for Claude Code.

    The matcher is derived from ``COMPRESSIBLE_TOOLS`` rather than hardcoded.
    It was pinned to ``Bash`` while the hook's own allowlist grew, and the two
    disagreeing silently is the worst outcome: the wider allowlist becomes dead
    code, and nothing reports that the tools added are never reached.

    It stays an allowlist rather than ``.*`` for the reason it always was: the
    hook re-checks the tool name anyway, and a narrow matcher means no process
    is spawned for the Read and Edit calls it would refuse, which is most of
    them. ``LOSSLESS_TOOL_NAMES`` (Grep) and MCP tools are admitted too; the
    hook only ever rewrites those without losing content.

    Anchored, because an unanchored alternation matches by substring: a bare
    ``ls`` also matches ``Tools``, and ``bash`` matches anything containing it.
    The hook would decline those on its own allowlist, but only after paying
    for a process spawn on tool calls it was never meant to see.
    """
    from memor.posttool_compress import (
        COMPRESSIBLE_TOOLS, LOSSLESS_TOOL_NAMES, MCP_TOOL_PATTERN,
    )

    if settings_path.exists():
        data = json.loads(settings_path.read_text())
    else:
        data = {}
    hooks = data.setdefault("hooks", {})
    post_hooks = hooks.setdefault("PostToolUse", [])
    # Case-insensitive so one matcher serves agents that disagree on
    # capitalisation for the same tool (`Bash` in Claude Code, `bash` in
    # jcode) -- spelled out per character, because the matcher is consumed by
    # a JavaScript regex engine. See `_ci_pattern`.
    entry = {
        "matcher": _ci_pattern(COMPRESSIBLE_TOOLS | LOSSLESS_TOOL_NAMES,
                               extra=(MCP_TOOL_PATTERN,)),
        "hooks": [{"type": "command", "command": hook_command, "timeout": 10}],
    }
    for i, group in enumerate(post_hooks):
        if any(POSTTOOL_HOOK_MARKER in h.get("command", "")
               for h in group.get("hooks", [])):
            post_hooks[i] = entry
            break
    else:
        post_hooks.append(entry)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps(data, indent=2))


def _uninstall_posttool_compress(settings_path: Path) -> bool:
    """Remove our PostToolUse handler, leaving anyone else's intact."""
    if not settings_path.exists():
        return False
    try:
        data = json.loads(settings_path.read_text())
    except json.JSONDecodeError:
        return False
    post_hooks = data.get("hooks", {}).get("PostToolUse")
    if not isinstance(post_hooks, list):
        return False
    kept = [
        g for g in post_hooks
        if not any(POSTTOOL_HOOK_MARKER in h.get("command", "")
                   for h in g.get("hooks", []))
    ]
    if len(kept) == len(post_hooks):
        return False
    if kept:
        data["hooks"]["PostToolUse"] = kept
    else:
        # Leave no empty scaffolding behind in the user's settings.
        data["hooks"].pop("PostToolUse", None)
    settings_path.write_text(json.dumps(data, indent=2))
    return True


def _install_hook_logic_copilot(hooks_path: Path, hook_command: str) -> None:
    if hooks_path.exists():
        data = json.loads(hooks_path.read_text())
    else:
        data = {"version": 1, "hooks": {}}
    data.setdefault("version", 1)
    hooks = data.setdefault("hooks", {})
    prompt_hooks = hooks.setdefault("userPromptSubmitted", [])
    entry = {"type": "command", "bash": hook_command, "timeoutSec": 5}
    existing_idx = None
    for i, h in enumerate(prompt_hooks):
        if "memor-hook" in h.get("bash", ""):
            existing_idx = i
            break
    if existing_idx is not None:
        prompt_hooks[existing_idx] = entry
    else:
        prompt_hooks.append(entry)
    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    hooks_path.write_text(json.dumps(data, indent=2))


def _stamp_hook_command(agent: str, hook_command: str) -> str:
    """Prefix the hook command so memor-hook can label the calling agent."""
    return f"env MEMOR_HOOK_AGENT={agent} {hook_command}"


def kimi_config_paths(home: Path | None = None) -> list[Path]:
    """The config of each Kimi on this machine: Kimi Code, then kimi-cli.

    kimi-cli is discontinued, and moving to Kimi Code leaves its folder behind,
    so ``~/.kimi`` existing does not mean it is the one in use.
    """
    from memor.ingest.kimi import kimi_code_home

    new = kimi_code_home() if home is None else home / ".kimi-code"
    old = (home or Path.home()) / ".kimi"
    return [d / "config.toml" for d in (new, old) if d.is_dir()] or [new / "config.toml"]


def kimi_config_path(home: Path | None = None) -> Path:
    """The config of the Kimi in use."""
    return kimi_config_paths(home)[0]


def _install_hook_logic_kimi(config_path: Path, hook_command: str) -> None:
    """Add a UserPromptSubmit [[hooks]] entry to Kimi's config.toml."""
    import re

    stamped = _stamp_hook_command("kimi", hook_command)
    text = config_path.read_text() if config_path.exists() else ""
    # Empty `hooks = []` conflicts with [[hooks]] array-of-tables syntax.
    lines = [
        line for line in text.splitlines()
        if line.strip().replace(" ", "") != "hooks=[]"
    ]
    text = "\n".join(lines)
    # Drop any prior memor [[hooks]] block so reinstall is idempotent.
    parts = re.split(r"(?=^\[\[hooks\]\])", text, flags=re.M)
    kept: list[str] = []
    for part in parts:
        if part.startswith("[[hooks]]") and "memor-hook" in part:
            continue
        kept.append(part)
    text = "".join(kept).rstrip()
    block = (
        "[[hooks]]\n"
        'event = "UserPromptSubmit"\n'
        f'command = "{stamped}"\n'
        "timeout = 5\n"
    )
    config_path.parent.mkdir(parents=True, exist_ok=True)
    if text:
        config_path.write_text(text + "\n\n" + block)
    else:
        config_path.write_text(block)


def _install_hook_logic_goose(plugin_dir: Path, hook_command: str) -> None:
    """Install an Open Plugins hook plugin under ~/.agents/plugins/memor/."""
    stamped = _stamp_hook_command("goose", hook_command)
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.json").write_text(json.dumps({
        "name": "memor",
        "version": "0.1.0",
        "description": "Memor shared memory recall on every prompt",
    }, indent=2) + "\n")
    hooks_dir = plugin_dir / "hooks"
    hooks_dir.mkdir(exist_ok=True)
    data = {
        "hooks": {
            "UserPromptSubmit": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": stamped,
                            "timeout": 5,
                        }
                    ]
                }
            ]
        }
    }
    (hooks_dir / "hooks.json").write_text(json.dumps(data, indent=2) + "\n")


def _install_hook_logic_jcode(config_path: Path, hook_command: str) -> None:
    """Point jcode's turn_end/session_end hooks at memor's ingest trigger.

    jcode's hooks are observers: detached, fire-and-forget, and their stdout is
    discarded. That rules out recall, which needs to return context into the
    prompt, but makes them an ideal *ingest* trigger -- a slow ingest cannot
    delay a turn. ``turn_end`` also carries the session's cwd, which is how a
    jcode session gets scoped to the right project.

    Written as plain keys inside the existing ``[hooks]`` table, and any prior
    memor entries are dropped first so reinstalling is idempotent.
    """
    import re

    stamped = _stamp_hook_command("jcode", hook_command)
    text = config_path.read_text() if config_path.exists() else ""

    if "[hooks]" not in text:
        text = (text.rstrip() + "\n\n[hooks]\n") if text.strip() else "[hooks]\n"

    out: list[str] = []
    in_hooks = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            if in_hooks and stripped != "[hooks]":
                # Leaving the table: append our keys before the next section.
                out.append(f'turn_end = "{stamped}"')
                out.append(f'session_end = "{stamped}"')
                out.append("")
                in_hooks = False
            if stripped == "[hooks]":
                in_hooks = True
            out.append(line)
            continue
        # Drop any previous memor hook lines so this is idempotent.
        if in_hooks and re.match(r"^\s*(turn_end|session_end|turn_start)\s*=", line) \
                and "memor" in line:
            continue
        out.append(line)

    if in_hooks:
        out.append(f'turn_end = "{stamped}"')
        out.append(f'session_end = "{stamped}"')

    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("\n".join(out).rstrip() + "\n")


AGENT_CHOICES = [
    ("claude", "~/.claude/settings.json", "Claude Code"),
    ("codex", "~/.codex/hooks.json", "Codex CLI"),
    ("copilot", "~/.copilot/hooks/memor.json", "Copilot CLI"),
    ("kimi", "~/.kimi-code/config.toml", "Kimi"),
    ("goose", "~/.agents/plugins/memor/", "Goose"),
    ("jcode", "~/.jcode/config.toml", "Jcode"),
]


def _prompt_agent() -> str:
    typer.echo("Which agent do you want to install the recall hook for?\n")
    for i, (key, _, label) in enumerate(AGENT_CHOICES, 1):
        typer.echo(f"  {i}. {label}")
    typer.echo()
    n = len(AGENT_CHOICES)
    while True:
        choice = typer.prompt(f"Choose (1-{n})", default="1")
        try:
            idx = int(choice) - 1
            if 0 <= idx < len(AGENT_CHOICES):
                return AGENT_CHOICES[idx][0]
        except ValueError:
            pass
        typer.echo(f"Invalid choice. Enter 1-{n}.")


def _mcp_targets(agent: str | None, every: bool) -> list[str]:
    from memor.mcp_install import MCP_AGENTS, detected_agents

    if every:
        found = detected_agents()
        if not found:
            typer.echo("No supported agent found on this machine.", err=True)
            raise typer.Exit(1)
        return found
    if agent is None or agent.lower() not in MCP_AGENTS:
        problem = "Name an agent with --agent, or use --all." if agent is None \
            else f"Unknown agent '{agent}'."
        typer.echo(f"{problem} Agents: {', '.join(MCP_AGENTS)}", err=True)
        raise typer.Exit(1)
    return [agent.lower()]


@app.command("install-mcp")
def install_mcp(
    agent: str | None = typer.Option(None, help="Agent to give memor's tools to"),
    every: bool = typer.Option(False, "--all", help="Every agent found on this machine"),
):
    """Give agents memor_recall, memor_get and memor_retrieve as MCP tools.

    Hooks push memories at the start of a prompt; these let the model search
    and open them itself. Works without the proxy. For jcode, whose hooks
    cannot inject, it is the only way memories arrive.
    """
    from memor.mcp_install import MCP_AGENTS, install

    failed = False
    for name in _mcp_targets(agent, every):
        label = MCP_AGENTS[name].label
        try:
            results = install(name)
        except Exception as exc:  # one bad config must not stop the others
            failed = True
            typer.echo(f"{label}: not registered. {exc}", err=True)
            continue
        for path, changed in results:
            typer.echo(f"{label}: {'registered in' if changed else 'already in'} {path}")
        if any(changed for _, changed in results):
            typer.echo(f"  {MCP_AGENTS[name].note}")
    if failed:
        raise typer.Exit(1)


@app.command("uninstall-mcp")
def uninstall_mcp(
    agent: str | None = typer.Option(None, help="Agent to remove memor's tools from"),
    every: bool = typer.Option(False, "--all", help="Every agent found on this machine"),
):
    """Remove memor's MCP server from agents, leaving their other servers."""
    from memor.config import is_proxy_agent
    from memor.mcp_install import MCP_AGENTS, uninstall

    failed = False
    for name in _mcp_targets(agent, every):
        label = MCP_AGENTS[name].label
        try:
            results = uninstall(name)
        except Exception as exc:
            failed = True
            typer.echo(f"{label}: not removed. {exc}", err=True)
            continue
        for path, changed in results:
            typer.echo(f"{label}: {'removed from' if changed else 'was not in'} {path}")
        if is_proxy_agent(name):
            typer.echo("  Its proxy is still on, so it can no longer fetch the "
                       "originals of results memor shortens.")
    if failed:
        raise typer.Exit(1)


@app.command("install-hook")
def install_hook(agent: str | None = typer.Option(
        None,
        help="Agent: claude, codex, copilot, kimi, goose, jcode (interactive if omitted)")):
    """Install the recall hook for a supported coding agent."""
    import shutil
    agent_keys = {key for key, _, _ in AGENT_CHOICES}

    if agent is None:
        agent = _prompt_agent()
    else:
        agent = agent.lower()

    if agent not in agent_keys:
        typer.echo(
            f"Unknown agent '{agent}'. Choose: {', '.join(sorted(agent_keys))}",
            err=True)
        raise typer.Exit(1)

    hook_bin = shutil.which("memor-hook")
    if not hook_bin:
        typer.echo("Error: 'memor-hook' not found on PATH.", err=True)
        typer.echo("  If you installed with pipx: pipx install memor-cli", err=True)
        typer.echo("  If developing locally: pip install -e .", err=True)
        raise typer.Exit(1)

    config_path_str, agent_name = next(
        (p, n) for k, p, n in AGENT_CHOICES if k == agent
    )
    config_path = Path(config_path_str).expanduser()

    if agent == "claude":
        _install_hook_logic(config_path, hook_bin)
    elif agent == "codex":
        _install_hook_logic_codex(config_path, hook_bin)
        _remove_legacy_codex_hook(codex_legacy_hooks_path())
    elif agent == "copilot":
        _install_hook_logic_copilot(config_path, hook_bin)
    elif agent == "kimi":
        *others, config_path = kimi_config_paths()
        for path in (*others, config_path):
            _install_hook_logic_kimi(path, hook_bin)
        for path in others:
            typer.echo(f"Config updated: {path}")
    elif agent == "goose":
        _install_hook_logic_goose(config_path, hook_bin)
    elif agent == "jcode":
        # jcode's hooks cannot inject context, so they drive ingest instead of
        # recall, and that needs a different binary.
        jcode_bin = shutil.which("memor-jcode-hook")
        if not jcode_bin:
            typer.echo("Error: 'memor-jcode-hook' not found on PATH.", err=True)
            typer.echo("  Reinstall memor to pick up the new entry point.", err=True)
            raise typer.Exit(1)
        _install_hook_logic_jcode(config_path, jcode_bin)
        hook_bin = jcode_bin

    typer.echo(f"\nHook installed for {agent_name}: {hook_bin}")
    typer.echo(f"Config updated: {config_path}")
    if agent == "codex":
        typer.echo()
        typer.echo("Codex runs a hook only once you trust it: start codex, run /hooks,")
        typer.echo("and approve memor-hook. Until then no memories are recalled.")
    if agent == "jcode":
        typer.echo()
        typer.echo("Note: jcode hooks are observers, so this ingests jcode's work")
        typer.echo("into memor on every turn. jcode itself is not served recall")
        typer.echo("through hooks -- its hook stdout is discarded by design.")
    typer.echo()
    typer.echo("Pre-downloading embedding model...")
    try:
        from memor.embed.local import LocalEmbedder
        embedder = LocalEmbedder()
        typer.echo(f"  model ready (dim={embedder.dim})")
    except Exception as e:
        typer.echo(f"  model download failed: {e}")
        typer.echo("  retry later with: memor setup-model")
    typer.echo()
    typer.echo("Next steps:")
    typer.echo("  1. Start the daemon: memor service install")
    typer.echo("     (or foreground: memor daemon)")
    typer.echo("  2. Open the dashboard: memor dashboard")
    typer.echo("  Everything works locally — no API keys needed.")


@app.command("install-cursor-compress-hooks")
def install_cursor_compress_hooks_cmd():
    """Install Cursor preToolUse hook to compress Shell tool output (subscription Composer)."""
    from memor.cursor_compress_install import install_cursor_compress_hooks

    try:
        lines = install_cursor_compress_hooks()
    except RuntimeError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1)

    for line in lines:
        typer.echo(line)


@app.command("install-compress-hook")
def install_compress_hook_cmd(
    agent: str = typer.Option("claude", "--agent", help="claude"),
):
    """Compress Bash output before it enters the transcript (Claude Code).

    Complements the proxy rather than duplicating it. The proxy can only shrink
    a payload after it is already part of the conversation, where most of the
    request is history it must leave byte-exact; this crushes command output at
    the moment it is produced, so it never enters the prefix at full size.
    """
    if agent != "claude":
        typer.echo(f"Error: unsupported agent '{agent}' (claude only)", err=True)
        raise typer.Exit(1)

    import shutil

    hook_bin = shutil.which("memor-posttool-compress")
    if not hook_bin:
        typer.echo(
            "Error: memor-posttool-compress not found on PATH.\n"
            "  Reinstall memor (pipx install --force memor-cli) and retry.",
            err=True,
        )
        raise typer.Exit(1)

    settings_path = Path.home() / ".claude" / "settings.json"
    _install_posttool_compress(settings_path, hook_bin)
    typer.echo("Installed PostToolUse output compression for Claude Code.")
    typer.echo(f"  Updated {settings_path}")
    typer.echo("  Scope: Bash output only. Reads, greps and source are untouched,")
    typer.echo("  and failed commands pass through uncompressed.")
    typer.echo("  Savings land on the dashboard: memor compression-worth")
    typer.echo("  Restart Claude Code to load the hook.")


@app.command("uninstall-compress-hook")
def uninstall_compress_hook_cmd():
    """Remove the PostToolUse output compression hook."""
    settings_path = Path.home() / ".claude" / "settings.json"
    if _uninstall_posttool_compress(settings_path):
        typer.echo(f"Removed PostToolUse compression from {settings_path}")
    else:
        typer.echo("No memor PostToolUse compression hook was installed.")


@app.command("hook-worth")
def hook_worth_cmd(
    sessions: int = typer.Option(
        60, "--sessions", help="How many recent sessions to scan"),
):
    """What tool-output compression is worth on your own Bash output.

    Replays the real hook over real session transcripts, so the figure is
    yours rather than one measured on someone else's traffic. Reports the
    denominator it used, because this project has twice published a rate whose
    population turned out to be wrong.
    """
    from memor.eval.hook_worth import report

    for line in report(limit=sessions):
        typer.echo(line)


@app.command("uninstall-cursor-compress-hooks")
def uninstall_cursor_compress_hooks_cmd():
    """Remove Memor Cursor Shell compression hooks and restore backups."""
    from memor.cursor_compress_install import uninstall_cursor_compress_hooks

    typer.echo(uninstall_cursor_compress_hooks())


@app.command("compress-exec")
def compress_exec_cmd(
    cwd: str = typer.Option(None, "--cwd", help="Working directory for the shell command"),
    command: list[str] = typer.Argument(..., help="Shell command after --"),
):
    """Run a shell command and print compressed stdout/stderr (used by Cursor hook)."""
    from memor.cursor_compress_hook import run_compress_exec

    if not command:
        typer.echo("Error: provide a command after --", err=True)
        raise typer.Exit(2)
    shell_command = " ".join(command)
    workdir = cwd or str(Path.cwd())
    raise typer.Exit(run_compress_exec(cwd=workdir, command=shell_command))


@app.command("recall-worth")
def recall_worth_cmd(
    json_out: bool = typer.Option(False, "--json", help="Emit the raw summary as JSON."),
    min_per_arm: int = typer.Option(
        20, "--min-per-arm", help="Minimum episodes per arm before scoring."
    ),
):
    """Measure whether recall reduces work, per episode rather than per prompt.

    An episode is one user prompt through every tool call it triggers. Compares
    episodes where memor injected context against those where it did not,
    stratified by prompt length so an aggregate difference cannot come purely
    from which prompts happen to get recall.

    With the recall holdout on (`memor recall-holdout 0.1`), recall is withheld
    from a random share of the prompts it matched, and a MEASURED section
    compares the two arms: the causal figure the observational one can only
    bound. The whole-product ledger then counts recall's benefit, not only its
    cost.
    """
    import json as _json

    from memor.episodes import (
        format_ledger, format_report, scan_episodes, summarize, whole_product_ledger,
    )

    episodes = scan_episodes()
    summary = summarize(episodes, min_per_arm=min_per_arm)
    db_path = Path.home() / ".memor" / "memor.db"
    if db_path.exists():
        try:
            from memor.store.sqlite_store import read_dim

            store = SqliteStore(str(db_path), dim=read_dim(str(db_path), 256))
            recalled = sum(1 for e in episodes if e.assistant_steps > 0 and e.had_recall)
            summary["ledger"] = whole_product_ledger(store, summary["measured"], recalled)
        except Exception:
            pass
    if json_out:
        typer.echo(_json.dumps(summary, indent=2, default=str))
        return
    for line in format_report(summary):
        typer.echo(line)
    if "ledger" in summary:
        for line in format_ledger(summary["ledger"]):
            typer.echo(line)


@app.command("prove-recall")
def prove_recall_cmd(
    db: str = typer.Option(str(Path.home() / ".memor" / "memor.db"), "--db"),
    project: str = typer.Option(None, "--project", help="Limit offline A/B to one project."),
    offline_n: int = typer.Option(40, "--offline-n", help="Recent recall_log queries to re-score."),
    stamp: bool = typer.Option(False, "--stamp", help="Stamp recall baseline for forward G2 window."),
    skip_offline: bool = typer.Option(False, "--skip-offline"),
    out: str = typer.Option(None, "--out", help="Evidence JSON path."),
    fake: bool = typer.Option(False, "--fake", help="Use FakeEmbedder for offline A/B."),
):
    """Prove-recall campaign: matched ATT (G0) + strict vs default offline A/B (G1).

    Strict inject is opt-in via MEMOR_RECALL_PROFILE=strict. This command measures
    whether that profile is thriftier offline and whether the ATT meter is healthy.
    Forward ROI (G2) needs a stamped window of live traffic under strict.
    """
    import json as _json
    from pathlib import Path as _Path

    from memor.prove_recall import run_prove_recall

    embedder = _embedder(fake)
    evidence = run_prove_recall(
        db_path=_db_path(db),
        embedder=embedder,
        offline_n=offline_n,
        project=project,
        stamp=stamp,
        skip_offline=skip_offline,
        out_path=_Path(out) if out else None,
    )
    typer.echo(_json.dumps({
        "decision": evidence.get("decision"),
        "rationale": evidence.get("rationale"),
        "g0": evidence.get("g0_meter"),
        "g1": {k: v for k, v in (evidence.get("g1_offline_ab") or {}).items()
               if k in ("n_compared", "default_mean_tokens", "strict_mean_tokens",
                        "thrift_ratio", "default_memory_share", "strict_memory_share",
                        "g1_pass", "g1_reason")},
        "evidence_path": evidence.get("evidence_path"),
        "g2": evidence.get("g2_forward"),
    }, indent=2))
    if evidence.get("decision") in ("fail_meter", "fail_policy", "revert_strict"):
        raise typer.Exit(2)


@app.command("compression-worth")
def compression_worth_cmd(
    days: int = typer.Option(30, "--days", help="Window to report over."),
    db: str = typer.Option(
        str(Path.home() / ".memor" / "memor.db"), "--db", help="Memor DB path."
    ),
):
    """Report realized compression savings from the ledger, not from samples.

    A build log compresses 97%, but if most requests carry nothing compressible
    the realized figure is far lower. This reports what actually happened on
    your traffic.
    """
    from memor.compression_worth import report

    for line in report(_db_path(db), days=days):
        typer.echo(line)


@app.command("cost-compare")
def cost_compare_cmd(
    since: str = typer.Option(
        None,
        "--since",
        help="When the change was switched on: 'YYYY-MM-DD', 'YYYY-MM-DDTHH:MM', "
        "or 'Nd' for N days ago. Defaults to the recorded compression start.",
    ),
):
    """Did a change actually lower the bill? Compares cost per episode.

    Reads the provider's own token usage from transcripts rather than memor's
    ledger, so it measures spend rather than what the compressor believed it
    saved — and cache re-formation cost is included rather than invisible.
    Compared within episode-complexity bands, since a busier week would
    otherwise look like a regression.
    """
    import re
    import time
    from datetime import datetime

    from memor.config import load_config
    from memor.episodes import compare_at, format_comparison, scan_episodes

    boundary = None
    if since:
        m = re.fullmatch(r"(\d+)d", since.strip())
        if m:
            boundary = time.time() - int(m.group(1)) * 86400
        else:
            try:
                boundary = datetime.fromisoformat(since).timestamp()
            except ValueError:
                typer.echo(f"Could not read --since '{since}'", err=True)
                raise typer.Exit(2)
    else:
        boundary = load_config().get("compress_started_at")
        if not boundary:
            typer.echo(
                "No recorded start point. Enable compression with "
                "`memor compress-older --enable` (which records it), or pass --since.",
                err=True,
            )
            raise typer.Exit(2)

    for line in format_comparison(compare_at(scan_episodes(), float(boundary))):
        typer.echo(line)


@app.command("prune")
def prune_cmd(
    apply: bool = typer.Option(
        False, "--apply", help="Actually retire them. Without this, reports only."
    ),
):
    """Retire harness noise and duplicate copies from the retrieval pool.

    Ingestion deduplicates within a session but not across them, so anything an
    agent emits every run accumulates one copy per session. Duplicates do not
    merely waste space, they spend the recall budget: a live recall returned
    five memories of which three were the same text.

    Nothing is deleted. Rows are deactivated, so ids referenced by recall
    history stay valid and the pass is reversible.
    """
    from pathlib import Path

    from memor.prune import prune
    from memor.store.sqlite_store import SqliteStore, read_dim

    db_path = str(Path.home() / ".memor" / "memor.db")
    if not Path(db_path).exists():
        typer.echo("No database yet.", err=True)
        raise typer.Exit(2)
    store = SqliteStore(db_path, dim=read_dim(db_path, 256))
    r = prune(store, dry_run=not apply)

    typer.echo(f"active artifacts   {r['active_before']:>8,}")
    typer.echo(f"  harness noise    {r['noise']:>8,}")
    typer.echo(f"  duplicate copies {r['duplicates']:>8,}")
    typer.echo(f"  ----------------------------")
    typer.echo(f"  would retire     {r['total']:>8,}  ({r['pct']}%)")
    if r["dry_run"]:
        typer.echo("\nDry run. Re-run with --apply to retire them.")
    else:
        typer.echo(f"\nretired {r['retired']:,} — {r['active_after']:,} artifacts remain active")
        typer.echo("Reversible: these rows are deactivated, not deleted.")


@app.command("recall-baseline")
def recall_baseline_cmd(
    stamp: bool = typer.Option(
        False, "--stamp", help="Mark now as the start of a new recall baseline."
    ),
    clear: bool = typer.Option(False, "--clear", help="Forget the recorded baseline."),
):
    """Show or set the instant a recall change went live.

    The alternative to this is deleting the store to 'start clean', which
    throws away the ledgers — including the counterfactual runs that are the
    control arm for whatever you are trying to evaluate. Artifacts rebuild from
    your transcripts; recall history does not rebuild from anything. Stamping a
    boundary gets the clean comparison without the loss.
    """
    import time as _time

    from memor.recall_baseline import clear_baseline, get_baseline, stamp_baseline

    if clear:
        clear_baseline()
        typer.echo("Recall baseline cleared.")
        return
    if stamp:
        ts = stamp_baseline()
        typer.echo(f"Recall baseline stamped at {_time.strftime('%Y-%m-%d %H:%M', _time.localtime(ts))}")
        typer.echo("Run normally, then: memor recall-compare")
        return
    current = get_baseline()
    if not current:
        typer.echo("No recall baseline recorded. Set one with `memor recall-baseline --stamp`.")
        return
    typer.echo(
        f"Recall baseline: {_time.strftime('%Y-%m-%d %H:%M', _time.localtime(current))} "
        f"({round((_time.time() - current) / 86400, 1)}d ago)"
    )


@app.command("recall-compare")
def recall_compare_cmd(
    since: str = typer.Option(
        None, "--since",
        help="Boundary: 'YYYY-MM-DD', 'YYYY-MM-DDTHH:MM', or 'Nd' for N days ago. "
        "Defaults to the stamped recall baseline.",
    ),
):
    """Did the recall changes help? Reads across a stamped boundary.

    Three readings, weakest first: whether retrieval finds things, what share of
    what it served the agent actually used, and whether the with/without gap
    moved — the last being the only one that controls for the work itself
    changing over time.
    """
    import re
    import time as _time
    from datetime import datetime
    from pathlib import Path

    from memor.episodes import scan_episodes
    from memor.recall_baseline import (
        NOISE_FLOOR_PCT, VERDICT_TEXT, compare, get_baseline,
    )
    from memor.store.sqlite_store import SqliteStore, read_dim

    boundary = None
    if since:
        m = re.fullmatch(r"(\d+)d", since.strip())
        if m:
            boundary = _time.time() - int(m.group(1)) * 86400
        else:
            try:
                boundary = datetime.fromisoformat(since).timestamp()
            except ValueError:
                typer.echo(f"Could not read --since '{since}'", err=True)
                raise typer.Exit(2)
    else:
        boundary = get_baseline()
        if not boundary:
            typer.echo(
                "No recall baseline recorded. Stamp one with "
                "`memor recall-baseline --stamp`, or pass --since.",
                err=True,
            )
            raise typer.Exit(2)

    db_path = str(Path.home() / ".memor" / "memor.db")
    if not Path(db_path).exists():
        typer.echo("No database yet.", err=True)
        raise typer.Exit(2)
    store = SqliteStore(db_path, dim=read_dim(db_path, 256))
    result = compare(store, scan_episodes(), float(boundary))

    stamp = _time.strftime("%Y-%m-%d %H:%M", _time.localtime(result["boundary"]))
    typer.echo(f"Recall baseline: {stamp}  ({result['days_since']}d ago)")
    typer.echo("=" * 58)

    typer.echo("\nRETRIEVAL")
    for side in ("before", "after"):
        s = result["retrieval"][side]
        if not s.get("recalls"):
            typer.echo(f"  {side:<7} no recalls")
            continue
        note = "" if s.get("scored") else "  (small sample)"
        typer.echo(
            f"  {side:<7} {s['recalls']:>6,} recalls   hit {s['hit_rate']:.1%}   "
            f"score {s['median_top_score']:.2f}   {s['median_tokens']:.0f} tok{note}")
    if "hit_rate_delta_pp" in result["retrieval"]:
        typer.echo(f"  delta   {result['retrieval']['hit_rate_delta_pp']:+.1f}pp hit rate")

    v = result["verdicts"]
    typer.echo("\nVERDICTS ON WHAT WAS SERVED")
    if not v.get("scored"):
        typer.echo(f"  {v['served']} memories served, {v.get('pending', 0)} awaiting a verdict")
        typer.echo("  (the daemon settles these as it ingests sessions)")
    else:
        typer.echo(f"  {v['judged']:,} judged of {v['served']:,} served")
        typer.echo(f"  used {v['used']:,} ({v['used_pct']}%)   "
                   f"rejected {v['rejected']:,} ({v['rejected_pct']}%)")

    typer.echo("\nWORK PER EPISODE (with recall vs without)")
    for side in ("before", "after"):
        c = result["episodes"][side]
        if not c["scored"]:
            typer.echo(f"  {side:<7} {c['n_with']} with / {c['n_without']} without — too few")
            continue
        typer.echo(f"  {side:<7} {c['median_with']:.0f} vs {c['median_without']:.0f} "
                   f"tool calls  ({c['gap_pct']:+.1f}% gap)")
    if result["episodes"].get("did_pp") is not None:
        typer.echo(f"  change  {result['episodes']['did_pp']:+.1f}pp")

    typer.echo("\n" + "=" * 58)
    typer.echo(f"VERDICT: {result['verdict'].replace('_', ' ').upper()}")
    typer.echo("  " + VERDICT_TEXT.get(result["verdict"], ""))
    typer.echo(
        f"\n  Observational, not randomised. Differences under {NOISE_FLOOR_PCT}pp "
        f"are not\n  distinguishable from noise on this corpus.")


@app.command("recall-holdout")
def recall_holdout_cmd(
    fraction: float = typer.Argument(
        None, help="Share of recall-matched prompts to withhold memories from "
                   "(0-1). 0 turns the experiment off. Omit to show the setting."),
):
    """Show or set the randomized recall holdout.

    Withholds memories from a random share of the prompts recall matched, so
    `memor recall-worth` can measure what recall saves rather than bound it.
    Stored in ~/.memor/config.json, which the hook sidecar and the proxy both
    read on every recall, so it takes effect on the next prompt with no
    restart, however the agent or service was launched.
    """
    from memor import recall_experiment as rx
    from memor.config import set_recall_holdout_fraction

    if fraction is not None:
        if not 0 <= fraction <= 1:
            typer.echo("Error: fraction must be between 0 and 1 (0.1 = 10%)", err=True)
            raise typer.Exit(2)
        set_recall_holdout_fraction(fraction)

    value, source = rx.holdout_setting()
    if value > 0:
        typer.echo(f"recall holdout: on, {value:.0%} of matched prompts withheld")
        typer.echo("  costs you memory on that share of prompts while it runs")
    else:
        typer.echo("recall holdout: off")
    if source == "env":
        typer.echo(f"  {rx.ENV_VAR} is set in this shell and overrides the config")
    if fraction is not None and fraction > 0.5:
        typer.echo("  above 0.5 most prompts get no memory; 0.1 is enough to measure")

    db_path = Path.home() / ".memor" / "memor.db"
    if db_path.exists():
        try:
            from memor.store.sqlite_store import read_dim

            rows = SqliteStore(str(db_path), dim=read_dim(str(db_path), 256)) \
                .load_recall_experiment()
            arms = {a: sum(1 for r in rows if r["arm"] == a)
                    for a in (rx.ARM_TREATMENT, rx.ARM_CONTROL)}
            typer.echo(f"  recorded so far: {arms[rx.ARM_TREATMENT]:,} served, "
                       f"{arms[rx.ARM_CONTROL]:,} withheld")
        except Exception:
            pass
    typer.echo("  results: memor recall-worth")


@app.command("compress-older")
def compress_older_cmd(
    enable: bool = typer.Option(
        None, "--enable/--disable", help="Turn older-turn compression on or off."
    ),
):
    """Show or set whether payloads the agent has moved past get compressed.

    Off by default. The newest read of each file is always left byte-exact;
    only stale reads are skeletonized. Measure with `memor compression-worth`
    before leaving this on.
    """
    from memor.config import is_compress_older_turns, set_compress_older_turns

    if enable is None:
        state = "on" if is_compress_older_turns() else "off"
        typer.echo(f"compress_older_turns: {state}")
        typer.echo("  newest read of each file is always left uncompressed")
        typer.echo("  override for one run: MEMOR_COMPRESS_OLDER=1")
        return
    set_compress_older_turns(enable)
    typer.echo(f"compress_older_turns: {'on' if enable else 'off'}")
    if enable:
        typer.echo("Restart the proxy to pick it up: memor service restart")


@app.command("dashboard")
def dashboard(port: int = typer.Option(8420, help="Port to serve on"),
              no_open: bool = typer.Option(False, help="Don't open browser"),
              db: str = typer.Option(str(Path.home() / ".memor" / "memor.db"))):
    """Launch the web dashboard."""
    import uvicorn
    from memor.dashboard.server import create_app
    db_resolved = _db_path(db)
    if not Path(db_resolved).exists():
        typer.echo(f"Database not found at {db_resolved}")
        typer.echo("Run 'memor daemon' first to create and populate the database.")
        raise typer.Exit(1)
    app_instance = create_app(db_resolved)
    if not no_open:
        import webbrowser
        import threading
        threading.Timer(1.0, lambda: webbrowser.open(f"http://localhost:{port}")).start()
    typer.echo(f"Memor dashboard: http://localhost:{port}")
    uvicorn.run(app_instance, host="127.0.0.1", port=port, log_level="warning")


@app.command("proxy")
def proxy(port: int = typer.Option(None, help="Port to serve on"),
          db: str = typer.Option(str(Path.home() / ".memor" / "memor.db"))):
    """Launch the HTTP proxy server for Anthropic API with context compression."""
    import uvicorn
    from memor.proxy.server import create_proxy_app, _assert_localhost
    from memor.config import proxy_port as get_proxy_port
    
    # Use config default if not specified
    if port is None:
        port = get_proxy_port()
    
    db_resolved = _db_path(db)
    
    # Verify localhost bind
    _assert_localhost("127.0.0.1")
    
    app_instance = create_proxy_app(db_resolved)
    typer.echo(f"Memor proxy server: http://127.0.0.1:{port}")
    typer.echo(f"Forward Anthropic API requests to: http://127.0.0.1:{port}/v1/messages")
    uvicorn.run(app_instance, host="127.0.0.1", port=port, log_level="warning")


_PROXY_AGENTS = frozenset({
    "claude", "codex", "goose", "kimi", "cursor", "cline", "opencode",
})


@app.command("install-proxy")
def install_proxy(
    agent: str = typer.Option(
        ..., help="Agent: claude, codex, goose, kimi, cursor, cline, or opencode"),
    upstream_url: str = typer.Option(
        None,
        "--upstream-url",
        help="Optional upstream API URL when the agent config has no base_url "
        "(Goose Desktop, Cursor BYOK, Cline, OpenCode).",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help="Cursor only: accept prompts without asking.",
    ),
):
    """Install proxy for an agent and ensure the proxy service is running.

    For Cursor: installs memory hooks + Shell compress hooks + the BYOK proxy.
    """
    from memor.proxy.cline_install import install_cline_proxy
    from memor.proxy.install import (
        install_agent_proxy,
        install_claude_proxy,
        install_codex_proxy,
    )
    from memor.config import proxy_port as get_proxy_port
    from memor import service

    agent = agent.lower()
    if agent not in _PROXY_AGENTS:
        typer.echo(
            f"Unknown agent '{agent}'. Choose: {', '.join(sorted(_PROXY_AGENTS))}",
            err=True,
        )
        raise typer.Exit(1)

    port = get_proxy_port()

    try:
        if agent == "cursor":
            from memor.proxy.cursor_install import install_cursor_stack

            def _confirm(msg: str) -> bool:
                return typer.confirm(msg, default=True)

            result = install_cursor_stack(
                byok_port=port,
                upstream_url=upstream_url,
                yes=yes,
                confirm=None if yes else _confirm,
            )
            for line in result.lines:
                typer.echo(line)
            if result.aborted:
                raise typer.Exit(1)

            from memor.proxy.health import wait_for_proxy_health
            from memor.proxy.install import failover_proxy_agents

            typer.echo("\nChecking BYOK proxy health...")
            ok, detail = wait_for_proxy_health(port)
            if not ok:
                typer.echo(f"\nProxy failed health check: {detail}", err=True)
                for line in failover_proxy_agents(detail):
                    typer.echo(f"  {line}", err=True)
                raise typer.Exit(1)
            typer.echo(f"BYOK proxy ready at http://127.0.0.1:{port}")
            return

        if agent == "claude":
            install_claude_proxy(port)
            typer.echo(f"\nInstalled Claude Code proxy:")
            typer.echo(f"  Updated ~/.claude/settings.json")
            typer.echo(f"  Set ANTHROPIC_BASE_URL=http://127.0.0.1:{port}")
        elif agent == "codex":
            install_codex_proxy(port)
            typer.echo(f"\nInstalled Codex proxy:")
            typer.echo(f"  Updated ~/.codex/config.toml")
            typer.echo(f"  Set openai_base_url=http://127.0.0.1:{port}/v1")
            typer.echo()
            typer.echo("  Note: Codex proxy support is experimental. Memor compresses the")
            typer.echo("  Chat Completions API (/v1/chat/completions). Codex versions that use")
            typer.echo("  the Responses API (/v1/responses) will bypass the proxy and report")
            typer.echo("  no savings. Memory via hooks is unaffected.")
        elif agent == "goose":
            install_agent_proxy("goose", port, upstream_url=upstream_url)
            typer.echo(f"\nInstalled Goose proxy:")
            typer.echo(f"  Updated ~/.config/goose/ provider config")
            typer.echo(f"  Set base_url=http://127.0.0.1:{port}/v1/...")
            typer.echo(f"  Stamped x-agent: goose header")
        elif agent == "kimi":
            install_agent_proxy("kimi", port)
            typer.echo(f"\nInstalled Kimi proxy:")
            typer.echo(f"  Updated {kimi_config_path()} provider")
            typer.echo(f"  Set base_url=http://127.0.0.1:{port}/v1/...")
            typer.echo(f"  Stamped x-agent: kimi header")
        elif agent == "cline":
            notes = install_cline_proxy(port, upstream_url=upstream_url)
            typer.echo(f"\nInstalled Cline proxy:")
            for line in notes:
                typer.echo(f"  {line}")
        elif agent == "opencode":
            install_agent_proxy("opencode", port, upstream_url=upstream_url)
            typer.echo(f"\nInstalled OpenCode proxy:")
            typer.echo(f"  Updated ~/.config/opencode/opencode.json provider baseURL")
            typer.echo(f"  Stamped x-agent: opencode header")
            typer.echo(f"  Ledger uses path prefix /opencode/v1 when headers absent")

        typer.echo(f"  Backup saved to ~/.memor/proxy-backup-{agent}.*")
        typer.echo()

        typer.echo("Ensuring proxy service is running...")
        service.install(with_dashboard=True, with_proxy=True)
        from memor.proxy.health import wait_for_proxy_health
        from memor.proxy.install import failover_proxy_agents
        ok, detail = wait_for_proxy_health(port)
        if not ok:
            typer.echo(f"\nProxy failed health check: {detail}", err=True)
            for line in failover_proxy_agents(detail):
                typer.echo(f"  {line}", err=True)
            typer.echo(
                "\nRestored direct API endpoints so the agent is not stuck on "
                f"http://127.0.0.1:{port}. Re-run after fixing the proxy.",
                err=True,
            )
            raise typer.Exit(1)
        typer.echo()
        typer.echo(f"Proxy ready at http://127.0.0.1:{port}")
        typer.echo(f"All {agent} API calls will now flow through memor for context compression.")

    except typer.Exit:
        raise
    except Exception as e:
        typer.echo(f"Failed to install proxy: {e}", err=True)
        raise typer.Exit(1)


@app.command("uninstall-proxy")
def uninstall_proxy(
    agent: str = typer.Option(
        ..., help="Agent: claude, codex, goose, kimi, cursor, cline, or opencode"),
):
    """Uninstall proxy for an agent (restores original config)."""
    from memor.proxy.install import uninstall_agent_proxy
    
    agent = agent.lower()
    if agent not in _PROXY_AGENTS:
        typer.echo(
            f"Unknown agent '{agent}'. Choose: {', '.join(sorted(_PROXY_AGENTS))}",
            err=True,
        )
        raise typer.Exit(1)
    
    try:
        uninstall_agent_proxy(agent)
        typer.echo(f"\nUninstalled {agent} proxy:")
        typer.echo(f"  Restored original config from backup")
        typer.echo(f"  Cleared proxy_agent flag")
        if agent == "cursor":
            typer.echo("  Cleared any legacy Cursor wire settings / service unit")
            typer.echo("  Shell hooks: memor uninstall-cursor-compress-hooks")
        typer.echo()
        typer.echo(f"The {agent} agent will now use its default API endpoints.")

    except Exception as e:
        typer.echo(f"Failed to uninstall proxy: {e}", err=True)
        raise typer.Exit(1)

#: Regex constructs Python's `re` accepts and JavaScript's `RegExp` does not.
#: An installed matcher containing one of these is not a narrow matcher, it is
#: a dead one: the engine that compiles it is JavaScript's, the compile throws,
#: and the hook never fires on any tool at all.
_JS_INCOMPATIBLE = (
    ("(?i)", "inline flags"),
    ("(?m)", "inline flags"),
    ("(?s)", "inline flags"),
    ("(?x)", "inline flags"),
    ("(?P<", "named groups in Python syntax"),
    (r"\A", r"\A anchor"),
    (r"\Z", r"\Z anchor"),
)


def check_posttool_wiring(settings_path: Path) -> list[str]:
    """Problems with the installed compression hook, as user-facing lines.

    This exists because the failure it looks for is invisible from every other
    angle. The daemon was running, the proxy was running, the settings file
    named the hook, and the hook binary worked perfectly when invoked by hand.
    The only symptom was an absence: no hook savings for thirteen days, which
    the dashboard could only report as "a stopped service looks the same as a
    quiet week".

    So the check is on the wiring rather than on the parts: is the hook
    registered, does its command still exist, and would its matcher actually
    select the tools it claims to. Empty list means nothing to report.
    """
    from memor.posttool_compress import COMPRESSIBLE_TOOLS, LOSSLESS_TOOL_NAMES

    if not settings_path.exists():
        return []
    try:
        data = json.loads(settings_path.read_text())
    except (json.JSONDecodeError, OSError):
        return [f"{settings_path} is not readable as JSON; the hook cannot load."]

    groups = data.get("hooks", {}).get("PostToolUse") or []
    ours = [
        g for g in groups
        if any(POSTTOOL_HOOK_MARKER in h.get("command", "")
               for h in g.get("hooks", []))
    ]
    if not ours:
        # Not installed is a choice, not a fault. The dashboard's onboarding
        # banner covers it and repeating it here would be nagging.
        return []

    problems: list[str] = []
    group = ours[0]
    matcher = group.get("matcher", "")

    for token, what in _JS_INCOMPATIBLE:
        if token in matcher:
            problems.append(
                f"the compression hook's matcher uses {what} ({token!r}), which "
                "Claude Code's regex engine rejects, so the hook never runs on "
                "any tool. Fix: memor install-compress-hook")
            break
    else:
        # Grep and MCP joined after the first JavaScript-safe matcher shipped,
        # so a matcher can compile, cover Bash, and still predate them.
        missed = sorted(
            t for t in COMPRESSIBLE_TOOLS | LOSSLESS_TOOL_NAMES
            if not (re.fullmatch(matcher, t) or re.fullmatch(matcher, t.capitalize()))
        )
        if not re.fullmatch(matcher, "mcp__server__tool"):
            missed.append("MCP tools")
        if missed:
            problems.append(
                "the compression hook's matcher excludes "
                f"{', '.join(missed)}, which it is configured to compress. "
                "Fix: memor install-compress-hook")

    for h in group.get("hooks", []):
        cmd = h.get("command", "")
        if POSTTOOL_HOOK_MARKER in cmd and not Path(cmd).exists():
            problems.append(
                f"the compression hook points at {cmd}, which no longer "
                "exists. Fix: memor install-compress-hook")
    return problems


def check_registrations(home: Path | None = None) -> list[str]:
    """Registrations written where the agent never looks, as user-facing lines.

    Earlier versions put the Codex hook and Claude's MCP server in files those
    agents do not read. Both looked installed and neither ever ran.
    """
    home = home or Path.home()
    problems: list[str] = []
    if _has_memor_hook(codex_legacy_hooks_path(home)):
        problems.append(
            "the Codex hook is in ~/.codex/hooks/hooks.json, which Codex does "
            "not read, so it never runs. Fix: memor install-hook --agent codex")
    try:
        settings = json.loads((home / ".claude" / "settings.json").read_text())
        misplaced = "memor_retrieve" in (settings.get("mcpServers") or {})
    except (OSError, ValueError, AttributeError, TypeError):
        misplaced = False
    if misplaced:
        problems.append(
            "memor's MCP server is in ~/.claude/settings.json, which Claude "
            "Code does not read MCP servers from. "
            "Fix: memor install-mcp --agent claude")
    return problems


@app.command("doctor")
def doctor(
    db: str = typer.Option(str(Path.home() / ".memor" / "memor.db")),
):
    """Report whether each wired agent is still reading memory.

    Every other command answers "how well is memor working". This one answers
    "is it still running", which fails silently: a dead integration and an
    unused one look identical from the outside.
    """
    from memor.liveness import MIN_SAMPLE, UNATTRIBUTED, agent_liveness
    from memor.store.sqlite_store import SqliteStore, read_dim

    db_path = _db_path(db) if db else str(Path.home() / ".memor" / "memor.db")
    if not Path(db_path).exists():
        typer.echo("memor: no memory store yet.")
        return

    # Reported before the read table, and regardless of what it says: a broken
    # write path is invisible in read statistics, which is how it survived.
    wiring = check_posttool_wiring(Path.home() / ".claude" / "settings.json")
    wiring += check_registrations()
    for problem in wiring:
        typer.echo(f"!! {problem}")
    if wiring:
        typer.echo("")

    store = SqliteStore(db_path, dim=read_dim(db_path, 384))
    agents = agent_liveness(store)
    if not agents:
        typer.echo("No agent has ever read from this store.")
        typer.echo("Wire one with `memor install-hook` or `memor install-mcp`.")
        return

    marks = {"live": "ok", "quiet": "--", "stale": "!!", "never": "??"}
    typer.echo(f"{'':3s}{'agent':10s}{'status':8s}{'last read':12s}"
               f"{'current':9s}{'hit rate':9s}")
    for entry in agents:
        days = entry.days_since_recall
        when = "never" if days is None else f"{days:.0f}d ago"
        rate = "n/a" if entry.hit_rate is None else f"{entry.hit_rate:.0%}"
        typer.echo(
            f"{marks.get(entry.status, '??'):3s}{entry.agent:10s}"
            f"{entry.status:8s}{when:12s}{entry.recent_recalls:<9d}{rate:9s}"
        )
        for note in entry.notes:
            typer.echo(f"     - {note}")

    # "unknown" is a bucket of unattributed recalls, not a tool, so it is never
    # named as something to go and fix.
    stale = [
        a.agent for a in agents
        if a.status == "stale" and a.agent != UNATTRIBUTED
    ]
    if stale:
        typer.echo("")
        typer.echo(f"Stopped reading: {', '.join(stale)}.")
        typer.echo("Re-run the installer for those agents to check the wiring.")
    typer.echo("")
    typer.echo(
        f"Hit rates cover recalls since the last behaviour change, and are "
        f"withheld below {MIN_SAMPLE} of them: a total that spans a fix "
        "reports the old bug as though it were current."
    )


@app.command("version")
def version():
    """Print the memor version."""
    from memor import __version__
    typer.echo(f"memor {__version__}")


@service_app.command("install")
def service_install(
    no_dashboard: bool = typer.Option(
        False, "--no-dashboard", help="Install only the daemon, not the dashboard."),
):
    """Install and start the daemon + dashboard as background services (survives reboots)."""
    from memor.service import install
    try:
        typer.echo(install(with_dashboard=not no_dashboard))
    except FileNotFoundError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1)
    except Exception as e:
        typer.echo(f"Failed to install service: {e}", err=True)
        raise typer.Exit(1)


@service_app.command("restart")
def service_restart():
    """Restart both services (use after `pipx upgrade` to run the new version)."""
    from memor.service import restart
    try:
        typer.echo(restart())
    except FileNotFoundError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1)
    except Exception as e:
        typer.echo(f"Failed to restart service: {e}", err=True)
        raise typer.Exit(1)


@service_app.command("uninstall")
def service_uninstall():
    """Stop and remove the background services (daemon + dashboard)."""
    from memor.service import uninstall
    typer.echo(uninstall())


@service_app.command("stop")
def service_stop():
    """Stop the background service (will restart on next login)."""
    from memor.service import stop
    typer.echo(stop())


@service_app.command("status")
def service_status():
    """Show whether the daemon service is running."""
    from memor.service import status
    typer.echo(status())
    for line in proxy_staleness_lines():
        typer.echo(line)


def proxy_staleness_lines() -> list[str]:
    """Warn when the running proxy is older than the code it loads.

    memor is commonly installed editable, so the sources on disk can move far
    ahead of a long-running proxy process. Nothing about that is visible: the
    installed version reports the new number while the socket serves the old
    behaviour, and a feature appears broken for a reason no log explains.
    Comparing the process start time against the mtime of the loaded package
    turns that into one line of advice.
    """
    import json
    import urllib.error
    import urllib.request

    from memor.config import proxy_port

    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{proxy_port()}/health", timeout=1.0
        ) as response:
            health = json.loads(response.read())
    except (urllib.error.URLError, OSError, ValueError, TimeoutError):
        return []  # not running, or too old to answer; neither is an error here

    started = health.get("started_at")
    if not isinstance(started, (int, float)):
        return [
            "  proxy: running a build that predates restart detection —",
            "         run `memor service restart` to pick up the current code",
        ]

    import memor

    package = Path(memor.__file__).parent
    newest = max(
        (f.stat().st_mtime for f in package.rglob("*.py")), default=0.0
    )
    if newest <= started:
        return []
    return [
        "  proxy: serving code older than what is installed "
        f"(started {_ago(started)}, sources changed {_ago(newest)})",
        "         run `memor service restart` to load the current build",
    ]


def _ago(when: float) -> str:
    import time as _time

    seconds = max(0, int(_time.time() - when))
    if seconds < 90:
        return f"{seconds}s ago"
    if seconds < 5400:
        return f"{seconds // 60}m ago"
    if seconds < 172800:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"


if __name__ == "__main__":
    app()
