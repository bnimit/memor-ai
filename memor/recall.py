from __future__ import annotations
import dataclasses
import os
import re
import time
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from memor.lookup import ref_for
from memor.retrieve.similarity import DEFAULT_MIN_COSINE
from memor.types import Scope


@dataclass
class RecallResult:
    hits_count: int
    top_score: float
    tokens_injected: int
    latency_ms: float
    status: str
    status_message: str
    formatted_context: str
    hit_ids: list[str] = None


def _format_timestamp(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).strftime("%Y-%m-%d")


def _detect_status(store, project: str, hits_count: int) -> str:
    if hits_count > 0:
        llm_mems = store.db.execute("""
            SELECT COUNT(*) as c FROM artifacts
            WHERE kind='memory' AND project=? AND active=1
              AND json_extract(meta, '$.mem_type') IN ('decision','lesson','snippet','bugfix')
        """, (project,)).fetchone()["c"]
        if llm_mems > 0:
            return "ok"
        return "extractive_only"
    return "no_hits"


def _status_message(status: str, project: str, hits_count: int,
                    tokens: int, top_score: float) -> str:
    if status == "ok":
        return f"Memor: recalled {hits_count} memories ({tokens} tokens, {top_score:.2f} top score)"
    if status == "extractive_only":
        return f"Memor: recalled {hits_count} memories ({tokens} tokens, {top_score:.2f} top score)"
    if status == "no_hits":
        return f'Memor: no relevant memories for project "{project}" yet'
    if status == "empty_db":
        return 'Memor: memory store is empty — run "memor daemon" to start ingesting sessions'
    if status == "no_embedder":
        return "Memor: inactive — run 'memor setup-model' to download the embedding model"
    if status == "skipped_trivial":
        return "Memor: skipped — trivial prompt"
    return f"Memor: status={status}"


DEFAULT_MAX_TOKENS = 1500
_TEXT_TRUNCATE_LEN = 600


def _injected_text(artifact, inject_mode: str) -> str:
    if inject_mode == "fact":
        return artifact.meta.get("fact") or artifact.text
    return artifact.text


#: How much of a long memory's opening is always kept: enough to say what it is
#: about when the excerpt itself comes from further in.
_EXCERPT_HEAD_LEN = 150
_EXCERPT_WORD_RE = re.compile(r"[a-z0-9_]{3,}")
_EXCERPT_STOP = frozenset("""
    the and for was were are but not you our with that this from have has had
    what why how who when where which did does can could should would will
    into about there their then than them they its use used
""".split())


def excerpt(text: str, query: str = "", limit: int = _TEXT_TRUNCATE_LEN) -> str:
    """At most ``limit`` characters of ``text``, chosen for ``query``.

    Cutting at the front lost the answer whenever it came late, and agents put
    conclusions last. When some later stretch covers more of the query's words
    than the opening does, it is shown instead, after the first line or so.
    Words are weighted by rarity within the text, so one repeated throughout
    does not decide. Gaps are marked with "...".
    """
    if len(text) <= limit:
        return text
    opening = text[:limit] + "..."
    terms = set(_EXCERPT_WORD_RE.findall(query.lower())) - _EXCERPT_STOP
    found = [(m.start(), m.group()) for m in _EXCERPT_WORD_RE.finditer(text.lower())
             if m.group() in terms]
    if not found:
        return opening
    counts = Counter(word for _, word in found)

    offsets = [at for at, _ in found]

    def coverage(start: int, end: int) -> float:
        inside = found[bisect_left(offsets, start):bisect_left(offsets, end)]
        return sum(1.0 / counts[w] for w in
                   {w for at, w in inside if at + len(w) <= end})

    size = limit - _EXCERPT_HEAD_LEN
    last = len(text) - size
    # Windows open at a sentence or line, so an excerpt reads as prose; the
    # final one covers a text whose last sentence is short.
    starts = [m.end() for m in re.finditer(r"[.!?]\s+|\n+", text)
              if _EXCERPT_HEAD_LEN <= m.end() < last] + [last]
    # On a tie the later one: it runs past the matching words, not up to them.
    best = max(starts, key=lambda s: (coverage(s, s + size), s))
    if coverage(best, best + size) <= coverage(0, limit):
        return opening
    tail = "..." if best + size < len(text) else ""
    return f"{text[:_EXCERPT_HEAD_LEN]} ... {text[best:best + size]}{tail}"


def _delivered(artifact, inject_mode: str, query: str) -> tuple[str, int]:
    """The text an agent is given for a hit, and what it costs in tokens."""
    full = _injected_text(artifact, inject_mode)
    text = excerpt(full, query)
    if text == artifact.text:
        return text, artifact.token_count
    from memor.tokencount import count_tokens
    return text, max(1, count_tokens(text))


#: Dense relevance floor, in true cosine (0.44875).
#:
#: **Units.** Every number in the history below was measured on the store's
#: old scale, ``1 - L2``, which the code then called "raw cosine". It was not:
#: for unit vectors ``cos = 1 - (1 - s)^2 / 2``, so the old floor of -0.05 is
#: cosine 0.449, 0.0 was 0.5, -0.1 is 0.395 and -0.2 is 0.28. "A good match
#: scores about 0.05" meant cosine 0.55. The store now reports cosine and this
#: constant is the exact conversion of the chosen -0.05, so the gate admits
#: what it always did; see ``memor.retrieve.similarity``. Whether 0.449 is
#: the right floor is a separate question -- an outside review found required
#: evidence in the dense top four but just under it -- and must be answered
#: with negative cases and a context budget, not by loosening it here.
#:
#: History, on the old scale. This was 0.0, on the reasoning that relevant
#: content scores above zero and noise below. Measured on a real store that
#: margin does not exist, so a floor at 0.0 sat inside the noise band rather
#: than beneath it and rejected genuine matches by hundredths.
#:
#: Swept over ten realistic questions against a 2,403-artifact project, and
#: eight questions the store has no history of at all (cooking, football,
#: physics), which is the check that matters -- a floor exists to keep junk out
#: of the agent's context, not to maximise hits:
#:
#:     floor    relevant answered    irrelevant answered
#:      0.0          5/10                   0/8
#:     -0.05         9/10                   0/8      <- chosen
#:     -0.10        10/10                   1/8
#:     -0.20        10/10                   3/8
#:
#: Those ten were written by hand and turned out to be unrepresentative: they
#: median 31 characters and a top cosine of -0.037, where real logged queries
#: median 100 characters and +0.223. Short invented questions sit far closer to
#: the floor than anything a session actually asks, so a test set made of them
#: exaggerates any change to it.
#:
#: The honest measure is the whole population -- every one of the 3,390 distinct
#: real queries this store has logged, replayed at both floors, no sampling:
#:
#:     floor    queries returning nothing    memories surfaced
#:      0.0          247/3390  (7.3%)              7,223
#:     -0.05         202/3390  (6.0%)              7,469  (+3.4%)
#:
#: 45 queries rescued from returning nothing, 246 extra memories, and still
#: nothing admitted for eight subjects the store has no history of. Real but
#: modest; -0.1 remains where noise starts, so the floor stays here.
DEFAULT_MIN_SIMILARITY = DEFAULT_MIN_COSINE


def apply_budget(hits: list, max_tokens: int, inject_mode: str = "value",
                 query: str = "") -> list:
    """Keep hits in order until the next would exceed ``max_tokens``.

    The first hit is always kept, however large: an answer truncated by the
    renderer beats none. ``max_tokens <= 0`` means no budget.
    """
    if max_tokens <= 0:
        return list(hits)
    kept, running = [], 0
    for h in hits:
        cost = _delivered(h.artifact, inject_mode, query)[1]
        if running + cost > max_tokens and kept:
            break
        kept.append(h)
        running += cost
    return kept


def render_context(hits: list, project: str, status: str,
                   inject_mode: str = "value",
                   query: str = "") -> tuple[str, int, float, str]:
    """The context block an agent is given: ``(text, tokens, top_score, status
    message)``. Shared with anything that must deliver evidence exactly as
    recall does, such as the eval's hand-selected evidence arm."""
    top_score = hits[0].score if hits else 0.0
    delivered = [_delivered(h.artifact, inject_mode, query) for h in hits]
    tokens = sum(cost for _, cost in delivered)
    msg = _status_message(status, project, len(hits), tokens, top_score)
    lines = []
    if hits:
        lines.append(f"## Recalled Memories (project: {project})")
        lines.append("")
        for i, (h, (text, _)) in enumerate(zip(hits, delivered), 1):
            a = h.artifact
            kind_tag = a.meta.get("mem_type", a.kind)
            source_parts = []
            sid = a.meta.get("session_id")
            if sid:
                source_parts.append(f"session {sid[:8]}")
            source_parts.append(_format_timestamp(a.created_at))
            source = ", ".join(source_parts)
            lines.append(f"### {i}. [{kind_tag}] {text}")
            lines.append(f"Source: {source} | score: {h.score:.3f} | ref: {ref_for(a.id)}")
            lines.append("")
    lines.append("---")
    lines.append(msg)
    return "\n".join(lines), tokens, top_score, msg


def _best_of(ranked: list, k: int) -> list:
    """The first ``k``, keeping the share recall reserves for distilled memories."""
    from memor.retrieve.retriever import select_with_memory_lane

    placed = [dataclasses.replace(h, score=-i) for i, h in enumerate(ranked)]
    return [ranked[-int(h.score)] for h in select_with_memory_lane(placed, k)]


def recall(query: str, project: str, db_path: str, *,
           embedder=None, k: int = 8, threshold: float = 0.3,
           max_tokens: int = DEFAULT_MAX_TOKENS,
           min_similarity: float = DEFAULT_MIN_SIMILARITY,
           exclude_ids: set[str] | None = None,
           session_id: str = "", rerank: bool = False) -> RecallResult:
    """``rerank`` reads a wider set of candidates against the query with a
    cross-encoder. It takes about a second, so the per-prompt hook leaves it
    off."""
    t0 = time.perf_counter()

    _use_keys = os.environ.get("MEMOR_LLM_DISTILL", "0").lower() in ("1", "true", "yes")
    _inject_mode = os.environ.get("MEMOR_INJECT_MODE", "value").lower()

    if not Path(db_path).exists():
        ms = (time.perf_counter() - t0) * 1000
        return RecallResult(
            hits_count=0, top_score=0.0, tokens_injected=0,
            latency_ms=ms, status="empty_db",
            status_message=_status_message("empty_db", project, 0, 0, 0.0),
            formatted_context="")

    from memor.store.sqlite_store import SqliteStore
    from memor.retrieve.retriever import Retriever

    if embedder is None:
        # The signature has always advertised this as optional, but the next
        # line dereferenced it, so any caller taking the default got
        # AttributeError: 'NoneType' has no attribute 'dim' rather than a
        # recall. Every in-tree caller happens to pass one; anyone following
        # the signature did not.
        from memor.embed.local import LocalEmbedder

        embedder = LocalEmbedder()

    store = SqliteStore(db_path, dim=embedder.dim)
    from memor.retrieve import rerank as reranker
    rerank = rerank and reranker.available()
    retriever = Retriever(store, embedder, k=max(k, reranker.CANDIDATES) if rerank else k, min_similarity=min_similarity,
                          use_keys=_use_keys)
    # Exclusions travel in the scope, so the store drops them before the top k
    # is taken. Filtering the retriever's output instead, as this once did,
    # left a hole for every excluded hit: a session whose own transcript ranked
    # first got k minus that many results, or none.
    scope = Scope(project=project,
                  exclude_ids=frozenset(exclude_ids) if exclude_ids else None,
                  exclude_session=session_id or None)
    trace = retriever.query(query, scope)

    hits = list(trace.hits)
    # Strict profile may raise the score floor, drop chunks when memories
    # exist, and cap hit count. Default profile is a no-op pass-through.
    from memor.recall_policy import apply_recall_policy
    hits, _policy_meta = apply_recall_policy(hits, threshold=threshold)
    if rerank:
        hits = _best_of(reranker.rerank(query, hits), k)
    hits = apply_budget(hits, max_tokens, _inject_mode, query)
    status = _detect_status(store, project, len(hits)) if hits else "no_hits"
    formatted, tokens, top_score, msg = render_context(hits, project, status, _inject_mode, query)

    ms = (time.perf_counter() - t0) * 1000
    return RecallResult(
        hits_count=len(hits), top_score=top_score, tokens_injected=tokens,
        latency_ms=ms, status=status, status_message=msg,
        formatted_context=formatted,
        hit_ids=[h.artifact.id for h in hits])
