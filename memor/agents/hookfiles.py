"""Editing the hook files agents share a format for."""
from __future__ import annotations

import json
from pathlib import Path


def stamp(agent: str, hook_command: str) -> str:
    """Prefix the hook command so memor-hook can label the calling agent."""
    return f"env MEMOR_HOOK_AGENT={agent} {hook_command}"


def without_memor_hook(groups: list) -> list:
    """Hook groups minus memor's handler, keeping everyone else's.

    Handles both shapes: Codex's nested groups, and the flat entries memor
    itself once wrote.
    """
    kept = []
    for group in groups:
        if not isinstance(group, dict):
            kept.append(group)
            continue
        if "memor-hook" in str(group.get("command", "")):
            continue
        handlers = group.get("hooks")
        if isinstance(handlers, list):
            others = [h for h in handlers if not (
                isinstance(h, dict) and "memor-hook" in str(h.get("command", "")))]
            if len(others) != len(handlers):
                if not others:
                    continue
                group = {**group, "hooks": others}
        kept.append(group)
    return kept


def read_prompt_hooks(hooks_path: Path) -> tuple[dict, list]:
    """The file's data and its UserPromptSubmit groups; empty if unusable."""
    try:
        data = json.loads(hooks_path.read_text())
        groups = data["hooks"]["UserPromptSubmit"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}, []
    return (data, groups) if isinstance(groups, list) else ({}, [])


def has_memor_hook(hooks_path: Path) -> bool:
    _, groups = read_prompt_hooks(hooks_path)
    return without_memor_hook(groups) != groups


def remove_prompt_hook(path: Path) -> bool:
    """Take memor's recall hook out of a ``UserPromptSubmit`` list."""
    data, groups = read_prompt_hooks(path)
    kept = without_memor_hook(groups)
    if len(kept) == len(groups) and kept == groups:
        return False
    data["hooks"]["UserPromptSubmit"] = kept
    if not kept:
        del data["hooks"]["UserPromptSubmit"]
    path.write_text(json.dumps(data, indent=2))
    return True
