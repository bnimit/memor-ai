"""Is memor helping? The figures the dashboard's front page leads with.

Token counts are easy to measure and are not why anyone installs memor. People
install it so they stop explaining the same thing twice, so the front page
leads with recalled memories that turned up in an agent's work, and shows the
moments themselves: what was asked, what was remembered, where it came from.

"Used" is the feedback loop's own verdict (``memor.feedback``): the agent's
words overlapped with the memory's. It is an estimate, and it arrives only
after a session ends, so recalls still awaiting one are reported separately
rather than read as misses.
"""
from __future__ import annotations

import json
import re
import time

from memor.crosstool import INTERNAL_SOURCES, READER_TO_WRITER
from memor.dashboard.provenance import BORING

WEEK = 7 * 86400
WEEKS = 12
GIST_CHARS = 160

#: Harness name back to the agent name the rest of the dashboard uses.
WRITER_TO_READER = {writer: reader for reader, writer in READER_TO_WRITER.items()}

_ROLE = re.compile(r"^(user|assistant|human)\s*:\s*", re.I)
_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")


def gist(text: str | None, meta: dict | None = None) -> str:
    """One readable line for a memory.

    The local distiller stores a one-line ``fact``, which is used as is. The
    fallback distiller stores a whole transcript excerpt, so take its first
    sentence that says something, stripped of markdown.
    """
    fact = (meta or {}).get("fact")
    source = fact if isinstance(fact, str) and fact.strip() else (text or "")
    fallback, fenced = "", False
    for raw in source.splitlines():
        if raw.strip().startswith("```"):
            fenced = not fenced
            continue
        line = _ROLE.sub("", raw.strip())
        heading = line.startswith("#")
        line = _LINK.sub(r"\1", line.lstrip("#>-*+ ").replace("`", "").replace("**", ""))
        line = " ".join(line.split())
        if not line:
            continue
        fallback = fallback or line
        if fenced or heading or len(line.split()) < 3 or line.lower().startswith(BORING):
            continue
        return _clip(line)
    return _clip(fallback)


def _clip(line: str) -> str:
    sentence = re.split(r"(?<=[.!?])\s+(?=[A-Z])", line, maxsplit=1)[0]
    if len(sentence) <= GIST_CHARS:
        return sentence
    return sentence[:GIST_CHARS].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def _meta(raw: str | None) -> dict:
    try:
        value = json.loads(raw or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _origins(store, ids: list[str]) -> dict[str, dict]:
    """The earliest session each distilled memory was drawn from."""
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = store.db.execute(
        f"""
        SELECT e.src_id AS id, c.source AS source, c.created_at AS at
        FROM edges e JOIN artifacts c ON c.id = e.dst_id
        WHERE e.type = 'derived_from' AND e.src_id IN ({marks})
        ORDER BY c.created_at
        """,
        ids,
    ).fetchall()
    found: dict[str, dict] = {}
    for row in rows:
        if row["source"] and row["source"] not in INTERNAL_SOURCES:
            found.setdefault(row["id"], _origin(row["source"], row["at"]))
    return found


def _origin(source: str, at: float) -> dict:
    return {"agent": WRITER_TO_READER.get(source, source), "at": at}


def _describe(row, origins: dict[str, dict]) -> dict:
    meta = _meta(row["meta"])
    origin = origins.get(row["id"])
    if origin is None and row["source"] and row["source"] not in INTERNAL_SOURCES:
        origin = _origin(row["source"], row["created_at"])
    return {
        "id": row["id"],
        "gist": gist(row["text"], meta),
        "type": meta.get("mem_type"),
        "project": row["project"],
        "created_at": row["created_at"],
        "origin": origin,
    }


def _moments(store, now: float, limit: int = 4) -> list[dict]:
    """The latest times a memory was put to use, one per memory.

    Distilled memories come before raw excerpts, which read poorly. The first
    entry is the latest that crossed from one agent to another this week, when
    there is one: that is the thing only a shared memory can do.
    """
    rows = store.db.execute(
        """
        SELECT a.id, a.kind, a.text, a.meta, a.source, a.project, a.created_at,
               rl.timestamp AS at, COALESCE(rl.agent, 'claude') AS reader,
               rl.project AS asked_in, rl.query_preview AS query
        FROM recall_outcomes ro
        JOIN recall_log rl ON rl.id = ro.recall_id
        JOIN artifacts a ON a.id = ro.artifact_id
        WHERE ro.outcome = 'used' AND rl.timestamp >= ?
        ORDER BY (a.kind = 'memory') DESC, rl.timestamp DESC
        LIMIT 60
        """,
        (now - WEEKS * WEEK,),
    ).fetchall()
    origins = _origins(store, list({r["id"] for r in rows}))
    picked, seen = [], set()
    for row in rows:
        item = _describe(row, origins)
        asked = (row["query"] or "").strip()
        if not item["gist"] or item["gist"] in seen or asked in seen:
            continue
        seen.update({item["gist"], asked} - {""})
        origin = item["origin"]
        picked.append({
            **item,
            "at": row["at"],
            "agent": row["reader"],
            "project": row["asked_in"],
            "asked": asked,
            "crossed": bool(origin and origin["agent"] != row["reader"]),
        })
    lead = next((m for m in picked if m["crossed"] and m["at"] >= now - WEEK), None)
    if lead:
        picked.remove(lead)
        picked.insert(0, lead)
    return picked[:limit]


def helped(store, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    since = now - WEEKS * WEEK
    weeks = [0] * WEEKS
    agents, projects = set(), set()
    for row in store.db.execute(
        """
        SELECT rl.timestamp AS at, COALESCE(rl.agent, 'claude') AS agent, rl.project AS project
        FROM recall_log rl
        WHERE rl.timestamp >= ? AND EXISTS (
          SELECT 1 FROM recall_outcomes ro WHERE ro.recall_id = rl.id AND ro.outcome = 'used')
        """,
        (since,),
    ).fetchall():
        back = max(0, int((now - row["at"]) // WEEK))
        if back >= WEEKS:
            continue
        weeks[WEEKS - 1 - back] += 1
        if back == 0:
            agents.add(row["agent"])
            projects.add(row["project"])

    recent = store.db.execute(
        "SELECT SUM(hits_count > 0) AS found, "
        "  SUM(hits_count > 0 AND EXISTS (SELECT 1 FROM recall_outcomes ro "
        "      WHERE ro.recall_id = recall_log.id AND ro.outcome = 'pending') "
        "    AND NOT EXISTS (SELECT 1 FROM recall_outcomes ro "
        "      WHERE ro.recall_id = recall_log.id AND ro.outcome = 'used')) AS waiting "
        "FROM recall_log WHERE timestamp >= ?", (now - WEEK,)).fetchone()
    last_used = store.db.execute(
        "SELECT MAX(rl.timestamp) AS at FROM recall_outcomes ro "
        "JOIN recall_log rl ON rl.id = ro.recall_id WHERE ro.outcome = 'used'").fetchone()["at"]
    memories = store.db.execute(
        "SELECT COUNT(*) AS total, SUM(created_at >= ?) AS fresh FROM artifacts "
        "WHERE kind = 'memory' AND active = 1", (now - WEEK,)).fetchone()
    spent = store.db.execute(
        "SELECT SUM(tokens_injected) AS n FROM recall_log WHERE timestamp >= ?",
        (now - 30 * 86400,)).fetchone()["n"] or 0
    saved = store.get_proxy_savings_summary(days=30)["tokens_saved"]
    return {
        "used_this_week": weeks[-1],
        "agents_this_week": len(agents),
        "projects_this_week": len(projects),
        "weeks": weeks,
        "found_this_week": recent["found"] or 0,
        "waiting_this_week": recent["waiting"] or 0,
        "last_used_at": last_used,
        "moments": _moments(store, now),
        # What the last 30 days saved, less what recall put into prompts. Memory
        # is paid for out of compression, so the two belong in one sum.
        "saved_30d": saved,
        "spent_30d": spent,
        "memories": memories["total"] or 0,
        "learned_this_week": memories["fresh"] or 0,
        "learned": recent_memories(store, limit=5, since=now - WEEK),
    }


def recent_memories(store, limit: int = 50, since: float = 0.0) -> list[dict]:
    """Newest active memories, with how often each has been put to use."""
    rows = store.db.execute(
        """
        SELECT a.id, a.text, a.meta, a.source, a.project, a.created_at,
               (SELECT COUNT(*) FROM recall_outcomes ro
                 WHERE ro.artifact_id = a.id AND ro.outcome = 'used') AS used
        FROM artifacts a
        WHERE a.kind = 'memory' AND a.active = 1 AND a.created_at >= ?
        ORDER BY a.created_at DESC LIMIT ?
        """,
        (since, limit),
    ).fetchall()
    origins = _origins(store, [r["id"] for r in rows])
    return [{**_describe(r, origins), "used": r["used"]} for r in rows]
