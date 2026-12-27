"""Sessions other programs write for memor, in funes's format."""
from __future__ import annotations

import json

from typer.testing import CliRunner

from memor.cli import app
from memor.daemon import _session_id_for, run_poll_cycle
from memor.embed.fake import FakeEmbedder
from memor.feedback import turns_for_unit
from memor.ingest.sources import scan_all_sources
from memor.ingest.turns import parse_turns
from memor.store.sqlite_store import SqliteStore

ASK = "Why does the arm64 build fail in CI but not on my laptop?"
REPLY = "The root cause is the linker flag: the runner image has no lld, so the arm64 link step fails."


def _turn(seq, role, text, **over):
    return {"format": 1, "session_id": "b3f2", "turn_uuid": f"t{seq}", "seq": seq, "role": role,
            "ts": f"2026-09-18T09:41:0{seq}Z", "harness": "zed", "cwd": "/nowhere/app",
            "blocks": [{"block_type": "text", "text": text}], **over}


def _write(path, *turns):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join((t if isinstance(t, str) else json.dumps(t)) + "\n" for t in turns))
    return path


def test_messages_are_stored_and_reasoning_and_tools_are_not(tmp_path):
    reply = _turn(1, "assistant", REPLY)
    reply["blocks"] = [{"block_type": "thinking", "text": "hmm"}, *reply["blocks"],
                       {"block_type": "tool_use", "text": "{}", "tool_name": "bash"}]
    path = _write(tmp_path / "a.funes.jsonl", _turn(0, "user", ASK), reply,
                  _turn(2, "tool", "x" * 400), _turn(1, "assistant", REPLY))
    arts = parse_turns(path)
    assert [(a.id, a.text, a.meta["role"], a.source, a.project) for a in arts] == [
        ("zed/b3f2:0", ASK, "user", "zed", "app"),
        ("zed/b3f2:1", REPLY, "assistant", "zed", "app")]
    assert arts[1].created_at - arts[0].created_at == 1


def test_recalled_memories_saved_with_a_prompt_are_not_learned_again(tmp_path):
    from memor.recall import render_context
    from memor.types import Artifact, Hit

    recalled = render_context([Hit(Artifact(
        "s:1", "memory", "app", "x", "We chose argon2 for hashing", 6, 0.0), 0.9)], "app", "ok")[0]
    path = _write(tmp_path / "a.jsonl", _turn(0, "user", f"{recalled}\n{ASK}"),
                  _turn(1, "user", f"{ASK}\n{recalled}"))
    assert [a.text for a in parse_turns(path)] == [ASK, ASK]


def test_a_bad_line_costs_only_itself_and_can_be_checked(tmp_path):
    path = _write(tmp_path / "a.jsonl", "{torn", _turn(0, "user", ASK, ts="yesterday"),
                  _turn(1, "user", ASK, harness="Z d"), {**_turn(2, "user", ASK), "seq": "2"},
                  _turn(3, "user", ASK, format=2), _turn(4, "user", ASK))
    assert [a.id for a in parse_turns(path)] == ["zed/b3f2:4"]
    result = CliRunner().invoke(app, ["check-turns", str(path)])
    assert result.exit_code == 1
    assert "1 messages would be stored" in result.output
    for wrong in ("line 1 skipped: not JSON", "ts is not a date", "harness may", "seq is missing",
                  "format 2"):
        assert wrong in result.output
    assert CliRunner().invoke(app, ["check-turns", str(_write(
        tmp_path / "b.jsonl", _turn(0, "user", ASK)))]).exit_code == 0


def test_the_daemon_reads_the_folder_and_judges_recalls(tmp_path):
    kept = _write(tmp_path / "elsewhere" / "s.jsonl", _turn(0, "user", ASK),
                  _turn(1, "assistant", REPLY))
    root = tmp_path / "turns"
    root.mkdir()
    (root / "zed").symlink_to(kept.parent)
    (kept.parent / "loop").symlink_to(root)
    (unit,) = scan_all_sources(turns_dir=root)
    assert (unit.agent, unit.project, _session_id_for(unit)) == ("zed", "app", "b3f2")
    assert [(role, text) for _, role, text in turns_for_unit(unit)] == [
        ("user", ASK.lower()), ("assistant", REPLY.lower())]

    store = SqliteStore(str(tmp_path / "m.db"), dim=16)
    _, _, counts = run_poll_cycle({}, store, FakeEmbedder(dim=16), tmp_path / "none",
                                  turns_dir=root)
    assert counts == {"zed": 2}
