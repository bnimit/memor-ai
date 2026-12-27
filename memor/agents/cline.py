"""Cline: the CLI and the editor extension."""
from __future__ import annotations

from pathlib import Path

from memor.agents import Agent
from memor.mcp_install import json_agent, stdio


def _cline_paths() -> list[Path]:
    """The Cline CLI's file and, for each editor that has it, the extension's."""
    from memor.proxy.vscode_settings import vscode_user_settings_path

    name = "cline_mcp_settings.json"
    extensions = [vscode_user_settings_path(app).parent / "globalStorage"
                  / "saoudrizwan.claude-dev" for app in ("Code", "Cursor")]
    paths = [d / "settings" / name for d in extensions if d.is_dir()]
    cli = Path.home() / ".cline"
    if cli.is_dir() or not paths:
        paths.insert(0, cli / "data" / "settings" / name)
    return paths


AGENT = Agent(
    "cline", "Cline",
    mcp=json_agent(lambda: [Path.home() / ".cline", *_cline_paths()[1:]], _cline_paths,
                   "mcpServers", lambda: stdio("cline", type="stdio")))
