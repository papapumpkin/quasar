// What the inbox and the list of nebulas share: the project filter, what is filtered, what can't be
// read and what to say when there is nothing.

import { command, h, icon, notice, swap } from "/components.js";
import { filter, onFilter, setFilter } from "/filter.js";

const everything = () => setFilter({ project: "", search: "" });

export const labelOf = (projects, id) => projects.find((p) => p.id === id)?.label ?? id;

// A labelled choice of the project to show. `update(projects)` keeps its options right.
export function projectSelect(className) {
  const select = h("select", { on: { change: () => setFilter({ project: select.value }) } });
  const node = h("label", { class: `project-select ${className}` }, h("span", {}, "Project"), select);
  const choose = () => { select.value = filter.project; };
  onFilter(choose);
  return {
    node,
    update(projects) {
      const content = JSON.stringify(projects);
      if (select.builtFrom !== content) {
        select.builtFrom = content;
        select.replaceChildren(h("option", { value: "" }, "All projects"),
          ...projects.map((p) => h("option", { value: p.id }, p.label)));
      }
      choose();
    },
  };
}

// Above a list: what it is narrowed to, and the projects that can't be read.
export function listTop() {
  const narrowed = h("div", { class: "narrowed" });
  const unread = h("ul", { class: "unread" });
  return {
    nodes: [narrowed, unread],
    update({ projects, unavailable }) {
      const label = filter.project && labelOf(projects, filter.project);
      const words = filter.search.trim();
      swap(narrowed, [label, words], () => (label || words) && [
        h("p", {}, "Showing only ", [label, words && `titles with “${words}”`].filter(Boolean).join(", ")),
        h("button", { type: "button", on: { click: everything } }, "Show everything")]);
      const missing = unavailable.filter((u) => !filter.project || u.project === filter.project);
      swap(unread, [missing, projects], () => missing.map((u) => h("li", {}, icon("alert", "pink"),
        h("span", {}, h("strong", {}, `${labelOf(projects, u.project)} can't be read`), ` ${u.reason}.`))));
    },
  };
}

export const reading = () => h("p", { class: "lead" }, "Reading the nebulas.");

export function noProjects() {
  return notice("Studio has no projects yet",
    h("p", {}, "In a repository, run ", command("quasar.py studio add"), ". Its nebulas then appear here."));
}

export function noMatches() {
  return notice("Nothing matches", h("p", {}, "Other items are hidden. Choose “Show everything” above to see them."));
}

export function howToStart() {
  return h("p", {}, "Start one with ", h("a", { href: "#/new" }, "New nebula"), ", or type ",
    command("/quasar:nebula"), " in a Claude Code or Codex session.");
}
