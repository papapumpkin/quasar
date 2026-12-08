# The show page: what it is for, and how it should look and behave

`/quasar:show` serves one page, `scripts/view.html`, from `scripts/view.py`. This document
is for whoever changes that page next, person or agent. Read it before the change, and walk
the editor's checklist at the end before calling the change done. The parts a command can
decide are tests in `tests/test_show_standards.py`; the rest is judgement, and a reviewer may
cite any rule here to reject a change.

## Who reads it, and when

One person: a developer who planned some work with an agent and is about to hand it over.
They use the page in three moments.

1. **Before approving.** They read the nebula once, carefully: what each phase will deliver,
   what was decided for them, what is out of scope. They select text to comment, send the
   comments to the agent, watch the spec change under their comments, and press Approve.
   Approving means "this is what I want; I will step away now". This is the moment that
   matters most, and the page is read here like a contract.
2. **While it runs.** The tab stays open among a dozen others for hours. The person glances
   at it: is it still going, how far along is it, does anything need me? They rarely scroll.
3. **Coming back.** After lunch or the next morning they return to see what changed since
   they last looked (a spec defect, a reworded criterion, a reply to their comment), deal
   with it, and leave again.

They are technical and busy. They know what they asked for (so the Request is for the
agents, not for them), they trust the agents with how the phases fit together, and they
care about the outcome: what they will get, what was decided on their behalf, and when they
are needed.

## Point of view

**The show page is a signed contract with a pulse, not a dashboard.** The spec text is the
contract: it is set like a carefully typeset document, plain, black on paper (or paper on
black), and nothing decorates it. Around it is a thin frame that belongs to quasar: the mark,
the progress, the tab title, the "needs you" signal. The frame is where the page has a voice
and a little strangeness, and it speaks loudly only when the person must act. Everything an
agent needs but the person does not is kept, folded away, never deleted.

A reviewer should reject a change that:

- makes the person scroll, or open a tab, to learn whether they are needed;
- decorates, recolours, animates or reflows the spec text the person reads and selects;
- adds something to read that supports no decision the person makes (a metric, a chart, a
  badge that only restates its neighbour);
- shows the same fact twice on one screen;
- uses a pattern because apps usually have it (hero banners, stat tiles, avatars, gradients,
  icons that need a legend) rather than because this person, in one of the three moments,
  needs it;
- hides or removes something the agents rely on instead of folding it under Agent details.

## Hierarchy

The first screen of the Overview answers, in this order:

1. **Which nebula, and where is it?** The title and a single line of progress (how many
   phases passed of how many, and which one runs now).
2. **Does it need me?** "Needs you": approving, questions, open comments, spec defects,
   validation errors, each with what to do. When nothing does, one quiet line says so. The
   Approve button sits here, not below the fold.
3. **What will I get?** The nebula's Goal, its Constraints, and what it delivers.

One step away (a scroll or a click, never a search): what was decided for the person, the
dependency graph, Out of scope, each phase's tab, and the All tab. Folded under Agent
details: the Request, Background, and each phase's Context, Contracts, hints and commands.

A phase tab is a plan to check before approving: the phase's Goal, what it delivers, what
was decided for it, and its Done when items, then its result once it ran (handoff or defect
note, review, proof). Every tab starts with a way back to the Overview.

## Visual language

### Colour tokens

Every colour is a custom property in the `:root` block of `view.html`, with a second value
in the `prefers-color-scheme: dark` override. Nothing else in the file names a colour: CSS
uses `var(--token)`, and anything the script draws reads the token with
`getComputedStyle(document.documentElement).getPropertyValue("--token")`. Dark is the main
scheme (the person prefers it); light must be just as finished.

| Token | Meaning |
|---|---|
| `--bg`, `--surface` | The page, and raised things on it (cards, banners, the comment rail). |
| `--fg` | The spec text and anything the person must read. |
| `--muted` | Secondary text: labels, metadata, pending status, agent details summaries. |
| `--line` | Hairlines and borders. |
| `--code-bg` | Code, commands, and the pending status (pending chips and graph nodes). |
| `--accent`, `--accent-fg` | Running: the phase at work, the selected tab, the primary action. |
| `--ok` | Passed, approved, an agent listening. |
| `--bad` | Spec defect: a phase that stopped and needs the person. |
| `--on-status` | Text on `--accent`, `--ok` and `--bad` fills. |
| `--warn` | Changed since you last looked: badges, the banner, the bar beside a changed block. |
| `--mark`, `--mark-edge` | Comments: highlighted quotes, the active comment, comment counts, "Needs you". |
| `--added`, `--removed` | Words added and removed since you last looked. |
| `--shadow` | The floating Comment button's shadow. |
| `--kind-new`, `--kind-changed`, `--kind-moved`, `--kind-removed` | A deliverable's kind label (text on `--code-bg`). |
| `--notice`, `--notice-bg` | A "You'll notice" deliverable: its filled label, and the item's own background. |
| `--quasar-red-outer`, `--quasar-red` | The motif's receding (left) side: outer and inner. |
| `--quasar-blue`, `--quasar-blue-outer` | The motif's approaching (right) side: inner and outer. |
| `--quasar-core` | The motif's two cores (`@`), gold. |
| `--quasar-dust` | The motif's faint outer dust (`.`, `·`, `:`). Decorative only. |

Status colours mean one thing each, everywhere: chip, tab dot, graph node and any later
badge use the same token for the same status. Pending is never coloured; it is `--muted` on
`--code-bg`.

Every text and background pair the page uses meets WCAG AA (4.5:1) in both schemes, and
the motif's dust meets 3:1. `tests/test_show_standards.py` lists the pairs; a new pair goes
into that list with the change that introduces it.

### Type, spacing and shape

- **Type.** The system sans (`--sans`) at 16px with a line height of 1.6 (15px on phones)
  for everything the person reads; the system monospace (`--mono`) for ids, commands, code
  and the motif. Headings: the title 1.9rem (1.5rem on phones), section headings 1.3rem,
  phase section labels .8rem uppercase with wide tracking in `--muted`. Small text (chips,
  badges, metadata) stays between .7rem and .9rem. No web fonts.
- **Spacing.** A reading column of at most 46rem, the comment rail of 21rem beside it, 2.5rem
  between them. Sections are separated by about 2.2rem; inside a card, 1.2rem by 1.4rem of
  padding; small gaps between controls are .4rem to .7rem.
- **Shape.** Radii by size: 4px for inline code, 6px for buttons and inputs, 8px for code
  blocks and banners, 10 to 12px for cards, fully round for chips, badges and dots.

### Where personality goes

Welcome: the quasar mark, the browser tab's title and icon, empty states ("nothing needs
you" can sound like a person wrote it), the moment of approval, small touches that show
someone cared (a tab title that says what needs you; a progress line that reads like a
sentence). Never: the spec text, comment quotes, the diff marks, or anything the person
selects to comment on. That text is the contract; it is shown exactly as written.

## The quasar motif

Quasar began as a Go terminal UI whose banner drew a two-lobed quasar in ASCII
(`internal/tui/banner.go` at commit `c200c6cf`). Its `colorDopplerLine()` coloured each row
like a Doppler shift, and the page keeps that rule:

- characters in the left half are red (receding): the outer 30% of the row
  `--quasar-red-outer`, the rest `--quasar-red`;
- characters in the right half are blue (approaching): the inner part `--quasar-blue`, the
  outer 30% `--quasar-blue-outer`;
- the cores, `@`, are `--quasar-core` and bold;
- the dust characters `.`, `·` and `:` in the outermost 10% at each edge are `--quasar-dust`;
- spaces are left alone.

The terminal's own colours (red `#FF7B72` and `#FF6B6B`, cyan `#4FC3F7`, blue `#58A6FF`,
gold `#E3B341`) are the dark scheme's values; the light scheme uses deeper shades of the same
hues so they stay readable on a light page. The motif is the page's identity: it is small,
lives in the frame (never in the document column's text), and links back to the Overview.

### The mark

On a wide screen the mark is `artXL`, the two-lobed quasar the old README opened with: its 25
art rows (94 columns, leading spaces kept), set in monospace so small (under 120 px tall,
narrower than the rail) that it reads as a texture, with QUASAR in small letter-spaced gold
text under it. It sits at the top of the comment rail, because the rail is mostly empty on a
desktop and the document column must not move down for decoration: the title and the
progress stay the first things the eye meets. Below the 62rem breakpoint the rail stacks
under the document, so the mark becomes the one-line logo `━━╋━━ QUASAR ━━╋━━` (red jet left,
blue jet right, gold cores and word) at the top of the column.

Both forms are one link, `#mark` (children `.mark-wide` and `.mark-line`), named "Back to the
overview": like a site's logo it opens the Overview tab. The art is `aria-hidden`, cannot be
selected, and sits outside `#doc`, so it is never in a comment quote, a section hash or a
change diff. While a phase runs, the cores breathe and the jets flicker against them on a
slow 2.6 s cycle (opacity only, on the mark's own nodes, so nothing reflows and a selection
in progress is kept); with nothing running it is still, and under
`prefers-reduced-motion: reduce` it never moves.

### The browser tab

The person keeps the tab open among others, so its title leads with what they would glance
for: `Needs you · ` whenever the Needs you section lists something (approval due, validate
errors, open comments, a spec defect: the page model's `needs_you`), then progress as passed
phases over all phases (`lands: false` included), then the nebula's title, never shortened
by the page: `Needs you · 3/7 · Title`, `3/7 · Title`, `✓ Title` once every phase passed, and
`Needs you · ✓ Title` when every phase passed but something still needs them. The icon is
drawn from the same state as an SVG data URL: the gold core with one dot per phase around
it in its status colour (read from the status tokens), ringed in `--warn` when something
needs the person. Both update on every refresh that brings a new state, even while a
selection in progress puts off redrawing the document. `show_shots.py --favicons` saves
each shot's icon and prints its title.

## Motion

Motion is allowed only to show that something is live: a phase is running, an agent is
listening, the mark breathing while work is under way. It is small (opacity or a few pixels,
a slow cycle of a second or more), it stops when nothing is live, and it never moves,
reflows or redraws the text the person reads or selects. Under
`prefers-reduced-motion: reduce` there is none at all: every animation and transition in
`view.html` has a matching rule in that media query, and the test fails without one.

## Editor's checklist

Before calling a page change done, look at it the way the person would. Take the
screenshots:

```
python3 tests/show_shots.py --out /tmp/quasar-show-ui/<change>
```

That captures every state below, on each state's own tabs, in dark and light, at 1440 and
390 pixels wide (`--states`, `--tabs`, `--widths` and `--schemes` narrow it). Each line it
prints ends in the first-screen PNG; the `-full.png` beside it is the whole page. A line
with `overflow=` above 0 is a page wider than the window: fix it.

| State | What it shows |
|---|---|
| `fresh` | Just planned: not approved, nothing run, no comments. The "before approving" moment. |
| `running` | Approved; seven phases with a fan-out and a fan-in; passed, running and pending phases and one that does not land; a long phase title; a long Request; a review and a proof; two open comments, one answered by the agent. |
| `defect` | A phase stopped as a spec defect, with a multi-paragraph report. |
| `done` | Every phase passed; a resolved comment. |
| `changed` | The spec was edited after the person last looked: change marks and word diffs. |
| `planned` | Before approving, as the person checks the plan: deliverables (with `You'll notice` items), Decisions entries naming phases and one naming none, a question from the planner, and time estimates from past runs in the same repository. |

A new state is one entry in `STATES` in `tests/show_shots.py`; add one when a change makes a
state the page could not show before.

Look at dark first, then light, then the phone width. Ask of each screenshot:

1. **In the first screen, can I tell where it is and whether it needs me?** Without
   scrolling, at both widths.
2. **Is anything shown twice, or shown for no decision?** Remove it.
3. **Is the spec text untouched?** Same words, plain, nothing animated or coloured over it
   except comment highlights and change marks.
4. **Is every status the same colour everywhere?** Chip, dot, node and badge.
5. **Is anything cut short, overlapping or running off the edge?** Titles, graph nodes,
   chips, the tab bar, long words and long commands.
6. **Do the empty and finished states feel cared for,** or are they leftovers of the busy
   state?
7. **Would the person notice anything off in three seconds?** Then go one level deeper:
   alignment, spacing rhythm, a stray border, a label in the wrong case.

Done is not the same as good: if a screenshot answers any of these badly, the change is not
finished, whatever the tests say.
