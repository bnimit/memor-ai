"""Arm C: hand-selected evidence, delivered exactly as recall delivers memory.

The recall arm asks whether the shipped path helps. It cannot say why it
fails: capture, distillation, ranking, trimming and delivery all sit between
a useful fact and the agent. This arm removes everything but delivery. A
person picks the evidence that should matter -- from before the task's cutoff
-- and it reaches the agent through the same hook event, the same
query-complexity budget, the same token accounting and the same rendering as
a recall (``memor.recall.apply_budget`` and ``render_context``). So:

* evidence beats no memory while recall trails evidence: the loss is
  upstream, in capture, distillation, ranking or trimming;
* evidence does not beat no memory: delivering this evidence does not help,
  however well it is retrieved.

The one thing that cannot match is the score: hand-picked evidence has none,
so each item is rendered at 1.000, the score a recall's best hit approaches.

Items come from a task's ``evidence`` list, either inline (``text`` plus a
``created_at`` and an ``origin`` saying where it came from) or by
``artifact_id`` from the frozen store. They are written next to the run, never
into the workspace, and every one is checked before use: created before the
fix, naming no grading test, and containing no line of the fix itself.

Run as a hook: ``python -m memor.eval.evidence``, with ``MEMOR_EVAL_EVIDENCE``
naming the run's evidence file.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

from memor.types import Artifact, Hit

ENV_FILE = "MEMOR_EVAL_EVIDENCE"
SCORE = 1.0
#: Shortest line of the fix that counts as "the answer" if found in evidence.
#: Shorter lines (``return None``, ``try:``) are everywhere and prove nothing.
MIN_FIX_LINE = 25


def load_items(task: dict, memory_db: Path | None) -> list[Artifact]:
    """The task's evidence as artifacts, in the order it was selected."""
    out = []
    con = None
    try:
        for i, item in enumerate(task.get("evidence") or []):
            if "artifact_id" in item:
                if memory_db is None:
                    raise ValueError(f"{item['artifact_id']}: needs --memory-db")
                if con is None:
                    con = sqlite3.connect(f"file:{memory_db}?mode=ro", uri=True)
                    con.row_factory = sqlite3.Row
                r = con.execute("SELECT * FROM artifacts WHERE id=?",
                                (item["artifact_id"],)).fetchone()
                if r is None:
                    raise ValueError(f"{item['artifact_id']}: not in the store")
                out.append(Artifact(id=r["id"], kind=r["kind"], project=r["project"],
                                    source=r["source"], text=r["text"],
                                    token_count=r["token_count"],
                                    created_at=r["created_at"],
                                    meta=json.loads(r["meta"] or "{}")))
            else:
                from memor.tokencount import count_tokens
                meta = {"origin": item["origin"]}
                if item.get("mem_type"):
                    meta["mem_type"] = item["mem_type"]
                if item.get("session_id"):
                    meta["session_id"] = item["session_id"]
                text = item["text"]
                out.append(Artifact(
                    id=item.get("id") or f"evidence:{task['id']}:{i}",
                    kind=item.get("kind", "memory"), project=task.get("project", ""),
                    source="evidence", text=text,
                    token_count=max(1, count_tokens(text)),
                    created_at=float(item["created_at"]), meta=meta))
    finally:
        if con is not None:
            con.close()
    return out


def problems(task: dict, items: list[Artifact], cutoff: float, fix_patch: bytes) -> list[str]:
    """Why this evidence could not be fair, or an empty list.

    Evidence must predate the fix, and must not *be* the fix: a later
    correction can supply the grader, never the delivered context.
    """
    out = []
    added = [ln[1:].strip() for ln in fix_patch.decode(errors="replace").splitlines()
             if ln.startswith("+") and not ln.startswith("+++")]
    added = [ln for ln in added if len(ln) >= MIN_FIX_LINE]
    names = [n.split("::")[-1] for n in task["fail_to_pass"]]
    for a in items:
        if a.created_at >= cutoff:
            out.append(f"{a.id}: created at or after the fix")
        for name in names:
            if name in a.text:
                out.append(f"{a.id}: names grading test {name}")
        for ln in added:
            if ln in a.text:
                out.append(f"{a.id}: contains a line of the fix: {ln[:60]}")
                break
    return out


def write_run_file(items: list[Artifact], path: Path) -> None:
    path.write_text(json.dumps([{
        "id": a.id, "kind": a.kind, "project": a.project, "source": a.source,
        "text": a.text, "token_count": a.token_count, "created_at": a.created_at,
        "meta": a.meta} for a in items], indent=2))


def _read_run_file(path: Path) -> list[Artifact]:
    return [Artifact(**d) for d in json.loads(path.read_text())]


def respond(req: dict, items: list[Artifact], served: set[str]) -> tuple[dict, list[Artifact], int]:
    """The hook response for one prompt: ``(response, delivered, tokens)``.

    Mirrors ``hook_server.handle_request`` for a recall that found these
    items: a trivial prompt is skipped, the budget is the prompt's tier (or
    ``MEMOR_MAX_TOKENS``), and anything already served this session is not
    served again.
    """
    from memor.hook_server import format_hook_response
    from memor.project import resolve_project
    from memor.query_complexity import Tier, route_query
    from memor.recall import apply_budget, render_context

    cwd = req.get("cwd") or ""
    project = resolve_project(cwd) if cwd else "unknown"
    query = req.get("prompt") or ""
    tier = route_query(query)
    if tier == Tier.SKIP:
        return format_hook_response("claude", "---\nMemor: skipped — trivial prompt"), [], 0
    try:
        env_max = int(os.environ.get("MEMOR_MAX_TOKENS", "0"))
    except ValueError:
        env_max = 0
    max_tokens = env_max if env_max > 0 else tier.max_tokens
    hits = [Hit(a, SCORE, {}) for a in items if a.id not in served]
    hits = apply_budget(hits, max_tokens, query=query)
    text, tokens, _, msg = render_context(
        hits, project, "ok" if hits else "no_hits", query=query)
    return format_hook_response("claude", text or f"---\n{msg}"), [h.artifact for h in hits], tokens


def main() -> int:
    req = json.loads(sys.stdin.read() or "{}")
    items = _read_run_file(Path(os.environ[ENV_FILE]))
    state = Path.home() / ".memor"
    state.mkdir(exist_ok=True)
    sid = req.get("session_id", "")
    served_file = state / "evidence-served.json"
    served_by_session = json.loads(served_file.read_text()) if served_file.exists() else {}
    served = set(served_by_session.get(sid, []))

    response, delivered, tokens = respond(req, items, served)

    served_by_session[sid] = sorted(served | {a.id for a in delivered})
    served_file.write_text(json.dumps(served_by_session))
    with (state / "evidence_log.jsonl").open("a") as fh:
        fh.write(json.dumps({"session_id": sid, "ids": [a.id for a in delivered],
                             "tokens": tokens}) + "\n")
    sys.stdout.write(json.dumps(response))
    return 0


def delivered(home: Path) -> tuple[int, list[str], int]:
    """(hook calls, ids delivered, tokens delivered) from a run's log."""
    log = home / ".memor" / "evidence_log.jsonl"
    if not log.exists():
        return (0, [], 0)
    calls, ids, tokens = 0, [], 0
    for line in log.read_text().splitlines():
        if line.strip():
            row = json.loads(line)
            calls += 1
            ids += row["ids"]
            tokens += row["tokens"]
    return (calls, ids, tokens)


if __name__ == "__main__":
    raise SystemExit(main())
