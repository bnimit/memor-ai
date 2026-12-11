# Pilot: does recalling an earlier session help the agent?

Run 2026-12-11. Four pairs, three arms, two repetitions: 24 graded session-B
runs plus four session-A runs. Raw records are in
`2026-12-11-memory-pilot.jsonl` (the first campaign followed by the rerun of
its broken cells); the roll-up is `2026-12-11-memory-pilot.summary.json`. The
design, and the bar it was held to, were committed before any result
existed: `../plans/2026-12-11-memory-outcome-eval-design.md`.

Total spend $3.12: $2.61 for the campaign, $0.51 to rerun the eight cells a
harness bug broke.

## The harness broke, and said so

The first campaign excluded 8 of 24 B runs as broken arms: the memory and
placebo runs of two pairs injected nothing. The hook had fired every time and
production recall answered "no relevant memories". The store copies those runs
used were empty.

memor's store runs SQLite in WAL mode, so rows just written sit in the `-wal`
file until a checkpoint. The harness copied the database file alone, and
whether a seeded store reached its runs depended on when the seeding connection
happened to be garbage-collected: two did, two did not. The placebo arms of the
same two pairs drew on each other's stores, which is why the failure ran
exactly along those two pairs.

Seeding now checkpoints and closes, runs copy through SQLite's backup API, and
a run whose store copy holds nothing stops before the agent starts. The
regression test reproduces the original failure first. The broken cells were
rerun with the cached session-A stores; the merged results below have zero arm
problems.

The arm check is the reason this was a bug report and not a finding. Without
it, eight empty-handed runs would have been averaged into "memory" and read as
recall not helping.

## Results

Every run resolved its task, in every arm: 24 of 24. As with the compression
pilot, this task family cannot discriminate on outcome. A B run costs about
$0.09 over seven turns; these are targeted fixes an agent finds quickly with or
without help.

Cost, paired within pair and rep, against `bare`:

| arm | mean | 95% CI | n |
|---|---|---|---|
| memory | −4.2% | −29.2% to +20.8% | 8 |
| placebo | +8.8% | −5.5% to +23.1% | 8 |
| memory − placebo | −13.0 pts | −34.3 to +8.3 | 8 |

No effect is resolved, which is what eight pairs can be expected to show
against run-to-run variance of ±20%. **This is not a verdict, and it is not
evidence that memory works.** By the pilot bar, the harness passes: zero arm
problems after the fix, and the lesson reached the model in 6 of 8 memory runs
(the bar was half).

The per-pair pattern is the more useful read:

| pair | memory | placebo | lesson reached |
|---|---|---|---|
| agent-detect | −34.4%, −35.8% | −6.4%, +2.9% | 2/2 |
| project-naming | +2.7%, −25.1% | +31.2%, +12.2% | 2/2 |
| similarity-floor | −17.4%, 0.0% | −15.0%, +3.2% | 0/2 |
| proxy-skip | +31.7%, +44.6% | +34.7%, +7.4% | 2/2 |

- **agent-detect** is the pair where A's fix maps most directly onto B's
  (same function, the same class of misread field). Both memory runs took four
  turns against eight bare, and the placebo did not move.
- **proxy-skip** went the other way. The memory runs were not misled: they
  took the same approach as bare. They spent extra turns reading the proxy's
  recall-logging code "so the check can be exact". A's session had been about
  the proxy's own injection path, and recall pulled B's attention into code the
  fix did not need. With the placebo also once at +35%, this may be noise; it
  is the pattern to watch.

## What recall actually served

Reading the injected context, not just whether it fired, turned up three
product defects. Each is in production recall or distillation, not the
harness, and each degrades every recall a user gets:

1. **Truncation cut the lesson off.** Each recalled item is truncated at 600
   characters. Session A's summary for similarity-floor led with unrelated test
   failures, and the cut fell at "a genuine match scores around 0...." The
   model never saw "0.05". This is why that pair shows 0/2: retrieval found the
   right memory and formatting threw the answer away.
2. **Every item was injected twice.** The extractive distiller stores a chunk
   as a memory with identical text, and recall serves both the memory and the
   chunk it came from. In every injection, items 1 and 3 were the same text, as
   were 2 and 4: half the recall budget, duplicated.
3. **The top-ranked memory was the question, not the answer.** The distiller
   kept session A's opening prompt as a memory, and it ranked first in every
   pair, because a bug report resembles the next bug report more than its
   resolution does. This is the "question ranked above the answer" pattern the
   memory lane was meant to fix, reappearing through distillation.

These matter more than the cost numbers. A recall that spends its budget on a
duplicate of the question, and truncates the answer, is being tested at a
handicap that has nothing to do with whether remembering helps.

## What follows

1. **Fix the three recall defects first.** Each is cheap to verify offline by
   replaying these four stores: dedup a memory against its source chunk,
   truncate around the part that matches rather than the first 600 characters
   (or keep a summary's "Cause:" section), and do not distill a session's own
   opening prompt into a memory.
2. **Then harder pairs.** The full run needs at least eight pairs where bare B
   costs several times what it does here: multi-file fixes, misleading
   symptoms, a test suite that does not point at the file. The miner and
   harness are ready for them; the pairs are the work.
3. **Cross-tool, once single-tool shows anything.** Session A in Codex or
   Cursor, B in Claude Code.

Do not run the full campaign on these four pairs. At 100% resolution and ±20%
path variance it would spend money to measure the noise floor more precisely.

## Follow-up, same day: the three defects fixed

All three are fixed in production recall and distillation (see the CHANGELOG
entry "Recall that serves the finding, once and whole"). Replaying the four
pilot stores with the new code:

| | before | after |
|---|---|---|
| duplicate items per recall | 2 of 4 | 0 |
| pairs where the lesson reached the model | 3 of 4 | 4 of 4 |
| tokens injected | 482-518 | 323-476 |

Session A's prompt still ranks first in three of four pairs, now as a
transcript chunk rather than a memory. Changing that means retuning ranking
weights for every store, which needs a retrieval measurement, not four
replays. These four stores were the development set for the fixes, so they
cannot also be the evidence that the fixes generalise; new pairs will be.

The replays also showed the eval's own prompts were unrealistic: each ended
with grading boilerplate ("the test files are restored from git before
grading…"), 40% of the recall query, which made lines about test runs look
relevant to it. Pair prompts now end the way a person would write the request.
Pilot results above were produced with the old prompts.
