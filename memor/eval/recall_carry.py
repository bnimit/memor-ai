"""Did a recalled memory put anything into the work? Measured from history.

Two questions get confused. "Did an agent's output resemble a memory" is what
the feedback loop answers, and resemblance is cheap: a memory is recalled
because it is about the same thing, so the output resembles it either way.
"Did the agent use something it could only have got from the memory" is the one
worth asking, and past transcripts can answer it without withholding anything.

**What counts.** A memory's *specifics* are its exact identifiers: paths,
function names, flags, error codes, hashes (``memor.retrieve.identifiers``). A
specific is *unseen* when nothing earlier in the session contained it. It is
*carried* when the agent writes it, in prose or in a tool call, before any tool
result or message shows it from somewhere else. Thinking is not counted.

**What it is compared with.** An agent can produce an unseen identifier with no
help, so each delivered memory is paired with the next one in the ranking that
was *not* delivered: same prompt, same moment, same kind, and the same number
of specifics on each side. Its carry rate is what coincidence looks like.

**The bias that leaves, and its correction.** The delivered memory ranked
higher, so it may name things the agent was going to touch anyway. On prompts
where nothing was delivered (memor off, not installed, or withheld by the
holdout) the same comparison, top of the ranking against next in line, measures
exactly that. The adjusted figure subtracts it, which assumes the ranking's
head start is about the same on both sets of prompts.

**What it cannot say.** That the work got cheaper or better; `recall-worth` and
the randomized holdout ask that. And it is blind to a memory with no identifiers
("prefer small commits"), which is reported as untestable, never as unused.

Rankings are replayed on today's store with each prompt's own clock, so a
memory written later is never a candidate. Claude Code transcripts only: they
are the ones that record what the agent read as well as what it wrote.
"""
from __future__ import annotations

import hashlib
import json
import random
import re
from bisect import bisect_left
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from memor.conversation import conversation_key
from memor.episodes import RECALL_MARKER, _epoch, _prompt_text, is_user_prompt
from memor.retrieve.identifiers import _TOKEN_RE, _is_identifier
from memor.types import Scope

#: Below these the interval is too wide to be worth a verdict.
MIN_RECALLS = 30
MIN_SESSIONS = 10
#: How much deeper than recall's own k the ranking is replayed.
POOL_FACTOR = 4
#: The per-prompt hook's score floor (``hook_server.handle_request``).
HOOK_THRESHOLD = 0.15
#: The ledger and the transcript stamp the same prompt a moment apart.
CLOCK_SLACK_S = 5.0
#: The existing "used" rule rereads the rest of the session for every recall,
#: so it is checked on this many recalls per session.
RULE_CHECKS_PER_SESSION = 5
#: An undelivered memory sharing more than this much with the delivered ones is
#: a near-duplicate of them, not a comparison.
MAX_SHARED = 0.5
_MAX_TOKEN = 200

_LINE_NO = re.compile(r"(?::\d+)+$")
_HEADER = re.compile(r"## Recalled Memories \(project: (.*?)\)\s*$", re.M)
_ENTRY = re.compile(
    r"^### \d+\. \[([^\]]*)\] (.*?)\nSource: [^\n]*?(?:ref: (\S+))?[ \t]*$",
    re.M | re.S)
_CHUNK_TAGS = frozenset({"session_chunk", "note", "research", "page"})


# ── identifiers ─────────────────────────────────────────────────────────

def _tokens(text: str):
    for raw in _TOKEN_RE.findall(text):
        if not 3 < len(raw) <= _MAX_TOKEN:
            continue
        tok = _LINE_NO.sub("", raw.rstrip(".:/") if raw.startswith("-") else raw.strip(".:/-"))
        if tok and _is_identifier(tok):
            yield tok.lower()


def specifics(text: str) -> set[str]:
    """A memory's identifiers. A path keeps its last two parts, because the
    same file is written absolute in one place and relative in another."""
    return {"/".join(t.split("/")[-2:]) for t in _tokens(text)}


def mentions(text: str) -> set[str]:
    """Every identifier in ``text``, a path under each of its shorter forms."""
    out: set[str] = set()
    for tok in _tokens(text):
        out.add(tok)
        parts = tok.split("/")
        for i in range(max(1, len(parts) - 2), len(parts)):
            out.add("/".join(parts[i:]))
    return out


# ── transcript records ──────────────────────────────────────────────────

def _strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        # An image's payload is not something anyone read as text.
        if value.get("type") in ("image", "document") or value.get("type") == "base64":
            return []
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _attachment_text(rec: dict) -> str:
    return "\n".join(_strings((rec.get("attachment") or {}).get("content")))


def _assistant_output(rec: dict) -> tuple[str, str]:
    """``(prose, tool input)``; thinking is neither."""
    content = (rec.get("message") or {}).get("content")
    if isinstance(content, str):
        return content, ""
    prose, action = [], []
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            prose.append(block.get("text") or "")
        elif block.get("type") == "tool_use":
            action.extend(_strings(block.get("input")))
    return "\n".join(prose), "\n".join(action)


@dataclass
class Memory:
    text: str                 # what the agent was, or would have been, given
    kind: str = "memory"
    id: str = ""
    full_text: str = ""       # what the "used" rule compares against


def parse_block(text: str) -> tuple[str, list[tuple[str, str, str]]]:
    """``(project, [(tag, text, ref)])`` from a recall as the agent saw it."""
    header = _HEADER.search(text)
    entries = [(m.group(1), m.group(2).strip(), m.group(3) or "")
               for m in _ENTRY.finditer(text)]
    return (header.group(1) if header else ""), entries


# ── one prompt ──────────────────────────────────────────────────────────

@dataclass
class Trial:
    """One prompt's comparison: ``top`` against ``next`` in the ranking."""
    session: str
    delivered: bool
    at: float
    prompt: str = ""
    top: dict[str, Memory] = field(default_factory=dict)
    next: dict[str, Memory] = field(default_factory=dict)
    top_memories: list[Memory] = field(default_factory=list)
    next_memories: list[Memory] = field(default_factory=list)
    carried: dict[str, str] = field(default_factory=dict)  # specific -> prose|action
    elsewhere: set[str] = field(default_factory=set)
    rule_top: bool | None = None
    rule_next: bool | None = None

    def wrote(self, found: set[str], how: str) -> None:
        for spec in (self.top.keys() | self.next.keys()) & found:
            if spec in self.elsewhere:
                continue
            if self.carried.get(spec) != "action":
                self.carried[spec] = how

    def read(self, found: set[str]) -> None:
        self.elsewhere |= ((self.top.keys() | self.next.keys()) & found) - self.carried.keys()

    def hit(self, arm: str, *, action_only: bool = False) -> bool:
        return any(s in self.carried and (not action_only or self.carried[s] == "action")
                   for s in getattr(self, arm))


def _order(spec: str) -> str:
    return hashlib.blake2b(spec.encode(), digest_size=8).hexdigest()


def _head(text: str) -> str:
    return " ".join(text.split())[:80].lower()


def pair_up(top: list[Memory], ranked: list[Memory], seen: set[str]):
    """Match each top memory with the next undelivered one of its kind.

    Returns ``(top specifics, next specifics, top used, next used)``. Both
    sides of a pair are cut to the same number of specifics, and one that
    appears on both sides belongs to neither.
    """
    ids = {m.id for m in top if m.id}
    heads = [h for h in (_head(m.text) for m in top) if h]
    told = set().union(*(specifics(m.text) for m in top)) if top else set()
    pool = []
    for m in ranked:
        body = " ".join((m.full_text or m.text).split()).lower()
        if m.id in ids or any(h in body for h in heads):
            continue
        specs = specifics(m.text)
        if not specs or len(specs & told) > MAX_SHARED * len(specs) or not specs - told - seen:
            continue
        pool.append((m, specs))

    chosen = []
    for memory in top:
        if not specifics(memory.text) - seen:
            continue
        i = next((i for i, (m, _) in enumerate(pool) if m.kind == memory.kind), None)
        if i is not None:
            chosen.append((memory, *pool.pop(i)))

    shared = told & set().union(*(specs for _, _, specs in chosen)) if chosen else set()
    a: dict[str, Memory] = {}
    b: dict[str, Memory] = {}
    used_a, used_b = [], []
    for memory, other, specs in chosen:
        mine = sorted(specifics(memory.text) - seen - shared - a.keys(), key=_order)
        theirs = sorted(specs - seen - shared - b.keys(), key=_order)
        n = min(len(mine), len(theirs))
        if not n:
            continue
        a.update((s, memory) for s in mine[:n])
        b.update((s, other) for s in theirs[:n])
        used_a.append(memory)
        used_b.append(other)
    return a, b, used_a, used_b


# ── what recall delivered, and what it would have ───────────────────────

class Replay:
    """The ranking a prompt would have got, from the store as it stands."""

    def __init__(self, store, embedder):
        from memor.lookup import ref_for

        self.store, self.embedder = store, embedder
        self.by_ref = {ref_for(r["id"]): r["id"] for r in
                       store.db.execute("SELECT id FROM artifacts").fetchall()}
        self._rows: dict[str, list] = {}

    def _memory(self, artifact, prompt: str) -> Memory:
        from memor.recall import _delivered
        return Memory(_delivered(artifact, "value", prompt)[0], artifact.kind,
                      artifact.id, artifact.text)

    def _artifact(self, aid: str):
        row = self.store.db.execute("SELECT * FROM artifacts WHERE id=?", (aid,)).fetchone()
        return self.store._row_to_artifact(row) if row else None

    def from_block(self, entries) -> list[Memory]:
        out = []
        for tag, text, ref in entries:
            art = self._artifact(self.by_ref[ref]) if ref in self.by_ref else None
            kind = art.kind if art else tag if tag in _CHUNK_TAGS else "memory"
            out.append(Memory(text, kind, art.id if art else "", art.text if art else text))
        return out

    def logged(self, session_id: str, key: str, start: float, end: float, prompt: str):
        """Memories the ledger says reached this prompt: a list, empty when
        none did, or None when one did and which is no longer known."""
        cache = f"{session_id}|{key}"
        if cache not in self._rows:
            self._rows[cache] = self.store.db.execute(
                "SELECT id, timestamp AS at FROM recall_log WHERE hits_count > 0 AND "
                "(session_id = ? OR (? != '' AND conversation_key = ?)) ORDER BY timestamp",
                (session_id, key, key)).fetchall()
        rows = self._rows[cache]
        i = bisect_left(rows, start - CLOCK_SLACK_S, key=lambda r: r["at"] or 0)
        ids = []
        while i < len(rows) and (rows[i]["at"] or 0) <= end + CLOCK_SLACK_S:
            ids.append(rows[i]["id"])
            i += 1
        if not ids:
            return []
        found = self.store.db.execute(
            "SELECT DISTINCT artifact_id FROM recall_outcomes WHERE recall_id IN "
            f"({','.join('?' * len(ids))})", ids).fetchall()
        arts = [a for a in (self._artifact(r["artifact_id"]) for r in found) if a]
        return [self._memory(a, prompt) for a in arts] or None

    def _hits(self, prompt: str, project: str, session: str, at: float, k: int):
        from memor.recall import DEFAULT_MIN_SIMILARITY
        from memor.retrieve.retriever import Retriever

        scope = Scope(project=project, until=at, exclude_session=session or None)
        return list(Retriever(self.store, self.embedder, k=k,
                              min_similarity=DEFAULT_MIN_SIMILARITY)
                    .query(prompt, scope, now=at).hits)

    def would_deliver(self, prompt, project, session, at) -> list[Memory]:
        from memor.query_complexity import route_query
        from memor.recall import apply_budget
        from memor.recall_policy import apply_recall_policy

        tier = route_query(prompt)
        hits, _ = apply_recall_policy(
            self._hits(prompt, project, session, at, tier.k), threshold=HOOK_THRESHOLD)
        return [self._memory(h.artifact, prompt)
                for h in apply_budget(hits, tier.max_tokens, query=prompt)]

    def ranked(self, prompt, project, session, at) -> list[Memory]:
        from memor.query_complexity import Tier, route_query

        k = max(route_query(prompt).k, Tier.LIGHT.k)
        return [self._memory(h.artifact, prompt)
                for h in self._hits(prompt, project, session, at, k * POOL_FACTOR)]


# ── one transcript ──────────────────────────────────────────────────────

def _is_task(prompt: str) -> bool:
    """A prompt the hook would recall for: not a command echo or an "ok"."""
    from memor.query_complexity import Tier, route_query

    text = prompt.strip()
    return bool(text) and not text.startswith("<") and route_query(text) != Tier.SKIP


def read_transcript(path: Path, replay, *, project: str = "",
                    counts: dict | None = None) -> list[Trial]:
    """Every prompt in one transcript that can be compared."""
    from memor.feedback import is_interrupt_marker

    counts = counts if counts is not None else {}

    def count(name):
        counts[name] = counts.get(name, 0) + 1

    session = path.stem
    seen: set[str] = set()
    said: list[str] = []
    trials: list[tuple[int, Trial]] = []
    key = ""
    prompt, at, block = None, 0.0, ""   # the prompt awaiting its first reply
    trial: Trial | None = None

    def begin(first_reply: float) -> Trial | None:
        nonlocal project
        count("prompts")
        if block:
            named, entries = parse_block(block)
            project = named or project
            # A recall in a shape this cannot read still reached the agent, so
            # it must not pass for a prompt that got nothing.
            top = replay.from_block(entries) or None
        else:
            top = replay.logged(session, key, at, max(first_reply, at), prompt)
        if top is None:
            count("unknown")
            return None
        delivered = bool(top)
        if delivered:
            count("delivered")
        elif not _is_task(prompt):
            return None
        else:
            top = replay.would_deliver(prompt, project, session, at)
            if not top:
                return None
            count("undelivered")
        made = None
        if any(specifics(m.text) - seen for m in top):
            a, b, used_a, used_b = pair_up(
                top, replay.ranked(prompt, project, session, at), seen)
            if a:
                made = Trial(session, delivered, at, prompt[:120], a, b, used_a, used_b)
                trials.append((len(said), made))
            elif delivered:
                count("no_comparison")
        elif delivered:
            count("untestable")
        # Told from here on, whoever it came through.
        if delivered:
            for m in top:
                seen.update(mentions(m.text))
        return made

    with path.open(errors="replace") as lines:
        for line in lines:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict) or rec.get("isSidechain"):
                continue
            kind = rec.get("type")
            if kind == "assistant":
                if prompt is not None:
                    trial = begin(_epoch(rec.get("timestamp")))
                    prompt, block = None, ""
                prose, action = _assistant_output(rec)
                for text, how in ((prose, "prose"), (action, "action")):
                    found = mentions(text) if text else set()
                    if trial:
                        trial.wrote(found, how)
                    seen |= found
                if prose:
                    said.append(prose.lower())
            elif (is_user_prompt(rec) and not rec.get("isMeta")
                  and not rec.get("isCompactSummary")
                  and not is_interrupt_marker(_prompt_text(rec))):
                prompt, at, block, trial = _prompt_text(rec), _epoch(rec.get("timestamp")), "", None
                key = key or conversation_key(prompt)
                seen |= mentions(prompt)
            elif kind == "attachment" and RECALL_MARKER in (text := _attachment_text(rec)):
                if prompt is not None:
                    block += "\n" + text
                else:
                    seen |= mentions(text)
            elif kind in ("user", "attachment", "system"):
                found = mentions("\n".join(_strings(
                    rec.get("message") or rec.get("attachment") or rec.get("content"))))
                if trial:
                    trial.read(found)
                seen |= found

    _apply_used_rule(trials, said, getattr(replay, "embedder", None))
    return [t for _, t in trials]


def _apply_used_rule(trials, said: list[str], embedder) -> None:
    """Ask the feedback loop's own "used" test about both sides."""
    from memor.feedback import _semantic_match, _text_was_used

    def used(memories, after):
        return any(_text_was_used(m.full_text or m.text, after) or
                   (embedder is not None and
                    _semantic_match(m.full_text or m.text, " ".join(after), embedder))
                   for m in memories)

    picks = sorted((t for t in trials if t[1].delivered),
                   key=lambda t: _order(f"{t[1].session}{t[1].at}{t[0]}"))
    for start, trial in picks[:RULE_CHECKS_PER_SESSION]:
        after = said[start:]
        trial.rule_top = bool(after) and used(trial.top_memories, after)
        trial.rule_next = bool(after) and used(trial.next_memories, after)


# ── the answer ──────────────────────────────────────────────────────────

def _by_session(trials: list[Trial], pair: Callable) -> list[tuple[int, int, int]]:
    groups: dict[str, list[int]] = {}
    for t in trials:
        a, b = pair(t)
        row = groups.setdefault(t.session, [0, 0, 0])
        row[0] += bool(a)
        row[1] += bool(b)
        row[2] += 1
    return [tuple(r) for r in groups.values()]


def _gap(rows) -> float:
    n = sum(r[2] for r in rows)
    return 100.0 * sum(r[0] - r[1] for r in rows) / n if n else 0.0


def _interval(*groups, resamples: int = 2000) -> tuple[float, float]:
    """95% interval for the first group's gap less the second's, if any.

    Whole sessions are resampled, because prompts within one are not
    independent: one busy session would otherwise pass for many.
    """
    rng = random.Random(20261227)
    draws = sorted(
        sum(sign * _gap(rng.choices(rows, k=len(rows)))
            for sign, rows in zip((1, -1), groups))
        for _ in range(resamples))
    return round(draws[int(0.025 * resamples)], 1), round(draws[int(0.975 * resamples) - 1], 1)


def _arm(trials: list[Trial], pair: Callable) -> dict:
    rows = _by_session(trials, pair)
    n = len(trials)
    out = {"n": n, "sessions": len(rows), "top_pct": None, "next_pct": None,
           "gap": None, "interval": None}
    if n:
        out.update(top_pct=round(100 * sum(r[0] for r in rows) / n, 1),
                   next_pct=round(100 * sum(r[1] for r in rows) / n, 1),
                   gap=round(_gap(rows), 1), interval=_interval(rows))
    return out


def _enough(arm: dict) -> bool:
    return arm["n"] >= MIN_RECALLS and arm["sessions"] >= MIN_SESSIONS


def summarize(trials: list[Trial], counts: dict | None = None) -> dict:
    def carried(t):
        return t.hit("top"), t.hit("next")

    def acted(t):
        return t.hit("top", action_only=True), t.hit("next", action_only=True)

    def ruled(t):
        return t.rule_top, t.rule_next

    served = [t for t in trials if t.delivered]
    unserved = [t for t in trials if not t.delivered]
    out = {
        "counts": dict(counts or {}),
        "delivered": _arm(served, carried),
        "delivered_actions": _arm(served, acted),
        "undelivered": _arm(unserved, carried),
        "used_rule": _arm([t for t in served if t.rule_top is not None], ruled),
        "adjusted": None,
        "verdict": "insufficient_data",
    }
    if _enough(out["delivered"]):
        interval = out["delivered"]["interval"]
        if _enough(out["undelivered"]):
            interval = _interval(_by_session(served, carried), _by_session(unserved, carried))
            out["adjusted"] = {
                "gap": round(out["delivered"]["gap"] - out["undelivered"]["gap"], 1),
                "interval": interval}
        out["verdict"] = "carries" if interval[0] > 0 else "not_shown"
    return out


def run(store, embedder, *, projects_dir: Path | None = None, limit: int = 0,
        progress: Callable[[int, int], None] | None = None) -> tuple[dict, list[Trial]]:
    """Every transcript on disk, or the ``limit`` most recent."""
    from memor.project import resolve_project_from_claude_dir

    root = projects_dir or Path.home() / ".claude" / "projects"
    paths = sorted(root.glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    paths = paths[:limit] if limit else paths
    replay, counts, trials = Replay(store, embedder), {}, []
    for i, path in enumerate(paths, 1):
        try:
            trials += read_transcript(
                path, replay, counts=counts,
                project=resolve_project_from_claude_dir(path.parent.name))
        except OSError:
            counts["unreadable"] = counts.get("unreadable", 0) + 1
        if progress:
            progress(i, len(paths))
    counts["transcripts"] = len(paths)
    return summarize(trials, counts), trials


VERDICT_TEXT = {
    "insufficient_data": "not enough comparable recalls to say",
    "carries": "recall puts information into the work that was not there before",
    "not_shown": "no sign that recall adds information beyond coincidence",
}


def format_report(summary: dict) -> list[str]:
    c, d, u = summary["counts"], summary["delivered"], summary["undelivered"]
    lines = ["memor recall: did memories reach the work?", "=" * 58,
             f"{c.get('transcripts', 0):,} Claude Code transcripts, "
             f"{c.get('prompts', 0):,} prompts, "
             f"{c.get('delivered', 0):,} with memories delivered"]
    lines.append(f"  comparable: {d['n']:,} recalls in {d['sessions']:,} sessions")
    for name, why in (("untestable", "named nothing new the agent could repeat"),
                      ("no_comparison", "had no undelivered memory to compare with"),
                      ("unknown", "were logged before memor kept which memories")):
        if c.get(name):
            lines.append(f"  left out:   {c[name]:,} {why}")

    def row(label, arm):
        if not arm["n"]:
            return f"  {label:<34}{'-':>8}{'-':>10}"
        lo, hi = arm["interval"]
        return (f"  {label:<34}{arm['top_pct']:>7.1f}%{arm['next_pct']:>9.1f}%"
                f"{arm['gap']:>+8.1f}  ({lo:+.1f} to {hi:+.1f})")

    lines += ["", "Agent used a detail it had not seen anywhere else:",
              f"  {'':<34}{'ranked':>8}{'next in':>10}{'gap':>8}  95% range",
              f"  {'':<34}{'top':>8}{'line':>10}",
              row("memories delivered", d),
              row("  in a tool call, not just prose", summary["delivered_actions"]),
              row(f"nothing delivered (n={u['n']:,})", u)]
    if summary["adjusted"]:
        lo, hi = summary["adjusted"]["interval"]
        lines.append(f"  recall's own effect: {summary['adjusted']['gap']:+.1f} points "
                     f"({lo:+.1f} to {hi:+.1f}), after removing the ranking's head start")
    elif d["n"]:
        lines.append("  Too few prompts without recall to remove the ranking's head start,")
        lines.append("  so read the gap as an upper bound.")

    r = summary["used_rule"]
    if r["n"]:
        lines += ["", f"The dashboard's \"used\" test, on {r['n']:,} of those recalls:",
                  f"  says used, memory was delivered:    {r['top_pct']:.1f}%",
                  f"  says used, memory was NOT delivered: {r['next_pct']:.1f}%",
                  "  The second figure is false alarms. Close figures mean the count is noise."]

    lines += ["", "=" * 58, f"VERDICT: {VERDICT_TEXT[summary['verdict']]}"]
    if summary["verdict"] == "insufficient_data":
        lines.append(f"  Needs {MIN_RECALLS} comparable recalls across {MIN_SESSIONS} sessions.")
    lines.append("  This says whether memories reached the work, not whether the work got")
    lines.append("  cheaper or better. `memor recall-worth` asks that.")
    return lines


def examples(trials: list[Trial], n: int) -> list[str]:
    """The latest carries, to judge by eye. Contains your prompts."""
    rows = [(t, s) for t in sorted(trials, key=lambda t: -t.at) if t.delivered
            for s in t.top if s in t.carried]
    lines, shown = [], set()
    for t, spec in rows:
        if (t.session, t.at) in shown:
            continue
        shown.add((t.session, t.at))
        lines += [f"- {spec}  ({'tool call' if t.carried[spec] == 'action' else 'prose'})",
                  f"    asked:  {' '.join(t.prompt.split())}",
                  f"    memory: {' '.join(t.top[spec].text.split())[:160]}"]
        if len(shown) >= n:
            break
    return lines
