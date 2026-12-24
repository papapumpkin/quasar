// The sessions Studio knows, and one of them: waiting for its first plan, then with its nebulas.

import { badge, button, companionButton, confirmed, fill, h, heading, hiddenText, icon, notice, row, screenHead,
  sentence, swap } from "/components.js";
import { relinkScreen } from "/attach.js";
import { labelOf } from "/lists.js";
import { address } from "/router.js";
import { agentLabel, besideSession, explained, hostLabel, howToPlan, openInRex, sessionPanel, shortId,
  standing } from "/session-panel.js";

export function sessionsScreen(route, studio) {
  const [id, part] = route.parts;
  if (!id) return listScreen(studio);
  return part === "relink" ? relinkScreen(id, studio) : sessionScreen(id, studio);
}

function listScreen(studio) {
  const title = heading("Sessions");
  const hosts = h("ul", { class: "hosts" });
  const list = h("ul", { class: "items sessions" });
  const empty = h("div", {}, h("p", { class: "lead" }, "Asking Rex about the sessions."));
  let sessions = null, projects = [], rex = { hosts: [], agents: [] };

  function build(session) {
    const sentences = explained(session);
    const nebulas = session.nebulas.length ? `Planned here: ${session.nebulas.join(", ")}` : "No plan yet";
    return row({ href: address("sessions", session.id), sign: "sessions", tone: "action", title: session.label || "No name",
      detail: sentences.length ? sentences.join(" ") : nebulas, badge: badge(...standing(session)),
      meta: [[session.agentLabel, session.hostLabel, session.projectLabel, session.session_id && shortId(session.session_id)]
        .filter(Boolean).join(" · ")],
      action: openInRex(session) });
  }

  function update() {
    if (!sessions) return;
    fill(list, sessions.map((session) => ({ ...session, state: { state: session.state.state, reason: session.state.reason },
      agentLabel: agentLabel(session, rex.agents), hostLabel: hostLabel(session, rex.hosts),
      projectLabel: labelOf(projects, session.project) })), (session) => session.id, build);
    swap(empty, sessions.length, () => !sessions.length && notice("No sessions yet",
      h("p", {}, "Start a planning conversation in Rex, or attach a session you already have.")));
  }

  return {
    page: "Sessions", heading: title,
    node: h("div", { class: "screen" }, screenHead(title), hosts, empty, list,
      h("div", { class: "actions" }, h("a", { class: "button", href: "#/new/attach" }, "Attach existing session"))),
    sources: [["/api/sessions", { show(answer) { sessions = answer.sessions; update(); } }],
      ["/api/inbox", { show(answer) { projects = answer.projects; update(); } }],
      ["/api/rex", { slow: true, show(answer) {
        rex = answer;
        const { status } = answer;
        swap(hosts, [answer.hosts, status.reason], () => (answer.hosts.length ? answer.hosts : [{ label: "Studio's machine", online: false, reason: status.reason }])
          .map((host) => h("li", {}, icon("host"), h("span", {}, host.label), host.online ? badge("Online", "live", "live") : badge("Offline", "alert", "need"),
            !host.online && host.reason && h("span", { class: "meta" }, sentence(host.reason)))));
        update();
      } }]],
  };
}

function sessionScreen(id, studio) {
  const title = heading("Session");
  const panel = sessionPanel(studio);
  const main = h("section", { class: "panel notice waiting" }, h("p", {}, "Asking Rex about the session."));
  const offers = h("div");
  const nebulas = h("ul", { class: "items" });
  const forgotten = h("div", { class: "actions" });
  const beside = besideSession(panel, main, offers, nebulas);
  const absent = h("div");
  let waited = false;   // the person has seen this screen wait for the first plan
  const plan = (session, nebula) => address("n", session.project, nebula, "plan");

  function content(session) {
    if (session.nebulas.length) return [h("h2", {}, "Nebulas of this conversation"),
      h("p", {}, "Another one planned in this session is added here."), companionButton(studio)];
    if (!session.session_id) return [h("h2", {}, "There is no session to plan in yet"), h("p", {}, "The session panel says why and what to do.")];
    return [h("h2", {}, "Waiting for the plan"), ...howToPlan(session), companionButton(studio)];
  }

  async function forget(session) {
    if (!await confirmed(`Remove “${session.label || "No name"}” from Studio? The session and its nebulas stay as they are.`, "Remove")) return;
    if (await studio.act(`/api/sessions/${encodeURIComponent(id)}/forget`)) location.hash = "#/sessions";
  }

  function show({ session }) {
    if (waited && session.nebulas.length) {
      location.hash = plan(session, session.nebulas[0]);
      return;
    }
    waited = !session.nebulas.length;
    absent.replaceChildren();
    beside.hidden = forgotten.hidden = false;
    title.textContent = session.label || "No name";
    studio.name(title.textContent);
    panel.show({ session });
    swap(main, [session.nebulas.length > 0, session.session_id, session.agent], () => content(session));
    swap(offers, session.offered, () => session.offered.length > 0 && h("section", { class: "panel notice" },
      h("h2", {}, "New in this project"), h("p", {}, "Studio can't tell which session these were planned in. Link the one that belongs here."),
      h("ul", { class: "choice" }, session.offered.map((name) => h("li", {}, h("strong", {}, name),
        h("button", { type: "button", on: { click: () => studio.act(`/api/sessions/${encodeURIComponent(id)}/nebula`, { nebula: name }) } },
          "Link", hiddenText(`: ${name}`)))))));
    fill(nebulas, session.nebulas, (name) => name, (name) => row({ href: plan(session, name), sign: "nebulas", tone: "action", title: name, meta: [] }));
    swap(forgotten, session.label, () => button("Remove from Studio", () => forget(session), "quiet"));
  }

  function refuse() {
    title.textContent = "No such session";
    beside.hidden = forgotten.hidden = true;
    absent.replaceChildren(notice("Studio has no such session", h("p", {}, h("a", { href: "#/sessions" }, "See the sessions"))));
  }

  return { page: "Session", heading: title, node: h("div", { class: "screen" }, screenHead(title), absent, beside, forgotten),
    sources: [[`/api/sessions/${encodeURIComponent(id)}`, { show, refuse }]] };
}
