"""Multi-agent ingest source registry — Claude, Codex, Cursor, Kimi, Goose, jcode, docs."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from memor.ingest.claude_code import parse_transcript
from memor.ingest.document_watch import (
    document_state_key,
    parse_document_file,
    scan_document_files,
)
from memor.ingest.codex import (
    CODEX_SESSIONS_DIR,
    parse_session as parse_codex_session,
    scan_codex_sessions,
)
from memor.ingest.cursor import (
    CURSOR_GLOBAL_DB,
    CURSOR_WORKSPACE_DIR,
    cursor_state_key,
    parse_session as parse_cursor_session,
    scan_cursor_sessions,
)
from memor.ingest.goose import (
    GOOSE_DB_PATH,
    goose_state_key,
    parse_session as parse_goose_session,
    scan_goose_sessions,
)
from memor.ingest.jcode import (
    JCODE_SESSIONS_DIR,
    parse_session as parse_jcode_session,
    scan_jcode_sessions,
)
from memor.ingest.kimi import (
    KIMI_CODE_SESSIONS_DIR,
    KIMI_JSON_PATH,
    KIMI_SESSIONS_DIR,
    parse_wire,
    scan_kimi_code_sessions,
    scan_kimi_sessions,
)
from memor.types import Artifact

CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"


@dataclass
class IngestUnit:
    """One ingestible session unit for the daemon poll cycle."""
    state_key: str
    mtime: float
    project: str
    agent: str
    parse: Callable[[], list[Artifact]]
    path: Path | None = None  # Claude transcript path (usage/feedback extras)


def scan_claude_units(projects_dir: Path) -> list[IngestUnit]:
    from memor.project import resolve_project_from_claude_dir

    units: list[IngestUnit] = []
    if not projects_dir.is_dir():
        return units
    for project_dir in sorted(projects_dir.iterdir()):
        if not project_dir.is_dir():
            continue
        project = resolve_project_from_claude_dir(project_dir.name)
        for path in sorted(project_dir.rglob("*.jsonl")):
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue

            def _parse(p=path, proj=project) -> list[Artifact]:
                return parse_transcript(p, project=proj, filter_noise=True)

            units.append(IngestUnit(
                state_key=str(path),
                mtime=mtime,
                project=project,
                agent="claude",
                parse=_parse,
                path=path,
            ))
    return units


def scan_kimi_units(
    sessions_dir: Path,
    *,
    kimi_json_path: Path = KIMI_JSON_PATH,
) -> list[IngestUnit]:
    return _kimi_units(scan_kimi_sessions(sessions_dir, kimi_json_path=kimi_json_path))


def _kimi_units(sessions: list[tuple[Path, str, str]]) -> list[IngestUnit]:
    units: list[IngestUnit] = []
    for wire, project, session_id in sessions:
        try:
            mtime = wire.stat().st_mtime
        except OSError:
            continue

        def _parse(p=wire, proj=project, sid=session_id) -> list[Artifact]:
            return parse_wire(p, project=proj, filter_noise=True, session_id=sid)

        units.append(IngestUnit(
            state_key=str(wire),
            mtime=mtime,
            project=project,
            agent="kimi",
            parse=_parse,
            path=wire,
        ))
    return units


def scan_goose_units(db_path: Path) -> list[IngestUnit]:
    units: list[IngestUnit] = []
    for session_id, project, mtime in scan_goose_sessions(db_path):
        def _parse(sid=session_id, proj=project, db=db_path) -> list[Artifact]:
            return parse_goose_session(db, sid, proj, filter_noise=True)

        units.append(IngestUnit(
            state_key=goose_state_key(session_id),
            mtime=mtime,
            project=project,
            agent="goose",
            parse=_parse,
            path=None,
        ))
    return units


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
            return parse_jcode_session(p, project=proj, filter_noise=True,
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


def scan_codex_units(sessions_dir: Path) -> list[IngestUnit]:
    """One unit per Codex rollout.

    Codex was the one wired agent memor served recalls to without ever reading
    from, so work done there was unrecallable everywhere including in Codex.
    """
    units: list[IngestUnit] = []
    for path, project, session_id in scan_codex_sessions(sessions_dir):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue

        def _parse(p=path, proj=project, sid=session_id) -> list[Artifact]:
            return parse_codex_session(p, project=proj, filter_noise=True,
                                       session_id=sid)

        units.append(IngestUnit(
            state_key=str(path),
            mtime=mtime,
            project=project,
            agent="codex",
            parse=_parse,
            path=path,
        ))
    return units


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
            return parse_cursor_session(db, cid, proj, filter_noise=True)

        units.append(IngestUnit(
            state_key=cursor_state_key(composer_id),
            mtime=mtime,
            project=project,
            agent="cursor",
            parse=_parse,
            path=None,
        ))
    return units


def scan_document_units(dirs: list[Path]) -> list[IngestUnit]:
    """One unit per watched document.

    Documents are the only source whose unit is a single file rather than a
    session, so a vault of 200 notes is 200 units. That is deliberate: a note
    edited alone should re-ingest alone, and mtime per file is what makes the
    daemon's pending check skip the other 199.
    """
    units: list[IngestUnit] = []
    for root in dirs:
        for doc in scan_document_files(Path(root)):
            def _parse(d=doc) -> list[Artifact]:
                return parse_document_file(d)

            units.append(IngestUnit(
                state_key=document_state_key(doc.path),
                mtime=doc.mtime,
                project=doc.project,
                agent="document",
                parse=_parse,
                path=doc.path,
            ))
    return units


def scan_all_sources(
    *,
    claude_projects_dir: Path | None = None,
    kimi_sessions_dir: Path | None = None,
    kimi_json_path: Path | None = None,
    kimi_code_sessions_dir: Path | None = None,
    goose_db_path: Path | None = None,
    jcode_sessions_dir: Path | None = None,
    codex_sessions_dir: Path | None = None,
    cursor_db_path: Path | None = None,
    document_dirs: list[Path] | None = None,
) -> list[IngestUnit]:
    """Scan enabled sources. Pass None to skip a source (except Claude when dir given).

    Claude is scanned when ``claude_projects_dir`` is not None.
    Kimi/Goose/jcode/Codex are scanned only when their paths are not None.
    """
    units: list[IngestUnit] = []
    if claude_projects_dir is not None:
        units.extend(scan_claude_units(claude_projects_dir))
    if kimi_sessions_dir is not None:
        units.extend(scan_kimi_units(
            kimi_sessions_dir,
            kimi_json_path=kimi_json_path or KIMI_JSON_PATH,
        ))
    if kimi_code_sessions_dir is not None:
        units.extend(_kimi_units(scan_kimi_code_sessions(kimi_code_sessions_dir)))
    if goose_db_path is not None:
        units.extend(scan_goose_units(goose_db_path))
    if jcode_sessions_dir is not None:
        units.extend(scan_jcode_units(jcode_sessions_dir))
    if codex_sessions_dir is not None:
        units.extend(scan_codex_units(codex_sessions_dir))
    if cursor_db_path is not None:
        units.extend(scan_cursor_units(cursor_db_path))
    if document_dirs:
        units.extend(scan_document_units(document_dirs))
    return units


def default_local_source_paths() -> dict[str, Path]:
    """Home-dir paths used by the daemon and ``memor backfill``."""
    return {
        "claude_projects_dir": CLAUDE_PROJECTS_DIR,
        "kimi_sessions_dir": KIMI_SESSIONS_DIR,
        "kimi_json_path": KIMI_JSON_PATH,
        "kimi_code_sessions_dir": KIMI_CODE_SESSIONS_DIR,
        "goose_db_path": GOOSE_DB_PATH,
        "jcode_sessions_dir": JCODE_SESSIONS_DIR,
        "codex_sessions_dir": CODEX_SESSIONS_DIR,
        "cursor_db_path": CURSOR_GLOBAL_DB,
    }
