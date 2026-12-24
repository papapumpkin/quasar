// The latest check and review of the phases of every project, those that disagree first.

import { badge, fill, h, heading, icon, notice, row, screenHead, swap, when } from "/components.js";
import { labelOf } from "/lists.js";
import { shortSha } from "/phases.js";
import { address } from "/router.js";

const said = (what, result) => `${what} ${result ? (result.ok ? "passed" : "failed") : "not known"}`;

export function resultsScreen(route, studio) {
  const title = heading("Evidence");
  const none = h("div", {}, h("p", { class: "lead" }, "Reading the results."));
  const unread = h("ul", { class: "unread" });
  const groups = [["disagree", "Checks passed, review failed", "need", "star"], ["others", "Other results", "action", null]].map(([id, words, tone, sign]) => {
    const count = h("span");
    const list = h("ul", { class: "items" });
    return { id, count, list, node: h("section", { class: "panel group", "aria-labelledby": `group-${id}`, hidden: true },
      h("h2", { class: `label ${tone}`, id: `group-${id}` }, sign && icon(sign), words, count), list) };
  });
  let projects = null, answer = null;

  function build(result) {
    const failed = [result.check, result.review].some((r) => r && !r.ok);
    const [sign, tone] = failed ? ["alert", "need"] : result.review ? ["check", "done"] : ["circle", "muted"];
    return row({ href: address("n", result.project, result.nebula, "evidence", result.phase), sign, tone, title: result.title,
      detail: `${said("Checks", result.check)}, ${said("Review", result.review).toLowerCase()}`,
      meta: [`${result.label} · ${result.nebula} · ${shortSha(result.sha)}`, result.at && " · ", result.at && when(result.at)].filter(Boolean),
      badge: result.disagrees && badge("Disagree", "alert", "need") });
  }

  function draw() {
    if (!projects || !answer) return;
    const rows = answer.results.map((r) => ({ ...r, label: labelOf(projects, r.project) }));
    for (const { id, count, list, node } of groups) {
      const mine = rows.filter((r) => r.disagrees === (id === "disagree"));
      fill(list, mine, (r) => JSON.stringify([r.project, r.nebula, r.phase]), build);
      count.textContent = `· ${mine.length}`;
      node.hidden = !mine.length;
    }
    swap(none, [rows.length, projects.length], () => !rows.length && notice("No results yet",
      h("p", {}, "Checks and reviews appear here once a run of one of your nebulas makes them.")));
    swap(unread, [answer.unavailable, projects], () => answer.unavailable.map((u) => h("li", {}, icon("alert", "pink"),
      h("span", {}, h("strong", {}, `${labelOf(projects, u.project)} can't be read fully`), ` ${u.reason}.`))));
  }

  return {
    page: "Evidence", heading: title,
    node: h("div", { class: "screen" }, screenHead(title), h("p", { class: "lead" }, "The latest check and review of each phase."), unread, none,
      ...groups.map((group) => group.node)),
    sources: [["/api/inbox", { show(got) { projects = got.projects; draw(); } }], ["/api/evidence", { show(got) { answer = got; draw(); } }]],
  };
}
