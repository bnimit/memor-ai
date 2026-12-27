"""Ingest Kimi sessions: Kimi Code's, and those of the kimi-cli it replaced.

Both write a ``wire.jsonl`` per session, laid out and shaped differently:

* kimi-cli: ``~/.kimi/sessions/<md5 of cwd>/<session>/wire.jsonl``, protocol
  envelopes (``TurnBegin``, ``ContentPart``).
* Kimi Code: ``~/.kimi-code/sessions/<workspace>/<session>/agents/main/
  wire.jsonl``, flat records (``context.append_message``,
  ``context.append_loop_event``), with the cwd in the session's ``state.json``.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterator
from pathlib import Path

from memor.ingest.claude_code import _signal_score, _strip_system_reminders, record_epoch
from memor.project import resolve_project
from memor.redact import redact_text
from memor.tokencount import count_tokens
from memor.types import Artifact

KIMI_SESSIONS_DIR = Path.home() / ".kimi" / "sessions"
KIMI_JSON_PATH = Path.home() / ".kimi" / "kimi.json"


def kimi_code_home() -> Path:
    override = os.environ.get("KIMI_CODE_HOME", "").strip()
    return Path(override).expanduser() if override else Path.home() / ".kimi-code"


KIMI_CODE_SESSIONS_DIR = kimi_code_home() / "sessions"

_WORKDIR_RE = re.compile(r"Working directory:\s*(\S+)", re.I)


def _user_input_text(value) -> str:
    """Flatten a TurnBegin ``user_input`` to text, whatever shape it arrived in.

    Kimi sends a plain string for a typed message, but a list of content blocks
    when the turn carries an attachment -- a screenshot pasted into the prompt
    arrives as ``[{"type": "text", ...}, {"type": "image_url", ...}]``. Calling
    string methods on that list raised, and because the daemon records a file's
    state only after a successful parse, the two affected sessions were retried
    on every poll forever, re-running the whole post-ingest pipeline each time.

    Only text blocks are kept: an image carries no text to embed, and its
    base64 payload would be megabytes of noise.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for block in value:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(p for p in parts if p)
    return ""


def load_work_dir_map(kimi_json_path: Path = KIMI_JSON_PATH) -> dict[str, str]:
    """Map md5(work_dir path) -> absolute work_dir path from kimi.json."""
    if not kimi_json_path.exists():
        return {}
    try:
        data = json.loads(kimi_json_path.read_text())
    except (json.JSONDecodeError, OSError):
        return {}
    out: dict[str, str] = {}
    for entry in data.get("work_dirs") or []:
        path = entry.get("path") if isinstance(entry, dict) else None
        if not path:
            continue
        out[hashlib.md5(path.encode()).hexdigest()] = path
    return out


def resolve_kimi_project(
    project_md5: str,
    wire_path: Path,
    *,
    work_dir_map: dict[str, str] | None = None,
) -> str:
    mapping = work_dir_map if work_dir_map is not None else load_work_dir_map()
    if project_md5 in mapping:
        return resolve_project(mapping[project_md5])
    cwd = _workdir_from_wire(wire_path)
    if cwd:
        return resolve_project(cwd)
    return "unknown"


def _workdir_from_wire(wire_path: Path) -> str | None:
    try:
        lines = wire_path.read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        msg = rec.get("message") or {}
        if msg.get("type") != "TurnBegin":
            continue
        user_input = _user_input_text((msg.get("payload") or {}).get("user_input"))
        m = _WORKDIR_RE.search(user_input)
        if m:
            return m.group(1).strip()
    return None


#: What Kimi Code wraps hook output in, when it is not marked as such.
_HOOK_RESULT_RE = re.compile(r"<hook_result\b.*?</hook_result>", re.S)
#: Text parts of a user message that the user did not write. The first holds
#: recalled memories: stored, memor would keep re-learning its own output.
_INJECTED_PARTS = frozenset({"user prompt submit hook", "skill activation"})


def _typed_text(message: dict) -> str:
    """What the user wrote in a Kimi Code message, without what was added."""
    origin = message.get("origin")
    if isinstance(origin, dict) and origin.get("kind", "user") != "user":
        return ""  # reminders, compaction summaries, task notices...
    content = message.get("content")
    if isinstance(content, list):
        content = [p for p in content if not (
            isinstance(p, dict) and isinstance(p.get("meta"), dict)
            and p["meta"].get("source") in _INJECTED_PARTS)]
    return _HOOK_RESULT_RE.sub("", _user_input_text(content))


def _answers_text(output) -> str:
    """The user's answers to an ``AskUserQuestion`` call, as prose."""
    try:
        answers = json.loads(_user_input_text(output)).get("answers")
    except (ValueError, AttributeError):
        return ""  # not answered: an error, or moved to the background
    if not isinstance(answers, dict):
        return ""
    return "\n".join(f"Question: {q}\nUser's answer: {a}"
                     for q, a in answers.items() if a)


def _record_message(rec: dict, asked: set[str]) -> tuple[str, str]:
    """``(role, text)`` of one wire record in either format, or two blanks."""
    kind = rec.get("type")
    if kind == "context.append_message":
        message = rec.get("message")
        if not isinstance(message, dict):
            return "", ""
        if message.get("role") == "user":
            return "user", _typed_text(message)
        # Only sessions imported from kimi-cli keep replies whole like this.
        if message.get("role") == "assistant":
            return "assistant", _user_input_text(message.get("content"))
        return "", ""
    if kind == "context.append_loop_event":
        event = rec.get("event")
        if not isinstance(event, dict):
            return "", ""
        if event.get("type") == "content.part":
            return "assistant", _user_input_text([event.get("part")])
        if event.get("type") == "tool.call" and event.get("name") == "AskUserQuestion":
            asked.add(event.get("toolCallId"))
        elif event.get("type") == "tool.result" and event.get("toolCallId") in asked:
            return "user", _answers_text((event.get("result") or {}).get("output"))
        return "", ""

    message = rec.get("message")
    if not isinstance(message, dict):
        return "", ""
    payload = message.get("payload") or {}
    if message.get("type") == "TurnBegin":
        return "user", _user_input_text(payload.get("user_input"))
    if message.get("type") == "ContentPart":
        return "assistant", _user_input_text([payload])
    return "", ""


def wire_messages(path: Path) -> Iterator[tuple[int, float, str, str]]:
    """``(line index, epoch seconds, role, text)`` for each message in a wire."""
    try:
        # Not splitlines(): JavaScript leaves U+2028 unescaped inside strings.
        lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
    except OSError:
        return
    records: list[tuple[int, dict]] = []
    for i, line in enumerate(lines):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        if rec.get("type") == "forked":
            # Everything above was copied from the session this one forked.
            records.clear()
            continue
        records.append((i, rec))
    asked: set[str] = set()
    for i, rec in records:
        role, text = _record_message(rec, asked)
        text = text.strip()
        if text:
            millis = rec.get("time")
            stamp = millis / 1000 if isinstance(millis, (int, float)) else record_epoch(rec)
            yield i, stamp, role, text


def wire_session_id(path: Path) -> str:
    """The session a wire belongs to, from where it is stored."""
    if path.parent.parent.name == "agents":
        return path.parent.parent.parent.name
    return path.parent.name


def parse_wire(
    path: Path,
    project: str,
    *,
    filter_noise: bool = True,
    session_id: str | None = None,
) -> list[Artifact]:
    """Parse a Kimi wire.jsonl into session_chunk artifacts."""
    sid = session_id or wire_session_id(path)
    arts: list[Artifact] = []
    seen_hashes: set[str] = set()
    for i, created_at, role, text in wire_messages(path):
        text = _strip_system_reminders(text).strip()
        if not text:
            continue
        text, _ = redact_text(text)
        if not text.strip():
            continue

        text_hash = hashlib.md5(text.encode()).hexdigest()
        if text_hash in seen_hashes:
            continue
        seen_hashes.add(text_hash)

        token_count = max(1, count_tokens(text))
        if filter_noise and _signal_score(text, role, token_count) == 0:
            continue

        arts.append(Artifact(
            id=f"{sid}:{i}",
            kind="session_chunk",
            project=project,
            source="kimi",
            text=text,
            token_count=token_count,
            created_at=created_at,
            meta={
                "session_id": sid,
                "role": role,
                "ord": i,
                "agent": "kimi",
            },
        ))
    return arts


def scan_kimi_sessions(
    sessions_dir: Path = KIMI_SESSIONS_DIR,
    *,
    kimi_json_path: Path = KIMI_JSON_PATH,
) -> list[tuple[Path, str, str]]:
    """Return (wire_path, project_name, session_id) for each session wire.jsonl.

    Skips subagent wires under */subagents/*.
    """
    results: list[tuple[Path, str, str]] = []
    if not sessions_dir.is_dir():
        return results
    work_dir_map = load_work_dir_map(kimi_json_path)
    for project_dir in sorted(sessions_dir.iterdir()):
        if not project_dir.is_dir():
            continue
        project_md5 = project_dir.name
        for session_dir in sorted(project_dir.iterdir()):
            if not session_dir.is_dir():
                continue
            wire = session_dir / "wire.jsonl"
            if not wire.is_file():
                continue
            # Skip nested subagent wires (not at session root)
            if "subagents" in wire.parts:
                continue
            project = resolve_kimi_project(
                project_md5, wire, work_dir_map=work_dir_map
            )
            results.append((wire, project, session_dir.name))
    return results


def scan_kimi_code_sessions(
    sessions_dir: Path = KIMI_CODE_SESSIONS_DIR,
) -> list[tuple[Path, str, str]]:
    """``(wire_path, project_name, session_id)`` for each Kimi Code session.

    Only the main agent's wire: subagents' are the agent talking to itself.
    """
    results: list[tuple[Path, str, str]] = []
    for wire in sorted(sessions_dir.glob("*/*/agents/main/wire.jsonl")):
        session_dir = wire.parent.parent.parent
        try:
            state = json.loads((session_dir / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        if not isinstance(state, dict):
            state = {}
        custom = state.get("custom")
        if isinstance(custom, dict) and custom.get("imported_from_kimi_cli"):
            # A copy made when moving from kimi-cli, all of it given one date.
            # The original is better, and is ingested while it exists.
            original = str(custom.get("kimi_cli_source_path") or "")
            if original and (Path(original) / "wire.jsonl").is_file():
                continue
        cwd = state.get("cwd") or state.get("workDir")
        project = resolve_project(cwd) if isinstance(cwd, str) and cwd else "unknown"
        results.append((wire, project, session_dir.name))
    return results
