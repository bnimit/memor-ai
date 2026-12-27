"""Jcode. Its hooks only observe, so they drive ingest; recall is over MCP."""
from __future__ import annotations

import re
from pathlib import Path

from memor.agents import Agent, Hook, Source
from memor.agents.hookfiles import stamp
from memor.ingest.jcode import JCODE_SESSIONS_DIR, parse_session, scan_jcode_sessions
from memor.ingest.sources import IngestUnit
from memor.mcp_install import home_paths, json_agent, stdio
from memor.types import Artifact


def scan_jcode_units(sessions_dir: Path) -> list[IngestUnit]:
    """One unit per jcode session.

    The journal sidecar is deliberately not a unit of its own: it is read
    through its session, so a live session is ingested once rather than twice.
    Its mtime still counts, because that is what marks a session as changed
    while it is being written.
    """
    units: list[IngestUnit] = []
    for path, project, session_id in scan_jcode_sessions(sessions_dir):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        journal = path.parent / (path.stem + ".journal.jsonl")
        try:
            mtime = max(mtime, journal.stat().st_mtime)
        except OSError:
            pass

        def _parse(p=path, proj=project, sid=session_id) -> list[Artifact]:
            return parse_session(p, project=proj, filter_noise=True,
                                       session_id=sid)

        units.append(IngestUnit(
            state_key=str(path),
            mtime=mtime,
            project=project,
            agent="jcode",
            parse=_parse,
            path=path,
        ))
    return units


def _turns(unit) -> list:
    from memor.feedback import stamped_turns_from_jcode

    return stamped_turns_from_jcode(unit.path)


def _install_hook_logic_jcode(config_path: Path, hook_command: str) -> None:
    """Point jcode's turn_end/session_end hooks at memor's ingest trigger.

    jcode's hooks are observers: detached, fire-and-forget, and their stdout is
    discarded. That rules out recall, which needs to return context into the
    prompt, but makes them an ideal *ingest* trigger -- a slow ingest cannot
    delay a turn. ``turn_end`` also carries the session's cwd, which is how a
    jcode session gets scoped to the right project.

    Written as plain keys inside the existing ``[hooks]`` table, and any prior
    memor entries are dropped first so reinstalling is idempotent.
    """
    stamped = stamp("jcode", hook_command)
    text = config_path.read_text() if config_path.exists() else ""

    if "[hooks]" not in text:
        text = (text.rstrip() + "\n\n[hooks]\n") if text.strip() else "[hooks]\n"

    out: list[str] = []
    in_hooks = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            if in_hooks and stripped != "[hooks]":
                # Leaving the table: append our keys before the next section.
                out.append(f'turn_end = "{stamped}"')
                out.append(f'session_end = "{stamped}"')
                out.append("")
                in_hooks = False
            if stripped == "[hooks]":
                in_hooks = True
            out.append(line)
            continue
        # Drop any previous memor hook lines so this is idempotent.
        if in_hooks and re.match(r"^\s*(turn_end|session_end|turn_start)\s*=", line) \
                and "memor" in line:
            continue
        out.append(line)

    if in_hooks:
        out.append(f'turn_end = "{stamped}"')
        out.append(f'session_end = "{stamped}"')

    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text("\n".join(out).rstrip() + "\n")


def _remove(path: Path) -> bool:
    lines = path.read_text().splitlines()
    kept = [line for line in lines if not (
        re.match(r"\s*(turn_end|session_end|turn_start)\s*=", line) and "memor-jcode-hook" in line)]
    if len(kept) == len(lines):
        return False
    path.write_text("\n".join(kept).rstrip() + "\n")
    return True


AGENT = Agent(
    "jcode", "Jcode",
    sources=(Source("jcode_sessions_dir", lambda: JCODE_SESSIONS_DIR, scan_jcode_units),),
    turns=_turns,
    hook=Hook(lambda: [Path.home() / ".jcode" / "config.toml"],
              _install_hook_logic_jcode, _remove, binary="memor-jcode-hook",
              after_install="Note: jcode hooks are observers, so this ingests jcode's work\n"
                            "into memor on every turn. jcode itself is not served recall\n"
                            "through hooks -- its hook stdout is discarded by design."),
    mcp=json_agent(home_paths(".jcode"), lambda: [Path.home() / ".jcode" / "mcp.json"],
                   "servers", lambda: stdio("jcode")))
