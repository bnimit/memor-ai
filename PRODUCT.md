# Product

<!-- impeccable:product-schema 1 -->

<!-- Drawn from README.md and the code, not from an interview. Lines marked
     "Inferred" are readings of the product, open to correction. -->

## Platform

web

## Users

Developers who use more than one AI coding agent on the same machine (Claude
Code, Cursor, Codex, Copilot, Kimi, Goose, jcode).

They want to feel that memor is helping. Inferred: they open the dashboard
briefly, between tasks, to answer one of three questions. Is it helping me? Is
it running? Where did this memory come from?

## Product Purpose

One local memory shared by every coding agent, plus compression of noisy tool
output before it reaches the model. The dashboard leads with what people
install memor for, not having to explain something twice, and keeps the
measurements behind it one page away.

## Positioning

Nothing has to cooperate: memor reads the transcripts agents already write to
disk. It also reports what it cannot prove.

## Operating Context

- A local web page served by `memor dashboard` on 127.0.0.1, polled every 30s.
- `memor doctor` gives read status per agent in the terminal. When something is
  wrong the dashboard names the command to run; it does not fix things itself.

## Capabilities and Constraints

- One HTML file with inline CSS and JavaScript, no build step, no framework.
- Local first: the page must not request anything from another host.
- Read only, apart from the input price used to estimate dollars, which is kept
  in the browser.
- Hook and proxy savings are measured differently. A rate followed over time
  keeps them apart; anywhere they are added together, the label says so.
- "Used" means a recalled memory's words or meaning overlapped with what the agent
  wrote next. It is memor's own estimate, and it settles only after a session
  ends, so waiting is reported apart from unused.
- Terms: chunk (a piece of transcript), distilled memory, recall, hook path,
  proxy path, superseded (retired by a newer memory).

## Evidence on Hand

- The user's own store is the only source of figures. Never ship sample numbers
  in the page.
- `docs/images/dashboard-overview.png` and `dashboard-evidence.png` are the
  README's pictures of the dashboard, taken with example data and captioned as
  such. They are never offered as proof of savings.

## Product Principles

1. Say what is not known. "Not enough data" is a valid headline.
2. An estimate is labelled as one, next to the number.
3. Silence is not health: a stopped service or a stale reader is always named.
4. Nothing leaves the machine.
