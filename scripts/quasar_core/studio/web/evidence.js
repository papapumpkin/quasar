// What is known of one phase: its checks beside its review, what the review said of each criterion,
// and everything that happened, with each report and proof. An address may name an earlier review or
// a defect report.

import { badge, command, h, icon, keep, notice, sentence, swap, when } from "/components.js";
import { decision } from "/decision.js";
import { nebulaOf, nebulaScreen } from "/frame.js";
import { shortSha, standing } from "/phases.js";
import { recordText } from "/record.js";
import { openInRex } from "/session-panel.js";

const RESULTS = { pass: ["Passed", "check", "done"], fail: ["Failed", "alert", "need"], "not-reviewed": ["Not reviewed", "circle", "muted"] };
const SIGNS = { start: ["runs", "live"], restart: ["runs", "live"], defect: ["alert", "need"], land: ["nebulas", "done"] };
const NAMES = { review: "Read the report", defect: "Read the defect report", proof: "Read the proof", "archived-proof": "Read the proof",
  "latest-proof": "Read the proof" };
const OLDER = {
  "earlier-commit": "This review is of an earlier commit. The phase has moved on since.",
  "earlier-spec": "This review judged an earlier version of this phase's plan, or one that isn't known. Its numbers may mean other criteria than today's.",
};

const inLine = (text) => text.split("`").map((part, i) => (i % 2 ? command(part) : part));   // `code` as a plan writes it
const damage = (problem) => problem && h("p", { class: "stale" }, icon("alert"), problem);
const signOf = ({ kind, ok }) => SIGNS[kind] && (kind !== "land" || ok) ? SIGNS[kind] : ok ? ["check", "done"] : ok === null ? ["circle", "muted"] : ["alert", "need"];
const facts = ({ sha, at }) => h("p", { class: "meta" }, sha && ["Commit ", command(shortSha(sha))], sha && at && " · ", at && when(at));

export function evidenceScreen(route, studio) {
  const nebula = nebulaOf(route);
  const [id, which] = route.parts;
  const asked = which?.match(/^defect-(\d{1,3})$/)?.[1];
  const round = asked === undefined ? which : undefined;
  const path = `${nebula.path}/phases/${encodeURIComponent(id)}/evidence`;
  const address = `${nebula.address}/evidence/${encodeURIComponent(id)}`;
  const about = h("div", { class: "phase-head" });
  const needs = h("div");
  const defect = h("div");
  const results = h("div", { class: "pair" });
  const marks = h("div", { class: "explained" });
  const findings = h("div", { class: "sections" });
  const history = h("ol", { class: "history" });
  const historyGroup = h("section", { "aria-labelledby": "history", hidden: true }, h("h2", { class: "label action", id: "history" }, "Everything that happened"), history);
  const unread = h("div");
  const refused = h("div");
  const ways = h("div", { class: "actions" });
  const node = h("div", { class: "evidence" }, about, refused, needs, defect, results, marks, findings, historyGroup, unread, ways);
  let snapshot = null, answer = null, session = null;

  if (asked !== undefined) {
    defect.append(h("h2", {}, `Defect report ${Number(asked)}`), recordText(studio, path, { kind: "defect", number: Number(asked) }, "What the agent reported", true));
  }

  const reader = (record) => record && recordText(studio, path, record, NAMES[record.kind]);

  function card(entry, words, none) {
    return h("section", { class: "panel result-card", "aria-label": words }, entry
      ? [h("h2", {}, badge(entry.ok === null ? `${words} unknown` : `${words} ${entry.ok ? "passed" : "failed"}`, ...signOf(entry))), facts(entry),
        damage(entry.problem), entry.failed_commands.length > 0 && h("ul", { class: "failed" }, entry.failed_commands.map((c) => h("li", {}, command(c)))),
        reader(entry.record)]
      : [h("h2", {}, badge(`${words}: none`, "circle", "muted")), h("p", { class: "meta" }, none)]);
  }

  function criterion({ n, text, result, words }) {
    return h("li", { class: `panel criterion ${result}` }, h("div", { class: "criterion-head" }, h("span", { class: "number" }, `D${n}`), badge(...RESULTS[result])),
      h("p", { class: "criterion-text" }, inLine(text)),
      words && h("div", { class: "said-of" }, h("p", { class: "meta" }, "The reviewer"), h("p", { class: "words" }, inLine(words))));
  }

  // The review the address names, or the latest, and the last check it could have seen.
  function chosen(entries) {
    const at = round === undefined ? entries.findLastIndex((e) => e.kind === "review")
      : entries.findIndex((e) => e.kind === "review" && e.round === Number(round));
    const review = entries[at];
    const check = round === undefined ? entries.findLast((e) => e.kind === "check")
      : entries.slice(0, at).findLast((e) => e.kind === "check" && e.sha === review?.sha);
    return { review, check };
  }

  function drawFindings(review, { criteria, unlinked }) {
    const found = review?.findings;
    const order = [...criteria.filter((c) => c.result === "fail"), ...criteria.filter((c) => c.result !== "fail")];
    return [
      order.length > 0 && h("section", { "aria-labelledby": "criteria" }, h("h2", { class: "label need", id: "criteria" }, icon("star"), "Done when"),
        h("ul", { class: "criteria" }, order.map(criterion))),
      found && (found.proof_failure !== null || found.blocking.length > 0) && h("section", { class: "panel notice" }, h("h2", {}, "What else the review found"),
        found.proof_failure !== null && h("p", { class: "words" }, "The proof: ", inLine(found.proof_failure)),
        h("ul", { class: "plain" }, found.blocking.map((b) => h("li", {}, inLine(b))))),
      unlinked.length > 0 && h("section", { class: "panel notice" }, h("h2", {}, "Not linked to a criterion"),
        h("p", { class: "muted" }, "The review doesn't say which criterion these lines are about."), h("ul", { class: "plain" }, unlinked.map((line) => h("li", {}, inLine(line)))))];
  }

  function event(first) {
    const content = h("div", { class: "event-text" });
    const sign = h("span");
    return { node: h("li", { class: "event" }, sign, content), update(entry = first) {
      swap(sign, signOf(entry), () => icon(...signOf(entry)));
      swap(content, entry, () => [
        h("strong", {}, entry.kind === "review" && entry.round ? `Review ${entry.round}: ${entry.summary}` : entry.summary), facts(entry),
        entry.landed_as && h("p", {}, "Approved at ", command(shortSha(entry.sha)), ", landed as ", command(shortSha(entry.landed_as)), "."),
        damage(entry.problem), entry.failed_commands.length > 0 && h("ul", { class: "failed" }, entry.failed_commands.map((c) => h("li", {}, command(c)))),
        entry.kind === "review" && entry.round && String(entry.round) !== round
          && h("a", { class: "button", href: `${address}/${entry.round}` }, `See review ${entry.round} beside its checks`),
        reader(entry.record)]);
    } };
  }

  function draw() {
    const known = snapshot?.doc?.phases.find((p) => p.id === id);
    const run = snapshot?.run[id];
    swap(about, [known, run && standing(run), snapshot?.doc !== null], () => snapshot && [
      h("h2", {}, known ? `Phase ${known.n}: ${known.title}` : snapshot.doc ? `This nebula has no phase ${id}` : `Phase ${id}`),
      run && badge(...standing(run)), h("a", { class: "button", href: `${nebula.address}/run` }, "All phases")]);
    const link = session && [session.link, session.label];
    swap(ways, link, () => session && openInRex(session));
    if (!answer) return;
    const { timeline: { entries, unreadable_lines: bad }, criteria } = answer;
    const { review, check } = chosen(entries);
    const waiting = run?.status === "spec-defect" && known;
    const report = entries.findLast((e) => e.kind === "defect");
    const readable = report?.problem === null ? report.round : null;
    swap(needs, [waiting, run?.note, readable, link], () => waiting && decision({ nebula, phase: known, note: run.note, report: readable, session,
      here: asked !== undefined && Number(asked) === readable }));
    swap(results, [check, review], () => [card(check, "Checks", round === undefined ? "None has run yet." : "No check of this commit is known."),
      card(review, "Review", "Nobody has reviewed this phase yet.")]);
    swap(marks, [criteria.older, criteria.round, review?.landed_as, review?.sha, round], () => [
      round !== undefined && h("p", {}, `This is review ${round}. `, h("a", { class: "button", href: address }, "Show the latest")),
      criteria.older && h("p", {}, icon("alert", "need"), OLDER[criteria.older]),
      review?.landed_as && h("p", {}, "Approved at ", command(shortSha(review.sha)), ", landed as ", command(shortSha(review.landed_as)), " with the same changes.")]);
    swap(findings, [review?.findings, criteria], () => drawFindings(review, criteria));
    historyGroup.hidden = !entries.length;
    keep(history, entries.map((entry, i) => ({ entry, i })).reverse(), ({ i }) => i, ({ entry }) => {
      const made = event(entry);
      return { node: made.node, update: (item) => made.update(item.entry) };
    });
    swap(unread, bad, () => bad > 0 && damage(`${bad} ${bad === 1 ? "line" : "lines"} of this nebula's history can't be read, so something may be missing here.`));
  }

  function refuse(error) {
    answer = null;
    for (const box of [needs, results, marks, findings, unread]) {
      box.replaceChildren();
      box.builtFrom = null;
    }
    historyGroup.hidden = true;
    refused.replaceChildren(notice("There is no such evidence", h("p", {}, sentence(error.message)), round !== undefined
      && h("a", { class: "button", href: address }, "Show the latest")));
  }

  return nebulaScreen(route, studio, {
    node,
    show(next) { snapshot = next; draw(); },
    showSession(next) { session = next; draw(); },
    sources: [[path + (round === undefined ? "" : `?round=${encodeURIComponent(round)}`), { refuse, show(next) {
      refused.replaceChildren();
      answer = next;
      draw();
    } }]],
  });
}
