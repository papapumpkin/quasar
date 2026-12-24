// The plan of a nebula as it is now: its goal and decisions first, a line per phase that opens, and
// the rest of the spec folded away.

import { approval } from "/approve.js";
import { h, hiddenText, icon, keep, notice, swap } from "/components.js";
import { commentPlace, unsentComments } from "/compose.js";
import { nebulaOf, nebulaScreen, plural } from "/frame.js";
import { howToStart } from "/lists.js";
import { prose, selectedIn } from "/prose.js";

const FIRST = ["Decisions worth reviewing", "Goal", "Constraints", "Decisions"];
const SIGNS = { Goal: "star", Constraints: "alert", Decisions: "check", "Decisions worth reviewing": "check" };

export function planScreen(route, studio) {
  const nebula = nebulaOf(route);
  const absent = h("div");
  const first = h("div", { class: "sections early" });
  const phases = h("div", { class: "phases" });
  const phaseTitle = h("h2", { class: "label need" }, icon("nebulas"), "Phases");
  const phaseGroup = h("section", { hidden: true, "aria-label": "Phases" }, phaseTitle, phases);
  const rest = h("div", { class: "sections" });
  const restGroup = h("section", { hidden: true, "aria-label": "More of the plan" }, h("h2", { class: "label muted" }, "More of the plan"), rest);
  const warnings = h("div");
  const lost = h("div", { class: "sections" });
  const review = h("p");
  const approving = approval(studio, nebula);
  const node = h("div", { class: "plan" }, absent, first, phaseGroup, restGroup, warnings, lost, review, approving.node);
  let snapshot = null, plan = null, edited = new Map(), dependencies = new Map();

  // A section with its text, the mark that it changed, and the way to comment on it. `name` stands
  // for its title where that was said already.
  function part(section, level, name = null) {
    const mark = h("span", { class: "mark" });
    const body = h("div");
    const words = h("span", {}, name ?? section.title);
    let current = section, quote = "";
    const opener = h("button", { type: "button", class: "square comment", "aria-label": `Comment on ${section.path}`, on: {
      pointerdown() { quote = selectedIn(body); },   // a phone drops the selection before the click
      click() {
        writing.open(current, plan.revision, selectedIn(body) || quote);
        quote = "";
      },
    } }, icon("comment"));
    const writing = commentPlace(studio, nebula, section.id, opener);
    const sign = level === "h2" && SIGNS[section.title];
    const head = h("div", { class: "part-head" }, h(level, { class: level === "h2" && "label need" }, sign && icon(sign), words), mark, opener);
    const node = h("section", { class: "part", "aria-label": section.path }, head, body, writing.node);
    return { node, mark, opener, writing, body, update(next) {
      current = next;
      words.textContent = name ?? next.title;
      opener.setAttribute("aria-label", `Comment on ${next.path}`);
      swap(body, next.html, () => next.html && prose(next.html));
      swap(mark, edited.get(next.id), () => edited.has(next.id) && [icon("plus", "live"),
        h("a", { href: `${nebula.address}/changes` }, edited.get(next.id) === "added" ? "New" : "Changed", hiddenText(` since your last review: ${next.title}`))]);
      writing.now(plan.revision);
    } };
  }

  // The same, folded until the person opens it.
  function folded(section) {
    const inner = part(section, "h3", "What it says");
    const title = h("strong", {}, section.title);
    const changed = h("span", { class: "mark" });
    const node = h("details", { class: "folded" }, h("summary", {}, title, changed), inner.node);
    if (inner.writing.node.querySelector("form")) node.open = true;   // an unsent comment is in it
    return { node, update(next) {
      title.textContent = next.title;
      swap(changed, edited.has(next.id), () => edited.has(next.id) && [icon("plus", "live"), "Changed"]);
      inner.update(next);
    } };
  }

  function phase(card) {
    const number = h("span", { class: "number" });
    const title = h("strong");
    const after = h("span", { class: "meta" });
    const changed = h("span", { class: "mark" });
    const own = part(card, "h3", "The whole phase");
    const parts = h("div", { class: "sections" });
    const node = h("details", { class: "phase", id: card.id }, h("summary", {}, number, h("span", { class: "item-text" }, title, after), changed, icon("chevron")),
      own.node, parts);
    return { node, update(next) {
      const [, n, name] = next.title.match(/^Phase (\d+): (.*)$/s);
      const inside = plan.sections.filter((s) => s.parent === next.id);
      const touched = [next, ...inside].some((s) => edited.has(s.id));
      number.textContent = n.padStart(2, "0");
      title.textContent = name;
      after.textContent = dependencies.get(next.id) ?? "";
      swap(changed, touched, () => touched && [icon("plus", "live"), "Changed"]);
      own.update(next);
      keep(parts, inside, (s) => s.id, (s) => part(s, "h3"));
      if (!node.touched && node.querySelector("form")) node.open = true;   // an unsent comment is in it
      node.touched = true;
    } };
  }

  // Unsent comments on sections that the plan no longer has.
  function lostPart(draft) {
    const writing = commentPlace(studio, nebula, draft.section);
    return { node: h("section", { class: "part", "aria-label": `Unsent comment on ${draft.path}` },
      h("h3", {}, `Your unsent comment on ${draft.path}, which isn't in the plan any more`), writing.node), update() { writing.now(plan.revision); } };
  }

  // The snapshot and the plan are asked for apart, so for a moment one may be newer than the other.
  function drawAbsence() {
    const empty = snapshot?.stage === "empty";
    const missing = snapshot?.doc === null && (empty ? plan?.revision === null : !plan?.revision);
    swap(absent, [missing, empty], () => missing && (empty
      ? notice("No plan yet", h("p", {}, "This nebula has no plan yet. It appears here as your agent writes it."), howToStart())
      : notice("The plan can't be read", h("p", {}, "The reason is above. Studio keeps looking, and shows the plan as soon as it can be read."))));
  }

  function draw() {
    drawAbsence();
    if (!plan) return;
    const top = plan.sections.filter((s) => !s.parent);
    const cards = top.filter((s) => s.card);
    const early = FIRST.flatMap((title) => top.filter((s) => s.title.toLowerCase() === title.toLowerCase()));
    const id = (section) => section.id;
    keep(first, early, id, (s) => part(s, "h2"));
    keep(phases, cards, id, phase);
    const others = top.filter((s) => !cards.includes(s) && !early.includes(s));
    keep(rest, others, id, folded);
    phaseGroup.hidden = !cards.length;
    restGroup.hidden = !others.length;
    swap(warnings, plan.warnings, () => plan.warnings.length > 0 && h("details", { class: "folded" },
      h("summary", {}, h("strong", {}, plural(plan.warnings.length, "validation warning"))), h("ul", { class: "plain" }, plan.warnings.map((w) => h("li", {}, w)))));
    const known = new Set(plan.sections.map(id));
    keep(lost, plan.revision ? unsentComments(nebula).filter((draft) => !known.has(draft.section)) : [], (draft) => draft.section, lostPart);
    swap(review, edited.size, () => edited.size > 0 && h("a", { class: "button big", href: `${nebula.address}/changes` },
      `Review ${plural(edited.size, "change")}`));
  }

  return nebulaScreen(route, studio, {
    node, showSession: approving.showSession,
    show(next) {
      snapshot = next;
      dependencies = new Map((snapshot.doc?.phases ?? []).map((p) => [`phase-${p.id}`,
        (p.deps.length ? `After ${p.deps.join(", ")}` : "Depends on nothing") + (p.lands ? "" : " · does not land")]));
      approving.show(snapshot);
      draw();
    },
    sources: [
      [`${nebula.path}/plan`, { show(answer) {
        plan = answer;
        draw();
        approving.onPage(plan.revision);
      } }],
      [`${nebula.path}/changes`, { show({ changes }) {
        edited = new Map(changes.map((change) => [change.section, change.kind]));
        draw();
      } }],
    ],
  });
}
