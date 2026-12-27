"""Codex CLI."""
from __future__ import annotations

import json
from pathlib import Path

from memor.agents import Agent, Hook, Problem, Source, json_rpc, run_cli
from memor.agents.hookfiles import (
    has_memor_hook,
    read_prompt_hooks,
    remove_prompt_hook,
    without_memor_hook,
)
from memor.ingest.codex import CODEX_SESSIONS_DIR, parse_session, scan_codex_sessions
from memor.ingest.sources import IngestUnit
from memor.mcp_install import McpAgent, home_paths, server_binary
from memor.types import Artifact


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
            return parse_session(p, project=proj, filter_noise=True,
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


def _turns(unit) -> list:
    from memor.feedback import stamped_turns_from_codex

    return stamped_turns_from_codex(unit.path)


def codex_legacy_hooks_path(home: Path | None = None) -> Path:
    """Where memor used to write the Codex hook. Codex never read it."""
    return (home or Path.home()) / ".codex" / "hooks" / "hooks.json"


def _install_hook_logic_codex(hooks_path: Path, hook_command: str) -> None:
    """Register the recall hook in Codex's ``~/.codex/hooks.json``.

    Codex takes matcher groups holding typed handlers, as Claude Code does,
    and drops any other shape without a warning.
    """
    if hooks_path.exists():
        data = json.loads(hooks_path.read_text())
    else:
        data = {}
    hooks = data.setdefault("hooks", {})
    hooks["UserPromptSubmit"] = without_memor_hook(
        hooks.get("UserPromptSubmit") or []) + [
        {"hooks": [{"type": "command", "command": hook_command, "timeout": 5}]}]
    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    hooks_path.write_text(json.dumps(data, indent=2))


def _remove_legacy_codex_hook(hooks_path: Path) -> None:
    """Take memor's entry out of the old file; drop the file if it was all ours."""
    data, groups = read_prompt_hooks(hooks_path)
    kept = without_memor_hook(groups)
    if len(kept) == len(groups):
        return
    if kept:
        data["hooks"]["UserPromptSubmit"] = kept
    else:
        del data["hooks"]["UserPromptSubmit"]
    if data == {"hooks": {}}:
        hooks_path.unlink()
    else:
        hooks_path.write_text(json.dumps(data, indent=2))


def _install(path: Path, command: str) -> None:
    _install_hook_logic_codex(path, command)
    _remove_legacy_codex_hook(codex_legacy_hooks_path())


def _remove(path: Path) -> bool:
    _remove_legacy_codex_hook(codex_legacy_hooks_path())
    return remove_prompt_hook(path)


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


def _mcp_registered() -> bool:
    path = Path.home() / ".codex" / "config.toml"
    return path.exists() and "[mcp_servers.memor_retrieve]" in path.read_text(encoding="utf-8")


def _listed_hooks(exe: str) -> list[dict]:
    """The hooks Codex has loaded, asked of its app server."""
    asks = [{"id": 1, "method": "initialize", "params": {
                "clientInfo": {"name": "memor", "version": "1"},
                "capabilities": {"experimentalApi": True}}},
            {"method": "initialized"},
            {"id": 2, "method": "hooks/list", "params": {"cwds": [str(Path.home())]}}]
    reply = json_rpc([exe, "app-server"], asks, want=2)
    return [h for entry in reply.get("data") or [] for h in entry.get("hooks") or []]


def _ask(exe: str, *, hook: bool, mcp: bool) -> list[Problem]:
    problems = []
    if mcp:
        code, out = run_cli([exe, "mcp", "list", "--json"], stderr=False)
        if code:
            raise RuntimeError(out)
        entry = next((s for s in json.loads(out) if s.get("name") == "memor_retrieve"), None)
        if entry is None:
            problems.append(Problem("Codex does not list memor's tools",
                                    "memor install-mcp --agent codex"))
        elif not entry.get("enabled", True):
            problems.append(Problem("memor's tools are switched off in ~/.codex/config.toml"))
    if hook:
        ours = [h for h in _listed_hooks(exe) if "memor-hook" in str(h.get("command"))]
        if not ours:
            problems.append(Problem("Codex has not loaded the recall hook",
                                    "memor install-hook --agent codex"))
        elif not any(h.get("enabled", True) for h in ours):
            problems.append(Problem("the recall hook is switched off in Codex's /hooks"))
        elif all(h.get("trustStatus") in ("untrusted", "modified") for h in ours):
            problems.append(Problem("the recall hook is waiting for your approval, and does "
                                    "not run until then", "start codex and run /hooks"))
    return problems


AGENT = Agent(
    "codex", "Codex CLI",
    sources=(Source("codex_sessions_dir", lambda: CODEX_SESSIONS_DIR, scan_codex_units),),
    turns=_turns,
    hook=Hook(lambda: [Path.home() / ".codex" / "hooks.json"], _install, _remove, has_memor_hook,
              after_install="Codex runs a hook only once you trust it: start codex, run /hooks,\n"
                            "and approve memor-hook. Until then no memories are recalled."),
    mcp=McpAgent(home_paths(".codex"), _edit_codex, _mcp_registered),
    cli=("codex",), ask=_ask, confirms=("hook", "tools"))
