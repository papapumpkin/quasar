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
`--code-bg`, and a pending dot is a hollow ring in `--muted`, so it reads as "not started" on
either scheme instead of vanishing into the page.

Every text and background pair the page uses meets WCAG AA (4.5:1) in both schemes, and
the motif's dust meets 3:1. `tests/test_show_standards.py` lists the pairs; a new pair goes
into that list with the change that introduces it.

### Type, spacing and shape

- **Type.** The system sans (`--sans`) at 16px with a line height of 1.6 (15px on phones)
  for everything the person reads; the system monospace (`--mono`) for ids, commands, code
  and the motif. Headings: the title 1.9rem (1.5rem on phones), section headings 1.3rem,
  phase section labels .8rem uppercase with wide tracking in `--muted`. Small text (chips,
  badges, metadata) stays between .7rem and .9rem, on phones too (a test checks the floor; the
  mark's own letters are motif and exempt). No web fonts. A number stays on the line with the
  word it counts ("2 deliverables", "40 min").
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
selects to comment on. That text is the contract; it is shown exactly as written. Labels the
page adds inside the document (a deliverable's kind and phase number) are frame too: they
cannot be selected and are left out of quotes and change diffs, like the mark.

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

## Editor's log

Each pass records what it saw and fixed, newest first, so the next editor learns the standard
from examples. "Before" and "after" are `tests/show_shots.py` screenshots of the same state, tab,
scheme and width.

### 2026-12-08: the `show-ui` editor's pass

Looked at every `show_shots` state (fresh, running, defect, done, changed, planned) on each of its
tabs, dark first, then light, at 1440 and 390, the All tab of `running`, and walked the page by
hand in headless Chrome. The walk: selected text and commented, sent it to the agent, approved
with an open comment (the confirm names it), resolved and reopened a thread, switched tabs,
followed a graph node, used Hide edits, Show edits and Mark all seen, and followed a planner's
"Answer it". Features covered by tests rather than by hand: the "agent is listening" bar
(`test_wait_prints_the_next_event_and_shows_as_listening`), the approval fingerprint check
(`test_audit_page_safety_approve_button_sends_the_spec_on_screen`), Agent details collapsed
(`test_nothing_is_missing_and_agent_detail_is_collapsed`), dark mode and the narrow layout
(`tests/test_show_standards.py`). Everything listed in nebula.md's "Things that must keep working"
still works.

1. **Planner's question labelled as a reply.** Rail, `planned`, every tab, dark and light, both
   widths. A question the planner asked (`quasar comments --ask`) wore "Agent replied", though
   nobody had said anything to reply to. Its card now says "Agent asks". Serves: the frame speaks
   when the person must act, and says what is true.
2. **"Answer it" left the person hunting for the reply box.** Interaction, `planned`, Needs you,
   both widths. The link switched tabs and highlighted the question's text, but the cursor went
   nowhere, and at 390 the thread sat at the bottom of the page, out of sight. Now the cursor goes
   into that thread's reply box; on a stacked layout the page scrolls to the thread instead of the
   text. Covered by `test_browser_planner_question_link_opens_the_thread` and
   `test_browser_answer_it_on_a_phone_shows_the_thread_under_the_document`. Serves: Hierarchy
   ("Does it need me?" with what to do).
3. **Needs you gave the wrong advice once a comment was sent.** Interaction (comment, then Send to
   agent), `fresh`, Overview, both widths; also `running` before sending. It always said "Send
   them to your agent with the button beside them": "them" for one comment, "send" for comments
   already sent, and "beside" at 390, where the button is below the whole document. It now says
   what each open comment needs: not sent yet (send it with the Send button above the comments),
   sent (your agent answers when it next listens), or answered (read the reply, then answer or
   resolve it). Covered by `test_needs_you_says_what_to_do_about_open_comments_as_they_stand`.
   Serves: Hierarchy item 2 ("each with what to do").
4. **The phase count three times on one screen.** Overview, every state, dark and light, both
   widths. The progress line said "6 phases, none run yet", the facts line under Needs you
   "6 phases", and What this nebula delivers "6 phases · about 4 h 30 min...". The facts line is
   now the nebula's id and pull request shape, and the estimate reads "In all: about 4 h 30 min
   and 9 review rounds...". Serves: "shows the same fact twice on one screen". Existing nebulas'
   Overview shows "changed" once, because its text changed.
5. **Zeros in a phase's counts.** Phase tabs, `running` (Phase 1 on the All tab), `defect`,
   `done`, dark and light, both widths. "So far: 3 checks, 1 failed review, 0 rebases, 0 spec
   defects" listed what never happened. It now lists only what did, and a passed phase says
   "Took:" rather than "So far:". Serves: nothing to read that supports no decision.
6. **The way back said "0 of 6 passed" before anything ran.** Phase tabs, `fresh`, `planned`,
   `changed`, dark and light, both widths. The Overview's progress says "6 phases, none run
   yet"; the back link's progress on every other tab said "0 of 6 passed", which reads like six
   failures. It now uses the Overview's words until a phase starts. Serves: status means the same
   thing everywhere.
7. **"2 need you".** Phase tabs, `planned`, `fresh`, `defect`, `running`, both schemes and
   widths. The back link's count read like two people. It now says "2 things need you" or
   "1 thing needs you". Serves: the frame reads like a sentence.
8. **The changed bar touched the heading.** `changed`, Overview (Constraints), dark and light,
   both widths. The bar beside a changed top-level section was drawn flush against the text, so
   "Constraints" and its bullets sat against it. The bar now sits in the margin, .75rem left of
   the text, and the text does not move. Serves: Checklist 7 (alignment, a stray border).
9. **Deliverables lost their column on a phone.** 390 only, `planned` and `running` Overview and
   `planned` and `fresh` phase tabs, both schemes. The kind label became inline, so each item's
   second line wrapped back under the label and the list read as a ragged paragraph. Phones now
   keep the label, at its usual .72rem, in its own narrower column with the text hanging beside
   it. Serves: type and spacing (a list whose items line up). The small-text floor (.7rem) is now
   a check in `tests/test_show_standards.py`.
10. **Graph nodes padded to the tallest title in the graph.** 390 only (all states with a graph;
    worst in `planned` and `running`), both schemes. At 390 one long title ran to five lines, so
    every node was five lines tall, and "1 · Define the offline record schema" floated over three
    blank lines. Each row of the graph is now as tall as its own titles need. Serves: Checklist 7
    (spacing rhythm).
11. **A number split from its word.** 390 only, `planned` phase tab (Phase 5), both schemes. The
    phase card's facts broke as "· 2" / "deliverables" and could split "40" / "min". Numbers
    in the facts line now keep their word. The standard gained the rule (Type, spacing and
    shape).
12. **Pending dots nearly invisible in light.** Light (both widths), every state with a pending
    phase: the progress line and the tab bar. Pending dots were `--line` (#e2e1ea) on #fbfbfd,
    so "4 phases, none run yet" and most tabs had a blank where the dot should be. Pending is now
    a hollow `--muted` ring in both schemes; running, passed and spec-defect dots are unchanged.
    The colour standard now says so.
13. **Deliverable labels went into comment quotes.** Interaction, `planned` and `fresh`
    Overview, What this nebula delivers. Selecting an item quoted "New Phase 1 · A versioned
    record..." with the page's own label and phase number. They can no longer be selected, and
    are left out of quotes and change diffs like the mark. Covered by
    `test_browser_deliverable_labels_stay_out_of_quotes`. The standard ("Where personality goes")
    now names them. A comment someone already made with the labels in its quote is shown as
    "text has changed" and jumps to its section.
14. **A finished nebula said only "Nothing needs you right now."** `done`, Overview, dark and
    light, both widths: the same words as a nebula mid-run, as if it were a leftover of the busy
    state. Once every phase passed it says "Nothing needs you: every phase passed." Serves:
    Checklist 6 (finished states feel cared for).

`skills/show/SKILL.md` and `README.md` still describe the page truly, so neither changed, and
`evals/skills/show/` is untouched.
