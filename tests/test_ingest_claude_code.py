import json
from pathlib import Path
from memor.ingest.claude_code import parse_transcript

def test_parse_transcript_yields_chunks():
    f = Path(__file__).parent / "fixtures" / "sample.jsonl"
    arts = parse_transcript(f, project="stablex", filter_noise=False)
    assert len(arts) == 2
    assert all(a.kind == "session_chunk" and a.project == "stablex" for a in arts)
    assert "auth refresh loop" in arts[0].text
    assert "401" in arts[1].text
    assert arts[0].created_at < arts[1].created_at
    assert arts[0].meta["session_id"] == arts[1].meta["session_id"]  # same file = same session


def _write(tmp_path, *lines):
    p = tmp_path / "s1.jsonl"
    p.write_text("\n".join(x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)
                           for x in lines), encoding="utf-8")
    return p


def _user(text, ts="2026-12-01T10:00:00Z"):
    return {"type": "user", "timestamp": ts, "message": {"role": "user", "content": text}}


def _ask(tool_id):
    return {"type": "assistant", "timestamp": "2026-12-01T10:00:00Z", "message": {
        "role": "assistant", "content": [
            {"type": "tool_use", "id": tool_id, "name": "AskUserQuestion", "input": {}}]}}


def _result(tool_id, result):
    return {"type": "user", "timestamp": "2026-12-01T10:00:01Z", "toolUseResult": result,
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tool_id, "content": "raw tool output"}]}}


def test_question_box_answers_are_the_users_words(tmp_path):
    p = _write(tmp_path, _ask("q"), _result("q", {"answers": {
        "Which database for the ledger?": "Postgres", "Which regions?": ["eu", "us"]}}),
        _ask("dismissed"), _result("dismissed", "User declined"),
        # Another tool's result that happens to carry an `answers` field.
        _result("other", {"answers": {"Is this a question box, or not?": "it is not one"}}))
    arts = parse_transcript(p, project="p")
    assert [(a.id, a.meta["role"]) for a in arts] == [("s1:1", "user")]
    assert "Which database for the ledger?" in arts[0].text
    assert "Postgres" in arts[0].text and "eu, us" in arts[0].text


def test_prompts_queued_while_working_are_kept(tmp_path):
    def queued(prompt, mode="prompt", **extra):
        return {"type": "attachment", "timestamp": "2026-12-01T10:00:00Z", "attachment": {
            "type": "queued_command", "commandMode": mode, "prompt": prompt, **extra}}
    p = _write(tmp_path,
        queued("never write migrations by hand, always generate them with alembic"),
        queued([{"type": "text", "text": "and keep the clouds on their own separate layer please"}],
               origin={"kind": "human"}),
        queued("a background task you started has completed with exit code 0", mode="task-notification"),
        queued("a report handed back by another agent, not the user at all", origin={"kind": "peer"}))
    assert [a.id for a in parse_transcript(p, project="p")] == ["s1:0", "s1:1"]


def test_a_torn_line_costs_only_that_line(tmp_path):
    first = _user("deploys happen only on tuesdays after the team standup")
    p = _write(tmp_path, first, '{"type": "user", "mess', "[1, 2]",
               _user("a line separator \u2028 inside a string is valid JSON and must survive"),
               {k: v for k, v in _user("a record with no timestamp takes the last known date").items()
                if k != "timestamp"})
    arts = parse_transcript(p, project="p")
    assert [a.id for a in arts] == ["s1:0", "s1:3", "s1:4"]
    assert arts[2].created_at == arts[0].created_at
