"""Ask each agent whether memor is really loaded.

A registration in a file proves only that memor wrote it. Twice memor wrote one
where the agent never looks, and everything seemed installed. So where an
agent's own command can report what it loaded, that is what is believed.
"""
from __future__ import annotations

import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from memor.agents import Agent, Problem, all_agents, json_rpc

#: memor's own commands as they appear in a config, with or without a folder.
_HOOK_COMMAND_RE = re.compile(r"""[^\s"'=]*memor-(?:jcode-)?hook\b""")


@dataclass
class Report:
    agent: Agent
    parts: list[str]
    #: Which of those the agent itself said it has loaded.
    confirmed: list[str] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    note: str = ""


def _missing_command(agent: Agent) -> list[Problem]:
    """The hook's command, if it is no longer there to run."""
    for path in agent.hook.installed_in():
        for command in set(_HOOK_COMMAND_RE.findall(path.read_text())):
            if not shutil.which(command):
                return [Problem(f"the hook in {path} runs {command}, which does not exist",
                                f"memor install-hook --agent {agent.name}")]
    return []


def _server_answers(agent: Agent) -> list[Problem]:
    command = shutil.which("memor-retrieve-mcp")
    if not command:
        return [Problem("memor-retrieve-mcp is not on PATH, so its tools cannot start",
                        "reinstall memor")]
    try:
        reply = json_rpc([command], [
            {"id": 1, "method": "initialize", "params": {}},
            {"id": 2, "method": "tools/list", "params": {}}], want=2,
            env={**os.environ, "MEMOR_HOOK_AGENT": agent.name})
        if reply.get("tools"):
            return []
        reason = "it offers no tools"
    except Exception as exc:
        reason = str(exc) or type(exc).__name__
    return [Problem(f"memor's MCP server does not work: {reason}")]


def check(agent: Agent, *, ask: bool = True) -> Report | None:
    """None when memor is not set up for this agent, which is not a fault."""
    hook = bool(agent.hook and agent.hook.installed_in())
    try:
        mcp = bool(agent.mcp and agent.mcp.registered())
    except Exception as exc:
        return Report(agent, [], problems=[Problem(f"its config cannot be read: {exc}")])
    if not hook and not mcp:
        return None
    report = Report(agent, [name for name, on in (("hook", hook), ("tools", mcp)) if on])
    if hook:
        report.problems += _missing_command(agent)
    exe = next(filter(None, map(shutil.which, agent.cli)), None)
    askable = bool(agent.ask and set(report.parts) & set(agent.confirms))
    if ask and exe and askable:
        try:
            report.problems += agent.ask(exe, hook=hook, mcp=mcp)
            report.confirmed = [p for p in report.parts if p in agent.confirms]
        except Exception as exc:
            first = (str(exc).strip() or type(exc).__name__).splitlines()[0]
            report.note = f"{agent.label} could not be asked: {first[:120]}"
    elif ask:
        if mcp:
            report.problems += _server_answers(agent)
        report.note = ("memor's side works, but " if mcp and not report.problems else "") + (
            f"{agent.label} has no way to be asked"
                       if not askable
                       else f"{agent.label}'s command is not on PATH")
    return report


def check_all(*, ask: bool = True) -> list[Report]:
    agents = all_agents()
    # At most four at once: some of these are heavy programs to start.
    with ThreadPoolExecutor(4) as pool:
        return [r for r in pool.map(lambda a: check(a, ask=ask), agents) if r]
