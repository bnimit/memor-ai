# Plan: proving memor works, and what it costs

Status: **plan, not built.** Written 2026-12-09 after a read of Memanto
(`memanto` 0.3.3 on PyPI, source read directly; memanto.ai and its arXiv paper
were unreachable from the session that wrote this). It extends, and does not
replace, `2026-09-06-task-outcome-benchmark-design.md` and
`2026-11-02-agent-outcome-eval-design.md`.

## Why now

memor measures itself more carefully than anything it competes with. It ships
holdouts, a provider-grounded ledger, and its own negative results. Even so,
the front page still cannot make one positive, checkable claim about memory:

| Claim | Status today | Evidence |
|---|---|---|
| Compression shrinks tool output | **measured** — 11.7% of all tool output, 43.3% where engaged, 0.8% blended over proxy traffic | `request-anatomy`, `hook-worth`, dashboard |
| Compression keeps what matters | **measured** — 96.2% answer-critical retention vs 50.3% for truncation | `eval-retention` |
| Retrieval finds the right session | **measured** — LongMemEval_S, n=120: 95.0% any-hit, 86.7% all-gold | `eval-longmemeval` |
| Compression makes an agent cheaper | **null, and uninformative** — pilot on tasks too short to exercise it | `docs/evals/2026-11-13-pilot-results.md` |
| Recall makes an agent cheaper | **powered null, observational** — matched ATT −15.6%, MDE 16.9% | `docs/eval/2026-09-17-recall-worth-matched.json` |
| Recall makes an agent better | **never tested** | — |
| What memory costs to run | **partly** — injected tokens are counted, but not priced over their cache lifetime | ledger |

There are also two loops that were opened and never closed:

- `prove-recall` G2 was stamped on 2026-09-18 and needed "≥7 days" of
  `MEMOR_RECALL_PROFILE=strict`. No later evidence file exists.
- The recall holdout shipped in 0.15.0. No `recall-worth` MEASURED result has
  been committed.

## What Memanto teaches, and what it does not

Memanto is a typed, explicitly written memory layer. It is a thin client over
its maker's hosted vector engine, Moorcheh, and its ranking is not in the open
code. Its proof has three parts:

1. **"Memory tax", or write-side cost.** It claims 0 LLM tokens per write,
   against 134,690 for Mem0 on its own temporal suite (0.1 s vs 48 min to
   ingest). This is a strong and simple claim. **memor already qualifies for
   it**: the default `ExtractiveDistiller` uses no LLM. memor just never says so.
2. **Accuracy against cost.** It plots 83.8% at $10.86 on its own DolphinBench
   against Mem0, Hindsight, Honcho and Supermemory. This is the right shape for
   a claim: one point per system, two axes, so it cannot be read as accuracy
   alone.
3. **It publishes the suites it loses.** memor already does this, more
   rigorously.

Memanto's gaps are also memor's openings:

- **No read-side cost.** Its LongMemEval 89.8% and LoCoMo 87.1% retrieve "up to
  100 chunks" per question, and it publishes no tokens-per-question figure. The
  prompt-side cost of memory goes unreported.
- **No agent-outcome evidence.** Every number scores a question-answering
  benchmark or a retrieval suite. None comes from a coding agent doing work.
- **Self-built benchmarks and self-run competitors.** Its README rightly calls
  these "directional, ours included".

Ideas worth testing in memor rather than copying:

- **A session-start briefing.** Memanto's `memory sync` writes stable
  preferences and decisions into CLAUDE.md or AGENTS.md once per session, rather
  than injecting on every prompt. This is a testable arm (see E), not a
  decision.
- **Replace rather than delete, with dates.** Its `--as-of` and
  `--changed-since` queries match memor's flag-gated supersession. memor
  already has `superseded_by` and `supersedes` edges.
- **Per-type retention.** This matches `MEMOR_TYPE_HALFLIFE`, which is also off
  by default.

What not to copy: a hosted, closed ranking engine, cloud-run conflict detection,
or a mandatory explicit `remember` call. Each one breaks local-first or
"nothing has to cooperate".

## The organising idea: an evidence chain, measured link by link

A null result at the end of a long chain says nothing about where the chain
broke. That is why the November pilot result was uninformative rather than
negative. memor's memory claim depends on five links, each measurable alone:

```
capture  ->  retrieve  ->  answer  ->  outcome  ->  field
is the fact  does recall   does a model  does an agent   on real users'
in the store? surface it?  answer right, finish work      traffic, does it
                           and for what  cheaper/better?  hold up?
                           token cost?
```

Each link gets a reproducible harness, a pre-registered ship bar, and a dated
evidence JSON in `docs/eval/`. Cost runs as a separate ledger (workstream B)
that every link reads from.

---

## Workstream A — close the open loops (week 1, $0)

Credibility first: finish what was started before starting anything new.

1. **Re-run `memor prove-recall`** on the main machine. G2's forward window is
   about 12 weeks overdue. Commit `docs/eval/2026-12-xx-prove-recall.json`,
   whatever its verdict.
2. **Read out the recall holdout.** Run `memor recall-worth` and commit the
   MEASURED section, with n per arm and the detectable floor. If the holdout was
   never switched on, switch it on (`memor recall-holdout 0.1`) and say so.
3. **Fix doc drift** that a sceptical reader would find in five minutes:
   - `README.md:884` says contradictions are "automatically deactivated". The
     code records soft, flag-gated disputes.
   - The "30-day auto-deactivate" claim. `deactivate_stale` runs only from
     `memor forget-stale`; automatic retirement goes through decay.
   - The test count. The badge says 1,804, the README says 1,760+, and the
     source holds about 1,650 `test_` functions. Generate the count from
     `pytest --collect-only -q` in CI.
4. **Add a `MEMOR_HOME` override.** There are 88 hardcoded `Path.home()` sites,
   including the hook socket and DB in `memor/hook_server.py:10-12`. The tier-2
   harness (E) needs each eval run pointed at an isolated store and socket
   without changing `HOME`, because changing `HOME` would also detach the
   agent's own login. Route every path through one `memor_home()` helper.

Ship bar: two evidence files committed, README claims match the code, and
`MEMOR_HOME` covered by a test that runs the hook end-to-end against a
temporary store.

## Workstream B — the "memory tax" ledger (week 1-2, $0)

A new `memor memory-tax` report, and a dashboard card, that prices both sides of
memory on this machine's own data:

| Line | Source | Note |
|---|---|---|
| Write: LLM tokens per ingested session | distiller | 0 for extractive; real count when `MEMOR_LLM_DISTILL` or the API distiller is on |
| Write: CPU-seconds per session, time-to-searchable | daemon timings | Memanto's "instant" claim; memor polls every 30 s, so say that |
| Read: tokens injected per prompt, p50/p95, by recall tier | `recall_log` | SKIP / LIGHT / FULL split |
| Read: **lifetime price of an injection** | ledger + `session_stats` | see below |
| Compression saved | `proxy_savings` | already provider-grounded where possible |
| Net | — | measured and estimated lines kept apart, as `compression-worth` does |

**The lifetime price of an injection.** Nobody reports this figure, and memor is
well placed to. Recall is written into the user turn, so it is billed once as a
cache write and then as a cache read on every later turn of the session. Its
real cost is:

```
tokens × (cache_write_price + cache_read_price × turns_remaining)
```

That is not `tokens × input_price`. `session_stats` already knows how many turns
followed each recall. This is the number the session-start-briefing experiment
(E, arm `briefing`) has to beat, and it settles whether per-prompt injection or
a stable prefix is cheaper on real traffic.

The headline sentence this enables, if the data supports it:
*"memor spends 0 LLM tokens to remember, and N tokens (≈$X per 1,000 prompts) to
recall."* Both halves are measured, which is more than any memory product
publishes today.

Ship bar: the report reproduces on a fixture store, with unit tests for the
lifetime-price formula against hand-computed sessions.

## Workstream C — LongMemEval end to end: accuracy against cost (week 2-3, ~$15-50)

`memor/eval/longmemeval.py` scores retrieval only. Extend it to the full loop
(`memor eval-longmemeval --answer`), so memor publishes the accuracy-against-cost
chart Memanto publishes, with the read-side cost Memanto leaves out.

**Arms.** All arms use the same reader model, prompt and judge.

| Arm | Context given to the reader | Purpose |
|---|---|---|
| `none` | the question only | floor |
| `full` | the whole haystack, about 115K tokens | the cost memory is meant to avoid |
| `oracle` | the gold evidence sessions only | ceiling for any retriever |
| `memor@500` / `@1500` / `@4000` / `@8000` | production `recall()` at that token budget | the frontier |

**Production path, not a harness path.** The current `run_case` indexes raw turns
as `session_chunk`s. The end-to-end mode must also run the default extractive
distiller over the haystack, so the memory lane is exercised as it ships. This
lesson is already written down in this repo: 63.8% → 8.6% when a harness stopped
taking shortcuts.

**Metrics:**

- Accuracy, using the benchmark's own judge prompt with a fixed judge model, and
  abstention questions included, because injecting junk shows up there.
- Input tokens, output tokens and $ per question.
- Retrieval latency.

**Cost, priced two ways.** Report both lines, because the cached one is the
honest comparison for a chat app that keeps history:

- Uncached `full`: about 115K × input price per question.
- Cached `full`: about 115K × cache-read price, the best case for "just keep the
  history".

At `memor/pricing.py` list prices for Sonnet 5.5, that is about $0.23 per
question uncached and about $0.023 cached, against about $0.003 for `memor@1500`.
So the advantage is roughly 70× against uncached history and roughly 7× against
cached history. Publishing only the 70× would be the kind of number this project
has refused to print.

**Budget.**

- n = 150: 120 stratified as today, plus 30 abstention questions.
- A Haiku 5.5 sweep costs about $10. Note that prompts over 100K tokens are
  billed at 5× on Haiku, and this matters for `full`.
- A Sonnet 5.5 confirmation costs about $40, almost all of it the `full` arm.

**Output.** `docs/eval/2026-12-xx-longmemeval-frontier.json` and an SVG frontier
chart (accuracy on y, $/question on log x), shown in the README beside the
existing retrieval number.

**Optional head-to-head.** Fill the `memor/eval/baselines/` slot with a
`memanto.py` adapter run in Memanto's on-prem mode (Docker + Ollama), at the same
token budgets. It is worth doing only if it can be run locally and fairly. If
Memanto needs its hosted engine to be competitive, say so and skip it rather
than benchmark a handicapped configuration.

**Caveat to print beside the chart.** LongMemEval is personal-assistant chat, not
coding work. It shows that the retrieve → answer link works and what it costs.
It is not evidence about coding agents. That is D and E.

Ship bar: chart and JSON committed, both cost lines printed, and every arm's
judge prompt and model recorded in the JSON.

## Workstream D — tier 1 on tasks that exercise compression (week 3-4, ~$60-200)

The November pilot's lesson was that the harness is sound but the tasks were
wrong. Targeted fixes produced 15 hook firings in 10 runs, and the largest
payload was 3,685 tokens. Keep the harness and change the tasks.

1. **Task filter, applied before any paired run.** A single dry run of the
   control arm must produce at least 50K tokens of tool output. Sources:
   - SWE-bench Verified instances with verbose test suites;
   - tasks in large repositories where the bug needs wide greps;
   - build failures with long logs.

   The log crusher is 88% of all savings (`docs/next-milestone.md`), so the
   task set must contain log-heavy work or it measures nothing.
2. **Fix the `text` compressor finding first.** Seven of 15 pilot firings saved
   1-3 tokens each. Either stop firing on content the classifier calls `text`
   or route it correctly. The test is an `answer_retention` plus `hook-worth`
   run before and after.
3. **Sizing from the pilot's own numbers.** Paired per-task cost deltas had a
   standard deviation of about 16.4 percentage points (from −27.8, −15.6,
   −13.8, +5.7 and +12.2). Detecting a 10% cost change at 80% power and
   α = 0.05 needs about (2.8 × 16.4 / 10)² ≈ **21 paired tasks**. Use 3
   repetitions each, for 126 runs. Long tasks cost about $0.40-1.50 per run,
   so the headline set is about $50-190.
4. **Run a 5-task pilot first** (20 runs, about $8-30). Its measured variance
   replaces the 16.4 pp before the headline set is approved.
5. **Pre-register.** Commit `memor/eval/tasks/PREREG-tier1.json` with tasks,
   arms, model, repetitions and metrics before the first paired run.

Publishable result: a cost delta with its 95% CI, with the pass-rate interval
beside it, phrased as "no regression detected (x/63 vs y/63, CI …)". The claim
is never "same score".

## Workstream E — tier 2: does memory make an agent better? (week 4-7, ~$50-250)

This is the only workstream that licenses a claim about memory, and the
September design has always said so. This plan makes it buildable.

**Generate session A in the harness; don't borrow it.** Earlier designs drew A
from this machine's history, which nobody else can reproduce. Instead, each
pair runs A headless, ingests A's transcript into an isolated store (needs
`MEMOR_HOME`, from A), and then runs B in the arms below. Anyone with the repo
and an API key can rerun the whole thing.

**Pair construction.** B must need something that exists only in A's
conversation. If B can be solved from the code alone, memory cannot help and
the pair measures noise. Shapes, strongest first:

1. **Decision, then application.** In A's prompt the user states a convention or
   rejects an approach, with a reason. B's task is underspecified without that
   decision, and B's hidden tests or a diff assertion check that it was
   followed. *Example:* A is told "never shell out to `git` from library code;
   use the `run_git` helper, because Windows CI lacks it on PATH". B's bug
   report invites a `subprocess` call, and B's hidden test asserts the helper
   was used.
2. **Debug, then recurrence.** A root-causes a bug class with a non-obvious
   cause, such as an environment quirk, a flaky fixture's real cause, or an
   ordering dependency. B hits the same class elsewhere. Score cost and turns
   to resolution.
3. **Control pairs.** A is unrelated to B. Memory should not help, and must not
   hurt. This measures the harm of injecting irrelevant memory directly, which
   the `strict` recall profile exists to reduce.

Mine candidates from this repo's history (`mine_tasks.py` already validates
FAIL_TO_PASS) and from one or two external repos, so the set is not only memor
fixing itself. Commit every pair in full.

**Arms for session B.** All share A's store, except `none`.

| Arm | What B gets | Why |
|---|---|---|
| `none` | nothing | baseline |
| `recall` | memor's per-prompt recall hook, production defaults | the product |
| `briefing` | a session-start block of A's distilled memories, written once and then cached | Memanto's design, tested rather than adopted |
| `oracle` | A's planted fact pasted into the prompt | ceiling: how much is there to win |

**Metrics:**

- Primary: resolved rate, and $ to resolution from `total_cost_usd`.
- Secondary: turns, and re-derivation (did B repeat exploration A already did).
- Headline: **oracle-gap closure**,
  `(cost_none − cost_recall) / (cost_none − cost_oracle)`. This is the share of
  the available win that memor captures. It holds up across task choice, and it
  stays interpretable when the absolute effect is small.

**Diagnose the chain on every pair.** Before running B, check capture (is A's
planted fact in the store?) and retrieval (does `recall(B's prompt)` return
it?). Both are free. A null at outcome with failed capture is a distiller
problem; a null with successful retrieval is an injection or usage problem.
Neither is "memory doesn't work".

**Sizing.**

- Pilot: 6 pairs (4 decision, 2 control) × 4 arms × 2 reps, plus 6 A runs, is
  about 54 runs, roughly $10-55.
- Headline: 20 pairs × 4 arms × 3 reps, plus 20 A runs, is 260 runs, roughly
  $40-260.

Pass-rate differences will not be resolvable at this n. Cost and oracle-gap
closure are the primary metrics. Pre-register the analysis
(`PREREG-tier2.json`) after the pilot and before the headline.

**What a result licenses:**

- Positive recall vs none, with no harm on control pairs: the first memory claim
  memor can make. For example, *"on tasks that depend on an earlier session,
  memor recovered X% of the oracle's saving (CI …)"*.
- `briefing` beats `recall`: ship a session-start briefing, and move per-prompt
  recall toward deltas only.
- Null with good capture and retrieval: the injection format or placement is
  the problem, and that is the next design.
- Null with poor capture: the distiller is the problem. Look at decision
  extraction before anything else, and only then consider an optional
  `memor_remember` MCP write tool.

## Workstream F — temporal and adversarial suites (week 3-5, $0)

Memanto's strongest self-reported results are on changing facts: 97.2% on its
"temporal showdown" and 85.6% on "shifting persona". memor has 15 supersession
micro-fixtures, and a ship bar (`docs/eval/README.md`) that has never been run
on a real corpus because it needs a judge. Build the judge-free version.

1. **Changing-facts suite.** Generate synthetic multi-session histories in
   which a fact changes N times, such as a port number, a chosen library, or a
   reversed decision. Ingest them through the production pipeline. Score:
   - latest version in top-k;
   - stale version ranked above the latest;
   - both versions injected, which is a contradiction handed to the model.

   Run with `MEMOR_SUPERSESSION` and `MEMOR_TYPE_HALFLIFE` off and on. This
   gives the M1b flag flip the evidence its ship bar has been waiting for.
2. **Adversarial suite.** Measure three rates:
   - stale exposure;
   - injected or poisoned records, such as a prompt-injection string inside a
     tool output that gets distilled;
   - **cross-project leakage**, which memor's project scoping should make
     near-zero. That is a claim worth proving with a number.
3. **Publish where memor loses.** If the flags lose on any suite, print that
   beside the wins, as Memanto does for its adversarial suite.

Ship bar: both suites run in CI, deterministically, with no API key. The flags
flip only if the changing-facts suite clears the existing M1b bar and the
adversarial suite does not regress.

## Workstream G — field evidence that others can add to (ongoing)

The holdout gives evidence from one machine. Make the same evidence possible
from many machines without breaking "no telemetry".

- **`memor evidence export`** writes one JSON of aggregate figures only: arm
  sizes, cost deltas, MDE, memory-tax lines, agent mix, and the memor version.
  It contains no text, paths or project names. The user reads it and chooses to
  share it, for example by attaching it to a GitHub discussion.
- `memor doctor` shows whether a holdout is running and how far it is from a
  resolvable result ("≈N more episodes per arm to resolve 20%"). This turns a
  number the README already computes into a prompt to act.

Nothing is sent anywhere. Pooling happens only from files people chose to post.

## Workstream H — how results are published

Every link of the chain, and the cost ledger, ends in the same place: one
**Evidence** section at the top of the README, replacing the scattered figures.

| Claim | Status | Result | n | Reproduce | Evidence file | Date / commit |
|---|---|---|---|---|---|---|
| Remembering costs 0 LLM tokens | measured | … | … | `memor memory-tax` | … | … |
| Recall surfaces the right session | measured | 95.0% / 86.7% | 120 | `memor eval-longmemeval` | … | … |
| Answers at a fraction of full-context cost | (C) | … | 150 | `… --answer` | … | … |
| Compression: same work, less money | (D) | … | 63 pairs | `python -m memor.eval.agent_outcome` | … | … |
| Memory: earlier work makes later work cheaper | (E) | … | … | … | … | … |
| Changing facts resolve to the latest | (F) | … | … | `pytest …` | … | … |
| Holdout on real traffic | (G) | … | … | `memor recall-worth` | … | … |

Rules, all of them already this project's habits, made explicit:

- Statuses are `measured`, `measured null`, `not yet tested` or `retracted`.
- Nulls and losses stay in the table.
- Dollars, not tokens, in any headline. Cached and uncached prices are both shown
  where they differ.
- No claim without a pre-registration file and a committed evidence JSON.
- Comparisons with other products are labelled "directional" unless both sides
  were run by a third party.

---

## Sequencing and budget

| Week | Work | API spend |
|---|---|---|
| 1 | A (open loops, doc drift, `MEMOR_HOME`), start B | $0 |
| 2 | B ships; C harness built and run on Haiku | ~$10 |
| 3 | C Sonnet confirmation and chart; D task filter + `text` fix; F suites start | ~$40 |
| 4 | D pilot (5 tasks), then headline if variance allows | ~$60-200 |
| 4-5 | E harness: A/B generation, pair mining, capture/retrieval checks; F ships | $0 |
| 5-6 | E pilot (6 pairs) | ~$10-55 |
| 6-7 | E headline (20 pairs), H evidence table | ~$40-260 |
| ongoing | G holdout and export | $0 |

Total: about **$160-570**, most of it the two agent-outcome headlines, and each
headline is gated on its pilot. C alone, about $50, produces the first new
public chart.

## Decisions this plan does not make

- Whether to add an explicit `memor_remember` write path. It depends on E's
  capture diagnosis.
- Whether to replace per-prompt recall with a session-start briefing. It depends
  on E's `briefing` arm and B's lifetime-price figure.
- Whether to flip `MEMOR_SUPERSESSION` / `MEMOR_TYPE_HALFLIFE`. It depends on F.
- Any public comparison with Memanto beyond "directional". It depends on whether
  C's optional head-to-head can run locally and fairly.
