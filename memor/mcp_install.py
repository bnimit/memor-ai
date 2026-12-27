"""Register memor's MCP server with each agent, in the file that agent reads.

The formats come from what each agent's own CLI writes or loads, except
Cursor's, which is documented but has no CLI to check against. Every entry
stamps ``MEMOR_HOOK_AGENT``: without it the server files the agent's recalls
under another name.
"""
from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

SERVER_NAME = "memor"


class McpConfigError(Exception):
    """An agent's config cannot be changed safely. Nothing was written."""


def server_binary() -> str:
    binary = shutil.which("memor-retrieve-mcp")
    if not binary:
        raise McpConfigError(
            "memor-retrieve-mcp not found on PATH. Did you install memor-cli?")
    return binary


def env_dir(var: str, default: Path) -> Path:
    value = os.environ.get(var, "").strip()
    return Path(value).expanduser() if value else default


def xdg_config() -> Path:
    return env_dir("XDG_CONFIG_HOME", Path.home() / ".config")


# -- JSON configs -----------------------------------------------------------

def load_json(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError as exc:
        # Often comments. Rewriting would drop them, so leave it to the user.
        raise McpConfigError(f"{path} is not plain JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise McpConfigError(f"{path} does not hold a JSON object")
    return data


def _edit_json(path: Path, key: str, entry: dict | None) -> bool:
    """Set (or with None, drop) memor's entry under ``key``. True if changed."""
    from memor.proxy.install import _write_json_atomic

    data = load_json(path)
    servers = data.get(key)
    if servers is None:
        servers = {}
    if not isinstance(servers, dict):
        raise McpConfigError(f"{key!r} in {path} is not an object")
    old = servers.get(SERVER_NAME)
    if entry is None:
        if SERVER_NAME not in servers:
            return False
        del servers[SERVER_NAME]
        data[key] = servers
        if not servers:
            del data[key]
    else:
        # Settings the user added to our entry, such as a timeout, are kept.
        new = {**old, **entry} if isinstance(old, dict) else entry
        if new == old:
            return False
        servers[SERVER_NAME] = new
        data[key] = servers
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_json_atomic(path, data)
    return True


def stdio(agent: str, **extra) -> dict:
    return {**extra, "command": server_binary(), "args": [],
            "env": {"MEMOR_HOOK_AGENT": agent}}


# -- Describing an agent ----------------------------------------------------

@dataclass(frozen=True)
class McpAgent:
    #: Any of these existing means the agent is in use on this machine.
    homes: Callable[[], list[Path]]
    #: Applies or removes the registration: [(file, whether it changed)].
    edit: Callable[[bool], list[tuple[Path, bool]]]
    registered: Callable[[], bool]
    note: str = "Restart it to load the tools."


def json_agent(homes, paths, key: str, entry, **kw) -> McpAgent:
    """An agent that keeps its servers under ``key`` in JSON files."""
    def edit(install: bool) -> list[tuple[Path, bool]]:
        value = entry() if install else None
        targets = paths()
        for path in targets:  # refuse before writing any of them
            load_json(path)
        return [(path, _edit_json(path, key, value)) for path in targets]

    def registered() -> bool:
        return any(SERVER_NAME in (load_json(p).get(key) or {}) for p in paths())
    return McpAgent(homes, edit, registered, **kw)


def home_paths(*names: str) -> Callable[[], list[Path]]:
    return lambda: [Path.home() / n for n in names]


# -- Installing -------------------------------------------------------------

def mcp_agents() -> dict:
    """The agents that can be given memor's tools, by name."""
    from memor.agents import all_agents

    return {agent.name: agent for agent in all_agents() if agent.mcp}


def detected_agents() -> list[str]:
    return [name for name, agent in mcp_agents().items()
            if any(p.exists() for p in agent.mcp.homes())]


def _remember(agent: str, wanted: bool) -> None:
    from memor.config import load_config, save_config

    config = load_config()
    chosen = set(config.get("mcp_agents") or [])
    updated = chosen | {agent} if wanted else chosen - {agent}
    if updated != chosen:
        config["mcp_agents"] = sorted(updated)
        save_config(config)


def install(agent: str) -> list[tuple[Path, bool]]:
    result = mcp_agents()[agent].mcp.edit(True)
    _remember(agent, True)
    return result


def uninstall(agent: str) -> list[tuple[Path, bool]]:
    result = mcp_agents()[agent].mcp.edit(False)
    _remember(agent, False)
    return result


def sync_after_proxy_uninstall(agent: str) -> None:
    """Undo what restoring an agent's config backup did to the registration.

    The backup is the whole file as it was before the proxy. It may predate a
    registration the user asked for, or hold one they have since removed.
    """
    from memor.config import load_config

    known = mcp_agents().get(agent)
    if known:
        known.mcp.edit(agent in (load_config().get("mcp_agents") or []))
