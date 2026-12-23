// The screens of addresses that no other screen has yet, and of addresses that don't exist.

import { companionButton, h, heading, notice, screenHead, stageBadge, when, fullTime } from "/components.js";
import { besideSession, sessionPanel } from "/session-panel.js";

const NAMES = { evidence: "Evidence", dream: "Dream", plan: "Plan",
  changes: "Changes", comments: "Comments", run: "Run" };

const unavailable = (name) => notice(`${name} isn't available yet`,
  h("p", {}, "This part of Studio isn't built. The nebula can be read and steered from the terminal as before."));

export function placeholderScreen(route, studio) {
  if (!route) {
    const title = heading("Nothing here");
    return { page: "Nothing here", heading: title, sources: [], node: h("div", { class: "screen" }, screenHead(title),
      notice("There is nothing at this address", h("p", {}, h("a", { href: "#/inbox" }, "Open the inbox")))) };
  }
  const name = NAMES[route.name];
  if (!route.nebula) {
    const title = heading(name);
    return { page: name, heading: title, sources: [],
      node: h("div", { class: "screen" }, screenHead(title), unavailable(name)) };
  }
  const title = heading(route.nebula);
  const facts = h("div", { class: "facts" });
  const panel = sessionPanel(studio, { project: route.project, name: route.nebula });
  const node = h("div", { class: "screen" }, screenHead(title),
    besideSession(panel, facts, unavailable(name), h("div", { class: "actions" }, companionButton(studio))));
  const path = `/api/nebulas/${encodeURIComponent(route.project)}/${encodeURIComponent(route.nebula)}`;

  function show(nebula) {
    title.textContent = nebula.title;
    studio.name(nebula.title);
    const phase = route.name === "evidence" && route.parts[0];
    const known = nebula.doc?.phases.find((p) => p.id === phase);
    const unknown = nebula.doc ? `This nebula has no phase ${phase}` : `Phase ${phase}`;
    facts.replaceChildren(...[
      h("p", { class: "meta" }, stageBadge(nebula.stage), when(nebula.updated_at)),
      phase && h("p", {}, known ? `Phase ${known.n}: ${known.title}` : unknown),
      nebula.stale && h("p", { class: "stale" }, `Not current since ${fullTime(nebula.stale.since)}: ${nebula.stale.reason}`),
    ].filter(Boolean));
  }

  function refuse(error) {
    facts.replaceChildren(h("p", { class: "stale" }, `This nebula can't be shown: ${error.message}.`));
  }

  return { page: route.nebula, project: route.project, heading: title, node,
    sources: [[path, { show, refuse }], [`${path}/session`, { slow: true, show: panel.show, refuse: panel.refuse }]] };
}
