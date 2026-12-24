// A phase that waits for the person because the plan itself is in question. Quasar has no place to
// record an answer, so there is nothing to choose here: it is given in the terminal.

import { h, icon } from "/components.js";
import { openInRex } from "/session-panel.js";

// `report` is the number of the phase's defect report, or null when there is none to read.
export function decision({ nebula, phase, note, report, session, here = false }) {
  const evidence = `${nebula.address}/evidence/${encodeURIComponent(phase.id)}`;
  return h("section", { class: "panel needs", "aria-label": `Needs you: ${phase.title}` },
    h("h2", { class: "label need" }, icon("star"), "Needs you"),
    h("h3", {}, `Phase ${phase.n}: ${phase.title}`),
    h("p", { class: "words" }, note || "The agent found a problem in the plan and left no note."),
    h("p", { class: "muted" }, "The answer is given in the terminal: tell the agent that plans this nebula what you decide."),
    report === null && h("p", { class: "stale" }, icon("alert"), "Its report was not kept, or can't be read."),
    h("div", { class: "actions" },
      report !== null && !here && h("a", { class: "button main big", href: `${evidence}/defect-${report}` }, "Read the report"),
      session && openInRex(session)));
}
