"""Kimi Code, and the kimi-cli it replaced."""
from __future__ import annotations

import re
from pathlib import Path

from memor.agents import Agent, Hook, Source
from memor.agents.hookfiles import stamp
from memor.ingest.kimi import (
    KIMI_CODE_SESSIONS_DIR,
    KIMI_SESSIONS_DIR,
    kimi_code_home,
    parse_wire,
    scan_kimi_code_sessions,
    scan_kimi_sessions,
    wire_session_id,
)
from memor.ingest.sources import IngestUnit
from memor.mcp_install import env_dir, json_agent, stdio
from memor.types import Artifact


def scan_kimi_units(sessions_dir: Path) -> list[IngestUnit]:
    return _kimi_units(scan_kimi_sessions(
        sessions_dir, kimi_json_path=sessions_dir.parent / "kimi.json"))


def scan_kimi_code_units(sessions_dir: Path) -> list[IngestUnit]:
    return _kimi_units(scan_kimi_code_sessions(sessions_dir))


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


def _turns(unit) -> list:
    from memor.feedback import stamped_turns_from_kimi

    return stamped_turns_from_kimi(unit.path)


def kimi_config_paths(home: Path | None = None) -> list[Path]:
    """The config of each Kimi on this machine: Kimi Code, then kimi-cli.

    kimi-cli is discontinued, and moving to Kimi Code leaves its folder behind,
    so ``~/.kimi`` existing does not mean it is the one in use.
    """
    new = kimi_code_home() if home is None else home / ".kimi-code"
    old = (home or Path.home()) / ".kimi"
    return [d / "config.toml" for d in (new, old) if d.is_dir()] or [new / "config.toml"]


def kimi_config_path(home: Path | None = None) -> Path:
    """The config of the Kimi in use."""
    return kimi_config_paths(home)[0]


def _without_hook(text: str) -> str:
    """The config minus memor's ``[[hooks]]`` block."""
    parts = re.split(r"(?=^\[\[?[^\[\]\n]+\]\]?)", text, flags=re.M)
    return "".join(p for p in parts
                   if not (p.startswith("[[hooks]]") and "memor-hook" in p))


def _install_hook_logic_kimi(config_path: Path, hook_command: str) -> None:
    """Add a UserPromptSubmit [[hooks]] entry to Kimi's config.toml."""
    stamped = stamp("kimi", hook_command)
    text = config_path.read_text() if config_path.exists() else ""
    # Empty `hooks = []` conflicts with [[hooks]] array-of-tables syntax.
    lines = [
        line for line in text.splitlines()
        if line.strip().replace(" ", "") != "hooks=[]"
    ]
    text = "\n".join(lines)
    text = _without_hook(text).rstrip()  # so reinstalling is idempotent
    block = (
        "[[hooks]]\n"
        'event = "UserPromptSubmit"\n'
        f'command = "{stamped}"\n'
        "timeout = 5\n"
    )
    config_path.parent.mkdir(parents=True, exist_ok=True)
    if text:
        config_path.write_text(text + "\n\n" + block)
    else:
        config_path.write_text(block)


def _remove(path: Path) -> bool:
    before = path.read_text()
    after = _without_hook(before)
    if after != before:
        path.write_text(after.rstrip() + "\n" if after.strip() else "")
    return after != before


def _kimi_paths() -> list[Path]:
    """The old kimi-cli and its successor, Kimi Code, whichever are present."""
    new = kimi_code_home()
    old = env_dir("KIMI_SHARE_DIR", Path.home() / ".kimi")
    return [d / "mcp.json" for d in (new, old) if d.is_dir()] or [new / "mcp.json"]


AGENT = Agent(
    "kimi", "Kimi",
    sources=(Source("kimi_sessions_dir", lambda: KIMI_SESSIONS_DIR, scan_kimi_units),
             Source("kimi_code_sessions_dir", lambda: KIMI_CODE_SESSIONS_DIR,
                    scan_kimi_code_units)),
    session_id=lambda unit: wire_session_id(unit.path) if unit.path else "", turns=_turns,
    hook=Hook(kimi_config_paths, _install_hook_logic_kimi, _remove,
              # Kimi adds a hook's output to the prompt as it is, so JSON would
              # reach the model as JSON.
              plain_text=True),
    mcp=json_agent(lambda: [p.parent for p in _kimi_paths()], _kimi_paths,
                   "mcpServers", lambda: stdio("kimi")))
