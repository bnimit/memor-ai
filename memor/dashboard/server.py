from __future__ import annotations
import os
import threading
import time as _time
from pathlib import Path
from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from memor.liveness import liveness_summary
from memor.store.sqlite_store import SqliteStore

STATIC_DIR = Path(__file__).parent / "static"

#: How long a parse of the transcript corpus stays good enough to reuse.
EPISODE_TTL = 300.0


#: How long a compression path may record nothing before it can be called
#: stopped. Two days is past a weekend of light use and well inside the
#: fortnight one machine spent with its services down and nothing saying so.
PATH_IDLE_WARN_DAYS = 2


def create_app(db_path: str | None = None) -> FastAPI:
    if db_path is None:
        db_path = str(Path.home() / ".memor" / "memor.db")

    app = FastAPI(title="Memor Dashboard")
    _db_path = db_path
    _first_store: SqliteStore | None = None
    _store_lock = threading.Lock()
    _per_thread = threading.local()

    def _store() -> SqliteStore:
        """This thread's own connection to the store.

        Endpoints run on worker threads and the page calls a dozen at once. On
        one shared connection a second open tab made some of them fail and
        others answer 200 with the wrong rows. The first caller opens the store
        and migrates it while the rest wait; every thread then reads through a
        connection of its own, closed when the thread ends.
        """
        nonlocal _first_store
        store = getattr(_per_thread, "store", None)
        if store is None:
            with _store_lock:
                if _first_store is None:
                    _first_store = SqliteStore(_db_path, dim=_get_dim(_db_path))
            store = _per_thread.store = _first_store.another_connection()
        return store

    # Three endpoints need the same parse of ~2,300 transcripts, and the page
    # loads them at once. Each held its own cache, so a cold dashboard paid for
    # the scan three times over, concurrently, and the threads contended: a
    # 1.5s parse became 8-10s per endpoint. One cache behind one lock means the
    # first caller parses and the rest wait on that same result.
    _episodes_lock = threading.Lock()
    _episodes_cache: list = []  # [(stamp, episodes)]

    def _episodes():
        """Parsed episodes, shared across endpoints and refreshed on a TTL."""
        with _episodes_lock:
            if _episodes_cache and _time.time() - _episodes_cache[0][0] < EPISODE_TTL:
                return _episodes_cache[0][1]
            from memor.episodes import scan_episodes

            episodes = scan_episodes()
            _episodes_cache.clear()
            _episodes_cache.append((_time.time(), episodes))
            return episodes

    #: The page carries its own JS, so a cached copy keeps rendering old markup
    #: against a correctly-updated API. That is indistinguishable from a backend
    #: bug: the fix ships, the endpoint returns the new figure, and the user
    #: still sees the old one. It happened -- the lifetime savings total was
    #: correct on the wire and stale on screen.
    #:
    #: The page already polls /api/version to reload itself, but that only fires
    #: after the first successful load of the *new* page, and a served-from-cache
    #: response never gets there. no-store rather than no-cache: this is a
    #: 110KB localhost document, revalidation buys nothing and a stale render
    #: costs a debugging session.
    _NO_STORE = {
        "Cache-Control": "no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
    }

    # The page's typeface ships with the package. It used to come from Google
    # Fonts, which told a third party every time a local-only dashboard opened.
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index():
        html_path = STATIC_DIR / "index.html"
        if html_path.exists():
            return HTMLResponse(html_path.read_text(), headers=_NO_STORE)
        return HTMLResponse(
            "<h1>Memor Dashboard</h1><p>index.html not found</p>",
            headers=_NO_STORE,
        )

    @app.get("/api/summary")
    def summary():
        from memor.types import GLOBAL_PROJECT
        store = _store()
        recall_stats = store.get_recall_stats()
        ingestion = {}
        for row in store.db.execute(
            "SELECT kind, COUNT(*) as c, SUM(token_count) as tokens "
            "FROM artifacts WHERE active=1 GROUP BY kind"
        ).fetchall():
            ingestion[row["kind"]] = {"count": row["c"], "tokens": row["tokens"] or 0}
        project_count = store.db.execute(
            "SELECT COUNT(DISTINCT project) as c FROM artifacts"
        ).fetchone()["c"]
        global_count = store.db.execute(
            "SELECT COUNT(*) as c FROM artifacts WHERE active=1 AND project=? AND kind='memory'",
            (GLOBAL_PROJECT,)
        ).fetchone()["c"]
        recall_stats["ingestion"] = ingestion
        recall_stats["project_count"] = project_count
        recall_stats["global_memories"] = global_count
        return recall_stats

    @app.get("/api/helped")
    def helped_summary():
        """What the front page leads with: memories put to use, and which."""
        from memor.dashboard.helped import helped

        return helped(_store())

    @app.get("/api/memories")
    def memories(limit: int = Query(50, ge=1, le=500)):
        """The newest memories, each as one readable line."""
        from memor.dashboard.helped import recent_memories

        return recent_memories(_store(), limit=limit)

    @app.get("/api/projects")
    def projects():
        store = _store()
        recall_stats = store.get_project_stats()
        recall_projects = {r["project"] for r in recall_stats} if recall_stats else set()

        artifact_rows = store.db.execute("""
            SELECT project,
                   COUNT(*) as artifacts,
                   SUM(CASE WHEN kind='session_chunk' THEN 1 ELSE 0 END) as chunks,
                   SUM(CASE WHEN kind='memory' THEN 1 ELSE 0 END) as memories,
                   SUM(token_count) as total_tokens,
                   MAX(created_at) as last_activity
            FROM artifacts WHERE active=1
            GROUP BY project
            ORDER BY artifacts DESC
        """).fetchall()

        active_rows = [
            r for r in artifact_rows
            if (r["memories"] or 0) > 0 or r["project"] in recall_projects
        ]

        if not recall_stats:
            return [dict(r) for r in active_rows]

        result = list(recall_stats)
        for r in active_rows:
            if r["project"] not in recall_projects:
                result.append(dict(r))
        return result

    @app.get("/api/recalls")
    def recalls(limit: int = Query(50, ge=1, le=500),
                project: str | None = Query(None),
                agent: str | None = Query(None)):
        store = _store()
        return store.get_recent_recalls(limit=limit, project=project, agent=agent)

    @app.get("/api/cross-tool")
    def cross_tool():
        """Does a memory written in one tool help in another?

        The product's reason for existing, and until the feedback loop reached
        every agent there was no way to answer it: cross-tool recalls were
        served and then never graded, so this panel would have shown a single
        grey bar. It is reported separately from same-tool rather than blended,
        because blending hides the only comparison that matters.
        """
        from memor.crosstool import cross_tool_stats

        return cross_tool_stats(_store())

    @app.get("/api/quality")
    def quality():
        store = _store()
        # Ordered by evidence before score. Most memories sit at the neutral
        # prior because nothing has judged them yet, so ranking on score alone
        # returns an arbitrary slice of the undecided and buries the handful
        # that actually earned a verdict.
        rows = store.db.execute("""
            SELECT q.artifact_id, q.recall_count, q.use_count,
                   COALESCE(q.negative_count, 0) as negative_count,
                   q.quality_score,
                   (SELECT COUNT(*) FROM recall_outcomes o
                     WHERE o.artifact_id = q.artifact_id
                       AND o.outcome != 'pending') as judged,
                   a.project, a.kind, json_extract(a.meta, '$.mem_type') as mem_type,
                   substr(a.text, 1, 100) as preview
            FROM memory_quality q
            JOIN artifacts a ON a.id = q.artifact_id
            WHERE a.active = 1
            ORDER BY judged DESC, q.quality_score DESC
            LIMIT 50
        """).fetchall()
        return [dict(r) for r in rows]

    @app.get("/api/efficiency")
    def efficiency():
        store = _store()
        return store.get_efficiency_stats()

    @app.get("/api/savings")
    def savings():
        store = _store()
        rows = store.db.execute("""
            SELECT project,
                   SUM(tokens_injected) as recalled_tokens,
                   AVG(CASE WHEN hits_count > 0 THEN top_score END) as avg_relevance
            FROM recall_log
            WHERE status IN ('ok', 'extractive_only')
            GROUP BY project
        """).fetchall()
        result = []
        for r in rows:
            project = r["project"]
            full_ctx = store.db.execute(
                "SELECT SUM(token_count) as total FROM artifacts WHERE project=? AND active=1",
                (project,)).fetchone()["total"] or 0
            recalled = r["recalled_tokens"] or 0
            result.append({
                "project": project,
                "recalled_tokens": recalled,
                "full_context_tokens": full_ctx,
                "reduction_pct": round((1 - recalled / full_ctx) * 100, 1) if full_ctx > 0 else 0,
                "avg_relevance": round(r["avg_relevance"] or 0, 3),
            })
        return result

    @app.get("/api/savings-periods")
    def savings_periods(days: int = Query(365, ge=1, le=3650)):
        """Token savings by day, week and month, hook path apart from proxy.

        The existing savings endpoints cap at 90 days and blend both paths, so
        a monthly view was not reachable and the single percentage they report
        moves with traffic mix rather than with performance.
        """
        store = _store()
        periods = store.get_savings_by_period(days=days)

        def totals(key: str) -> dict:
            hook_b = sum(b["hook"]["tokens_before"] for b in periods[key])
            hook_a = sum(b["hook"]["tokens_after"] for b in periods[key])
            prox_b = sum(b["proxy"]["tokens_before"] for b in periods[key])
            prox_a = sum(b["proxy"]["tokens_after"] for b in periods[key])
            return {
                "hook": {
                    "tokens_before": hook_b, "tokens_after": hook_a,
                    "tokens_saved": max(0, hook_b - hook_a),
                    "pct_saved": round((hook_b - hook_a) / hook_b * 100, 1) if hook_b else 0.0,
                },
                "proxy": {
                    "tokens_before": prox_b, "tokens_after": prox_a,
                    "tokens_saved": max(0, prox_b - prox_a),
                    "pct_saved": round((prox_b - prox_a) / prox_b * 100, 1) if prox_b else 0.0,
                },
            }

        return {
            "days": days,
            "daily": periods["daily"],
            "weekly": periods["weekly"],
            "monthly": periods["monthly"],
            "totals": totals("daily"),
            "note": (
                "Hook and proxy savings are reported separately on purpose. A "
                "hook rewrite happens before the payload enters the transcript, "
                "so it carries no cache risk and saves 80-95% of a small "
                "payload. A proxy rewrite edits conversation history, most of "
                "which must not be touched, so it saves under 1% of a very "
                "large one. Blended, a change in traffic mix reads as a change "
                "in performance."
            ),
        }

    @app.get("/api/savings-value")
    def savings_value(days: int = Query(365, ge=1, le=3650)):
        """Savings priced per model, lifetime and by day, week and month.

        Each row is priced at its own model's list input rate (memor.pricing).
        Rows whose model is unknown, or was never recorded, are returned as
        ``tokens_unpriced`` for the page to price at the user's flat rate, so
        the server never guesses a price and the page never guesses a model.
        ``usd_floor`` prices the same tokens as cache reads: the least they
        could be worth if every resend was served from the prompt cache.
        """
        import time as _time

        from memor.pricing import Pricer

        store = _store()
        price = Pricer()

        def priced(rows: list[dict]) -> dict:
            out = {"tokens_saved": 0, "tokens_unpriced": 0,
                   "usd_priced": 0.0, "usd_floor_priced": 0.0}
            for r in rows:
                tokens = r["tokens_saved"]
                out["tokens_saved"] += tokens
                p = price(r["model"])
                if p is None:
                    out["tokens_unpriced"] += tokens
                else:
                    out["usd_priced"] += tokens * p.input_per_m / 1e6
                    out["usd_floor_priced"] += tokens * p.cache_read_per_m / 1e6
            out["usd_priced"] = round(out["usd_priced"], 4)
            out["usd_floor_priced"] = round(out["usd_floor_priced"], 4)
            return out

        lifetime_rows = store.get_savings_by_model()
        models = []
        for r in sorted(lifetime_rows, key=lambda r: -r["tokens_saved"]):
            if r["tokens_saved"] <= 0:
                continue
            p = price(r["model"])
            models.append({
                "model": r["model"],
                "tokens_saved": r["tokens_saved"],
                "requests": r["requests"],
                "price": p.as_dict() if p else None,
                "usd": round(r["tokens_saved"] * p.input_per_m / 1e6, 4) if p else None,
                "usd_floor": (round(r["tokens_saved"] * p.cache_read_per_m / 1e6, 4)
                              if p else None),
            })

        since = _time.time() - days * 86400
        periods = {}
        for name, fmt in (("daily", "%Y-%m-%d"), ("weekly", "%Y-W%W"),
                          ("monthly", "%Y-%m")):
            grouped: dict[str, list[dict]] = {}
            for r in store.get_savings_by_model(bucket=fmt, since=since):
                if r["bucket"] is not None:
                    grouped.setdefault(r["bucket"], []).append(r)
            periods[name] = [
                {"bucket": b, **priced(grouped[b])} for b in sorted(grouped)
            ]

        return {
            "days": days,
            "lifetime": priced(lifetime_rows),
            "models": models,
            "daily": periods["daily"],
            "weekly": periods["weekly"],
            "monthly": periods["monthly"],
            "note": (
                "Priced at each model's first-party list input rate, because "
                "memor keeps tokens out of prompts; output is not counted. "
                "Models memor has no price for use your flat rate. Estimates, not an "
                "invoice: cloud resellers price differently, and most resends "
                "of a saved token are cache reads, worth the lower floor. Set "
                "model_prices in ~/.memor/config.json to correct a rate."
            ),
        }

    @app.get("/api/session-efficiency")
    def session_efficiency():
        store = _store()
        return store.get_session_efficiency()

    @app.get("/api/recall-trend")
    def recall_trend(
        days: int = Query(30, ge=7, le=90),
        agent: str | None = Query(None),
    ):
        store = _store()
        return store.get_recall_trend(days=days, agent=agent)

    @app.get("/api/recall-worth")
    def recall_worth():
        """Episode-level accounting: does recall reduce work, or just add tokens?

        Parses transcripts on demand, so results are cached briefly to keep the
        dashboard responsive.
        """
        import time as _time

        cached = getattr(app.state, "_recall_worth", None)
        if cached and _time.time() - cached[0] < 300:
            return cached[1]
        try:
            from memor.episodes import summarize

            summary = summarize(_episodes())
        except Exception as exc:  # never take the dashboard down for a metric
            summary = {
                "overall": {"verdict": "insufficient_data", "episodes": 0, "usable": 0},
                "by_project": {},
                "strata": [],
                "error": str(exc)[:200],
            }
        app.state._recall_worth = (_time.time(), summary)
        return summary

    @app.get("/api/recall-baseline")
    def recall_baseline():
        """Recall read across the stamped boundary — the alternative to a wipe.

        Cached like recall-worth: it parses transcripts, which is too slow to
        do on every dashboard poll.
        """
        import time as _time

        cached = getattr(app.state, "_recall_baseline", None)
        if cached and _time.time() - cached[0] < 300:
            return cached[1]
        try:
            from memor.recall_baseline import VERDICT_TEXT, compare, get_baseline

            boundary = get_baseline()
            if not boundary:
                payload = {"stamped": False}
            else:
                payload = compare(_store(), _episodes(), boundary)
                payload["stamped"] = True
                payload["verdict_text"] = VERDICT_TEXT.get(payload["verdict"], "")
        except Exception as exc:  # never take the dashboard down for a metric
            payload = {"stamped": False, "error": str(exc)[:200]}
        app.state._recall_baseline = (_time.time(), payload)
        return payload

    @app.get("/api/compression")
    def compression():
        """Compression state, realized savings, and whether the bill moved.

        Deliberately leads with whether the experiment is actually live: a stale
        install or a missed service restart otherwise costs a week of silence
        before anyone notices nothing was being measured.
        """
        import time as _time

        from memor.compression_worth import (
            liveness,
            load_savings_rows,
            summarize_savings,
        )
        from memor.config import is_compress_older_turns, load_config

        cfg = load_config()
        started = cfg.get("compress_started_at")
        enabled = is_compress_older_turns()
        summary = summarize_savings(load_savings_rows(_db_path, days=30))
        since_summary = (
            summarize_savings(load_savings_rows(_db_path, since=float(started)))
            if started
            else None
        )

        by_type = summary.by_type
        payload = {
            "enabled": enabled,
            "started_at": started,
            "liveness": liveness(enabled, started, since_summary),
            "realized": {
                "requests": summary.requests,
                "passthrough_pct": round(summary.passthrough_pct, 1),
                "tokens_before": summary.tokens_before,
                "tokens_after": summary.tokens_after,
                "saved": summary.saved,
                "saved_pct": round(summary.realized_pct, 1),
                "scored": summary.scored,
                "by_type": by_type,
                # Proof the code path is firing at all, not just the log crusher.
                "code_payloads": sum(v for k, v in by_type.items() if k.startswith("code")),
            },
            # The blended rate is dominated by history the compressor refuses
            # to touch, so it reads as compressor failure when it is actually
            # coverage. Both are published, separately, rather than one.
            "compressible": {
                "tokens_before": summary.compressible_before,
                "tokens_after": summary.compressible_after,
                "saved": summary.compressible_saved,
                "saved_pct": round(summary.compressible_pct, 1),
                "coverage_pct": round(100 - summary.passthrough_pct, 1),
            },
            # Null when the provider never reported usage: "unmeasured" and
            # "measured as zero" must not render identically.
            "cache": {
                "usage_requests": summary.usage_requests,
                "reads": summary.cache_read,
                "writes": summary.cache_creation,
                "writes_observed": summary.cache_writes_observed,
                "usage_coverage_pct": round(summary.usage_coverage_pct, 1),
                "net_is_reliable": summary.net_is_reliable,
                "hit_pct": round(summary.cache_hit_pct, 1),
                "overhead_units": round(summary.cache_overhead_units),
                "net_saved_units": round(summary.net_saved_units),
            } if summary.has_usage else None,
            # Null when no tool-output hook savings exist yet, so the panel can
            # stay silent rather than render a row of zeroes.
            "hook": {
                "requests": summary.hook_requests,
                "tokens_before": summary.hook_before,
                "tokens_after": summary.hook_after,
                "saved": summary.hook_saved,
                "saved_pct": round(summary.hook_pct, 1),
            } if summary.hook_requests else None,
            "cost": None,
        }

        if started:
            cached = getattr(app.state, "_cost_compare", None)
            if cached and _time.time() - cached[0] < 300:
                payload["cost"] = cached[1]
            else:
                try:
                    from memor.episodes import compare_at

                    cost = compare_at(_episodes(), float(started))
                    payload["cost"] = {
                        k: cost[k]
                        for k in ("verdict", "cost_delta_pct", "n_before", "n_after")
                    }
                except Exception as exc:
                    payload["cost"] = {"verdict": "insufficient_data", "error": str(exc)[:120]}
                app.state._cost_compare = (_time.time(), payload["cost"])
        return payload

    @app.get("/api/agent-desk")
    def agent_desk(agent: str = Query(..., min_length=1)):
        """Per-agent pane payload: stats + trends + recent recalls.

        ``contribution`` answers the half the pane could not: what this agent
        wrote into the shared store, not just what it drew out of it.
        """
        store = _store()
        stats = store.get_agent_stats(agent)
        return {
            "stats": stats,
            "contribution": store.get_agent_contribution(agent),
            "recall_trend": store.get_recall_trend(days=30, agent=agent),
            "savings_series": store.get_proxy_savings_series(days=30, agent=agent),
            "savings_summary": store.get_proxy_savings_summary(days=30, agent=agent),
            "recalls": store.get_recent_recalls(limit=25, agent=agent),
        }

    @app.get("/api/roi")
    def roi(project: str | None = Query(None)):
        store = _store()
        return store.get_token_roi(project=project)

    @app.get("/api/roi-trend")
    def roi_trend(project: str | None = Query(None)):
        store = _store()
        return store.get_roi_trend(project=project)

    @app.get("/api/eval/latest")
    def eval_latest(eval_type: str = Query("counterfactual")):
        store = _store()
        result = store.get_latest_eval(eval_type)
        if not result:
            return {"status": "no_runs"}
        return result

    @app.get("/api/agent-breakdown")
    def agent_breakdown():
        store = _store()
        return store.get_agent_breakdown()

    @app.get("/api/version")
    def version():
        """Version, plus a fingerprint of the page currently on disk.

        The dashboard polls data every 30s but never re-fetches its own HTML,
        so a tab left open across an upgrade keeps rendering the old markup
        indefinitely. A new section can be shipped, serving correctly, and
        still be invisible to the person who has had the page open all week.
        The fingerprint lets the page notice that and reload itself once.
        """
        from memor import __version__

        asset = "?"
        try:
            html_path = STATIC_DIR / "index.html"
            stat = html_path.stat()
            asset = f"{int(stat.st_mtime)}-{stat.st_size}"
        except OSError:
            pass
        return {"version": __version__, "asset": asset}

    def _hook_installed_at() -> float | None:
        """When the PostToolUse compression hook was last (re)installed.

        The hook has no process of its own to ask -- it runs per tool call and
        exits -- so its settings file is the only witness. Returns None when
        the hook is absent, so a machine that never installed it is not
        reported as one where it stopped working.
        """
        try:
            import json as _json
            from pathlib import Path as _Path

            path = _Path.home() / ".claude" / "settings.json"
            if not path.exists():
                return None
            hooks = _json.loads(path.read_text() or "{}").get("hooks") or {}
            entries = hooks.get("PostToolUse") or []
            text = _json.dumps(entries)
            if "memor" not in text:
                return None
            return path.stat().st_mtime
        except Exception:
            return None

    def _recall_hook_installed() -> bool:
        """Whether any agent's config registers memor's recall hook."""
        from memor.agents import all_agents

        return any(agent.hook.installed_in() for agent in all_agents()
                   if agent.hook and agent.hook.binary == "memor-hook")

    def _proxy_started_at() -> float | None:
        """When the running proxy came up, or None if it is not answering.

        A freshly installed proxy has recorded nothing yet, and that is not the
        same as a proxy that stopped recording. Asking it directly is the only
        way to tell those apart.
        """
        try:
            import urllib.request
            from memor.config import proxy_port

            with urllib.request.urlopen(
                f"http://127.0.0.1:{proxy_port()}/health", timeout=1.0
            ) as resp:
                import json as _json

                return float(_json.loads(resp.read()).get("started_at") or 0.0) or None
        except Exception:
            return None

    @app.get("/api/health")
    def health():
        store = _store()
        db_size = os.path.getsize(_db_path) if os.path.exists(_db_path) else 0
        counts = {}
        for row in store.db.execute(
            "SELECT kind, COUNT(*) as c FROM artifacts WHERE active=1 GROUP BY kind"
        ).fetchall():
            counts[row["kind"]] = row["c"]
        last_ingest = store.db.execute(
            "SELECT MAX(created_at) as t FROM artifacts"
        ).fetchone()["t"]
        dim_row = store.db.execute("SELECT value FROM meta WHERE key='dim'").fetchone()

        # A compression path that stopped recording looks exactly like a quiet
        # week: the curve flattens and nothing complains. That is not
        # hypothetical -- the launchd services on this machine were not running
        # between 22 Aug and 6 Sep, Claude ran daily throughout, and the only
        # symptom was a savings figure that stopped moving. Silence and zero
        # must not render identically, so the age of the newest row on each
        # path is published and the UI can say which one went quiet.
        import time as _time

        def _last(where: str) -> float | None:
            row = store.db.execute(
                f"SELECT MAX(timestamp) AS t FROM proxy_savings WHERE {where}"
            ).fetchone()
            return row["t"] if row and row["t"] else None

        # Idle is measured from whichever is later: the last recorded row, or
        # the moment the path was (re)started. Reinstalling a proxy writes no
        # ledger row -- the next real request does -- so measuring from the row
        # alone left the warning up after the user had already fixed it, which
        # is how a banner teaches people to ignore banners. Restarting resets
        # the clock and the warning returns only if the path stays silent.
        # Overridable so a test never reads the developer's own running proxy
        # or ~/.claude/settings.json -- four tests did exactly that and passed
        # or failed depending on whether the machine had memor installed.
        started = getattr(app.state, "proxy_started_at", _proxy_started_at)()
        hook_installed = getattr(app.state, "hook_installed_at", _hook_installed_at)()
        now = _time.time()
        paths = {}
        for name, where in (("hook", "provider='hook'"),
                            ("proxy", "provider<>'hook'")):
            last = _last(where)
            reference = started if name == "proxy" else hook_installed
            since = max(last or 0.0, reference or 0.0)
            paths[name] = {
                "last_timestamp": last,
                "idle_days": round((now - since) / 86400, 1) if since else None,
                "needs_attention": False,
            }

        # Quiet is not broken. Idle age alone kept a warning on the page for
        # anyone whose proxy was up with nothing to compress, so a path is
        # flagged only on evidence that it should have recorded something:
        # the proxy, when agents are routed to it and it does not answer; the
        # hook, when it is installed and Claude has worked on without it.
        from memor.config import load_config

        proxy_wanted = any((load_config().get("proxy_agents") or {}).values())
        proxy_idle = paths["proxy"]["idle_days"]
        paths["proxy"]["needs_attention"] = bool(
            proxy_wanted and started is None
            and proxy_idle is not None and proxy_idle >= PATH_IDLE_WARN_DAYS)
        claude_active = store.db.execute(
            "SELECT MAX(created_at) AS t FROM artifacts "
            "WHERE source='claude_code' AND kind='session_chunk'"
        ).fetchone()["t"] or 0.0
        hook_since = max(paths["hook"]["last_timestamp"] or 0.0, hook_installed or 0.0)
        paths["hook"]["needs_attention"] = bool(
            hook_installed
            and claude_active - hook_since >= PATH_IDLE_WARN_DAYS * 86400)

        return {
            "onboarding_status": store.get_onboarding_status(),
            "db_size_bytes": db_size,
            "artifact_counts": counts,
            "last_ingest_timestamp": last_ingest,
            "embedder_dim": int(dim_row["value"]) if dim_row else None,
            "compression_paths": paths,
            # The same argument as compression_paths above, applied to the read
            # path, where it had never been made. An agent that stops recalling
            # writes no row, so the read side of a dead integration is pure
            # silence -- which is how Cursor and jcode each went weeks without
            # reading and nothing said so.
            "readers": liveness_summary(store)["agents"],
        }

    @app.get("/api/provenance")
    def provenance(project: str = Query(None), limit: int = Query(60, ge=5, le=200)):
        """Distillation lineage for one project: chunks -> memory -> superseded."""
        from memor.dashboard.provenance import (
            build_provenance_graph, list_projects_with_provenance)
        store = _store()
        projects = list_projects_with_provenance(store)
        if not project:
            project = projects[0]["project"] if projects else ""
        graph = build_provenance_graph(store, project, limit=limit) if project else {
            "project": "", "nodes": [], "edges": [], "stats": {}}
        graph["projects"] = projects
        return graph

    @app.get("/api/savings-ledger")
    def savings_ledger(
        days: int = Query(30, ge=1, le=90),
        agent: str | None = Query(None),
    ):
        import json
        import time as _time
        store = _store()
        cutoff = _time.time() - (days * 86400)

        summary = store.get_proxy_savings_summary(days, agent=agent)
        series = store.get_proxy_savings_series(days, agent=agent)

        ct_clauses = ["timestamp >= ?"]
        ct_params: list = [cutoff]
        if agent:
            ct_clauses.append("agent=?")
            ct_params.append(agent)
        ct_where = " AND ".join(ct_clauses)
        content_type_rows = store.db.execute(
            f"SELECT content_types FROM proxy_savings WHERE {ct_where}",
            ct_params,
        ).fetchall()

        # The proxy pipeline writes {content_type: payloads_compressed}; the
        # ledger has no per-type token split, so we report compressed counts.
        ct_totals: dict[str, int] = {}
        for row in content_type_rows:
            if not row["content_types"]:
                continue
            try:
                cts = json.loads(row["content_types"])
            except (TypeError, ValueError):
                continue
            if not isinstance(cts, dict):
                continue
            for ct, count in cts.items():
                if isinstance(count, (int, float)):
                    ct_totals[ct] = ct_totals.get(ct, 0) + int(count)

        content_types = [
            {"content_type": ct, "count": count}
            for ct, count in sorted(ct_totals.items(), key=lambda kv: -kv[1])
        ]

        return {
            "summary": summary,
            "lifetime": store.get_proxy_savings_summary(days=None, agent=agent),
            "window_days": days,
            "per_day": [
                {
                    "day": r["day"],
                    "tokens_before": r["tokens_before"],
                    "tokens_after": r["tokens_after"],
                    "tokens_saved": r["tokens_saved"],
                    "cumulative_saved": r["cumulative_saved"],
                }
                for r in series
            ],
            "content_types": content_types,
        }

    @app.get("/api/proxy-savings-by-agent")
    def proxy_savings_by_agent(days: int = Query(30, ge=1, le=90)):
        store = _store()
        return {"agents": store.get_proxy_savings_by_agent(days)}

    @app.get("/api/proxy-status")
    def proxy_status():
        import socket
        import subprocess
        from memor.config import load_config, proxy_port
        
        cfg = load_config()
        port = proxy_port()
        
        # Check proxy: TCP connect to 127.0.0.1:proxy_port or HTTP /health
        proxy_healthy = False
        proxy_mode = None
        compressor_ready = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(1.0)
            result = sock.connect_ex(("127.0.0.1", port))
            proxy_healthy = (result == 0)
            sock.close()
        except Exception:
            pass

        if proxy_healthy:
            try:
                import json
                import urllib.request
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/health", method="GET")
                with urllib.request.urlopen(req, timeout=1.0) as resp:
                    health = json.loads(resp.read().decode("utf-8"))
                    if health.get("ok"):
                        proxy_mode = health.get("mode")
                        compressor_ready = health.get("compressor_ready")
            except Exception:
                pass
        
        # Check hook: ~/.memor/hook.sock exists
        hook_path = Path.home() / ".memor" / "hook.sock"
        hook_healthy = hook_path.exists()
        # The sidecar behind that socket exits after ten idle minutes and the
        # next prompt starts it again, so no socket usually means "not in use
        # right now". Only an uninstalled hook is off.
        hook_installed = hook_healthy or _recall_hook_installed()
        
        # Check daemon: use service status (launchctl/systemd) or log mtime fallback
        daemon_healthy = False
        try:
            import platform
            if platform.system() == "Darwin":
                # macOS: check launchctl
                label = "ai.memor.daemon"
                r = subprocess.run(
                    ["launchctl", "print", f"gui/{os.getuid()}/{label}"],
                    capture_output=True, text=True, timeout=2
                )
                daemon_healthy = (r.returncode == 0 and "pid =" in r.stdout)
            else:
                # Linux: check systemd
                r = subprocess.run(
                    ["systemctl", "--user", "is-active", "memor-daemon"],
                    capture_output=True, text=True, timeout=2
                )
                daemon_healthy = (r.stdout.strip() == "active")
        except Exception:
            # Fallback: check daemon.log mtime (recently touched = running)
            import time as _time
            log_path = Path.home() / ".memor" / "daemon.log"
            if log_path.exists():
                mtime = log_path.stat().st_mtime
                daemon_healthy = (_time.time() - mtime < 300)  # touched in last 5 min
        
        result = {
            "proxy": proxy_healthy,
            "hook": hook_healthy,
            "hook_installed": hook_installed,
            "daemon": daemon_healthy,
            "proxy_agents": cfg.get("proxy_agents", {}),
        }
        if proxy_mode is not None:
            result["mode"] = proxy_mode
        if compressor_ready is not None:
            result["compressor_ready"] = compressor_ready
        return result

    return app


def _get_dim(db_path: str) -> int:
    """Read dim from meta table, default to 1536 (OpenAI)."""
    from memor.store.sqlite_store import read_dim
    return read_dim(db_path, 1536)
