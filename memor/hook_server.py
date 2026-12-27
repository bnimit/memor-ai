from __future__ import annotations
import asyncio
import json
import os
import signal
import sys
import time
from pathlib import Path

SOCK_PATH = Path.home() / ".memor" / "hook.sock"
PID_PATH = Path.home() / ".memor" / "hook.pid"
DEFAULT_DB = str(Path.home() / ".memor" / "memor.db")
IDLE_TIMEOUT_S = 600


def detect_agent(req: dict) -> str:
    # Install stamps MEMOR_HOOK_AGENT into the hook command; hook_cli forwards it
    # as `_memor_agent` so Kimi (Claude-shaped payload) and Goose stay distinct.
    stamped = req.get("_memor_agent")
    if stamped in ("claude", "codex", "copilot", "cursor", "kimi", "goose", "jcode"):
        return stamped
    # Goose uses `event` (not `hook_event_name`) and puts the prompt in `message`.
    if req.get("event") == "UserPromptSubmit" or (
        "event" in req and "message" in req and "hook_event_name" not in req
    ):
        return "goose"
    event = req.get("hook_event_name", "")
    if event == "userPromptSubmitted":
        return "copilot"
    # Cursor fires a `beforeSubmitPrompt` hook and stamps every payload with a
    # `cursor_version` field. It must be matched BEFORE the codex check below,
    # because Cursor also sends `model` (e.g. "composer-2.5-fast") which would
    # otherwise be mistaken for Codex.
    if event == "beforeSubmitPrompt" or "cursor_version" in req:
        return "cursor"
    # A real Codex payload carries `model` and/or a Codex-specific `turn_id`
    # extension; Claude Code sends neither. We match on EITHER so detection still
    # holds if a Codex version drops one field. Do NOT key on `permission_mode`:
    # it is a base field on every Claude Code hook input, so it cannot
    # discriminate between the two.
    if "turn_id" in req or "model" in req:
        return "codex"
    return "claude"


def format_hook_response(agent: str, additional_context: str) -> dict:
    if agent == "copilot":
        return {"additionalContext": additional_context}
    # Goose's advise-tier parser looks for hookSpecificOutput.additionalContext
    # and does not require hookEventName.
    if agent == "goose":
        return {
            "hookSpecificOutput": {
                "additionalContext": additional_context,
            }
        }
    return {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": additional_context,
        }
    }


def serialize_hook_stdout(agent: str, result: dict) -> str:
    """Encode the hook response for the calling agent.

    Kimi appends non-empty stdout as context text. Emitting JSON would inject the
    JSON string literally, so Kimi gets the plain additionalContext instead.
    """
    if agent == "kimi":
        hso = result.get("hookSpecificOutput") or {}
        text = (
            hso.get("additionalContext")
            or result.get("additionalContext")
            or ""
        )
        return text
    return json.dumps(result)

_embedder = None
_last_activity = 0.0
_session_injected: dict[str, set[str]] = {}
_MAX_TRACKED_SESSIONS = 50

from memor.session_context import SessionContextWindow
from memor.trajectory import enrich_from_transcript
from memor.recall_experiment import ARM_CONTROL, ARM_TREATMENT
_session_ctx = SessionContextWindow(max_queries=5, max_sessions=_MAX_TRACKED_SESSIONS)

_UNSET = object()  # sentinel for "auto-discover embedder"


def _get_embedder():
    global _embedder
    if _embedder is not None:
        return _embedder
    from memor.embed.local import LocalEmbedder
    _embedder = LocalEmbedder()
    return _embedder


#: How recently the proxy must have recorded a recall for the hook to trust it.
#: One hour is generous: a proxy that is genuinely in the path records on every
#: prompt, so an hour of silence during active use means it is not serving.
_PROXY_FRESHNESS_S = 3600.0

#: Cached verdict, so the check costs one query per sidecar lifetime rather
#: than one per prompt.
_proxy_serving_cache: tuple[float, bool] | None = None


def _proxy_is_serving_recall(db_path: str = None) -> bool:
    """Has the proxy actually served a recall recently?

    Being configured is not evidence. Claude Code on a subscription ignores
    ANTHROPIC_BASE_URL, so `proxy_agents.claude = true` can be true while the
    proxy never sees a single request. The ledger is the only honest signal:
    the proxy writes a recall_log row for every recall it serves, including
    misses, so a recent row means it is really in the path.

    Fails toward injecting. If this cannot be answered, the hook does the work
    itself -- a duplicated recall costs tokens, a skipped one costs the user
    their memory.
    """
    global _proxy_serving_cache
    import time as _time

    now = _time.time()
    if _proxy_serving_cache is not None:
        checked_at, verdict = _proxy_serving_cache
        if now - checked_at < 60:
            return verdict

    verdict = False
    try:
        import sqlite3
        from pathlib import Path

        path = Path(db_path or DEFAULT_DB)
        if path.exists():
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1.0)
            try:
                row = conn.execute(
                    "SELECT MAX(timestamp) FROM recall_log "
                    "WHERE agent = 'claude' AND conversation_key IS NOT NULL "
                    "AND conversation_key != ''").fetchone()
            finally:
                conn.close()
            last = row[0] if row else None
            verdict = bool(last) and (now - last) < _PROXY_FRESHNESS_S
    except Exception:
        verdict = False

    _proxy_serving_cache = (now, verdict)
    return verdict


def handle_request(req: dict, *, db_path: str = DEFAULT_DB,
                   embedder=_UNSET) -> dict:
    """Process a recall request and return the hook JSON response.
    This is the core logic, used by both the socket server and inline fallback.

    Pass embedder=None to explicitly indicate no embedder is available (returns
    the no_embedder status message). Omit embedder (default) to auto-discover."""
    from memor.recall import DEFAULT_MIN_SIMILARITY, recall, _status_message
    from memor.project import resolve_project

    agent = detect_agent(req)
    cwd = req.get("cwd") or req.get("working_dir") or ""
    if not cwd:
        # Cursor sends `workspace_roots` (a list) instead of `cwd`; fall back to
        # the first root so the recall is scoped to the real project.
        roots = req.get("workspace_roots") or []
        if roots:
            cwd = roots[0]
    # Goose UserPromptSubmit payloads omit working_dir; the hook runs with the
    # session project as process cwd.
    if not cwd and agent == "goose":
        cwd = str(Path.cwd())
    project = resolve_project(cwd) if cwd else "unknown"
    # Goose puts the prompt in `message`; everyone else uses `prompt`.
    query = req.get("prompt") or req.get("message") or ""
    if not isinstance(query, str):
        # Kimi Code sends the prompt as a list of content parts.
        from memor.ingest.kimi import _user_input_text

        query = _user_input_text(query)
    session_id = req.get("session_id", "")

    if embedder is _UNSET:
        embedder = _get_embedder()

    from memor.config import is_proxy_agent

    # Cursor keeps hook inject even when proxied (shared memory across agents).
    #
    # The skip is conditional on the proxy actually serving recall, not merely
    # on it being configured. Claude Code authenticated with a subscription
    # ignores ANTHROPIC_BASE_URL -- that variable is honoured for API-key
    # users -- so the proxy never sees the conversation. The hook then stepped
    # aside for a proxy that was not there, and the user had no memory at all:
    # on this machine both ledgers went silent for four days while Claude Code
    # logged thousands of records a day, and nothing reported it.
    if (is_proxy_agent(agent) and agent not in ("cursor", "copilot")
            and _proxy_is_serving_recall()):
        return format_hook_response(agent, "")

    if embedder is None:
        msg = _status_message("no_embedder", project, 0, 0, 0.0)
        return format_hook_response(agent, f"---\n{msg}")

    from memor.query_complexity import route_query, Tier

    tier = route_query(query)
    if tier == Tier.SKIP:
        msg = "Memor: skipped — trivial prompt"
        if Path(db_path).exists():
            try:
                from memor.store.sqlite_store import SqliteStore
                store = SqliteStore(db_path, dim=embedder.dim)
                store.log_recall(
                    project=project, query_preview=query[:100],
                    hits_count=0, top_score=0.0,
                    tokens_injected=0, latency_ms=0.0,
                    status="skipped_trivial", session_id=session_id,
                    agent=agent)
            except Exception:
                pass
        return format_hook_response(agent, f"---\n{msg}")

    try:
        env_max = int(os.environ.get("MEMOR_MAX_TOKENS", "0"))
    except (ValueError, TypeError):
        env_max = 0
    max_tokens = env_max if env_max > 0 else tier.max_tokens
    try:
        # Fall back to recall()'s own default rather than a literal 0.0. The
        # floor was lowered to -0.05 because these static embeddings score a
        # good match near 0.05, putting a zero floor inside the noise band --
        # but this hardcoded default never followed, so the hook has been
        # applying a stricter gate than every other caller.
        #
        # The effect is silent and total on a young project: recall() found 6
        # hits at 0.789 for a real prompt while the hook reported "no relevant
        # memories yet" for the same query against the same store.
        min_similarity = float(
            os.environ.get("MEMOR_MIN_SIMILARITY", str(DEFAULT_MIN_SIMILARITY))
        )
    except (ValueError, TypeError):
        min_similarity = DEFAULT_MIN_SIMILARITY
    retrieval_query = _session_ctx.enrich(query, session_id) if session_id else query
    # The prompt is a thin query; what the agent just read and just broke is a
    # thicker one. No-op unless MEMOR_TRAJECTORY_QUERY is set, and it swallows
    # its own failures -- a transcript we cannot read means no signal, which is
    # the behaviour that preceded it.
    retrieval_query = enrich_from_transcript(retrieval_query, req.get("transcript_path"))
    already_injected = _session_injected.get(session_id, set()) if session_id else set()
    result = recall(retrieval_query, project, db_path, embedder=embedder, k=tier.k,
                    threshold=0.15, max_tokens=max_tokens, min_similarity=min_similarity,
                    exclude_ids=already_injected or None, session_id=session_id)

    if session_id:
        _session_ctx.record(session_id, query)

    arm = _holdout_arm(result, query=query, session_id=session_id, db_path=db_path)
    if arm == ARM_CONTROL:
        # Withheld: write the arm, inject nothing, and leave every trace a served
        # recall would leave (session dedup, recall_log, pending verdicts)
        # untouched, because these memories never reached the model.
        if _log_holdout(db_path, embedder.dim, arm=arm, result=result, query=query,
                        project=project, session_id=session_id, agent=agent):
            return format_hook_response(agent, "")
        arm = None  # unaccounted, so serve it: a silent withhold is pure loss

    if session_id and result.hit_ids:
        _session_injected.setdefault(session_id, set()).update(result.hit_ids)
        if len(_session_injected) > _MAX_TRACKED_SESSIONS:
            oldest = next(iter(_session_injected))
            del _session_injected[oldest]

    if Path(db_path).exists():
        try:
            from memor.store.sqlite_store import SqliteStore
            store = SqliteStore(db_path, dim=embedder.dim)
            recall_id = store.log_recall(
                project=project, query_preview=query[:100],
                hits_count=result.hits_count, top_score=result.top_score,
                tokens_injected=result.tokens_injected, latency_ms=result.latency_ms,
                status=result.status, session_id=session_id,
                agent=agent)
            if result.hit_ids:
                store.record_recall(result.hit_ids)
                store.record_recall_candidates(recall_id, result.hit_ids)
        except Exception:
            pass
    if arm == ARM_TREATMENT:
        _log_holdout(db_path, embedder.dim, arm=arm, result=result, query=query,
                     project=project, session_id=session_id, agent=agent)

    additional_context = result.formatted_context or f"---\n{result.status_message}"
    return format_hook_response(agent, additional_context)


def _holdout_arm(result, *, query: str, session_id: str, db_path: str) -> str | None:
    """This prompt's arm in the recall holdout, or None when it is not in it.

    Only a recall that found something is eligible, and only when there is a
    store to record the arm in: a withheld recall nobody wrote down costs the
    user their memory and teaches nothing.
    """
    from memor import recall_experiment

    if not result.hits_count or not recall_experiment.is_enabled():
        return None
    if not Path(db_path).exists():
        return None
    return recall_experiment.assign_arm(
        recall_experiment.experiment_key(session_id, "", query))


def _log_holdout(db_path: str, dim: int, *, arm: str, result, query: str,
                 project: str, session_id: str, agent: str) -> bool:
    try:
        from memor.store.sqlite_store import SqliteStore

        store = SqliteStore(db_path, dim=dim)
        return store.log_recall_experiment(
            arm=arm, project=project, query_preview=query[:100],
            hits_count=result.hits_count, tokens_offered=result.tokens_injected,
            session_id=session_id, agent=agent)
    except Exception:
        return False


async def _handle_client(reader: asyncio.StreamReader,
                         writer: asyncio.StreamWriter) -> None:
    global _last_activity
    _last_activity = time.time()
    try:
        data = await asyncio.wait_for(reader.read(1_000_000), timeout=10)
        req = json.loads(data.decode())
        # Off the event loop. handle_request is fully blocking -- SQLite
        # scans, vector distance, token counting -- so awaiting it directly
        # served one recall at a time and queued every other prompt behind it.
        # Measured through the real socket before this change: 1 concurrent
        # prompt 87 ms, 16 concurrent 1,395 ms, rising linearly. That is the
        # shape of the 3.1 s p90 in the recall ledger: head-of-line blocking,
        # not slow retrieval.
        loop = asyncio.get_running_loop()
        resp = await loop.run_in_executor(_executor(), handle_request, req)
        writer.write(json.dumps(resp).encode())
        await writer.drain()
    except Exception as e:
        err = json.dumps({"error": str(e)})
        writer.write(err.encode())
        await writer.drain()
    finally:
        writer.close()
        await writer.wait_closed()


async def _idle_watchdog():
    global _last_activity
    while True:
        await asyncio.sleep(60)
        if time.time() - _last_activity > IDLE_TIMEOUT_S:
            _cleanup()
            os._exit(0)


#: Workers serving recalls concurrently.
#:
#: Deliberately small. Most of a recall runs under the GIL, and CPU-bound
#: Python threads in one interpreter starve each other badly: a saturating
#: in-process thread took a 13 ms vector scan to 23 s, while the same load in
#: separate processes left it at 20 ms. So more workers would not multiply
#: throughput, and past a handful they would recreate the problem being fixed.
#: Four is enough to absorb the bursts that cause head-of-line blocking --
#: parallel subagents submitting prompts together -- without oversubscribing.
_MAX_WORKERS = 4

_EXECUTOR = None


def _executor():
    """The recall worker pool, created on first use."""
    global _EXECUTOR
    if _EXECUTOR is None:
        from concurrent.futures import ThreadPoolExecutor

        _EXECUTOR = ThreadPoolExecutor(
            max_workers=_MAX_WORKERS, thread_name_prefix="memor-recall")
    return _EXECUTOR


def _cleanup():
    if SOCK_PATH.exists():
        SOCK_PATH.unlink()
    if PID_PATH.exists():
        PID_PATH.unlink()


async def serve(sock_path: str = str(SOCK_PATH)) -> None:
    global _last_activity
    _last_activity = time.time()
    p = Path(sock_path)
    if p.exists():
        p.unlink()
    p.parent.mkdir(parents=True, exist_ok=True)

    _get_embedder()

    server = await asyncio.start_unix_server(_handle_client, path=sock_path)
    PID_PATH.write_text(str(os.getpid()))
    asyncio.create_task(_idle_watchdog())

    async with server:
        await server.serve_forever()


def main():
    signal.signal(signal.SIGTERM, lambda *_: (_cleanup(), sys.exit(0)))
    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        _cleanup()


if __name__ == "__main__":
    main()
