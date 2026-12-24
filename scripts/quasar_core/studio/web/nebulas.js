// Every nebula of the projects, which the phone calls runs.

import { fill, h, heading, notice, row, screenHead, stageBadge, swap, when } from "/components.js";
import { filtered } from "/filter.js";
import { howToStart, labelOf, listTop, noMatches, noProjects, projectSelect, reading } from "/lists.js";
import { address } from "/router.js";

const RUN_BEGUN = ["running", "needs-planner", "finished"];

function progress(counts) {
  const all = Object.values(counts).reduce((sum, n) => sum + n, 0);
  return all ? `${counts.passed} of ${all} phases passed` : "No phases yet";
}

export function nebulasScreen(route, studio) {
  const title = heading(h("span", { class: "wide" }, "Nebulas"), h("span", { class: "narrow" }, "Runs"));
  const select = projectSelect("wide");
  const top = listTop();
  const empty = h("div", {}, reading());
  const groups = [["active", "Active", "live"], ["finished", "Finished", "action"]].map(([id, words, tone]) => {
    const count = h("span");
    const list = h("ul", { class: "items" });
    const node = h("section", { class: "panel group", "aria-labelledby": `group-${id}`, hidden: true },
      h("h2", { class: `label ${tone}`, id: `group-${id}` }, words, count), list);
    return { id, count, list, node };
  });
  let answer = null, projects = null;

  function build(nebula) {
    const tab = RUN_BEGUN.includes(nebula.stage) ? "run" : "plan";
    return row({ href: address("n", nebula.project, nebula.nebula, tab), sign: "nebulas", tone: "action",
      title: nebula.title, detail: progress(nebula.phase_counts), stale: nebula.stale,
      meta: [nebula.label, " · ", when(nebula.updated_at)], badge: stageBadge(nebula.stage) });
  }

  function update() {
    if (!answer || !projects) return;
    const rows = filtered(answer.nebulas).map((n) => ({ ...n, label: labelOf(projects, n.project) }));
    select.update(projects);
    top.update({ projects, unavailable: answer.unavailable });
    for (const { id, count, list, node } of groups) {
      const mine = rows.filter((n) => (n.stage === "finished") === (id === "finished"));
      fill(list, mine, (n) => `${n.project}/${n.nebula}`, build);
      count.textContent = `· ${mine.length}`;
      node.hidden = !mine.length;
    }
    const state = !projects.length ? "no-projects" : rows.length ? "" : answer.nebulas.length ? "no-matches" : "empty";
    swap(empty, [state, answer.unavailable.length > 0], () => ({
      "no-projects": noProjects, "no-matches": noMatches,
      empty: () => notice(answer.unavailable.length ? "No nebulas in the projects that can be read" : "No nebulas yet", howToStart()),
    }[state]?.()));
  }

  return {
    page: "Nebulas", heading: title, update,
    node: h("div", { class: "screen" }, screenHead(title, select.node), ...top.nodes, empty,
      ...groups.map((group) => group.node)),
    sources: [["/api/inbox", { show(got) { projects = got.projects; update(); } }],
      ["/api/nebulas", { show(got) { answer = got; update(); } }]],
  };
}
