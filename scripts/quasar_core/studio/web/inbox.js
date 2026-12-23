// The inbox: what needs the person, what stopped, what runs, what finished since they left.

import { fill, h, heading, hiddenText, icon, notice, row, screenHead, swap, when } from "/components.js";
import { filtered } from "/filter.js";
import { howToStart, labelOf, listTop, noMatches, noProjects, projectSelect, reading } from "/lists.js";

const GROUPS = [["needs_you", "Needs you", "star", "need"], ["stopped", "Stopped", "alert", "pink"],
  ["running", "Running", "runs", "live"], ["since", "Since you left", null, "action"]];
const SIGNS = {
  approve: ["circle", "action"], resolve: ["alert", "need"], reply: ["comment", "action"],
  stopped: ["alert", "pink"], running: ["live", "live"], approved: ["circle", "live"], finished: ["check", "done"],
};

export function inboxScreen(route, studio) {
  const title = heading("Inbox");
  const select = projectSelect("wide");
  const top = listTop();
  const empty = h("div", {}, reading());
  const groups = GROUPS.map(([id, words, sign, tone]) => {
    const count = h("span");
    const list = h("ul", { class: "items" });
    const node = h("section", { class: `panel group ${id}`, "aria-labelledby": `group-${id}`, hidden: true },
      h("h2", { class: `label ${tone}`, id: `group-${id}` }, sign && icon(sign), words, count), list);
    return { id, count, list, node };
  });
  const asideCount = h("span");
  const asideList = h("ul", { class: "items" });
  const asideBox = h("details", { class: "panel aside", hidden: true },
    h("summary", {}, asideCount), asideList);
  let answer = null;

  function setAside(item, aside) {
    return h("button", { type: "button", class: "quiet", on: { click: () => studio.act("/api/inbox/set-aside", { key: item.key, aside }) } },
      aside ? "Set aside" : "Restore", hiddenText(`: ${item.title}, ${item.detail}`));
  }

  function build(item, action) {
    const [sign, tone] = SIGNS[item.kind];
    return row({ href: item.href, sign, tone, title: item.title, detail: item.detail, stale: item.stale,
      meta: [item.label, " · ", when(item.at)], action });
  }

  function update() {
    if (!answer) return;
    const named = (items) => filtered(items).map((item) => ({ ...item, label: labelOf(answer.projects, item.project) }));
    select.update(answer.projects);
    top.update(answer);
    let shown = 0;
    for (const { id, count, list, node } of groups) {
      const items = named(answer.groups[id]);
      const canWait = id === "needs_you" || id === "stopped";
      fill(list, items, (item) => item.key, (item) => build(item, canWait && setAside(item, true)));
      count.textContent = `· ${items.length}`;
      node.hidden = !items.length;
      shown += items.length;
    }
    const aside = named(answer.set_aside);
    fill(asideList, aside, (item) => item.key, (item) => build(item, setAside(item, false)));
    asideCount.textContent = `Set aside (${aside.length})`;
    asideBox.hidden = !aside.length;
    const any = GROUPS.some(([id]) => answer.groups[id].length);
    const state = !answer.projects.length ? "no-projects" : shown ? "" : any ? "no-matches" : "empty";
    swap(empty, [state, answer.unavailable.length > 0], () => ({
      "no-projects": noProjects, "no-matches": noMatches,
      empty: () => notice(answer.unavailable.length ? "Nothing needs you in the projects that can be read" : "Nothing needs you",
        h("p", {}, "No nebula is waiting, running or newly finished."), howToStart()),
    }[state]?.()));
  }

  return {
    page: "Inbox", heading: title, update,
    node: h("div", { class: "screen" }, screenHead(title, select.node),
      h("p", { class: "lead" }, "Work that needs your decisions."), ...top.nodes, empty,
      ...groups.map((group) => group.node), asideBox),
    sources: [["/api/inbox", { show(got) { answer = got; update(); studio.visit.shown(got.at); } }]],
    leave: () => studio.visit.left(),
  };
}
