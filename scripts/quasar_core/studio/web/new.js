// New nebula: starts an agent in a new Rex session, where the planning conversation takes place.

import { Unreachable } from "/api.js";
import { attachScreen, choiceRow } from "/attach.js";
import { command, h, heading, icon, screenHead, sentence, swap } from "/components.js";
import { filter } from "/filter.js";
import { changeLaunch, currentLaunch, launchAnswered } from "/launch.js";
import { noProjects } from "/lists.js";
import { address } from "/router.js";
import { LAUNCH } from "/session-panel.js";

const ELSEWHERE = "A nebula is planned on the machine Studio runs on, where its files are. "
  + "A session on another host can be attached.";
const ASKED = "The last start wasn't answered, so it isn't known yet whether there is a session. Starting again repeats "
  + "the same request and never makes a second one.";

export function newScreen(route, studio) {
  if (route.parts[0] === "attach") return attachScreen(studio);
  const launch = currentLaunch();   // the request ID exists from here on
  const title = heading("New nebula");
  const keep = () => changeLaunch({ project: project.select.value, agent: agent.select.value, label: label.value });
  const project = choiceRow("nebulas", "Project", { change: keep });
  const host = choiceRow("host", "Host");
  const agent = choiceRow("sessions", "Agent", { change: keep });
  const label = h("input", { type: "text", maxlength: "128", placeholder: "Optional", autocomplete: "off", on: { input: keep } });
  const hostReasons = h("ul", { class: "reasons" });
  const agentReasons = h("ul", { class: "reasons" });
  const start = h("button", { type: "submit", class: "main big", disabled: true }, "Start in Rex", icon("out"));
  const said = h("p", { class: "result", role: "status" });
  const empty = h("div");
  const form = h("form", { class: "form", on: { submit } }, project.node, host.node, hostReasons, agent.node, agentReasons,
    h("label", { class: "field" }, icon("spin"), h("span", { class: "field-name" }, "Rex session"), label),
    start, said, h("a", { class: "button big", href: "#/new/attach" }, "Attach existing session"));
  let busy = false, gone = false, usable = false;
  label.value = launch.label;

  function answered(session) {
    launchAnswered(session.request_id);
    if (!gone) location.hash = address("sessions", session.id);
  }

  async function submit(event) {
    event.preventDefault();
    if (busy) return;
    busy = true;
    update();
    said.textContent = "Starting the session. This can take a while.";
    // Another tab may have had its answer meanwhile: then this is a launch of its own.
    const { id } = currentLaunch();
    const chosen = { project: project.select.value, agent: agent.select.value, label: label.value };
    changeLaunch({ ...chosen, sent: true });
    try {
      answered((await studio.send("/api/sessions/launch", { request_id: id, ...chosen }, LAUNCH)).session);
    } catch (error) {
      if (error.status < 500) changeLaunch({ sent: false });   // refused before anything was started
      said.textContent = error instanceof Unreachable ? ASKED : sentence(error.message);
    }
    busy = false;
    update();
  }

  const update = () => { start.disabled = busy || !usable || !project.select.value; };

  function showRex({ status, hosts, agents }) {
    const missing = status.state === "missing";
    const here = hosts.find((o) => o.this_machine);
    const others = hosts.filter((o) => !o.this_machine);
    const name = here?.label ?? "Studio's machine";
    host.offer([{ value: "here", disabled: missing, words: `${name} · ${status.state === "ready" ? "Online" : "Rex isn't running"}` },
      ...others.map((o, n) => ({ value: `other-${n}`, disabled: true, words: `${o.label} · ${o.online ? "Attach only" : "Offline"}` }))]);
    swap(hostReasons, [status.state, status.reason, others], () => [
      missing && reason(`${sentence(status.reason)} You can still plan in any terminal.`),
      !missing && status.state !== "ready" && reason(`${sentence(status.reason)} Starting a session starts Rex.`),
      ...others.map((o) => reason(`${o.label} can't be chosen. ${o.online ? ELSEWHERE : sentence(o.reason ?? "It is offline")}`))]);
    agent.offer(agents.map((a) => ({ value: a.id, disabled: a.installed === false, words: a.label + (a.installed === false ? " · Not found" : "") })), launch.agent);
    swap(agentReasons, agents, () => agents.filter((a) => !a.installed).map((a) => reason(a.installed === false
      ? `${a.label} can't be chosen. It isn't found on Studio's machine. Install it, then restart Studio.`
      : `Studio couldn't find out whether ${a.label} is installed.`)));
    usable = !missing && Boolean(agent.select.value);
    update();
  }

  const reason = (text) => h("li", {}, icon("alert", "need"), h("span", {}, text));

  const sources = [["/api/projects", { show({ projects }) {
    project.offer(projects.map((p) => ({ value: p.id, words: p.label })), launch.project || filter.project);
    swap(empty, !projects.length, () => !projects.length && noProjects());
    form.hidden = !projects.length;
    update();
  } }], ["/api/rex", { slow: true, show: showRex }]];
  // Sent before the page was reloaded: the answer is in the session it made, if it made one.
  if (launch.sent) {
    said.textContent = ASKED;
    sources.push(["/api/sessions", { slow: true, show({ sessions }) {
      const made = sessions.find((session) => session.request_id === launch.id);
      if (made && !busy) answered(made);
    } }]);
  }
  return {
    page: "New nebula", heading: title, sources, leave: () => { gone = true; },
    node: h("div", { class: "screen" }, screenHead(title), h("p", { class: "lead" }, "Plan in your terminal. Follow changes here."),
      empty, form, h("p", { class: "muted" }, "Or type ", command("/quasar:nebula"), " in a Claude Code session, or ",
        command("$quasar:nebula"), " in a Codex one.")),
  };
}
