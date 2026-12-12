# Full run: does recalling an earlier session help the agent?

Run 2026-12-12. Nine pairs, three arms, three repetitions: 81 graded session-B
runs plus nine session-A runs. Raw records are in `2026-12-12-memory-full.jsonl`;
the roll-up, with the verdict, is `2026-12-12-memory-full.summary.json`. The
pairs, the markers and the bar were committed before any session-B run
(`../plans/2026-12-11-memory-outcome-eval-design.md`, "Full run"; commits
`0306bda`..`e68bffe`).

Spend: $1.08 for session A, $9.59 for session B, $10.67 in total.

## Verdict: no effect

The rule in the harness (`verdict()`), applied over all 81 runs:

| comparison | matched cells | resolved | mean paired cost delta | 95% CI | call |
|---|---|---|---|---|---|
| memory vs bare | 27 | 27 vs 27 | +0.2% | −7.8% to +8.2% | no effect |
| memory vs placebo | 27 | 27 vs 27 | −2.0% | −10.2% to +6.3% | no effect |
| placebo vs bare | 27 | 27 vs 27 | +3.7% | −2.8% to +10.2% | no effect |

Every run resolved its task in every arm, as in the pilot, so the decision
rested on cost. Memory did not make the agent cheaper. The interval is narrow
enough to say more than "nothing detected": on this kind of task, an average
saving larger than about 8% is ruled out, and the bar's −15% is well outside
it.

The arms did what they were meant to:

- **Zero arm problems, zero excluded runs.** Every memory and placebo run
  injected context, and no bare run did.
- **The lesson reached the model in 27 of 27 memory runs**, and in none of the
  placebo runs. A null here is not a retrieval miss: the right memory was in
  front of the agent every time.
- Memory and placebo injected the same amount: about 2,000 characters each on
  average. Whatever placebo costs, it is not a difference in volume.

| arm | runs | resolved | mean cost | mean turns |
|---|---|---|---|---|
| bare | 27 | 27 | $0.120 | 8.1 |
| memory | 27 | 27 | $0.115 | 7.6 |
| placebo | 27 | 27 | $0.121 | 7.6 |

## Per pair

Paired cost delta against `bare`, reps 1 to 3. Three reps per pair cannot
carry a per-pair claim; this is where to look, not what was found.

| pair | memory | placebo | turns bare / memory |
|---|---|---|---|
| doc-walk | −20%, −11%, −3% | −5%, −1%, +11% | 5,4,4 / 3,3,3 |
| worth-population | −22%, +8%, −18% | −8%, +29%, −24% | 7,7,10 / 5,8,6 |
| json-verbatim | +9%, +9%, −7% | +5%, −6%, +13% | 7,6,8 / 7,6,5 |
| fetched-hook | +9%, +5%, 0% | −2%, +20%, 0% | 6,5,6 / 5,5,7 |
| daemon-cpu | +3%, +21%, −15% | +1%, −6%, +10% | 10,9,9 / 9,10,8 |
| ledger-pipeline | +22%, −20%, −16% | 0%, +23%, +42% | 11,9,8 / 12,6,5 |
| log-answer | +19%, −44%, 0% | +32%, −20%, −15% | 13,20,15 / 14,8,20 |
| idle-banner | +27%, −5%, +13% | −7%, +7%, −6% | 8,11,8 / 12,11,9 |
| dashboard-cache | +57%, +10%, −23% | +12%, +16%, −22% | 4,4,6 / 9,4,4 |

- **doc-walk is the one consistent direction**: memory was cheaper in all three
  reps and took three turns each time. It is also the pair where session A's
  own fix already contained B's: A's agent replaced `rglob` with a pruned
  `os.walk`, which is the whole of B. Memory helps most when it hands over the
  answer, which is the least interesting way to help.
- **The costly memory runs were not misled.** The two largest memory
  overruns, dashboard-cache rep 1 (+57%, 9 turns against 4) and idle-banner
  rep 1 (+27%), went the same way as bare. In the first, a `sed` edit failed
  and the agent redid it with the Edit tool; in the second, it read proxy and
  CLI code to find where a reinstall leaves evidence. Neither transcript
  shows the agent acting on the recalled summary. That is run-to-run noise,
  and it is as large as any effect memory had.
- **log-answer dominates the variance.** It is the one large task ($0.35 a run
  against $0.09 for the rest, up to 20 turns). Excluding it moves memory vs
  bare to +1.3% (−6.7% to +9.3%). The call does not depend on it.

## Why recall does not move the needle here

What memory had to offer is small and specific. memor ingests a Claude Code
transcript as the user's request and the agent's closing summary: two chunks
and one or two distilled memories per session A. Tool calls and the reasoning
between them are not stored. So each memory run got A's request and A's own
account of its fix.

Session B did not need it. Each B prompt names the failing tests; the agent
runs them, the assertion says what is wrong, and the code comments in this
repository often explain the rest. The median B run is seven turns. There
is little a paragraph of prior context can shorten in that.

This is the honest limit of the result. **It shows that on test-guided bug
fixes, where the failing test already points at the problem, recalled memory
of a related fix does not make the agent faster or cheaper.** It does not show
what memory is worth when there is no failing test to read: an
underspecified request, a decision made weeks ago and never written in the
code, a convention the user corrected once. Those are what memor is for, and
this construction cannot produce them, because every task here is graded by a
test that the agent can run.

## What happened during the run

The container restarted at cell 72 of 81 and killed the campaign, probably because the session
looked idle once the watcher stopped at its two-hour limit. The 71 recorded
runs were kept. The ten missing rep-3 cells (json-verbatim placebo, and every
arm of ledger-pipeline, log-answer and worth-population) were run afterwards
with `--first-rep 3` against the same cached A stores, the same model and
unchanged code under test. Arm order within those cells was reshuffled, which
the design already treats as not a confound. With 71 runs the call was the
same: no effect, memory vs bare +1.7% (−7.1% to +10.5%).

## What next

The question this leaves is not "does retrieval work" (it served the lesson 27
times out of 27) but "what is a memory worth when the task does not already
contain its own answer". Constructions that could test that:

- **Withhold the test.** Grade with the hidden test, but only on pairs whose B
  test asserts behaviour, not names or wording the fix invents. Four of these
  nine could not qualify; that leaves too few here, so it needs new pairs.
- **Real session A.** `--a-transcript` with a lived session that recorded a
  decision or a correction, rather than a generated fix whose summary
  restates its own diff.
- **Interactive B.** Recall fires once in `claude -p`. In a real session it
  fires on every prompt, including the ones where the user asks "why did we
  do it this way?", which is where a remembered decision has nowhere else to
  come from.

Until one of those shows an effect, nothing in this repository supports the
claim that recall makes the agent better or cheaper, and the documentation
should not make it.
