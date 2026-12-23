// Writing about a plan: comments on its sections and replies. The browser keeps every unsent text
// with its request ID until Studio has answered, so sending again never adds a second one.

import { Refused, Unreachable } from "/api.js";
import { button, h, hiddenText, sentence } from "/components.js";
import { keptTexts, setText } from "/places.js";

const MOST_QUOTED = 4000;   // characters the server takes
const UNKNOWN = "Studio didn't answer, so it isn't known whether this arrived. Send it again: it is added only once.";

export const shortRevision = (revision) => revision.slice(0, 8);

// Unsent texts belong to the nebula, whichever of its screens they were written on.
const placeOf = (nebula) => `${nebula.address}/drafts`;

function draftOf(text) {
  try {
    const draft = JSON.parse(text);
    return typeof draft?.body === "string" ? draft : null;
  } catch {
    return null;
  }
}

// The unsent comments on sections: [{section, title, path, revision, quote, body, request}].
export const unsentComments = (nebula) => Object.entries(keptTexts(placeOf(nebula)))
  .filter(([name]) => name.startsWith("comment:")).map(([, text]) => draftOf(text)).filter((draft) => draft?.section);

// A text field that sends {request_id, body, ...} to `path`. The draft is kept under `name`; `fresh`
// is what a new one holds besides its text, and `extra(draft)` gives the other fields to send.
function writer(studio, nebula, { name, label, words, path, extra = () => ({}), fresh = {}, onSent, onRefused, beside = [] }) {
  const place = placeOf(nebula);
  let draft = draftOf(keptTexts(place)[name] ?? "") ?? { body: "", ...fresh };
  let busy = false;
  const field = h("textarea", { rows: "3", maxlength: "10000", "aria-label": label, on: { input: () => {
    change({ body: field.value });
  } } });
  field.value = draft.body;
  const said = h("p", { class: "result", role: "status" });
  const submit = h("button", { type: "submit", class: "main" }, words);
  const form = h("form", { class: "write", on: { submit: (event) => { event.preventDefault(); send(); } } },
    field, h("div", { class: "actions" }, submit, ...beside), said);

  // Another text is another request.
  function change(what) {
    draft = { ...draft, ...what, request: null };
    keep();
  }
  const keep = () => setText(name, draft.body ? JSON.stringify(draft) : "", place);

  async function send() {
    if (busy) return;
    if (!draft.body.trim()) {
      said.textContent = "Write something first.";
      field.focus();
      return;
    }
    draft.request ??= crypto.randomUUID();
    keep();
    const sent = draft;
    busy = submit.disabled = field.readOnly = true;
    said.textContent = "";
    try {
      const comment = await studio.send(path, { request_id: sent.request, body: sent.body, ...extra(sent) });
      if (draftOf(keptTexts(place)[name] ?? "")?.request === sent.request) setText(name, "", place);
      draft = { body: "", ...fresh };
      field.value = "";
      onSent?.(comment);
    } catch (error) {
      if (error.status !== 401) said.textContent = error instanceof Unreachable ? UNKNOWN : sentence(error.message);
      if (error instanceof Refused) onRefused?.(error);
    } finally {
      busy = submit.disabled = field.readOnly = false;
    }
  }
  return { form, field, change, draft: () => draft, drop: () => setText(name, "", place) };
}

// The place under a section where a comment on it is written. `open(section, revision, quote)`
// starts one; an unsent one is there again by itself. `now(revision)` tells it what the plan is now.
// The focus goes to `opener` once the person discards what they wrote.
export function commentPlace(studio, nebula, sectionId, opener) {
  const node = h("div", { class: "compose", hidden: true });
  const said = h("p", { class: "result", role: "status" });
  const place = h("div", { class: "compose-place" }, node, said);
  let writing = null, current = null;

  function build(fresh) {
    const about = h("div", { class: "about" });
    const close = () => {
      writing.drop();
      writing = null;
      node.hidden = true;
      node.replaceChildren();
    };
    const useCurrent = button("Comment on the current version instead", () => {
      writing.change({ revision: current });
      useCurrent.hidden = true;
      describe();
    });
    useCurrent.hidden = true;
    writing = writer(studio, nebula, {
      name: `comment:${sectionId}`, label: `Comment on ${fresh.title}`, words: "Add comment", path: `${nebula.path}/comments`, fresh,
      extra: (draft) => ({ quote: draft.quote, section: draft.path, section_id: draft.section, revision: draft.revision }),
      onSent(comment) {
        close();
        const link = h("a", { href: `${nebula.address}/comments` }, "Send it to your agent from Comments");
        said.replaceChildren("Comment added. ", link, ".");
        link.focus({ preventScroll: true });
      },
      onRefused(error) { useCurrent.hidden = error.status !== 404 || !current; },
      beside: [button("Discard", () => { close(); opener?.focus(); }, "quiet"), useCurrent],
    });
    function describe() {
      const { quote, revision } = writing.draft();
      about.replaceChildren(...[
        h("p", { class: "meta" }, `On ${fresh.path}, version ${shortRevision(revision)}.`
          + (current && current !== revision ? " The plan has changed since; the comment stays with the version you read." : "")),
        quote && h("blockquote", {}, quote),
        quote && button("Leave out the quote", () => { writing.change({ quote: "" }); describe(); writing.field.focus(); }, "quiet"),
      ].filter(Boolean));
    }
    describe();
    writing.describe = describe;
    node.replaceChildren(about, writing.form);
    node.hidden = false;
    said.replaceChildren();
  }

  const kept = unsentComments(nebula).find((draft) => draft.section === sectionId);
  if (kept) build(kept);
  return {
    node: place,
    open(section, revision, quote) {
      const quoted = quote.slice(0, MOST_QUOTED);
      if (!writing) build({ section: section.id, title: section.title, path: section.path, revision, quote: quoted });
      else if (quoted) {
        writing.change({ quote: quoted, revision });
        writing.describe();
      }
      writing.field.focus();
    },
    now(revision) {
      if (revision === current) return;
      current = revision;
      writing?.describe();
    },
  };
}

export function replyForm(studio, nebula, comment) {
  const { form } = writer(studio, nebula, {
    name: `reply:${comment.id}`, label: `Reply to comment ${comment.id}`, words: ["Reply", hiddenText(` to ${comment.id}`)],
    path: `${nebula.path}/comments/${encodeURIComponent(comment.id)}/reply`,
  });
  return form;
}
