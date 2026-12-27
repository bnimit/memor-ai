---
name: memor dashboard
description: Evergreen. Deep green ground, one friendly grotesque, pink where memor helped.
colors:
  ground: "#0f3a2c"
  field: "#174b39"
  field-2: "#1f5a45"
  track: "#3f7d64"
  past: "#4d9174"
  node: "#7ab59b"
  rule: "#2b6450"
  ink: "#f3efe6"
  ink-2: "#d5e2d9"
  ink-3: "#b9d0c3"
  saved: "#ffb3c7"
  saved-word: "#ffb3c7"
  lit: "#ffb3c7"
  on-lit: "#143528"
  warn: "#ffd166"
  warn-field: "#ffd166"
  on-warn: "#2a2100"
  ground-daylight: "#f1f7f3"
  field-daylight: "#dfebe3"
  field-2-daylight: "#d0e1d6"
  track-daylight: "#b4d0c1"
  past-daylight: "#5f9a80"
  node-daylight: "#4f8a70"
  rule-daylight: "#c3d8cb"
  ink-daylight: "#0f3a2c"
  ink-2-daylight: "#2b5243"
  ink-3-daylight: "#456a5a"
  saved-daylight: "#cf3a6d"
  saved-word-daylight: "#c22f63"
  warn-daylight: "#b36b00"
typography:
  hero:
    fontFamily: "Familjen Grotesk, Helvetica Neue, Helvetica, Arial, sans-serif"
    fontSize: "5.5rem"
    fontWeight: 500
    lineHeight: 0.98
    letterSpacing: "-0.045em"
  title:
    fontSize: "3.5rem"
    fontWeight: 500
    lineHeight: 1
    letterSpacing: "-0.04em"
  figure:
    fontSize: "2.125rem"
    fontWeight: 600
    lineHeight: 1.25
    letterSpacing: "-0.03em"
  head:
    fontSize: "1.5rem"
    fontWeight: 600
    lineHeight: 1.2
    letterSpacing: "-0.02em"
  lead:
    fontSize: "1.25rem"
  body:
    fontSize: "1.0625rem"
    fontWeight: 400
    lineHeight: 1.5
  data:
    fontSize: "0.9375rem"
  note:
    fontSize: "0.875rem"
rounded:
  card: "18px"
  small-card: "14px"
  pill: "99px"
spacing:
  gap: "24px"
  card-gap: "16px"
  edge: "64px"
  section: "72px"
components:
  moment:
    backgroundColor: "{colors.field}"
    rounded: "{rounded.card}"
    padding: "26px 28px"
  moment-first:
    backgroundColor: "{colors.lit}"
    textColor: "{colors.on-lit}"
    rounded: "{rounded.card}"
    padding: "34px 36px"
  pill:
    backgroundColor: "{colors.field}"
    textColor: "{colors.ink-2}"
    rounded: "{rounded.pill}"
    height: "36px"
  pill-current:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.ground}"
---

# Design System: memor dashboard

## Overview

**Creative North Star: "It already knew."**

People install memor so they stop explaining the same thing twice. The page
opens by saying how often a recall matched an agent's work, in words no stronger
than the evidence, then shows the moments themselves. The
measurements that support it are one page away, not in front of it.

It should feel like good news from something quiet and dependable: a deep green
room, large friendly type, and one warm colour that turns up where memor helped.
Everything lives in `memor/dashboard/static/index.html`; the tokens are the CSS
custom properties at the top of that file. The `-daylight` values above are the
same properties under `data-theme="light"`.

**Key Characteristics:**

- Deep green is the default whatever the system is set to. Daylight is a choice
  in the footer, kept in the browser.
- One typeface, Familjen Grotesk, served from the package.
- Sentences before figures. A number arrives inside a claim a person would make.
- Soft shapes: 18px cards, pill switches, round-ended bars.

## Colors

### Primary

- **Saved pink** marks what memor did: a memory used, a token kept out of a
  prompt, a recall that found something, a service that is running.
- **Lit** is the same pink as a surface, for the one moment that leads the
  overview. It stays pale in Daylight, where the marks need a deeper pink.
- **Saved word** is the only pink that may be text: the wordmark and the number
  in the headline.

### Neutral

- **Ground**, **Field** (cards, pills), **Field 2** (hover, chart wash): three
  steps of the same green.
- **Track**: the rest of a bar. **Past**: earlier weeks and misses, which carry
  data of their own and so keep 3:1 on the ground. **Node**: session chunks and
  links in the graph.
- **Ink, Ink 2, Ink 3**: warm off-white, then two green-tinted steps. All pass
  4.5:1 on both ground and field.

### State

- **Warn** is one yellow for everything that needs attention. There is no red: it
  sits too close to pink to be told apart at a glance.

### Named Rules

**The Pink Means Helped Rule.** Pink never decorates and never identifies an
agent. If memor did nothing there, it is not pink.

**The Shape Too Rule.** State is never colour alone. A filled dot is running, a
half dot needs attention, a hollow dot is off, a dotted one is unknown because
the server did not answer. A verdict is written in ink with its mark in front.

## Typography

**Family:** Familjen Grotesk (variable, Latin), falling back to Helvetica and
Arial. Monospace is only for commands the reader can type.

- **Hero** (500, 5.5rem, 3.25rem on phones): the overview's one claim, and the
  lifetime figure on Evidence.
- **Title** (500, 3.5rem): the page name.
- **Moment** (600): what memor remembered. 2.875rem on the lit card and 1.375rem
  on the rest, one step down when it runs past about 90 characters.
- **Sum** (500, 4.25rem): the tokens left over on the overview.
- **Figure** (600, 2.125rem): a measured number or a verdict.
- **Head** (600, 1.5rem): a section, named by the question it answers.
- **Body** (1.0625rem), **Data** (0.9375rem), **Note** (0.875rem). Nothing is
  smaller than 13px.

Labels are sentence case. There are no all-caps labels and no small headings
sitting above larger ones.

## Layout

A top bar on every page: wordmark, four pages, and one line saying whether memor
is working. Content runs to 1440px with 64px margins, in sections 64 to 72px
apart. On Evidence and Agents a section gives three columns to its heading and
nine to its evidence; a table that needs the room takes all twelve.

- **Overview** reads: how often recall matched, which times, what it saved after
  paying for memory, what it learned this week.
- **At 1180px** headings move above their evidence.
- **At 860px** the bar sticks, cards stack, tables fold, and touch targets are at
  least 44px high.

## Elevation & Depth

Flat. Cards are a lighter green, never a shadow. Only the chart tooltip sits
above the page, and it does so by inverting ink and ground.

## Components

- **Moment.** Who asked and where, what they asked, what memor remembered, and
  the session it came from. The memory is the largest thing in it. The first is
  lit, and is one that crossed between agents when there is one that week.
- **Headline.** The strongest thing that is true and no stronger. Used this week;
  found but not yet judged; a quiet week; memories waiting; nothing yet. Never a
  zero. An estimate says so directly beneath.
- **Scale bar.** Saved in pink beside the rest, each at its true share, with both
  ends labelled. With nothing measured it is an empty outline.
- **Meter row.** Name, bar, value, detail. A row with nothing measured shows a
  hairline, not an empty bar.
- **Pills.** Agents, jumps within Evidence, periods, and colours. The current one
  is ink on ground, reversed.
- **Table.** Hairline rows, right-aligned numbers, eight rows and a "Show all"
  button. On phones the rest folds into a small line under the name.
- **Provenance graph.** A label appears only where it crosses nothing. Choosing a
  node by click, tap or arrow key prints its full text under the graph.
- **Charts.** 3px lines over a green wash, columns up to 24px wide with 4px ends,
  hairline grid, round tick values, a tooltip on hover.
- **Focus.** A 2px ink outline, offset 3px, on everything that takes focus.

## Do's and Don'ts

### Do:

- **Do** say what happened in words first, then show the number behind it.
- **Do** label an estimate next to the number.
- **Do** keep the last good figures when the server stops, and say it stopped.
- **Do** serve every asset from the package.

### Don't:

- **Don't** use pink for anything memor did not do.
- **Don't** give agents their own colours. Their names identify them.
- **Don't** add shadows, gradients, or a card inside a card.
- **Don't** put a number in `--track` or `--rule`; neither is readable as text.
- **Don't** add hook and proxy savings together without saying so in the label.
