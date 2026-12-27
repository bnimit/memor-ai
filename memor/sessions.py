"""Browse memory by session: list them, search one's wording, or digest one.

Recall finds passages about a topic. These answer the questions it cannot:
which sessions were there, where exactly was this string said, and what was
that session about. All of it is read from what ingest stored, so tool output
and the messages it judged noise are absent.
"""
from __future__ import annotations

import re
import time
from collections import Counter
from datetime import datetime

from memor.lookup import _clean, ref_for

DEFAULT_LIMIT = 15
MAX_LIMIT = 100
_ID_LEAST = 6
_OPENING_CHARS = 160
_MATCH_CHARS = 240
_MATCHES = 30
_WORD_RE = re.compile(r"[a-z][a-z0-9_]{3,}")
_SID = "json_extract(meta, '$.session_id')"


def parse_when(value: str | None, *, end: bool = False) -> float | None:
    """``2026-12-01``, a full ISO date and time, or ``7d``/``12h`` ago."""
    text = str(value or "").strip()
    if not text:
        return None
    ago = re.fullmatch(r"(\d+)\s*([hdw])", text.lower())
    if ago:
        return time.time() - int(ago[1]) * {"h": 3600, "d": 86400, "w": 604800}[ago[2]]
    try:
        at = datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        raise ValueError(f"{text!r} is not a date like 2026-12-01, or an age like 7d") from None
    # A day named as the end is included.
    return at + 86400 if end and len(text) == 10 else at


def _like(text: str) -> str:
    return "%" + re.sub(r"([\\%_])", r"\\\1", text) + "%"


def _day(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M") if epoch else "undated"


def _line(text: str, limit: int) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[:limit] + "..."


def list_sessions(store, *, project: str = "", agent: str = "", find: str = "",
                  since: float | None = None, until: float | None = None,
                  limit: int = DEFAULT_LIMIT) -> tuple[list[dict], int]:
    """Sessions, newest first, and how many matched before ``limit``."""
    where, args = ["kind='session_chunk'", f"{_SID} IS NOT NULL"], []
    if project:
        where.append("project=?")
        args.append(project)
    if agent:
        # Claude Code's sessions are stored under the source "claude_code".
        where.append("source IN (?, ?)")
        args += [agent, f"{agent}_code"]
    having, bounds = ["1"], []
    if find:
        having.append("SUM(text LIKE ? ESCAPE '\\') > 0")
        bounds.append(_like(find))
    if since is not None:
        having.append("MAX(created_at) >= ?")
        bounds.append(since)
    if until is not None:
        having.append("MIN(created_at) < ?")
        bounds.append(until)
    rows = store.db.execute(
        f"SELECT {_SID} AS sid, project, source, COUNT(*) AS n, MIN(created_at) AS first, "
        f"MAX(created_at) AS last, COUNT(*) OVER () AS total FROM artifacts "
        f"WHERE {' AND '.join(where)} GROUP BY sid, project, source "
        f"HAVING {' AND '.join(having)} ORDER BY last DESC LIMIT ?",
        (*args, *bounds, max(1, min(limit, MAX_LIMIT)))).fetchall()
    return [dict(r) for r in rows], rows[0]["total"] if rows else 0


def _messages(store, sid: str) -> list:
    rows = store.db.execute(
        f"SELECT * FROM artifacts WHERE kind='session_chunk' AND {_SID}=?", (sid,)).fetchall()
    arts = [store._row_to_artifact(r) for r in rows]
    return sorted(arts, key=lambda a: (a.meta.get("ord") or 0, a.created_at))


def _openings(store, sids: list[str]) -> dict[str, str]:
    """The first thing the user said in each session."""
    marks = ",".join("?" * len(sids))
    rows = store.db.execute(
        f"SELECT {_SID} AS sid, text, json_extract(meta, '$.role') = 'assistant' AS reply, "
        f"CAST(json_extract(meta, '$.ord') AS INTEGER) AS ord FROM artifacts "
        f"WHERE kind='session_chunk' AND {_SID} IN ({marks}) ORDER BY reply, ord", sids)
    found: dict[str, str] = {}
    for row in rows:
        found.setdefault(row["sid"], row["text"])
    return found


def resolve(store, wanted: str) -> list[str]:
    """The session ids ``wanted`` could mean: whole, or either end of one.

    Recall prints a session's first characters and a ref holds its last.
    """
    text = _clean(wanted)
    text = re.sub(r"^session\s+", "", text, flags=re.I)
    head = text.rpartition(":")[0]
    for candidate in filter(None, (text, head)):
        exact = store.db.execute(
            f"SELECT 1 FROM artifacts WHERE kind='session_chunk' AND {_SID}=? LIMIT 1",
            (candidate,)).fetchone()
        if exact:
            return [candidate]
        if len(candidate) >= _ID_LEAST:
            rows = store.db.execute(
                f"SELECT DISTINCT {_SID} AS sid FROM artifacts WHERE kind='session_chunk' "
                f"AND (substr({_SID}, 1, ?)=? OR substr({_SID}, -?)=?) LIMIT 6",
                (len(candidate), candidate, len(candidate), candidate)).fetchall()
            if rows:
                return [r["sid"] for r in rows]
    return []


def _distinctive(messages: list, count: int) -> list:
    """The messages that between them cover most of what the session is about.

    A word used by several messages is what it is about; each pick is the
    message adding most such words that no earlier pick had.
    """
    words = {m.id: set(_WORD_RE.findall(m.text.lower())) for m in messages}
    spread = Counter(w for found in words.values() for w in found)
    common = 0.5 * len(messages)
    weight = {w: n for w, n in spread.items() if 2 <= n <= max(common, 2)}
    picked, covered = [], set()
    while len(picked) < count:
        def gain(m):
            new = words[m.id] - covered
            return sum(weight.get(w, 0) for w in new) / (40 + len(words[m.id])) ** 0.5
        best = max((m for m in messages if m not in picked), key=gain, default=None)
        if best is None or gain(best) == 0:
            break
        picked.append(best)
        covered |= words[best.id]
    return sorted(picked, key=messages.index)


def _entry(art, limit: int) -> str:
    who = art.meta.get("role") or art.meta.get("mem_type") or art.kind
    return f"[{who}] {_line(art.text, limit)} | ref: {ref_for(art.id)}"


def digest(store, sid: str) -> str:
    """What one session was asked, settled and ended on, in its own words."""
    messages = _messages(store, sid)
    first, last = messages[0], messages[-1]
    memories = [store._row_to_artifact(r) for r in store.db.execute(
        f"SELECT * FROM artifacts WHERE kind='memory' AND active=1 AND {_SID}=? "
        "ORDER BY created_at LIMIT 12", (sid,))]
    lines = [f"Session {sid} | {first.source} | project {first.project} | "
             f"{_day(min(m.created_at for m in messages))} to "
             f"{_day(max(m.created_at for m in messages))} | {len(messages)} messages stored"]
    opening = next((m for m in messages if m.meta.get("role") != "assistant"), first)
    ending = [m for role in (False, True) for m in
              [next((m for m in reversed(messages)
                     if (m.meta.get("role") == "assistant") is role), None)] if m]
    ending = sorted({m.id: m for m in [*ending, last] if m.id != opening.id}.values(),
                    key=messages.index)
    lines += ["", "## Opened with", _entry(opening, 600)]
    if memories:
        lines += ["", "## Remembered from it", *(_entry(m, 300) for m in memories)]
    middle = [m for m in messages if m.id not in {opening.id, *(e.id for e in ending)}]
    picks = _distinctive(middle, 3 if memories else 6)
    if picks:
        lines += ["", "## Along the way", *(_entry(m, 300) for m in picks)]
    if ending:
        lines += ["", "## Ended with", *(_entry(m, 600) for m in ending)]
    return "\n".join(lines)


def find_in(store, sid: str, literal: str) -> str:
    """Every place ``literal`` appears in one session, in order."""
    needle, found, total = literal.lower(), [], 0
    messages = _messages(store, sid)
    for m in messages:
        at = m.text.lower().find(needle)
        if at < 0:
            continue
        total += 1
        if len(found) < _MATCHES:
            start = max(0, at - _MATCH_CHARS // 3)
            shown = ("..." if start else "") + _line(m.text[start:], _MATCH_CHARS)
            found.append(f"[{m.meta.get('role') or '?'}] {shown} | ref: {ref_for(m.id)}")
    if not found:
        return (f'memor: "{literal}" does not appear in the {len(messages)} stored messages of '
                f"session {sid}. Only that exact wording was looked for.")
    lines = [f'"{literal}" is in {total} of {len(messages)} messages of session {sid}:', *found]
    if total > len(found):
        lines.append(f"...and {total - len(found)} more.")
    return "\n".join(lines)


def browse(store, *, session: str = "", find: str = "", project: str = "", agent: str = "",
           since: str = "", until: str = "", limit: int = DEFAULT_LIMIT) -> str:
    """The answer, as text for the model or the terminal."""
    if session:
        ids = resolve(store, session)
        if not ids:
            return (f"memor: no stored session matches {session}. "
                    "List them by leaving `session` out.")
        if len(ids) > 1:
            return f"memor: {session} matches several sessions: {', '.join(ids)}."
        return find_in(store, ids[0], find) if find else digest(store, ids[0])

    try:
        bounds = {"since": parse_when(since), "until": parse_when(until, end=True)}
    except ValueError as exc:
        return f"memor: {exc}."
    rows, total = list_sessions(store, project=project, agent=agent, find=find,
                                limit=limit, **bounds)
    if not rows:
        projects = [r["project"] for r in store.db.execute(
            "SELECT project, COUNT(*) AS n FROM artifacts WHERE kind='session_chunk' "
            "GROUP BY project ORDER BY n DESC LIMIT 8")]
        hint = f" Projects with sessions: {', '.join(projects)}." if projects else ""
        return "memor: no stored session matches." + hint
    openings = _openings(store, [r["sid"] for r in rows])
    lines = [f"{total} session{'s' * (total != 1)}, newest first"
             + (f" (showing {len(rows)})" if total > len(rows) else "") + ":", ""]
    for r in rows:
        lines.append(f"{r['sid']} | {_day(r['last'])} | {r['source']} | {r['project']} | "
                     f"{r['n']} messages\n  {_line(openings.get(r['sid'], ''), _OPENING_CHARS)}")
    return "\n".join(lines)
