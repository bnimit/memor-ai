"""Goose. Its config is YAML, edited as text so comments and ordering survive."""
from __future__ import annotations

import json
import re
from pathlib import Path

from memor.agents import Agent, Hook, Problem, Source, run_cli
from memor.agents.hookfiles import stamp
from memor.ingest.goose import (
    GOOSE_DB_PATH,
    goose_state_key,
    parse_session,
    scan_goose_sessions,
)
from memor.ingest.sources import IngestUnit
from memor.mcp_install import McpAgent, McpConfigError, server_binary, xdg_config
from memor.types import Artifact


def scan_goose_units(db_path: Path) -> list[IngestUnit]:
    units: list[IngestUnit] = []
    for session_id, project, mtime in scan_goose_sessions(db_path):
        def _parse(sid=session_id, proj=project, db=db_path) -> list[Artifact]:
            return parse_session(db, sid, proj, filter_noise=True)

        units.append(IngestUnit(
            state_key=goose_state_key(session_id),
            mtime=mtime,
            project=project,
            agent="goose",
            parse=_parse,
            path=None,
        ))
    return units


def _session_id(unit) -> str:
    from memor.feedback import _goose_session_id

    return _goose_session_id(unit)


def _turns(unit) -> list:
    from memor.feedback import stamped_turns_from_goose

    session_id = _session_id(unit)
    return stamped_turns_from_goose(GOOSE_DB_PATH, session_id) if session_id else []


def _hook_file() -> Path:
    return Path.home() / ".agents" / "plugins" / "memor" / "hooks" / "hooks.json"


def _install_hook_logic_goose(plugin_dir: Path, hook_command: str) -> None:
    """Install an Open Plugins hook plugin under ~/.agents/plugins/memor/."""
    stamped = stamp("goose", hook_command)
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.json").write_text(json.dumps({
        "name": "memor",
        "version": "0.1.0",
        "description": "Memor shared memory recall on every prompt",
    }, indent=2) + "\n")
    hooks_dir = plugin_dir / "hooks"
    hooks_dir.mkdir(exist_ok=True)
    data = {
        "hooks": {
            "UserPromptSubmit": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": stamped,
                            "timeout": 5,
                        }
                    ]
                }
            ]
        }
    }
    (hooks_dir / "hooks.json").write_text(json.dumps(data, indent=2) + "\n")


def _remove(path: Path) -> bool:
    """The plugin folder is memor's own; only the files it wrote are removed."""
    path.unlink()
    plugin = path.parent.parent
    (plugin / "plugin.json").unlink(missing_ok=True)
    for folder in (path.parent, plugin):
        if not any(folder.iterdir()):
            folder.rmdir()
    return True


def _goose_block(indent: str) -> list[str]:
    rows = ["memor:", "  enabled: true", "  type: stdio", "  name: memor",
            "  description: Recall from your past agent sessions",
            f"  cmd: {json.dumps(server_binary())}", "  args: []", "  envs:",
            "    MEMOR_HOOK_AGENT: goose", "  env_keys: []", "  timeout: 300"]
    return [indent + row for row in rows]


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _is_content(line: str) -> bool:
    return bool(line.strip()) and not line.lstrip().startswith("#")


def _edit_goose_yaml(text: str, *, install: bool) -> str:
    lines = text.splitlines()
    at = next((i for i, line in enumerate(lines)
               if re.match(r"extensions\s*:", line)), None)
    if at is None:
        if not install:
            return text
        lines.append("extensions:")
        at = len(lines) - 1
    value = lines[at].split(":", 1)[1].split(" #")[0].strip()
    if value not in ("", "{}", "null", "~"):
        raise McpConfigError("Goose's `extensions` is written on one line")
    if value and install:
        lines[at] = "extensions:"

    end = next((i for i in range(at + 1, len(lines))
                if _is_content(lines[i]) and _indent(lines[i]) == 0), len(lines))
    body = lines[at + 1:end]
    width = next((_indent(line) for line in body if _is_content(line)), 2)
    kept, dropping = [], False
    for line in body:
        if line.strip() and _indent(line) <= width:
            dropping = bool(re.match(r"""["']?memor["']?\s*:""", line.strip()))
        if not dropping:
            kept.append(line)
    if install:
        kept = _goose_block(" " * width) + kept
    elif not any(_is_content(line) for line in kept):
        lines[at] = "extensions: {}"
    return "\n".join(lines[:at + 1] + kept + lines[end:]) + "\n"


def _goose_path() -> Path:
    return xdg_config() / "goose" / "config.yaml"


def _edit_goose(install: bool) -> list[tuple[Path, bool]]:
    from memor.proxy.install import _write_text_atomic

    path = _goose_path()
    before = path.read_text(encoding="utf-8") if path.exists() else ""
    after = _edit_goose_yaml(before, install=install)
    if after != before:
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_text_atomic(path, after)
    return [(path, after != before)]


def _mcp_registered() -> bool:
    path = _goose_path()
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    try:
        return _edit_goose_yaml(text, install=False).splitlines() != text.splitlines()
    except McpConfigError:
        return False


def _ask(exe: str, *, hook: bool, mcp: bool) -> list[Problem]:
    if not mcp:
        return []
    code, out = run_cli([exe, "info", "-v"])
    if code:
        raise RuntimeError(out)
    entry = re.search(r"^( +)memor:\n((?:\1 +.*\n?)+)", out, re.M)
    if not entry:
        return [Problem("Goose does not list memor's tools", "memor install-mcp --agent goose")]
    if "enabled: false" in entry.group(2):
        return [Problem("memor's extension is switched off in Goose", "goose configure")]
    return []


AGENT = Agent(
    "goose", "Goose",
    sources=(Source("goose_db_path", lambda: GOOSE_DB_PATH, scan_goose_units),),
    session_id=_session_id, turns=_turns,
    hook=Hook(lambda: [_hook_file()],
              lambda path, command: _install_hook_logic_goose(path.parent.parent, command),
              _remove,
              reply=lambda text: {"hookSpecificOutput": {"additionalContext": text}}),
    mcp=McpAgent(lambda: [_goose_path().parent], _edit_goose, _mcp_registered),
    cli=("goose",), ask=_ask)
