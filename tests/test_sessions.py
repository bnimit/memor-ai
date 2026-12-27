"""Listing, searching within and digesting sessions."""
from __future__ import annotations

import time
from datetime import datetime

import pytest

from memor.proxy.mcp_retrieve import handle_tools_call
from memor.sessions import browse, parse_when
from memor.store.sqlite_store import SqliteStore
from memor.types import Artifact

DAY = 86400
OLD, NEW = "0aaa1111-0000-4000-8000-00000000old1", "0bbb2222-0000-4000-8000-00000000new2"


def _at(day):
    return datetime(2026, 12, day, 12).timestamp()


@pytest.fixture
def store(tmp_path):
    s = SqliteStore(str(tmp_path / "m.db"), dim=2)
    says = {
        (OLD, "app", "claude_code", 1): [
            ("user", "Why is checkout slow for large carts?"),
            ("assistant", "The checkout handler loads every cart line separately from postgres."),
            ("assistant", "Tests pass now, checkout loads cart lines in one postgres query."),
            ("user", "Great, ship it at 100% rollout."),
            ("assistant", "Done, merged and deployed.")],
        (NEW, "infra", "codex", 10): [
            ("assistant", "Hello."), ("user", "Move the runners to arm64.")]}
    arts = [Artifact(f"{sid}:{i}", "session_chunk", project, source, text, 9, _at(day) + i,
                     {"session_id": sid, "role": role, "ord": i})
            for (sid, project, source, day), turns in says.items()
            for i, (role, text) in enumerate(turns)]
    arts.append(Artifact(f"mem:{OLD}:x", "memory", "app", "distill", "Batch cart line loads.", 5,
                         _at(1), {"session_id": OLD, "mem_type": "lesson"}))
    s.add_artifacts(arts, [[1.0, float(i)] for i in range(len(arts))])
    return s


def test_sessions_are_listed_newest_first_with_what_they_opened_with(store):
    text = browse(store)
    assert text.startswith("2 sessions, newest first:")
    assert text.index(NEW) < text.index(OLD)
    assert "Move the runners" in text and "Why is checkout slow" in text
    assert "(showing 1)" in browse(store, limit=1)


@pytest.mark.parametrize("only,sid", [
    ({"project": "app"}, OLD), ({"agent": "claude"}, OLD), ({"agent": "codex"}, NEW),
    ({"since": "2026-12-05"}, NEW), ({"until": "2026-12-01"}, OLD), ({"find": "ONE postgres"}, OLD),
    ({"find": "100%"}, OLD)])
def test_the_list_can_be_narrowed(store, only, sid):
    text = browse(store, **only)
    assert text.startswith("1 session,") and sid in text


def test_nothing_found_says_where_to_look(store):
    assert "app" in browse(store, project="typo") and "infra" in browse(store, project="typo")
    assert "not a date" in browse(store, since="last week")
    assert "no stored session matches" in browse(store, session="deadbeef99")


def test_a_digest_has_the_ask_what_was_kept_and_the_end(store):
    text = browse(store, session=OLD[:8])
    order = [text.index(part) for part in (
        "Opened with", "Why is checkout slow", "Remembered from it", "Batch cart line loads",
        "Along the way", "Ended with", "ship it", "Done, merged")]
    assert order == sorted(order)
    # A session needs only one of its ends, and a ref will do.
    assert browse(store, session=OLD[-8:]) == browse(store, session=f"ref: {OLD[-8:]}:3") == text


def test_exact_wording_is_found_within_one_session(store):
    text = browse(store, session=OLD, find="Cart Line")
    assert "in 2 of 5 messages" in text and text.count("ref: ") == 2
    assert "does not appear in the 5" in browse(store, session=OLD, find="arm64")


def test_dates_and_ages():
    assert parse_when("") is None
    assert abs(parse_when("2d") - (time.time() - 2 * DAY)) < 5
    assert parse_when("2026-12-01", end=True) - parse_when("2026-12-01") == DAY


def test_the_tool_takes_whatever_the_model_sends(store):
    def call(**args):
        return handle_tools_call("memor_sessions", args, store)["content"][0]["text"]
    assert call(limit="1", project=None).startswith("2 sessions")
    assert "Opened with" in call(session=NEW)
