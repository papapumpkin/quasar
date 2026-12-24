// Dream: what past nebulas taught, the ideas worth testing and the drafts made of them. It is read
// when the screen opens and on Refresh.

import { fill, h, heading, icon, notice, row, swap, when } from "/components.js";
import { draftScreen } from "/draft.js";
import { dreamHead, loader, parts, seen } from "/dream-parts.js";
import { filtered } from "/filter.js";
import { findingScreen } from "/finding.js";
import { labelOf, listTop, noMatches, noProjects, projectSelect } from "/lists.js";
import { address } from "/router.js";

const GROUPS = [["lesson", "Lessons", "star", "need"], ["watching", "Watching", null, "action"], ["idea", "Ideas to test", null, "action"],
  ["review", "Found again in reviews", "star", "need"], ["draft", "Your drafts", null, "action"]];
const SIGNS = { lesson: "dream", watching: "circle", idea: "plus", review: "alert", draft: "file" };
const FEW = 3;   // notes that are open at once

export function dreamScreen(route, studio) {
  const [project, id, draft] = route.parts;
  if (project && id === "draft" && draft) return draftScreen(studio, project, draft);
  return project && id ? findingScreen(studio, project, id) : listScreen(route, studio);
}

function listScreen(route, studio) {
  const title = heading("Dream");
  const select = projectSelect("wide");
  const top = listTop();
  const empty = h("div");
  const noteList = h("ul", { class: "plain" });
  const noteCount = h("strong");
  const notes = h("details", { class: "folded", hidden: true }, h("summary", {}, noteCount), noteList);
  const groups = GROUPS.map(([id, words, sign, tone]) => {
    const count = h("span");
    const list = h("ul", { class: "items" });
    return { id, count, list, node: h("section", { class: "panel group", "aria-labelledby": `group-${id}`, hidden: true },
      h("h2", { class: `label ${tone}`, id: `group-${id}` }, sign && icon(sign), words, count), list) };
  });
  let answer = null;

  // Everything of one project, or why it can't be read.
  async function readProject({ id }) {
    const query = `?project=${encodeURIComponent(id)}`;
    try {
      const [dream, drafts] = await Promise.all([studio.read(`/api/dream${query}`), studio.read(`/api/drafts${query}`)]);
      const made = drafts.drafts.map((d) => ({ id: d.id, source: "draft", title: d.finding_title, updated_at: d.updated_at }));
      return { rows: [...dream.findings, ...made].map((r) => ({ ...r, project: id })), notes: [...dream.messages, ...drafts.messages] };
    } catch (error) {
      if (error.status === 401) throw error;
      return { rows: [], notes: [], reason: error.message.replace(/\.$/, "") };
    }
  }

  async function load() {
    const { projects } = await studio.read("/api/projects");
    const read = await Promise.all(projects.map(readProject));
    return { projects, rows: read.flatMap((r) => r.rows), notes: read.flatMap((r, i) => r.notes.map((text) => ({ project: projects[i].id, text }))),
      unavailable: read.flatMap((r, i) => (r.reason ? [{ project: projects[i].id, reason: r.reason }] : [])) };
  }

  function build(item) {
    const { title: words, compare } = parts(item);
    const made = item.source === "draft";
    return row({ href: address("dream", item.project, ...(made ? ["draft"] : []), item.id), sign: SIGNS[item.source],
      tone: item.source === "review" ? "need" : "action", title: words,
      detail: made ? "Draft experiment" : compare ? `Compare: ${compare}` : seen(item),
      meta: made ? [`${item.label} · `, when(item.updated_at)]
        : [`${item.label} · ${item.source === "review" ? `${item.seen_in[0]}, phase ${item.sources[0].phase}` : item.id}`] });
  }

  function update() {
    if (!answer) return;
    const { projects, unavailable } = answer;
    const label = (r) => ({ ...r, label: labelOf(projects, r.project) });
    const rows = filtered(answer.rows).map(label);
    select.update(projects);
    top.update(answer);
    for (const { id, count, list, node } of groups) {
      const mine = rows.filter((r) => r.source === id);
      fill(list, mine, (r) => `${r.project}/${r.id}`, build);
      count.textContent = `· ${mine.length}`;
      node.hidden = !mine.length;
    }
    const said = filtered(answer.notes.map((n) => ({ ...n, title: n.text }))).map(label);
    swap(noteList, said, () => said.map((n) => h("li", {}, projects.length > 1 && h("strong", {}, `${n.label}: `), n.text)));
    noteCount.textContent = `About these records · ${said.length}`;
    if (notes.hidden) notes.open = said.length <= FEW;
    notes.hidden = !said.length;
    const state = !projects.length ? "no-projects" : rows.length ? "" : answer.rows.length ? "no-matches" : "empty";
    swap(empty, [state, unavailable.length > 0], () => ({
      "no-projects": noProjects, "no-matches": noMatches,
      empty: () => notice(unavailable.length ? "Nothing learned in the projects that can be read" : "Nothing learned yet",
        h("p", {}, "Lessons appear here once past nebulas have taught some, and findings once two reviews of a phase repeat one.")),
    }[state]?.()));
  }

  const reader = loader(load, (got) => { answer = got; update(); });
  return {
    page: "Dream", heading: title, update, sources: [], loaded: reader.loaded,
    node: h("div", { class: "screen" }, dreamHead(title, select.node), h("p", { class: "lead" }, "What past nebulas taught, and where it was found."),
      route.said && h("p", { role: "status" }, route.said), reader.node, ...top.nodes, empty, ...groups.map((group) => group.node), notes),
  };
}
