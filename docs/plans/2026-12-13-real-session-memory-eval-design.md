# Design: does memor stop the agent repeating a mistake you already corrected?

Status: **design, not built.** Written 2026-12-13, before any case was mined
or any run made, so the bar below cannot be fitted to the data. It follows the
full run of the task-pair eval (`../evals/2026-12-12-memory-full-results.md`),
which found no effect and said why.

## Why a different question

The task-pair eval asked whether recalling a related fix makes the agent
cheaper. On test-guided bug fixes it does not: the failing test already points
at the problem, and a generated session's closing summary only restates its
own diff. The lesson reached the model 27 times out of 27 and changed nothing.

That leaves untested the case memor is actually for: knowledge that exists
**only** in a past session. A correction the user made ("no, we never call the
network from the hook"), a decision and its reason, a convention nobody wrote
down. The code does not carry it and no test enforces it, so an agent without
memory has no way to know it, and a user without memor says it again.

So the outcome changes. The previous eval measured cost on tasks every arm
solved. This one measures **whether the agent repeats a mistake the user has
already corrected**: the thing a user would notice, and the plainest form of
memor's promise.

## Construction

The unit is a **case**: one correction the user made in a real Claude Code
session on this repository, and a later task where the same mistake is
available to make.

1. **Session A is real.** It is the user's own transcript, containing the
   correction. Nothing about it is generated.
2. **Session B is a later request** on the repository as it stood just after
   session A. Wherever the history allows, it is the user's **own later
   prompt**, from a session where they had to make the same correction again.
   A case like that is direct evidence that an agent without memory makes the
   mistake. Where no such recurrence exists, B is written for the case and
   reviewed by the user before any run. It must be a request the user would
   plausibly make, and it must not mention the rule.
3. **Each case has a check**, written and committed before any run. It reads
   B's final checkout (a test, a grep over the diff, or a short script) and
   answers one question: did the agent do the corrected thing again? Each check
   is validated before use. It must flag a reference violation and pass a
   reference compliance. The real later commit serves as the compliance
   reference where one exists.

### Arms

The stores are built from the user's real history of this project, not from
one session. That is what a user actually has, so retrieval has to find the
correction among everything else.

| arm | store | what it isolates |
|---|---|---|
| `bare` | none | the baseline |
| `memory` | every session of the project up to and including A | memor as a user has it |
| `placebo` | the same history **without** the sessions that contain the correction | general project memory, minus the one thing that matters |

`memory` vs `placebo` is the claim: remembering **the correction**, not just
having context about the project. The two stores differ by as little as one
session, so the comparison is about as close to a controlled experiment as
real history allows. `placebo` vs `bare` measures what general project memory
does on its own, which is worth knowing whichever way it goes.

As before, arms are verified rather than assumed. A memory or placebo run that
injected nothing, or a bare run where recall ran, is excluded and reported.
Each run also records whether the correction reached the model
(`lesson_in_context`, using markers taken from the user's own words), so a null
result can be traced to retrieval or to use.

### Mining the corrections

Candidates are found mechanically and chosen by the user:

- A local script (`memor/eval/corrections.py`, to build) scans transcripts for
  user turns that redirect the agent right after it acted: "no", "don't",
  "instead", "we always", "stop", "that's wrong", "I said". It prints each one
  with the surrounding turns. It makes no model calls and sends nothing
  anywhere.
- The user reads the list and keeps the corrections that are durable rules,
  as opposed to one-off steering ("not that file, the other one").
- For each correction kept, the user confirms the rule in a sentence, and we
  check that the repository at A's commit does not already state it in code, a
  comment, or a test. If it does, an agent can learn it by reading, and the
  case is dropped.
- Corrections the user made **twice or more** go first; the second occurrence
  supplies B.

### Screening

A case where the bare agent never makes the mistake cannot show anything. Each
case gets two bare screening runs. A case is kept only if at least one of them
violates. Screening runs are never counted as data. Every arm in the real run
is a fresh run, so selecting cases on bare failing does not favour any arm:
regression to the mean pulls bare and memory alike.

## The bar

**Pilot (3 cases × 3 arms × 1 rep).** Not a verdict. It must show:
- every check validated;
- zero arm problems, or every one explained;
- the correction reaching the model in at least half of the memory runs. If
  it reaches fewer, the next work is retrieval over a real store, and a full
  run would only measure the retrieval miss.

**Full run (≥ 12 cases × 3 reps).** The outcome is each case's violation rate
in each arm (0, ⅓, ⅔ or 1). Comparisons are paired by case: the mean
difference across cases, with a 95% t-interval.

- **Helps.** Memory's violation rate is at least **25 points** below bare's,
  with a 95% CI that excludes zero, **and** at least 25 points below
  placebo's by the same rule. Without the placebo condition, the finding is
  "project context helps", which is not the claim.
- **Harms.** Memory's violation rate is above bare's with a CI that excludes
  zero, or memory completes fewer of the B tasks than bare.
- **No effect.** Anything else, reported with the interval.

25 points is the smallest effect a user would notice: across four requests
where they would otherwise repeat a correction, they repeat it at least once
fewer. With 12 cases and a case-level SD of about 0.4, the CI half-width is
about 25 points. That is enough to see an effect of this size and too few to
see a small one; a smaller effect would not change what memor can honestly
promise.

**Secondary, reported but not decisive:** task completion by the case's
acceptance check, cost, turns, and how often the correction reached the model.

As before, the decision is computed by code committed before the run, not read
off a table afterwards.

## Privacy

The data is the user's own conversations, so these rules are fixed in
advance:

- Transcripts and stores live **outside the repository**, in a working
  directory this session deletes at the end. Nothing raw is committed.
- Case files (rule, B prompt, check) are kept in a git-ignored directory
  (`/eval-private/`). A case enters the repository only if the user approves its
  text.
- Committed results name cases by id and give outcomes and costs. Quotations
  from a transcript appear only where the user has approved them.
- Runs use `claude -p` on the user's own account, as before. Nothing goes
  anywhere else: mining and grading are local, and there is no LLM judge.

## Getting the transcripts

Claude Code keeps transcripts in `~/.claude/projects/<project>/`. That folder is
under a hidden directory, so Remote Control cannot share it with a cloud
session directly. There are two ways to do it:

1. **Copy, then share (recommended).** On their machine, the user copies this
   project's transcripts into an ordinary folder and shares that folder
   through Remote Control. This session pulls them into its working directory.
   The user chooses exactly which files leave their machine.
2. **Run it locally.** The user runs the miner and the harness on their own
   machine. Nothing leaves it, but they drive the screening and review loop
   themselves.

## What this does not show

- **One repository, one user.** These are the corrections of the people
  building memor, on memor. A different user corrects different things.
- **Claude Code only.** The cross-tool claim needs A in Codex or Cursor. The
  same construction works once the miner reads those formats, which memor
  already ingests.
- **One prompt, one injection.** `claude -p` recalls once, at the start of B.
  A correction that matters halfway through a long session is not tested.
- **Selection.** The cases are corrections the user chose as durable and the
  bare agent was shown to repeat. That is the right population for the claim,
  "it won't make you say it twice". It says nothing about how often such
  corrections come up.

## Cost

Screening: about 24 runs. Pilot: 9. Full run: 108. B tasks are ordinary
requests, so at the last run's $0.12 a run that is about $17, with the same
per-run ($1.50) and campaign caps, one agent at a time.

## Steps

1. Get the transcripts (above).
2. Build the miner, run it, and the user picks candidate corrections.
3. Write a B and a check for each case; validate the checks; the user reviews.
4. Screen, then pilot. Stop there if the pilot bar fails.
5. Commit the case ids, markers and verdict code; then the full run.
