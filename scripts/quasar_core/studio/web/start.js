// Starting the run of an approved plan. Studio hands it to an agent that waits for it, or gives the
// command to type. Neither means that the run has started: only a started phase does.

import { Unreachable } from "/api.js";
import { button, clockTime, command, h, icon, sentence, swap } from "/components.js";
import { openInRex } from "/session-panel.js";

export function starting(studio, nebula) {
  const words = h("div", { class: "explained" });
  const typed = h("ul", { class: "commands" });
  const actions = h("div", { class: "actions" });
  const back = h("span");
  const said = h("p", { class: "result", role: "status" });
  const node = h("section", { class: "panel starting", "aria-label": "Start" }, words, typed, h("div", { class: "actions" }, actions, back), said);
  let snapshot = null, known = null, asked = false, busy = false;

  async function start(again) {
    if (busy) return;
    busy = true;
    said.textContent = "";
    try {
      const { route } = await studio.send(`${nebula.path}/run`, { revision: snapshot.revision, again });
      asked = route === "command";
      said.textContent = asked ? "No agent is waiting for this nebula, so nothing was started. Run the command above in its session."
        : "Handed over.";
    } catch (error) {
      if (error.status !== 401) said.textContent = error instanceof Unreachable
        ? "Studio didn't answer, so it isn't known whether the run was handed over. Trying again is safe." : sentence(error.message);
    }
    busy = false;
    draw();
  }

  async function copy(text, code) {
    try {
      await navigator.clipboard.writeText(text);
      said.textContent = "Copied. Paste it in the session.";
    } catch {
      getSelection().selectAllChildren(code);
      said.textContent = "The browser didn't let Studio copy it. It is selected now, so you can copy it yourself.";
    }
  }

  function commandLine({ label, command: text }) {
    const code = command(text);
    return h("li", {}, h("span", { class: "muted" }, label), code,
      h("button", { type: "button", "aria-label": `Copy the command for ${label}`, on: { click: () => copy(text, code) } }, "Copy"));
  }

  function draw() {
    if (!snapshot || !known) return;
    const { stage, stale } = snapshot;
    const { handover, overdue, commands } = known;
    const ready = stage === "approved" && !stale;
    const handed = ready && handover !== null && handover.event !== null;
    const state = [stage, stale !== null, handover, overdue, asked];
    swap(words, state, () => {
      if (stage === "draft") {
        return [h("h2", {}, "Not approved yet"), h("p", {}, "Read the plan and approve it. It can be started here afterwards.")];
      }
      if (!ready) return stage === "approved" && h("p", {}, "The plan can't be read now, so it can't be started.");
      if (!handed) {
        return [h("h2", {}, "Approved, not started"), h("p", {}, "Nothing runs until you start it."),
          handover && h("p", {}, icon("alert", "need"), "An earlier request may not have reached an agent.")];
      }
      const taken = handover.seen_at ? `An agent took it at ${clockTime(Date.parse(handover.seen_at))}.` : "No agent has taken it yet.";
      return [h("h2", {}, "Handed over, not started yet"),
        h("p", {}, `The run was handed over at ${clockTime(Date.parse(handover.at))}. ${taken}`),
        overdue ? h("p", {}, icon("alert", "need"), "3 minutes have passed and no phase has started. Look at the session, or run the command there yourself.")
          : h("p", {}, "This page says so once the first phase starts.")];
    });
    swap(typed, [ready && (handed || asked), commands], () => ready && (handed || asked) && commands.map(commandLine));
    swap(actions, state, () => {
      if (stage === "draft") return h("a", { class: "button main big", href: `${nebula.address}/plan` }, "Read the plan");
      if (!ready) return null;
      if (handed) return overdue && button("Hand over again", () => start(true), "big");
      return button("Start the run", () => start(false), "main big");
    });
    node.hidden = !["draft", "approved"].includes(stage);
  }

  node.hidden = true;
  return {
    node,
    show(answer) { snapshot = answer; draw(); },
    tell(answer) { known = answer; draw(); },
    showSession: (session) => swap(back, session && [session.link, session.label], () => session && openInRex(session)),
  };
}
