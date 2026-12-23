// What Studio knows of a Rex session and the ways to it. Studio never holds the terminal itself.

import { Refused } from "/api.js";
import { badge, button, clockTime, command, confirmed, h, hiddenText, icon, sentence, swap } from "/components.js";
import { keepText } from "/places.js";
import { address } from "/router.js";

export const LAUNCH = { patience: 60000 };   // starting a session can take Rex most of a minute
const LOOPBACK = ["127.0.0.1", "localhost"];

const STATES = {
  live: ["Live", "live", "live"], gone: ["No longer exists", "alert", "pink"],
  "host-offline": ["Host offline", "alert", "need"], unreachable: ["Rex isn't answering", "alert", "need"],
  "rex-missing": ["Rex isn't installed", "alert", "need"], unreadable: ["Can't be read", "alert", "pink"],
};
const EXPLAINED = {
  gone: "Rex has no such session any more. Its nebulas and their history are unaffected. Link another session to go on.",
  "host-offline": "The host this session is on can't be reached. The session may well be running there. Studio keeps asking.",
  unreachable: "Rex isn't answering on Studio's machine, so the session's state isn't known. Studio keeps asking.",
  "rex-missing": "Studio finds no Rex on its machine. Plans, comments and evidence still work here.",
  unreadable: "Rex's answer about this session can't be read. Studio keeps asking.",
};

// A launched session whose host Rex hasn't named can't be judged yet, not even as gone.
const unconfirmed = ({ session_id: id, host_id: host, state }) => id && !host && state.state === "gone";

export const shortId = (sessionId) => sessionId.slice("session:".length, "session:".length + 8);

export function standing(session) {
  if (session.status === "creating") return ["Being created", "circle", "muted"];
  if (session.status === "failed") return ["Not created", "alert", "pink"];
  if (session.status === "unknown") return ["Not known if created", "alert", "need"];
  if (unconfirmed(session)) return ["Not confirmed", "alert", "need"];
  if (session.status === "misplaced" && session.state.state === "live") return ["Live in another folder", "alert", "need"];
  return STATES[session.state.state];
}

// What happened to a session that isn't simply live, and what to do, as sentences.
export function explained(session) {
  const { status, state, reason } = session;
  const why = reason ? [sentence(reason)] : [];
  if (status === "creating") return ["Rex hasn't confirmed this session yet.", ...why];
  if (status === "failed") return ["Rex refused to create this session.", ...why, "Nothing was started. Start again with New nebula."];
  if (status === "unknown") return [...why, "Look for it in Rex: link it here if it is there, or start again with New nebula."];
  if (unconfirmed(session)) return why;
  if (state.state !== "live") {
    const detail = state.reason && state.state !== "gone" ? [sentence(state.reason)] : [];
    return [EXPLAINED[state.state], ...detail, ...why];
  }
  if (status === "misplaced") {
    return [...why, "Change to the project's folder in that terminal and use the session, or link another one."];
  }
  return why;
}

export const agentLabel = (session, agents) =>
  session.agent ? agents.find((a) => a.id === session.agent)?.label ?? session.agent : "Agent not known";

export function hostLabel(session, hosts) {
  const found = hosts.find((host) => (session.host_id ? host.id === session.host_id : host.this_machine));
  return found?.label ?? session.endpoint ?? "Studio's machine";
}

// The way to the terminal: the link the person saved, and nothing when there is none. What
// follows the click is between the browser and Rex, so nothing here says that it worked.
export function openInRex(session) {
  return session.link?.startsWith("rex://session")
    && h("a", { class: "button rex", href: session.link }, "Open in Rex", icon("out"), hiddenText(`: ${session.label}`));
}

// Do what `request(confirmed)` asks of Studio. When Studio finds the session outside the project,
// the person decides; null when they decided against it.
export async function askedOutside(request) {
  try {
    return await request(false);
  } catch (error) {
    if (!(error instanceof Refused) || error.detail !== "outside-project") throw error;
    return await confirmed(sentence(error.message), "Use it all the same") ? request(true) : null;
  }
}

// The panel of one session. `nebula` is {project, name} on the screens of a nebula, where the
// panel also links the nebula to a session. `show({session, origin})` takes the server's answer.
export function sessionPanel(studio, nebula = null) {
  const title = h("h2", {}, "Rex session");
  const status = h("span");
  const facts = h("dl");
  const checked = h("p", { class: "meta" });
  const trouble = h("div", { class: "explained" });
  const ways = h("div", { class: "ways" });
  const buttons = h("div", { class: "actions" });
  const said = h("p", { class: "result", role: "status" });
  const choice = h("ul", { class: "choice" });
  const link = linkStep(studio, () => session);
  const node = h("section", { class: "panel session", "aria-label": "Rex session" },
    h("header", { class: "session-head" }, icon("sessions", "live"), title, status),
    h("div", { class: "session-body" }, trouble, facts, checked, ways, link.node, buttons, choice, said));
  // Where there is no room beside a nebula, this control opens and closes the panel after it.
  // An unsent link in it opens it.
  const fold = h("button", { type: "button", class: "fold", "aria-expanded": String(link.typed()), on: { click: () => {
    fold.setAttribute("aria-expanded", String(fold.getAttribute("aria-expanded") === "false"));
  } } }, "Rex session");
  let session = null, origin = null, names = { hosts: [], agents: [] };
  trouble.append(h("p", { class: "muted" }, "Asking Rex about the session."));

  // Do something and say what came of it, in the words `what` gives or those of the failure.
  async function attempt(what) {
    said.textContent = "";
    try {
      said.textContent = (await what()) ?? "";
    } catch (error) {
      if (error.status !== 401) said.textContent = sentence(error.message);
    }
  }

  const post = (id, action, body = {}, options = {}) =>
    studio.send(`/api/sessions/${encodeURIComponent(id)}/${action}`, body, options);

  const askAgain = () => attempt(async () => {
    const { request_id: request, project, agent, label } = session;
    await studio.send("/api/sessions/launch", { request_id: request, project, agent, label }, LAUNCH);
  });

  const useAsItIs = () => attempt(async () => {
    const { id, host_id: host, session_id: sessionId } = session;
    await askedOutside((sure) => post(id, "relink", { host, session_id: sessionId, confirm_outside: sure }));
  });

  const showInRex = () => attempt(async () => {
    const { shown, reason } = await post(session.id, "show");
    return shown ? "Rex took the request. Look at the Rex app." : `Rex didn't show it: ${reason}.`;
  });

  const attachOrigin = () => attempt(async () => {
    const { session_id: sessionId } = origin;
    const { hosts, status: rex } = await studio.read("/api/rex");
    const here = hosts.find((host) => host.this_machine)?.id;
    if (!here) return sentence(rex.reason ?? "Rex didn't say which host this is");
    const made = await askedOutside((sure) => studio.send("/api/sessions/attach",
      { project: nebula.project, host: here, session_id: sessionId, confirm_outside: sure }));
    if (made) await post(made.session.id, "nebula", { nebula: nebula.name });
  });

  const choose = () => attempt(async () => {
    const { sessions } = await studio.read("/api/sessions");
    const others = sessions.filter((s) => s.project === nebula.project && s.session_id && s.id !== session?.id);
    choice.replaceChildren(...others.map((s) => h("li", {}, button(`${s.label || "No name"} · ${shortId(s.session_id)}`, () => attempt(async () => {
      await post(s.id, "nebula", { nebula: nebula.name });
      choice.replaceChildren();
    })))));
    choice.querySelector("button")?.focus();
    return others.length ? "Choose the session this nebula belongs to." : "Studio knows no other session of this project.";
  });

  function actions() {
    if (!session) {
      return [origin && button("Attach this session", attachOrigin, "main"), button("Choose a session", choose),
        h("a", { class: "button", href: "#/new/attach" }, "Attach another")];
    }
    const { status: made, state, session_id: id, endpoint, host_id: host } = session;
    const near = location.protocol === "http:" && LOOPBACK.includes(location.hostname);
    return [
      made === "creating" && session.request_id && button("Ask Rex again", askAgain),
      made === "misplaced" && host && button("Use this session", useAsItIs),
      made === "failed" && h("a", { class: "button", href: "#/new" }, "New nebula"),
      id && endpoint === null && state.state === "live" && near && button("Show in Rex on this Mac", showInRex),
      made !== "creating" && (made !== "bound" || state.state === "gone")
        && h("a", { class: "button", href: address("sessions", session.id, "relink") }, "Link another session"),
      nebula && button("Move the nebula to another session", choose, "quiet"),
    ];
  }

  function show(answer) {
    ({ session, origin = null } = answer);
    const shown = session && { ...session, state: { ...session.state, checked_at: null } };
    title.textContent = session ? `Rex / ${session.label || "No name"}` : "No session linked";
    swap(status, session && standing(session), () => session && badge(...standing(session)));
    swap(fold, [title.textContent, session && standing(session)], () => [icon("sessions", "live"), h("span", {}, title.textContent),
      session && badge(...standing(session)), icon("chevron")]);
    swap(trouble, [shown, origin], () => (session ? explained(session).map((text) => h("p", {}, text)) : unlinked()));
    swap(facts, [shown, names], () => session && Object.entries({
      Agent: session.agent ? agentLabel(session, names.agents) : "Not known", Host: hostLabel(session, names.hosts),
      "Session ID": session.session_id ? shortId(session.session_id) : "None yet",
    }).map(([name, value]) => h("div", {}, h("dt", {}, name), h("dd", {}, value))));
    checked.textContent = session ? `Checked at ${clockTime(Date.parse(session.state.checked_at))}` : "";
    swap(ways, session && [session.link, session.link_checked, session.label], () => session && openInRex(session) && [openInRex(session),
      !session.link_checked && h("p", { class: "unchecked" }, icon("alert", "need"),
        "Studio couldn't check that this link leads to this session."),
      h("p", { class: "meta" }, "Opens the Rex app of the device you are on.")]);
    link.show(session);
    swap(buttons, [shown, origin], actions);
  }

  function unlinked() {
    return origin ? [h("p", {}, "This nebula was planned in the Rex session ", h("strong", {}, origin.label || "No name"),
      ` (${shortId(origin.session_id)}), which isn't in Studio yet.`)]
      : [h("p", {}, "The nebula works without one. If it was planned in a terminal that Rex knows, that session is offered here.")];
  }

  studio.read("/api/rex").then((answer) => {
    names = answer;
    if (session) show({ session, origin });
  }, () => {});   // the panel then goes without the names

  return { node, fold, show, refuse: (error) => {
    trouble.replaceChildren(h("p", {}, sentence(error.message)));
    trouble.builtFrom = null;
  } };
}

// The one-time step after which "Open in Rex" works, and later the way to replace the link.
function linkStep(studio, session) {
  const field = h("input", { id: "session-link", type: "text", inputmode: "url", autocomplete: "off", spellcheck: "false",
    placeholder: "rex://session…" });
  const sent = keepText(field, "session-link");
  const failure = h("p", { class: "result", role: "alert" });
  const summary = h("summary");
  const form = h("form", { on: { submit: save } },
    h("ol", {}, h("li", {}, "In Rex, open this session's menu."), h("li", {}, "Choose ", h("strong", {}, "Copy Session Link"), "."),
      h("li", {}, "Paste it here. Studio keeps it for all your devices.")),
    h("label", { for: "session-link" }, "Session link"),
    h("div", { class: "actions" }, field, h("button", { type: "submit" }, "Save link")), failure);
  const node = h("details", { class: "link-step", hidden: true }, summary, form);
  let linked = null;

  async function save(event) {
    event.preventDefault();
    failure.textContent = "";
    try {
      await studio.send(`/api/sessions/${encodeURIComponent(session().id)}/link`, { url: field.value.trim() });
      field.value = "";
      sent();
    } catch (error) {
      if (error.status !== 401) failure.textContent = sentence(error.message);
    }
  }

  return { node, typed: () => field.value !== "", show(shown) {
    node.hidden = !shown?.session_id;
    if (node.hidden || linked === Boolean(shown.link)) return;
    linked = Boolean(shown.link);
    summary.textContent = linked ? "Replace the link" : "Set up Open in Rex, once";
    node.open = !linked || field.value !== "";
  } };
}

// How to begin planning in a session: the agent of a launched one is already waiting for the work.
export function howToPlan(session) {
  return session.agent ? [h("p", {}, "Describe the work in the terminal. The plan will appear here.")]
    : [h("p", {}, "In that terminal, run ", command("/quasar:nebula"), " in Claude Code or ", command("$quasar:nebula"),
      " in Codex, and describe the work. The plan will appear here.")];
}

// A screen's content with the session panel beside it, or after it where there is little room.
export function besideSession(panel, ...content) {
  return h("div", { class: "beside" }, panel.node, h("div", { class: "beside-main" }, ...content));
}
