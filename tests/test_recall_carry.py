"""Did a recalled memory reach the work? Cases where the answer is known."""
from __future__ import annotations

import json
import random

import pytest

from memor.eval import recall_carry as rc
from memor.eval.recall_carry import Memory, Trial, mentions, pair_up, specifics, summarize
from memor.store.sqlite_store import SqliteStore
from memor.types import Artifact

T0 = 1_790_000_000.0


def _iso(at):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z")


def user(text, at=T0, **extra):
    return {"type": "user", "timestamp": _iso(at), "message": {"content": text}, **extra}


def result(text):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "content": text}]}}


def says(text="", at=T0 + 9, thinking="", **tool_input):
    content = []
    if thinking:
        content.append({"type": "thinking", "thinking": thinking})
    if text:
        content.append({"type": "text", "text": text})
    if tool_input:
        content.append({"type": "tool_use", "name": "Bash", "input": tool_input})
    return {"type": "assistant", "timestamp": _iso(at), "message": {"content": content}}


def recalled(*texts):
    body = "## Recalled Memories (project: app)\n\n" + "".join(
        f"### {i}. [lesson] {t}\nSource: 2026-09-01 | score: 0.700\n\n"
        for i, t in enumerate(texts, 1))
    return {"type": "attachment", "attachment": {
        "type": "hook_additional_context", "content": [body + "---\nMemor: recalled"]}}


class FakeReplay:
    """A fixed ranking: ``top`` would be delivered, ``then`` is next in line."""
    embedder = None

    def __init__(self, top=(), then=(), logged=()):
        self.top = [Memory(t, id=f"t{i}") for i, t in enumerate(top)]
        self.then = [Memory(t, id=f"n{i}") for i, t in enumerate(then)]
        self.log = logged

    def from_block(self, entries):
        return [Memory(text) for _, text, _ in entries]

    def logged(self, *a):
        return self.log if self.log is None else list(self.log)

    def would_deliver(self, *a):
        return list(self.top)

    def ranked(self, *a):
        return self.top + self.then


def read(tmp_path, replay, *records, counts=None):
    path = tmp_path / "s1.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in records))
    return rc.read_transcript(path, replay, project="app", counts=counts)


ASK = "please fix the export job that keeps timing out on the big customers"
TOLD = "The export timeout lives in EXPORT_DEADLINE_MS, not the client"
OTHER = "Invoices are rounded by round_half_even before they are stored"


# ── identifiers ─────────────────────────────────────────────────────────

def test_specifics_are_identifiers_not_words():
    assert specifics("Set MAX_ROWS in src/app/export.py, then run it with --no-cache") == {
        "max_rows", "app/export.py", "--no-cache"}
    assert specifics("prefer small commits and plain words") == set()


def test_a_path_is_recognised_however_it_is_written():
    want = specifics("see app/export.py")
    for form in ("/home/me/src/app/export.py:120", "src/app/export.py", "app/export.py."):
        assert want <= mentions(form), form
    assert not want & mentions("other/export.py")


# ── what counts as carried ──────────────────────────────────────────────

def test_a_detail_only_the_memory_held_is_carried(tmp_path):
    [t] = read(tmp_path, FakeReplay(then=[OTHER]), user(ASK), recalled(TOLD),
               says(command="grep -rn EXPORT_DEADLINE_MS ."))
    assert t.delivered and t.hit("top") and t.hit("top", action_only=True)
    assert not t.hit("next")


def test_prose_is_carried_but_is_not_an_action(tmp_path):
    [t] = read(tmp_path, FakeReplay(then=[OTHER]), user(ASK), recalled(TOLD),
               says("It is EXPORT_DEADLINE_MS."))
    assert t.hit("top") and not t.hit("top", action_only=True)


def test_a_detail_the_agent_read_elsewhere_first_is_not(tmp_path):
    [t] = read(tmp_path, FakeReplay(then=[OTHER]), user(ASK), recalled(TOLD),
               says(command="ls"), result("EXPORT_DEADLINE_MS = 5"),
               says("Raising EXPORT_DEADLINE_MS."))
    assert not t.hit("top")


def test_thinking_about_a_memory_is_not_using_it(tmp_path):
    [t] = read(tmp_path, FakeReplay(then=[OTHER]), user(ASK), recalled(TOLD),
               says("Done.", thinking="the memory mentions EXPORT_DEADLINE_MS"))
    assert not t.hit("top")


def test_a_detail_already_in_the_session_cannot_be_credited(tmp_path):
    counts = {}
    assert read(tmp_path, FakeReplay(then=[OTHER]),
                user(ASK + " see EXPORT_DEADLINE_MS"), recalled(TOLD),
                says("EXPORT_DEADLINE_MS"), counts=counts) == []
    assert counts["untestable"] == 1


def test_a_second_recall_of_the_same_memory_earns_nothing(tmp_path):
    trials = read(tmp_path, FakeReplay(then=[OTHER]),
                  user(ASK), recalled(TOLD), says("ok"),
                  user(ASK, T0 + 60), recalled(TOLD), says("EXPORT_DEADLINE_MS", T0 + 70))
    assert len(trials) == 1 and not trials[0].hit("top")


def test_a_later_prompt_is_not_credited_to_an_earlier_recall(tmp_path):
    [t] = read(tmp_path, FakeReplay(then=[OTHER]), user(ASK), recalled(TOLD), says("ok"),
               user("ok", T0 + 60), says("EXPORT_DEADLINE_MS", T0 + 70))
    assert not t.hit("top")


# ── which prompts are which ─────────────────────────────────────────────

def test_a_proxy_recall_found_only_in_the_ledger_is_delivered(tmp_path):
    [t] = read(tmp_path, FakeReplay(then=[OTHER], logged=[Memory(TOLD, id="x")]),
               user(ASK), says("EXPORT_DEADLINE_MS"))
    assert t.delivered and t.hit("top")


@pytest.mark.parametrize("records,replay", [
    ([user(ASK)], FakeReplay([TOLD], [OTHER], logged=None)),
    ([user(ASK), {"type": "attachment", "attachment": {
        "content": "## Recalled Memories\nsome older layout"}}], FakeReplay([TOLD], [OTHER])),
])
def test_an_unreadable_recall_is_never_taken_for_no_recall(tmp_path, records, replay):
    counts = {}
    assert read(tmp_path, replay, *records, says("hm"), counts=counts) == []
    assert counts["unknown"] == 1 and "undelivered" not in counts


def test_a_prompt_without_recall_compares_what_it_would_have_got(tmp_path):
    [t] = read(tmp_path, FakeReplay([TOLD], [OTHER]), user(ASK), says("EXPORT_DEADLINE_MS"))
    assert not t.delivered and t.hit("top")


@pytest.mark.parametrize("text", ["ok", "<command-name>/clear</command-name>",
                                  "[Request interrupted by user]"])
def test_prompts_recall_would_skip_are_not_controls(tmp_path, text):
    assert read(tmp_path, FakeReplay([TOLD], [OTHER]), user(text), says("hm")) == []


# ── pairing ─────────────────────────────────────────────────────────────

def test_both_sides_get_the_same_number_of_specifics():
    a, b, _, _ = pair_up([Memory("one_a two_b three_c four_d")],
                         [Memory("five_e six_f", id="n")], set())
    assert len(a) == len(b) == 2


def test_the_delivered_memory_is_never_its_own_comparison():
    a, _, _, _ = pair_up([Memory(TOLD)], [Memory(TOLD, id="copy")], set())
    assert a == {}


def test_a_detail_on_both_sides_belongs_to_neither():
    a, b, _, _ = pair_up([Memory("shared_name mine_only")],
                         [Memory("shared_name their_own other_own", id="n")], set())
    assert set(a) == {"mine_only"} and "shared_name" not in b


def test_a_distilled_memory_is_not_compared_with_a_transcript_excerpt():
    a, _, _, _ = pair_up([Memory(TOLD)], [Memory(OTHER, "session_chunk", "n")], set())
    assert a == {}


# ── the verdict, where the truth is known ───────────────────────────────

def _trials(rng, n, *, delivered, top, nxt):
    out = []
    for i in range(n):
        t = Trial(f"{delivered}-{i % 40}", delivered, float(i),
                  top={"a": Memory("a")}, next={"b": Memory("b")})
        t.carried = {k: "prose" for k, p in (("a", top), ("b", nxt)) if rng.random() < p}
        out.append(t)
    return out


def _share(want, seeds=60, **kw):
    hits = 0
    for seed in range(seeds):
        rng = random.Random(seed)
        got = summarize(_trials(rng, 400, delivered=True, top=kw["top"], nxt=kw["nxt"])
                        + _trials(rng, 400, delivered=False, top=kw["bias"], nxt=kw["nxt"]))
        hits += got["verdict"] == want
    return hits / seeds


@pytest.fixture(autouse=True)
def _fewer_resamples(monkeypatch):
    real = rc._interval
    monkeypatch.setattr(rc, "_interval", lambda *g: real(*g, resamples=300))


def test_a_real_effect_is_found():
    assert _share("carries", top=0.35, bias=0.15, nxt=0.10) >= 0.95


def test_no_effect_is_not_called_one():
    assert _share("carries", top=0.10, bias=0.10, nxt=0.10) <= 0.10


def test_the_rankings_head_start_is_not_credited_to_recall():
    # Top memories do better than the next in line, and just as much better
    # when nobody was given them.
    assert _share("carries", top=0.25, bias=0.25, nxt=0.10) <= 0.10


def test_one_busy_session_is_not_enough():
    trials = [Trial("only", True, float(i), top={"a": Memory("a")},
                    next={"b": Memory("b")}, carried={"a": "prose"}) for i in range(500)]
    assert summarize(trials)["verdict"] == "insufficient_data"


# ── against a real store ────────────────────────────────────────────────

class _Words:
    """Embeds by shared words, enough to rank."""
    dim = 64

    def embed(self, texts):
        out = []
        for text in texts:
            v = [1e-3] * self.dim
            for w in text.lower().split():
                v[sum(map(ord, w)) % self.dim] += 1.0
            norm = sum(x * x for x in v) ** 0.5
            out.append([x / norm for x in v])
        return out


def _store(tmp_path, texts, at=T0 - 86400):
    store, emb = SqliteStore(str(tmp_path / "m.db"), dim=64), _Words()
    arts = [Artifact(f"old-session:{i}", "memory", "app", "claude", t, len(t.split()), when,
                     {"mem_type": "lesson"})
            for i, (t, when) in enumerate((t if isinstance(t, tuple) else (t, at)) for t in texts)]
    store.add_artifacts(arts, emb.embed([a.text for a in arts]))
    return store, emb


def test_a_memory_written_after_the_prompt_is_never_a_candidate(tmp_path):
    store, emb = _store(tmp_path, [
        "fix the export job in early_module", ("fix the export job in late_module", T0 + 86400)])
    got = rc.Replay(store, emb).ranked("fix the export job", "app", "s1", T0)
    assert [m.text for m in got] == ["fix the export job in early_module"]


def test_end_to_end_over_a_projects_folder(tmp_path):
    store, emb = _store(tmp_path, [
        "fix the export job timing out by raising EXPORT_DEADLINE_MS",
        "fix the export job timing out by splitting batch_writer",
        "fix the export job timing out by checking retry_policy"])
    folder = tmp_path / "projects" / "-app"
    folder.mkdir(parents=True)
    told = "fix the export job timing out by raising EXPORT_DEADLINE_MS"
    for i in range(12):
        (folder / f"s{i}.jsonl").write_text("\n".join(json.dumps(r) for r in [
            user(ASK), recalled(told), says("Raising it.", command="grep EXPORT_DEADLINE_MS"),
        ]))
    summary, trials = rc.run(store, emb, projects_dir=tmp_path / "projects")
    assert summary["counts"]["delivered"] == 12 and summary["delivered"]["n"] == 12
    assert summary["delivered"]["top_pct"] == 100.0 and summary["delivered"]["next_pct"] == 0.0
    report = "\n".join(rc.format_report(summary))
    assert "not enough comparable recalls" in report
    assert ASK not in report and "export" not in report.lower()
    assert any("EXPORT_DEADLINE_MS".lower() in line for line in rc.examples(trials, 1))


def test_the_ledger_supplies_what_a_proxy_delivered(tmp_path):
    store, emb = _store(tmp_path, ["export uses EXPORT_DEADLINE_MS"])
    rid = store.log_recall("app", ASK, 1, 0.7, 10, 1.0, "ok", conversation_key="k1")
    store.db.execute("UPDATE recall_log SET timestamp=? WHERE id=?", (T0 + 1, rid))
    store.record_recall_candidates(rid, ["old-session:0"])
    replay = rc.Replay(store, emb)
    assert [m.id for m in replay.logged("s", "k1", T0, T0 + 9, ASK)] == ["old-session:0"]
    assert rc.Replay(store, emb).logged("s", "k1", T0 + 600, T0 + 609, ASK) == []
    store.db.execute("DELETE FROM recall_outcomes")
    assert rc.Replay(store, emb).logged("s", "k1", T0, T0 + 9, ASK) is None


def test_it_reads_the_block_recall_writes(tmp_path):
    from memor.recall import recall

    texts = ["fix the export job by raising EXPORT_DEADLINE_MS\nand then: restart it",
             "fix the export job by splitting batch_writer"]
    store, emb = _store(tmp_path, texts)
    out = recall("fix the export job", "app", str(tmp_path / "m.db"), embedder=emb, threshold=0.0,
                 min_similarity=0.0)
    project, entries = rc.parse_block("Hook context:\n" + out.formatted_context)
    assert project == "app" and out.hits_count == 2
    got = rc.Replay(store, emb).from_block(entries)
    assert {m.text for m in got} == set(texts)
    assert {m.id for m in got} == {"old-session:0", "old-session:1"}
