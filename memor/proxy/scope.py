"""Work out which project a proxied request belongs to, from the request itself.

A hook is launched by the agent inside a working directory, so it knows the
project for free. A proxy is handed an HTTP request and nothing else. The
original code asked for an ``x-memor-project`` header, no client sends one, and
so every proxied request resolved to ``"unknown"`` -- a project with zero
artifacts. Recall ran on all 4,056 requests over four days and returned nothing
every time.

The request does carry the answer, twice over. Agents state their working
directory in the system prompt, and the conversation is full of absolute file
paths in tool calls. Both are read here, cheapest and most explicit first:

1. an explicit working-directory line in the system prompt
2. the git root shared by the absolute paths the conversation touched

Nothing here guesses. If neither yields a directory that exists on disk with a
git root, the caller keeps its existing fallback.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

#: Codex wraps the working directory in ``<cwd>``. The path may contain spaces,
#: so this stops at the closing tag rather than at the first space.
_CWD_TAG = re.compile(r"<cwd>\s*(.*?)\s*</cwd>", re.IGNORECASE | re.DOTALL)

#: Looser declarations. Matched case-insensitively; a form that does not appear
#: here simply falls through to the path evidence. ``<cwd>`` is not in this
#: pattern: the tag matcher owns it, and a path with a space must survive.
_CWD_LABEL = re.compile(
    r"(?:working directory|cwd|workspace(?:\s+root)?|project\s+root)\s*[:=]\s*"
    r"[\"'`]?(/[^\s\"'`\n<>]+)",
    re.IGNORECASE,
)

#: Opening user turns scanned for a declared directory. Codex sends its
#: ``<environment_context>`` as a user message of its own, after the one
#: carrying AGENTS.md, so the first turn alone can miss it.
_USER_TURNS_SCANNED = 3

#: Tool inputs that name a file. Mirrors memor.trajectory.
_PATH_KEYS = ("file_path", "notebook_path", "path", "filePath", "cwd")

#: Ceiling on the system text scanned for a working-directory line. System
#: prompts run to tens of kilobytes and the declaration is near the top.
_SYSTEM_SCAN_CHARS = 8_000

#: Ceiling on tool calls inspected for paths. This runs on the request path
#: alongside compression, and a long conversation must not make it slower.
_MAX_TOOL_BLOCKS = 400


def _system_text(body: dict) -> str:
    # Anthropic's ``system``; the Responses API calls it ``instructions``.
    system = body.get("system")
    if system is None:
        system = body.get("instructions")
    if isinstance(system, str):
        return system[:_SYSTEM_SCAN_CHARS]
    if isinstance(system, list):
        parts = []
        for block in system:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
            elif isinstance(block, str):
                parts.append(block)
            if sum(len(p) for p in parts) > _SYSTEM_SCAN_CHARS:
                break
        return "\n".join(parts)[:_SYSTEM_SCAN_CHARS]
    return ""


def _declared_directories(body: dict) -> list[str]:
    """Working directories the agent stated, best candidate first.

    An explicit ``<cwd>`` beats a loose ``cwd:`` label, and a later mention
    beats an earlier one. Codex puts ``<environment_context>`` after AGENTS.md,
    and AGENTS.md often contains an example path that is not this checkout.
    The first regex hit is not the answer; each candidate is tried until one
    resolves.
    """
    tagged: list[str] = []
    labeled: list[str] = []
    for text in (_system_text(body), _first_user_text(body)):
        if not text:
            continue
        tagged.extend(
            match.group(1).strip()
            for match in _CWD_TAG.finditer(text)
            if match.group(1).strip()
        )
        labeled.extend(match.group(1) for match in _CWD_LABEL.finditer(text))
    return list(reversed(tagged)) + list(reversed(labeled))


def _first_user_text(body: dict) -> str:
    """Agents often restate the environment in the opening user turns."""
    messages, limit = body.get("messages"), 1
    if messages is None:
        messages, limit = body.get("input"), _USER_TURNS_SCANNED  # Responses
    if isinstance(messages, str):
        return messages[:_SYSTEM_SCAN_CHARS]
    texts: list[str] = []
    for message in messages or []:
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        text = ""
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            for block in content:
                if (isinstance(block, dict)
                        and block.get("type") in ("text", "input_text")):
                    text = block.get("text", "")
                    break
        texts.append(text[:_SYSTEM_SCAN_CHARS])
        if len(texts) >= limit:
            break
    return "\n".join(texts)


def _absolute_path(params: dict) -> str | None:
    for key in _PATH_KEYS:
        value = params.get(key)
        if isinstance(value, str) and value.startswith("/"):
            return value
    return None


def _args_dict(args) -> dict | None:
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except (json.JSONDecodeError, ValueError):
            return None
    return args if isinstance(args, dict) else None


def _touched_paths(body: dict) -> list[str]:
    """Absolute paths named by tool calls, newest first."""
    found: list[str] = []
    seen = 0

    def take(params: dict | None) -> bool:
        nonlocal seen
        if not isinstance(params, dict):
            return False
        seen += 1
        path = _absolute_path(params)
        if path:
            found.append(path)
        return seen > _MAX_TOOL_BLOCKS

    for message in reversed(body.get("messages", []) or []):
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            if take(block.get("input") if isinstance(block.get("input"), dict) else None):
                return found
    # Responses calls carry the arguments as a JSON string on the item itself.
    # There is no ``messages`` array, so the walk above finds nothing.
    for item in reversed(body.get("input", []) or []):
        if not isinstance(item, dict):
            continue
        if item.get("type") not in (
            "function_call", "custom_tool_call", "local_shell_call",
        ):
            continue
        if take(_args_dict(item.get("arguments", item.get("input")))):
            return found
    return found


def _project_for(directory: str) -> str | None:
    """Resolve a directory to a project name, or None if it is not one.

    Deliberately strict: the path has to exist and sit inside a git checkout.
    A plausible-looking string that is not a real repository is worse than no
    answer, because it would scope recall to a bucket that cannot be right.
    """
    try:
        path = Path(directory)
        if not path.exists():
            path = path.parent
            if not path.exists():
                return None
        from memor.project import _find_git_root

        root = _find_git_root(path.resolve())
        return root.name if root else None
    except (OSError, ValueError):
        return None


def resolve_request_project(project_hint: str, body: dict) -> str:
    """Project for a proxied request: explicit header, else the body's evidence."""
    if project_hint:
        from memor.project import resolve_project

        return resolve_project(project_hint)
    return project_from_body(body) or "unknown"


def project_from_body(body: dict) -> str | None:
    """Best available project for a proxied request, or None if undeterminable."""
    if not isinstance(body, dict):
        return None

    for declared in _declared_directories(body):
        project = _project_for(declared)
        if project:
            return project

    # Fall back to where the work actually happened. The mode rather than the
    # newest path: one stray read outside the tree should not move the scope.
    votes = Counter()
    for raw in _touched_paths(body):
        project = _project_for(raw)
        if project:
            votes[project] += 1
    if votes:
        return votes.most_common(1)[0][0]
    return None
