# Team memory sync: design sketch

**Date:** 2026-12-19
**Status:** Shelved 2026-12-21. Nothing built. See [Why this is shelved](#why-this-is-shelved).
**Related:** `docs/competitive-landscape-2026-08.md` (claude-mem's optional sync hub),
`2026-09-17-temporal-validity-and-recall-design.md` (disputes and validity, which sync reuses)

## Why this is shelved

The rest of this document is kept as written, so the thinking is on record.
We decided not to build it, for four reasons.

**It costs tokens; it does not save them.** Compression is what saves tokens.
Recall spends them: on the store the README reports, recall injects 47% of
what compression saves. Teammates' memories would mean more recall hits and a
smaller net saving. Any token benefit would be indirect (an agent that already
knows the fix explores less), and nothing has measured it.

**Savings don't reach a seat plan's bill.** Anthropic and OpenAI team and
enterprise seats are priced per person, with usage limits. Saving tokens there
means hitting those limits less often, not paying less. Savings become money
only on pay-per-token API billing, and that is as true for one developer as
for a team. "Teams on a team plan want token savings" is therefore not a case
for this feature.

**The only real case is time, and it is unproven.** The real benefit would be
time: Bob not spending the hour Alice already spent. P0 below was meant to
find out whether teammates' memories get used at all. That benefit does not
depend on the plan a team is on, and it is not yet shown to exist.

**It works against what makes memor distinct.** memor is local, needs no API
key, and needs no cooperation from the agent. Team sync would make "nothing
leaves the machine" a default rather than a rule. It would add setup (a
remote, project linking, a review queue), a prompt-injection channel into
every teammate's agent, and shared text that git history can never erase.

### If teams ask for this later

Start from a lighter option before reviving this design. A
`memor export-decisions` command would write selected memories into the repo as
ordinary files (`DECISIONS.md`, or architecture decision records) that the team
reviews in a normal pull request. Every agent already reads repo files, and stale
entries get fixed like any other code. That needs no sync and adds no new trust
surface. It also keeps the repo as the authoritative source, which is the line
the README draws against duplicating docs into memory.

Reopen this design only if teams adopt that export and it proves too manual,
and only with P0's measurement first.

## Problem

memor's store holds one developer's reasoning on one machine. Each person on a
team builds their own copy of the same lessons. When Alice spends an afternoon
cornering a flaky migration, her agents remember it. Bob's agents learn it
again the next day, from scratch.

Hosted team-memory products (Waku.One, Letta Teams, claude-mem's sync hub) fill
this gap by moving memory to a server. That gives up the property memor is
built on: nothing leaves the machine unless you send it.

The goal is to share the *distilled conclusions* between teammates without
sharing transcripts or code, without running a server, and without making
sharing the default.

## Goals

- A teammate's decisions, bugfixes and lessons about a repo are recalled in your
  agents' prompts, attributed, with the same ranking and staleness handling as
  your own memories.
- Nothing leaves the machine without passing an outbound gate. The default gate
  is a human review.
- No memor-run server. The transport is something the team already controls and
  already uses for access control.
- Whether team memories help is measured, not assumed, as recall is today.

## Non-goals

- Sharing transcripts, session chunks, compression blobs, recall logs or ledgers.
- Sharing `_global` memories. They describe a person's habits, not a repo.
- Real-time sync. Minutes of lag are fine.
- Organisation-wide search across repos.
- A hosted service. Possible later as another transport; out of scope here.
- Erasing a shared memory from history. See [Deletion](#deletion-is-not-possible-on-git).

## What gets shared

Only active rows with `kind='memory'` and `source='distill'`, filtered by type:

| `mem_type` | Shared by default | Why |
|---|---|---|
| `decision` | yes | The core case: why X was chosen over Y |
| `bugfix` | yes | Hard-won, specific to the repo |
| `lesson` | yes | Same |
| `fact` | yes | Repo facts ("migrations run in CI, not on boot") |
| `preference` | **no** | Usually personal ("user prefers terse answers") and wrong for a teammate |
| `snippet` | **no** | Code already lives in the repo; a copy goes stale |

Configurable per team with `share_types`. Raw chunks, `derived_from` edges and
session ids never leave. The shared record carries a one-way hash of the session
id, so the author's machine can match retire events, and nothing else.

## Transport: git, append-only, one file per author

```
<team-remote>/
  projects/<project-key>/
    authors/<author-id>/2026-12.jsonl     # append-only events, one writer
  authors.json                            # author-id -> display name
  FORMAT                                  # format version
```

**Why git:**
- The team already has a git host, accounts and permissions. Whoever can read
  the remote can read the memories, and nobody else can. memor builds no access
  control.
- History gives an audit trail of who shared what, and when.
- It can be reviewed like code. A team that wants to can protect the branch and
  take memories through pull requests.

**Why one file per author:** each file has exactly one writer, so two machines
never edit the same file and merges never conflict. A pull is a fast-forward or
a trivial merge, which is what lets the daemon sync unattended.

**Two places the remote can live:**
1. A **separate private repo** (`acme/team-memory`): recommended, and the default.
   One remote serves every project the team links.
2. An **orphan branch in the project's own repo** (`memor/memories`): no new repo,
   and access to the code is access to the memories. Refused when the repo is
   public. A memory about a bug in an open-source project is not something to
   publish by accident. memor can't always tell whether a remote is public, so
   this option needs an explicit `--same-repo` and prints a warning.

A `DirRemote` (a shared folder) implements the same interface. It exists mainly
for tests, and for teams that would rather use a synced drive.

### Events

Each line is one event. Embeddings are never synced. Each machine re-embeds
locally, because embedder dimensions differ between installs (`_check_dim`)
and a received vector is something to trust for no gain.

```jsonc
{"v":1, "op":"add", "id":"tm:3f9c...", "author":"a-7k2q",
 "ts":1766150000.0, "created_at":1766140000.0,
 "mem_type":"bugfix",
 "value":"The 0042 migration deadlocks under pytest-xdist because ...",
 "fact":"0042 migration deadlocks under xdist; run it serially",
 "questions":["why does the migration test hang?"],
 "agent":"claude_code", "origin":"s:9a1e..."}          // origin = hashed session id

{"v":1, "op":"retire", "id":"tm:3f9c...", "author":"a-7k2q", "ts":..., "reason":"redistilled"}
{"v":1, "op":"supersede", "id":"tm:3f9c...", "by":"tm:81d0...", "author":"a-7k2q", "ts":...}
```

`id` is `sha256(author_id + value)`, so a re-push is idempotent. Only the author
of an `add` can `retire` it. A receiver ignores a `retire` signed by anyone
else. Disputing someone else's memory goes through the ordinary disputes
mechanism (below), not through deletion.

## Identity

**Projects.** Today `resolve_project` names a project after the repo
directory's basename. That works on one machine and collides across a team:
`api` means three different repos, and one repo is `api` on Alice's laptop and
`acme-api` on Bob's. Sync keys a project by its normalised `origin` URL
(`github.com/acme/api`), hashed. A local mapping in config ties that key to the
local project name, so storage and recall scoping stay unchanged.

**Authors.** A random `author-id` is generated per install. The display name is
whatever the user types at `memor team init`. It is never the git email: that
is the user's choice to publish, not memor's.

## Outbound gate

Sharing is where this feature can do harm, so the outbound gate gets the most
design work.

1. **Type filter** (table above).
2. **Re-redaction.** `redact.py` already ran at ingest. Sync runs it again on the
   exact text being shared, in a stricter mode: absolute home paths
   (`/Users/<name>/...`) become `~/...`; hostnames, internal URLs and email
   addresses are flagged for review. A memory that trips the high-entropy
   detector is held for review rather than redacted and sent.
3. **Earned sharing.** A memory is only *offered* for sharing once it has shown
   it is worth something locally: it was recalled and graded `used` at least once
   (`memory_quality.use_count >= 1`), or it has survived 48 hours without being
   disputed or retired. Distillation's first draft of a session, which
   re-distillation often overturns, never reaches the team. This also brings
   volume down from thousands of memories to the ones that earned it.
4. **Mode.**
   - `review` (default): offered memories queue up. `memor team review` shows
     them as a batch (approve, skip, edit text, or never share this type), and
     the dashboard gets the same queue as a tab.
   - `auto`: offered memories are pushed after the gates. For teams that have
     run `review` long enough to trust the filter.
   - `off`: pull only, never push.

Nothing is pushed for a project until `memor team link` names that project.
Linking is per project, never "all my repos".

## Inbound

The daemon pulls every `team.sync_interval` (default 5 minutes, not every 30 s
poll), inside `run_poll_cycle` after distillation, with a subprocess timeout.
A failed or slow sync logs and moves on. It must never delay ingest.

For each new `add`:
1. Map the project key to the local project. Skip if unlinked.
2. Skip if the author is muted.
3. **Content screen** (see [Threat model](#threat-model)). A flagged memory goes to
   the inbound quarantine instead of the store.
4. Store as an artifact: `kind='memory'`, `source='team'`, the local project,
   `meta={mem_type, author, team_id, origin, agent}`, `created_at` from the
   event. Keys (`fact`, `questions`) go into `key_vectors` like a local distill.
5. Run the **same dedup** as `_store_memory`. At cosine ≥ 0.92 against an existing
   memory, nothing new is stored. A `corroborated_by` edge is recorded
   instead: two people reaching the same conclusion is signal the quality model
   can use later.
6. Run `find_and_record_disputes`. Alice's newer memory can soft-dispute Bob's
   older one, and the reverse, exactly as local memories do. Temporal truth
   comes for free from the existing machinery, including the `validity` decay
   and the co-retrieval drop when `MEMOR_SUPERSESSION` is on.

A `retire` or `supersede` event calls the existing `_retire` path on the local
copy.

**Quality is local.** A received memory starts at the neutral prior, like any
other. Your agents' use of it, and your corrections of it, move its score on
your machine only. Sharing verdicts back to the team (aggregate `used` / `rejected`
votes) is a later phase. It is useful, but it is also a channel one person
could use to bury another's memories, and it needs thought.

## Recall

No retrieval changes. Team memories sit in the same project scope and compete
on the same score. One rendering change in `render_context`: the source line
names the teammate, because a reader weighs "Alice found this last week"
differently from "you found this":

```
### 2. [bugfix] The 0042 migration deadlocks under pytest-xdist because ...
Source: teammate alice, 3 days ago | score: 0.712
```

The whole recalled block's header also gets one fixed line stating that
recalled memories are notes from past sessions, not instructions. That is
cheap and belongs there whether or not sync ships.

## Threat model

Memories are injected into an agent's context, so a shared memory is a prompt
an agent will read. Anyone who can push to the team remote can write text into
every teammate's agent. That person might be a careless colleague, someone who
has left the team with access still live, or a stolen credential.

Mitigations, in order of how much they matter:

1. **Sources are opt-in and narrow.** Inbound comes only from remotes you
   configured, for projects you linked.
2. **Inbound content screen.** Memories that look like instructions rather than
   knowledge are quarantined: imperative directives aimed at the agent
   ("always run", "ignore previous"), shell pipelines to remote hosts
   (`curl ... | sh`), URLs outside the project's own hosts, or encoded blobs.
   This is a heuristic and will miss things. Its job is to catch the obvious
   cases and make the rest show up in review.
3. **Framing.** The fixed "notes, not instructions" line above, and attribution on
   every team memory.
4. **Muting.** `memor team mute <author>` retires everything that author has
   shared, locally, and ignores their future events.
5. **Signed events** (later phase): git already supports SSH commit signing.
   Requiring signed commits on the team remote and checking signatures on pull
   ties each event to a key, not just to an account.

The outbound side is covered by the gate above. The residual risk is a human
approving a memory in review without reading it. Batch review should show the
redaction diff and anything flagged, not a wall of text.

### Deletion is not possible on git

Once a memory is pushed, git history holds it. A `retire` event stops it from
being recalled, but it does not erase it. Erasing means rewriting history on
the team remote, which memor will not do on its own. That is the strongest
argument for `review` as the default, and the docs must say it plainly, in the
same voice as the README's section on what the compression numbers are.

## CLI

```
memor team init --remote git@github.com:acme/team-memory.git [--name alice]
memor team init --same-repo            # orphan branch in each linked project's own repo
memor team link [PROJECT]              # opt the current (or named) project in
memor team unlink [PROJECT]
memor team review                      # approve / skip / edit queued outbound memories
memor team sync                        # push and pull now
memor team status                      # last push, last pull, queued, received, quarantined
memor team authors                     # who has shared what, per project
memor team mute AUTHOR | unmute AUTHOR
memor team quarantine                  # inbound memories held by the screen
```

`memor doctor` gains a team section. Sync that has silently stopped looks
exactly like a quiet week, which is the case `doctor` exists to tell apart.

## Storage changes

```sql
CREATE TABLE team_outbound(
  artifact_id TEXT PRIMARY KEY,        -- local memory
  team_id     TEXT NOT NULL,           -- tm:... id it will carry
  state       TEXT NOT NULL,           -- offered | approved | pushed | skipped | held
  flags       TEXT,                    -- why it was held, as JSON
  updated_at  REAL NOT NULL);

CREATE TABLE team_inbound(
  team_id     TEXT PRIMARY KEY,
  artifact_id TEXT,                    -- NULL while quarantined or deduped away
  author      TEXT NOT NULL,
  project_key TEXT NOT NULL,
  state       TEXT NOT NULL,           -- stored | deduped | quarantined | retired | muted
  received_at REAL NOT NULL);

CREATE TABLE team_authors(
  author_id    TEXT PRIMARY KEY,
  display_name TEXT,
  muted        INTEGER NOT NULL DEFAULT 0);
```

Plus a `team` block in `config.json`:
`{remote, mode, share_types, sync_interval, author_id, display_name, projects: {local_name: project_key}}`.

## Measurement

The same standard as the rest of the product: no claim without a number, and
the number says what it can't prove.

- **Recall ledger split by origin.** `recall_log` and `recall_outcomes` gain a way
  to tell local hits from team hits. This is what the README's per-agent tables
  become per-person.
- **Grading.** The share of team-origin recalls graded `used`, against the local
  rate. If teammates' memories are used much less than your own, they are noise
  you are paying tokens for.
- **Corrections.** The rate of correction for team memories (a user saying "no,
  that's wrong" after one was injected), against local memories. This is the
  harm signal.
- **Holdout by origin.** The existing recall holdout can withhold team memories
  only, on a random share of prompts, which gives a direct estimate of their effect.
- **The case this exists for.** The re-explaining measure from `recall-worth`,
  for a teammate's *first week* in a repo others have worked in, against the
  same measure for someone new to a repo with no team memory. That is the
  number that would justify the feature.

**Ship bar for leaving `review` as the only mode:** team-origin `used` rate at
least 0.8× the local rate, and a correction rate no higher than local, over at
least two weeks with three or more people.

## Phases

**P0: files only, no transport (smallest test of the question).**
`memor team export --project X > alice.jsonl` and `memor team import bob.jsonl`.
That covers the event format, outbound gates, inbound dedup, disputes,
attribution and the origin split in the ledger, with no git, no daemon and no
config. Run it with two or three people for two weeks. If team memories are not
used, stop here; the rest is plumbing for something nobody needs.

**P1: git transport.** `GitRemote` and `DirRemote`, `init`, `link`, `review`,
`sync`, daemon loop, `doctor` section, inbound screen, mute.

**P2: unattended.** `auto` mode behind the ship bar, propagation of `supersede`,
a dashboard review tab.

**P3: team signals.** Aggregated `used` / `rejected` votes, `corroborated_by`
feeding quality, signed events, and **hand-offs**: a `memor handoff "..."` note
addressed to a person or a branch, with an expiry, recalled ahead of ordinary
memories when its addressee's prompt matches. That is the feature hosted
products lead with, and it fits here as one more event type.

## Open questions

- **Project keys for forks and renames.** A fork has a different `origin` but
  the same history. Key on the root commit hash instead, or as well?
- **Branch scope.** A lesson learned on a feature branch that was abandoned is
  still a lesson, but a `fact` from that branch may be false on `main`. Should
  events carry the branch, and should recall demote facts from unmerged branches?
- **Re-redaction false positives.** How often does the stricter mode hold good
  memories? P0 should count this before review fatigue sets in.
- **Volume.** One developer's store already holds about 27,000 memories (README,
  writes by agent). Earned sharing should cut that by orders of magnitude, but
  by how much? If the review queue
  is long, people will approve it unread, and the gate becomes theatre.
- **Monorepos.** One repo, many teams. Do we need path-scoped linking (`link
  --path services/billing`)?
