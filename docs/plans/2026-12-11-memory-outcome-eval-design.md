# Design: does recalling an earlier session help the agent?

Status: **pilot run 2026-12-11 (`../evals/2026-12-11-memory-pilot-results.md`); full run 2026-12-12, no effect (`../evals/2026-12-12-memory-full-results.md`).** Written 2026-12-11, and committed before any
pilot result existed, so that the bar below cannot be fitted to the data.
Harness: `memor/eval/memory_outcome.py`. Pairs: `memor/eval/pairs/`.

## The question

memor's promise is that work done in one session is available in the next.
Nothing in this repository has tested whether that makes an agent better or
cheaper at the next task. The matched comparison on real use reads *against*
recall (matched ATT −15.6% to −17.7%, recalled episodes using more tool calls,
`docs/eval/2026-09-1{7,8}-*.json`), but it is observational: recall fires on
prompts it matches, and those may simply be different work. This eval is the
controlled counterpart.

## Construction

The unit is a pair of real fixes from this repository's history, where the
earlier one teaches something the later one needs
(`2026-09-06-task-outcome-benchmark-design.md` explains why SWE-bench cannot
be used: it has no prior session to remember).

1. **Session A** fixes the earlier bug, headless, with no memor.
2. Its transcript goes through production `ingest_file` and the default
   extractive distiller into a store of its own.
3. **Session B**, a fresh agent, fixes the later bug in one of three arms:
   `bare` (no memor), `memory` (recall from A's store), `placebo` (recall from
   a different pair's A store, same repository, unrelated subsystem).
4. The fix's own tests grade B, restored from git first.

Every checkout is a snapshot of the fix's parent plus the fix's new tests, in a
fresh one-commit repository. The compression harness's worktrees expose the fix
commit's message through `git log` and every later commit through
`git log --all`; this repository's commit messages explain their fixes in full,
so that leak would give both arms the answer and leave memory nothing to add.

Arms are verified, not assumed: a memory or placebo run that injected nothing,
or a bare run where recall ran, is reported and excluded. Each run records
whether the pair's lesson markers reached the model (`lesson_in_context`), so a
null result can be attributed to retrieval or to use.

### Pairs

| pair | shape | A teaches | B needs it to |
|---|---|---|---|
| similarity-floor | recurrence | `5558300`: a good match scores ~0.05, so a 0.0 floor drops real hits | `0e102a2`: find the hook's hard-coded `"0.0"` fallback |
| proxy-skip | recurrence | `d4ceb74`: a hook that defers to a non-serving proxy leaves no memory | `e36dc70`: make the skip depend on evidence, not config |
| agent-detect | recurrence | `17de9c9`: a field every Claude payload sends was read as Codex | `d4354aa`: Cursor's `model` field is read as Codex |
| project-naming | same area | `87cdd25`: worktrees split one repo into many projects | `9f2a168`: path inference assumed `/Users` and `/home` |

## The bar

**Pilot (4 pairs × 3 arms × 2 reps).** Not a verdict. It must show:

- zero arm problems, or every one explained;
- `lesson_in_context` reported for every memory run. If the lesson reaches the
  model in fewer than half of them, the next work is retrieval, and a full run
  would only measure a retrieval miss.

**Full run (≥ 8 pairs × 3 reps, ≥ 24 data runs per arm).** Decided per arm
against `bare`, then `memory` against `placebo`:

- **Helps.** `memory` resolves at least 3 more pair-reps than `bare`, *or*
  resolves the same number with a mean paired cost delta of −15% or better and
  a 95% CI that excludes zero. **And** `memory` beats `placebo` by the same
  rule. Without the second condition the finding is "extra context helps",
  which is not memor's claim.
- **Harms.** `memory` resolves fewer pair-reps than `bare`, or its paired cost
  delta has a 95% CI entirely above zero.
- **No effect.** Anything else. Reported as such, with the effect size the run
  could have detected.

−15% is not arbitrary: in the compression pilot the same task re-run in the
same arm varied by up to 21% in cost, so a smaller effect is invisible at this
sample size and claiming one would be claiming noise.

## Full run: registered 2026-12-12, before any of its session-B runs

The pilot's four pairs were the development set for the recall fixes that
followed it (`a10f6e1`): every change was replayed against their stores until
it served their lessons. They cannot also test those fixes, so the full run
uses nine new pairs and none of the pilot's.

| pair | shape | A teaches | B |
|---|---|---|---|
| log-answer | recurrence | `b6a7ac8`: the log crusher dropped a manifest and a run summary | `fadad5e`: tracebacks, WARN and 5xx lines lost; repeats kept |
| fetched-hook | recurrence | `4a348a0`: fetched documents released from the source guard by provenance | `149a6ef`: the hook calls the guard directly and never sees the release |
| json-verbatim | same area | `5c9d346`: long JSON values truncated, non-ASCII inflated | `1a58b52`: a browser page cut to a stub and reported as a 98% saving |
| dashboard-cache | recurrence | `27bb4b5`: an open tab renders stale markup across an upgrade | `11b2859`: the API is right and the screen is wrong |
| idle-banner | recurrence | `95afca6`: report how long each compression path has been silent | `a0dd5a2`: the warning outlives the reinstall that fixed it |
| doc-walk | same area | `95f0b1b`: a nested repository is a boundary for document watching | `67eeb7e`: the scan still walks every nested repo before filtering |
| worth-population | same area | `05720a7`: cache overhead priced from passthrough traffic | `4505a8a`: hook rows counted as proxied; hook savings presented as billable |
| ledger-pipeline | same area | `38bdd2b`: the CCR marker uncounted, unchanged payloads still rewritten | `4806cdc`: a locked ledger write discards a finished compression |
| daemon-cpu | recurrence | `e201249`: a failing unit re-read every poll keeps the daemon busy | `47be3aa`: unchanged chunks re-embedded on every file change |

Chosen from the history by one rule: a later fix with tests whose earlier
fix, also with tests, is in the same code and carries something the later one
needs. Every fail-to-pass set was mined in the snapshot construction. A's
tests for `e201249` are narrowed to the two files about the retry loop and the
Kimi parse; its other two test files fail to collect at the parent for
reasons unrelated to the lesson.

**Prompts keep naming the test files.** Withholding them would make the tasks
harder, but four of the nine B tests assert names or wording the fix
introduces (`MAX_UNITS_PER_POLL`, an exact report sentence, a four-value
benchmark return). Without the tests every arm would fail on naming, not on
knowledge, and the run would measure guessing. These tasks are not harder
than the pilot's by size (B fixes average 67 changed source lines against
61), so every arm may again resolve everything. If so, the decision rests on
cost alone, which the bar already allows for.

**Lesson markers** are a diagnostic, not an outcome. They are fixed from
session A's stored memories after A runs and before any B run, and recorded in
the pair files at that commit.

**The decision is code.** `verdict()` in the harness applies the bar above
over matched cells (a pair-rep counts only where both arms produced data).
Memory against placebo uses the direct paired delta, memory cost over placebo
cost, not the difference of the two deltas against bare. Applied to the pilot
it returns the published figures and "no effect".

**Fixed for the run:** recall as of `a10f6e1`, unchanged until the run ends;
`claude-sonnet-5-5`; 3 reps of 3 arms of 9 pairs, 81 B runs, arm order
shuffled within each cell (seed 0); at most 40 turns and $1.50 per run; one
agent at a time. A campaign cap stops the run early if reached. The cells run
rep by rep, so a stop loses the end of the last rep, not a pair.

## What this does not show

- **The pairs come from this repository.** It is one codebase, written by the
  people building memor, with unusually explanatory code comments that already
  carry some of each lesson. That biases against memory, not for it.
- **Session A is generated, not lived.** A real session wanders, gets
  corrected, and records decisions an agent fixing a known bug never makes.
  `--a-transcript PAIR=PATH` substitutes a real transcript where one exists.
- **One prompt, one injection.** `claude -p` sends a single user prompt, so
  recall fires once at the start. Interactive sessions recall on every turn.
- **Extractive distillation only.** That is the default for a user without an
  LLM key. LLM distillation would write different memories.
- **Claude Code only.** The cross-tool variant (A in Codex or Cursor, B in
  Claude) is the claim memor is built on and is the next construction to add.

## Running it

```bash
python -m memor.eval.memory_outcome run --reps 2 --budget-usd 12
python -m memor.eval.memory_outcome mine <commit> <test files...>   # a new pair
```

Every run is a full agent session at real cost, capped per run by
`--max-budget-usd` (default $1.50) and for the campaign by `--budget-usd`. Run
on demand, never in CI.
