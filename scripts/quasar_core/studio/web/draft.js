// A draft of an experiment: a text the person edits, keeps in Studio and takes to a planning
// conversation themselves. Studio never sends it anywhere.

import { Unreachable } from "/api.js";
import { badge, button, confirmed, h, heading, icon, sentence } from "/components.js";
import { dreamHead, parts } from "/dream-parts.js";
import { keepText } from "/places.js";
import { address } from "/router.js";
import { openInRex, standing } from "/session-panel.js";

const MOST_CHARS = 10000;
const MOST_SOURCES = 10;
const UNKNOWN = "Studio didn't answer, so it isn't known whether this worked. Trying again is safe.";

const failure = (error) => (error.status === 401 ? "" : error instanceof Unreachable ? UNKNOWN : sentence(error.message));

// What a draft begins with. The person fills in what to compare and measure.
export function draftText(found) {
  const { title, compare } = parts(found);
  const lines = found.sources.slice(0, MOST_SOURCES).map((s) => `- ${s.link === "candidate" ? "Possible source: " : ""}${s.nebula}, phase ${s.phase}, `
    + `${s.kind === "round" ? "review" : "defect report"} ${s.round}${s.available ? "" : " (not available)"}${s.excerpt && `: ${s.excerpt}`}`);
  const more = found.sources.length - lines.length;
  return [`Finding (${found.id}): ${title}`, "", "Sources:", ...(lines.length ? lines : ["- None known"]), ...(more > 0 ? [`- and ${more} more in Studio`] : []),
    "", `Compare: ${compare}`, "Measure: "].join("\n").slice(0, MOST_CHARS);
}

export function draftScreen(studio, project, id) {
  const title = heading("Dream");
  const name = h("h2");
  const field = h("textarea", { id: "draft", rows: "16", maxlength: String(MOST_CHARS), on: { input: tell } });
  const state = h("p", { class: "meta" });
  const said = h("p", { class: "result", role: "status" }, "Reading the draft.");
  const ways = h("div", { class: "explained" });
  const origin = h("a", { class: "button", href: "#/dream" }, "See the finding");
  const editor = h("div", { class: "drafting", hidden: true }, h("label", { class: "muted", for: "draft" }, "What to test. Change it as you like."), field, state,
    h("div", { class: "actions" }, button("Use this draft", use, "main"), button("Save", save), origin, button("Delete", remove, "quiet")));
  const path = `/api/drafts/${encodeURIComponent(id)}`;
  let saved = "", sent = () => {}, busy = false, gone = false;

  function tell() {
    state.textContent = field.value === saved ? "Saved in Studio." : "Not saved yet. This browser keeps what you typed.";
  }

  async function save() {
    if (busy) return;
    const text = field.value;
    if (!text) {
      said.textContent = "Write something first.";
      field.focus();
      return;
    }
    busy = true;
    said.textContent = "";
    try {
      await studio.send(path, { text });
      saved = text;
      if (field.value === text) sent();
      said.textContent = "Saved.";
    } catch (error) {
      said.textContent = failure(error);
    }
    busy = false;
    tell();
  }

  async function use() {
    try {
      await navigator.clipboard.writeText(field.value);
      said.textContent = "Copied. Nothing was sent or started: paste it where you plan.";
    } catch {
      field.focus();
      field.select();
      said.textContent = "The browser didn't let Studio copy it. The text is selected now, so you can copy it yourself.";
    }
    const begin = h("p", {}, h("a", { class: "button", href: "#/new" }, "New nebula"));
    ways.replaceChildren(h("h3", {}, "Take it to a planning conversation"), begin);
    try {
      const { sessions } = await studio.read("/api/sessions");
      const mine = sessions.filter((s) => s.project === project && s.session_id);
      if (mine.length) begin.before(h("ul", { class: "choice" }, mine.map(session)));
    } catch (error) {
      if (error.status !== 401) begin.before(h("p", {}, `The project's sessions can't be read. ${sentence(error.message)}`));
    }
  }

  const session = (s) => h("li", {}, h("strong", {}, s.label || "No name"), badge(...standing(s)), openInRex(s)
    || h("a", { class: "button", href: address("sessions", s.id) }, "Set up Open in Rex"));

  async function remove() {
    if (busy || !await confirmed("Delete this draft? It can't be brought back.", "Delete it")) return;
    busy = true;
    try {
      await studio.send(`${path}/delete`);
    } catch (error) {
      if (error.status !== 404) {   // else an earlier try deleted it
        said.textContent = failure(error);
        busy = false;
        return;
      }
    }
    sent();
    if (!gone) studio.go("#/dream", "The draft is deleted.");
  }

  async function load() {
    try {
      const { drafts } = await studio.read(`/api/drafts?project=${encodeURIComponent(project)}`);
      const draft = drafts.find((d) => d.id === id);
      if (!draft) {
        said.textContent = "There is no such draft. It may have been deleted.";
        return;
      }
      name.textContent = parts({ source: draft.finding.startsWith("I") ? "idea" : "", title: draft.finding_title }).title;
      name.classList.toggle("long", name.textContent.length > 120);
      origin.href = address("dream", project, draft.finding);
      saved = field.value = draft.text;
      sent = keepText(field, "draft");   // what was typed here and never saved comes back
      tell();
      editor.hidden = false;
      said.textContent = "";
    } catch (error) {
      if (error.status !== 401) said.textContent = sentence(error.message);
    }
  }

  return {
    page: "Dream", project, heading: title, sources: [], loaded: load(), leave: () => { gone = true; },
    node: h("div", { class: "screen" }, dreamHead(title), h("div", { class: "finding" }, h("p", { class: "label need" }, icon("star"), "Draft experiment"), name),
      editor, said, ways, h("div", { class: "actions" }, h("a", { class: "button", href: "#/dream" }, "All findings"))),
  };
}
