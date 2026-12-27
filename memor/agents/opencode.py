"""OpenCode."""
from __future__ import annotations

import re

from memor.agents import Agent, Problem, run_cli
from memor.mcp_install import json_agent, server_binary, xdg_config


def _opencode_entry() -> dict:
    return {"type": "local", "command": [server_binary()], "enabled": True,
            "environment": {"MEMOR_HOOK_AGENT": "opencode"}}


def _ask(exe: str, *, hook: bool, mcp: bool) -> list[Problem]:
    if not mcp:
        return []
    code, out = run_cli([exe, "mcp", "list"])
    if code:
        raise RuntimeError(out)
    entry = re.search(r"\bmemor\b\W+(connected|disabled|failed|needs)", out)
    if not entry:
        return [Problem("OpenCode does not list memor's tools",
                        "memor install-mcp --agent opencode")]
    if entry.group(1) != "connected":
        return [Problem(f"OpenCode reports memor's tools as {entry.group(1)}",
                        "memor install-mcp --agent opencode")]
    return []


# Plain opencode.json even beside an opencode.jsonc: OpenCode merges the two,
# and rewriting the .jsonc would cost the user their comments.
AGENT = Agent(
    "opencode", "OpenCode",
    mcp=json_agent(lambda: [xdg_config() / "opencode"],
                   lambda: [xdg_config() / "opencode" / "opencode.json"], "mcp",
                   _opencode_entry),
    cli=("opencode",), ask=_ask)
