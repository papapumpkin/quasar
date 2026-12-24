// One finding: the reviews and defect reports it comes from, what became of that work, and the way
// to a draft of an experiment.

import { Unreachable } from "/api.js";
import { badge, button, command, h, heading, icon, sentence, swap, when } from "/components.js";
import { draftText } from "/draft.js";
import { dreamHead, loader, parts, seen } from "/dream-parts.js";
import { shortSha } from "/phases.js";
import { keptTexts, setText } from "/places.js";
import { address } from "/router.js";

const KINDS = { lesson: "Recurring finding", review: "Recurring finding", watching: "Watching", idea: "Idea to test" };
const REQUEST = "draft-request";   // the name under which the browser keeps the request ID
const FEW = 8;   // possible sources shown at once
const REJECTED = "“Rejected in review” means that a reviewer failed that round. The work may have been corrected since.";
const LABELS = {
  rejected: ["Rejected in review", "alert", "need"], reverted: ["Reverted after landing", "alert", "pink"], changed: ["Changed later", "branch", "live"],
};

const nameOf = ({ kind, phase, round }) => `Phase ${phase} · ${kind === "round" ? "review" : "defect report"} ${round}`;

export function findingScreen(studio, project, id) {
  const place = address("dream", project, id);
  const title = heading("Dream");
  const about = h("div", { class: "finding" });
  const beyond = h("div", { class: "finding" });
  const drafts = h("div");
  const said = h("p", { class: "result", role: "status" });
  const start = button("Draft experiment", draft, "main big");
  const drafting = h("section", { class: "drafting", "aria-label": "Draft experiment", hidden: true }, drafts, start, said);
  let found = null, busy = false, gone = false;

  async function draft() {
    if (busy) return;
    busy = true;
    said.textContent = "";
    const request = keptTexts(place)[REQUEST] ?? crypto.randomUUID();
    setText(REQUEST, request, place);   // until Studio answers, so asking again never makes a second draft
    try {
      const made = await studio.send("/api/drafts", { request_id: request, project, finding: id, text: draftText(found) });
      setText(REQUEST, "", place);
      if (!gone) location.hash = address("dream", project, "draft", made.id);
    } catch (error) {
      if (error.status !== 401) said.textContent = error instanceof Unreachable
        ? "Studio didn't answer, so it isn't known whether the draft was made. Trying again never makes a second one." : sentence(error.message);
    }
    busy = false;
  }

  function source(s) {
    const text = h("span", { class: "item-text" }, h("strong", {}, s.nebula), h("span", { class: "meta" }, nameOf(s)),
      s.excerpt && h("span", { class: "item-detail" }, s.excerpt));
    const marks = h("span", { class: "marks" }, s.link === "candidate" && badge("Possible source", "circle", "muted"),
      s.verdict === "fail" && badge(...LABELS.rejected), s.verdict === "pass" && badge("Passed review", "check", "done"),
      !s.available && badge("Not available", "alert", "pink"));
    if (!s.available) return h("li", { class: "source" }, h("div", { class: "source-link" }, icon("code", "muted"), text, marks));
    const which = s.kind === "round" ? String(s.round) : `defect-${s.round}`;
    return h("li", { class: "source" }, h("a", { class: "source-link", href: address("n", project, s.nebula, "evidence", s.phase, which) },
      icon("code", "action"), text, marks, icon("out", "live")));
  }

  function sources(name, words, list, ...explained) {
    return list.length > 0 && h("section", { "aria-labelledby": name }, h("h3", { class: "label action", id: name }, words, ` · ${list.length}`),
      explained.map((text) => text && h("p", { class: "muted" }, text)), h("ul", { class: "sources" }, list.slice(0, FEW).map(source)),
      list.length > FEW && h("details", { class: "folded" }, h("summary", {}, h("strong", {}, `${list.length - FEW} more`)), h("ul", { class: "sources" }, list.slice(FEW).map(source))));
  }

  const commits = (list) => h("ul", { class: "plain" }, list.map((c) => h("li", {}, command(c.sha), ` ${c.subject}`, c.date && ` (${c.date})`)));

  function outcome({ nebula, phase, commit, merged, reverts, follow_ups: later, reason }) {
    const what = merged === null ? h("p", {}, `Not known. ${reason}`) : merged === false ? h("p", {}, "Its commit isn't on the base branch yet.")
      : !reverts.length && !later.length && h("p", {}, "It landed, and no later commit is known to revert it or to change its files within 30 days.");
    return h("li", { class: "outcome" }, h("strong", {}, `${nebula} · phase ${phase}`), commit && h("p", { class: "meta" }, "Commit ", command(shortSha(commit))), what,
      reverts.length > 0 && [badge(...LABELS.reverted), h("p", {}, "A later commit takes this work back."), commits(reverts)],
      later.length > 0 && [badge(...LABELS.changed), h("p", {}, "Later commits changed the same files. That alone doesn't mean there was a bug."), commits(later)]);
  }

  function describe() {
    const { title: words, compare } = parts(found);
    const exact = found.sources.filter((s) => s.link === "exact");
    return [
      h("div", {}, h("p", { class: "label need" }, icon("star"), KINDS[found.source]), h("h2", { class: words.length > 120 && "long" }, words),
        h("p", { class: "meta" }, seen(found)), h("p", { class: "meta" }, `${found.source === "review" ? "Found in" : `${found.id} · Noted in`} ${found.seen_in.join(", ") || "no nebula"}`)),
      compare && h("p", {}, h("strong", {}, "Compare: "), compare),
      found.catch && h("p", {}, h("strong", {}, "What would catch it: "), found.catch),
      sources("exact", "Where it was found", exact, exact.some((s) => s.verdict === "fail") && REJECTED),
      !found.sources.length && h("p", { class: "muted" }, "No review or defect report is known for it.")];
  }

  function describeMore() {
    const possible = found.sources.filter((s) => s.link === "candidate");
    return [
      sources("possible", "Possible sources", possible, "These reviews failed in nebulas the entry names, but it doesn't say that it comes from them.",
        possible.length === found.sources.length && REJECTED),
      found.references.length > 0 && h("section", { "aria-labelledby": "references" }, h("h3", { class: "label action", id: "references" }, "It also refers to"),
        h("ul", { class: "plain" }, found.references.map((text) => h("li", {}, text)))),
      found.outcomes.length > 0 && h("section", { "aria-labelledby": "outcomes" }, h("h3", { class: "label action", id: "outcomes" }, "What became of the work"),
        h("ul", { class: "outcomes" }, found.outcomes.map(outcome)))];
  }

  async function load() {
    const [finding, kept] = await Promise.all([studio.read(`/api/dream/${encodeURIComponent(project)}/${encodeURIComponent(id)}`),
      studio.read(`/api/drafts?project=${encodeURIComponent(project)}`)]);
    return { finding, mine: kept.drafts.filter((d) => d.finding === id) };
  }

  const reader = loader(load, ({ finding, mine }) => {
    found = finding;
    swap(about, finding, describe);
    swap(beyond, finding, describeMore);
    swap(drafts, mine, () => mine.map((d) => h("p", {}, h("a", { class: "button", href: address("dream", project, "draft", d.id) }, "Open your draft of ", when(d.updated_at)))));
    drafting.hidden = false;
  });
  return {
    page: "Dream", project, heading: title, sources: [], loaded: reader.loaded, leave: () => { gone = true; },
    node: h("div", { class: "screen" }, dreamHead(title), about, drafting, beyond, reader.node,
      h("div", { class: "actions" }, h("a", { class: "button", href: "#/dream" }, "All findings"))),
  };
}
