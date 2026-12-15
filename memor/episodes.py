"""Episode-level accounting — what memor's recall actually costs and saves.

memor has always measured itself per *prompt*: "injected 412 tokens". That is
the wrong ledger. Injection costs tokens once; the exploration it prevents costs
far more, because every tool result re-enters the context on every following
step. A memory layer can make each prompt bigger and the session cheaper.

An **episode** is one unit of work: a genuine user prompt, through every
assistant step and tool call it triggers, up to the next genuine user prompt.
That is the smallest span over which "did memory save effort" is answerable.

Two details make this measurable at all:

* Tool *results* are recorded as ``type: "user"`` records, so a naive turn
  parser treats every mid-loop step as a new turn. Only records carrying real
  user text open an episode here.
* memor's recall is marked directly in the transcript by a
  ``hook_additional_context`` attachment containing ``## Recalled Memories``,
  emitted immediately after the prompt. That beats correlating timestamps.

The comparison is observational, not an experiment — see ``CONFOUND_NOTE``.
"""
from __future__ import annotations

import math

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from bisect import bisect_right
from statistics import median

RECALL_MARKER = "## Recalled Memories"

CONFOUND_NOTE = (
    "Observational, not randomised: recall fires only when it finds a good "
    "match, and it matches on familiar work — which may be cheaper anyway. "
    "Read a positive result as an upper bound on the true effect."
)

#: Weak injects dilute ATT and must not enter the control arm either.
MIN_RECALL_CHARS = 80

#: Matched ATT ship floors (design Approach 1′).
MIN_MATCH_RATE = 0.60
MIN_MATCHED_PAIRS = 50

#: Prompt-length ratio caliper: reject controls outside [1/r, r].
PROMPT_RATIO_CALIPER = 3.0

CLAIM_SCOPE = "claude_code_episodes"


@dataclass
class Episode:
    session_id: str = ""
    project: str = ""
    conversation_key: str = ""
    started_at: float = 0.0
    prompt_chars: int = 0
    had_recall: bool = False
    recall_chars: int = 0
    assistant_steps: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    output_tokens: int = 0
    tool_names: list[str] = field(default_factory=list)
    #: The prompt as the recall holdout recorded it, for matching its rows.
    prompt_preview: str = ""
    #: Arm in the randomized recall holdout, or None when this prompt was not
    #: in it. Unlike ``had_recall`` this was assigned at random among prompts
    #: recall matched, so the two arms differ only in whether memories arrived.
    recall_arm: str | None = None
    #: Whether the user's next prompt in this session pushed back on the work,
    #: as ``feedback.looks_like_correction`` reads it. None for a session's last
    #: prompt, which has nothing after it to read.
    followed_by_correction: bool | None = None

    @property
    def context_tokens(self) -> int:
        """Everything the model had to read across the episode."""
        return self.input_tokens + self.cache_read_tokens + self.cache_creation_tokens

    @property
    def total_tokens(self) -> int:
        return self.context_tokens + self.output_tokens

    @property
    def cost_units(self) -> float:
        """Billed tokens weighted by what each kind actually costs.

        Raw token totals are dominated by cache reads, which are the cheapest
        thing in the request — summing them unweighted makes an episode look
        expensive when it was mostly cache hits. These are Anthropic's relative
        rates (cache read 0.1x input, cache write 1.25x, output 5x), so the
        number tracks spend rather than volume.

        Crucially this counts ``cache_creation`` at full weight, so the cost of
        re-forming the prompt cache after a rewrite shows up here — the one
        thing memor's own ledger cannot see.
        """
        return (
            self.input_tokens
            + self.cache_creation_tokens * 1.25
            + self.cache_read_tokens * 0.10
            + self.output_tokens * 5.0
        )


def _epoch(ts) -> float:
    if isinstance(ts, (int, float)):
        return float(ts)
    if isinstance(ts, str):
        try:
            return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return 0.0
    return 0.0


def is_user_prompt(rec: dict) -> bool:
    """True only for real human input, not tool results wearing a user label."""
    if rec.get("type") != "user":
        return False
    content = rec.get("message", {}).get("content")
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        kinds = {b.get("type") for b in content if isinstance(b, dict)}
        # A tool_result block anywhere means this is a mid-loop record.
        if "tool_result" in kinds:
            return False
        return "text" in kinds
    return False


def _prompt_text(rec: dict) -> str:
    content = rec.get("message", {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            b.get("text", "")
            for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        )
    return ""


def memor_recall_chars(rec: dict) -> int:
    """Length of memor's injected context, or 0 if this is not a memor recall."""
    if rec.get("type") != "attachment":
        return 0
    att = rec.get("attachment") or {}
    if att.get("type") != "hook_additional_context":
        return 0
    content = att.get("content")
    text = content if isinstance(content, str) else json.dumps(content)
    if RECALL_MARKER not in text:
        return 0
    return len(text)


def attach_logged_recalls(episodes: list[Episode],
                          recalls: list[tuple[float, int]]) -> None:
    """Mark episodes served by a recall that left no trace in the transcript.

    Hook-injected memories arrive as a transcript attachment, which is what
    ``memor_recall_chars`` looks for. Proxy-injected memories are spliced into
    the API request body and never reach the transcript at all, so from the
    meter's point of view a proxied episode looks untreated. Counting those as
    controls puts treated episodes in the control arm, which drags any measured
    effect toward zero -- the failure mode is a false "no effect", the one
    verdict that looks like an honest null.

    Episodes are consecutive in time, so a recall belongs to the last episode
    that began before it. Recalls with no episode before them are dropped
    rather than guessed at.
    """
    if not episodes or not recalls:
        return
    ordered = sorted(episodes, key=lambda e: e.started_at)
    starts = [e.started_at for e in ordered]
    for timestamp, tokens in recalls:
        idx = bisect_right(starts, timestamp) - 1
        if idx < 0:
            continue
        episode = ordered[idx]
        episode.had_recall = True
        # Tokens, not characters: this path only ever knows the token count.
        # recall_chars stays comparable because it is used as a presence
        # signal and a rough magnitude, never converted back to characters.
        episode.recall_chars += max(tokens, 1)


def parse_episodes(path: Path, *, project: str = "", session_id: str = "") -> list[Episode]:
    """Split one transcript into episodes."""
    from memor.feedback import is_interrupt_marker, looks_like_correction

    episodes: list[Episode] = []
    current: Episode | None = None
    sid = session_id or path.stem
    convo_key = ""
    # The latest episode, waiting for the user's next words to judge it.
    pending: Episode | None = None

    for line in path.read_text(errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue

        if is_user_prompt(rec):
            text = _prompt_text(rec)
            # An interrupt marker is harness text, not the user's reply: the
            # episode it cut short is judged by whatever the user says next.
            interrupt = is_interrupt_marker(text)
            if pending is not None and not interrupt:
                pending.followed_by_correction = looks_like_correction(text)
            if not convo_key:
                from memor.conversation import conversation_key
                convo_key = conversation_key(text)
            current = Episode(
                session_id=sid,
                project=project,
                conversation_key=convo_key,
                started_at=_epoch(rec.get("timestamp")),
                prompt_chars=len(text),
                prompt_preview=text[:400],
            )
            episodes.append(current)
            if not interrupt:
                pending = current
            continue

        if current is None:
            continue

        chars = memor_recall_chars(rec)
        if chars:
            current.had_recall = True
            current.recall_chars += chars
            continue

        if rec.get("type") != "assistant":
            continue

        msg = rec.get("message", {})
        usage = msg.get("usage") or {}
        if usage:
            current.assistant_steps += 1
            current.input_tokens += usage.get("input_tokens", 0)
            current.cache_read_tokens += usage.get("cache_read_input_tokens", 0)
            current.cache_creation_tokens += usage.get("cache_creation_input_tokens", 0)
            current.output_tokens += usage.get("output_tokens", 0)

        content = msg.get("content", [])
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    current.tool_calls += 1
                    current.tool_names.append(block.get("name", "unknown"))

    return episodes


def scan_episodes(projects_dir: Path | None = None) -> list[Episode]:
    """Parse every Claude Code transcript into episodes."""
    root = projects_dir or (Path.home() / ".claude" / "projects")
    if not root.exists():
        return []
    from memor.project import resolve_project_from_claude_dir

    out: list[Episode] = []
    for project_dir in sorted(root.iterdir()):
        if not project_dir.is_dir():
            continue
        try:
            project = resolve_project_from_claude_dir(project_dir.name)
        except Exception:
            project = project_dir.name
        for transcript in sorted(project_dir.glob("*.jsonl")):
            try:
                out.extend(parse_episodes(transcript, project=project))
            except Exception:
                continue
    _attach_proxy_recalls(out)
    _attach_experiment(out)
    return out


def _attach_proxy_recalls(episodes: list[Episode]) -> None:
    """Fold in recalls the proxy served, which no transcript records.

    Best effort by design: the meter must still produce an answer from
    transcripts alone if the ledger is unavailable, and an episode that was
    already marked from its transcript is unaffected by a second source.
    """
    keyed: dict[str, list[Episode]] = {}
    for episode in episodes:
        if episode.conversation_key:
            keyed.setdefault(episode.conversation_key, []).append(episode)
    if not keyed:
        return
    try:
        from memor.store.sqlite_store import SqliteStore, read_dim

        db_path = str(Path.home() / ".memor" / "memor.db")
        if not Path(db_path).exists():
            return
        store = SqliteStore(db_path, dim=read_dim(db_path, 256))
        rows = store.db.execute(
            "SELECT conversation_key, timestamp, tokens_injected FROM recall_log "
            "WHERE conversation_key IS NOT NULL AND conversation_key != '' "
            "AND hits_count > 0"
        ).fetchall()
    except Exception:
        return
    by_key: dict[str, list[tuple[float, int]]] = {}
    for row in rows:
        by_key.setdefault(row["conversation_key"], []).append(
            (row["timestamp"] or 0.0, row["tokens_injected"] or 0))
    for key, group in keyed.items():
        recalls = by_key.get(key)
        if recalls:
            attach_logged_recalls(group, recalls)


def _norm(text: str) -> str:
    return " ".join((text or "").split())


def _preview_matches(row_preview: str, prompt: str) -> bool:
    """Whether a holdout row's 100-char preview is this episode's prompt.

    A preview shorter than the cut is the whole prompt and must match exactly;
    otherwise "fix" would claim the episode "fix the login bug".
    """
    a, b = _norm(row_preview), _norm(prompt)
    if not a or not b:
        return False
    if len(row_preview) < 100:
        return a == b
    return b.startswith(a)


#: How far after a recall's timestamp an episode may start and still own it.
#: The hook logs after recall runs, which can land a moment after or before
#: the transcript stamps the prompt.
_ARM_CLOCK_SLACK_S = 30.0


def attach_experiment_arms(episodes: list[Episode], rows: list[dict]) -> int:
    """Mark each episode with the holdout arm its prompt was assigned.

    Rows are matched within their conversation (hook rows by session id, proxy
    rows by conversation key) on the prompt text first, because a timestamp
    alone can land a hook row on the neighbouring prompt. Without a text match,
    a row belongs to the last episode that began before it, as for any other
    logged recall. An episode that collects both arms is excluded rather than
    guessed at. Returns how many episodes were excluded that way.
    """
    if not episodes or not rows:
        return 0
    by_session: dict[str, list[Episode]] = {}
    by_convo: dict[str, list[Episode]] = {}
    for e in episodes:
        if e.session_id:
            by_session.setdefault(e.session_id, []).append(e)
        if e.conversation_key:
            by_convo.setdefault(e.conversation_key, []).append(e)

    seen: dict[int, set[str]] = {}
    owners: dict[int, Episode] = {}
    for row in rows:
        arm = row.get("arm")
        if not arm:
            continue
        cands = by_session.get(row.get("session_id") or "") or \
            by_convo.get(row.get("conversation_key") or "")
        if not cands:
            continue
        ts = float(row.get("timestamp") or 0.0)
        preview = row.get("query_preview") or ""
        matched = [e for e in cands if _preview_matches(preview, e.prompt_preview)]
        if matched:
            owner = min(matched, key=lambda e: abs(e.started_at - ts))
        else:
            before = [e for e in cands if e.started_at <= ts + _ARM_CLOCK_SLACK_S]
            if not before:
                continue
            owner = max(before, key=lambda e: e.started_at)
        seen.setdefault(id(owner), set()).add(arm)
        owners[id(owner)] = owner

    conflicts = 0
    for key, arms in seen.items():
        if len(arms) == 1:
            owners[key].recall_arm = next(iter(arms))
        else:
            conflicts += 1
    return conflicts


def _attach_experiment(episodes: list[Episode]) -> None:
    """Fold in the recall holdout's arms. Best effort, like the proxy join."""
    try:
        from memor.store.sqlite_store import SqliteStore, read_dim

        db_path = str(Path.home() / ".memor" / "memor.db")
        if not Path(db_path).exists():
            return
        rows = SqliteStore(db_path, dim=read_dim(db_path, 256)).load_recall_experiment()
    except Exception:
        return
    attach_experiment_arms(episodes, rows)


#: Episodes per arm before the randomized comparison is reported at all.
HOLDOUT_MIN_PER_ARM = 30

#: The effect size the experiment is sized to resolve. Below a detectable floor
#: of this, a null result means "recall does not save 20%", which is worth
#: saying; above it, a null only means "not enough data yet".
HOLDOUT_TARGET_EFFECT_PCT = 20.0


def measure_holdout(episodes: list[Episode]) -> dict:
    """Recall's causal effect on episode cost, from the randomized arms.

    Both arms are prompts recall found memories for; assignment decided which
    ones received them. So the difference in billed cost per episode is what
    recall did, net of the tokens it injected, with no selection to correct
    for. Cost is weighted like the provider bills it (``cost_units``), so
    exploration avoided in cached reads is valued at cache-read price.

    Verdicts: ``not_running`` | ``insufficient_data`` | ``unresolved`` |
    ``no_effect`` | ``saves`` | ``costs``. ``unresolved`` is a null from an
    experiment that could not yet have seen a 20% effect; ``no_effect`` is a
    null from one that could have.
    """
    from memor.recall_experiment import ARM_CONTROL, ARM_TREATMENT, holdout_setting

    usable = [e for e in episodes if e.assistant_steps > 0 and e.recall_arm]
    treat = [e for e in usable if e.recall_arm == ARM_TREATMENT]
    ctrl = [e for e in usable if e.recall_arm == ARM_CONTROL]
    fraction, source = holdout_setting()
    out: dict = {
        "n_recall": len(treat), "n_withheld": len(ctrl),
        "min_per_arm": HOLDOUT_MIN_PER_ARM,
        # Whether it is on *now*. Rows from an earlier run still count, so a
        # result can exist while the experiment is off, and the reverse.
        "setting": {"fraction": fraction, "source": source},
    }
    if not treat and not ctrl:
        out["verdict"] = "not_running"
        return out
    out["corrections"] = measure_corrections(treat, ctrl)

    def mean(xs, key):
        return sum(key(e) for e in xs) / len(xs) if xs else 0.0

    cost = lambda e: e.cost_units  # noqa: E731
    out.update({
        "mean_cost_recall": round(mean(treat, cost), 1),
        "mean_cost_withheld": round(mean(ctrl, cost), 1),
        "mean_tool_calls_recall": round(mean(treat, lambda e: e.tool_calls), 2),
        "mean_tool_calls_withheld": round(mean(ctrl, lambda e: e.tool_calls), 2),
    })
    if len(treat) < HOLDOUT_MIN_PER_ARM or len(ctrl) < HOLDOUT_MIN_PER_ARM:
        out["verdict"] = "insufficient_data"
        return out

    delta = _delta_pct_mean(ctrl, treat, cost)
    floor = _mde_pct(ctrl, treat, cost)
    out["cost_delta_pct"] = delta
    out["tool_call_delta_pct"] = _delta_pct_mean(ctrl, treat, lambda e: e.tool_calls)
    out["mde_pct"] = floor
    out["avoided_units_per_episode"] = round(mean(ctrl, cost) - mean(treat, cost), 1)

    # Episodes per arm needed to resolve the target effect at this store's own
    # variance: the same 80%-power, alpha-0.05 rule as ``_mde_pct``, inverted.
    base = mean(ctrl, cost)
    var = sum((cost(e) - base) ** 2 for e in ctrl) / len(ctrl)
    tmean = mean(treat, cost)
    var += sum((cost(e) - tmean) ** 2 for e in treat) / len(treat)
    if base > 0:
        out["n_needed_per_arm"] = math.ceil(
            2.8 ** 2 * var / (HOLDOUT_TARGET_EFFECT_PCT / 100 * base) ** 2)

    if delta is None or floor is None:
        out["verdict"] = "insufficient_data"
    elif abs(delta) > floor:
        out["verdict"] = "saves" if delta > 0 else "costs"
    elif floor <= HOLDOUT_TARGET_EFFECT_PCT:
        out["verdict"] = "no_effect"
    else:
        out["verdict"] = "unresolved"
    return out


def measure_corrections(treat: list[Episode], ctrl: list[Episode]) -> dict:
    """How often the user pushed back after an episode, by holdout arm.

    Cost says whether recall saved effort; it cannot say whether the work was
    right. Having to tell the agent again what was already settled is the
    failure memory exists to prevent, and it shows as a correction in the
    user's next prompt. The detector misreads some turns, but assignment was
    random, so its misreads fall on both arms alike and the difference between
    them is still recall's effect.

    Rates are judged against a target of recall halving the withheld rate:
    ``no_effect`` means the experiment could have seen that and did not.
    Verdicts: ``insufficient_data`` | ``no_corrections`` | ``unresolved`` |
    ``no_effect`` | ``fewer_corrections`` | ``more_corrections``.
    """
    judged_t = [e for e in treat if e.followed_by_correction is not None]
    judged_c = [e for e in ctrl if e.followed_by_correction is not None]
    hits_t = sum(e.followed_by_correction for e in judged_t)
    hits_c = sum(e.followed_by_correction for e in judged_c)
    out: dict = {
        "n_recall": len(judged_t), "n_withheld": len(judged_c),
        "corrected_recall": hits_t, "corrected_withheld": hits_c,
    }
    if judged_t:
        out["rate_recall_pct"] = round(100.0 * hits_t / len(judged_t), 1)
    if judged_c:
        out["rate_withheld_pct"] = round(100.0 * hits_c / len(judged_c), 1)
    if len(judged_t) < HOLDOUT_MIN_PER_ARM or len(judged_c) < HOLDOUT_MIN_PER_ARM:
        out["verdict"] = "insufficient_data"
        return out

    n_t, n_c = len(judged_t), len(judged_c)
    p_t, p_c = hits_t / n_t, hits_c / n_c
    pooled = (hits_t + hits_c) / (n_t + n_c)
    if pooled == 0:
        out["verdict"] = "no_corrections"
        return out
    # Same 80%-power, alpha-0.05 rule as ``_mde_pct``, for two proportions.
    floor = 2.8 * math.sqrt(pooled * (1 - pooled) * (1 / n_t + 1 / n_c))
    delta = p_c - p_t
    out["delta_pts"] = round(100.0 * delta, 1)
    out["mde_pts"] = round(100.0 * floor, 1)
    target = p_c / 2
    if target > 0:
        out["target_pts"] = round(100.0 * target, 1)
        out["n_needed_per_arm"] = math.ceil(
            2.8 ** 2 * 2 * pooled * (1 - pooled) / target ** 2)
    if abs(delta) > floor:
        out["verdict"] = "fewer_corrections" if delta > 0 else "more_corrections"
    elif target > 0 and floor <= target:
        out["verdict"] = "no_effect"
    else:
        out["verdict"] = "unresolved"
    return out


CORRECTION_VERDICT_TEXT = {
    "insufficient_data": "collecting: too few episodes per arm to compare",
    "no_corrections": "no corrections in either arm yet",
    "unresolved": "no clear difference yet, and too few episodes to rule out "
                  "recall halving corrections",
    "no_effect": "no measurable effect: recall does not halve how often you "
                 "correct the agent",
    "fewer_corrections": "you correct the agent less often with recall",
    "more_corrections": "you correct the agent MORE often with recall",
}


def format_corrections(c: dict) -> list[str]:
    """The quality half of the holdout: corrections after an episode."""
    def rate(arm):
        if f"rate_{arm}_pct" not in c:
            return "-"
        return f"{c[f'rate_{arm}_pct']:.1f}% ({c[f'corrected_{arm}']}/{c[f'n_{arm}']})"

    lines = [f"  corrected afterwards:    recall={rate('recall')}  "
             f"withheld={rate('withheld')}"]
    if "delta_pts" in c:
        lines.append(
            f"  correction difference: {c['delta_pts']:+.1f} pts "
            f"(positive = fewer with recall), detectable floor {c['mde_pts']:.1f} pts")
    if c["verdict"] == "unresolved" and c.get("n_needed_per_arm"):
        lines.append(
            f"  ~{c['n_needed_per_arm']:,} episodes per arm would resolve recall "
            f"halving corrections at this rate")
    lines.append(f"  CORRECTIONS: {CORRECTION_VERDICT_TEXT[c['verdict']]}")
    return lines


HOLDOUT_VERDICT_TEXT = {
    "not_running": "no episodes recorded yet",
    "insufficient_data": "collecting: too few episodes per arm to compare",
    "unresolved": "no clear difference yet, and too few episodes to rule out 20%",
    "no_effect": "no measurable effect: recall does not change episode cost by 20%",
    "saves": "recall makes episodes cheaper",
    "costs": "recall makes episodes MORE expensive",
}


def format_holdout(measured: dict) -> list[str]:
    """The randomized result: the one causal number about recall."""
    lines = ["", "MEASURED (randomized recall holdout)"]
    setting = measured.get("setting") or {"fraction": 0.0, "source": "off"}
    if setting["fraction"] > 0:
        where = ("MEMOR_RECALL_HOLDOUT_FRACTION" if setting["source"] == "env"
                 else "~/.memor/config.json")
        lines.append(f"  holdout: on, {setting['fraction']:.0%} of matched prompts "
                     f"withheld (from {where})")
    else:
        lines.append("  holdout: off. Start it with `memor recall-holdout 0.1`")
    v = measured.get("verdict", "not_running")
    if v == "not_running":
        if setting["fraction"] > 0:
            lines.append(f"  {HOLDOUT_VERDICT_TEXT[v]}")
        return lines
    lines.append(
        f"  episodes: recall={measured['n_recall']:,}  "
        f"withheld={measured['n_withheld']:,}  (need {measured['min_per_arm']} per arm)")
    lines.append(
        f"  billed cost per episode: recall={measured['mean_cost_recall']:,.0f}  "
        f"withheld={measured['mean_cost_withheld']:,.0f}  (base-input tokens)")
    lines.append(
        f"  tool calls per episode:  recall={measured['mean_tool_calls_recall']}  "
        f"withheld={measured['mean_tool_calls_withheld']}")
    if "cost_delta_pct" in measured and measured["cost_delta_pct"] is not None:
        lines.append(
            f"  cost difference: {measured['cost_delta_pct']:+.1f}% "
            f"(positive = cheaper with recall), detectable floor "
            f"{measured['mde_pct']:.1f}%")
    if v == "unresolved" and measured.get("n_needed_per_arm"):
        lines.append(
            f"  ~{measured['n_needed_per_arm']:,} episodes per arm would resolve a "
            f"{HOLDOUT_TARGET_EFFECT_PCT:.0f}% effect at this variance")
    lines.append(f"  VERDICT: {HOLDOUT_VERDICT_TEXT[v]}")
    if measured.get("corrections"):
        lines.extend(format_corrections(measured["corrections"]))
    lines.append(
        "  Both arms are prompts recall matched; only delivery was randomized, so")
    lines.append(
        "  each difference is recall's effect (cost is net of what it injected).")
    if measured.get("corrections"):
        lines.append(
            "  A correction is the user's next prompt pushing back, as memor's")
        lines.append(
            "  detector reads it; its misreads fall on both arms alike.")
    return lines


def whole_product_ledger(store, measured: dict, recalled_episodes: int) -> dict:
    """Compression and recall on one ledger, with recall's benefit when measured.

    The ledger memor has always shown counted recall purely as a cost, the
    tokens it injected, because its benefit (exploration it prevented) had no
    defensible number. The holdout supplies one. It is added only when the
    randomized comparison reached a verdict, and only as an extrapolation over
    recalled episodes, labelled as such.
    """
    saved = store.get_proxy_savings_summary(days=None)["tokens_saved"]
    try:
        injected = store.db.execute(
            "SELECT COALESCE(SUM(tokens_injected), 0) AS t FROM recall_log").fetchone()["t"]
    except Exception:
        injected = 0
    out = {
        "compression_saved": int(saved),
        "recall_injected": int(injected),
        "net_counted": int(saved) - int(injected),
        "recalled_episodes": recalled_episodes,
    }
    if measured.get("verdict") in ("saves", "costs"):
        per = measured["avoided_units_per_episode"]
        out["recall_measured_per_episode"] = per
        out["recall_extrapolated"] = round(per * recalled_episodes)
        # The measured effect is already net of injection, so the counted cost
        # is not subtracted a second time.
        out["net_with_measured_recall"] = int(saved) + out["recall_extrapolated"]
    return out


def format_ledger(ledger: dict) -> list[str]:
    def row(label: str, value: float, note: str = "", signed: bool = False) -> str:
        num = f"{value:+,.0f}" if signed else f"{value:,.0f}"
        return f"  {label:<28}{num:>14}  {note}".rstrip()

    lines = ["", "WHOLE PRODUCT, lifetime"]
    lines.append(row("compression saved", ledger["compression_saved"], "tokenizer estimate"))
    lines.append(row("recall injected", -ledger["recall_injected"], "counted cost"))
    lines.append(row("net, recall as a cost only", ledger["net_counted"]))
    if "recall_extrapolated" not in ledger:
        lines.append("  recall's benefit is not counted until the holdout reaches a verdict")
        return lines
    lines.append(row("recall, measured", ledger["recall_measured_per_episode"],
                     "per episode, net of injection (randomized)", signed=True))
    lines.append(row(f"  x {ledger['recalled_episodes']:,} recalled episodes",
                     ledger["recall_extrapolated"], "extrapolated", signed=True))
    lines.append(row("net, with recall measured", ledger["net_with_measured_recall"]))
    lines.append(
        "  Recall's line is billed-cost weighted (cache reads at 0.1x); compression's")
    lines.append("  is raw tokens. Read the net as a direction, not an invoice.")
    return lines


def _stats(episodes: list[Episode]) -> dict:
    if not episodes:
        return {"n": 0}
    return {
        "n": len(episodes),
        "median_tool_calls": median(e.tool_calls for e in episodes),
        "median_total_tokens": median(e.total_tokens for e in episodes),
        "median_steps": median(e.assistant_steps for e in episodes),
        "median_prompt_chars": median(e.prompt_chars for e in episodes),
        "mean_tool_calls": round(sum(e.tool_calls for e in episodes) / len(episodes), 2),
        "mean_total_tokens": round(sum(e.total_tokens for e in episodes) / len(episodes)),
    }


def summarize(episodes: list[Episode], *, min_per_arm: int = 20) -> dict:
    """Compare episodes with recall against episodes without, via matched ATT.

    ``min_per_arm`` still gates per-project diagnostic blocks. The headline
    verdict comes from matched ATT (Approach 1′), not stratum sign-flip.
    """
    treated, controls, excluded_weak = eligible_episodes(episodes)
    usable = [e for e in episodes if e.assistant_steps > 0]

    # Keep legacy arm stats for the report table (eligible treated vs controls).
    with_r = treated
    without = controls

    by_project: dict[str, dict] = {}
    for project in sorted({e.project for e in usable}):
        p_with = [e for e in with_r if e.project == project]
        p_without = [e for e in without if e.project == project]
        entry = {
            "with_recall": _stats(p_with),
            "without_recall": _stats(p_without),
            "scored": len(p_with) >= min_per_arm and len(p_without) >= min_per_arm,
        }
        if entry["scored"]:
            entry["tool_call_delta_pct"] = _delta_pct(
                p_without, p_with, lambda e: e.tool_calls
            )
            entry["token_delta_pct"] = _delta_pct(
                p_without, p_with, lambda e: e.total_tokens
            )
        by_project[project] = entry

    pairs, match_stats = match_treated_controls(with_r, without)
    matched = matched_att(pairs)
    matched.update(match_stats)
    matched["excluded_weak_injects"] = excluded_weak

    overall = {
        "episodes": len(episodes),
        "usable": len(usable),
        "with_recall": _stats(with_r),
        "without_recall": _stats(without),
        "scored": matched.get("n_pairs", 0) >= MIN_MATCHED_PAIRS,
        "median_injected_chars": (
            median(e.recall_chars for e in with_r) if with_r else 0
        ),
        "min_per_arm": min_per_arm,
        "matched": matched,
        "matched_att_pct": matched.get("tool_call_delta_pct"),
        "match_rate": matched.get("match_rate"),
    }
    if len(with_r) >= min_per_arm and len(without) >= min_per_arm:
        overall["tool_call_delta_pct"] = _delta_pct_mean(
            without, with_r, lambda e: e.tool_calls
        )
        overall["token_delta_pct"] = _delta_pct(without, with_r, lambda e: e.total_tokens)

    strata = stratified_deltas(with_r, without)
    # Mark exploratory band for report copy; it does not set the headline.
    for cell in strata:
        if cell["prompt_chars"].endswith("+") or cell["prompt_chars"].startswith("400"):
            cell["exploratory"] = True
        else:
            cell["exploratory"] = False

    overall["project_adjusted"] = project_adjusted_delta(with_r, without)
    overall["verdict"] = verdict_from_matched(
        matched, match_rate=matched.get("match_rate") or 0.0
    )
    return {
        "overall": overall,
        "by_project": by_project,
        "strata": strata,
        "measured": measure_holdout(episodes),
        "confound": CONFOUND_NOTE,
        "claim_scope": CLAIM_SCOPE,
    }


def eligible_episodes(
    episodes: list[Episode],
) -> tuple[list[Episode], list[Episode], int]:
    """Split usable episodes into treated / control; drop weak injects."""
    treated: list[Episode] = []
    controls: list[Episode] = []
    excluded = 0
    for e in episodes:
        if e.assistant_steps <= 0:
            continue
        if e.had_recall:
            if e.recall_chars >= MIN_RECALL_CHARS:
                treated.append(e)
            else:
                excluded += 1
        else:
            controls.append(e)
    return treated, controls, excluded


def _prompt_band(chars: int) -> tuple[int, int]:
    for lo, hi in _PROMPT_STRATA:
        if lo <= chars < hi:
            return lo, hi
    return _PROMPT_STRATA[-1]


def match_treated_controls(
    treated: list[Episode], controls: list[Episode]
) -> tuple[list[tuple[Episode, Episode]], dict]:
    """Match each treated episode to a control in the same project × prompt band."""
    from collections import defaultdict

    pools: dict[tuple, list[int]] = defaultdict(list)
    for i, c in enumerate(controls):
        pools[(_prompt_band(c.prompt_chars), c.project)].append(i)

    def _best(t: Episode, *, allow_used: bool, used: set[int]) -> int | None:
        key = (_prompt_band(t.prompt_chars), t.project)
        best_i = None
        best_score = None
        for idx in pools.get(key, []):
            if not allow_used and idx in used:
                continue
            c = controls[idx]
            if t.prompt_chars <= 0 or c.prompt_chars <= 0:
                continue
            ratio = max(t.prompt_chars / c.prompt_chars, c.prompt_chars / t.prompt_chars)
            if ratio > PROMPT_RATIO_CALIPER:
                continue
            score = abs(math.log1p(c.prompt_chars) - math.log1p(t.prompt_chars))
            if best_score is None or score < best_score:
                best_score = score
                best_i = idx
        return best_i

    used: set[int] = set()
    pairs: list[tuple[Episode, Episode]] = []
    unmatched: list[Episode] = []
    for t in treated:
        idx = _best(t, allow_used=False, used=used)
        if idx is None:
            unmatched.append(t)
            continue
        used.add(idx)
        pairs.append((t, controls[idx]))

    reuse_count = 0
    still: list[Episode] = []
    for t in unmatched:
        idx = _best(t, allow_used=True, used=used)
        if idx is None:
            still.append(t)
            continue
        reuse_count += 1
        pairs.append((t, controls[idx]))

    n_treated = len(treated)
    n_pairs = len(pairs)
    stats = {
        "match_rate": round(n_pairs / n_treated, 3) if n_treated else 0.0,
        "unmatched_treated": len(still),
        "reuse_rate": round(reuse_count / n_pairs, 3) if n_pairs else 0.0,
        "n_treated_eligible": n_treated,
        "n_controls": len(controls),
    }
    return pairs, stats


def matched_att(pairs: list[tuple[Episode, Episode]]) -> dict:
    """Tool-call ATT on matched pairs. Positive = recall used fewer tools."""
    if not pairs:
        return {
            "n_pairs": 0,
            "tool_call_delta_pct": None,
            "token_delta_pct": None,
            "mde_pct": None,
        }
    ctrl_tools = [c.tool_calls for _, c in pairs]
    treat_tools = [t.tool_calls for t, _ in pairs]
    mean_c = sum(ctrl_tools) / len(ctrl_tools)
    mean_t = sum(treat_tools) / len(treat_tools)
    delta = None
    if mean_c:
        delta = round((mean_c - mean_t) / mean_c * 100, 1)

    diffs = [c.tool_calls - t.tool_calls for t, c in pairs]
    mde = None
    if mean_c and len(diffs) >= 2:
        mean_d = sum(diffs) / len(diffs)
        var = sum((d - mean_d) ** 2 for d in diffs) / (len(diffs) - 1)
        se = math.sqrt(var / len(diffs))
        mde = round(100.0 * 2.8 * se / mean_c, 1)

    ctrl_tok = [c.total_tokens for _, c in pairs]
    treat_tok = [t.total_tokens for t, _ in pairs]
    mean_ct = sum(ctrl_tok) / len(ctrl_tok) if ctrl_tok else 0
    mean_tt = sum(treat_tok) / len(treat_tok) if treat_tok else 0
    token_delta = (
        round((mean_ct - mean_tt) / mean_ct * 100, 1) if mean_ct else None
    )

    return {
        "n_pairs": len(pairs),
        "tool_call_delta_pct": delta,
        "token_delta_pct": token_delta,
        "mde_pct": mde,
    }


def verdict_from_matched(att: dict, *, match_rate: float) -> str:
    """Headline verdict from matched ATT (design Approach 1′)."""
    n_pairs = att.get("n_pairs") or 0
    if n_pairs < MIN_MATCHED_PAIRS or match_rate < MIN_MATCH_RATE:
        return "insufficient_data"
    delta = att.get("tool_call_delta_pct")
    if delta is None:
        return "insufficient_data"
    mde = att.get("mde_pct")
    floor = EFFECT_THRESHOLD_PCT
    if mde is not None:
        floor = max(floor, mde)
    if abs(delta) <= floor:
        return "no_effect"
    return "saves" if delta > 0 else "costs"


def project_adjusted_delta(with_r: list[Episode], without: list[Episode],
                           *, min_per_arm: int = 25) -> dict:
    """The difference within each project, pooled on a common weighting.

    The arms are not drawn from the same projects: on the development machine
    plirin is 42% of the recalled arm against 16% of the control, and ygo is 9%
    against 28%. Projects differ in how tool-heavy they are, so an aggregate
    over the pooled arms is partly measuring which projects happen to get
    recall. Measured there, the naive aggregate reads -33.3% while the
    within-project difference is -6.1% -- five sixths of the headline was
    project mix.

    Each project contributes its own difference, weighted by its episode count,
    so no project can dominate through volume alone. Projects without enough
    episodes in both arms are excluded rather than estimated from a handful.
    """
    by_project: dict[str, dict] = {}
    for e in with_r:
        by_project.setdefault(e.project, {"w": [], "n": []})["w"].append(e)
    for e in without:
        by_project.setdefault(e.project, {"w": [], "n": []})["n"].append(e)

    deltas: list[tuple[float, int]] = []
    contributions: list[dict] = []
    for project, arms in sorted(by_project.items()):
        if len(arms["w"]) < min_per_arm or len(arms["n"]) < min_per_arm:
            continue
        delta = _delta_pct_mean(arms["n"], arms["w"], lambda e: e.tool_calls)
        if delta is None:
            continue
        weight = len(arms["w"]) + len(arms["n"])
        deltas.append((delta, weight))
        contributions.append({
            "project": project, "delta_pct": delta,
            "with_n": len(arms["w"]), "without_n": len(arms["n"]),
        })

    if not deltas:
        return {"scored": False, "projects": [], "min_per_arm": min_per_arm}

    total = sum(w for _, w in deltas)
    pooled = sum(d * w for d, w in deltas) / total
    spread = max(d for d, _ in deltas) - min(d for d, _ in deltas)
    return {
        "scored": True,
        "delta_pct": round(pooled, 1),
        "projects": contributions,
        "n_projects": len(contributions),
        "spread_pct": round(spread, 1),
        # Projects disagreeing in sign means there is no single effect to
        # report, whatever the pooled number happens to be.
        "consistent": all(d >= 0 for d, _ in deltas) or all(d <= 0 for d, _ in deltas),
        "min_per_arm": min_per_arm,
    }


#: Episode complexity bands. A 30-tool episode costs more than a 1-tool episode
#: for reasons unrelated to compression, so before/after is compared within
#: bands rather than in aggregate.
_COMPLEXITY_BANDS = ((0, 1), (1, 4), (4, 12), (12, 10**6))


def compare_at(episodes: list[Episode], boundary: float, *, min_per_cell: int = 15) -> dict:
    """Compare per-episode cost before and after a change, from billed tokens.

    ``boundary`` is a unix timestamp — when the change was switched on. This
    reads the provider's own usage numbers rather than memor's ledger, so it
    measures spend rather than what the compressor believed it saved, and it
    includes cache re-formation cost.

    Compared within complexity bands: if the week after a change happens to
    contain harder work, an aggregate would attribute that to the change.
    """
    before = [e for e in episodes if e.assistant_steps > 0 and e.started_at < boundary]
    after = [e for e in episodes if e.assistant_steps > 0 and e.started_at >= boundary]

    bands = []
    for lo, hi in _COMPLEXITY_BANDS:
        b = [e for e in before if lo <= e.tool_calls < hi]
        a = [e for e in after if lo <= e.tool_calls < hi]
        cell = {
            "tool_calls": f"{lo}-{'+' if hi > 10**5 else hi}",
            "n_before": len(b),
            "n_after": len(a),
            "scored": len(b) >= min_per_cell and len(a) >= min_per_cell,
            "cost_delta_pct": None,
            "median_cost_before": median(e.cost_units for e in b) if b else 0,
            "median_cost_after": median(e.cost_units for e in a) if a else 0,
        }
        if cell["scored"]:
            base = cell["median_cost_before"]
            if base:
                cell["cost_delta_pct"] = round(
                    (base - cell["median_cost_after"]) / base * 100, 1
                )
        bands.append(cell)

    scored = [c for c in bands if c["scored"] and c["cost_delta_pct"] is not None]
    overall = None
    if before and after:
        mb = median(e.cost_units for e in before)
        if mb:
            overall = round((mb - median(e.cost_units for e in after)) / mb * 100, 1)

    if len(scored) < 2:
        verdict = "insufficient_data"
    elif len({c["cost_delta_pct"] > 0 for c in scored}) > 1:
        verdict = "no_effect"
    elif overall is None or abs(overall) < EFFECT_THRESHOLD_PCT:
        verdict = "no_effect"
    else:
        verdict = "cheaper" if overall > 0 else "dearer"

    return {
        "boundary": boundary,
        "n_before": len(before),
        "n_after": len(after),
        "cost_delta_pct": overall,
        "bands": bands,
        "verdict": verdict,
        "confound": (
            "Observational: traffic differs week to week. Compared within "
            "complexity bands, but only a flag that flips daily would control "
            "for drift properly."
        ),
    }


COST_VERDICT_TEXT = {
    "insufficient_data": "not enough episodes on both sides yet",
    "no_effect": "no measurable change in cost",
    "cheaper": "episodes cost less after the change",
    "dearer": "episodes cost MORE after the change",
}


def format_comparison(result: dict) -> list[str]:
    lines = ["memor — cost per episode, before vs after", "=" * 58]
    lines.append(f"episodes before={result['n_before']:,}  after={result['n_after']:,}")
    lines.append("")
    lines.append(f"{'tool calls':<14}{'n before':>10}{'n after':>9}{'cost delta':>13}")
    for c in result["bands"]:
        delta = (
            f"{c['cost_delta_pct']:+.1f}%" if c["cost_delta_pct"] is not None
            else "(too few)"
        )
        lines.append(
            f"  {c['tool_calls']:<12}{c['n_before']:>10,}{c['n_after']:>9,}{delta:>13}"
        )
    lines.append("")
    lines.append("=" * 58)
    lines.append(f"VERDICT: {COST_VERDICT_TEXT[result['verdict']]}")
    if result["cost_delta_pct"] is not None:
        lines.append(
            f"  aggregate: {result['cost_delta_pct']:+.1f}% "
            "(positive = cheaper after)"
        )
    if result["verdict"] == "no_effect":
        lines.append("  Direction is not consistent across complexity bands.")
    lines.append(f"  {result['confound']}")
    lines.append(
        "  Cost-weighted from the provider's own usage numbers, so cache"
    )
    lines.append("  re-formation is included rather than invisible.")
    return lines


VERDICT_TEXT = {
    "insufficient_data": "not enough episodes yet to say",
    "no_effect": "no measurable effect",
    "saves": "recall reduces work",
    "costs": "recall increases work",
}


def format_report(summary: dict) -> list[str]:
    o = summary["overall"]
    matched = o.get("matched") or {}
    lines = ["memor recall — episode-level accounting", "=" * 58]
    lines.append(
        f"episodes={o['episodes']:,}  usable={o['usable']:,}  "
        f"with_recall={o['with_recall'].get('n', 0):,}  "
        f"without={o['without_recall'].get('n', 0):,}"
    )
    scope = summary.get("claim_scope") or CLAIM_SCOPE
    lines.append(f"claim_scope={scope}")
    if matched:
        lines.append(
            f"matched_pairs={matched.get('n_pairs', 0):,}  "
            f"match_rate={matched.get('match_rate', 0):.0%}  "
            f"reuse_rate={matched.get('reuse_rate', 0):.0%}  "
            f"unmatched={matched.get('unmatched_treated', 0):,}"
        )
        if matched.get("excluded_weak_injects"):
            lines.append(
                f"excluded_weak_injects={matched['excluded_weak_injects']:,} "
                f"(recall_chars < {MIN_RECALL_CHARS})"
            )

    if o.get("verdict") == "insufficient_data" and not matched.get("n_pairs"):
        lines.append("")
        lines.append(f"VERDICT: {VERDICT_TEXT['insufficient_data']} "
                     f"(need {MIN_MATCHED_PAIRS} matched pairs, "
                     f"match_rate ≥ {MIN_MATCH_RATE:.0%})")
        if "measured" in summary:
            lines.extend(format_holdout(summary["measured"]))
        return lines

    a, b = o["with_recall"], o["without_recall"]
    lines.append("")
    lines.append(f"{'':<16}{'n':>7}{'tools(med)':>12}{'tools(mean)':>13}{'total tok':>12}")
    for label, d in (("with recall", a), ("without recall", b)):
        lines.append(
            f"{label:<16}{d.get('n', 0):>7}{d.get('median_tool_calls', 0):>12}"
            f"{d.get('mean_tool_calls', 0):>13}{d.get('median_total_tokens', 0):>12,}"
        )
    lines.append("")
    lines.append(f"median context injected per recall: ~{o.get('median_injected_chars', 0):,} chars")
    att = matched.get("tool_call_delta_pct")
    if att is not None:
        lines.append(
            f"matched ATT (tool calls): {att:+.1f}%  "
            f"(MDE {matched.get('mde_pct')}%)"
        )
    lines.append("")
    lines.append("Tool-call delta by prompt length (diagnostic; 400-+ exploratory):")
    for cell in summary["strata"]:
        tag = " exploratory" if cell.get("exploratory") else ""
        if not cell["scored"]:
            lines.append(
                f"  {cell['prompt_chars']:<10} n={cell['n_with']}/{cell['n_without']}"
                f"   (too few to score){tag}"
            )
            continue
        lines.append(
            f"  {cell['prompt_chars']:<10} n={cell['n_with']}/{cell['n_without']}"
            f"   {cell['tool_call_delta_pct']:+.1f}%{tag}"
        )
    lines.append("")
    lines.append("=" * 58)
    lines.append(f"VERDICT: {VERDICT_TEXT[o['verdict']]}")
    if o["verdict"] == "no_effect":
        lines.append(
            "  Matched ATT did not clear the noise floor (or MDE) after pairing"
        )
        lines.append(
            "  within project × prompt-length band. Strata above are diagnostic only."
        )
    elif o["verdict"] == "insufficient_data":
        lines.append(
            f"  Need ≥{MIN_MATCHED_PAIRS} matched pairs and match_rate "
            f"≥{MIN_MATCH_RATE:.0%} "
            f"(have {matched.get('n_pairs', 0)} pairs, "
            f"{matched.get('match_rate', 0):.0%})."
        )
    lines.append(f"  {summary['confound']}")
    if "measured" in summary:
        lines.extend(format_holdout(summary["measured"]))
    return lines


#: Prompt-length strata. Recall fires more on longer prompts, and longer prompts
#: often carry pasted context that changes how much exploration is needed — so
#: an aggregate difference can be entirely composition.
_PROMPT_STRATA = ((0, 60), (60, 150), (150, 400), (400, 10**9))

#: A median delta smaller than this is not distinguishable from noise here.
EFFECT_THRESHOLD_PCT = 10.0


def stratified_deltas(
    with_recall: list[Episode], without: list[Episode], *, min_per_cell: int = 20
) -> list[dict]:
    """Tool-call delta within each prompt-length band."""
    out: list[dict] = []
    for lo, hi in _PROMPT_STRATA:
        a = [e for e in with_recall if lo <= e.prompt_chars < hi]
        b = [e for e in without if lo <= e.prompt_chars < hi]
        cell = {
            "prompt_chars": f"{lo}-{'+' if hi >= 10**9 else hi}",
            "n_with": len(a),
            "n_without": len(b),
            "scored": len(a) >= min_per_cell and len(b) >= min_per_cell,
            "tool_call_delta_pct": None,
        }
        if cell["scored"]:
            # Mean, not median: tool calls are small integers, so a median
            # shifting by one reads as a 100-200% swing.
            cell["tool_call_delta_pct"] = _delta_pct_mean(b, a, lambda e: e.tool_calls)
            # A cell large enough to score is not necessarily large enough to
            # have a *sign*. Tool calls per episode have a standard deviation
            # larger than their mean, so a band of 250 episodes can only resolve
            # a difference of roughly a third. Three of the four real bands sit
            # in that state, and their signs are coin flips -- which the verdict
            # below was reading as a genuine reversal and using to veto a
            # well-powered aggregate. Recording the detectable floor lets that
            # rule distinguish disagreement from noise.
            cell["mde_pct"] = _mde_pct(b, a, lambda e: e.tool_calls)
            delta = cell["tool_call_delta_pct"]
            floor = cell["mde_pct"]
            cell["significant"] = (
                delta is not None and floor is not None and abs(delta) > floor
            )
        else:
            cell["mde_pct"] = None
            cell["significant"] = False
        out.append(cell)
    return out


def _mde_pct(baseline: list[Episode], treated: list[Episode], key) -> float | None:
    """Smallest difference this cell could detect, as a percent of baseline.

    Two-sample minimum detectable effect at 80% power and alpha 0.05. Reported
    rather than a p-value because the question here is not "is this difference
    real" but "could this cell have shown one at all" -- a cell whose floor
    exceeds any plausible effect is silent, not negative.
    """
    if len(baseline) < 2 or len(treated) < 2:
        return None
    base_vals = [key(e) for e in baseline]
    treat_vals = [key(e) for e in treated]
    base_mean = sum(base_vals) / len(base_vals)
    if base_mean == 0:
        return None
    var_b = sum((v - base_mean) ** 2 for v in base_vals) / len(base_vals)
    treat_mean = sum(treat_vals) / len(treat_vals)
    var_t = sum((v - treat_mean) ** 2 for v in treat_vals) / len(treat_vals)
    se = math.sqrt(var_b / len(base_vals) + var_t / len(treat_vals))
    return round(100.0 * 2.8 * se / base_mean, 1)


def verdict(overall: dict, strata: list[dict]) -> str:
    """Classify the result conservatively.

    An aggregate difference is only called an effect when it survives
    stratification — if the sign flips across prompt-length bands, the aggregate
    is composition, not causation. The same test is applied across projects,
    because the arms are not drawn from the same ones: measured on the
    development machine the naive aggregate read -33.3% while the within-project
    difference was -6.1%, so most of the headline was project mix rather than
    recall. Returns one of:
    ``insufficient_data`` | ``no_effect`` | ``saves`` | ``costs``.
    """
    if not overall.get("scored"):
        return "insufficient_data"
    scored = [c for c in strata if c["scored"] and c["tool_call_delta_pct"] is not None]
    if len(scored) < 2:
        return "insufficient_data"

    # Only a stratum that could actually detect a difference gets a vote. A
    # cell whose observed delta sits below its own detectable floor has a sign
    # by chance, and counting those as disagreement vetoed a well-powered
    # aggregate: on real data three of four bands were pure noise while the
    # aggregate showed +22.5% against a 13.5% floor.
    deciding = [c for c in scored if c.get("significant")]
    if len(deciding) >= 2:
        signs = {c["tool_call_delta_pct"] > 0 for c in deciding}
        if len(signs) > 1:
            return "no_effect"  # genuine reversal — the aggregate is composition

    adjusted = overall.get("project_adjusted") or {}
    if adjusted.get("scored") and not adjusted.get("consistent"):
        return "no_effect"  # projects disagree on direction

    # Prefer the project-adjusted figure: it answers "what does recall do"
    # rather than "which projects get recall".
    delta = adjusted.get("delta_pct") if adjusted.get("scored") \
        else overall.get("tool_call_delta_pct")
    if delta is None or abs(delta) < EFFECT_THRESHOLD_PCT:
        return "no_effect"
    return "saves" if delta > 0 else "costs"


def _delta_pct_mean(baseline: list[Episode], treated: list[Episode], key) -> float | None:
    """Percent reduction by mean — for small-integer counts like tool calls."""
    if not baseline or not treated:
        return None
    base = sum(key(e) for e in baseline) / len(baseline)
    treat = sum(key(e) for e in treated) / len(treated)
    if base == 0:
        return None
    return round((base - treat) / base * 100, 1)


def _delta_pct(baseline: list[Episode], treated: list[Episode], key) -> float | None:
    """Percent reduction from baseline to treated, by median. None if undefined."""
    if not baseline or not treated:
        return None
    base = median(key(e) for e in baseline)
    treat = median(key(e) for e in treated)
    if base == 0:
        return None
    return round((base - treat) / base * 100, 1)
