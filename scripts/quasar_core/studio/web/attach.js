// Choosing one of Rex's sessions: to attach it to a project, or to link a binding to another one.

import { button, h, heading, hiddenText, icon, notice, screenHead, sentence, swap } from "/components.js";
import { filter } from "/filter.js";
import { noProjects } from "/lists.js";
import { address } from "/router.js";
import { askedOutside, shortId } from "/session-panel.js";

// A labelled choice in a row of its own. `offer(options)` takes [{value, words, disabled}] and
// keeps what is chosen, or chooses `wanted` or the first that can be.
export function choiceRow(sign, words, { change = () => {} } = {}) {
  const select = h("select", { on: { change }, disabled: true });
  const node = h("label", { class: "field" }, icon(sign), h("span", { class: "field-name" }, words), select, icon("chevron"));
  return { node, select, offer(options, wanted = "") {
    swap(select, options, () => {
      const usable = options.filter((o) => !o.disabled).map((o) => o.value);
      const chosen = [select.value, wanted].find((value) => usable.includes(value)) ?? usable[0];
      const nodes = options.map((o) => h("option", { value: o.value, disabled: o.disabled, selected: o.value === chosen }, o.words));
      select.disabled = !usable.length;
      return nodes;
    });
  } };
}

// Rex's hosts and the sessions of the chosen one. `use(host, sessionId, confirmed)` is what
// choosing one asks of Studio; `done(session)` follows its success.
function picker(studio, { words, ready = () => true, use, done }) {
  const host = choiceRow("host", "Host", { change: look });
  const offline = h("ul", { class: "reasons" });
  const list = h("ul", { class: "items" });
  const said = h("p", { class: "result", role: "status" }, "Asking Rex for its hosts.");
  let hosts = null, asked = 0;

  async function look() {
    const [order, chosen] = [++asked, host.select.value];
    if (!chosen) return;
    said.textContent = "Asking Rex for its sessions.";
    list.replaceChildren();
    try {
      const { sessions } = await studio.read(`/api/rex/sessions?host=${encodeURIComponent(chosen)}`);
      if (order !== asked) return;
      list.replaceChildren(...sessions.map((session) => line(session, chosen)));
      said.textContent = sessions.length ? "" : "Rex has no sessions on this host.";
    } catch (error) {
      if (order === asked && error.status !== 401) said.textContent = sentence(error.message);
    }
  }

  function line({ session_id: id, label, bound }, chosen) {
    const name = label || "No name";
    return h("li", { class: "item pick" }, icon("sessions", "action"),
      h("span", { class: "item-text" }, h("strong", {}, name),
        h("span", { class: "meta" }, `${hosts.find((o) => o.id === chosen).label} · ${shortId(id)}`),
        bound && h("a", { href: address("sessions", bound) }, "In Studio already")),
      h("button", { type: "button", on: { click: () => choose(chosen, id) } }, words, hiddenText(`: ${name}, ${shortId(id)}`)));
  }

  async function choose(chosen, id) {
    if (!ready()) return;
    said.textContent = "Checking the session.";
    try {
      const made = await askedOutside((sure) => use(chosen, id, sure));
      said.textContent = "";
      if (made) done(made.session);
    } catch (error) {
      if (error.status !== 401) said.textContent = sentence(error.message);
    }
  }

  return {
    nodes: [host.node, offline, h("div", { class: "actions" }, button("Look again", look)), said, list],
    show({ status, hosts: found }) {
      hosts = found;
      const online = found.filter((o) => o.online && o.id);
      const before = host.select.value;
      host.offer(online.map((o) => ({ value: o.id, words: `${o.label} · Online` })));
      swap(offline, found, () => found.filter((o) => !o.online).map((o) => h("li", {}, icon("alert", "need"),
        h("span", {}, `${o.label} can't be asked. ${sentence(o.reason ?? "It is offline")}`))));
      if (!online.length) said.textContent = sentence(status.reason ?? "No host of Rex can be asked now");
      else if (host.select.value !== before) look();
    },
  };
}

export function attachScreen(studio) {
  const title = heading("Attach a session");
  const project = choiceRow("nebulas", "Project");
  const empty = h("div");
  const choice = picker(studio, {
    words: "Attach",
    ready: () => Boolean(project.select.value),
    use: (host, id, sure) => studio.send("/api/sessions/attach",
      { project: project.select.value, host, session_id: id, confirm_outside: sure }),
    done: (session) => { if (!gone) location.hash = address("sessions", session.id); },
  });
  const form = h("div", { class: "form" }, project.node, ...choice.nodes);
  let gone = false;
  return {
    page: "Attach a session", heading: title, leave: () => { gone = true; },
    node: h("div", { class: "screen" }, screenHead(title),
      h("p", { class: "lead" }, "Go on in a Rex session you already have. Nothing in it changes."), empty, form,
      h("p", {}, h("a", { href: "#/new" }, "Start a new session instead"))),
    sources: [["/api/projects", { show({ projects }) {
      project.offer(projects.map((p) => ({ value: p.id, words: p.label })), filter.project);
      swap(empty, !projects.length, () => !projects.length && noProjects());
      form.hidden = !projects.length;
    } }], ["/api/rex", { slow: true, show: choice.show }]],
  };
}

export function relinkScreen(id, studio) {
  const title = heading("Link another session");
  const lead = h("p", { class: "lead" }, "Its nebulas and Studio's record of it move to the session you choose.");
  const missing = h("div");
  const choice = picker(studio, {
    words: "Link",
    use: (host, sessionId, sure) => studio.send(`/api/sessions/${encodeURIComponent(id)}/relink`,
      { host, session_id: sessionId, confirm_outside: sure }),
    done: () => { if (!gone) location.hash = address("sessions", id); },
  });
  let gone = false;
  return {
    page: "Link another session", heading: title, leave: () => { gone = true; },
    node: h("div", { class: "screen" }, screenHead(title), lead, missing, h("div", { class: "form" }, ...choice.nodes)),
    sources: [["/api/rex", { slow: true, show: choice.show }], [`/api/sessions/${encodeURIComponent(id)}`, {
      slow: true, show({ session }) { lead.textContent = `“${session.label || "No name"}”: its nebulas move to the session you choose.`; },
      refuse: () => missing.replaceChildren(notice("Studio has no such session", h("p", {}, h("a", { href: "#/sessions" }, "See the sessions")))),
    }]],
  };
}
