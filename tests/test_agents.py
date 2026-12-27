"""One description per agent, and what the rest of memor reads from it."""
from __future__ import annotations

import json
import subprocess
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from memor import agents
from memor.agents import Agent, Hook, Problem, all_agents, check
from memor.cli import app
from memor.mcp_install import install

BIN = "/opt/bin/"
HOOKED = ["claude", "codex", "copilot", "kimi", "goose", "jcode"]


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    for var in ("XDG_CONFIG_HOME", "KIMI_CODE_HOME", "KIMI_SHARE_DIR", "COPILOT_HOME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("shutil.which", lambda name: name if "/" in name else BIN + name)
    monkeypatch.setattr("memor.config.STATE_DIR", tmp_path / ".memor")
    monkeypatch.setattr("memor.config.CONFIG_PATH", tmp_path / ".memor" / "config.json")
    monkeypatch.setattr("memor.embed.local.LocalEmbedder", lambda: type("E", (), {"dim": 4})())
    return tmp_path


def _run(*args):
    result = CliRunner().invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def test_every_builtin_agent_describes_itself():
    assert [a.name for a in all_agents()] == list(agents.BUILTIN)
    assert [a.name for a in all_agents() if a.hook] == HOOKED


@pytest.mark.parametrize("name", HOOKED)
def test_a_hook_can_be_installed_and_removed(home, name):
    hook = agents.get(name).hook
    assert hook.installed_in() == []
    _run("install-hook", "--agent", name)
    assert hook.installed_in() == hook.paths()
    assert "removed from" in _run("uninstall-hook", "--agent", name)
    assert hook.installed_in() == []
    assert "was not in" in _run("uninstall-hook", "--agent", name)
    assert not any("memor-" in p.read_text() for p in home.rglob("*") if p.is_file())


@pytest.mark.parametrize("name", ["claude", "codex", "copilot"])
def test_removing_a_json_hook_keeps_the_users_own(home, name):
    path = agents.get(name).hook.paths()[0]
    path.parent.mkdir(parents=True)
    event = "userPromptSubmitted" if name == "copilot" else "UserPromptSubmit"
    mine = {"type": "command", "bash": "mine"} if name == "copilot" else \
        {"hooks": [{"type": "command", "command": "mine"}]}
    before = {"version": 1, "hooks": {event: [mine]}, "other": True}
    path.write_text(json.dumps(before))
    _run("install-hook", "--agent", name)
    assert json.loads(path.read_text()) != before
    _run("uninstall-hook", "--agent", name)
    assert json.loads(path.read_text()) == before


def test_editing_the_kimi_hook_keeps_what_follows_it(home):
    """Reinstalling used to delete everything up to the next [[hooks]]."""
    path = home / ".kimi-code" / "config.toml"
    path.parent.mkdir()
    path.write_text('x = 1\n\n[[hooks]]\nevent = "UserPromptSubmit"\ncommand = "memor-hook"\n\n'
                    '[models.m]\nname = "m"\n\n[[hooks]]\nevent = "Stop"\ncommand = "mine"\n')
    _run("install-hook", "--agent", "kimi")
    data = tomllib.loads(path.read_text())
    assert data["models"] == {"m": {"name": "m"}} and len(data["hooks"]) == 2
    _run("uninstall-hook", "--agent", "kimi")
    assert tomllib.loads(path.read_text()) == {
        "x": 1, "models": {"m": {"name": "m"}}, "hooks": [{"event": "Stop", "command": "mine"}]}


def test_uninstall_hook_all_acts_on_every_agent_that_has_it(home):
    _run("install-hook", "--agent", "claude")
    _run("install-hook", "--agent", "goose")
    out = _run("uninstall-hook", "--all")
    assert "Claude Code: removed" in out and "Goose: removed" in out
    assert "Cursor" in out  # it loads Claude's hook
    assert not (home / ".agents" / "plugins" / "memor").exists()


@pytest.mark.parametrize("hooked", [True, False])
def test_removing_the_proxy_leaves_the_hook_as_the_user_had_it(home, hooked):
    from memor.proxy.install import install_agent_proxy, uninstall_agent_proxy

    if not hooked:
        _run("install-hook", "--agent", "claude")
    install_agent_proxy("claude", 8421)
    _run("install-hook" if hooked else "uninstall-hook", "--agent", "claude")
    uninstall_agent_proxy("claude")
    assert bool(agents.get("claude").hook.installed_in()) is hooked


# -- Asking the agents ------------------------------------------------------

def _answers(monkeypatch, name, code=0, out=""):
    def run(command, **_):
        assert command[0] == BIN + name
        return subprocess.CompletedProcess(command, code, out)
    monkeypatch.setattr(agents.subprocess, "run", run)


CODEX = json.dumps([{"name": "memor_retrieve", "enabled": True}])
GOOSE = "  extensions:\n    memor:\n      enabled: {}\n      name: memor\n    apps:\n      enabled: true\n"

#: Text each agent's own command printed, working and broken.
SAID = [
    ("claude", 0, "memor_retrieve:\n  Status: ✓ Connected\n", ""),
    ("claude", 0, "memor_retrieve:\n  Status: - Not checked (folder not trusted)\n", ""),
    ("claude", 0, "memor_retrieve:\n  Status: ✗ Failed to connect\n", "cannot start"),
    ("claude", 1, 'No MCP server named "memor_retrieve".', "does not list"),
    ("codex", 0, CODEX, ""),
    ("codex", 0, CODEX.replace("true", "false"), "switched off"),
    ("codex", 0, "[]", "does not list"),
    ("copilot", 0, "memor\n  Status: Enabled\n", ""),
    ("copilot", 0, "memor\n  Status: Disabled\n", "switched off"),
    ("goose", 0, GOOSE.format("true"), ""),
    ("goose", 0, GOOSE.format("false"), "switched off"),
    ("goose", 0, "  extensions:\n    apps:\n      enabled: true\n", "does not list"),
    ("opencode", 0, "•  ✓ memor \x1b[90mconnected\n", ""),
    ("opencode", 0, "•  ✗ memor \x1b[90mfailed\n", "failed"),
    ("opencode", 0, "No MCP servers configured", "does not list"),
]


@pytest.mark.parametrize("name,code,out,problem", SAID)
def test_what_an_agent_says_is_believed(home, monkeypatch, name, code, out, problem):
    install(name)
    _answers(monkeypatch, name, code, out)
    report = check.check(agents.get(name))
    assert [p.text for p in report.problems if problem in p.text] == [
        p.text for p in report.problems]
    assert bool(report.problems) is bool(problem)
    assert report.confirmed == ["tools"]


@pytest.mark.parametrize("hooks,problem", [
    ([{"command": "/opt/bin/memor-hook", "enabled": True, "trustStatus": "trusted"}], ""),
    ([{"command": "/opt/bin/memor-hook", "enabled": True, "trustStatus": "untrusted"}], "approval"),
    ([{"command": "/opt/bin/memor-hook", "enabled": False, "trustStatus": "trusted"}], "off"),
    ([{"command": "mine", "enabled": True, "trustStatus": "trusted"}], "not loaded"),
])
def test_codex_reports_whether_the_hook_may_run(home, monkeypatch, hooks, problem):
    _run("install-hook", "--agent", "codex")
    monkeypatch.setattr("memor.agents.codex.json_rpc", lambda *a, **k: {"data": [{"hooks": hooks}]})
    report = check.check(agents.get("codex"))
    assert [problem in p.text for p in report.problems] == ([True] if problem else [])


def test_an_agent_that_gives_no_answer_is_not_called_broken(home, monkeypatch):
    install("copilot")
    _answers(monkeypatch, "copilot", 1, "please sign in")
    report = check.check(agents.get("copilot"))
    assert (report.problems, report.confirmed) == ([], [])
    assert "please sign in" in report.note


def test_a_hook_whose_command_is_gone_is_reported(home, monkeypatch):
    _run("install-hook", "--agent", "kimi")
    monkeypatch.setattr("shutil.which", lambda name: None)
    report = check.check(agents.get("kimi"))
    assert "does not exist" in report.problems[0].text
    assert check.check(agents.get("goose")) is None  # never set up: not a fault


# -- From outside -----------------------------------------------------------

def test_a_package_can_add_an_agent(home, monkeypatch):
    path = home / ".zed" / "hook"

    def write(p, command):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(command)
    zed = Agent("zed", "Zed", hook=Hook(
        lambda: [path], write, lambda p: p.unlink() is None, plain_text=True),
        cli=("zed",), ask=lambda exe, hook, mcp: [Problem("off")], confirms=("hook",))

    class Entry:
        def __init__(self, name, agent):
            self.name, self.agent = name, agent

        def load(self):
            if self.agent is None:
                raise ImportError("broken")
            return self.agent
    monkeypatch.setattr(agents, "_external", lambda: {
        "zed": Entry("zed", zed), "bad": Entry("bad", None)})

    assert [a.name for a in all_agents()] == [*agents.BUILTIN, "zed"]
    _run("install-hook", "--agent", "zed")
    assert path.read_text().endswith("memor-hook")
    assert "!! Zed: off" in _run("doctor")
    from memor.hook_server import detect_agent, format_hook_response, serialize_hook_stdout
    assert detect_agent({"_memor_agent": "zed"}) == "zed"
    assert serialize_hook_stdout("zed", format_hook_response("zed", "hi")) == "hi"
