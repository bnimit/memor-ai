from __future__ import annotations
import os
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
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


def _injected_token_count(artifact) -> int:
    """Token cost of the text actually injected (after 600-char truncation)."""
    if len(artifact.text) <= _TEXT_TRUNCATE_LEN:
        return artifact.token_count
    from memor.tokencount import count_tokens
    return max(1, count_tokens(artifact.text[:_TEXT_TRUNCATE_LEN]))


def _injected_text(artifact, inject_mode: str) -> str:
    if inject_mode == "fact":
        return artifact.meta.get("fact") or artifact.text
    return artifact.text


def _injected_token_count_text(text: str, artifact) -> int:
    if text == artifact.text and len(artifact.text) <= _TEXT_TRUNCATE_LEN:
        return artifact.token_count
    from memor.tokencount import count_tokens
    return max(1, count_tokens(text[:_TEXT_TRUNCATE_LEN]))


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


def apply_budget(hits: list, max_tokens: int, inject_mode: str = "value") -> list:
    """Keep hits in order until the next would exceed ``max_tokens``.

    The first hit is always kept, however large: an answer truncated by the
    renderer beats none. ``max_tokens <= 0`` means no budget.
    """
    if max_tokens <= 0:
        return list(hits)
    kept, running = [], 0
    for h in hits:
        cost = _injected_token_count_text(_injected_text(h.artifact, inject_mode), h.artifact)
        if running + cost > max_tokens and kept:
            break
        kept.append(h)
        running += cost
    return kept


def render_context(hits: list, project: str, status: str,
                   inject_mode: str = "value") -> tuple[str, int, float, str]:
    """The context block an agent is given: ``(text, tokens, top_score, status
    message)``. Shared with anything that must deliver evidence exactly as
    recall does, such as the eval's hand-selected evidence arm."""
    top_score = hits[0].score if hits else 0.0
    tokens = sum(_injected_token_count_text(_injected_text(h.artifact, inject_mode), h.artifact)
                 for h in hits)
    msg = _status_message(status, project, len(hits), tokens, top_score)
    lines = []
    if hits:
        lines.append(f"## Recalled Memories (project: {project})")
        lines.append("")
        for i, h in enumerate(hits, 1):
            a = h.artifact
            kind_tag = a.meta.get("mem_type", a.kind)
            raw_text = _injected_text(a, inject_mode)
            text = raw_text if len(raw_text) <= _TEXT_TRUNCATE_LEN else raw_text[:_TEXT_TRUNCATE_LEN] + "..."
            source_parts = []
            sid = a.meta.get("session_id")
            if sid:
                source_parts.append(f"session {sid[:8]}")
            source_parts.append(_format_timestamp(a.created_at))
            source = ", ".join(source_parts)
            lines.append(f"### {i}. [{kind_tag}] {text}")
            lines.append(f"Source: {source} | score: {h.score:.3f}")
            lines.append("")
    lines.append("---")
    lines.append(msg)
    return "\n".join(lines), tokens, top_score, msg


def recall(query: str, project: str, db_path: str, *,
           embedder=None, k: int = 8, threshold: float = 0.3,
           max_tokens: int = DEFAULT_MAX_TOKENS,
           min_similarity: float = DEFAULT_MIN_SIMILARITY,
           exclude_ids: set[str] | None = None,
           session_id: str = "") -> RecallResult:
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
    retriever = Retriever(store, embedder, k=k, min_similarity=min_similarity,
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
    hits = apply_budget(hits, max_tokens, _inject_mode)
    status = _detect_status(store, project, len(hits)) if hits else "no_hits"
    formatted, tokens, top_score, msg = render_context(hits, project, status, _inject_mode)

    ms = (time.perf_counter() - t0) * 1000
    return RecallResult(
        hits_count=len(hits), top_score=top_score, tokens_injected=tokens,
        latency_ms=ms, status=status, status_message=msg,
        formatted_context=formatted,
        hit_ids=[h.artifact.id for h in hits])
