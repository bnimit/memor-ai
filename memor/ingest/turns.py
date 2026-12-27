"""Sessions written for memor to read, by anything that can write JSON lines.

This is how an agent memor does not know gets its sessions in: its plugin, hook
or a script writes them under ``~/.memor/turns``. The format is funes's (see
https://github.com/huggingface/funes, docs/funes-jsonl.md), so a converter
written for funes works here too. One JSON object per line, one per turn::

    {"session_id": "b3f2e0c4", "turn_uuid": "t-1", "seq": 0, "role": "user",
     "ts": "2026-09-18T09:41:07Z", "harness": "myagent", "cwd": "/home/me/app",
     "blocks": [{"block_type": "text", "text": "why does the build fail?"}]}

``session_id``, ``seq``, ``role``, ``ts``, ``harness`` and ``blocks`` are used;
``cwd`` is what files a session under a project. ``seq`` must keep its number
when a file is written again. Reasoning and tool calls are not stored, as for
every other agent. funes refuses a file over one bad line; memor skips the line.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from memor.ingest.claude_code import _signal_score, _strip_system_reminders
from memor.ingest.sources import IngestUnit
from memor.redact import redact_text
from memor.tokencount import count_tokens
from memor.types import Artifact

_HARNESS_RE = re.compile(r"[a-z0-9_-]+")
#: What memor's own hook adds to a prompt. An agent may save it as part of one.
_RECALLED_RE = re.compile(r"## Recalled Memories \(project:.*?(?:^Memor: [^\n]*$|\Z)",
                          re.S | re.M)


class BadTurn(ValueError):
    pass


@dataclass(frozen=True)
class Turn:
    session: str
    seq: int
    at: float
    role: str
    harness: str
    cwd: str
    text: str


def default_turns_dir() -> Path:
    return Path.home() / ".memor" / "turns"


def _parse_turn(line: str) -> Turn:
    try:
        rec = json.loads(line)
    except ValueError as exc:
        raise BadTurn("not JSON") from exc
    if not isinstance(rec, dict):
        raise BadTurn("not a JSON object")
    if rec.get("format", 1) != 1:
        raise BadTurn(f"format {rec['format']!r} is not known")
    for name, kind in (("session_id", str), ("seq", int), ("ts", str), ("role", str),
                       ("harness", str), ("blocks", list)):
        if not isinstance(rec.get(name), kind):
            raise BadTurn(f"{name} is missing or not a {kind.__name__}")
    if not _HARNESS_RE.fullmatch(rec["harness"]):
        raise BadTurn("harness may hold only a-z, 0-9, - and _")
    if not rec["session_id"] or ":" in rec["session_id"]:
        raise BadTurn("session_id may not be empty or contain ':'")
    try:
        at = datetime.fromisoformat(rec["ts"].replace("Z", "+00:00"))
    except ValueError as exc:
        raise BadTurn("ts is not a date like 2026-09-18T09:41:07Z") from exc
    if at.tzinfo is None:
        raise BadTurn("ts has no time zone; end it with Z")
    text = "\n\n".join(b["text"].strip() for b in rec["blocks"]
                       if isinstance(b, dict) and b.get("block_type") == "text"
                       and isinstance(b.get("text"), str))
    cwd = rec.get("cwd")
    return Turn(rec["session_id"], rec["seq"], at.timestamp(), rec["role"].lower(),
                rec["harness"], cwd if isinstance(cwd, str) else "",
                _RECALLED_RE.sub("", _strip_system_reminders(text)).strip())


def read_turns(path: Path) -> Iterator[tuple[int, Turn | BadTurn]]:
    """``(line number, turn or what is wrong with it)``."""
    with path.open(encoding="utf-8", errors="replace") as lines:
        for number, line in enumerate(lines, 1):
            if line.strip():
                try:
                    yield number, _parse_turn(line)
                except BadTurn as exc:
                    yield number, exc


def _turns(path: Path) -> Iterator[Turn]:
    return (turn for _, turn in read_turns(path) if isinstance(turn, Turn))


def _project(turn: Turn) -> str:
    from memor.project import resolve_project

    return resolve_project(turn.cwd) if turn.cwd else turn.harness


def parse_turns(path: Path) -> list[Artifact]:
    arts: list[Artifact] = []
    seen: set[tuple[str, int]] = set()
    projects: dict[str, str] = {}
    for turn in _turns(path):
        if turn.role in ("tool", "system") or not turn.text or (turn.session, turn.seq) in seen:
            continue
        seen.add((turn.session, turn.seq))
        text, _ = redact_text(turn.text)
        tokens = max(1, count_tokens(text))
        # A tracker's roles ("member", "bot") are people talking to each other.
        kind = turn.role if turn.role == "assistant" else "user"
        if _signal_score(text, kind, tokens) == 0:
            continue
        if turn.cwd not in projects:
            projects[turn.cwd] = _project(turn)
        arts.append(Artifact(
            # The harness keeps an id apart from the same session read natively,
            # which counts its messages differently.
            id=f"{turn.harness}/{turn.session}:{turn.seq}",
            kind="session_chunk", project=projects[turn.cwd], source=turn.harness,
            text=text, token_count=tokens, created_at=turn.at,
            meta={"session_id": turn.session, "role": turn.role, "ord": turn.seq,
                  "agent": turn.harness}))
    return arts


def _files(root: Path) -> Iterator[Path]:
    """Every .jsonl below ``root``, through links to folders kept elsewhere."""
    seen: set[str] = set()
    for folder, subfolders, names in os.walk(root, followlinks=True):
        real = os.path.realpath(folder)
        if real in seen:  # a link back up the tree
            subfolders.clear()
            continue
        seen.add(real)
        yield from (Path(folder) / n for n in sorted(names) if n.endswith(".jsonl"))


def scan_turn_units(root: Path) -> list[IngestUnit]:
    units: list[IngestUnit] = []
    for path in _files(root):
        try:
            mtime = path.stat().st_mtime
            first = next(_turns(path), None)
        except OSError:
            continue
        if first is None:
            continue

        def _judged(p=path, session=first.session) -> list:
            # A file of many sessions has only its first one judged.
            return sorted((t.at, t.role, t.text.lower()) for t in _turns(p)
                          if t.session == session and t.role in ("user", "assistant") and t.text)

        units.append(IngestUnit(
            state_key=str(path), mtime=mtime, project=_project(first), agent=first.harness,
            parse=lambda p=path: parse_turns(p), path=path,
            session_id=first.session, turns=_judged))
    return units
