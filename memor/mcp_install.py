"""Register memor's MCP server with each agent, in the file that agent reads.

The formats come from what each agent's own CLI writes or loads, except
Cursor's, which is documented but has no CLI to check against. Every entry
stamps ``MEMOR_HOOK_AGENT``: without it the server files the agent's recalls
under another name.
"""
from __future__ import annotations

import json
import os
import re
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


def _env_dir(var: str, default: Path) -> Path:
    value = os.environ.get(var, "").strip()
    return Path(value).expanduser() if value else default


def _xdg_config() -> Path:
    return _env_dir("XDG_CONFIG_HOME", Path.home() / ".config")


# -- JSON configs -----------------------------------------------------------

def _load_json(path: Path) -> dict:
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

    data = _load_json(path)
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


def _stdio(agent: str, **extra) -> dict:
    return {**extra, "command": server_binary(), "args": [],
            "env": {"MEMOR_HOOK_AGENT": agent}}


def _opencode_entry() -> dict:
    return {"type": "local", "command": [server_binary()], "enabled": True,
            "environment": {"MEMOR_HOOK_AGENT": "opencode"}}


def _kimi_paths() -> list[Path]:
    """The old kimi-cli and its successor, Kimi Code, whichever are present."""
    from memor.ingest.kimi import kimi_code_home

    new = kimi_code_home()
    old = _env_dir("KIMI_SHARE_DIR", Path.home() / ".kimi")
    return [d / "mcp.json" for d in (new, old) if d.is_dir()] or [new / "mcp.json"]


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


# -- Goose: YAML, edited as text so comments and ordering survive -----------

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
    return _xdg_config() / "goose" / "config.yaml"


def _edit_goose(install: bool) -> list[tuple[Path, bool]]:
    from memor.proxy.install import _write_text_atomic

    path = _goose_path()
    before = path.read_text(encoding="utf-8") if path.exists() else ""
    after = _edit_goose_yaml(before, install=install)
    if after != before:
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_text_atomic(path, after)
    return [(path, after != before)]


# -- Claude and Codex: also registered by install-proxy ---------------------

def _edit_claude(install: bool) -> list[tuple[Path, bool]]:
    from memor.proxy import install as proxy

    path = proxy._claude_user_config_path()
    before = _load_json(path)
    if install:
        server_binary()
        proxy.register_mcp_claude()
    else:
        proxy._drop_mcp_entry(path)
    return [(path, _load_json(path) != before)]


def _edit_codex(install: bool) -> list[tuple[Path, bool]]:
    from memor.proxy import install as proxy

    path = Path.home() / ".codex" / "config.toml"
    before = path.read_text(encoding="utf-8") if path.exists() else ""
    if install:
        server_binary()
        proxy.register_mcp_codex()
    else:
        proxy.unregister_mcp_codex()
    after = path.read_text(encoding="utf-8") if path.exists() else ""
    return [(path, after != before)]


# -- The agents -------------------------------------------------------------

@dataclass(frozen=True)
class McpAgent:
    label: str
    #: Any of these existing means the agent is in use on this machine.
    homes: Callable[[], list[Path]]
    #: Applies or removes the registration: [(file, whether it changed)].
    edit: Callable[[bool], list[tuple[Path, bool]]]
    note: str = "Restart it to load the tools."


def _json_agent(label: str, homes, paths, key: str, entry, **kw) -> McpAgent:
    def edit(install: bool) -> list[tuple[Path, bool]]:
        value = entry() if install else None
        targets = paths()
        for path in targets:  # refuse before writing any of them
            _load_json(path)
        return [(path, _edit_json(path, key, value)) for path in targets]
    return McpAgent(label, homes, edit, **kw)


def _home(*names: str) -> Callable[[], list[Path]]:
    return lambda: [Path.home() / n for n in names]


def _copilot_home() -> Path:
    return _env_dir("COPILOT_HOME", Path.home() / ".copilot")


MCP_AGENTS: dict[str, McpAgent] = {
    "claude": McpAgent("Claude Code", _home(".claude", ".claude.json"), _edit_claude),
    "codex": McpAgent("Codex CLI", _home(".codex"), _edit_codex),
    "cursor": _json_agent(
        "Cursor", _home(".cursor"), lambda: [Path.home() / ".cursor" / "mcp.json"],
        "mcpServers", lambda: _stdio("cursor"),
        note="Restart Cursor, and check memor is switched on in its MCP settings."),
    "copilot": _json_agent(
        "Copilot CLI", lambda: [_copilot_home()],
        lambda: [_copilot_home() / "mcp-config.json"],
        "mcpServers", lambda: _stdio("copilot", type="local", tools=["*"])),
    "kimi": _json_agent(
        "Kimi", lambda: [p.parent for p in _kimi_paths()], _kimi_paths,
        "mcpServers", lambda: _stdio("kimi")),
    "goose": McpAgent("Goose", lambda: [_goose_path().parent], _edit_goose),
    "jcode": _json_agent(
        "Jcode", _home(".jcode"), lambda: [Path.home() / ".jcode" / "mcp.json"],
        "servers", lambda: _stdio("jcode")),
    "cline": _json_agent(
        "Cline", lambda: [Path.home() / ".cline", *_cline_paths()[1:]], _cline_paths,
        "mcpServers", lambda: _stdio("cline", type="stdio")),
    # Plain opencode.json even beside an opencode.jsonc: OpenCode merges the
    # two, and rewriting the .jsonc would cost the user their comments.
    "opencode": _json_agent(
        "OpenCode", lambda: [_xdg_config() / "opencode"],
        lambda: [_xdg_config() / "opencode" / "opencode.json"], "mcp", _opencode_entry),
}


def detected_agents() -> list[str]:
    return [name for name, agent in MCP_AGENTS.items()
            if any(p.exists() for p in agent.homes())]


def _remember(agent: str, wanted: bool) -> None:
    from memor.config import load_config, save_config

    config = load_config()
    chosen = set(config.get("mcp_agents") or [])
    updated = chosen | {agent} if wanted else chosen - {agent}
    if updated != chosen:
        config["mcp_agents"] = sorted(updated)
        save_config(config)


def install(agent: str) -> list[tuple[Path, bool]]:
    result = MCP_AGENTS[agent].edit(True)
    _remember(agent, True)
    return result


def uninstall(agent: str) -> list[tuple[Path, bool]]:
    result = MCP_AGENTS[agent].edit(False)
    _remember(agent, False)
    return result


def sync_after_proxy_uninstall(agent: str) -> None:
    """Undo what restoring an agent's config backup did to the registration.

    The backup is the whole file as it was before the proxy. It may predate a
    registration the user asked for, or hold one they have since removed.
    """
    from memor.config import load_config

    if agent in MCP_AGENTS:
        MCP_AGENTS[agent].edit(agent in (load_config().get("mcp_agents") or []))
