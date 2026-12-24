// What the screens of one nebula share: its title and stage, the tabs, what is wrong with it, and the
// session it is planned in.

import { companionButton, fullTime, h, heading, hiddenText, icon, sentence, stageBadge, swap, when } from "/components.js";
import { shortRevision } from "/compose.js";
import { quasar } from "/motif.js";
import { address } from "/router.js";
import { sessionPanel } from "/session-panel.js";

const TABS = [["plan", "Plan", "file"], ["changes", "Changes", "branch"], ["comments", "Comments", "comment"], ["run", "Run", "runs"]];

export const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
export const isOpen = (comment) => !comment.resolved;

// Where a nebula is: `path` on the server, `address` in the page.
export function nebulaOf({ project, nebula }) {
  return { project, name: nebula, address: address("n", project, nebula),
    path: `/api/nebulas/${encodeURIComponent(project)}/${encodeURIComponent(nebula)}` };
}

// A screen of the nebula in `route`, showing `node`. Optional: `show(snapshot)`, `showSession(session)`
// and `sources` as a screen has them. The evidence of a phase belongs to the tab Run.
export function nebulaScreen(route, studio, { node, show, showSession, sources = [], leave }) {
  const nebula = nebulaOf(route);
  const title = heading(route.nebula);
  const stage = h("span", { class: "stage-mark" });
  const facts = h("div", { class: "facts" });
  const panel = sessionPanel(studio, { project: nebula.project, name: nebula.name });
  const counts = Object.fromEntries(TABS.map(([name]) => [name, h("span", { class: "count", hidden: true })]));
  const tabs = h("nav", { class: "nebula-tabs", "aria-label": "Nebula" }, TABS.map(([name, words, sign]) =>
    h("a", { href: `${nebula.address}/${name}`, "aria-current": route.name === name ? "page" : route.name === "evidence" && name === "run" && "true" }, icon(sign), h("span", {}, words), counts[name])));
  const count = (name, n, word) => swap(counts[name], n, () => n > 0 && [String(n), hiddenText(` ${n === 1 ? word : `${word}s`}`)]);

  function showNebula(snapshot) {
    title.textContent = snapshot.title;
    studio.name(snapshot.title);
    const { stage: stands, revision, updated_at: updated, stale, errors } = snapshot;
    swap(stage, stands, () => stageBadge(stands));
    swap(facts, [revision, updated, stale, errors], () => [
      h("p", { class: "meta" }, revision && h("span", {}, `Version ${shortRevision(revision)}`), h("span", {}, "Changed ", when(updated))),
      stale && h("p", { class: "stale" }, icon("alert"), `Not current since ${fullTime(stale.since)}: ${stale.reason}`),
      errors.length > 0 && h("div", { class: "errors" }, h("p", {}, icon("alert", "need"), "The plan isn't valid yet, so it can't be approved or run."),
        h("ul", {}, errors.map((error) => h("li", {}, error)))),
    ]);
    count("comments", snapshot.comments.filter(isOpen).length, "open comment");
    show?.(snapshot);
  }

  function refuse(error) {
    facts.builtFrom = null;
    facts.hidden = false;
    facts.replaceChildren(h("p", { class: "stale" }, `This nebula can't be shown: ${sentence(error.message)}`));
    node.hidden = true;
  }

  return {
    page: route.nebula, project: route.project, heading: title, leave,
    node: h("div", { class: "screen" }, h("div", { class: "beside" }, panel.fold, panel.node, h("div", { class: "beside-main pane" },
      tabs, h("header", { class: "screen-head" }, title, stage, quasar("large", 900)), facts, node,
      h("div", { class: "actions" }, companionButton(studio))))),
    sources: [
      [nebula.path, { show(snapshot) { node.hidden = false; showNebula(snapshot); }, refuse }],
      [`${nebula.path}/changes`, { show: ({ changes }) => count("changes", changes.length, "change") }],
      [`${nebula.path}/session`, { slow: true, refuse: panel.refuse, show(answer) { panel.show(answer); showSession?.(answer.session); } }],
      ...sources,
    ],
  };
}
