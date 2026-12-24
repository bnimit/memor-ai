"""`memor offload-worth`: is recoverable offloading worth building?

The number decides whether a feature gets built, so the tests concentrate on
the ways it could flatter itself: savings that never recur, retrievals charged
too little, and use of the hidden part going unnoticed.
"""
from __future__ import annotations

import json

import pytest

from memor.compression_worth import CACHE_WRITE_MULTIPLIER, OUTPUT_MULTIPLIER
from memor.eval.offload_worth import (
    CALL_TOKENS,
    MIN_PAYLOADS,
    Group,
    format_report,
    measure,
    split_preview,
    verdict,
)

# Matched by the built-in price table with a 0.1 cache-read ratio.
MODEL = "claude-opus-4-8"
CONTEXT = 50_000


def _prose(marker: str = "") -> str:
    """Varied prose the hook has no safe way to shorten."""
    words = ("river stone garden quiet morning letter window candle harbour "
             "meadow winter orchard lantern whisper copper velvet").split()
    lines = [" ".join(words[(i * k + k) % len(words)] for k in range(1, 14)) + f" {i}"
             for i in range(260)]
    if marker:
        lines[130] = f"the setting is called {marker} here"
    return "\n".join(lines)


def _source() -> str:
    return "\n".join(f"def handler_{i}(request):\n    return process(request, {i})\n"
                     for i in range(200))


def _call(n, name="Bash"):
    return {"type": "assistant", "message": {
        "role": "assistant", "id": f"call{n}", "model": MODEL,
        "content": [{"type": "tool_use", "id": f"t{n}", "name": name, "input": {}}]}}


def _result(n, text, **extra):
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": f"t{n}", "content": text, **extra}]}}


def _reply(n, text="fine"):
    return {"type": "assistant", "message": {
        "role": "assistant", "id": f"reply{n}", "model": MODEL,
        "usage": {"input_tokens": 0, "cache_creation_input_tokens": 0,
                  "cache_read_input_tokens": CONTEXT},
        "content": [{"type": "text", "text": text}]}}


def _write(tmp_path, records, name="s.jsonl"):
    (tmp_path / name).write_text("\n".join(json.dumps(r) for r in records))


def test_saving_is_carried_by_later_requests(tmp_path):
    _write(tmp_path, [_call(1), _result(1, _prose()), _reply(1), _reply(2), _reply(3)])
    m = measure(tmp_path)
    g = m.groups["text"]
    # Written once, then read from cache by the two requests after that.
    assert g.saving == pytest.approx(
        (g.before - g.after) * (CACHE_WRITE_MULTIPLIER + 2 * 0.1))
    assert m.input_bill == pytest.approx(3 * CONTEXT * 0.1)


def test_a_result_nothing_was_sent_after_saves_nothing(tmp_path):
    _write(tmp_path, [_call(1), _result(1, _prose())])
    assert measure(tmp_path).groups["text"].saving == 0


def test_saving_stops_at_compaction(tmp_path):
    boundary = {"type": "system", "subtype": "compact_boundary"}
    _write(tmp_path, [_call(1), _result(1, _prose()), _reply(1), boundary, _reply(2), _reply(3)])
    g = measure(tmp_path).groups["text"]
    assert g.saving == pytest.approx((g.before - g.after) * CACHE_WRITE_MULTIPLIER)


def test_blocks_of_one_response_are_one_request(tmp_path):
    _write(tmp_path, [_call(1), _result(1, _prose()), _reply(1), _reply(1), _reply(1)])
    g = measure(tmp_path).groups["text"]
    assert g.saving == pytest.approx((g.before - g.after) * CACHE_WRITE_MULTIPLIER)


def test_retrieval_is_charged_for_rereading_the_context(tmp_path):
    _write(tmp_path, [_call(1), _result(1, _prose()), _reply(1)])
    g = measure(tmp_path).groups["text"]
    assert g.cost_full == pytest.approx(
        g.before * CACHE_WRITE_MULTIPLIER + CONTEXT * 0.1 + CALL_TOKENS * OUTPUT_MULTIPLIER)
    assert g.cost_slice < g.cost_full


def test_use_of_the_hidden_part_is_noticed(tmp_path):
    _write(tmp_path, [_call(1), _result(1, _prose("max_pool_size")),
                      _reply(1, "I will raise max_pool_size now")])
    g = measure(tmp_path).groups["text"]
    assert g.used == 1
    assert g.net_full == pytest.approx(g.saving - g.cost_full)


@pytest.mark.parametrize("before,between", [
    ("please raise max_pool_size", ""),   # the user had already named it
    ("", "max_pool_size = 5"),            # another result showed it as well
])
def test_a_name_available_elsewhere_is_not_evidence(tmp_path, before, between):
    records = [{"type": "user", "message": {"role": "user", "content": before}},
               _call(1), _result(1, _prose("max_pool_size"))]
    if between:
        records += [_call(2, "Read"), _result(2, between)]
    _write(tmp_path, records + [_reply(1, "raising max_pool_size")])
    assert measure(tmp_path).groups["text"].used == 0


def test_blocks_written_alongside_the_call_are_not_later_use(tmp_path):
    late = _call(1)
    late["message"]["content"] = [{"type": "text", "text": "about max_pool_size"}]
    _write(tmp_path, [_call(1), _result(1, _prose("max_pool_size")), late, _reply(1)])
    assert measure(tmp_path).groups["text"].used == 0


def test_only_payloads_the_hook_leaves_alone_are_candidates(tmp_path):
    log = "\n".join(f"12:00:{i % 60:02d} INFO worker{i % 5}: handled job {i}"
                    for i in range(400))
    _write(tmp_path, [
        _call(1), _result(1, "ok"),
        _call(2), _result(2, log),
        _call(3), _result(3, "<persisted-output>\nOutput too large"),
        _call(4), _result(4, _prose(), is_error=True),
        _call(5, "Read"), _result(5, _prose()),
        _call(6), _result(6, _source()),
        _reply(1),
    ])
    m = measure(tmp_path)
    assert m.bash_payloads == 5
    assert (m.below_threshold, m.already_compressed, m.already_native, m.failed) == (1, 1, 1, 1)
    # Source is kept apart from text: hiding part of it carries a different risk.
    assert {k: g.payloads for k, g in m.groups.items()} == {"source": 1}


def test_resumed_sessions_are_not_counted_twice(tmp_path):
    records = [_call(1), _result(1, _prose()), _reply(1)]
    _write(tmp_path, records, "a.jsonl")
    _write(tmp_path, records, "b.jsonl")
    m = measure(tmp_path)
    assert m.bash_payloads == 1
    assert m.input_bill == pytest.approx(CONTEXT * 0.1)


def test_preview_plus_hidden_is_the_whole_original():
    text = _prose()
    shown, hidden = split_preview(text)
    head, rest = shown.split("\n... [memor:", 1)
    tail = rest.split("] ...\n", 1)[1]
    assert head + hidden + tail == text
    assert split_preview("short") is None


def test_verdicts():
    n = MIN_PAYLOADS
    assert "TOO FEW" in verdict(Group(payloads=n - 1, saving=100))
    assert "NOT WORTH" in verdict(Group(payloads=n, saving=1, used_cost_full=3, used_cost_slice=2))
    assert "ONLY WITH" in verdict(Group(payloads=n, saving=2, used_cost_full=3, used_cost_slice=1))
    assert "LIVE TRIAL" in verdict(Group(payloads=n, saving=5, used_cost_full=3, used_cost_slice=1))


def test_empty_corpus_and_bad_policy(tmp_path):
    assert "No Bash results" in "\n".join(format_report(measure(tmp_path / "missing")))
    with pytest.raises(ValueError):
        measure(tmp_path, threshold=500, preview=500)
