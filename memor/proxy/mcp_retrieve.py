"""MCP server exposing memor's memory to agents that cannot use a recall hook.

Four tools, all read-only:

* ``memor_retrieve`` -- fetch a CCR blob by id, for the compression path.
* ``memor_recall`` -- search memory. This is the only way into agents whose
  hooks cannot inject context. jcode's hooks, for instance, are observers:
  detached, fire-and-forget, stdout discarded, so they can drive ingest but can
  never hand memories back to the prompt. A tool the model calls itself is the
  channel that remains.
* ``memor_get`` -- open one recalled memory in full, by the ref recall printed.
* ``memor_sessions`` -- list past sessions, search one's wording, or digest one.
"""
import json
import os
import sys
from pathlib import Path
from memor.lookup import DEFAULT_AROUND, MAX_AROUND, open_ref
from memor.store.sqlite_store import SqliteStore, read_dim


def default_db_path() -> str:
    """The database the rest of memor writes to."""
    return os.environ.get("MEMOR_DB") or str(Path.home() / ".memor" / "memor.db")


def open_store(db_path: str | None = None) -> SqliteStore:
    """Attach to the memor database using the dimension it was built with."""
    resolved = str(Path(db_path or default_db_path()).expanduser())
    return SqliteStore(resolved, dim=read_dim(resolved, 384))


def normalise_blob_id(blob_id: str) -> str:
    """Accept the id in whatever form the model copied it out of the marker.

    A real model, shown `[memor:ccr:b5992...]`, called retrieve with
    `ccr:b5992...` -- it split on the first colon, which is a fair reading of
    the marker's own syntax. The lookup missed, and it spent six turns retrying
    before giving up without an answer.

    Of five plausible readings of that marker, only two match the stored id
    exactly. Rejecting the other three punishes the model for our punctuation,
    and the failure is silent: a miss returns prose, so the model proceeds with
    a shortened file and no indication it was denied the original.
    """
    text = (blob_id or "").strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    for prefix in ("memor:ccr:", "memor:", "ccr:"):
        if text.startswith(prefix):
            text = text[len(prefix):]
            break
    return text.strip()


def retrieve(blob_id: str, store: SqliteStore) -> str:
    """Retrieve CCR blob by ID or return miss message."""
    resolved = normalise_blob_id(blob_id)
    text = store.ccr_get(resolved)
    if text is None:
        return f"memor: CCR miss for {resolved} (expired or unknown)"
    return text


def recall_memories(query: str, *, project: str = "", k: int = 5,
                    db_path: str | None = None, agent: str = "jcode") -> str:
    """Search memory and render the hits as text for the model.

    Failures are returned as prose rather than raised: a broken memory lookup
    should read as "no memories" to the agent, never break its tool call.
    """
    import time as _time

    started = _time.perf_counter()
    try:
        from memor.cli import _embedder
        from memor.recall import recall

        resolved = str(Path(db_path or default_db_path()).expanduser())
        if not Path(resolved).exists():
            return "memor: no memory store yet."

        if not project:
            from memor.project import resolve_project
            project = resolve_project(os.getcwd())

        result = recall(query, project, resolved, embedder=_embedder(False), k=k,
                        rerank=True)
        _log(resolved, project, query, result, agent,
             (_time.perf_counter() - started) * 1000)
        # A miss still returns formatted text (memor's own status line), so the
        # hit count is what actually distinguishes "found nothing" from "found
        # something". Keying on the text would silently never fire.
        if not result.hits_count:
            # A bare "no memories" is indistinguishable from "wrong project",
            # and the MCP server's cwd is whatever launched the agent, not the
            # directory the work is in. Naming the projects that do hold
            # memories turns a dead end into a retry the model can make.
            return (f'memor: no memories for "{query}" in project "{project}". '
                    + _other_projects_hint(resolved, project))
        return result.formatted_context
    except Exception as exc:  # never fail the agent's tool call
        return f"memor: recall unavailable ({type(exc).__name__})."


def _log(db_path: str, project: str, query: str, result, agent: str,
         latency_ms: float) -> None:
    """Record the recall, so MCP-served agents are visible like the others.

    The hook and proxy paths both log, and every per-agent view in the
    dashboard reads recall_log. Without this an agent served purely over MCP
    does real work and shows as permanently absent, which reads as "memor does
    nothing here" rather than "memor is not measured here".
    """
    try:
        from memor.store.sqlite_store import SqliteStore, read_dim

        store = SqliteStore(db_path, dim=read_dim(db_path, 256))
        store.log_recall(
            project, query, result.hits_count, result.top_score,
            result.tokens_injected, latency_ms, result.status, agent=agent)
    except Exception:
        # Measurement must never break the tool call it is measuring.
        pass


def _other_projects_hint(db_path: str, tried: str, limit: int = 6) -> str:
    """Name the projects that actually hold memories, biggest first."""
    try:
        from memor.store.sqlite_store import SqliteStore, read_dim

        store = SqliteStore(db_path, dim=read_dim(db_path, 256))
        rows = store.db.execute(
            "SELECT project, COUNT(*) c FROM artifacts WHERE active=1 "
            "AND project != ? GROUP BY project ORDER BY c DESC LIMIT ?",
            (tried, limit)).fetchall()
        names = [r["project"] for r in rows if r["project"]]
        if not names:
            return ""
        return "Try project= one of: " + ", ".join(names) + "."
    except Exception:
        return ""


def handle_initialize() -> dict:
    """MCP handshake. Without this a client refuses to list tools at all."""
    return {
        "protocolVersion": "2024-11-05",
        "capabilities": {"tools": {}},
        "serverInfo": {"name": "memor", "version": "1"},
    }


def handle_tools_list() -> dict:
    """Return list of available tools."""
    return {
        "tools": [
            {
                "name": "memor_recall",
                "description": (
                    "Search your own past sessions for relevant memories: prior "
                    "decisions, lessons, bug fixes and conventions from this and "
                    "other projects. Use it before solving a problem that may have "
                    "been solved before, or when the user refers to earlier work."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "What to remember about, in natural language",
                        },
                        "project": {
                            "type": "string",
                            "description": (
                                "Project to search, usually the basename of the "
                                "repository you are working in. Pass it explicitly: "
                                "the default is this server's working directory, "
                                "which is often not the project directory."
                            ),
                        },
                        "k": {
                            "type": "integer",
                            "description": "How many memories to return (default 5)",
                        },
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "memor_get",
                "description": (
                    "Open one recalled memory in full, with the conversation it "
                    "came from. Recalled memories are excerpts that end in "
                    "`ref: ...`; pass that ref when an excerpt is cut short, or "
                    "when you need the reasoning behind it before relying on it. "
                    "Each neighbouring message has its own ref to follow."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "ref": {
                            "type": "string",
                            "description": "The ref printed with a recalled memory",
                        },
                        "around": {
                            "type": "integer",
                            "description": (
                                "Messages of context to show before and after it "
                                f"(default {DEFAULT_AROUND}, 0 for none, at most "
                                f"{MAX_AROUND})"
                            ),
                        },
                        "offset": {
                            "type": "integer",
                            "description": (
                                "Where to continue a long text, as given at the "
                                "end of the previous page"
                            ),
                        },
                    },
                    "required": ["ref"],
                },
            },
            {
                "name": "memor_sessions",
                "description": (
                    "Browse past sessions, for what a topic search cannot answer: "
                    "which sessions there were, what one was about, or where an exact "
                    "string was said. With no `session` it lists them, newest first, "
                    "each with its opening message. With `session` it gives a digest "
                    "of that one, or with `find` too, every message containing it."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "session": {
                            "type": "string",
                            "description": "A session id, or a ref from it",
                        },
                        "find": {
                            "type": "string",
                            "description": "Exact wording to look for, ignoring case",
                        },
                        "project": {
                            "type": "string",
                            "description": "List only this project (default: all)",
                        },
                        "agent": {
                            "type": "string",
                            "description": "List only this agent, such as codex",
                        },
                        "since": {
                            "type": "string",
                            "description": "A date (2026-12-01) or an age (7d, 12h)",
                        },
                        "until": {"type": "string", "description": "As since; inclusive"},
                        "limit": {
                            "type": "integer",
                            "description": "Sessions to list (default 15, at most 100)",
                        },
                    },
                },
            },
            {
                "name": "memor_retrieve",
                "description": "Retrieve the full original content for a CCR blob by ID",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "id": {
                            "type": "string",
                            "description": "The CCR blob ID to retrieve"
                        }
                    },
                    "required": ["id"]
                }
            }
        ]
    }


def _int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def handle_tools_call(name: str, arguments: dict, store: SqliteStore) -> dict:
    """Execute tool call."""
    if name == "memor_recall":
        query = (arguments or {}).get("query") or ""
        if not query.strip():
            return {
                "content": [{"type": "text", "text": "Missing required parameter: query"}],
                "isError": True,
            }
        text = recall_memories(
            query,
            project=(arguments.get("project") or ""),
            k=int(arguments.get("k") or 5),
            # The server is installed per agent, so the installer stamps who is
            # calling. Defaults to jcode because that is the agent that needs
            # MCP for recall at all.
            agent=os.environ.get("MEMOR_HOOK_AGENT", "jcode"),
        )
        return {"content": [{"type": "text", "text": text}]}

    if name == "memor_get":
        ref = str((arguments or {}).get("ref") or "")
        if not ref.strip():
            return {
                "content": [{"type": "text", "text": "Missing required parameter: ref"}],
                "isError": True,
            }
        try:
            text = open_ref(store, ref,
                            around=_int(arguments.get("around"), DEFAULT_AROUND),
                            offset=_int(arguments.get("offset"), 0))
        except Exception as exc:  # never fail the agent's tool call
            text = f"memor: could not open {ref} ({type(exc).__name__})."
        return {"content": [{"type": "text", "text": text}]}

    if name == "memor_sessions":
        from memor.sessions import DEFAULT_LIMIT, browse

        given = {k: str((arguments or {}).get(k) or "").strip()
                 for k in ("session", "find", "project", "agent", "since", "until")}
        try:
            text = browse(store, **given,
                          limit=_int((arguments or {}).get("limit"), DEFAULT_LIMIT))
        except Exception as exc:  # never fail the agent's tool call
            text = f"memor: could not browse sessions ({type(exc).__name__})."
        return {"content": [{"type": "text", "text": text}]}

    if name != "memor_retrieve":
        return {
            "content": [
                {
                    "type": "text",
                    "text": f"Unknown tool: {name}"
                }
            ],
            "isError": True
        }
    
    blob_id = arguments.get("id")
    if not blob_id:
        return {
            "content": [
                {
                    "type": "text",
                    "text": "Missing required parameter: id"
                }
            ],
            "isError": True
        }
    
    result = retrieve(blob_id, store)
    return {
        "content": [
            {
                "type": "text",
                "text": result
            }
        ]
    }


def main():
    """MCP server main loop using JSON-RPC over stdio."""
    store = open_store()
    
    # Read JSON-RPC requests from stdin
    for line in sys.stdin:
        try:
            request = json.loads(line.strip())
            method = request.get("method")
            params = request.get("params", {})
            req_id = request.get("id")

            # A notification carries no id and expects no reply; a strict
            # client treats one as a protocol error.
            if "id" not in request:
                continue

            if method == "initialize":
                result = handle_initialize()
            elif method == "tools/list":
                result = handle_tools_list()
            elif method == "tools/call":
                name = params.get("name")
                arguments = params.get("arguments", {})
                result = handle_tools_call(name, arguments, store)
            elif method == "ping":
                result = {}
            else:
                print(json.dumps({
                    "jsonrpc": "2.0", "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }), flush=True)
                continue
            
            response = {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": result
            }
            print(json.dumps(response), flush=True)
            
        except Exception as e:
            error_response = {
                "jsonrpc": "2.0",
                "id": request.get("id") if "request" in locals() else None,
                "error": {
                    "code": -32603,
                    "message": str(e)
                }
            }
            print(json.dumps(error_response), flush=True)


if __name__ == "__main__":
    main()
