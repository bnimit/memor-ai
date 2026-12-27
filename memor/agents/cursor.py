"""Cursor. It has no hook file of its own: it loads Claude Code's."""
from __future__ import annotations

from pathlib import Path

from memor.agents import Agent, Source
from memor.ingest.cursor import (
    CURSOR_GLOBAL_DB,
    CURSOR_WORKSPACE_DIR,
    cursor_state_key,
    parse_session,
    scan_cursor_sessions,
)
from memor.ingest.sources import IngestUnit
from memor.mcp_install import home_paths, json_agent, stdio
from memor.types import Artifact


def scan_cursor_units(
    db_path: Path,
    *,
    workspace_dir: Path = CURSOR_WORKSPACE_DIR,
) -> list[IngestUnit]:
    """One unit per Cursor composer thread.

    Cursor keeps no per-session file, so the unit is a composer id inside one
    shared multi-gigabyte store. mtime is the newest message in the thread
    rather than a file stat, which is what lets the daemon skip the 140-odd
    threads that did not change this cycle.
    """
    units: list[IngestUnit] = []
    for composer_id, project, mtime in scan_cursor_sessions(
        db_path, workspace_dir=workspace_dir
    ):
        def _parse(cid=composer_id, proj=project, db=db_path) -> list[Artifact]:
            return parse_session(db, cid, proj, filter_noise=True)

        units.append(IngestUnit(
            state_key=cursor_state_key(composer_id),
            mtime=mtime,
            project=project,
            agent="cursor",
            parse=_parse,
            path=None,
        ))
    return units


AGENT = Agent(
    "cursor", "Cursor",
    sources=(Source("cursor_db_path", lambda: CURSOR_GLOBAL_DB, scan_cursor_units),),
    mcp=json_agent(home_paths(".cursor"), lambda: [Path.home() / ".cursor" / "mcp.json"],
                   "mcpServers", lambda: stdio("cursor"),
                   note="Restart Cursor, and check memor is switched on in its MCP settings."))
