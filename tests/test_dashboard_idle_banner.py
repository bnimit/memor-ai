"""The idle-path banner, rendered from the shipped HTML.

memor's launchd services were not running between 22 Aug and 6 Sep 2026. Claude
ran daily throughout -- 4,479 recalls are logged across that window -- and not
one compressed request was recorded. The only symptom anywhere in the product
was a savings curve that stopped moving, which is exactly what a genuinely quiet
fortnight looks like. Nothing said which had happened.

The banner exists to make those two states distinguishable. Its *decision* is
the whole feature, so it is exercised here against the real shipped markup
rather than asserted from the endpoint alone: the endpoint returning a correct
idle age is worth nothing if the page fails to act on it.

The case that matters most is recovery. A warning that fires correctly but
never clears trains the user to ignore it, which would leave them worse off
than the silence this replaced.
"""
from __future__ import annotations

import inspect
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from memor.store.sqlite_store import SqliteStore

INDEX = (Path(__file__).resolve().parent.parent
         / "memor" / "dashboard" / "static" / "index.html")

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is required to run the panel")

#: Extracts the banner decision path verbatim from the shipped page and runs it
#: against a stub DOM. Copying the logic into the test would prove only that the
#: copy works.
#:
#: renderHealth also drives the Agents chip and the stale-reader warning, so
#: those are pulled in too. Stubbing them instead would let the extracted
#: function drift from the shipped one, which is the failure this harness
#: exists to prevent.
_HARNESS = """
import fs from "node:fs";
const html = fs.readFileSync(process.argv[2], "utf8");
const consts = html.match(/var READER_STALE = '[a-z]+';\\n  var READER_QUIET = '[a-z]+';\\n  var READER_UNATTRIBUTED = '[a-z]+';/)[0];
const idleFn = html.match(/function stoppedPaths\\(h\\) \\{[\\s\\S]*?\\n  \\}/)[0];
const dismissFn = html.match(/function bannerFor\\(h\\) \\{[\\s\\S]*?(?=\\n  function renderHealth)/)[0];
const readerFn = html.match(/function staleReaderWarning\\(h\\) \\{[\\s\\S]*?\\n  \\}/)[0];
const chipFn = html.match(/function renderAgentsChip\\(\\) \\{[\\s\\S]*?\\n  \\}/)[0];
const healthFn = html.match(/function renderHealth\\(h\\) \\{[\\s\\S]*?\\n  \\}\\n/)[0];
const els = {banner:{style:{display:"none"}}, "banner-msg":{innerHTML:""},
             "banner-title":{textContent:""}, "banner-dismiss":{},
             "status-agents":{textContent:""}};
const document = {getElementById: id => els[id] || null};
const store = {};
const esc = s => String(s);
const agentLabel = a => a.charAt(0).toUpperCase() + a.slice(1);
const renderHealth = new Function(
  "document","esc","agentLabel","localStorage",
  "var agentConfig = null; var agentReaders = null;\\n" +
  consts+"\\n"+idleFn+"\\n"+dismissFn+"\\n"+readerFn+"\\n"+chipFn+"\\n"+healthFn+
  "\\nreturn renderHealth;"
)(document, esc, agentLabel, {
  getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v; },
  removeItem: k => { delete store[k]; }});
// One health payload, or a list of them with "dismiss" meaning a click on the x.
const seen = [];
for (const step of [JSON.parse(process.argv[3])].flat()) {
  if (step === "dismiss") els["banner-dismiss"].onclick();
  else renderHealth(step);
  seen.push(els.banner.style.display);
}
console.log(JSON.stringify({
  display: els.banner.style.display,
  seen, title: els["banner-title"].textContent,
  msg: els["banner-msg"].innerHTML,
  agents: els["status-agents"].textContent,
}));
"""


def render(health: dict | list, tmp_path) -> dict:
    script = tmp_path / "h.mjs"
    script.write_text(_HARNESS)
    out = subprocess.run(
        ["node", str(script), str(INDEX), json.dumps(health)],
        capture_output=True, text=True, timeout=60,
    )
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _health(hook_days, proxy_days, status="full", stopped=("hook", "proxy")) -> dict:
    """A payload where an idle path in ``stopped`` is one the server flagged."""
    return {
        "onboarding_status": status,
        "compression_paths": {
            name: {"idle_days": days,
                   "needs_attention": name in stopped and (days or 0) >= 2}
            for name, days in (("hook", hook_days), ("proxy", proxy_days))
        },
    }


def test_the_fortnight_of_silence_is_named(tmp_path):
    """The exact state this machine was in, and said nothing about."""
    out = render(_health(15.1, 15.1), tmp_path)
    assert out["display"] == "flex"
    assert out["title"] == "Needs attention"
    assert "hook has recorded nothing for 15.1d" in out["msg"]
    assert "proxy is not running" in out["msg"]


def test_the_warning_clears_once_traffic_resumes(tmp_path):
    """The acceptance path: restart the services and the banner must go.

    A warning that fires correctly and never clears is worse than no warning,
    because it teaches the user to ignore the banner that also carries the
    onboarding errors.
    """
    assert render(_health(15.1, 15.1), tmp_path)["display"] == "flex"
    assert render(_health(0.0, 0.0), tmp_path)["display"] == "none"


def test_one_dead_path_is_named_alone(tmp_path):
    """Hook and proxy fail independently; naming both would misdirect."""
    out = render(_health(0.2, 9.9), tmp_path)
    assert "9.9d" in out["msg"]
    assert "hook" not in out["msg"]


def test_a_quiet_weekend_does_not_warn(tmp_path):
    """Below the threshold is ordinary light use, not a fault."""
    assert render(_health(1.9, 1.9), tmp_path)["display"] == "none"


def test_a_fresh_install_does_not_warn(tmp_path):
    """Never-configured is a setup state the onboarding banner already owns.

    Firing here would put the warning on every new machine, which is the
    fastest way to make it invisible.
    """
    assert render(_health(None, None), tmp_path)["display"] == "none"


def test_onboarding_problems_still_take_precedence(tmp_path):
    """An unconfigured install must not be told its proxy went quiet."""
    out = render(_health(99, 99, status="no_data"), tmp_path)
    assert out["title"] == "Getting started"
    assert "No sessions read yet" in out["msg"]
    assert "proxy" not in out["msg"]


def test_a_quiet_path_that_still_works_says_nothing(tmp_path):
    """A running proxy with nothing to compress kept a banner up for days."""
    assert render(_health(0.0, 10.9, stopped=()), tmp_path)["display"] == "none"


def test_extractive_distillation_is_a_finished_setup(tmp_path):
    """It is the default mode, not a step on the way to something else."""
    assert render(_health(0.0, 0.0, status="extractive"), tmp_path)["display"] == "none"


def test_a_dismissal_holds_until_the_problem_clears_or_changes(tmp_path):
    down, later, fine = _health(0.0, 9.9), _health(0.0, 10.9), _health(0.0, 0.0)
    out = render([down, "dismiss", later, fine, down], tmp_path)
    assert out["seen"] == ["flex", "none", "none", "none", "flex"]
    out = render([down, "dismiss", _health(9.9, 9.9)], tmp_path)
    assert out["seen"] == ["flex", "none", "flex"]


def test_every_setup_state_the_server_sends_has_its_own_sentence(tmp_path):
    """The page once matched names the server never sent, so a new user read
    "Status: no_data". These are get_onboarding_status()'s real answers."""
    source = inspect.getsource(SqliteStore.get_onboarding_status)
    states = set(re.findall(r'return "(\w+)"', source)) - {"full", "extractive"}
    assert states == {"no_data", "ingesting"}  # the other two are finished setups
    seen = set()
    for state in states:
        msg = render(_health(None, None, status=state), tmp_path)["msg"]
        assert msg and state not in msg
        seen.add(msg)
    assert len(seen) == len(states)


def test_a_page_talking_to_an_older_server_does_not_crash(tmp_path):
    """compression_paths is new; a cached page may not receive it.

    The dashboard is a long-lived tab, so a page predating the field is a real
    state rather than a hypothetical one.
    """
    out = render({"onboarding_status": "full"}, tmp_path)
    assert out["display"] == "none"


def _reader(agent, status, days, recalls=30) -> dict:
    return {"agent": agent, "status": status, "recalls": recalls,
            "recent_recalls": recalls, "hit_rate": 0.5,
            "days_since_recall": days, "notes": []}


def _readers(*entries, status="full") -> dict:
    health = _health(0.0, 0.0, status=status)
    health["readers"] = list(entries)
    return health


def test_an_agent_that_stopped_reading_is_named(tmp_path):
    """Cursor read 427 times, then stopped on 11 Aug. Nothing said so.

    Writing without reading is still a broken memory layer, and it is the half
    that leaves no trace anywhere in the product.
    """
    out = render(_readers(_reader("cursor", "stale", 27.0)), tmp_path)

    assert out["display"] == "flex"
    assert "Cursor (27d)" in out["msg"]
    assert "memor doctor" in out["msg"]


def test_a_reader_that_resumes_clears_the_warning(tmp_path):
    """Recovery matters as much as detection, for the same reason as above."""
    assert render(_readers(_reader("cursor", "stale", 27.0)),
                  tmp_path)["display"] == "flex"
    assert render(_readers(_reader("cursor", "live", 0.5)),
                  tmp_path)["display"] == "none"


def test_unattributed_recalls_never_raise_the_reader_warning(tmp_path):
    """"unknown" is a bucket for headerless requests, not a tool to go fix."""
    out = render(_readers(_reader("unknown", "stale", 27.0)), tmp_path)

    assert out["display"] == "none"


def test_an_agent_that_never_read_does_not_warn(tmp_path):
    """A tool you have not wired yet is not a tool that broke."""
    out = render(_readers(_reader("goose", "never", None, recalls=0)), tmp_path)

    assert out["display"] == "none"


def test_a_silent_compression_path_is_reported_before_a_silent_reader(tmp_path):
    """Both broken means the write path is the more fundamental failure."""
    health = _readers(_reader("cursor", "stale", 27.0))
    health["compression_paths"] = _health(15.1, 15.1)["compression_paths"]

    out = render(health, tmp_path)

    assert "compression hook" in out["msg"]
    assert "Cursor" not in out["msg"]


def test_the_agents_chip_flags_a_silent_reader(tmp_path):
    """The chip listed configured agents, so it read healthy while nothing ran."""
    health = _readers(_reader("claude", "live", 0.1),
                      _reader("cursor", "stale", 27.0))

    out = render(health, tmp_path)

    assert "Claude" in out["agents"]
    assert "Cursor (silent 27d)" in out["agents"]


def test_the_chip_includes_readers_the_proxy_config_never_knew(tmp_path):
    """jcode and Cursor read via hooks and MCP, never through the proxy."""
    out = render(_readers(_reader("jcode", "live", 0.1)), tmp_path)

    assert "Jcode" in out["agents"]


def test_a_page_without_the_readers_field_does_not_crash(tmp_path):
    """Same long-lived-tab argument as compression_paths above."""
    out = render(_health(0.0, 0.0), tmp_path)

    assert out["display"] == "none"


def test_the_chip_shows_a_quiet_reader_without_raising_a_banner(tmp_path):
    """jcode sat silent 16 days looking exactly like a working integration.

    Quiet is genuinely ambiguous, so it must not raise an alarm; but rendering
    it as plain health on the glance surface is the original mistake in
    miniature.
    """
    out = render(_readers(_reader("jcode", "quiet", 16.0)), tmp_path)

    assert "Jcode (silent 16d)" in out["agents"]
    assert out["display"] == "none"
