// Approving a plan, and marking it as reviewed: always the version on the page, and never the start
// of a run.

import { Unreachable } from "/api.js";
import { button, h, icon, sentence, swap, when } from "/components.js";
import { shortRevision } from "/compose.js";
import { isOpen, plural } from "/frame.js";
import { openInRex } from "/session-panel.js";

let refusal = "";   // why the last approval wasn't recorded, for the screen that shows what changed

export function takeRefusal() {
  const said = refusal;
  refusal = "";
  return said;
}

// `onPage(revision)` tells which version the page shows, `show` takes the nebula's snapshot and
// `showSession` its session. With `marking` the version can also be marked as reviewed.
export function approval(studio, nebula, { marking = false } = {}) {
  const words = h("div", { class: "explained" });
  const actions = h("div", { class: "actions" });
  const back = h("span");
  const said = h("p", { class: "result", role: "status" });
  const node = h("section", { class: "approve", "aria-label": "Approval" }, words, h("div", { class: "actions" }, actions, back), said);
  let snapshot = null, shown = null, read = null, reviewed = false, busy = false;

  async function act(what) {
    if (busy) return;
    busy = true;
    said.textContent = "";
    try {
      await what();
    } catch (error) {
      if (error.status !== 401) said.textContent = error instanceof Unreachable
        ? "Studio didn't answer, so it isn't known whether this was recorded. Doing it again is safe." : sentence(error.message);
    }
    busy = false;
  }

  const mark = (revision) => act(async () => {
    await studio.send(`${nebula.path}/reviewed`, { revision });
    said.textContent = "Marked as reviewed. Changes now start from this version.";
  });

  const approve = (revision) => act(async () => {
    try {
      const { repeated } = await studio.send(`${nebula.path}/approve`, { revision });
      said.textContent = repeated ? "This version was approved before. Nothing was started." : "Approved. Nothing was started.";
    } catch (error) {
      if (error.status === 409) {
        refusal = `${sentence(error.message)} This is what changed since the version you read.`;
        location.hash = `${nebula.address}/changes/${revision}`;
      }
      throw error;
    }
  });

  function draw() {
    const { approval: given } = snapshot?.doc ?? {};
    const ready = snapshot?.doc && shown && snapshot.revision === shown;
    const moved = ready && read !== shown;
    const open = snapshot?.comments.filter(isOpen).length ?? 0;
    const all = snapshot?.comments.length ?? 0;
    const { stale = null, errors = [] } = snapshot ?? {};
    const state = [ready, moved, shown, stale !== null, errors.length, given, open, all, reviewed];
    swap(words, state, () => {
      if (!ready) return null;
      if (stale) return h("p", {}, "This is the last version that could be read, so it can't be approved now.");
      if (moved) return h("p", { role: "status" }, icon("alert", "need"), "The plan changed while this page was open. Read the new version first.");
      const comments = open ? h("p", {}, icon("alert", "need"), `${plural(open, "comment")} ${open === 1 ? "is" : "are"} still open.`)
        : all > 0 && h("p", {}, icon("check", "done"), "All comments are resolved.");
      if (given.status === "current") {
        return [h("p", {}, icon("check", "done"), h("span", {}, "You approved this version ", when(given.at), ".")), comments,
          h("p", { class: "muted" }, "Approving started nothing. Running the plan is a separate step.")];
      }
      return [comments, errors.length === 0 && h("p", { class: "muted" }, given.status === "changed" && "The plan changed since you approved it. ",
        `You approve version ${shortRevision(shown)}, the one on this page. That starts nothing: running is a separate step.`)];
    });
    swap(actions, state, () => {
      if (!ready || stale) return null;
      if (moved) return button("I have read the new version", () => { read = shown; draw(); said.textContent = ""; actions.querySelector("button")?.focus(); });
      const revision = shown;
      return [given.status !== "current" && errors.length === 0 && button("Approve plan", () => approve(revision), "main big"),
        marking && !reviewed && button("Mark as reviewed", () => mark(revision), "big")];
    });
    node.hidden = !ready;
  }

  return {
    node,
    show(answer) { snapshot = answer; draw(); },
    // `done`: this version is already the reviewed one.
    onPage(revision, done = false) {
      shown = revision;
      reviewed = done;
      read ??= revision;
      draw();
    },
    showSession: (session) => swap(back, session && [session.link, session.label], () => session && openInRex(session)),
  };
}
