---
name: memor dashboard
description: A measurement sheet. Savings drawn to scale, one typeface, one colour.
colors:
  ground: "#ffffff"
  ground-dark: "#121212"
  field: "#f3f3f3"
  field-dark: "#1f1f1f"
  track: "#d6d6d6"
  track-dark: "#454545"
  node: "#8a8a8a"
  node-dark: "#7a7a7a"
  rule: "#dedede"
  rule-dark: "#303030"
  ink: "#111111"
  ink-dark: "#f4f4f4"
  ink-2: "#474747"
  ink-2-dark: "#c4c4c4"
  ink-3: "#696969"
  ink-3-dark: "#999999"
  saved: "#00803f"
  saved-dark: "#35c778"
  warn: "#cc7700"
  warn-dark: "#f2a02e"
  warn-field: "#fff1d6"
  warn-field-dark: "#33260f"
  error: "#bf2a1c"
  error-dark: "#ff8070"
typography:
  hero:
    fontFamily: "Hanken Grotesk, Helvetica Neue, Helvetica, Arial, sans-serif"
    fontSize: "6rem"
    fontWeight: 600
    lineHeight: 0.95
    letterSpacing: "-0.04em"
  brand:
    fontSize: "1.375rem"
    fontWeight: 700
    lineHeight: 1
    letterSpacing: "-0.035em"
  title:
    fontSize: "2rem"
    fontWeight: 600
    lineHeight: 1.1
    letterSpacing: "-0.025em"
  figure:
    fontSize: "1.75rem"
    fontWeight: 600
    lineHeight: 1.2
    letterSpacing: "-0.02em"
  head:
    fontSize: "1.125rem"
    fontWeight: 600
    lineHeight: 1.25
    letterSpacing: "-0.01em"
  lead:
    fontSize: "1rem"
  body:
    fontSize: "0.875rem"
    fontWeight: 400
    lineHeight: 1.5
  data:
    fontSize: "0.8125rem"
    fontFeature: "tnum"
  note:
    fontSize: "0.75rem"
rounded:
  none: "0"
spacing:
  gap: "24px"
  edge: "40px"
  section: "72px"
components:
  scale-bar:
    backgroundColor: "{colors.track}"
    height: "56px"
  scale-bar-saved:
    backgroundColor: "{colors.saved}"
    height: "56px"
  control:
    backgroundColor: "{colors.ground}"
    textColor: "{colors.ink}"
    typography: "{typography.data}"
    rounded: "{rounded.none}"
    height: "36px"
---

# Design System: memor dashboard

## Overview

**Creative North Star: "The Measurement Sheet"**

memor's argument is a proportion: how much of what would have been sent was
kept out. So the page is set like a printed measurement sheet, and the main
picture on it is that proportion drawn at its true size.

The language is the International Typographic Style. Text is flush left on a
twelve-column grid, hierarchy comes from size and space, and a line appears only
where it separates one thing from another. Everything lives in
`memor/dashboard/static/index.html`; the tokens are the CSS custom properties at
the top of that file, and the `-dark` values above are the same properties under
`prefers-color-scheme: dark`.

**Key Characteristics:**

- One typeface, Hanken Grotesk, served from the package.
- Black, white and grey, plus green for one meaning.
- No cards, shadows, gradients or rounded corners.
- A heading column on the left, the evidence for it on the right.

## Colors

Neutral greys with no tint, so the one colour is unmistakable.

### Primary

- **Saved green** (#00803f, #35c778 in dark): a token kept out of a prompt, a
  memory found, a service that is running.

### Neutral

- **Ground**: the page. **Field**: hover and pressed backgrounds.
- **Track**: the part of a bar that was still sent. It is not a text colour.
- **Node**: links and session chunks in the provenance graph, at least 3:1 on
  the ground so the evidence can be seen.
- **Ink, Ink 2, Ink 3**: text, supporting text, labels and notes. All three pass
  4.5:1 on the ground in both themes.

### State

- **Warn** is for marks that need attention, **Warn field** for the banner behind
  ink text.
- **Error** is for a server that is not responding and the lowest quality scores.

### Named Rules

**The One Meaning Rule.** Green means memor did its job. It is always a mark (a bar, a
square, a dot), never the colour of words, and never identifies an agent.

**The Shape Too Rule.** State is never colour alone: a filled square is running,
a half square needs attention, a hollow square is off, and a
dotted one is unknown because the server did not answer. A verdict is written in
ink with its mark in front.

## Typography

**Family:** Hanken Grotesk (variable, Latin), falling back to Helvetica and
Arial. Monospace is only for commands the reader can type.

### Hierarchy

- **Hero** (600, 6rem, 4.5rem on phones): the lifetime saving. One per page.
- **Title** (600, 2rem): the page name.
- **Figure** (600, 1.75rem): a measured number or a verdict.
- **Head** (600, 1.125rem): a section.
- **Body** (400, 0.875rem), **Data** (0.8125rem, tabular figures), **Note**
  (0.75rem): prose up to about 70 characters wide.

Labels are sentence case. There are no all-caps labels and no small headings
sitting above larger ones.

## Layout

A 216px text rail, then twelve columns with 24px gutters and 40px margins, up to
1560px wide. A section gives three columns to its heading and nine to its
evidence, and sections sit 72px apart. A table that needs the room takes all
twelve columns with its heading above it.

- **At 1180px** headings move above their evidence.
- **At 860px** the rail becomes a sticky top bar with a scrolling row of pages,
  figures go two across, and touch targets are at least 44px high.

## Elevation & Depth

None. Only the chart tooltip sits above the page, and it does so by inverting
ink and ground.

## Shapes

Square corners. Hairlines separate rows; an ink line opens a table or a figure.
The only circles are nodes in the provenance graph.

## Components

- **Scale bar.** The signature. Saved in green, sent in grey, each at its true
  share, with a 2px gap and both ends labelled. On the overview it is 56px high
  with a 0 to 100% tick row; elsewhere it is 16px. With nothing measured it is an
  empty frame, never a full grey bar.
- **Meter row.** Name, bar, percentage, detail. Used for paths, agents and
  sources. A row with nothing measured shows a hairline, not an empty bar.
- **Figure.** An ink line, a label, a number, a note.
- **Rail link.** Text only. The current page is bold with a short ink line
  running in from the page edge.
- **Period switch.** Plain words; the chosen one is bold and underlined.
- **Table.** Hairline rows, right-aligned tabular numbers, sort buttons in the
  header. Long period tables show eight rows and a "Show all" button. On
  phones a table keeps its name and deciding columns, and the rest fold into a
  small line under the name.
- **Provenance graph.** A label appears only where it crosses nothing. Choosing a
  node by click, tap or arrow key prints its full text under the graph.
- **Charts.** 2px lines with a 10% wash, columns up to 24px wide, hairline grid,
  round tick values, a tooltip on hover.
- **Control.** Select or button, 36px high, 1px outline, square.
- **Focus.** A 2px ink outline, offset 3px, on everything that takes focus.

## Do's and Don'ts

### Do:

- **Do** draw a saving as a share of the whole it came from.
- **Do** say "not enough data" as plainly as a result.
- **Do** keep the last good figures when the server stops, and say it stopped.
- **Do** serve every asset from the package.

### Don't:

- **Don't** give agents their own colours. Their names identify them.
- **Don't** add cards, shadows, gradients, pills or rounded corners.
- **Don't** put a number in `--track` or `--rule`; neither is readable as text.
- **Don't** add hook and proxy savings together without saying so in the label.
