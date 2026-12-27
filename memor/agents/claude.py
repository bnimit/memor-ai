"""Claude Code."""
from __future__ import annotations

import json
from pathlib import Path

from memor.agents import Agent, Hook, Problem, Source, run_cli
from memor.agents.hookfiles import has_memor_hook, remove_prompt_hook
from memor.ingest.claude_code import parse_transcript
from memor.ingest.sources import IngestUnit
from memor.mcp_install import McpAgent, home_paths, load_json, server_binary
from memor.types import Artifact

CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"

#: The name ``install-proxy`` has always registered the server under.
MCP_NAME = "memor_retrieve"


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


def _turns(unit) -> list:
    from memor.feedback import stamped_turns_from_claude

    return stamped_turns_from_claude(unit.path)


def settings_path() -> Path:
    return Path.home() / ".claude" / "settings.json"


def _install_hook_logic(settings_path: Path, hook_command: str) -> None:
    """Core logic for install-hook, separated for testing."""
    if settings_path.exists():
        data = json.loads(settings_path.read_text())
    else:
        data = {}
    hooks = data.setdefault("hooks", {})
    prompt_hooks = hooks.setdefault("UserPromptSubmit", [])
    hook_cmd = {"type": "command", "command": hook_command, "timeout": 5000}
    entry = {"matcher": "", "hooks": [hook_cmd]}
    existing_idx = None
    for i, group in enumerate(prompt_hooks):
        for h in group.get("hooks", []):
            if "memor-hook" in h.get("command", ""):
                existing_idx = i
                break
        if existing_idx is not None:
            break
    if existing_idx is not None:
        prompt_hooks[existing_idx] = entry
    else:
        prompt_hooks.append(entry)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps(data, indent=2))


def _edit_claude(install: bool) -> list[tuple[Path, bool]]:
    from memor.proxy import install as proxy

    path = proxy._claude_user_config_path()
    before = load_json(path)
    if install:
        server_binary()
        proxy.register_mcp_claude()
    else:
        proxy._drop_mcp_entry(path)
    return [(path, load_json(path) != before)]


def _mcp_registered() -> bool:
    from memor.proxy import install as proxy

    return MCP_NAME in (load_json(proxy._claude_user_config_path()).get("mcpServers") or {})


def _ask(exe: str, *, hook: bool, mcp: bool) -> list[Problem]:
    """What Claude Code itself says. It can be asked about servers, not hooks."""
    problems = []
    if hook and load_json(settings_path()).get("disableAllHooks"):
        problems.append(Problem("`disableAllHooks` is on in its settings, so nothing is recalled"))
    if mcp:
        code, out = run_cli([exe, "mcp", "get", MCP_NAME])
        if code and "No MCP server" in out:
            problems.append(Problem("Claude Code does not list memor's tools",
                                    "memor install-mcp --agent claude"))
        elif "Failed to connect" in out:
            problems.append(Problem("Claude Code cannot start memor's tools",
                                    "memor install-mcp --agent claude"))
        elif code:
            raise RuntimeError(out)
    return problems


AGENT = Agent(
    "claude", "Claude Code",
    sources=(Source("claude_projects_dir", lambda: CLAUDE_PROJECTS_DIR, scan_claude_units),),
    turns=_turns,
    hook=Hook(lambda: [settings_path()], _install_hook_logic, remove_prompt_hook,
              has_memor_hook,
              after_removal="Cursor loads this same hook, so it stops recalling too."),
    mcp=McpAgent(home_paths(".claude", ".claude.json"), _edit_claude, _mcp_registered),
    cli=("claude",), ask=_ask)
