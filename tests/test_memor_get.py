"""memor_get: from a recalled excerpt to the full text and its conversation."""
from __future__ import annotations

import pytest

from memor.lookup import PAGE_CHARS, open_ref, ref_for
from memor.proxy import mcp_retrieve as mcp
from memor.store.sqlite_store import SqliteStore
from memor.types import Artifact

SID = "0b9a7c11-3f7e-4a52-8d1e-5c0e9f2c41ab"


def _art(id, text, kind="session_chunk", project="p", **meta):
    return Artifact(id=id, kind=kind, project=project, source="t", text=text,
                    token_count=1, created_at=1000.0, meta=meta)


def _msg(n, text, sid=SID, **kw):
    return _art(f"{sid}:{n}", text, session_id=sid, ord=n,
                role="user" if n % 2 else "assistant", **kw)


@pytest.fixture
def store(tmp_path):
    s = SqliteStore(str(tmp_path / "m.db"), dim=4)
    s.put = lambda *arts: s.add_artifacts(list(arts), [[0.5] * 4] * len(arts))
    # ord 10 sorts after 9, though "10" < "9" as text
    s.put(*[_msg(n, f"message number {n}") for n in (7, 8, 9, 10, 11, 12)])
    return s


def test_a_message_opens_with_its_neighbours_in_order(store):
    out = open_ref(store, ref_for(f"{SID}:10"))
    shown = [int(w) for w in out.replace("\n", " ").split() if w.isdigit()]
    assert shown == [10, 8, 9, 11, 12]
    assert SID in out
    assert f"ref: {ref_for(f'{SID}:9')}" in out


def test_around_zero_is_the_text_alone(store):
    out = open_ref(store, f"{SID}:10", around=0)
    assert "message number 10" in out and "message number 9" not in out


def test_neighbours_stay_inside_the_session_and_project(store):
    store.put(_msg(11, "other session", sid="x" + SID), _msg(13, "elsewhere", project="q"))
    out = open_ref(store, f"{SID}:12", around=20)
    assert "message number 7" in out
    assert "other session" not in out and "elsewhere" not in out


@pytest.mark.parametrize("copied", ["ref: {}", "`{}`", "[{}]", " {} "])
def test_a_ref_survives_how_a_model_copies_it(store, copied):
    assert "message number 9" in open_ref(store, copied.format(ref_for(f"{SID}:9")), around=0)


def test_refs_tell_apart_sessions_that_start_alike(store):
    a = "rollout-2026-01-05T10-00-00-0190aaaa-0000-7000-8000-00000000aaaa"
    b = "rollout-2026-01-05T10-00-00-0190aaaa-0000-7000-8000-00000000bbbb"
    store.put(_msg(1, "first", sid=a), _msg(1, "second", sid=b))
    assert "first" in open_ref(store, ref_for(f"{a}:1"))
    assert "second" in open_ref(store, ref_for(f"{b}:1"))


def test_an_ambiguous_ref_lists_the_full_ids(store):
    store.put(_msg(9, "twin", sid="twin-" + SID[-8:]))
    out = open_ref(store, ref_for(f"{SID}:9"))
    assert f"{SID}:9" in out and "twin-" in out and "message number 9" not in out


@pytest.mark.parametrize("ref", ["nope", ":9", "9", "zzzzzzzz:9", "%:9"])
def test_an_unknown_ref_says_so(store, ref):
    assert "nothing stored" in open_ref(store, ref)


def test_a_long_text_is_read_in_pages(store):
    text = "".join(f"{i:07d} " for i in range(2500))
    store.put(_msg(20, text))
    first = open_ref(store, f"{SID}:20", around=0)
    assert f"offset={PAGE_CHARS}" in first
    pages = [open_ref(store, f"{SID}:20", offset=o).split("\n\n", 1)[1].split("\n\n[char")[0]
             for o in range(0, len(text), PAGE_CHARS)]
    assert "".join(p.ljust(PAGE_CHARS) for p in pages).split() == text.split()
    assert "past its end" in open_ref(store, f"{SID}:20", offset=10**6)


def test_a_memory_leads_back_to_its_conversation(store):
    store.put(_art(f"mem:{SID}:deadbeef", "message number 9", kind="memory",
                   session_id=SID, mem_type="decision"))
    store.add_edge(f"mem:{SID}:deadbeef", f"{SID}:9", "derived_from")
    out = open_ref(store, ref_for(f"mem:{SID}:deadbeef"))
    assert out.count("message number 9") == 1, "the source is the same text"
    assert "message number 8" in out and "message number 10" in out


def test_a_memory_made_from_many_messages_lists_the_closest_first(store):
    store.put(_msg(30, "we compared argon2 against bcrypt for password hashing"),
              _art(f"mem:{SID}:cafef00d", "Password hashing uses argon2", kind="memory",
                   session_id=SID, mem_type="decision"))
    for n in (7, 8, 30):
        store.add_edge(f"mem:{SID}:cafef00d", f"{SID}:{n}", "derived_from")
    made_from = open_ref(store, f"mem:{SID}:cafef00d").split("## Made from")[1]
    assert made_from.index("bcrypt") < made_from.index("message number 7")


def test_a_replaced_memory_names_its_replacement(store):
    old, new = f"mem:{SID}:00000001", f"mem:{SID}:00000002"
    store.put(_art(old, "uses bcrypt", kind="memory"), _art(new, "uses argon2", kind="memory"))
    store.add_dispute(old, new)
    assert f"contradict this: ref: {ref_for(new)}" in open_ref(store, old)
    store.deactivate(old, superseded_by=new)
    assert f"Replaced by ref: {ref_for(new)}" in open_ref(store, old)


def test_the_tool_opens_the_ref_that_recall_printed(store):
    from memor.recall import render_context
    from memor.types import Hit

    text = "Long preamble. " * 100 + "The fix was to pin the version."
    art = _msg(40, text)
    store.put(art)
    out, *_ = render_context([Hit(art, 1.0, {})], "p", "ok")
    ref = out.split("ref: ")[1].split("\n")[0]
    assert "pin the version" not in out
    got = mcp.handle_tools_call("memor_get", {"ref": ref, "around": "bad"}, store)
    assert "pin the version" in got["content"][0]["text"]
    assert mcp.handle_tools_call("memor_get", {}, store)["isError"] is True


def test_the_proxy_does_not_shorten_what_was_asked_for_in_full(store):
    from memor.proxy.pipeline import run_pipeline

    log = "\n".join(f"tests/test_{i}.py ........ [ {i % 100}%]" for i in range(400))

    def shortened(tool):
        body = {"messages": [
            {"role": "assistant", "content": [
                {"type": "tool_use", "id": "t", "name": tool, "input": {}}]},
            {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "t", "content": log}]}]}
        return "memor:ccr" in str(run_pipeline("anthropic", body, store).body)
    assert shortened("Bash") is True
    assert shortened("mcp__memor_retrieve__memor_retrieve") is False
    assert shortened("mcp__memor_retrieve__memor_get") is False
