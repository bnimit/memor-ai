"""Kimi Code's session format. Record shapes copied from Kimi Code 2.9.1."""
from __future__ import annotations

import json

from memor.daemon import _session_id_for
from memor.feedback import stamped_turns_from_kimi
from memor.ingest.kimi import parse_wire, scan_kimi_code_sessions
from memor.ingest.sources import scan_all_sources

ASK = "Why does the deploy to staging time out every time we run it from CI?"
REPLY = "The root cause is the readiness probe: it hits port 8080 but the server listens on 9090."


def _user(text, t=1_700_000_000_000, origin="user", parts=()):
    return {"type": "context.append_message", "agentId": "main", "time": t, "message": {
        "role": "user", "toolCalls": [], "origin": {"kind": origin},
        "content": [{"type": "text", "text": text}, *parts]}}


def _event(t=1_700_000_005_000, **event):
    return {"type": "context.append_loop_event", "agentId": "main", "event": event, "time": t}


def _reply(text, **kw):
    return _event(type="content.part", part={"type": "text", "text": text}, **kw)


def _session(root, records, sid="session_1", state=None):
    main = root / "sessions" / "wd_app_1" / sid / "agents" / "main"
    main.mkdir(parents=True)
    wire = main / "wire.jsonl"
    # ensure_ascii off, as JavaScript writes it
    wire.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n")
    (main.parent.parent / "state.json").write_text(
        json.dumps({"cwd": str(root / "app"), **(state or {})}))
    return wire


def test_both_sides_of_the_conversation_are_kept_and_dated(tmp_path):
    wire = _session(tmp_path, [
        {"type": "metadata", "protocol_version": "1.5"},
        {"type": "turn.prompt", "input": [{"type": "text", "text": ASK}], "time": 1},
        _user(ASK),
        _event(type="content.part", part={"type": "think", "think": "Let me look at it"}),
        _reply(REPLY)])
    arts = parse_wire(wire, "app")
    assert [(a.id, a.meta["role"], a.text, a.created_at) for a in arts] == [
        ("session_1:2", "user", ASK, 1_700_000_000.0),
        ("session_1:4", "assistant", REPLY, 1_700_000_005.0)]


def test_recalled_memories_and_reminders_are_not_learned_again(tmp_path):
    """Kimi stores hook output inside the user's own message."""
    memory = {"type": "text", "meta": {"source": "user prompt submit hook"},
              "text": '<hook_result hook_event="UserPromptSubmit">\nWe decided on argon2\n</hook_result>'}
    unmarked = {"type": "text", "text": memory["text"]}
    wire = _session(tmp_path, [
        _user(ASK, parts=[memory, unmarked]),
        _user("Auto permission mode is active, so decide and continue.", origin="injection"),
        _user("Summary of the conversation so far: we fixed it.", origin="compaction_summary")])
    assert [a.text for a in parse_wire(wire, "app")] == [ASK]


def test_answers_to_a_question_box_are_kept(tmp_path):
    def asked(call, output):
        return [_event(type="tool.call", name="AskUserQuestion", toolCallId=call, args={}),
                _event(type="tool.result", toolCallId=call, result={"output": output})]
    wire = _session(tmp_path, [
        *asked("a", json.dumps({"answers": {"Which database should we use?": "Postgres"}})),
        *asked("b", json.dumps({"answers": {}, "note": "User dismissed the question"})),
        *asked("c", "task_id: 1\nstatus: running"),
        _event(type="tool.result", toolCallId="d", result={"output": '{"answers": {"x": "y"}}'})])
    (art,) = parse_wire(wire, "app", filter_noise=False)
    assert art.meta["role"] == "user"
    assert "Which database should we use?" in art.text and "Postgres" in art.text


def test_a_fork_keeps_only_what_it_added(tmp_path):
    wire = _session(tmp_path, [_user(ASK), _reply(REPLY), {"type": "forked", "agentId": "main"},
                               _user("Now try the other approach, with a startup probe instead.")])
    assert [a.id for a in parse_wire(wire, "app")] == ["session_1:3"]


def test_damaged_and_unexpected_records_cost_only_themselves(tmp_path):
    odd = REPLY + "\u2028" + "And it was renamed last week."
    wire = _session(tmp_path, [_user(ASK), [], {"type": "context.append_message", "message": 3},
                               _event(type="content.part", part=None), _reply(odd)])
    wire.write_text(wire.read_text() + '{"type": "context.app')
    assert [a.text for a in parse_wire(wire, "app")] == [ASK, odd]


def test_a_session_copied_from_kimi_cli_is_read_once(tmp_path):
    original = tmp_path / "old" / "session"
    imported = {"custom": {"imported_from_kimi_cli": True,
                           "kimi_cli_source_path": str(original)}}
    # Imported replies are whole messages rather than events.
    reply = {"type": "context.append_message", "time": 5, "message": {
        "role": "assistant", "content": [{"type": "text", "text": REPLY}]}}
    wire = _session(tmp_path, [_user(ASK), reply], sid="ses_1", state=imported)
    assert [s for _, _, s in scan_kimi_code_sessions(tmp_path / "sessions")] == ["ses_1"]
    assert [a.text for a in parse_wire(wire, "app")] == [ASK, REPLY]
    original.mkdir(parents=True)
    (original / "wire.jsonl").write_text("")
    assert scan_kimi_code_sessions(tmp_path / "sessions") == []


def test_the_scan_names_the_project_and_the_session(tmp_path):
    wire = _session(tmp_path, [_user(ASK)])
    sub = wire.parent.parent / "sub-1"
    sub.mkdir()
    (sub / "wire.jsonl").write_text(wire.read_text())
    (unit,) = scan_all_sources(kimi_code_sessions_dir=tmp_path / "sessions")
    assert (unit.agent, unit.project) == ("kimi", "app")
    # Recall logs Kimi's own id; "main" here would leave every recall ungraded.
    assert _session_id_for(unit) == "session_1" == unit.parse()[0].meta["session_id"]


def test_the_feedback_loop_reads_the_same_turns(tmp_path):
    wire = _session(tmp_path, [_user(ASK), _reply("Part one."), _reply("Part two.")])
    assert stamped_turns_from_kimi(wire) == [
        (1_700_000_000.0, "user", ASK.lower()),
        (1_700_000_005.0, "assistant", "part one. part two.")]
