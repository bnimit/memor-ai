"""install-mcp / uninstall-mcp: the right file and shape for every agent."""
from __future__ import annotations

import io
import json
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner


from memor.cli import app
from memor.agents.goose import _edit_goose_yaml
from memor.mcp_install import McpConfigError, install, mcp_agents, uninstall

BIN = "/opt/bin/memor-retrieve-mcp"

#: Where each agent looks, checked against its own CLI (Cursor: its docs).
FILES = {
    "claude": (".claude.json", "mcpServers"),
    "codex": (".codex/config.toml", "mcp_servers"),
    "cursor": (".cursor/mcp.json", "mcpServers"),
    "copilot": (".copilot/mcp-config.json", "mcpServers"),
    "kimi": (".kimi-code/mcp.json", "mcpServers"),
    "goose": (".config/goose/config.yaml", None),
    "jcode": (".jcode/mcp.json", "servers"),
    "cline": (".cline/data/settings/cline_mcp_settings.json", "mcpServers"),
    "opencode": (".config/opencode/opencode.json", "mcp"),
}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    for var in ("XDG_CONFIG_HOME", "KIMI_CODE_HOME", "KIMI_SHARE_DIR", "COPILOT_HOME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("shutil.which", lambda _name: BIN)
    monkeypatch.setattr("memor.config.STATE_DIR", tmp_path / ".memor")
    monkeypatch.setattr("memor.config.CONFIG_PATH", tmp_path / ".memor" / "config.json")
    return tmp_path


def test_every_agent_is_covered():
    assert set(FILES) == set(mcp_agents())


@pytest.mark.parametrize("agent", FILES)
def test_install_is_labelled_idempotent_and_reversible(home, agent):
    rel, key = FILES[agent]
    path = home / rel
    assert install(agent) == [(path, True)]
    text = path.read_text()
    assert BIN in text and "MEMOR_HOOK_AGENT" in text
    if key:
        data = (tomllib if path.suffix == ".toml" else json).loads(text)
        (entry,) = data[key].values()
        env = entry.get("env") or entry.get("environment")
        assert env == {"MEMOR_HOOK_AGENT": agent}
    assert install(agent) == [(path, False)]
    assert path.read_text() == text
    assert uninstall(agent) == [(path, True)]
    assert "memor" not in path.read_text()
    assert uninstall(agent) == [(path, False)]


@pytest.mark.parametrize("agent", [a for a, (p, _) in FILES.items() if p.endswith(".json")])
def test_other_servers_and_settings_survive(home, agent):
    rel, key = FILES[agent]
    path = home / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    before = {"mine": 1, key: {"other": {"command": "o"}}}
    path.write_text(json.dumps(before))
    install(agent)
    data = json.loads(path.read_text())
    assert data["mine"] == 1 and data[key]["other"] == {"command": "o"}
    uninstall(agent)
    assert json.loads(path.read_text()) == before


@pytest.mark.parametrize("text", ["{ // mine\n}", "[]"])
def test_a_config_we_cannot_rewrite_is_left_alone(home, text):
    path = home / ".cursor" / "mcp.json"
    path.parent.mkdir()
    path.write_text(text)
    with pytest.raises(McpConfigError):
        install("cursor")
    assert path.read_text() == text


def test_a_users_own_settings_on_our_entry_are_kept(home):
    install("cline")
    path = home / FILES["cline"][0]
    data = json.loads(path.read_text())
    data["mcpServers"]["memor"].update(timeout=90, command="/old")
    path.write_text(json.dumps(data))
    install("cline")
    entry = json.loads(path.read_text())["mcpServers"]["memor"]
    assert entry["timeout"] == 90 and entry["command"] == BIN


def test_both_kimis_are_registered_when_both_are_present(home):
    (home / ".kimi").mkdir()
    (home / ".kimi-code").mkdir()
    assert {p for p, _ in install("kimi")} == {
        home / ".kimi/mcp.json", home / ".kimi-code/mcp.json"}


def test_the_cline_extension_is_registered_without_the_cli(home, monkeypatch):
    monkeypatch.setattr("platform.system", lambda: "Linux")
    ext = home / ".config/Code/User/globalStorage/saoudrizwan.claude-dev"
    ext.mkdir(parents=True)
    assert [p for p, _ in install("cline")] == [ext / "settings/cline_mcp_settings.json"]


GOOSE = """\
# my goose
GOOSE_MODEL: m
extensions:
  # keep me
  developer:
    enabled: true
    type: builtin

  memory:
    enabled: false
GOOSE_PROVIDER: openai
"""


def test_goose_yaml_keeps_everything_else(home):
    once = _edit_goose_yaml(GOOSE, install=True)
    assert once.index("  memor:") < once.index("  # keep me") < once.index("GOOSE_PROVIDER")
    assert _edit_goose_yaml(once, install=True) == once
    assert _edit_goose_yaml(once, install=False) == GOOSE


@pytest.mark.parametrize("text", ["", "a: 1\n", "extensions: {}\nb: 2\n", "extensions:\nb: 2\n"])
def test_goose_yaml_without_extensions(home, text):
    out = _edit_goose_yaml(text, install=True)
    assert out.count("extensions:") == 1 and "extensions:\n  memor:\n" in out
    assert all(line in out for line in text.splitlines() if "extensions" not in line)


def test_goose_yaml_follows_wider_indents_and_refuses_flow_style(home):
    out = _edit_goose_yaml("extensions:\n    dev:\n        type: builtin\n", install=True)
    assert "\n    memor:\n      enabled" in out
    with pytest.raises(McpConfigError):
        _edit_goose_yaml("extensions: {dev: {type: builtin}}\n", install=True)


def test_codex_removal_takes_sub_tables_and_nothing_more(home):
    path = home / ".codex" / "config.toml"
    path.parent.mkdir()
    path.write_text('model = "x"\n[mcp_servers.memor_retrieve]\ncommand = "c"\n'
                    '[mcp_servers.memor_retrieve.tools.a]\nb = 1\n'
                    '[mcp_servers.memor_retrieve_not_ours]\ncommand = "d"\n')
    uninstall("codex")
    assert tomllib.loads(path.read_text()) == {
        "model": "x", "mcp_servers": {"memor_retrieve_not_ours": {"command": "d"}}}


@pytest.mark.parametrize("asked", [True, False])
def test_uninstalling_the_proxy_leaves_the_choice_about_mcp_alone(home, asked):
    """It restores the whole config file, which used to drop or revive ours."""
    from memor.proxy.install import install_codex_proxy, uninstall_agent_proxy

    install("codex")
    install_codex_proxy(8421)  # its backup holds the registration
    if not asked:
        uninstall("codex")
    uninstall_agent_proxy("codex")
    assert ("memor_retrieve" in (home / ".codex/config.toml").read_text()) is asked

    (home / ".codex/config.toml").write_text("")
    install_codex_proxy(8421)  # and now its backup does not
    if asked:
        install("codex")
    uninstall_agent_proxy("codex")
    assert ("memor_retrieve" in (home / ".codex/config.toml").read_text()) is asked


def test_all_covers_what_is_installed_and_survives_one_bad_config(home):
    (home / ".cursor").mkdir()
    (home / ".cursor/mcp.json").write_text("{nope")
    (home / ".jcode").mkdir()
    out = CliRunner().invoke(app, ["install-mcp", "--all"])
    assert out.exit_code == 1
    assert "Cursor: not registered" in out.output
    assert "Jcode: registered in" in out.output
    assert not (home / ".config/goose").exists() and "Goose" not in out.output


@pytest.mark.parametrize("args", [[], ["--agent", "nope"]])
def test_an_agent_must_be_named(home, args):
    out = CliRunner().invoke(app, ["install-mcp", *args])
    assert out.exit_code == 1 and "opencode" in out.output


def test_the_server_follows_json_rpc(tmp_path, monkeypatch, capsys):
    from memor.proxy import mcp_retrieve

    monkeypatch.setattr(mcp_retrieve, "open_store", lambda: None)
    sent = [{"id": 1, "method": "ping"}, {"method": "notifications/cancelled"},
            {"id": 2, "method": "resources/list"}]
    monkeypatch.setattr("sys.stdin", io.StringIO("".join(json.dumps(m) + "\n" for m in sent)))
    mcp_retrieve.main()
    replies = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["id"] for r in replies] == [1, 2]
    assert replies[0]["result"] == {}
    assert replies[1]["error"]["code"] == -32601 and "result" not in replies[1]
