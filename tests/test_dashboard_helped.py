"""The front page's claim: recalls that matched an agent's work, and what they said."""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from memor.dashboard.helped import gist, helped, recent_memories
from memor.embed.fake import FakeEmbedder
from memor.store.sqlite_store import SqliteStore
from memor.types import Artifact

DAY = 86400
NOW = time.time()


def _store(tmp_path):
    return SqliteStore(str(tmp_path / "h.db"), dim=16)


def _artifact(store, id, text, *, kind="memory", source="distill", age=10, meta=None):
    art = Artifact(id=id, kind=kind, project="p", source=source, text=text,
                   token_count=5, created_at=NOW - age * DAY, meta=meta or {})
    store.add_artifacts([art], FakeEmbedder(dim=16).embed([text]))


def _recall(store, artifact, outcome, *, agent="cursor", age=1.0, query="q", project="p"):
    rid = store.log_recall(project, query, 1, 0.8, 100, 20.0, "ok", "s", agent=agent)
    store.db.execute("UPDATE recall_log SET timestamp=? WHERE id=?", (NOW - age * DAY, rid))
    store.db.execute(
        "INSERT INTO recall_outcomes(recall_id, artifact_id, outcome, created_at) "
        "VALUES(?,?,?,?)", (rid, artifact, outcome, NOW))
    store.db.commit()
    return rid


def test_an_empty_store_claims_nothing(tmp_path):
    d = helped(_store(tmp_path), NOW)
    assert d["used_this_week"] == 0 and sum(d["weeks"]) == 0
    assert d["moments"] == [] and d["learned"] == []
    assert d["last_used_at"] is None
    assert d["saved_30d"] == 0 and d["spent_30d"] == 0


def test_only_used_recalls_count_and_waiting_is_not_a_miss(tmp_path):
    s = _store(tmp_path)
    _artifact(s, "m1", "Retries stop after six attempts.")
    _recall(s, "m1", "used", query="a")
    _recall(s, "m1", "pending", query="b")
    _recall(s, "m1", "rejected", query="c")
    d = helped(s, NOW)
    assert d["used_this_week"] == 1
    assert d["found_this_week"] == 3
    assert d["waiting_this_week"] == 1


def test_a_recall_that_used_two_memories_is_one_time(tmp_path):
    s = _store(tmp_path)
    _artifact(s, "m1", "Retries stop after six attempts.")
    _artifact(s, "m2", "Migrations run before the deploy.")
    rid = _recall(s, "m1", "used")
    s.db.execute("INSERT INTO recall_outcomes(recall_id, artifact_id, outcome) "
                 "VALUES(?, 'm2', 'used')", (rid,))
    s.db.execute("INSERT INTO recall_outcomes(recall_id, artifact_id, outcome) "
                 "VALUES(?, 'm3', 'pending')", (rid,))
    d = helped(s, NOW)
    # Already counted as used, so it is not also "still being checked".
    assert d["used_this_week"] == 1 and d["waiting_this_week"] == 0


def test_weeks_are_oldest_first_and_old_recalls_fall_off(tmp_path):
    s = _store(tmp_path)
    _artifact(s, "m1", "Retries stop after six attempts.")
    for age in (1, 8, 9, 80, 200):
        _recall(s, "m1", "used", age=age, query=str(age))
    weeks = helped(s, NOW)["weeks"]
    assert len(weeks) == 12
    assert weeks[-1] == 1 and weeks[-2] == 2 and weeks[0] == 1
    assert sum(weeks) == 4


def test_a_moment_names_the_session_the_memory_came_from(tmp_path):
    s = _store(tmp_path)
    _artifact(s, "c1", "raw", kind="session_chunk", source="claude_code", age=12)
    _artifact(s, "m1", "Retries stop after six attempts.")
    s.add_edge("m1", "c1", "derived_from")
    _recall(s, "m1", "used", agent="cursor", query="why retry twice")
    (m,) = helped(s, NOW)["moments"]
    assert m["agent"] == "cursor" and m["asked"] == "why retry twice"
    assert m["gist"] == "Retries stop after six attempts."
    assert m["origin"]["agent"] == "claude" and m["crossed"] is True
    assert abs(m["origin"]["at"] - (NOW - 12 * DAY)) < 1


def test_memors_own_pipeline_is_never_named_as_the_origin(tmp_path):
    s = _store(tmp_path)
    _artifact(s, "m1", "Retries stop after six attempts.", source="promotion")
    _recall(s, "m1", "used")
    (m,) = helped(s, NOW)["moments"]
    assert m["origin"] is None and m["crossed"] is False


def test_a_memory_that_crossed_agents_this_week_leads(tmp_path):
    s = _store(tmp_path)
    _artifact(s, "c1", "raw", kind="session_chunk", source="claude_code")
    _artifact(s, "own", "Docs pages use server components.")
    _artifact(s, "crossed", "Migrations run before the deploy.")
    s.add_edge("own", "c1", "derived_from")
    s.add_edge("crossed", "c1", "derived_from")
    _recall(s, "crossed", "used", agent="codex", age=3, query="x")
    _recall(s, "own", "used", agent="claude", age=1, query="y")
    assert [m["id"] for m in helped(s, NOW)["moments"]] == ["crossed", "own"]


def test_what_recall_cost_is_reported_beside_what_was_saved(tmp_path):
    s = _store(tmp_path)
    s.record_proxy_savings({
        "timestamp": NOW, "agent": "claude", "provider": "hook", "session_id": "s",
        "tokens_before": 1000, "tokens_after": 400, "content_types": {}, "passthrough": 0})
    s.log_recall("p", "q", 1, 0.8, 250, 20.0, "ok", "s", agent="claude")
    d = helped(s, NOW + 5)
    assert (d["saved_30d"], d["spent_30d"]) == (600, 250)


def test_learned_lists_active_memories_from_this_week_only(tmp_path):
    s = _store(tmp_path)
    _artifact(s, "new", "Queue consumers acknowledge after commit.", age=2,
              meta={"mem_type": "bugfix"})
    _artifact(s, "old", "Something settled long ago.", age=30)
    _artifact(s, "gone", "Replaced by something newer.", age=1)
    s.db.execute("UPDATE artifacts SET active=0 WHERE id='gone'")
    d = helped(s, NOW)
    assert d["memories"] == 2 and d["learned_this_week"] == 1
    assert [(m["id"], m["type"]) for m in d["learned"]] == [("new", "bugfix")]
    assert [m["id"] for m in recent_memories(s)] == ["new", "old"]


def test_gist_prefers_the_distilled_fact():
    assert gist("A long passage. With detail.", {"fact": "Bcrypt cost is 12."}) \
        == "Bcrypt cost is 12."


def test_gist_reads_past_transcript_furniture():
    text = ("assistant: ## Summary\n\nI'll look at the **retry** path.\n"
            "```py\nretry(times=6)\n```\n"
            "- The `webhook` worker backs off, then stops after [six](http://x) tries. More here.")
    assert gist(text) == "The webhook worker backs off, then stops after six tries."


def test_gist_is_short_and_never_empty_for_real_text():
    long = gist("word " * 200)
    assert len(long) <= 161 and long.endswith("…")
    assert gist("## Context") == "Context"
    assert gist("") == ""


def test_endpoints_answer(tmp_path):
    s = _store(tmp_path)
    _artifact(s, "m1", "Retries stop after six attempts.")
    from memor.dashboard.server import create_app
    client = TestClient(create_app(str(tmp_path / "h.db")))
    assert client.get("/api/helped").json()["memories"] == 1
    assert client.get("/api/memories").json()[0]["gist"] == "Retries stop after six attempts."


# ── What the page says about it ──────────────────────────────────────────

INDEX = (Path(__file__).resolve().parent.parent
         / "memor" / "dashboard" / "static" / "index.html")

_HARNESS = """
import fs from "node:fs";
const html = fs.readFileSync(process.argv[2], "utf8");
const take = (name) => {
  const m = html.match(new RegExp("  function " + name + "\\\\([\\\\s\\\\S]*?\\\\n  \\\\}\\\\n"));
  if (!m) { console.error(name + " missing"); process.exit(2); }
  return m[0];
};
const plural = html.match(/  function plural\\(.*\\n/)[0];
const helpers = html.match(/\\/\\* memor-dashboard-helpers \\*\\/([\\s\\S]*?)\\/\\* end-memor-dashboard-helpers \\*\\//)[1];
const els = {};
const document = { getElementById: (id) => els[id] ||= {
  textContent: "", innerHTML: "", hidden: false,
  classList: { toggle() {} }, firstChild: { setAttribute() {} } } };
const localStorage = { getItem: () => null };
const { d, value } = JSON.parse(process.argv[3]);
const run = new Function("document", "localStorage", "d", "value", helpers + plural
  + take("fmt") + take("relativeTime") + take("longAgo") + take("helpedHeadline") + take("renderNet")
  + "; function setScale() {} renderNet(d, value); return helpedHeadline(d);");
const [head, sub] = run(document, localStorage, d, value);
console.log(JSON.stringify({ head: head.replace(/<[^>]+>/g, ""), sub,
  net: els["hp-net"].textContent, note: els["hp-net-note"].textContent || els["hp-net-note"].innerHTML }));
"""

BLANK = {"used_this_week": 0, "agents_this_week": 0, "projects_this_week": 0,
         "found_this_week": 0, "waiting_this_week": 0, "last_used_at": None,
         "saved_30d": 0, "spent_30d": 0, "memories": 0}


def _page(tmp_path, value=None, **figures):
    if shutil.which("node") is None:
        pytest.skip("node is required to run the panel")
    script = tmp_path / "h.mjs"
    script.write_text(_HARNESS)
    proc = subprocess.run(
        ["node", str(script), str(INDEX), json.dumps({"d": {**BLANK, **figures}, "value": value})],
        capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_headline_leads_with_memories_that_were_used(tmp_path):
    p = _page(tmp_path, used_this_week=37, agents_this_week=5, projects_this_week=8)
    assert p["head"] == "37 recalls this week matched an agent’s work."
    assert "5 agents, across 8 projects." in p["sub"]
    one = _page(tmp_path, used_this_week=1, agents_this_week=1, projects_this_week=1)
    assert one["head"].startswith("1 recall this week")
    assert "1 agent, across 1 project." in one["sub"]


def test_found_but_unjudged_is_not_called_known(tmp_path):
    p = _page(tmp_path, found_this_week=9, waiting_this_week=9, memories=20)
    assert "matched" not in p["head"]
    assert p["head"].startswith("9 times this week")
    assert "once each session ends" in p["sub"]
    settled = _page(tmp_path, found_this_week=9, memories=20)
    assert "None of it has shown up" in settled["sub"]


def test_a_quiet_week_says_when_it_last_helped(tmp_path):
    p = _page(tmp_path, last_used_at=time.time() - 16.5 * DAY, memories=20)
    assert p["head"] == "A quiet week."
    assert "16 days ago" in p["sub"]


def test_new_users_are_never_shown_a_zero(tmp_path):
    ready = _page(tmp_path, memories=12)
    assert ready["head"] == "12 memories, ready when you are."
    fresh = _page(tmp_path)
    assert fresh["head"] == "Nothing to remember yet."
    assert "0" not in fresh["head"] + fresh["sub"]


def test_net_saving_is_what_is_left_after_memory(tmp_path):
    value = {"lifetime": {"tokens_saved": 2_000_000, "usd_priced": 8.0, "tokens_unpriced": 0}}
    p = _page(tmp_path, value, saved_30d=2_000_000, spent_30d=500_000)
    assert p["net"] == "1.5M tokens"
    assert "$6.00" in p["note"]


def test_net_saving_does_not_dress_up_a_loss(tmp_path):
    p = _page(tmp_path, saved_30d=1000, spent_30d=5000)
    assert p["net"] == "Not ahead yet"
    assert "5.0K" in p["note"] and "1.0K" in p["note"]


def test_no_compression_names_the_command_that_starts_it(tmp_path):
    p = _page(tmp_path, spent_30d=5000)
    assert p["net"] == "Not measured yet"
    assert "memor install-compress-hook" in p["note"]
