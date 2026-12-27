<div align="center">

<img src="docs/images/banner.svg" alt="memor: one local memory shared by every AI coding agent, working with Claude Code, Cursor, Codex, Copilot, Kimi and Goose" width="880">

A decision you made in Claude Code is there when you open Cursor tomorrow.
No API key, no cloud, no plugin for the agent to install.

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-1804%20passing-brightgreen.svg)]()
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)]()
[![PyPI](https://img.shields.io/pypi/v/memor-cli.svg)](https://pypi.org/project/memor-cli/)
[![Local first](https://img.shields.io/badge/local--first-no%20API%20key-8a63d2.svg)]()

```bash
pip install memor-cli && memor install-hook
```

<img src="docs/images/dashboard-overview.png" alt="memor dashboard: how many recalls this week matched an agent's work, and the memories behind them, each with the session it came from" width="900">

<sub>The dashboard, with example data.</sub>

</div>

---

## Why this exists

You explain your codebase to Claude Code. Tomorrow you open Cursor and explain
it again. The reasoning from yesterday, why you rejected that library and the
bug you spent an hour cornering, scrolled away with the conversation. It was
never in the repo, so no agent can read it back.

That reasoning is kept in one local store and served back to whichever agent
you happen to open.

Two things, in one install:

1. **Memory.** One store, every tool. Stop re-explaining your own codebase.
2. **Compression.** Crush noisy tool output before it reaches the model. This
   pays for the memory: it removes more tokens than recall injects.

### What makes it different: nothing has to cooperate

Other shared-memory tools need the model to call a `save` tool, or a plugin
written per harness, or they capture your screen. memor reads the transcripts
your agents already write to disk for their own reasons.

The practical consequence: **Goose has contributed 1,256 memories to this
machine's store and has never heard of memor**. No plugin, no MCP registration,
no entry in its config. It contributed by being used.

### How it compares

| | memor | Cloud memory SaaS | Per-agent plugins | Provider compaction |
|---|---|---|---|---|
| Works across different agents | **Yes** | Yes | No, one per harness | No, one vendor |
| Needs the agent to cooperate | **No** | Usually a `save` tool | Yes, install per tool | n/a |
| Your code leaves the machine | **No** | Yes | Varies | Yes |
| Needs its own API key | **No** | Yes | Varies | n/a |
| Compresses tool output | **Yes** | No | Rarely | Conversation only |
| Reports what it cannot prove | **Yes** | Rarely | Rarely | n/a |

That last row is unusual and deliberate. See
[what the compression numbers actually are](#what-the-compression-numbers-actually-are).

**Jump to:** [Quick Start](#quick-start) · [Agent matrix](#agent-matrix) ·
[How it works](#how-it-works-hooks-path) · [Dashboard](#dashboard) ·
[Commands](#commands) · [Architecture](#architecture) · [Security](#security)

One developer's store, as an illustration rather than a benchmark:

| Writes memories | | Reads them back | |
|---|---|---|---|
| `claude_code` | 24,446 | `claude` | 3,635 |
| `jcode` | 1,300 | `cursor` | 427 |
| `goose` | 1,256 | `codex` | 38 |
| `kimi` | 95 | `jcode` | 32 |

Read those totals with a date attached. They are lifetime figures, and a
lifetime total spans every bug it outlived: `codex`'s 38 reads are all from
June, before a fix that taught the proxy which project to search, so they
describe code that no longer runs. `memor doctor` reports the same numbers
windowed against the last behaviour change, which is the honest view.

<img src="docs/images/doctor.svg" alt="memor doctor output showing per-agent read status: which agents are live, quiet or stale, and which statistics predate a fix" width="820">

An agent that stops reading is silent, and silence looks exactly like a quiet
week. `memor doctor` is the one command that tells them apart.

Scope is by **project**, never by agent, so a memory crosses tools by default
rather than by configuration. Note the asymmetry: writing needs only a
transcript on disk, while reading needs an integration, which is why Goose and
Kimi appear as writers and not yet as readers.

### What gets remembered, and what deliberately does not

Memory is built from **sessions**, automatically, because they are a byproduct
nobody else keeps: once a conversation scrolls away, the reasoning in it is gone. Why a
library was rejected, what was tried and abandoned, the correction you made at
4pm. None of that survives in the repo.

It does **not** crawl your codebase, and that is a design choice rather than a
missing feature. A design doc, an ADR, a README are live files the agent can
already read. Copying them into memory creates a stale duplicate of an
authoritative source, and a stale memory is worse than none: it costs tokens
*and* misleads.

For notes that live outside the repo, such as an onboarding brief, an incident
writeup or a decision record in a wiki, point the daemon at the folder and it
keeps them ingested the same way it keeps transcripts:

```bash
memor docs watch ~/notes        # ingested on every poll, like a session store
memor docs list                 # what is watched, and what reached the store
```

Watching is safe because chunk ids are content-hashed: an unchanged file
re-reads to the same rows for free, and a chunk that no longer appears in the
file is retired rather than left to answer from a deleted draft. Nothing is
auto-discovered. `document_dirs` starts empty, because indexing a repo's own
`docs/` duplicates files the agent can already open.

Files whose names announce credentials (`backup-codes`, `recovery_codes`,
`2fa`, `password`, `.env`, `id_rsa`) are skipped entirely rather than
redacted. Redaction matches *structured* secrets (an `sk-` key, a JWT, a PEM
block); a page of 2FA recovery codes is bare digits and passes straight
through, so the decision is made before the file is read.

`memor ingest-doc <file> --project <name>` still exists for a one-shot import,
but it does not notice later edits. Secrets are redacted on the way in, the
same as every other ingest path.

### Is the memory half working? Partly, and it now says so

Compression has always been easy to measure. Memory was not: until recently
there was no answer to the product's own central question.

**The whole-product ledger**, from this machine's store:

```
compression saved   2,453,627 tokens
recall injected     1,146,846 tokens   (what memory costs)
                    ---------
net                 1,306,781 tokens
```

Recall spends 47% of what compression saves. That is the design: compression
funds the memory layer.

Both figures are **tokenizer estimates, not billed measurements**. Memor counts
the payload before and after it rewrites it; no provider invoice confirms the
difference. For the hook path that gap is permanent by construction, since the
payload is shrunk before the agent ever builds a request, so the provider never
saw the original. Proxy traffic *can* be grounded, because the provider reports
usage per request, and `memor compression-worth` says which of the two a given
figure rests on rather than blending them.

**To measure instead of estimate**, hold out a share of payloads at random and
compare the provider's own billed tokens between the two arms:

```bash
export MEMOR_HOLDOUT_FRACTION=0.1   # off by default
```

Randomization is per payload, not per session. Session-level holdout is the
obvious design and it does not work here: session sizes on this store vary 53x
(CV 1.42), which needs roughly 790 sessions per arm to detect a 20% effect.
Comparing the same kind of payload within a conversation brings that to about
57 requests per arm. The holdout share is the savings deliberately given up to
learn whether the rest are real.

**Do recalled memories reach the work?** `memor eval-recall` answers that from
sessions you already have, with nothing withheld and no model called. It looks
for details an agent could only have got from a memory (a path, a function name
or a flag that appears nowhere earlier in the session) and counts how often the
agent used one before seeing it anywhere else. Agents also produce such details
unaided, so each delivered memory is compared with the one ranked next that was
*not* delivered, and prompts that got no recall show how much of the gap is just
better ranking. It also runs the dashboard's "matched" test on memories nobody
was given, which is that count's false-alarm rate. It reads Claude Code
transcripts, cannot judge a memory that names nothing specific, and says nothing
about cost. The default output is figures only, so it is safe to share.

**Whether it saves effort is measured the way compression is.** The ledger above counts recall only as a
cost, because its benefit, the exploration it prevents, had no defensible
number. `memor recall-worth` compares episodes with and without recall, but
recall fires on the prompts it matches, so that comparison can only bound the
effect. A recall holdout withholds memories from a random share of the prompts
recall *did* match:

```bash
memor recall-holdout 0.1   # off by default; `memor recall-holdout 0` stops it
```

The setting lives in `~/.memor/config.json`, which the hook sidecar and the
proxy service both read on every recall, so it takes effect on the next prompt
with no restart, however the agent or service was launched.
`MEMOR_RECALL_HOLDOUT_FRACTION` overrides it for a single shell.

Both arms are matched prompts, so the difference in billed cost per episode is
recall's effect, net of what it injected. `recall-worth` reports it in a
MEASURED section with its detectable floor, says how many episodes per arm
would resolve a 20% effect, and only then adds recall's benefit to the
whole-product ledger, marked as extrapolated. Withheld recalls are kept out of
`recall_log`, so hit rates, the injection total and recall grading still
describe memories that reached a model. Episode cost varies far more than
payload size, so expect this to take weeks of use, not days.

Cost cannot say whether the work was right, so the same section also compares
how often your next prompt pushed back ("didn't we decide…", "I thought we…")
after an episode with recall and after one without. That is the failure memory
exists to prevent: re-explaining what was already settled. A correction is
what memor's detector reads in your next prompt, and since the arms were
assigned at random its misreads fall on both alike. The verdict is sized to
detect recall halving the correction rate. Corrections are rare, so this needs
more episodes than cost does, and the report says how many.

**Cross-tool recall is now graded.** Until 2026-08-23 the feedback loop ran for
Claude only, so every cross-tool recall was served and never judged. The one
capability memor exists for was the one it could not measure. All four agents
are now read. The dashboard shows the reader × writer matrix at
`/api/cross-tool`, with cross-tool and same-tool kept apart because blending
them hides the comparison that matters.

| | state on this machine |
|---|---|
| Same-tool recalls | **170 of 170 judged** used |
| Cross-tool recalls | **37 awaiting a verdict** |

The cross-tool column fills in as each agent's next session is ingested. It
reads *"not yet graded"* rather than 0%, because "nothing has been judged" and
"judged and useless" are different facts.

**Two caveats worth stating.** The 170 judged verdicts are 0.5% of a
34,039-artifact store, so every claim about memory quality rests on a thin
sample. And the rejection detector was blind until 2026-08-23. It matched
phrases like *"that's incorrect"* while real users push back by asking *"didn't
we already fix that?"*, so scores recorded before then counted hits with no
misses.

### What the compression numbers actually are

Compression is easy to verify and therefore easy to falsify, so these are measured on real traffic rather than favourable fixtures:

| Measurement | Result | Measured on | Reproduce |
|---|---|---|---|
| Compression on tool output | **11.7%** saved | all tool output across 6 large real sessions | `memor request-anatomy` |
| ...on the payloads it engages | **43.3%** saved | the subset it does not decline, same 6 sessions | `memor request-anatomy` |
| Answer-critical retention | **96.2%** kept | 132 grounded cases from real edits | `memor eval-retention` |
| ...against truncation at a comparable budget | **50.3%** kept | the same 132 cases | `memor eval-retention` |
| Retrieval accuracy | **95.0%** any-hit, 86.7% all-gold | LongMemEval_S, n=120, see the caveat below | `memor eval-longmemeval` |
| Tool-output compression, when it fires | **47.7%** saved | 70 of 291 large Bash results, 60 sessions | `memor hook-worth` |
| ...across all Bash output | **11.1%** saved | the same 291 results (24.1% coverage) | `memor hook-worth` |
| Proxy, blended over all traffic | **0.8%** | 5,414 real proxied requests | dashboard |

**Why the blended figure is small, and why that is arithmetic rather than a
weak compressor.** A coding-agent request is mostly things memor must not touch:

| Slice of a request | Share | Why |
|---|---|---|
| Tool-use arguments | **42.7%** | the code being written; eliding it corrupts edits |
| Tool results | **33.0%** | the only slice memor rewrites |
| Conversation text | **23.9%** | rewriting it re-forms the provider's cached prefix |
| Images | 0.4% | billed by dimensions, not bytes |

At 11.7% across all tool output, a whole request comes down by **3.9%**. Even
at the 43.3% rate achieved on payloads the compressor engages, the ceiling for a
whole request is 14.3%, and that higher figure describes a subset, not your
bill.
Any product claiming more than that on this shape of traffic is measuring a
different denominator, typically log-heavy or document-heavy workloads where
tool output is most of the request. `memor request-anatomy` prints this
breakdown for your own sessions.

**Every figure says what it rests on.** `memor compression-worth` separates what
a provider could confirm from what only memor's tokenizer counted, and refuses
to print a comparison drawn from the wrong requests:

<img src="docs/images/compression-worth.svg" alt="memor compression-worth output separating realized savings from figures no invoice can confirm" width="700">

Most tools report the largest number they can compute. This one reports the
number it can defend, and names the gap where it cannot.

> **What LongMemEval does and does not show.** It scores whether retrieval
> surfaced the right session, not whether the agent then answered correctly, and
> its content is conversational personal-assistant memory rather than coding
> work. It is evidence the retriever functions; it is not evidence that memor
> makes a coding agent better. The honest end-to-end number is worse and is
> published in the changelog: a counterfactual win rate that read 63.8% before
> the harness was corrected to call production `recall()`, and 8.6% after.
>
> No harness here runs an agent at a task and checks whether it succeeded, so
> memor cannot currently claim it makes agents more effective, in either
> direction. `docs/plans/2026-09-06-task-outcome-benchmark-design.md` sets out
> what such a benchmark would have to look like and why SWE-bench cannot be
> borrowed for it: its instances carry no prior session history, so a memory
> layer has nothing to remember and scores as baseline by construction.

> Beware the image trap. A base64 screenshot tokenises as a vast string. A
> 161 KB PNG counts as 113,367 tokens if you feed the encoded text to a
> tokenizer, but providers bill an image by its dimensions. Counting the base64
> put images at 31% of a session and made them look like the biggest prize
> available; they are 0.4%. If an estimate implies more tokens than the provider
> ever billed, the estimate is wrong.

**Coverage is capped by safety, on purpose.** The hook fires on 21.9% of large
Bash results. Nearly all of the rest is held back by the source guard: output
that is source code, most often a heredoc or a `cat`, and an agent editing
against a mutilated read is a worse outcome than any token saving is worth.
Pushing coverage higher means weakening that guard.

Read and Glob results are never touched at all and are excluded from these
figures rather than counted as missed coverage: a read feeds edits directly, so
the hook declines it by design rather than by failure. Grep (content mode) and
MCP results are rewritten only losslessly and are reported in their own section
of `memor hook-worth`, never folded into the Bash figures above.

None of these are numbers you have to take on trust. `memor hook-worth` replays
the hook over your own sessions and prints the same breakdown, including the
denominator it used.

**Savings are reported net of the provider's prompt cache.** Rewriting a payload
that was being served from cache turns cheap cache reads into full-price cache
writes, so a gross saving can be a net loss. Memor reads usage out of the
response stream and prices cache writes against reads; where the provider never
reported usage it says *unmeasured* rather than assuming zero.

> Usage arrives inside the response stream, so a proxy that has been running
> since before this landed reports nothing. `memor service status` says so
> explicitly when the running process is older than the installed code, and
> `memor service restart` fixes it.

---

## Quick Start

```bash
# Install globally (recommended)
pipx install memor-cli

# Install the hook + download embedding model (~60MB)
memor install-hook                  # interactive, pick an agent
memor install-hook --agent kimi     # or pass directly (claude, codex, copilot, kimi, goose, jcode)

# Compress noisy tool output before it reaches the model (Claude Code)
memor install-compress-hook         # restart Claude Code afterwards

# Start as a background service (macOS/Linux)
memor service install

# Or run in the foreground
memor daemon
```

That's it. Every prompt now gets automatic context recall, and noisy command
output is crushed before it reaches the model. Check what that was worth on your
own traffic at any time:

```bash
memor compression-worth             # realized savings, coverage, and net of cache
memor doctor                        # is each wired agent still reading memory?
```

`memor service install` also starts the dashboard as a background service, so it's already live at http://localhost:8420 (and is recycled whenever you stop/restart/uninstall the service). To run it in the foreground instead:

```bash
memor dashboard
# Opens http://localhost:8420
```

> **Alternative install:** `pip install memor-cli` works too. Just make sure `~/.local/bin` is on your PATH so the `memor` command is available.

### Optional: Token savings proxy

Two independent compression paths, usable together or alone.

**Tool-output compression (Claude Code, no proxy):**

```bash
memor install-compress-hook          # PostToolUse; restart Claude Code after
```

This crushes Bash output *before* it enters the transcript, which is where the
compressible bulk actually is. Measured on this repo's own test suite, a
`pytest -v` run goes from 1,975 to 222 tokens (88.8%) with the pass/fail summary
and every failure diagnostic intact. Because the payload is shrunk on the way
in, no already-cached prompt prefix is rewritten, so there is no cache
re-formation cost to weigh against the saving.

Scope is deliberately narrow. Bash output is compressed; file reads and source
code are never rewritten, and a command that exits non-zero passes through
whole, because a failing build is when every line matters most. Two other kinds
of output are rewritten, but only losslessly:

- **Grep in content mode:** the repeated path is folded off each line; every
  match and line number is kept. (Claude Code refuses an edit to a file the
  agent has not read, so edits are made against the read, not the grep.)
- **MCP tool results:** JSON formatting whitespace is removed and nothing else,
  so a server that already returns compact JSON is left alone.

Log compression also reads your latest prompt from the transcript, with the
command that produced the output, and keeps lines naming a word from them that
picks out only a few lines: "did a config change break this?" keeps the
`config ... changed` line that keyword rules drop. It cannot recover a cause
your question does not name. This happens only here, at write time: a proxy
rewrite that depended on the latest prompt would change already-cached history.

Savings land in the same ledger the dashboard reads. If you installed the hook
before this change, re-run `memor install-compress-hook` so it also matches
Grep and MCP tools.

**Full request compression (proxy):**

Memory works out of the box via hooks. To also compress tool payloads and track token savings:

```bash
memor install-proxy --agent claude   # or: codex, goose, kimi, cursor, cline, opencode
```

This points your agent at a local proxy on `127.0.0.1:8421`, compresses tool payloads before they reach the provider, and logs savings to the dashboard. For proxied agents, hooks skip inject and **recall is served by the proxy instead**; Cursor and Copilot always use hooks only.

A proxy is handed an HTTP request and nothing else, with no working directory, so it works out which project a request belongs to by reading the request itself: the working directory the agent states in its system prompt, and failing that the git root shared by the absolute file paths its tool calls name. If neither yields a real repository, recall falls back to global memories rather than guessing at a project.

`memor service restart` (e.g. after `pipx upgrade`) keeps the proxy running when it was opted in. If the proxy fails its health check on install, Memor restores your agent’s original API URLs so calls are not left pointing at a dead localhost port. `memor service stop` warns while agents still point at the proxy; `memor service uninstall` restores direct API configs for proxy-enabled agents.

To revert: `memor uninstall-proxy --agent claude`

> **Codex support is experimental.** Current Codex CLI speaks only the OpenAI Responses API (`/v1/responses`), which the proxy now serves alongside Chat Completions (`/v1/chat/completions`): tool outputs are compressed, usage is recorded from the stream, and recall extends a fresh user turn. The request shapes are tested from recorded fixtures, not yet against a live Codex session. `memor_retrieve` reaches Codex through the MCP server `memor install-proxy --agent codex` registers, not through the proxy. Memory via hooks is unaffected. Track it in [#26](https://github.com/bnimit/memor-ai/issues/26).

### Optional: Full Cursor install (recommended)

**Memory alone** still only needs `memor install-hook` (Claude covers Cursor), and
Cursor's own sessions are ingested from its local composer store whether or not
anything is installed. For token savings on Cursor, one command enables the full
stack:

```bash
memor install-proxy --agent cursor
```

That flow:

1. Explains what will be installed, then asks you to confirm  
2. Installs memory hooks (if missing) + Shell compress hooks + BYOK on `:8421`  

Flags: `--yes` to accept without prompting.

```bash
memor uninstall-proxy --agent cursor   # restore original settings
memor service restart                  # recycle services after an upgrade
```

Compression reaches Cursor through the **Shell compress hooks**, which crush terminal
and tool output before Cursor ingests it. Subscription Composer traffic is not
intercepted. See [Why no Composer interception](#why-no-composer-interception).

---

## Dual-Path Architecture

Memor runs two complementary local paths. Combine them or use either alone:

```
                         ┌──────────────────────────────────────┐
                         │        Memor (localhost)             │
                         │  daemon · hooks · proxy · dashboard  │
                         └──────────────────┬───────────────────┘
                                            │
              ┌─────────────────────────────┼─────────────────────────────┐
              ▼                             ▼                             ▼
       Path A: Hooks                 Path B: Proxy                 Shared store
       (memory, all agents)          (memory + savings)            SQLite + vec
              │                             │                      + FTS + ledger
              │ recall inject               │ recall inject +
              │ always on after             │ compress tool payloads;
              │ install-hook                │ forward; CCR originals
              ▼                             ▼
       Claude · Cursor · Codex         Anthropic / OpenAI
       Copilot · Kimi · Goose          (your existing credentials)
       Jcode (ingest + MCP)
              ▲
              │
       Daemon ingests sessions ── Claude ~/.claude/projects/
                                  Codex  ~/.codex/sessions/
                                  Cursor Cursor composer store (SQLite)
                                  Kimi   ~/.kimi-code/sessions/
                                  Goose  ~/.local/share/goose/...
                                  Jcode  ~/.jcode/sessions/
                                  Docs   watched folders (memor docs watch)
```

| Path | Purpose | Default |
|------|---------|---------|
| **Hooks** | Shared memory recall across all agents | On after `memor install-hook` |
| **Proxy** | Recall + compress tool payloads; ledger token savings | Opt-in via `memor install-proxy` |

**Memory is fire-and-forget.** Install hooks once, every prompt gets relevant context. **Proxy is opt-in**, for Claude Code, Codex, Goose, and Kimi when you want measurable token savings on top. Proxied agents skip hook inject and are served recall by the proxy instead; Cursor and Copilot always use hooks. The proxy forwards your existing Anthropic/OpenAI credentials; Memor does not require its own API key.

Both paths write to the same recall ledger, including recalls that return nothing. A retrieval that found no match is the only direct evidence that retrieval was asked a question it could not answer, so it is recorded rather than discarded.

---

## How It Works (hooks path)

```
  You type a prompt
  (Claude · Cursor · Codex · Copilot · Kimi · Goose · Jcode)
      |
      v
  Hook fires, auto-detects which agent
      |
      v
  Embed query locally (model2vec, ~2ms)
      |
      v
  Hybrid retrieval: dense vectors + lexical BM25, fused (RRF)
      |
      v
  Relevance gate drops off-topic matches (inject nothing if nothing fits)
      |
      v
  Rank: similarity + recency + kind weight + quality
      |
      v
  Inject relevant context into prompt
      |
      v
  Your agent sees past decisions, bugfixes,
  architecture choices, without you re-explaining
```

### Agent matrix

| Agent | Memory (hooks) | Proxy / savings |
|-------|----------------|-----------------|
| **Claude Code** | Yes | Yes, `memor install-proxy --agent claude` |
| **Codex CLI** | Yes | Experimental, `memor install-proxy --agent codex` (Responses and Chat Completions) |
| **Cursor** | Yes, own ingest, plus hooks | BYOK proxy + Shell compress hooks |
| **Copilot CLI** | Yes | No, hooks only |
| **Kimi** (Kimi Code and the older kimi-cli) | Yes | Yes, `memor install-proxy --agent kimi` |
| **Goose** | Yes | Yes, `memor install-proxy --agent goose` (auto-detects common Desktop custom providers like `custom_deepseek`; use `--upstream-url` if yours is custom) |
| **Jcode** | Ingest via hooks; recall via MCP, `memor install-hook --agent jcode` then `memor install-mcp --agent jcode` | Yes, via a `PATH` shim, see [Jcode compression](#jcode-compression) |
| **Cline** | On request, `memor install-mcp --agent cline` | Yes, `memor install-proxy --agent cline` |
| **OpenCode** | On request, `memor install-mcp --agent opencode` | Yes, `memor install-proxy --agent opencode` |

### Jcode compression

Jcode has no hook that can rewrite tool output. `post_tool` is a detached
observer whose stdout is discarded, and it ignores `ANTHROPIC_BASE_URL` when
the credential is OAuth, so neither of memor's usual paths reaches it.

What does reach it is the shell. Jcode's bash tool resolves `bash` through
`PATH`, so a shim earlier on `PATH` sees tool output before jcode stores it,
with the official binary untouched and still upgradable:

```bash
mkdir -p ~/.memor/shim
cp docs/jcode-patch/memor-jcode-shim.sh ~/.memor/shim/bash
cp docs/jcode-patch/memor-jcode-filter.{sh,py} ~/.memor/shim/
chmod +x ~/.memor/shim/bash ~/.memor/shim/memor-jcode-filter.sh
PATH="$HOME/.memor/shim:$PATH" jcode
```

Measured on stock `jcode v0.79.1`, reading the stored transcript: a 400-line
build log lands as 17,136 characters without the shim and 370 with it. Set
`MEMOR_SHIM_OFF=1` to disable it without editing `PATH`.

The shim is byte-exact for everything else: `seq`, `echo`, `printf` without a
trailing newline and a full source file all hash identically to real bash, and
exit codes and stderr pass through. Only `bash -c` and `bash -lc` are
intercepted, so interactive and login shells are untouched, and if memor is
not importable it execs the real shell unchanged.

`docs/jcode-patch/` also carries a patch adding a proper mutating `post_tool`
hook to jcode, for anyone willing to build from source. The shim exists because
running a fork means giving up upstream upgrades.

### Opening a recalled memory

A recalled memory is an excerpt, and a distilled one gives the conclusion
without the reasoning. Each ends in a `ref`, for example
`ref: 9f2c41ab:57`. Agents with memor's MCP server can pass it to `memor_get`,
which returns the full text, whether it has since been replaced or disputed,
and the messages around it in the original session. Only what memor stored can
be shown: messages, not tool output.

### MCP tools for every agent

Hooks push memories in at the start of a prompt. The MCP server lets the model
search (`memor_recall`), open (`memor_get`) and browse by session
(`memor_sessions`) itself, part-way through a task. It needs no proxy:

```bash
memor install-mcp --all              # every agent found on this machine
memor install-mcp --agent opencode   # or just one
memor uninstall-mcp --all            # take it out again
```

| Agent | File |
|-------|------|
| `claude` | `~/.claude.json` |
| `codex` | `~/.codex/config.toml` |
| `cursor` | `~/.cursor/mcp.json` |
| `copilot` | `~/.copilot/mcp-config.json` |
| `kimi` | `~/.kimi-code/mcp.json`, and `~/.kimi/mcp.json` for the older kimi-cli |
| `goose` | `~/.config/goose/config.yaml` |
| `jcode` | `~/.jcode/mcp.json` |
| `cline` | `~/.cline/data/settings/cline_mcp_settings.json`, and the VS Code or Cursor extension's own file |
| `opencode` | `~/.config/opencode/opencode.json` |

Your other servers are left alone, and a file memor cannot rewrite safely (one
with comments, say) is reported and not touched. Removing the proxy leaves a
registration made this way in place.

### Browsing sessions

Recall finds passages about a topic. `memor_sessions`, or `memor sessions` in a
terminal, answers what it cannot:

```bash
memor sessions --project app --since 7d      # which sessions there were
memor sessions 9f2c41ab                      # what one was about and how it ended
memor sessions 9f2c41ab --find "retry_guard" # where an exact string was said
```

The digest is made of the session's own messages and the memories distilled
from it, so it needs no model.

### Better ranking for searches the agent asks for

```bash
pip install "memor-cli[rerank]" && memor setup-model
```

`memor_recall` then reads 30 candidates against the question with a small local
model (23 MB) before answering. On 120 LongMemEval questions kept aside from
the choice of model, five results held every session the answer needed 87% of
the time, up from 80%, and an answering message was in the first three for 83%,
up from 76%. It took 1.4 seconds on one CPU core. The per-prompt hook never
does this, because it would hold up every prompt. `MEMOR_RERANK=0` turns it off.

### Checking that an agent has loaded memor

`memor doctor` asks Claude Code, Codex, Copilot, Goose and OpenCode, through
their own commands, whether memor's tools are loaded, and asks Codex whether
you have approved the hook. Kimi, Cline, Cursor and Jcode have no way to be
asked, so for those it starts memor's server and checks that it answers. This
takes a few seconds; `--no-ask` skips it.

### Adding an agent memor does not know

**Its sessions**, from any language: write them as `.jsonl` files anywhere under
`~/.memor/turns/`, one line per turn, and the daemon reads them.

```json
{"session_id": "b3f2e0c4", "turn_uuid": "t-1", "seq": 0, "role": "user", "ts": "2026-09-18T09:41:07Z", "harness": "myagent", "cwd": "/home/me/app", "blocks": [{"block_type": "text", "text": "why does the build fail on arm64?"}]}
```

This is [funes's format](https://github.com/huggingface/funes/blob/main/docs/funes-jsonl.md),
so a converter written for funes works here too; a link to the folder it writes
to is enough. `memor check-turns FILE` reports lines that cannot be read. Leave
out agents memor already reads itself, or their sessions are stored twice.

**Its MCP tools**: register the command `memor-retrieve-mcp`, with
`MEMOR_HOOK_AGENT` set to the agent's name.

**Support in `install-hook`, `install-mcp` and `doctor`**: publish a Python
package with an `Agent` as an entry point in the group `memor.agents`. Each
built-in agent is one such description, in `memor/agents/`. The proxy is the
exception: which agents it can serve is still fixed inside memor.

### Hook install details

| Agent | Hook protocol | Config location | Install |
|---|---|---|---|
| **Claude Code** | `UserPromptSubmit` + `additionalContext` | `~/.claude/settings.json` | `memor install-hook --agent claude` |
| **Codex CLI** | `UserPromptSubmit` + `additionalContext` | `~/.codex/hooks.json`, then approve it with `/hooks` in Codex | `memor install-hook --agent codex` |
| **Copilot CLI** | `userPromptSubmitted` + `additionalContext` | `~/.copilot/hooks/memor.json` | `memor install-hook --agent copilot` |
| **Cursor** | `beforeSubmitPrompt` + `additionalContext` | `~/.claude/settings.json` (loaded as Claude user hooks) | automatic, covered by the Claude install |
| **Kimi** | `UserPromptSubmit` + plain-text context | `~/.kimi-code/config.toml`, and `~/.kimi/config.toml` for the older kimi-cli | `memor install-hook --agent kimi` |
| **Goose** | `UserPromptSubmit` + `additionalContext` | `~/.agents/plugins/memor/` | `memor install-hook --agent goose` |
| **Jcode** | `turn_end` / `session_end` (ingest only, jcode hooks are observers and cannot inject) | `~/.jcode/config.toml` | `memor install-hook --agent jcode` |

A single `memor-hook` binary auto-detects which agent is calling it, so no separate entry points are needed. Kimi and Goose installs stamp `MEMOR_HOOK_AGENT` so Claude-shaped payloads stay correctly labeled. Cursor loads the same Claude user hooks, so installing for Claude Code covers Cursor too. When an agent is proxied, its hook skips inject and memory comes from the proxy path; Cursor and Copilot always inject via hooks. The dashboard tracks recalls per agent so you can see usage across all your environments.

> **Goose note:** Memory inject needs a Goose build with advise-tier `additionalContext` support. DeepSeek (or any other provider) is configured inside Goose. Memor talks to Goose's hooks, not to the model provider.

> **Jcode note:** Jcode is the one agent whose read and write paths are split, because every jcode hook except `pre_tool` is a detached observer: it fires and forgets, and its stdout is discarded. That makes hooks an excellent *ingest* trigger, since `turn_end` carries the session id and cwd and a slow ingest can never delay your turn, but it leaves no channel to inject memories into a prompt. Recall is therefore served by MCP, as a `memor_recall` tool the model calls for itself:
>
> ```bash
> memor install-hook --agent jcode   # writes: jcode work becomes memory
> memor install-mcp  --agent jcode   # reads: memor_recall and memor_get tools
> ```
>
> Restart jcode afterwards so it loads the MCP server. Pass `project=` explicitly when calling `memor_recall`: the MCP server's working directory is whatever launched the agent, so the default is often not the project you are in. A miss names the projects that do have memories.

> **Note:** Cloud-hosted agents (Codex cloud, Copilot cloud agent) run in remote sandboxes and cannot reach local hooks. MCP server support for sandboxed agents is planned ([#26](https://github.com/bnimit/memor-ai/issues/26)).

**Background processes** (supervised by `memor service install`):

1. **Daemon.** Polls local agent session stores (Claude Code `~/.claude/projects/`, Kimi `~/.kimi-code/sessions/` and the older `~/.kimi/sessions/`, Goose `~/.local/share/goose/sessions/sessions.db`), embeds chunks, runs distillation, analyzes feedback (Claude), promotes cross-project patterns to global scope, compacts duplicates, auto-compacts the vector index when bloated, tracks session-level token usage. Model providers are not ingest sources; only the agent that owns the session. All local. Use `memor backfill` for a one-shot ingest of past sessions.
2. **Hook.** Fires on every prompt, recalls relevant memories, injects them as context. Works across Claude Code, Cursor, Codex, Copilot, Kimi, and Goose. Measured on 2,285 real recalls that returned hits: median 176 ms, 90th percentile 3.1 s. The tail was concurrent prompts queueing behind one another in the sidecar, now fixed; the ledger figure still includes recalls served before that. A single recall is ~120 ms. A recall that finds nothing returns in about 214 ms, because the relevance gate rejects before the lexical channel runs. The embedding itself is well under a millisecond; the time is retrieval and ranking over a store this size.
3. **Proxy** (optional). Intercepts Anthropic/OpenAI API calls on `127.0.0.1:8421`, serves recall, compresses tool payloads, forwards to your provider, and writes savings and recall ledgers. Started automatically by `memor install-proxy`.

**No Memor API key required.** Embeddings and compressors run locally. The proxy forwards your existing Anthropic/OpenAI credentials, and keys are never stored. Vectors stored in [sqlite-vec](https://github.com/asg017/sqlite-vec). Everything runs on your machine.

---

## Hybrid Retrieval

Memor retrieves over two channels and fuses them, so it catches both semantic matches and exact terms:

- **Dense.** Local vector similarity (model2vec) for semantic recall.
- **Lexical.** SQLite FTS5 / BM25 over the raw text, to recover exact identifiers, error strings, and API names that static embeddings blur together.

The two rankings are combined with **Reciprocal Rank Fusion (RRF)**. A **relevance gate** drops anti-correlated (off-topic) candidates *before* ranking, so an unrelated prompt injects nothing rather than the least-bad guess. The lexical channel only activates when the dense channel finds the query on-topic, preventing generic words from pulling in noise.

> Tunable via `MEMOR_MIN_SIMILARITY` (relevance floor, default 0.0) and `MEMOR_MAX_TOKENS` (injection budget, default 1500).

## Scoring

Surviving candidates are ranked by four signals:

| Signal | Weight | How it works |
|---|---|---|
| **Semantic similarity** | 50% | Dense + lexical relevance, fused via RRF |
| **Recency** | 25% | Exponential decay with 14-day half-life, recent decisions rank higher |
| **Kind weight** | 15% | Distilled memories (1.3x) rank above raw session chunks (1.0x) |
| **Quality** | 10% | Bayesian score from implicit feedback, bounded to `[0, 1]`, memories the agent actually uses rank higher |

This means a relevant decision from yesterday beats a vaguely-related chunk from a month ago, even if the raw embedding similarity is similar.

Every term is normalized to `[0, 1]` and the weights sum to 1.0, so no single signal can outweigh the rest. That matters more than it sounds: quality is derived from counters, and if those counters go wrong an unbounded quality term stops being a tie-breaker and silently becomes the entire ranking. Scores are clamped on write, on read, and again at the point of use, and counts that violate their own invariant, such as an artifact used more often than it was recalled, fall back to the neutral prior instead of producing a number from corrupt input.

### Feedback Loop

Memor tracks whether recalled memories actually get used by the agent, and whether they actively hurt. After each session, the daemon analyzes the transcript in both directions:

- **Positive signal.** N-gram overlap or semantic similarity between recalled content and the agent's response. Memories that consistently prove useful get quality boosts.
- **Negative signal.** User rejection ("no that's wrong", "we switched to X") or assistant contradiction ("however, looking at the current code, we actually use Y"). Memories that get corrected receive a quality penalty, making them less likely to be recalled next time.

The quality formula is Bayesian: `(uses - negatives + 1) / (recalls + 2)`, clamped to `[0, 1]`. One correction weighs as much as one positive use, so harmful memories drop fast. Memories never recalled in 30+ days get automatically deactivated. Near-duplicate memories are compacted into one.

> **This is an estimate.** Each verdict belongs to the recall that served the memory and is judged only on what was written after it, but "used" means the words or the meaning overlapped, not that the memory was the reason. The dashboard labels it that way, and hides the quality table if its counts ever contradict each other.

---

## What Gets Stored

| Kind | Source | Description |
|---|---|---|
| `session_chunk` | Daemon auto-ingest | Filtered turns from Claude / Kimi / Goose sessions |
| `memory` | Extractive distillation | Key decisions, patterns, bugfixes per session |

Memories are automatically classified as `decision`, `bugfix`, `lesson`, `snippet`, or generic `extract` based on content patterns. The daemon runs a signal filter that keeps decisions, bugfixes, lessons, and code rationale while skipping noise (tool calls, file listings, boilerplate).

---

## Global Memories

Some patterns aren't project-specific; they're yours. "Always use type hints." "Structure FastAPI apps with a `routes/` directory." "Prefer composition over inheritance."

Memor detects these automatically. When the same pattern appears in **3 or more projects** (measured by embedding similarity), the daemon promotes it to a `_global` scope:

- **Global memories are recalled everywhere.** They show up in every project's search results alongside project-specific memories.
- **Source duplicates are deactivated.** The per-project copies get superseded by the single global version, reducing clutter.
- **No manual tagging.** Promotion is fully automatic, based on cross-project clustering.

This means your coding habits and preferences follow you into new projects from the first prompt, without you having to re-explain anything.

---

## Dashboard

```bash
memor dashboard
```

Opens on how often a recalled memory matched what an agent went on to write. A match is similar wording, not proof that the memory helped, and the page links to what has been measured. Everything is served from your machine and nothing is requested from any other host.

- **Overview.** How many recalls this week matched an agent's work, the latest of those moments (what was asked, what was remembered, which session it came from), the tokens left over after paying for memory itself, and what was learned this week
- **Memories.** Every memory as one readable line, with its project, the agent it came from and how often it has been used, plus which ones earn their place and a graph tracing each back to its session
- **Evidence.** Service status, lifetime tokens saved with a dollar estimate priced per model, savings by day / week / month and by model, compression, whether recall reduces work, and recent recalls
- **Agents.** Which agents read memory, how long any has been silent, what each one saved, whether memory carries between them, and a page for each (Claude, Cursor, Codex, Copilot, Kimi, Goose, jcode)
- **Pricing.** Each saving is priced at its model's first-party list input rate (Claude models are built in, checked against Anthropic's price list on 27 December 2026). Only input counts, because memor shortens prompts, not answers. Models memor has no price for, including any newer than this list, use the flat rate you set on Evidence; add or correct rates in `~/.memor/config.json`:

  ```json
  {"model_prices": {"gpt-5.5": {"input": 1.25, "cache_read": 0.125}}}
  ```

  The figure is an estimate, not an invoice: Bedrock, Vertex and Foundry price differently, most resends of a saved token are cache reads (shown as the lower bound), and on a subscription plan saved tokens are headroom, not a lower bill. Savings recorded before models were tracked carry none and are priced at the flat rate.
- **Colours.** Evergreen by default; Daylight, a light version, is one click away in the footer

<img src="docs/images/dashboard-evidence.png" alt="memor's Evidence page: service status, lifetime tokens saved with a dollar estimate, the share saved over the last 30 days, and savings building up day by day" width="900">

<sub>The Evidence page, with example data. For what memor saved on real traffic, see
[What the compression numbers actually are](#what-the-compression-numbers-actually-are).</sub>

---

## Local distillation (optional, no API key)

memor can distill sessions with a small **local** model (offline, in-process,
ingest-only, and recall never uses an LLM). Enable it:

```bash
pip install "memor-cli[llm]"   # or: pip install "llama-cpp-python>=0.3.0"
export MEMOR_LLM_DISTILL=1
memor daemon
```

On first run it downloads ~1.1 GB (Qwen2.5-1.5B GGUF, Apache-2.0), cached
thereafter. On CPUs without AVX2, or if the wheel can't build, install a
prebuilt CPU wheel:

```bash
pip install llama-cpp-python --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu
```

If the model is unavailable, distillation falls back to extractive mode
automatically.

---

## Commands

```
memor help                           Print the full manual
memor install-hook                   Install hook + download model (interactive agent picker)
  --agent claude|codex|copilot|kimi|goose|jcode   Choose agent directly
memor uninstall-hook                 Remove the hook again (--all or --agent)
memor install-proxy                  Install local proxy for token savings
  --agent claude|codex|goose|kimi|cursor|cline|opencode
memor uninstall-proxy                Restore original agent config
memor install-mcp --all              Let every agent found search and open memories
  --agent NAME                       Just one: claude, codex, cursor, copilot, kimi,
                                     goose, jcode, cline or opencode
memor uninstall-mcp                  Remove those tools again (--all or --agent)
memor proxy                          Run proxy server in foreground (localhost:8421)
memor install-cursor-compress-hooks  Cursor Shell output compression (subscription)
memor uninstall-cursor-compress-hooks
memor install-compress-hook          Compress Bash output (and fold Grep and MCP
                                     output losslessly) before it enters the
                                     transcript (Claude Code); no proxy needed
memor uninstall-compress-hook        Remove it
memor compression-worth              Realized savings, coverage, and net of cache
memor hook-worth                     What tool-output compression saved on your
                                     own Bash output, with its denominator, and
                                     on Grep and MCP output, reported apart
  --sessions N                       How many recent sessions to scan (default 60)
memor eval-recall                    Whether recalled memories reached the work,
                                     from past sessions; --examples N prints
                                     cases to judge by eye
memor recall-worth                   Whether recall is earning its context budget,
                                     the randomized holdout result, and the
                                     whole-product ledger
memor recall-holdout [FRACTION]      Show or set the recall holdout (0.1 = withhold
                                     memories from 10% of matched prompts; 0 = off)
memor prove-recall                   Matched comparison plus strict-vs-default recall
                                     A/B; --stamp starts a forward window for
                                     MEMOR_RECALL_PROFILE=strict
memor grade-recalls                  Settle verdicts on recalls the daemon passed
                                     over, so cross-tool memory becomes measurable
memor compress-older                 Show or set whether payloads the agent has
                                     moved past get compressed by the proxy
memor cost-compare                   Did a change actually lower the bill?
memor daemon                         Auto-ingest + distill (Claude, Codex, Cursor, Kimi, Goose, jcode)
memor backfill                       One-shot ingest of past local agent sessions
  --rescan                           Re-read finished sessions too, to pick up
                                     ingest fixes; adds only what is missing
memor sessions [SESSION]             List past sessions, or digest one
  --find TEXT                        Exact wording to look for
  --project, --agent, --since, --until, --limit   Narrow the list
memor check-turns FILE               Check a session file written for ~/.memor/turns
memor doctor                         Has each agent loaded memor, and is it still
                                     reading memory? (--no-ask skips asking them)
                                     Names any that silently stopped, and hides
                                     hit rates that predate a behaviour change
memor dashboard                      Web dashboard on localhost:8420
memor version                        Print installed version
memor service install                Run daemon + dashboard as background services (launchd/systemd)
  --no-dashboard                     Install only the daemon
memor service restart                Restart services (keeps proxy if opted in; use after `pipx upgrade`)
memor service stop                   Stop services (warns if agents still point at the proxy)
memor service uninstall              Remove services + restore proxy agent API configs
memor service status                 Show daemon + dashboard (+ proxy) status
  (dashboard port: set MEMOR_DASHBOARD_PORT, default 8420)
memor query <text>                   Search memories from the CLI
memor reingest                       Wipe DB and re-ingest everything
memor reingest --project <name>      Re-ingest only one project
memor forget-stale                   Deactivate memories unused for 30+ days
memor backfill-disputes              Scan memories and record soft temporal disputes
memor prune                          Retire harness noise and duplicates from the
                                     retrieval pool (deactivates, never deletes)
memor compact                        Rebuild vector index, reclaim wasted space
memor scan                           Audit DB for leaked secrets
memor scan --purge                   Redact secrets in place
memor setup-model                    Download/retry the embedding model, and the
                                     reranking model if its extra is installed
memor ingest-cc <file>               Ingest a single transcript
memor ingest-project <dir>           Bulk ingest a project directory
memor docs watch <dir>               Keep a folder of notes ingested
memor docs list                      Watched folders + notes in the store
memor ingest-doc <file>              One-shot import of a single document
memor distill --project <name>       Run distillation manually
memor eval <cases.json>              Run eval suite
memor eval-counterfactual --project  Win/tie/loss vs no-memory baseline
memor eval-longmemeval               Retrieval accuracy on LongMemEval (ground truth)
memor request-anatomy                Where a request's tokens go, and the ceiling
memor eval-retention                 Does compression keep what the agent used?
memor bench-embed --project <name>   Compare embedding models
```

---

## Architecture

```
memor/
├── types.py / interfaces.py    Core types + Embedder/LLM/MemoryStore protocols
├── cli.py                      Typer CLI (hooks, proxy, daemon, eval, service)
├── daemon.py                   Multi-agent ingest + distill + feedback
├── recall.py                   Shared recall core (hook + skill + proxy inject)
├── service.py                  launchd/systemd: daemon + dashboard (+ proxy)
├── redact.py                   Secret redaction at ingest
├── feedback.py                 Did a served memory get used? Per-agent readers
├── crosstool.py                Reader × writer: did memory cross tools?
├── liveness.py                 Is each agent still reading? Windows stats
│                                 against the last behaviour change
├── backfill_feedback.py        Grade recalls the daemon already passed over
├── global_memories.py          Cross-project promotion to _global scope
│
├── ingest/                     Passive capture, no agent cooperation needed
│   ├── claude_code.py            ~/.claude/projects/ JSONL
│   ├── codex.py                  ~/.codex/sessions/ rollout JSONL
│   ├── cursor.py                 Cursor composer store (SQLite, read-only)
│   ├── jcode.py                  ~/.jcode/sessions/ + journal appends
│   ├── goose.py                  Goose sessions.db (SQLite)
│   ├── kimi.py                   ~/.kimi-code/ and ~/.kimi/ wire.jsonl
│   ├── documents.py              Markdown / text parsing
│   ├── document_watch.py         Watched note folders (auto-ingested)
│   ├── turns.py                  ~/.memor/turns: sessions other programs write
│   └── sources.py                Every source, for daemon + backfill
│
├── agents/                     One module per agent: sessions, hook, MCP, checks
│   └── check.py                  Asks each agent whether memor is loaded
│
├── hook_cli.py                 Hook entry point
├── hook_server.py              Recall for a prompt, and which agent sent it
├── sessions.py                 List, search and digest past sessions
│
├── proxy/                      Opt-in token-savings path (localhost:8421)
│   ├── server.py                 Request routing + health
│   ├── pipeline.py               Compress → forward → ledger
│   ├── shim.py                   Fail-open wrapper around the pipeline
│   ├── memory.py                 Recall injection on the proxy path
│   ├── install.py                Wire agent config + backups
│   └── mcp_retrieve.py           The four read-only MCP tools
│
├── compress/                   Structure-preserving crushers
│   ├── detect.py                 Content-type classifier + source guard
│   ├── code.py / code_ts.py      AST / tree-sitter skeletonizers
│   └── diff.py, logs.py, search.py, json_crush.py, text.py
│
├── retrieve/retriever.py       Hybrid dense + BM25 (RRF) + relevance gate
├── retrieve/rerank.py          Cross-encoder for memor_recall (optional extra)
├── store/sqlite_store.py       SQLite + sqlite-vec + FTS5 + proxy_savings
│
├── dashboard/                  FastAPI + static UI (savings, cross-tool, agents)
├── distill/                    Extractive default; optional local GGUF LLM
├── embed/                      model2vec local (default) + API/fake
├── eval/                       Counterfactual, proxy benchmarks, baselines
└── llm/                        Anthropic / OpenAI-compat / llama.cpp backends

skill/recall.py                 Standalone recall script
```

---

## Security

**Nothing leaves your machine.** In the default configuration (hooks only, no proxy):

- **No telemetry, no analytics, no phone-home.** Memor makes no outbound network
  calls. The only HTTP it speaks by default is to `127.0.0.1`: health checks
  against its own daemon, dashboard and proxy.
- **Embeddings run locally** via model2vec static token embeddings, with no inference runtime and no GPU (one-time model download from HuggingFace, no user data sent).
- **Memory capture is read-only.** The daemon reads agent transcripts off disk;
  it never writes to another tool's files, and its MCP surface exposes recall
  and retrieve only, with no write tool.
- **Hook transport is a Unix socket** (`~/.memor/hook.sock`), not a network port.
- **Dashboard binds localhost only** (`127.0.0.1:8420`).

**With the proxy enabled, Memor is on the wire.** `memor install-proxy` puts Memor in the path of every request your agent makes to Anthropic or OpenAI:

- **The proxy binds localhost only** (`127.0.0.1:8421`) and accepts no remote connections.
- **It makes the outbound call your agent would have made anyway**, to the same provider endpoint, carrying your existing provider API key. Keys are forwarded, never stored or logged.
- **It rewrites request bodies.** Compressing tool payloads and appending recalled memories to the latest user message, so what the provider receives is not byte-identical to what your agent sent. Originals stay local in the CCR store.

### Why no Composer interception

Memor does **not** MITM Cursor's subscription traffic. An earlier attempt was measured and
abandoned: with a local proxy in Cursor's path covering both its Node and Chromium network
stacks, only control-plane traffic (telemetry, dashboard, model lists) appeared, with no
conversation RPC. And the exchange that actually gets billed, Cursor's servers to the model,
never touches your machine at all, so any local savings figure would be unverifiable.

Compression for Cursor therefore happens where it can be measured honestly: the Shell
compress hooks crush tool output *before* Cursor ingests it. No CA trust, no TLS
interception, nothing to break when Cursor updates.

The only other optional network paths are the LLM-based abstractive distiller (requires explicitly setting `ANTHROPIC_API_KEY`) and the API embedding backend, both off by default.

### Secret redaction

Memor automatically redacts secrets **at ingest**, before anything is embedded or stored:

- API keys (AWS `AKIA...`, OpenAI `sk-...`, Anthropic `sk-ant-...`, GitHub `ghp_...`, Stripe, Slack)
- JWTs, PEM private key blocks
- Connection strings (`postgres://`, `mongodb://`, `redis://`, etc.)
- `.env`-style assignments (`DB_PASSWORD=...`, `API_KEY=...`)
- High-entropy tokens (Shannon entropy > 4.0, length > 20)

Redacted content is replaced with `[REDACTED]` in place, preserving surrounding context. To audit and clean an existing database: `memor scan` (audit) or `memor scan --purge` (redact in place).

### Contradiction handling

When a new memory contradicts an older one in the same project (detected via replacement cues like "switched from X to Y", "no longer", "ripped out"), the older memory is automatically deactivated. This prevents stale decisions from being recalled and misleading the agent.

### Local storage

The memory database (`~/.memor/memor.db`) is stored as plaintext SQLite on disk. For at-rest protection, we recommend enabling OS-level full-disk encryption (FileVault on macOS, LUKS on Linux) which covers all local files with zero performance overhead.

---

## Development

```bash
git clone https://github.com/bnimit/memor-ai.git
cd memor-ai
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

pytest  # 1,760+ tests
```

---

## License

MIT. See [LICENSE](LICENSE) for the full text.
