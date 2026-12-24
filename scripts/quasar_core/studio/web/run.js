// The run of a nebula: starting it, how its phases depend on each other, and where each stands.

import { badge, fill, h, icon, row, swap } from "/components.js";
import { decision } from "/decision.js";
import { nebulaOf, nebulaScreen, plural } from "/frame.js";
import { phaseGraph } from "/graph.js";
import { alongside, arranged, HALTED, listed, standing } from "/phases.js";
import { openInRex } from "/session-panel.js";
import { starting } from "/start.js";

const BEGUN = ["running", "needs-planner", "finished"];

// The phase whose evidence the person most likely wants: one that needs them, then one that runs,
// then the last that passed.
function foremost(phases, run) {
  const first = (test) => phases.find((p) => run[p.id] && test(run[p.id]));
  return first((r) => r.status === "spec-defect") ?? first((r) => HALTED.includes(r.action)) ?? first((r) => ["fix", "repeat-fail"].includes(r.action))
    ?? first((r) => r.status === "running") ?? phases.findLast((p) => run[p.id]?.status === "passed");
}

export function runScreen(route, studio) {
  const nebula = nebulaOf(route);
  const begin = starting(studio, nebula);
  const summary = h("div", { class: "summary" });
  const needs = h("div", { class: "sections" });
  const graph = phaseGraph();
  const list = h("ol", { class: "items" });
  const phaseGroup = h("section", { class: "panel group phase-list", "aria-labelledby": "phases" },
    h("h2", { class: "label action", id: "phases" }, icon("nebulas"), "Phases"), list);
  const ways = h("div", { class: "actions" });
  const node = h("div", { class: "run" }, begin.node, needs, summary, graph.node, phaseGroup, ways);
  const evidence = (id) => `${nebula.address}/evidence/${encodeURIComponent(id)}`;
  let snapshot = null, known = null, session = null;

  function build(phase) {
    const [words, sign, tone] = phase.standing;
    return row({ href: evidence(phase.id), sign, tone, title: `Phase ${phase.n}: ${phase.title}`, detail: phase.waits,
      meta: [phase.order], badge: badge(words, sign, tone) });
  }

  function draw() {
    if (!snapshot) return;
    const { stage, run, degraded, next } = snapshot;
    const phases = (snapshot.doc?.phases ?? []).map((p) => ({ ...p, title: String(p.title) }));
    const titles = new Map(phases.map((p) => [p.id, p.title]));
    const names = (ids) => listed(ids.map((id) => titles.get(id) ?? id));
    const all = arranged(phases);
    const begun = BEGUN.includes(stage);
    graph.show(phases, run);
    phaseGroup.hidden = !phases.length;
    fill(list, phases.map((p) => {
      const beside = all ? alongside(all.find((a) => a.id === p.id), all).map((a) => a.title) : [];
      const waits = run[p.id]?.blocked_by ?? [];
      return { id: p.id, n: p.n, title: p.title, standing: standing(run[p.id] ?? { status: p.status }), waits: waits.length ? `Waits for ${names(waits)}` : "",
        order: (p.deps.length ? `After ${names(p.deps)}` : "Depends on nothing") + (beside.length ? ` · Can run alongside ${listed(beside)}` : "") };
    }), (p) => p.id, build);
    const passed = phases.filter((p) => run[p.id]?.status === "passed").length;
    const running = phases.filter((p) => run[p.id]?.status === "running").map((p) => p.title);
    swap(summary, [stage, passed, running, phases.length, degraded, next], () => [
      begun && h("p", {}, h("strong", {}, `${passed} of ${plural(phases.length, "phase")} passed.`), running.length > 0 && ` In progress: ${listed(running)}.`),
      next === "final-review" && h("p", {}, "The final review of the whole nebula isn't recorded yet."),
      ...degraded.filter((d) => d.part !== "comments").map((d) => h("p", { class: "stale" }, icon("alert"), `Can't be read fully: ${d.part}, ${d.reason}.`))]);
    const defects = phases.filter((p) => run[p.id]?.status === "spec-defect");
    const halted = phases.filter((p) => HALTED.includes(run[p.id]?.action) && run[p.id].status !== "spec-defect");
    const link = session && [session.link, session.label];
    swap(needs, [defects, halted, run, known?.reports, link], () => [
      ...defects.map((phase) => known && decision({ nebula, phase, note: run[phase.id].note, report: known.reports[phase.id] ?? null, session })),
      ...halted.map((phase) => h("section", { class: "panel needs", "aria-label": `Stopped: ${phase.title}` },
        h("h2", { class: "label pink" }, icon("alert"), "Stopped"), h("h3", {}, `Phase ${phase.n}: ${phase.title}`),
        h("p", {}, run[phase.id].action === "review-cap" ? "It failed as many reviews as quasar allows. Look at them, then decide with your agent how to go on."
          : "Its state and its history disagree. Your agent can work out which is right."),
        h("div", { class: "actions" }, h("a", { class: "button", href: evidence(phase.id) }, "View its evidence"))))]);
    const main = begun && foremost(phases, run);
    swap(ways, [main?.id, link], () => main && [h("a", { class: `button big ${defects.length ? "" : "main"}`, href: evidence(main.id) }, "View evidence"),
      session && openInRex(session)]);
  }

  return nebulaScreen(route, studio, {
    node,
    show(answer) { snapshot = answer; begin.show(answer); draw(); },
    showSession(answer) { session = answer; begin.showSession(answer); draw(); },
    sources: [[`${nebula.path}/run`, { show(answer) { known = answer; begin.tell(answer); draw(); } }]],
  });
}
