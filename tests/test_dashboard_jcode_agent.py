"""jcode must appear in the dashboard the way kimi and goose do.

An agent that ingests but never shows up in the UI is invisible work: the
per-agent breakdown, the navigation and the recall table all key off these
lists, so missing one silently drops jcode from that view.
"""
from __future__ import annotations

from pathlib import Path

import memor.hook_server as hook_server

INDEX = Path(__file__).resolve().parents[1] / "memor" / "dashboard" / "static" / "index.html"


def _html() -> str:
    return INDEX.read_text()


def test_jcode_is_a_core_agent():
    """CORE_AGENTS drives the per-agent breakdown and filter chips."""
    html = _html()
    line = next(l for l in html.splitlines() if "var CORE_AGENTS" in l)
    assert "jcode" in line, "jcode missing from CORE_AGENTS"
    # The agents it should sit alongside are still there.
    for peer in ("kimi", "goose", "claude"):
        assert peer in line


def test_every_core_agent_has_a_display_label():
    """Agents are identified by name, not colour, so the name must be right.

    agentLabel() falls back to capitalising the id, which hides an agent added
    to CORE_AGENTS and forgotten here until its name needs more than that.
    """
    html = _html()
    line = next(l for l in html.splitlines() if "var CORE_AGENTS" in l)
    agents = [a.strip().strip("'\"") for a in
              line.split("[", 1)[1].split("]", 1)[0].split(",")]
    labels = html.split("function agentLabel(agent) {", 1)[1].split("};", 1)[0]
    for agent in agents:
        assert f"{agent}: '" in labels, f"{agent} has no label in agentLabel()"
    assert "jcode: 'Jcode'" in labels


def test_hook_server_accepts_a_jcode_stamp():
    """detect_agent gates on an allow-list; jcode has to be on it."""
    assert hook_server.detect_agent({"_memor_agent": "jcode"}) == "jcode"
