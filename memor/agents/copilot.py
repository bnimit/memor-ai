"""Copilot CLI."""
from __future__ import annotations

import json
from pathlib import Path

from memor.agents import Agent, Hook, Problem, run_cli
from memor.mcp_install import env_dir, json_agent, stdio


def _copilot_home() -> Path:
    return env_dir("COPILOT_HOME", Path.home() / ".copilot")


def _install_hook_logic_copilot(hooks_path: Path, hook_command: str) -> None:
    if hooks_path.exists():
        data = json.loads(hooks_path.read_text())
    else:
        data = {"version": 1, "hooks": {}}
    data.setdefault("version", 1)
    hooks = data.setdefault("hooks", {})
    prompt_hooks = hooks.setdefault("userPromptSubmitted", [])
    entry = {"type": "command", "bash": hook_command, "timeoutSec": 5}
    existing_idx = None
    for i, h in enumerate(prompt_hooks):
        if "memor-hook" in h.get("bash", ""):
            existing_idx = i
            break
    if existing_idx is not None:
        prompt_hooks[existing_idx] = entry
    else:
        prompt_hooks.append(entry)
    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    hooks_path.write_text(json.dumps(data, indent=2))


def _remove(path: Path) -> bool:
    data = json.loads(path.read_text())
    entries = data["hooks"]["userPromptSubmitted"]
    kept = [e for e in entries if "memor-hook" not in str(e.get("bash", ""))]
    if len(kept) == len(entries):
        return False
    data["hooks"]["userPromptSubmitted"] = kept
    if not kept:
        del data["hooks"]["userPromptSubmitted"]
    if data == {"version": 1, "hooks": {}}:
        path.unlink()
    else:
        path.write_text(json.dumps(data, indent=2))
    return True


def _ask(exe: str, *, hook: bool, mcp: bool) -> list[Problem]:
    if not mcp:
        return []
    code, out = run_cli([exe, "mcp", "get", "memor"])
    if code and "not found" in out.lower():
        return [Problem("Copilot does not list memor's tools", "memor install-mcp --agent copilot")]
    if code:
        raise RuntimeError(out)
    if "Status: Disabled" in out:
        return [Problem("memor's tools are switched off in Copilot", "copilot mcp enable memor")]
    return []


AGENT = Agent(
    "copilot", "Copilot CLI",
    hook=Hook(lambda: [Path.home() / ".copilot" / "hooks" / "memor.json"],
              _install_hook_logic_copilot, _remove,
              reply=lambda text: {"additionalContext": text}),
    mcp=json_agent(lambda: [_copilot_home()], lambda: [_copilot_home() / "mcp-config.json"],
                   "mcpServers", lambda: stdio("copilot", type="local", tools=["*"])),
    cli=("copilot",), ask=_ask)
