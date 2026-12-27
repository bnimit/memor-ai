"""The agents memor works with, each described by one ``Agent`` in its own module.

Everything else -- the daemon, the feedback loop, ``install-hook``,
``install-mcp``, ``doctor`` and the dashboard -- reads these descriptions and
names no agent itself, so adding one means adding a module here.

An agent can also be added from outside memor:

* Its sessions, by writing them as JSON lines into ``~/.memor/turns``. See
  ``memor.ingest.turns``. No code runs inside memor, so any language will do.
* The rest, by a Python package that exposes an ``Agent`` as an entry point in
  the group ``memor.agents``, named after the agent.
"""
from __future__ import annotations

import json
import re
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from memor.mcp_install import McpAgent

#: In the order they are listed to the user.
BUILTIN = ("claude", "codex", "cursor", "copilot", "kimi", "goose", "jcode",
           "cline", "opencode")


@dataclass(frozen=True)
class Source:
    """One place an agent keeps its sessions."""
    #: The keyword ``scan_all_sources`` takes to read it from somewhere else.
    key: str
    default: Callable[[], Path]
    scan: Callable[[Path], list]


def _claude_reply(text: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                   "additionalContext": text}}


@dataclass(frozen=True)
class Hook:
    """How memor hooks into an agent's prompts."""
    #: The files it is written to: one per installed version of the agent.
    paths: Callable[[], list[Path]]
    install: Callable[[Path, str], None]
    #: Takes a file that exists; True if memor's hook was in it.
    remove: Callable[[Path], bool]
    present: Callable[[Path], bool] | None = None
    binary: str = "memor-hook"
    after_install: str = ""
    after_removal: str = ""
    #: What the hook prints for the agent to add to the prompt.
    reply: Callable[[str], dict] = _claude_reply
    plain_text: bool = False

    def installed_in(self) -> list[Path]:
        found = []
        for path in self.paths():
            try:
                here = self.present(path) if self.present else self.binary in path.read_text()
            except (OSError, ValueError):
                continue
            if here:
                found.append(path)
        return found


@dataclass(frozen=True)
class Problem:
    text: str
    fix: str = ""


@dataclass(frozen=True)
class Agent:
    name: str
    label: str
    sources: tuple[Source, ...] = ()
    #: The id recalls from this session were logged under.
    session_id: Callable[[object], str] = field(
        default=lambda unit: unit.path.stem if getattr(unit, "path", None) else "")
    #: The session as ``[(epoch, role, lowercased text)]``, to judge which
    #: recalled memories it used. Without it they stay unjudged.
    turns: Callable[[object], list] | None = None
    hook: Hook | None = None
    mcp: "McpAgent | None" = None
    #: Names its command goes by, and a function that asks that command whether
    #: memor is loaded. It raises if the command gave no usable answer.
    cli: tuple[str, ...] = ()
    ask: Callable[..., list[Problem]] | None = None
    #: Which of "hook" and "tools" that answer covers.
    confirms: tuple[str, ...] = ("tools",)


def _external() -> dict:
    from importlib.metadata import entry_points

    return {ep.name: ep for ep in entry_points(group="memor.agents")
            if ep.name not in BUILTIN}


def get(name: str) -> Agent | None:
    """The agent called ``name``, loading only its own module."""
    if name in BUILTIN:
        return import_module(f"memor.agents.{name}").AGENT
    entry = _external().get(name)
    return _load(entry) if entry else None


def _load(entry) -> Agent | None:
    """A broken package must not take the other agents down with it."""
    try:
        agent = entry.load()
    except Exception as exc:
        print(f"memor: agent {entry.name!r} could not be loaded ({exc})")
        return None
    return agent if isinstance(agent, Agent) else None


def all_agents() -> list[Agent]:
    found = [get(name) for name in BUILTIN]
    return found + [a for a in map(_load, _external().values()) if a]


# -- For ``Agent.ask`` ------------------------------------------------------

#: Some CLIs take five seconds just to start.
ASK_TIMEOUT = 25
_COLOUR_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def run_cli(command: list[str], *, stderr: bool = True) -> tuple[int, str]:
    """Run an agent's CLI from the home folder: ``(exit code, output)``."""
    done = subprocess.run(
        command, cwd=Path.home(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if stderr else subprocess.DEVNULL,
        text=True, errors="replace", timeout=ASK_TIMEOUT)
    return done.returncode, _COLOUR_RE.sub("", done.stdout)


def json_rpc(command: list[str], messages: list[dict], *, want: int, env=None) -> dict:
    """Send ``messages`` to a stdio JSON-RPC server; the result of id ``want``."""
    server = subprocess.Popen(
        command, cwd=Path.home(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, env=env)
    timer = threading.Timer(ASK_TIMEOUT, server.kill)
    timer.start()
    try:
        for message in messages:
            server.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        server.stdin.flush()
        for line in server.stdout:
            try:
                reply = json.loads(line)
            except ValueError:
                continue
            if reply.get("id") == want and "method" not in reply:
                if "error" in reply:
                    raise RuntimeError(reply["error"].get("message", "error"))
                return reply["result"]
        raise RuntimeError("it stopped without answering")
    finally:
        timer.cancel()
        server.kill()
        server.communicate()
