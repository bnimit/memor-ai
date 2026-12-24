"""Would keeping a preview and storing the original pay? Measured before building.

The PostToolUse hook declines source code and most plain text, because it has
no way to give back what it drops. Strands' harness takes the other route: a
tool result over 1,500 tokens is stored whole and replaced by a 750-token
head-and-tail preview with a reference the model can fetch. This replays that
policy over real sessions, on the payloads memor's hook leaves alone today.

Nothing here rewrites a payload. It answers whether the feature is worth
building, so it charges the costs that make offloading lose:

* **Savings recur, and are mostly cache reads.** A result is written to the
  prompt cache once and re-read by every later request until the session ends
  or compacts. A result nothing was sent after saves nothing.
* **A retrieval is an extra request.** It brings tokens back, costs a tool
  call, and makes the model re-read its whole context once more. In a long
  session that last term is the largest, and counting only the returned tokens
  would hide it.

The unknown is how often the model would retrieve. It is reported two ways
that do not depend on guessing: the *break-even* rate, above which offloading
loses, and the share of payloads whose hidden middle the agent demonstrably
used (it later wrote a distinctive name that it could only have read there).
That share is a floor: an agent can act on a line without quoting it, and can
fetch one it turns out not to need.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from memor.compression_worth import (
    CACHE_READ_MULTIPLIER,
    CACHE_WRITE_MULTIPLIER,
    OUTPUT_MULTIPLIER,
)
from memor.eval.hook_worth import DEFAULT_SESSION_LIMIT, _flatten, _recent_sessions

#: Strands' shipped defaults (``context_manager="auto"``).
THRESHOLD_TOKENS = 1_500
PREVIEW_TOKENS = 750
HEAD_SHARE = 0.6
_CHARS_PER_TOKEN = 4

#: What a searched or line-ranged retrieval returns, against the whole original
#: that ``memor_retrieve`` returns today.
SLICE_TOKENS = 1_000
#: Output tokens to emit one retrieval call.
CALL_TOKENS = 80

#: Fewer payloads than this and no verdict is printed.
MIN_PAYLOADS = 30

#: Claude Code already offloads very large results itself.
_NATIVE_OFFLOAD = "<persisted-output>"

_WORD = re.compile(r"[A-Za-z_][\w./-]{5,}")
_DISTINCTIVE = re.compile(r"\d|[_./]|[a-z][A-Z]")


def _terms(text: str) -> set[str]:
    """Names specific enough that writing one implies having read it."""
    words = (w.rstrip("./-") for w in _WORD.findall(text))
    return {w for w in words if len(w) >= 6 and _DISTINCTIVE.search(w)}


def split_preview(text: str, preview_tokens: int = PREVIEW_TOKENS) -> tuple[str, str] | None:
    """(what the model would see, what it would not), or None if it all fits."""
    budget = preview_tokens * _CHARS_PER_TOKEN
    if len(text) <= budget:
        return None
    head_end = int(budget * HEAD_SHARE)
    tail_start = len(text) - (budget - head_end)
    # Cut at line breaks where one is near, so no line is shown half.
    cut = text.rfind("\n", head_end // 2, head_end)
    head_end = cut + 1 if cut >= 0 else head_end
    cut = text.find("\n", tail_start, tail_start + (len(text) - tail_start) // 2)
    tail_start = cut + 1 if cut >= 0 else tail_start
    hidden = text[head_end:tail_start]
    marker = (f"\n... [memor: {hidden.count(chr(10)) + 1} lines stored, not shown; "
              f"fetch with memor_retrieve id={'0' * 32}] ...\n")
    return text[:head_end] + marker + text[tail_start:], hidden


@dataclass
class _Candidate:
    kind: str
    before: int
    after: int
    #: Distinctive names found only in the part that would be hidden.
    hidden_terms: set[str]
    #: The assistant message that made the call; its other blocks were written
    #: before the result came back.
    origin: str
    requests_after: int = 0
    context: int = 0
    read_rate: float = CACHE_READ_MULTIPLIER
    used: bool = False

    @property
    def _carry(self) -> float:
        """Cost of holding one token: written once, then re-read."""
        if not self.requests_after:
            return 0.0
        return CACHE_WRITE_MULTIPLIER + self.read_rate * (self.requests_after - 1)

    @property
    def saving(self) -> float:
        return (self.before - self.after) * self._carry

    def retrieval_cost(self, returned: int) -> float:
        if not self.requests_after:
            return 0.0
        return (min(returned, self.before) * self._carry
                + self.context * self.read_rate
                + CALL_TOKENS * OUTPUT_MULTIPLIER)


@dataclass
class Group:
    """Payloads of one kind. Costs are in uncached-input-token equivalents."""

    payloads: int = 0
    before: int = 0
    after: int = 0
    saving: float = 0.0
    cost_full: float = 0.0
    cost_slice: float = 0.0
    used: int = 0
    used_cost_full: float = 0.0
    used_cost_slice: float = 0.0

    def add(self, c: _Candidate) -> None:
        full, part = c.retrieval_cost(c.before), c.retrieval_cost(SLICE_TOKENS)
        self.payloads += 1
        self.before += c.before
        self.after += c.after
        self.saving += c.saving
        self.cost_full += full
        self.cost_slice += part
        if c.used:
            self.used += 1
            self.used_cost_full += full
            self.used_cost_slice += part

    @property
    def used_rate(self) -> float:
        return self.used / self.payloads if self.payloads else 0.0

    @property
    def break_even_full(self) -> float:
        return self.saving / self.cost_full if self.cost_full else 0.0

    @property
    def break_even_slice(self) -> float:
        return self.saving / self.cost_slice if self.cost_slice else 0.0

    @property
    def net_full(self) -> float:
        return self.saving - self.used_cost_full

    @property
    def net_slice(self) -> float:
        return self.saving - self.used_cost_slice


@dataclass
class OffloadMeasurement:
    sessions: int = 0
    threshold: int = THRESHOLD_TOKENS
    preview: int = PREVIEW_TOKENS
    #: Every Bash result, of any size: the denominator.
    bash_payloads: int = 0
    bash_tokens: int = 0
    #: Input-side bill of every request scanned, same unit as the savings.
    input_bill: float = 0.0
    below_threshold: int = 0
    already_compressed: int = 0
    already_native: int = 0
    failed: int = 0
    groups: dict[str, Group] = field(default_factory=dict)


def _hook_declines(text: str) -> bool:
    from memor.posttool_compress import build_response

    return not build_response({
        "tool_name": "Bash",
        "tool_response": {"stdout": text, "stderr": "",
                          "interrupted": False, "isImage": False},
    })


def _classify(m: OffloadMeasurement, block: dict, text: str, seen: set[str],
              origin: str) -> _Candidate | None:
    """The payload as an offload candidate, or None with the reason counted."""
    from memor.compress.detect import looks_like_source
    from memor.tokencount import count_tokens

    tokens = count_tokens(text)
    m.bash_payloads += 1
    m.bash_tokens += tokens
    if text.lstrip().startswith(_NATIVE_OFFLOAD):
        m.already_native += 1
        return None
    if tokens <= m.threshold:
        m.below_threshold += 1
        return None
    # The hook passes failures whole, and an offloader should too.
    if block.get("is_error"):
        m.failed += 1
        return None
    if not _hook_declines(text):
        m.already_compressed += 1
        return None
    split = split_preview(text, m.preview)
    if split is None:
        return None
    shown, hidden = split
    after = count_tokens(shown)
    if after >= tokens:
        return None
    return _Candidate(
        kind="source" if looks_like_source(text) else "text",
        before=tokens, after=after, origin=origin,
        hidden_terms=_terms(hidden) - _terms(shown) - seen,
    )


def _is_compaction(record: dict) -> bool:
    return bool(record.get("isCompactSummary")) or record.get("subtype") == "compact_boundary"


def _replay(records: list[dict], m: OffloadMeasurement, done_calls: set[str],
            done_requests: set[str], pricer) -> list[_Candidate]:
    """Walk one conversation in order, tracking each candidate until it leaves."""
    calls: dict[str, tuple[str, str]] = {}
    seen: set[str] = set()
    live: list[_Candidate] = []
    finished: list[_Candidate] = []

    for n, record in enumerate(records):
        if _is_compaction(record):
            finished += live
            live = []
        message = record.get("message")
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        blocks = content if isinstance(content, list) else [{"type": "text", "text": content}]
        blocks = [b for b in blocks if isinstance(b, dict)]

        if message.get("role") == "assistant" or record.get("type") == "assistant":
            # One response is logged as one record per block, all carrying the
            # same id and the same usage.
            request = str(message.get("id") or f"record-{id(records)}-{n}")
            usage = message.get("usage")
            if isinstance(usage, dict) and request not in done_requests:
                done_requests.add(request)
                fresh, write, read = (int(usage.get(k) or 0) for k in (
                    "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
                price = pricer(message.get("model"))
                rate = (price.cache_read_per_m / price.input_per_m
                        if price and price.input_per_m else CACHE_READ_MULTIPLIER)
                m.input_bill += fresh + write * CACHE_WRITE_MULTIPLIER + read * rate
                for c in live:
                    if c.origin == request:
                        continue
                    if not c.requests_after:
                        c.context, c.read_rate = fresh + write + read, rate
                    c.requests_after += 1
            wrote: set[str] = set()
            for b in blocks:
                if b.get("type") == "tool_use":
                    calls[b.get("id")] = (b.get("name") or "", request)
                    wrote |= _terms(json.dumps(b.get("input") or {}, ensure_ascii=False)
                                    .replace("\\n", "\n"))
                else:
                    wrote |= _terms(str(b.get("text") or b.get("thinking") or ""))
            for c in live:
                if c.origin != request and not c.used and c.hidden_terms & wrote:
                    c.used = True
            seen |= wrote
            continue

        for b in blocks:
            is_result = b.get("type") == "tool_result"
            text = _flatten(b.get("content")) if is_result else str(b.get("text") or "")
            candidate = None
            if is_result:
                call = b.get("tool_use_id")
                name, origin = calls.get(call, ("", ""))
                # Resumed sessions copy earlier records into a new file.
                if name == "Bash" and text and call not in done_calls:
                    done_calls.add(call)
                    candidate = _classify(m, b, text, seen, origin)
            terms = _terms(text)
            # Shown again elsewhere: later use no longer proves the hidden copy.
            for c in live:
                c.hidden_terms -= terms
            seen |= terms
            if candidate:
                live.append(candidate)
    return finished + live


def measure(session_dir: Path | None = None, limit: int = DEFAULT_SESSION_LIMIT,
            threshold: int = THRESHOLD_TOKENS,
            preview: int = PREVIEW_TOKENS) -> OffloadMeasurement:
    if preview >= threshold:
        raise ValueError("the preview must be smaller than the threshold")
    from memor.pricing import Pricer

    if session_dir is None:
        session_dir = Path.home() / ".claude" / "projects"
    m = OffloadMeasurement(threshold=threshold, preview=preview)
    if not session_dir.exists():
        return m

    pricer = Pricer()
    done_calls: set[str] = set()
    done_requests: set[str] = set()
    for path in _recent_sessions(session_dir, limit):
        try:
            lines = path.read_text(errors="replace").split("\n")
        except OSError:
            continue
        m.sessions += 1
        # A subagent has its own context, even when logged in the same file.
        chains: dict[bool, list[dict]] = {False: [], True: []}
        for line in lines:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict):
                chains[bool(record.get("isSidechain"))].append(record)
        for records in chains.values():
            for c in _replay(records, m, done_calls, done_requests, pricer):
                m.groups.setdefault(c.kind, Group()).add(c)
    return m


def verdict(g: Group) -> str:
    if g.payloads < MIN_PAYLOADS:
        return f"TOO FEW PAYLOADS to judge ({g.payloads}, need {MIN_PAYLOADS})"
    if g.net_slice <= 0:
        return "NOT WORTH BUILDING: known use alone costs more than it saves"
    if g.net_full <= 0:
        return "ONLY WITH SEARCHABLE RETRIEVAL: whole-blob retrieval loses"
    return "WORTH A LIVE TRIAL: saves after charging for known use"


_LABELS = {"text": "PLAIN TEXT AND OTHER OUTPUT",
           "source": "SOURCE CODE (riskier: an agent may edit from a partial view)"}


def format_report(m: OffloadMeasurement) -> list[str]:
    lines = ["memor offload-worth — would a preview plus a stored original pay?",
             "=" * 66]
    if not m.bash_payloads:
        return lines + ["No Bash results found in recent sessions."]
    lines += [
        f"scanned {m.sessions} sessions, {m.bash_payloads:,} Bash results "
        f"({m.bash_tokens:,} tokens)",
        f"policy: over {m.threshold:,} tokens, keep a {m.preview:,}-token preview",
        "",
        "Not candidates:",
        f"  {m.below_threshold:>6,}  at or under the threshold",
        f"  {m.already_compressed:>6,}  memor's hook already compresses",
        f"  {m.already_native:>6,}  Claude Code already offloaded",
        f"  {m.failed:>6,}  failed commands, always shown whole",
    ]
    if not m.groups:
        return lines + ["", "No candidates left: nothing for offloading to save."]
    for kind in ("text", "source"):
        g = m.groups.get(kind)
        if not g:
            continue

        def bill(value: float) -> str:
            share = f" ({value / m.input_bill:+.2%} of input bill)" if m.input_bill else ""
            return f"{value:>+12,.0f}{share}"

        lines += [
            "", _LABELS[kind],
            f"  {g.payloads:,} payloads, {g.before:,} -> {g.after:,} tokens "
            f"({(g.before - g.after) / m.bash_tokens:.1%} of all Bash output)",
            f"  saving if nothing is ever retrieved   {bill(g.saving)}",
            f"  net, whole original fetched when used {bill(g.net_full)}",
            f"  net, ~{SLICE_TOKENS:,} tokens fetched when used  {bill(g.net_slice)}",
            f"  hidden part demonstrably used: {g.used_rate:.1%} of payloads (a floor)",
            f"  break-even retrieval rate: {g.break_even_full:.1%} whole, "
            f"{g.break_even_slice:.1%} searched",
            f"  {verdict(g)}",
        ]
    lines += [
        "",
        "Savings and costs are in uncached-input-token equivalents, summed over",
        "every later request until the session ended or compacted. Output tokens",
        "are not in the input bill. This is a replay: it cannot show how often a",
        "model would really retrieve, or whether its work would get worse.",
    ]
    return lines


def report(session_dir: Path | None = None, limit: int = DEFAULT_SESSION_LIMIT,
           threshold: int = THRESHOLD_TOKENS, preview: int = PREVIEW_TOKENS) -> list[str]:
    return format_report(measure(session_dir, limit, threshold, preview))
