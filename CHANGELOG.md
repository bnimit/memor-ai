# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

**Added**

- **`memor eval-recall`: do recalled memories reach the work?** Measured from
  past Claude Code sessions, with nothing withheld and no model called. It
  counts details an agent used that it had seen only in a memory, against the
  memories that ranked next and were never delivered. It also reports how often
  the dashboard's "matched" test fires on memories nobody was given.

**Changed**

- **The Overview no longer says "an agent already knew".** That count is recalls
  whose wording resembled what an agent later wrote, which can happen by
  chance. It now says so, and links to what recall has been shown to do.

**Fixed**

- **Savings on the newest Claude models were priced wrongly.** Opus 5.6 was
  priced as Opus 5 ($5 per million input tokens instead of $4) and Fable 5.2 as
  Fable 5 ($10 instead of $8). Cache reads on Sonnet 5.5 and 5.6 were $0.20
  instead of $0.10. All Claude prices now match Anthropic's list of 27 December
  2026, and past savings are repriced with them.
- **A model newer than the price list no longer borrows an older one's price.**
  It uses your flat rate, and the page says so, until it is listed or you set
  it in `model_prices`.

## [0.18.0] - 2026-12-27

### The dashboard, redesigned

It used to open on a token count. It now opens on the reason to install memor:
how often an agent already knew something, and what that was. The look is
Evergreen, a deep green page where pink only ever means memor helped. The system
is written down in `DESIGN.md`.

**Added**

- **Overview leads with memories that were used**, twelve weeks of them, and the
  latest moments: what was asked, what was remembered, and the session it came
  from. It is labelled as an estimate, because it is one. Weeks with nothing to
  count, and new installs, get their own sentence instead of a zero.
- **What it saved you, after paying for memory.** Tokens recall put into prompts
  are taken off the tokens compression removed. If that is not positive, it says
  so.
- **A Memories page** listing each memory as one readable line, with its origin
  and how often it has been used.
- **An Agents page**, which also lists agents that have never read anything.
- `/api/helped` and `/api/memories`.
- **Daylight**, a light version, in the footer. Evergreen is the default whatever
  the system setting.

**Changed**

- **Four pages:** Overview, Memories, Evidence and Agents. Lifetime savings,
  savings by period and by model, and service status moved to Evidence. Memory
  quality and provenance are on Memories. Existing links still open.
- **Every page says whether memor is working**, in one line at the top.
- **Savings are drawn to scale**, saved against what was still sent.
- **The page no longer contacts Google Fonts.** The typeface ships with the
  package, so nothing on the dashboard leaves the machine. A test holds that.
- **Tables sort and filter from the keyboard**, and status is shown by shape as
  well as colour.

**Fixed**

- Choosing a period hid the cross-tool section.
- Resizing the window on some pages requested an agent page that does not exist.
- The 30-second refresh reset the provenance graph's project and zoom, and zoom
  and pan stopped working after switching project.
- When the server stopped, the page replaced real figures with "No savings
  measured yet". It now keeps the last figures and says the server is not
  responding.
- The daily table unrolled every day ever recorded. It now shows eight rows and
  a button for the rest.
- "Proxy savings by agent" and each agent's "Proxy saved" included hook
  savings, because both paths write to one ledger. They are now labelled as the
  two together.
- New users were shown "Status: no_data". Each setup state now has its own
  sentence and next step.
- On phones, tables hid their deciding column off screen, and swiping on the
  provenance graph trapped the page. Tables fold, and the graph has zoom buttons
  and prints a node's text when it is tapped or reached with the arrow keys.
- A project distilled for the first time was missing from the provenance list
  until the page was reloaded.
- **With two tabs open, figures could be wrong.** Every request shared one
  database connection across threads, so a second page load made some endpoints
  fail and others return another query's rows as if nothing had happened. Each
  thread now reads through its own connection, and simultaneous first requests
  no longer each run the migrations.

### Integrations that looked installed and never ran, and memories cut short

**Fixed**

- **The Codex hook never loaded.** It was written to
  `~/.codex/hooks/hooks.json` in a flat shape; Codex reads
  `~/.codex/hooks.json` and only nested handler groups, and ignores anything
  else without a warning. Re-run `memor install-hook --agent codex`, then
  approve the hook with `/hooks` in Codex. The old entry is removed.
- **Claude Code never saw memor's MCP server.** It was registered in
  `~/.claude/settings.json`, which Claude Code does not read MCP servers from.
  It now goes in `~/.claude.json`, labelled as Claude's. Re-run
  `memor install-proxy --agent claude`.
- **`memor doctor` reports both** of the misplaced registrations above.
- **A recalled memory lost its conclusion.** Hits were cut to their first 600
  characters. The same budget now goes to the opening plus the stretch that
  best matches the question, when that is further in.
- **A project with one relevant memory recalled nothing.** A lone candidate
  was normalized to the worst score in its pool, just under the threshold.
- **Decisions made in Claude Code's question boxes, and prompts typed while it
  was working, were never stored.** Both are now.
- **One torn line lost a whole Claude session.** It now costs that line.
- **Codex and jcode messages were dated by their file**, so old work ranked as
  new. Each message now keeps its own date where the source records one.
- **The proxy shortened the originals it was asked for.** A long
  `memor_retrieve` result was compressed again into the same marker, so the
  agent never got the text. Results of memor's own tools now pass untouched.
- **Removing a proxy could remove or revive memor's MCP registration**, because
  it restores the agent's whole config file. The registration now follows what
  you last asked for.
- **The MCP server replied to notifications and to methods it does not have**
  as if they had succeeded. It now follows JSON-RPC, and answers `ping`.
- **The dashboard warned about a proxy that was merely quiet.** The banner
  appeared after two idle days, titled "Getting Started", and could not be
  closed. It now appears only when something is broken (agents are routed to a
  proxy that is not answering, or Claude is working and the compression hook
  records nothing), says what to run, and can be dismissed until the problem
  changes. Extractive distillation, the default, no longer counts as
  unfinished setup.
- **The dashboard's Hook light read "Off" whenever the hook was idle.** Its
  helper exits after ten quiet minutes and restarts on demand; an installed
  hook now reads "Ready".

- **Kimi Code, which replaced kimi-cli, was not remembered.** memor read only
  `~/.kimi`; it now also reads Kimi Code's sessions in `~/.kimi-code`, with
  each message's own date. Recalled memories Kimi stores inside your message,
  history copied by a fork, and sessions migrated from a kimi-cli that is still
  on disk are not stored again.
- **Hook recall failed in Kimi Code**, which sends the prompt as a list of
  parts. `memor install-hook --agent kimi` now covers whichever Kimis are
  present, and the proxy is set up on Kimi Code when both are.

- **Reinstalling the Kimi hook could delete settings.** Everything between
  memor's `[[hooks]]` entry and the next one went with it, model settings
  included.
- **Removing the proxy could drop the recall hook**, or bring back one that had
  been removed, when it restored the agent's old config.

**Changed**

- Each agent is described in one module under `memor/agents/`. Ingest, the
  feedback loop, the installers, `doctor` and the dashboard read that
  description instead of each naming the agents. The proxy still has its own
  list. `scan_all_sources` and the daemon no longer take `kimi_json_path`.
- `memor grade-recalls` now covers Codex.

**Added**

- **Agents memor does not know can be added without changing it.** Sessions
  written to `~/.memor/turns` in funes's JSONL format are read by the daemon,
  and `memor check-turns` validates a file. A Python package can add the rest
  through the `memor.agents` entry point group.
- **`memor uninstall-hook`**, for one agent or `--all`.
- **`memor doctor` asks the agents.** Claude Code, Codex, Copilot, Goose and
  OpenCode report whether they loaded memor, and Codex whether its hook is
  approved. `--no-ask` skips it.
- **`memor_sessions` and `memor sessions`** list past sessions, find exact
  wording in them, and digest one without a model.
- **Optional reranking for `memor_recall`**: `pip install "memor-cli[rerank]"`.
  On 120 held-out LongMemEval questions, five results held every session needed
  87% of the time, up from 80%. The per-prompt hook does not use it.
- **`memor install-mcp` covers every agent**: Claude Code, Codex, Cursor,
  Copilot, Kimi, Goose, Jcode, Cline and OpenCode, by name or with `--all` for
  those found on the machine. The proxy is not needed. `memor uninstall-mcp`
  reverses it. An agent must now be named; it used to default to jcode.
- **`memor_get`, an MCP tool that opens one recalled memory in full**, with the
  messages around it, or the messages a distilled memory was made from. Every
  recalled memory now prints the `ref` it takes.
- `memor backfill --rescan` re-reads finished sessions, which is how the ingest
  fixes above reach history already in the store. It adds what is missing and
  corrects dates, and never duplicates.

## [0.17.0] - 2026-12-15

### Retrieval answers within scope, and distillation follows corrections

Prompted by an outside review of whether a fresh agent can pick up where
another left off. Each fix has a test that fails on the previous code.

**Fixed**

- **A project's memories could vanish behind another project's.** Vector
  search took the nearest 200 rows across the whole store, then filtered by
  project, kind and time. A closer or larger neighbouring project left fewer
  results, or none, and lexical search was then skipped too. Search is now
  exact within scope: it widens when the first pass is saturated and, past
  sqlite-vec's 4,096-row cap, scans only the in-scope rows. Adding unrelated
  projects no longer changes a project's results.
- **Similarity was not cosine.** The store reported `1 - L2` while every
  threshold and comment called it cosine. Rankings were unaffected (vectors
  are unit-length), and the recall floor keeps exactly its old effect: it is
  now written as cosine 0.44875, the conversion of the old -0.05. Two dedup
  checks written in cosine now actually fire: global promotion's 0.85
  (previously cosine 0.989) and fact dedup's 0.92 (previously 0.997), so
  fewer near-duplicate memories are stored.
- **Excluded hits cost slots.** The live session's own transcript and
  already-served memories were removed after the top k was chosen, leaving
  holes. They are now excluded before ranking, the proxy excludes its own
  session too, and graph expansion can no longer pull in another project's
  or the live session's chunks.
- **A reversed decision stayed distilled.** Sessions were distilled once, on
  first sight. A session that changes is now re-distilled after ten quiet
  minutes, and the memories the new pass overturned are retired, reversibly
  and with their source links kept. Existing sessions adopt their current
  state on upgrade without being re-distilled.
- **Code compression broke on tree-sitter-language-pack 2.** Version 2 dropped
  `get_parser` and fetches grammars over the network on first use, so the
  `code` extra is now capped below 2. The eval grader's `pytest-json-report`
  plugin is now a declared dev dependency instead of an undeclared assumption.

**Added**

- **The recall holdout now measures quality, not only cost.** `recall-worth`
  compares how often the user's next prompt pushes back on the work after an
  episode with recall and after one without, read by the same correction
  detector the feedback loop uses. Cost says whether recall saved effort; this
  says whether it saved re-explaining what was already settled, the failure
  memory exists to prevent. Assignment was random, so the detector's misreads
  fall on both arms alike. The verdict is sized to detect recall halving the
  correction rate, and an unresolved result says how many episodes per arm
  would settle it. A session's last prompt has no next prompt and is left out
  rather than counted as uncorrected, and an interrupt marker does not stand in
  for the user's reply.

- **Exact identifiers are looked up even when nothing scores as similar.**
  With the dense channel empty, a rare `snake_case` name, path, commit hash,
  error code or flag in the question is searched as a phrase. Plain words are
  still never searched alone, and an identifier found in more than 1% of the
  store is not treated as evidence.

- **The agent-outcome eval no longer leaves the answer in the workspace.**
  Runs got the fix commit's tree with only `memor/` reverted, so the grading
  tests were present, `git diff` printed the fix in reverse and `git log -p`
  showed it. Each run now gets the parent commit's tree with no history and
  no task manifests, hidden tests graded in a separate tree against the
  agent's source edits only, and a private `HOME`, so runs cannot read each
  other's transcripts, ledger or recall sidecar. `--check` validates every
  task with no model calls (a no-op must fail it, the fix's own change must
  pass it), and campaigns skip a task that fails. The November pilot's 10/10
  resolution is marked uninformative in its write-up.
- **A recall arm for the eval**, through the production `memor-hook` against
  a private copy of a frozen store (`--memory-db`), refused if the store holds
  anything created after the fix. A run where the hook ran and found nothing
  counts as an abstention; outcome is reported as wins, losses and ties
  against `bare`, paired by task. The reviewer's starter case is task
  `memor-1414f72`, with the path-with-spaces test reported separately.
- **An evidence arm for the eval**: hand-selected evidence from before the
  fix, delivered through the same hook event, prompt-tier budget, token
  accounting and rendering as recall (`memor.recall.apply_budget` and
  `render_context`, now shared), so it differs from the recall arm only in
  what was selected. Evidence created after the fix, naming a grading test or
  containing a line of the fix is refused. Each run records the ids that
  actually reached the agent, for recall too, and the summary pairs recall
  against evidence. Tasks with no evidence skip the arm. The starter case
  carries one item: commit 0e102a2's paragraph on project paths with spaces.

**Upgrade note**

- `MEMOR_MIN_SIMILARITY` is now read as cosine. If you set it on the old
  scale, convert with `cos = 1 - (1 - old)^2 / 2`: an old 0.0 is 0.5, and an
  old -0.05 is 0.44875.

### Codex through the proxy, and savings in dollars per model

**Added**

- **The proxy serves the OpenAI Responses API.** Current Codex speaks nothing
  else, so a Codex pointed at the proxy posted to `/v1/responses` and got a
  404. Tool outputs in `input` items are now compressed, usage is read from
  the body or the stream's `response.completed` event (cached tokens split
  out), recall extends a trailing user turn, and the upstream is derived from
  the stored Chat Completions URL. Tested against recorded request shapes,
  not yet a live Codex session.
- **Savings are priced per model.** Every ledger row records its model: the
  request's `model` on the proxy path, the transcript's latest assistant turn
  on the hook path. The Overview's dollar figure prices each model at its
  first-party list input rate and uses your flat rate only for models without
  a price; `model_prices` in `~/.memor/config.json` adds or corrects rates.
  The cache-read value of the same tokens is shown as the lower bound.
- **Savings by period on the Overview.** Daily, weekly and monthly savings
  with dollars and running totals, plus active days, average per active day,
  average per week and best day, and a lifetime table by model
  (`/api/savings-value`).

**Changed**

- The three proxy handlers (Messages, Chat Completions, Responses) share one
  code path instead of two near copies.

## [0.16.0] - 2026-10-17

### The first screen is a receipt

**Changed**

- **The dashboard Overview leads with savings.** Lifetime tokens saved are the
  hero. Under them sit the last 30 days' realized compression rate and an
  editable dollar figure, labelled as an API-equivalent estimate rather than
  an invoice. Recall is a status pill, not a savings number: the matched
  comparison has not shown that recall reduces work. The evidence stack lives
  on Measure.

**Fixed**

- **Warm Cursor and jcode polls no longer re-read everything.** Full
  bubble-value scans and journal reads every 30 seconds were the load left
  after the embed cap. Unchanged threads and journals are cached, so a quiet
  poll stays near idle. Daemon logs are line-buffered, so a busy poll shows
  up in the log instead of looking like a hang.

## [0.15.0] - 2026-10-12

### The hook that never ran, and a daemon that never rested

**Fixed**

- **The compression hook was registered but never invoked.** Its PostToolUse
  matcher was `(?i)(agentgrep|bash|bg|ls|todo)`. Python accepts the inline
  flag; Claude Code compiles matchers with JavaScript's `RegExp`, which rejects
  `(?i)` as an invalid group, and a matcher that does not compile matches
  nothing. From 21 Aug the hook sat in `settings.json`, worked when run by
  hand, and compressed nothing; the last hook saving in the ledger is from
  22 Aug. The matcher now spells case-insensitivity per character and is
  anchored, so `ls` no longer also matches `Tools`. A test hands the generated
  matcher to node, the engine that matters, and `memor doctor` checks the
  wiring. **Re-run `memor install-compress-hook` to replace the broken
  matcher.**
- **The daemon no longer re-embeds unchanged transcript chunks.** Every mtime
  bump re-parsed long Claude sessions, embedded every prior chunk and re-ran
  distill and feedback, keeping CPU near a full core. Only chunks whose
  content-hashed ids are missing are embedded, work is capped per poll, and
  post-ingest work runs only when something new was stored.
- **Hook savings are counted once.** PostToolUse retries recorded the same
  compression several times. Ledger writes are idempotent on a `ledger_key`,
  with a one-shot dedupe of same-second duplicates already recorded.
- **The savings hero and the lifetime total tell the same story.** The KPI was
  a recent hook rate beside a lifetime token total; it now uses lifetime
  before, after and percentage, labelled all time.

**Added**

- **Soft temporal disputes between memories.** When a newer memory contradicts
  an older one, both are marked disputed and carry a derived validity rather
  than the older one being deleted. Detection runs on distill and backfill;
  `memor backfill-disputes` marks existing memories. Demoting stale memories
  in recall (`MEMOR_SUPERSESSION`) and type-aware half-lives for quality decay
  (`MEMOR_TYPE_HALFLIFE`) ship off: 15 micro-fixtures pass, but a stratified
  counterfactual on a real corpus has not been run, which is the bar for
  turning them on.
- **`recall-worth` headlines a matched comparison.** Recalled episodes are
  paired with unrecalled ones within project and prompt-length band, and the
  verdict comes from that matched difference and its detectable floor rather
  than from strata disagreeing in sign. On the development machine's 1,476
  pairs it read **-15.6%** (recalled episodes used more tool calls) against a
  16.9% floor: a powered null, and in a second run a "costs" verdict at
  -17.7%. Both are observational. The randomized holdout below is the test
  that can settle it.
- **`memor prove-recall`** runs that matched comparison plus an offline A/B of
  a strict recall profile (`MEMOR_RECALL_PROFILE=strict`: prefers distilled
  memories, raises the score floor, caps hits), which injected 42% of the
  default's tokens on 21 recent queries. `--stamp` starts a forward window for
  trying strict on live use.

### Recall's benefit, measured rather than bounded

**Added**

- **A randomized recall holdout.** `memor recall-holdout 0.1` withholds recall
  from a random share of the prompts it found memories for.
  Both arms are prompts recall matched, so the difference in billed cost per
  episode is recall's effect, net of the tokens it injected. The existing
  `recall-worth` comparison could only bound that, because recall fires on
  familiar work: on the development machine an earlier headline of -33.3% was
  -6.1% once compared within projects. Assignment hashes the session and the
  prompt, so a prompt the proxy sees on several requests stays in one arm, and
  it is independent of the compression holdout. Both the hook and the proxy take
  part. A withheld recall is recorded in a new `recall_experiment` table and
  never in `recall_log`, so hit rates, the injection total, recall grading and
  the cross-tool matrix still describe memories that reached a model. A recall
  is only withheld once its row is written, so a failed write serves the memory
  instead of silently losing it. The setting lives in `~/.memor/config.json`
  rather than only in the environment: the hook sidecar inherits the agent's
  environment, an app launched from the Dock never reads a shell profile, and
  the launchd/systemd proxy reads neither, so an environment-only switch could
  run the experiment on one path and silently not on another. Every recall
  re-reads the config, so no restart is needed.
  `MEMOR_RECALL_HOLDOUT_FRACTION` still overrides it for one shell.
- **`recall-worth` reports the randomized result.** A MEASURED section gives
  billed cost and tool calls per arm, the cost difference against its detectable
  floor, and a verdict that separates `unresolved` (could not yet have seen a
  20% effect) from `no_effect` (could have, and did not). When unresolved, it
  says how many episodes per arm would resolve 20% at the store's own variance.
- **A whole-product ledger in `recall-worth`.** Until now the "compression saved
  minus recall injected" figure in the README was put together by hand, and it
  could only count recall as a cost. `recall-worth` now prints it from the
  store, and once the holdout reaches a verdict it adds recall's measured effect
  per episode, extrapolated over recalled episodes and marked as such. The
  measured effect is already net of injection, so the injected tokens are not
  subtracted twice.

### Server logs: whole tracebacks, warnings kept, repeats collapsed

**Added**

- **Log compression keeps lines naming what you asked about.** The PostToolUse
  hook now reads your latest prompt from the transcript tail, plus the command
  and its description, and the log compressor keeps lines containing a word
  from them that picks out few lines (at most 1% of the log; at most 40 lines
  kept this way). On the seeded incident log, "Did a config change cause the
  outage?" keeps the root cause and the rollback, both lost before; "what
  caused it?" and "why is the db pool timing out?" do not, because no word in
  them singles those lines out ("pool" is on 117 lines). Savings are unchanged
  at 97.4%. Only the hook passes a query: it compresses once, before the
  payload enters the transcript, while the proxy rewrites history and would
  change cached text if its output depended on the latest prompt.
- **Grep and MCP results are rewritten, losslessly.** Grep in content mode goes
  through the search compressor alone, which folds the repeated path off each
  line and keeps every match and line number; the file-list mode is left alone.
  MCP results lose JSON formatting whitespace and nothing else, removed by a
  scanner rather than a parse-and-dump, which would round long decimals and
  merge duplicate keys, and returned in the shape the server sent. The JSON
  crusher is deliberately not used on them: it samples long arrays, which is
  wrong when the list is the answer. WebFetch stays excluded, as measured
  before. `memor hook-worth` reports both in their own section, apart from the
  Bash headline; on this sandbox's session 9 large GitHub MCP results were
  already compact, so none were rewritten. Re-run `memor install-compress-hook`
  to widen an existing hook's matcher.

**Fixed**

- **A traceback is kept whole, so its exception line survives.** The log
  crusher kept ±2 lines around `Traceback` and around any line naming an error,
  so an exception like `httpx.ReadTimeout: timed out` (no error keyword) lost
  the one line saying what happened. Python traces (chained ones included) and
  JVM/JS `at ...` traces are now kept as a unit; one longer than 50 lines keeps
  its head and tail. An identical trace (ids and numbers aside) is kept once,
  with a note giving how many times it occurred.
- **WARN lines and 5xx responses are kept.** Neither names an error keyword, so
  both survived only when they happened to sit next to an error: on a seeded
  5,000-line incident log, 7 of 45 warnings survived, including none of the
  pool-saturation warnings that came before the outage. `WARN`, `level=warn`,
  nginx's `[warn]`, and `status=5xx` / access-log 5xx lines are now kept on
  their own, without context.

**Changed**

- **Repeated log records collapse to first and last.** Only lines with a clock
  time or a level token qualify, so test-runner output is never collapsed. A
  record seen three or more times (ids, hashes, numbers and timestamps aside)
  keeps its first and last occurrence and a count. On the incident log, 51
  identical pool timeouts became two lines.
- Result on `python -m scripts.bench_server_log`: savings went from 95.3% to
  **97.4%** (307,343 to 7,910 cl100k tokens), and every distinct error, warning,
  traceback frame and 5xx line survives (before: 4 of 11 distinct warnings, 9 of
  13 frames). Two facts are still lost: the INFO line with the config change
  that caused the incident, and the rollback. A keyword crusher cannot know that
  an innocuous INFO line matters.

### The last unread source, and a status that could not go stale

**Added**

- **Cursor sessions are ingested.** Cursor was the last wired agent memor
  served recalls to but never read from. Its agent traffic rides a private
  binary protobuf wire behind a request checksum, so interception buys nothing
  that survives a Cursor update; everything worth remembering is already on
  disk in Cursor's composer store. Reading that gives the whole history rather
  than a live feed, with no CA, no DNS spoofing and no account risk: 143
  threads and 36,534 artifacts on the development machine. Tool turns are most
  of the corpus and carry the answers, so `toolFormerData` is decoded (one
  session went from 423 artifacts to 3,156), and tool turns are judged on
  substance rather than the prose scorer, which rejected 37% of them for not
  sounding like a decision. Project attribution falls back from Cursor's
  workspace store to a vote over paths the thread touched to Cursor's
  dash-encoded scratch directory: 5 of 143 threads end up `unknown`, and all
  five contain no filesystem reference of any kind.
- **`memor doctor`.** Every other command answers "how well is this working";
  none answered "is this still running", and those fail differently. A dead
  integration is silent, which is what an unused one looks like. Cursor stopped
  recalling on 11 Aug and jcode on 22 Aug, and nothing surfaced either.
  `doctor` reports per-agent staleness, and computes hit rates **only over
  recalls since the last behaviour change**, withholding them below 20.

**Fixed**

- **Statistics no longer quote bugs that were already fixed.** An adversarial
  review of this project read "Codex: 38 recalls, 0 hits" from the live
  database and concluded the integration was broken. Every figure was accurate
  and the conclusion was false: all 38 rows are from June, before 44ed7fe
  taught the proxy to resolve a project, so they describe code that no longer
  runs. A lifetime aggregate silently spans a fix. `doctor` and the dashboard
  now window per-agent figures against the last behaviour change, and the
  README notes the same caveat on its own totals.
- **Codex's MCP recalls are labelled Codex.** The MCP server reads
  `MEMOR_HOOK_AGENT` and defaults to `jcode`; Codex's registration wrote only a
  command line, so its reads were filed under another agent. That is how "Codex
  never reads" and an inflated jcode count can be the same missing line.
- **The dashboard shows who is reading, not who is configured.** The Agents
  chip listed `proxy_agents`, which is configuration and cannot go stale, so it
  read healthy throughout the weeks Cursor and jcode were doing nothing. It was
  also too narrow to have noticed: both read through hooks and MCP rather than
  the proxy, so 459 of their recalls never touched that config. The chip is now
  the union of configured and actually-reading agents, silence is shown in-line
  (`Cursor (silent 27d)`), and a stale reader raises the same banner a silent
  compression path already did.
- **`unknown` is no longer reported as a broken agent.** It is the label the
  proxy writes for a request with no agent header, so it is a bucket of
  unattributed recalls rather than a tool anyone can fix. Still listed, with a
  note saying what it is.
- **Cursor counts as its own writer in cross-tool stats.** It used to map to
  `claude_code` because it had no ingest source; now that it has one, that
  mapping would have scored a Cursor recall of a Cursor memory as cross-tool
  and inflated the headline number `crosstool.py` exists to keep honest.

## [0.14.0] - 2026-09-06

### Two sources that were never being read, and figures that were quietly wrong

**Added**

- **Codex sessions are ingested.** memor already served recalls *to* Codex --
  the skill and retrieve tool are wired for it, and the ledger shows 38 recalls
  delivered to `agent='codex'` -- while never reading its transcripts back.
  Work done in Codex was unrecallable everywhere, including in Codex. 85MB and
  32 rollouts sat unread on the development machine; the backfill produced
  4,602 chunks across 12 projects. Three format traps handled: `event_msg`
  duplicates `response_item` (reading both doubles every artifact), Codex
  Desktop inlines tool calls into assistant prose as
  `[external_agent_tool_call: ...]` (33,932 of 44,772 messages, filtered), and
  `cwd` exists only in the `session_meta` header, so a rollout without one is
  filed `unknown` rather than guessed into a project.
- **Watched document folders** (`memor docs watch <dir>`). `ingest-doc`
  imported one file, once, and never looked again, which made documents the
  only source with a manual step. The outcome was predictable: 33,367 session
  chunks and **zero** notes. Watching is safe because chunk ids are
  content-hashed -- an unchanged file re-reads to the same rows for free, and a
  chunk that no longer appears in the file is retired rather than left to
  answer from a deleted draft. Nothing is auto-discovered; `document_dirs`
  starts empty.
- **A measurement pane, and per-agent contribution.** The overview had grown to
  13 sections and 6 tables on one scroll, with 44 project rows and 50 recall
  rows rendered in full. Evidence moved to its own pane; long tables collapse
  behind a labelled "show all N rows". Agent desks now report what an agent
  *wrote*, not only what it read -- every prior KPI was a read metric, which is
  how Codex went months as a pure consumer with no panel able to say so.
- **Idle-path warning.** A compression path that stops recording looks exactly
  like a quiet week. `/api/health` now publishes how long each path has been
  silent and the banner names the one that stopped.

**Fixed**

- **Credential files are refused before they are read.** `redact_text` matches
  *structured* secrets -- an `sk-` key, a JWT, a PEM block. Run against a real
  2FA backup-codes file it applied **zero** redactions: bare digits sail
  through, and no regex fixes that without shredding every note containing
  numbers. Filenames announcing credentials (`backup-code`, `recovery_code`,
  `2fa`, `totp`, `password`, `.env`, `id_rsa`, `keystore`) are skipped
  entirely. This only became urgent with watching: `ingest-doc` was aimed at
  one file by a human who could see what it was.
- **The savings headline was a decaying window.** It read 2.5M, then 256K, with
  no code change and nothing lost. Both figures were a rolling 30 days while
  the panel said "Cumulative", so old savings aged out and a quiet fortnight
  read as a regression. Lifetime now leads; the window is context beneath it.
- **The savings percentage divided by the wrong denominator.** Passthrough
  requests carry `before == after` because nothing in them was compressible.
  Counting them made the figure track traffic mix rather than the compressor:
  a genuine 83.7% rate reported as 8.1%. The per-day series already excluded
  them, so the hero and the curve directly below it came from different
  populations.
- **Hook and proxy savings are reported separately.** A hook rewrite lands
  before the payload enters the transcript and carries no cache risk; a proxy
  rewrite may hit a cached prefix. `format_report` always kept them apart, but
  the dashboard endpoint blended them.
- **The idle-compression warning did not clear when the problem was fixed.**
  It measured idleness from the newest ledger row, and reinstalling a proxy
  writes no row -- the next real request does -- so the banner survived the fix
  it had asked for. A warning that stays up after you have acted on it is how
  people learn to ignore warnings. Idleness is now measured from whichever is
  later, the last row or the moment the path came back: the proxy reports its
  own `started_at`, and the hook, having no process to ask, uses its settings
  file. A restart resets the clock without stopping it, so a proxy up for days
  with nothing recorded is still reported.
- **The dashboard page was served with no cache headers**, so a browser kept
  rendering old markup against a correctly-updated API -- indistinguishable
  from a backend bug, and mistaken for one.
- **Watched-folder scanning stopped at nested repositories.** A folder holding
  3 loose notes above 14 clones ingested 3,194 files. Fixing it by filtering
  made the scan take 115 seconds against a 30-second poll, because `rglob`
  still walked 614,130 paths before discarding them; `os.walk` with in-place
  pruning returns the same 6 files in 2ms.
- **Notes were dated to the epoch.** `parse_document` defaulted `created_at` to
  0.0, the worst possible prior in a recency-weighted store. They now carry the
  file's mtime.
- **A vault fragmented into one project per subdirectory**, because project
  scope used `resolve_project`, which falls back to the file's parent folder.
- **`/api/efficiency` carries its own p50 latency.** The Efficiency card read
  it from `/api/summary`, which the measurement pane does not load, so the
  figure silently blanked when the panel moved.

**Known limits**

- No harness runs an agent at a task and checks whether it succeeded, so memor
  cannot claim it makes agents more effective in either direction.
  `docs/plans/2026-09-06-task-outcome-benchmark-design.md` sets out what such a
  benchmark needs and why SWE-bench cannot be borrowed: its instances carry no
  prior session history, so a memory layer scores as baseline by construction.
- `docs/graft-comparison-2026-09.md` records what the closest comparable
  project does differently.

### The memory half became measurable

memor exists so a decision recorded in one agent is available in another. That
worked, but nothing graded it: the feedback loop that judges whether a served
memory helped ran for Claude only, so every cross-tool recall was served and
then forgotten. The product's headline capability was the one thing it could
not measure, which is why it had drifted into describing itself by its
compression percentage.

**Added**

- Per-agent transcript readers (`stamped_turns_from_claude/_jcode/_goose/_kimi`)
  returning a normalised `(timestamp, role, text)`. The blocker was never the
  Claude-only guard clause, it was the signature: `analyze_session_feedback`
  asked for a `transcript_path`, and Goose keeps no transcript file, only rows
  in SQLite. All four agents now read: 387, 1,376, 520 and 48 turns from their
  newest local sessions.
- Kimi needed its own reader. Its `wire.jsonl` is a protocol stream, not a
  conversation: an assistant reply arrives as a run of `ContentPart` fragments,
  which are joined before scoring because the n-gram check needs a whole reply.
- `memor/crosstool.py`, `/api/cross-tool` and a dashboard panel showing the
  reader × writer matrix. Cross-tool and same-tool are kept apart; blended, the
  baseline disappears. An ungraded bucket reads "not yet graded" rather than 0%.
- `memor grade-recalls`, to settle verdicts on recalls the daemon already
  passed over.
- Per-project breakdown in the cross-tool panel. The reader × writer matrix
  answers whether tools share; it cannot say where. On this machine **all 37
  cross-tool recalls come from one project**, and 1 of 5 projects has more than
  one agent in it — which is the difference between an under-exercised feature
  and a broken one.

**Fixed**

- `ingest-doc` did not redact secrets. Every other ingest path calls
  `redact_text` inside its parser; this one did not, making it the only route
  to an unredacted key in the store — and the route most likely aimed at a
  runbook. Redaction now runs before chunking, since a connection string can
  straddle a heading boundary and a pattern split across two chunks matches in
  neither.
- Ten commands, `ingest-doc` among them, defaulted to a bare `memor.db`
  resolved against the working directory rather than `~/.memor/memor.db`.
  Running one from a repo created a stray database beside the source and
  reported success. That is also why the redaction gap went unnoticed: the
  output was never visible to anything.
- The rejection detector had never fired: 524 settled verdicts, zero
  rejections. It matched phrases a wrong answer provokes in the abstract
  ("that's incorrect"), and on 947 real user turns it fired twice, once on
  agreement. Real disagreement here is the corrective question — *"isn't it",
  "didn't we", "I thought"* — so every quality score was counting hits with no
  misses. Now catches 2.4% of real turns, hand-audited.
- Rejections are attributed within an hour of the recall. Replaying the sharper
  detector over history flipped 85 of 170 `used` verdicts, but the median gap
  was 330 minutes and the longest ten days. Ordering is not attribution.

**Retracted**

- An earlier draft of the architecture review called subagent task prompts
  ephemeral scaffolding — 46.3% of stored memory tokens — and proposed
  filtering them on write. Measured against outcomes they are the store's
  *best* class (19.7% use-per-recall against 5.4%), and the filter would have
  discarded 112 of the 151 memories ever judged used. They are specifications,
  not scaffolding: a brief records what the code was asked to do, which stops
  existing anywhere once the branch merges. Pinned as a test.

**Known limits**

- 170 judged verdicts is 0.5% of a 34,039-artifact store. Every claim about
  memory quality, including the favourable ones, rests on a thin sample.
- The existing 133 pending verdicts cannot be graded. 75 of them lost their
  session text to compaction, 28 key on a `<system-reminder>` preamble no
  transcript stores. New recalls are graded as their sessions arrive.

### Compression

- Lowered the hook's floor from 2,000 to 1,000 characters: +0.57% of
  tool-result tokens, with no answer-critical line lost.
- Recorded why the remaining 4.04% is unreachable
  (`docs/receiving-compressor-bottleneck.md`). Four independent attacks all
  measured negative; the residue is source code, and the only things to do with
  source code are pass it through or corrupt it.

## [0.13.1] - 2026-08-11

A test-only release. 0.13.0's tag points at a commit whose CI run failed, so
this exists to give the released version a green tag; the package behaves
identically.

### Fixed
- **Four tests asserted one developer's filesystem.** Project resolution decodes a Claude directory name by walking the real filesystem, because a dash in `-Users-nimit-Documents-Eukarya-reearth-flow` may be a path separator or a literal dash and only the filesystem can say which. Four tests hardcoded absolute paths that exist on exactly one machine, so they passed there and failed on a runner, where decoding falls back to splitting every dash and `reearth-flow` becomes `flow`. Not a regression: reimplementing the previous dash-only decoder and running it against a nonexistent tree fails identically, so these would have failed whenever CI first ran them — the workflow was added this cycle, which is why it surfaced now. Each test now builds the directory it describes under `tmp_path`, and the proxy scope test resolves the repo root at run time instead of naming it. Verified from a clean clone outside the developer's tree with an isolated HOME: 1505 passed, 27 skipped.

## [0.13.0] - 2026-08-11

Upgrade if you use Claude Code with a subscription (not an API key) and ever ran
`memor install-proxy --agent claude`: recall was silently disabled for you, and
this release restores it. No action beyond upgrading is needed.


### Added
- **`memor request-anatomy` — where a request's tokens actually go, and the ceiling that puts on compression.** "Why is compression only 7%" kept being answered with theories about the compressor when the answer is arithmetic about the request. Measured across 6 large real sessions: tool-use arguments are **42.7%** (the code being written, where eliding corrupts edits), tool results **33.0%** (the only slice memor rewrites), conversation text **23.9%** (rewriting it re-forms the provider's cached prefix), images **0.4%**. At the observed 43.3% rate on tool output, the ceiling for a whole request is **14.3%** — so a competitor claiming more on this traffic shape is measuring a different denominator, typically log-heavy or document-heavy workloads. The module prices images the way a provider does rather than tokenising their base64: a 161 KB PNG counts as 113,367 tokens if the encoded string is fed to a tokenizer, which put images at 31% of a session and made them look like the largest available prize. They are 0.4%, a 70x error, caught by noticing the estimate implied far more tokens than the provider ever billed. A test pins the correct pricing.
- **README results table now names the command that reproduces each figure**, and leads with compression on tool output (43.3%), answer-critical retention (96.2% against truncation's 50.3%), and retrieval accuracy (95.0% on LongMemEval). The request-anatomy breakdown is published alongside, so the small blended figure is explained by arithmetic rather than left to look like a weak compressor.

- **Source compression is now on by default** (`compress_source`, override with `MEMOR_COMPRESS_SOURCE=0`). File contents are 46.2% of tool-payload mass and were never touched, which is the single largest reason realized compression sat at 7.3%. Gated on the retention measurement rather than on tokens alone: under the production rule — the newest read of each file stays byte-exact, only superseded copies are skeletonized — **20.5% saved at 96.2% answer-critical retention** over 132 grounded cases. Skeletonizing every source payload unconditionally would save 18.1% at 89.4%, so the recency rule both saves more and damages less; it is doing real work rather than being a safety token. For context, truncation to a comparable budget retains 50.3%.

- **`memor eval-retention` — answer-critical retention, the measurement every compression figure was missing.** Token savings alone cannot say whether the compressed result is still usable, and memor has published savings with no accuracy gate at all. Competing tools answer this with gold-answer containment over QA datasets: compress a document holding a known answer, check the answer string survived. A coding agent has no QA labels, but it has better ground truth — what the agent actually did next. When a later `Edit` quotes text, that text must have survived for the edit to be possible, so the transcript supplies its own labels. Deterministic: no LLM, no judge that can drift between runs. Reports retention and savings together, because reporting only one invites publishing the easy half. On 166 grounded cases from local transcripts: **memor retains 100% at its current settings**, against **50.0% for truncation to the same 35% budget** — the naive baseline competitors compare against. The first version of this harness reported 8.9% retention at 0% compression, which is impossible; 358 of 393 quoted fragments were never in the payload they were scored against, because the agent edits a file on disk that has moved past the read we captured. Cases are now discarded unless the evidence is provably present before compression, and a test pins the identity case at 100%.

- **A/B harness for older-turn compression, measured net of cache** (`memor/eval/older_turns_ab.py`, disabled by default). The proxy compresses only the newest turn, which reaches **0.09% of the compressible tool output in a request** — measured across 96 real conversation states, 24,895 tokens visible against 26,384,399 available. On one real session `extract_all_tool_payloads` finds 1,410,143 tokens and the function the pipeline actually calls finds 0. That is the explanation for a lifetime compression rate of 0.77%, and for the 2,513 requests logged with `content_types={}`: in 11% of states the newest turn contains no tool payload at all, so nothing is offered to classify. The fix looks obvious and is not: rewriting an older turn rewrites the cached prefix, and Anthropic bills a cache write at 1.25x against a cache read at 0.1x. This machine's ledger is **99.7% cache reads** (165,974,863 of them), and replaying the currently-skipped payloads through the real compressor saves 10.7% gross. **Break-even is 9.3%** — the change may invalidate at most that share of cached tokens before it loses money, so the margin is thinner than the saving it chases. The harness assigns the wider window per conversation (stably hashed, so no conversation flips arms mid-flight and pays for its own switch), compares billed input units rather than raw tokens, and reports gross and net side by side so a net loss is legible rather than surprising. Tests lead with the negative case: a treatment arm with better gross savings and worse billing must be reported as `costs`.

- **Output-token shaping (`MEMOR_OUTPUT_SHAPER=1`, off by default, not yet wired into the proxy).** Output is 43% of spend on real traffic here (68,541 output tokens against 461,385 input, billed at 5x), and no compressor touches it because it does not exist when the request is sent. The only lever is asking the model to write less, which is dangerous, so this is deliberately narrower than the competing implementation. **Effort routing is not implemented at all**: its natural trigger, "this turn is just resuming after a tool result", fires on 93% of assistant turns because 92% of user-typed records *are* tool results, and 28% of those follow a tool result carrying an error signal — precisely the turn where an agent reads a failing test and must work out why. Verbosity steering is implemented and suppressed whenever the turn could produce code: the conversation has used a write tool, the last tool result contains an error signal, or write tools are available and the prompt asks for a change. The note itself forbids abbreviating code. Replayed over 9,635 real assistant turns the gates decline 73% (58.7% code-writing, 14.6% post-error) and protect 67% of prose characters. A holdout arm (10% by default, hashed per conversation so assignment is stable) leaves the saving measurable rather than counterfactual. **Measured ceiling: 0.9–2.3% of total spend**, which is why it stays off and unwired pending a decision on whether that is worth any risk to shipped code.

- **Provenance page on the dashboard** (`/api/provenance` and a Provenance tab). Shows how raw transcript becomes durable knowledge, using the edges memor actually records: a memory linked to the session chunks it was distilled from, and to the memory it replaced when a fact changed. A floating force-directed graph: linked nodes pull together so a memory sits among the chunks it came from, and the best-connected nodes carry a readable label taken from their own text rather than being anonymous dots. Labels skip instruction preamble and section headings ("You are doing a...", "## Context") and fall through to the first line that says something, because a node labelled with boilerplate is a dot with extra steps. The simulation keeps running rather than being computed once and painted, so the graph drifts and settles on screen and a node dragged by the user pulls its neighbours; each node carries a slow orbit of its own, because a pure force simulation stops dead once the forces balance and reads as a still image. Spacing is measured rather than eyeballed: the default leaves a 73px median gap between neighbours across 82% of the canvas, and a label is suppressed when it would overlap one already placed. An inferred entity graph over shared identifiers was measured first and rejected: 1-hop expansion added a median of 12 candidates for 8 slots, which is more ranking work rather than better retrieval, and 33,883 identifiers over 27,218 artifacts renders as a hairball whose readable version is a subset chosen for looks. Every line drawn here was written by the distiller at ingest and traces back to the text that produced it. Layout is a pure function so it can be executed under node in tests rather than reviewed by eye, which is how the previous panel's locale bug (2,343,748 rendered as "23,43,748") was caught.

- **Distilled memories now get a reserved share of the recall slots, and transcript chunks that merely quote the question are demoted.** Memories are 9.3% of active artifacts but were reaching only 3.0% of injected hits, a 0.33x lift, meaning the distillation pipeline was writing knowledge that retrieval then declined to use. The likely explanations were ruled out first: the embedding does not disfavour prose (cosine to real prompts is 0.275 for memories against 0.273 for chunks), the stored vectors are correct (self-similarity 1.0000), index coverage is 100% for both kinds, and distillation is still running daily. What remains is competition, and part of it is illusory: 35% of top hits contained more than half the query verbatim, because a prompt drawn from a live session is near-duplicate text to the transcript chunk that recorded it. A paraphrase cannot out-score a copy of the question, which is why raising the kind boost from 1.3 to 3.0 only moved the share 2.8% to 4.1%. Memories now compete against each other for 25% of k, and chunks above 60% verbatim containment are demoted below genuine matches (demoted, not dropped, because a chunk that quotes the prompt often continues into the answer). The lane also runs its own kind-restricted search rather than only re-ranking the general pool, because the pool usually contains no memory to promote: memories are 4.2% of the dense top-8 and 4.1% of the top-32, so widening does not help, while a dedicated search surfaced candidates for 38 of 60 real queries that the general pool never returned. Admission uses a relative floor (25% of the best general hit) so the lane cannot buy share with padding. Measured over 60 real prompts on the real store: **memory share 3.5% to 7.7%, lift 0.38x to 0.83x**, and promoted candidates beat the ones they displaced by true cosine (0.548 against 0.519), so the extra slots are earned rather than filled. LongMemEval is unchanged at 95.0% any-hit and 86.7% all-gold, confirming general retrieval did not regress. The lane is a floor rather than a quota: unfilled slots return to the general pool, so k is never padded with weak results.

- **`memor eval-longmemeval`** scores retrieval against LongMemEval, the published benchmark for long-term chat memory (ICLR 2025). Every eval in this repo until now ran through an LLM judge, and a judge measures the judge as much as the system: on the same project with the same config, the counterfactual win rate read 63.8% before the harness was corrected to call production `recall()` and 8.6% after, and nothing about retrieval had changed in between. LongMemEval ships ground truth — each question names the sessions holding its evidence — so the score is set membership, with no model in the loop, no API key and no cost. Measured on the S split (~48 sessions and ~491 turns of distractors per question), stratified across all six memory abilities: **95.0% any-hit and 86.7% all-gold at k=8, n=120, 5ms p50**. Both numbers are reported because the lenient one flatters: any-hit is the paper's session-level recall, but multi-session and temporal questions need every evidence session to be answerable, and that gap is where the weakness is (temporal-reasoning 95% any-hit against 70% all-gold). Retrieval is scored, not end-to-end QA, so this is not comparable to the accuracy figures in the paper's leaderboard.

- **Tool-output compression for Claude Code** (`memor install-compress-hook`). A `PostToolUse` hook rewrites Bash output via `updatedToolOutput` before it enters the transcript. This is where the compressible mass actually is: by the time the proxy sees a request, most of it is conversation history the compressor must leave byte-exact, and the payload it *can* shrink entered the transcript once and is resent verbatim on every later turn. Crushing it on the way in also means no already-cached prefix is rewritten, so unlike the proxy path there is no cache re-formation cost to weigh against the saving. Measured on 1,219 real large Bash results from live sessions: it fires on 259 of them and saves 51.9% on those, 13.2% across all large Bash output. `memor hook-worth` re-derives this on your own transcripts and prints the denominator it used. Read, Grep and Glob results are excluded from that denominator rather than counted as missed coverage, because the hook declines them by design; an earlier figure of 38.6% mixed them in and so described a population the hook never receives. Scope is narrow by construction — Bash only, never Read/Grep/Glob, never source, and a non-zero exit passes through whole because a failing build is when every line matters most. Verified that assertion text, `file:line`, the `FAILED` line and the pass/fail summary all survive a compressed failing run.
- **Savings are now measured net of the provider's prompt cache.** Every `upstream_*` column in the ledger was NULL across all 5,414 rows of real traffic, and the cause was structural rather than a bug in one branch: usage arrives inside the response stream, and the streaming path wrote its ledger row before forwarding a single byte, so the columns were hardcoded to None with a comment saying usage was "not available for streaming". Agents stream essentially everything. `memor/proxy/usage.py` now sniffs SSE frames as they pass through to the agent without altering them, reassembling frames across chunk boundaries, and completes the row when the stream ends. Anthropic splits usage across `message_start` and `message_delta`; OpenAI counts cached tokens *inside* `prompt_tokens` where Anthropic reports them separately, so the two are normalized to one shape. `upstream_cache_creation_tokens` is a new column: rewriting a prefix that was being served from cache converts cheap cache reads into full-price writes, so a positive gross saving can be a net loss, and only the write count can show it.
- **`memor hook-worth`** replays the compression hook over your own session transcripts and reports what it saved, including the denominator it used. The figures published for this feature came from a throwaway script, and a number nobody can re-derive is a number nobody can check: two rates in this cycle turned out to describe the wrong population before anyone noticed.
- **`memor service status` reports a proxy running code older than what is installed.** memor is commonly installed editable, so the sources on disk move ahead of a long-running proxy every time the repo changes. Nothing surfaced that: the installed version reported the new number while the socket served the old behaviour, and a feature looked broken for a reason no log explained. `/health` now returns the loaded version, the process start time and a `captures_stream_usage` capability flag, and status compares that start time against the package mtime.

### Fixed
- **`memor install-compress-hook` failed on an editable install with "memor-posttool-compress not found on PATH".** The entry point is declared in `pyproject.toml`, but a pipx environment created before it was added never generated the script, and the error told the user to reinstall without saying that an editable install needs `pipx install --force -e .` to regenerate entry points. The command now works once the environment is refreshed; the underlying gap is that adding an entry point does not retroactively create it in an existing install.
- **README overstated compression by leading with the flattering denominator.** The table quoted 43.3%, which is the rate over payloads the compressor engages, not over tool output as a whole. Across all tool output the figure is **11.7%**, and a whole request comes down by **3.9%**. Both are now shown, with the subset labelled as a subset — the 43.3% figure describes what the compressor does when it acts, and cannot be read as a saving on anyone's bill.

- **A noisy prompt-size band could veto a well-powered result, so the recall panel could never move.** `verdict()` returned `no_effect` whenever the strata disagreed in sign — sound protection against composition, but it weighted every scored band equally. Tool calls per episode have a standard deviation larger than their mean, so a band of 250 episodes cannot resolve a difference below roughly a third. On the real store three of the four bands sat under their own detectable floor (observed 17.0%/-15.9%/-17.8% against floors of 32.0%/30.6%/43.9%), so their signs were coin flips, while the aggregate showed **+22.5% against a 13.5% floor** — detectable, and vetoed by noise. "Not enough data yet" was the wrong explanation: more data would not have changed the rule. Each stratum now records its minimum detectable effect, and only a stratum that clears its own floor gets a vote. Genuine reversals between two significant bands still veto. The verdict on real data moves from `no_effect` to **`saves`**, reporting +22.5% aggregate and +20.3% project-adjusted, with the one powered band (long prompts) at +60.8%.

- **The hook applied a stricter similarity gate than recall itself, and returned nothing.** `DEFAULT_MIN_SIMILARITY` was lowered to -0.05 because these static embeddings score a good match near 0.05, putting a zero floor inside the noise band. The hook resolved its own default with a hardcoded `"0.0"` fallback, so it never followed: every hook-served recall was gated more strictly than every other caller. Measured on the real store, `recall()` returned 6 hits at 0.789 for a genuine prompt while the hook answered *"no relevant memories for project ... yet"* for the same query against the same data. The failure is silent — a user sees an empty dashboard and concludes memory is broken. After the fix the same prompt returns 2,142 characters of context.
- **Project directories containing a space were filed under the wrong name.** Claude encodes path separators as dashes, so `Gesture App` and `Gesture-App` produce an identical directory name. The decoder resolved the ambiguity by walking the filesystem but only ever rejoined tokens with a dash, so `/Users/.../Projects/Gesture App` decoded to `.../Gesture/App` and every transcript was ingested under a project called `App`. On one real day that project received 131 of 203 prompts, every recall returned `no_hits`, and the store held zero artifacts under its real name. Dash is still tried first, so `seo-team` cannot be shadowed by a hypothetical `seo team` directory.

- **The CCR marker promised an original the model had no way to fetch.** The compression path writes `[memor:ccr:<id>]` above a shortened payload, telling the model that full content exists, but nothing on the proxy path declared a tool to retrieve it — `memor_retrieve` lives in a separate MCP server that a user may never have installed. A shortened payload with no way back is exactly the failure the source guard exists to prevent, so this gap is why that guard cannot be lifted. The proxy now declares the tool in the request itself, but only when a marker is actually present: a tool declaration costs tokens on every request and sits in the prefix providers cache, so advertising it universally would be a permanent tax for a case that cannot arise. It is appended last and never reorders the agent's own tools, because tool order is part of the cached prefix and rewriting it would turn cache reads into writes on a workload that is 99.7% cache reads.

- **The "does recall reduce work?" panel could not have detected an effect.** `tool_call_count` was the number of tool_use blocks in a single assistant message, not in a turn. Claude Code delivers each tool result as a record typed `user` -- 92% of `user` records in real transcripts are tool results, not prompts -- so every turn was split at its first tool call. The column could only ever be 0 or 1 (67%/33% across 107,066 rows), which is why the panel's median read 0.0 in both arms and could not move whatever recall did. Counted per real turn, the median is 4 tool calls and the maximum is 87. `is_user_prompt` already existed in `episodes.py` and did this correctly; `turn_metrics.py` never used it.
- **The recall-effect headline was mostly project mix.** The two arms are not drawn from the same projects: plirin is 42% of the recalled arm against 16% of the control, ygo 9% against 28%. Projects differ in how tool-heavy they are, so the pooled comparison partly measured which projects get recall rather than what recall does. On the development machine the naive aggregate read -33.3% where the episode-weighted within-project figure was -6.1% -- five sixths of the headline was composition. `project_adjusted_delta` now computes the difference inside each project and pools it on a common weighting, projects with fewer than 25 episodes per arm are excluded rather than estimated, and the verdict returns `no_effect` when projects disagree on direction, exactly as it already did for prompt-size strata.

- **`scope.kinds` could not retrieve a minority kind.** The dense search sliced results to `k` and filtered by kind afterwards, which asks "of the global top k, which are this kind" rather than "the top k of this kind". On the real store, asking for 3 memories returned 0 while asking for 200 returned 13 — same query, same corpus, so the shortfall was the slice. Distilled memories are 9.3% of artifacts but reached only 3.0% of injected hits (a 0.33x lift, i.e. actively disadvantaged), and any per-kind retrieval lane built to correct that would have silently returned nothing. Filtering now happens before truncation. Tests cover small k, multi-kind selection, ordering, and that the unfiltered path is untouched; they fail on the previous code.

- **Installing the proxy could silently disable memory entirely.** The hook skipped recall for any proxy-enabled agent, on the assumption that the proxy would serve it instead. That assumption is false for Claude Code authenticated with a subscription: `ANTHROPIC_BASE_URL` is honoured for API-key users, and a subscription session talks to Anthropic directly, so the proxy never sees the conversation. The hook stepped aside for a proxy that was not there. On the development machine both the recall and savings ledgers were silent for four days while Claude Code logged thousands of records a day, and nothing surfaced it. The skip is now conditional on the proxy having actually recorded a recall recently, and fails toward injecting: a duplicated recall costs some tokens, a skipped one costs the whole feature.

- **`memor install-compress-hook` crashed with `NameError: shutil`.** The command body called `shutil.which` and `cli.py` never imported it. The whole test suite passed, because the tests invoked the helper underneath the command and never the command itself. `tests/test_no_undefined_names.py` now runs pyflakes over the package, and `tests/test_cli_command_smoke.py` invokes every read-only command through typer's runner.
- **`memor service restart` never checked that the proxy came back.** Agents are configured to send their traffic to localhost, so a proxy that fails to start does not degrade to calling the provider directly — it takes every routed agent offline silently. `install()` now polls `/health` and either confirms the version that answered or prints an error naming `memor uninstall-proxy` as the way out.
- **The test suite wrote fixture rows into the developer's own savings ledger.** The `PostToolUse` tests spawn the hook as a real process and `main()` derives its database path from `Path.home()`, which a subprocess resolves for real no matter what the parent monkeypatched. Thirty-five rows accumulated in a live database and were then read back off the dashboard as genuine traffic. Subprocess tests now point `HOME` at a temporary directory, and an autouse fixture fails any test that grows the real ledger.
- **pytest's own output was not recognised as test output.** Progress lines (`tests/test_x.py .... [ 12%]`) matched no marker, so a 400-line run was classified as prose and passed through whole — the single most common shape of noisy tool output there is. Both the verbose and `-q` forms are now detected, but only when they make up at least 15% of the payload: a bare count-of-three rule reclassified an implementation report quoting four pytest lines among 145 lines of prose, and the crusher deleted 86 lines of explanation. Replaying old against new over 341 real files in this repo: zero classification changes.
- **The dashboard rendered large numbers in the machine's locale**, so 2,343,748 displayed as "23,43,748". Fixed at all eight call sites.
- **The net-of-cache figure was computed across mismatched populations**, subtracting cache overhead observed on a subset of requests from gross savings summed over all of them, which flattered compression. Low usage coverage is now detected and the figure labelled an upper bound.
- **`memor compression-worth` on an empty ledger told users to install the proxy**, with no mention of the hook path they may have just installed, and no hint that the likely cause was Claude Code not yet restarted.

### Changed
- **The cumulative savings curve now says when it last moved.** A running total cannot distinguish "saved nothing today" from "stopped recording weeks ago": both leave the same number on screen. On the development machine it read 2.2M for four days while the proxy was healthy and correctly configured, and the only way to tell which was happening was to query the database by hand. The panel now appends the last day that actually contributed once it is two or more days old, or says there was no proxied traffic in the window at all.

- **The recall sidecar served one prompt at a time.** `_handle_client` awaited `handle_request` directly on the asyncio event loop, but that call is fully blocking — SQLite scans, vector distance, token counting — so a second prompt could not even be accepted until the first finished. Measured through the real socket: one concurrent prompt 116 ms, sixteen 1,488 ms, rising linearly. Recalls now run in a small worker pool: sixteen concurrent prompts fall to 782 ms and thirty-two from 2,955 ms to 1,387 ms. The pool is deliberately four workers, because most of a recall runs under the GIL — a CPU-bound thread in the same interpreter took a 13 ms vector scan to 23 s, while identical load in separate processes left it at 20 ms.

- **The dashboard printed a rejected aggregate beside the words "no cost change".** The cost verdict returns `no_effect` when complexity bands disagree in direction, which on real data read -43%, +4%, -35% and +14% while the blended figure said -40.5%. The panel showed that -40.5% anyway, which is precisely the mix-shift that stratifying exists to stop anyone reading. It now explains that cost moved in different directions across task sizes and withholds the number. The sign was also inverted for the decisive verdicts: `cost_delta_pct` is a saving, so a positive value means the bill went down, and the panel rendered it the other way.

- **JSON compression now truncates long string values, not just oversized arrays.** Reviewing Headroom's approach against this corpus showed where memor's differs: it samples arrays but leaves values alone, and on real payloads 39% of the string mass sits in values over 200 characters — a pull request body, a review comment — inside objects with no oversized array anywhere. Those compressed by 0%. Keys, short values and structure are preserved so the agent can still navigate; diffs, patches and tracebacks are exempt because they are the payload rather than padding. JSON payloads went from 10.6% to 35.4% on a live corpus.
- **JSON compression could make a payload larger.** `json.dumps` defaults to `ensure_ascii=True`, re-encoding every non-ASCII character as a six-byte `\uXXXX` escape; a real payload with fourteen accented characters came back 42 tokens *bigger* than it went in. Output is now UTF-8 and the original is returned whenever the rewrite would not be shorter.

- **Recall's lexical channel no longer searches on words that match most of the corpus.** Profiling the real path put 167 ms of a 296 ms query inside `search_lexical`: terms are OR-combined, and `the` matched 91.4% of a 28,682-artifact store, so BM25 had to rank nearly every document to return eight. Terms above a 50% document-frequency ceiling are now dropped, with the ceiling chosen by sweep — every value from 90% down to 40% returned byte-identical top-8, 30% started changing results. Document frequencies and the corpus size are memoised, which is what makes it a win: uncached, the lookups cost as much as the ranking they saved (76.1 ms before, 74.8 ms with lookups, 60.4 ms memoised). End to end that is 21% off the retrieval path, with identical results on all 11 probe queries including one made entirely of stop words.

- **The README claimed recall was "Sub-15ms"; it is not.** Measured over 2,285 real recalls that returned hits on a live store: median 176 ms, 90th percentile 3.1 s. The ~2 ms figure for the embedding step is accurate and was never the problem — the time is retrieval and ranking over 26,734 active memories. The claim is now the measured distribution.
- **Recall latency is reported as percentiles rather than a mean.** One 135-second outlier dragged the average to 1,254 ms while the median recall took 176 ms, so the dashboard's headline number described nobody's actual wait. Misses are excluded: they return early and would flatter the figure for the wrong reason.

- **The dashboard leads with the rate on compressible payloads, not the blended one.** The blended figure is dominated by conversation history the compressor is designed never to touch, so it reads as compressor failure when what it measures is coverage. Both are shown, side by side, along with coverage itself. On a real ledger that is 7.3% versus 0.8%.
- **Net of cache renders in three distinguishable states** — unmeasured, a floor, or a measurement — because "the provider never told us" and "there were no cache writes" are different claims and only one of them is supportable.
- **The README leads with what was measured rather than what was built**, including that the hook fires on 21.2% of large Bash output with nearly all of the remainder held back by the source guard on purpose. Coverage is capped by safety, which is a property to state rather than a shortfall to hide. Every published figure must now name the population it was measured on, enforced by a test.
- `tokencount` imports tiktoken lazily. The hook runs on every Bash call, and paying ~50ms to conclude that `ls` produced two lines is a cost users pay hundreds of times a day for nothing. Declines now cost 19ms.

## [0.12.0] - 2026-08-06

### Added
- **Jcode support** — jcode is now a first-class agent, though uniquely split across two channels because every jcode hook except `pre_tool` is a detached observer whose stdout is discarded. Hooks therefore drive ingest (`turn_end`, `session_end`, via `memor install-hook --agent jcode`) and MCP serves recall (`memor_recall`, via `memor install-mcp --agent jcode`). A jcode session's working directory is read from its journal sidecar when the session JSON leaves it null, which is what keeps its memories from being filed under "unknown" and leaking across projects. The daemon also scans `~/.jcode/sessions` as a safety net for sessions the hook missed.
- **`memor_recall` MCP tool** — memory search for any agent whose hooks cannot inject context. A miss names the projects that do hold memories rather than dead-ending, because an MCP server's working directory is whatever launched the agent and the default project is routinely wrong.

### Fixed
- **Recall was rejecting genuine matches by hundredths of a point.** The dense channel gated candidates at raw cosine 0.0, on the reasoning that relevant content scores above zero and noise below. These static embeddings have no such margin — a *good* match scores about 0.05, not 0.6 — so the floor sat inside the noise band. It is now -0.05. Replayed over every one of the 3,390 distinct real queries in a live store: queries returning nothing fall from 247 to 202 (7.3% → 6.0%), memories surfaced rise from 7,223 to 7,469 (+3.4%), and eight subjects the store has no history of still return nothing. The effect is largest on short, vague queries, which sit closest to the floor.
- **A git worktree was a separate project.** Project resolution stopped at the first `.git` and used that directory's name, but in a linked worktree `.git` is a file pointing back at the repository. Work done in `repo-feature-x` never surfaced while working in `repo`, and sibling worktrees could not see each other, so one repository splintered into as many memory buckets as it had checkouts. Worktrees now resolve to their repository.
- **Re-ingesting a session corrupted the vector index.** `add_artifacts` used `INSERT OR REPLACE`, which deletes and re-inserts and therefore assigns a *new* rowid; the vec index is keyed by rowid with no foreign key, so each rewrite orphaned the previous embedding. Three writes of four artifacts left twelve vec rows, and a later reused rowid collided with a stale vector, failed the primary key and lost the entire batch. Affected every agent.
- **`memor prune` retired 99.4% of distilled memories.** Deduplication keyed on (project, text) across kinds, but a `memory` is distilled *from* a `session_chunk` and the two carry identical text. The chunk is always older and the pass keeps the earliest copy, so the memory lost every time — 2,442 of 2,457 on a real store, silently downgrading recall from `ok` to `extractive_only`. Deduplication is now within a kind.
- **The daemon burned 90% CPU indefinitely.** Two Kimi sessions carrying attachments could not be parsed (`user_input` arrives as a list of content blocks, not a string), and because a file's state was recorded only after a successful parse they were retried on every 30s poll forever. Each retry re-ran the whole post-ingest pipeline, including a cross-project promotion scan that is O(n²) over every distilled memory and took 35s at this store's size. The parser handles both shapes, failures are recorded so a file is not retried until it changes, the similarity scan is vectorized (35.34s → 0.86s), and the whole-store sweeps run hourly rather than on every cycle that ingested anything.
- **The dashboard took 8–10 seconds to load.** Three endpoints each independently parsed the full transcript corpus — about a gigabyte — and the page requests all three at once, so a cold load did the same work three times concurrently. They now share one cache. Separately, the launchd units filed the dashboard and proxy under `ProcessType=Background`, which caps CPU and throttles disk I/O; both are now `Interactive`. Combined: 8–10s → 2.0s cold.
- **Recalls served over MCP were invisible.** Every per-agent dashboard view reads `recall_log`, and only the hook and proxy paths wrote to it, so an agent served purely over MCP did real work and appeared to do nothing.
- **The dashboard showed the raw `_global` scope name** in both recall tables and the project filter pill. It now renders as a "Global" badge everywhere, as the projects and quality tables already did.
- Quality scores are derived from a verdict ledger rather than incremented counters, which had credited one artifact with 2,180 uses against 40 recalls.

### Changed
- Retrieval diversifies its top-k with Maximal Marginal Relevance, so near-identical chunks no longer stack and spend the budget on one thing said five ways.
- Ingestion filters harness noise (interrupt markers, tool-rejection notices, subagent prompt headers) that a live store had accumulated 615 copies of.
- `memor prune` retires harness noise and cross-session duplicates. Rows are deactivated rather than deleted, so the pass is reversible and ids referenced by recall history stay valid.
- `memor recall-baseline` compares recall across a stamped boundary instead of requiring the store to be wiped.

### Compression work from earlier in the cycle (2026-08-02 to 08-04)

This was stamped 0.12.0 on 4 August but never published, so it reaches users here.

### Fixed
- **Source code was being silently destroyed.** `detect_content_type` classified source as `log`, and the log crusher deletes lines it judges repetitive. Reading `memor/service.py` through the compressor returned 580 of 3,977 tokens with 399 lines gone; `index.html` lost 1,303 lines (97%). The trigger is cheap — `var(--warn)` in CSS matches `\bWARN\b`, and three such lines classify a whole file. This was live in the proxy path, so an agent could receive a mutilated file and edit against content that was never in it. Source is now its own content type and passes through untouched, and truncation markers report the real number of omitted lines instead of claiming "dropped repetitive INFO/DEBUG lines" over a Python file.
- **Content type is now read from the filename** before guessing from bytes. The agent's tool call already carries `input.file_path`; the pipeline discarded it and had no option but to sniff. Sniffing is now reserved for payloads with no file behind them — shell output, grep results, API responses.

### Added
- **Code-aware compression.** AST-boundary skeletonization keeps imports, signatures, decorators, docstrings and module/class-level assignments, eliding only function bodies. The result is re-parsed before return and discarded if it does not parse. Python via stdlib `ast`; Go, TypeScript, TSX, JavaScript and Rust via the optional `code` extra (~4.8 MB, degrades to passthrough without it). Measured: Python 63.7% over 74 files, Go 66% / TypeScript 26% over 398 files, zero parse failures.
- **Compression of older tool payloads** (`compress_older_turns`, default off). The newest read of each file stays byte-exact; stale reads are skeletonized. 78.5% of code payload is re-reads, so the rule reaches most of it.
- **Tool-result provenance** — `extract_all_tool_payloads` correlates `tool_result.tool_use_id` back to the originating `tool_use`, recovering tool name, file path, and per-file recency.
- **Episode-level recall accounting** — `memor recall-worth` and `/api/recall-worth`. An episode is one user prompt through every tool call it triggers. Result on 4,078 episodes: no measurable effect, reported as such rather than hidden.
- **Realized-savings and cost reporting** — `memor compression-worth` reads the ledger; `memor cost-compare` reads the provider's own token usage from transcripts, so prompt-cache re-formation is counted rather than invisible. Both refuse to report an effect unless the direction survives stratification.
- **Compression panel on the dashboard**, leading with whether the feature is actually running. A flag can be true while the installed build predates it; `liveness()` compares intent against the ledger and says so.
- Test-runner output (pytest, go test, jest) and nested JSON arrays now compress; both previously fell through at 0%.

### Changed
- CCR ids are content-addressed (`blake2b`) rather than `uuid4()`, so rewriting a payload that recurs across requests no longer changes the prompt prefix every call and misses the cache every time.

### Removed
- **Cursor subscription wire MITM** — the mitmproxy addon, `cursor-wire-*` commands, `ai.memor.cursor-wire` service unit, `cursor_wire` config keys, and the dashboard Cursor Wire chip are gone. Measurement showed Cursor's Composer traffic never reaches a local proxy (both the Node and Chromium network stacks were covered; only control-plane RPCs appeared), and the exchange that is actually billed — Cursor's servers to the model — never touches the user's machine, so no local savings figure could be verified. Compression for Cursor now runs entirely through the Shell compress hooks, which crush tool output before Cursor ingests it.
- `memor uninstall-proxy --agent cursor` and `memor service uninstall` clean up any leftover wire settings, service unit, and config keys. The wire was built and removed within this same unreleased cycle, so this only affects installs built from source — nothing on PyPI ever shipped it.

#### Also from that cycle
- **Cursor install automation** — `memor install-proxy --agent cursor` enables memory hooks, Shell compress hooks, and the BYOK proxy on `:8421`. Flag: `--yes`.
- **Agent desk dashboard** — Overview plus per-agent panes (Claude, Cursor, Codex, …) with cumulative savings equity curves, recall volume charts, and `/api/agent-desk`.
- Dashboard layout de-densified: status chips + portfolio KPIs on Overview; each agent desk shows focused KPIs and filtered recalls.
- Multi-IDE proxy installs (Cline, OpenCode, Cursor BYOK) and per-agent proxy attribution.

## [0.11.0] - 2026-08-01

### Added
- **Goose + Kimi proxy install** — `memor install-proxy --agent goose|kimi` rewrites provider config, stamps `x-agent` headers, and registers per-agent upstream routing. Goose Desktop providers registered only in `config.yaml` (no `custom_providers/*.json`) are materialized automatically for known providers (`custom_deepseek`, etc.) or via `--upstream-url`.
- **Cursor + Cline + OpenCode proxy install** — `memor install-proxy --agent cursor|cline|opencode` for BYOK / settings-file agents. Cursor and Cline use path-prefixed proxy URLs (`/cursor/v1`, `/cline/v1`) for ledger attribution; OpenCode rewrites `opencode.json` provider `baseURL`.
- **Cursor Shell compression hooks** — `memor install-cursor-compress-hooks` adds a global `preToolUse` hook (matcher `Shell`) that wraps terminal output through local compressors before it enters subscription Composer context.
- **Per-agent proxy savings on dashboard** — ledger entries tagged by agent (`x-agent` header, path prefix, or protocol inference when unambiguous).
- **Runtime fail-open shim** — proxy forwards directly to upstream when compression or inject fails.

### Changed
- **Hook skip when proxied** — proxied agents (claude, codex, goose, kimi, cline, opencode) skip hook inject; memory comes from the proxy path. Cursor and Copilot always inject via hooks (Cursor keeps memory even when its BYOK traffic is proxied).

## [0.10.1] - 2026-08-01

### Docs
- Expanded PyPI package description and keywords (claude-code, cursor, kimi, goose, ai-agents, ai-memory) so installs match the multi-agent + dual-path product.

## [0.10.0] - 2026-08-01

### Added
- **Dual-path context layer** — opt-in local proxy (`memor install-proxy`) compresses latest-turn tool payloads, forwards to Anthropic/OpenAI, and writes a savings ledger. Hooks remain the reliable memory path; proxy inject is best-effort. (#39, #40)
- **Kimi CLI + Goose hooks** — `memor install-hook --agent kimi|goose` with agent-correct response formatting. (#39, #40)
- **Multi-agent ingest** — daemon + `memor backfill` scan Claude Code, Kimi (`wire.jsonl`), and Goose (`sessions.db`). Model providers are not ingest sources. (#39, #40)
- **Proxy savings on the dashboard** — System Status metric cards (proxy/hook/daemon/agents + token savings), content-type breakdown, and CCR-aware ledger. (#39, #40)
- **Offline proxy benchmark** — packaged fixtures + `memor eval-proxy` release gate. (#40)
- **Optional local GGUF distillation** — `memor-cli[llm]` + `MEMOR_LLM_DISTILL=1` (default off; extractive remains the default). (#39)

### Fixed
- Proxy review hardening: valid JSON crush trailer (`_memor_note`), DB-recorded embed dim, Accept stream header parsing, proxy port-in-use warning on service install, packaged eval fixtures. (#40)

### Changed
- Dashboard System Status uses the same metric-card grid as Memory Bank / Agent Breakdown (no more single status blob).

## [0.9.0] - 2026-06-24

### Fixed
- **Cursor agent detection** — Cursor fires a `beforeSubmitPrompt` hook whose payload carries `model`/`cursor_version` and `workspace_roots` (not `cwd`), so every Cursor call was mislabeled `codex` and scoped to `unknown`. Now detected as its own `cursor` agent and scoped via `workspace_roots`, so recalled memories inject into Cursor correctly. (#34)
- **Dashboard** — distinct `cursor` agent badge and breakdown-card color. (#34, #36)

### Changed
- **Retrieval performance** — batched memory quality-score lookup and a KNN-fetch cap, reducing recall latency with no behavior change. (#35)
- **Eval** — optional `temperature` on `OpenAICompatLLM` (default unchanged for production) enables a deterministic, repeatable counterfactual judge. (#36)

### Docs
- Closed the write-side distillation-quality research arc: every hypothesis came back sub-resolution or washed on the temp=0 paired counterfactual — recall is at its practical ceiling on this corpus. (#36)

## [0.1.0] - 2026-06-03

### Added

**Core**
- SQLite + sqlite-vec store with artifact storage, vector search (HNSW, cosine), edge traversal (recursive CTE), and supersede/deactivate
- Pluggable protocols: `Embedder`, `LLM`, `MemoryStore` (all `@runtime_checkable`)
- Core types: `Artifact`, `Scope`, `Hit`, `RetrievalTrace`

**Ingest**
- Claude Code JSONL transcript parser with noise filtering (regex filler detection, skill boilerplate removal, token threshold)
- Markdown/research document parser (splits on headings)
- Recursive project ingestion (`ingest-project` command)

**Retrieval**
- Scope-filtered vector search with recency blending (configurable weight)
- 1-hop edge expansion via recursive CTE
- Full retrieval trace with per-hit score breakdown (sim, recency, edge components)

**Distillation**
- Two-step pipeline: extractive pre-filter (free, local) + LLM abstractive
- Extractive step: TF-IDF scoring + embedding k-means clustering + heuristic signal detection
- 82% reduction in LLM input tokens measured on real data
- Dedup via embedding similarity (0.92 threshold)
- Contradiction handling via supersede (deactivate stale memories)
- LLM-free fallback: `ExtractiveDistiller` stores key chunks directly as memories

**Eval**
- Built-in harness with 4 baselines: no-memory, last-N, naive-RAG, memory (full pipeline)
- Metrics: recall@k, nDCG@k, tokens_sent, token_savings, latency (p50 + p95)
- Edge expansion ablation test
- Contradiction/supersede evaluation
- Counterfactual auto-labeling from real transcripts
- External baseline adapter stubs: Graphiti, claude-mem

**Daemon**
- Auto-ingest: polls `~/.claude/projects/` every 30s for new/modified transcripts
- Auto-distill: extractive fallback when no API key, two-step when LLM available
- State persistence: `ingested.json` + `distilled.json`

**CLI**
- `daemon`, `ingest-project`, `ingest-cc`, `ingest-doc`, `distill`, `query`, `eval`, `build-cases`, `inspector`, `setup`
- npm/bun installable via `memor-ai` package with auto Python venv setup

**Inspector**
- Streamlit UI with 4 tabs: Query (retrieval inspector), Browse (artifact browser), Eval (run + view), Edges (relationship explorer)

**Skill**
- Claude Code recall skill with agent-readable output format

**Embeddings**
- Local: sentence-transformers `bge-small-en-v1.5` (384-dim, offline, free)
- API: OpenAI-compatible embedding endpoint
- Fake: deterministic SHA-256 based (for tests)

**Testing**
- 45 tests across 17 test files
- Covers: types, interfaces, embedders, store, ingest, retrieval, distillation, eval, CLI, skill, daemon
