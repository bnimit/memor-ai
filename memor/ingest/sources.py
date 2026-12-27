"""What the daemon ingests: every agent's sessions, the turns folder, documents."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from memor.ingest.document_watch import (
    document_state_key,
    parse_document_file,
    scan_document_files,
)
from memor.types import Artifact


@dataclass
class IngestUnit:
    """One ingestible session unit for the daemon poll cycle."""
    state_key: str
    mtime: float
    project: str
    agent: str
    parse: Callable[[], list[Artifact]]
    path: Path | None = None  # Claude transcript path (usage/feedback extras)
    #: Set when the unit's agent is not one memor knows how to ask.
    session_id: str = ""
    turns: Callable[[], list] | None = None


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


def _sources() -> dict:
    """``{keyword: (default path, scanner)}`` for everything but documents."""
    from memor.agents import all_agents
    from memor.ingest.turns import default_turns_dir, scan_turn_units

    found = {s.key: (s.default, s.scan) for agent in all_agents() for s in agent.sources}
    found["turns_dir"] = (default_turns_dir, scan_turn_units)
    return found


def scan_all_sources(
    *, document_dirs: list[Path] | None = None, **paths: Path | None,
) -> list[IngestUnit]:
    """Scan the sources named, skipping any left out or None.

    The keywords are the ``Source.key`` of each agent, such as
    ``codex_sessions_dir``, plus ``turns_dir``.
    """
    sources = _sources()
    unknown = set(paths) - set(sources)
    if unknown:
        raise TypeError(f"unknown source: {', '.join(sorted(unknown))}")
    units: list[IngestUnit] = []
    for key, (_, scan) in sources.items():
        if paths.get(key) is not None:
            units.extend(scan(paths[key]))
    if document_dirs:
        units.extend(scan_document_units(document_dirs))
    return units


def default_local_source_paths() -> dict[str, Path]:
    """Home-dir paths used by the daemon and ``memor backfill``."""
    return {key: default() for key, (default, _) in _sources().items()}
