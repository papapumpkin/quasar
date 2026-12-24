// The conversation about a plan: every comment with its thread, the version it was made on, and
// whether the plan has moved on from it.

import { badge, button, h, icon, keep, notice, sentence, swap, when } from "/components.js";
import { replyForm, shortRevision } from "/compose.js";
import { isOpen, nebulaOf, nebulaScreen, plural } from "/frame.js";
import { holds, planText, prose } from "/prose.js";

const PEOPLE = { you: "You", agent: "Agent" };
const textIn = (value) => (typeof value === "string" ? value : "");
const isDate = (at) => typeof at === "string" && !Number.isNaN(Date.parse(at));

// Whether it has words the agent wasn't sent, as `view.unsent` in quasar decides.
const unsent = (comment) => isOpen(comment) && comment.thread.at(-1).author !== "agent" && (comment.sent ?? 0) < comment.thread.length;

export function commentsScreen(route, studio) {
  const nebula = nebulaOf(route);
  const [only] = route.parts;
  const sending = h("div", { class: "sending" });
  const said = h("p", { class: "result", role: "status" });
  const damaged = h("p", { class: "stale", hidden: true });
  const none = h("div");
  const open = h("div", { class: "comments" });
  const resolved = h("div", { class: "comments" });
  const count = h("strong");
  const done = h("details", { class: "folded", hidden: true, open: only !== undefined }, h("summary", {}, count), resolved);
  const node = h("div", { class: "comment-screen" }, only !== undefined && h("a", { class: "button", href: `${nebula.address}/comments` }, "All comments"),
    sending, said, damaged, none, open, done);
  const originals = new Map();   // by revision and section: {html} or {missing: why}; a version never changes
  let comments = null, plan = null, text = "";

  const address = (comment) => `${nebula.path}/revisions/${encodeURIComponent(comment.revision)}/sections/${encodeURIComponent(comment.section_id)}`;

  // The section as the comment saw it, or null while it is being asked for.
  function original(comment) {
    const path = address(comment);
    if (!originals.has(path)) {
      originals.set(path, null);
      studio.read(path).then((section) => originals.set(path, section), (error) => {
        if (error.status === 404) originals.set(path, { missing: sentence(error.message) });
        else originals.delete(path);   // asked again with the next answer about the plan
      }).then(draw);
    }
    return originals.get(path);
  }

  // Why the comment needs another look, or "".
  function outdated(comment) {
    if (!plan?.revision) return "";
    const now = plan.sections.find((s) => s.id === comment.section_id);
    const quote = textIn(comment.quote);
    if (quote && !holds(text, quote)) return "The text it quotes isn't in the plan any more.";
    if (comment.section_id && !now) return "Its section isn't in the plan any more.";
    if (!comment.revision || comment.revision === plan.revision) return "";
    const was = original(comment);
    return was?.html !== undefined && was.html !== now?.html ? "Its section has changed since." : "";
  }

  async function act(what) {
    said.textContent = "";
    try {
      said.textContent = (await what()) ?? "";
    } catch (error) {
      if (error.status !== 401) said.textContent = sentence(error.message);
    }
  }

  const send = () => act(async () => {
    const { ids } = await studio.send(`${nebula.path}/comments/send`);
    return `${plural(ids.length, "comment")} sent. An agent that waits for this page gets them now; any other reads them with `
      + `“quasar comments ${nebula.name}”.`;
  });

  function card(first) {
    const states = h("div", { class: "states" });
    const quote = h("div");
    const thread = h("ol", { class: "thread" });
    const about = h("div", { class: "about" });
    let current = first;
    const was = h("div");
    const before = h("details", { class: "folded original", on: { toggle: () => showOriginal() } },
      h("summary", {}, h("strong", {}, `The section as it was, version ${shortRevision(textIn(first.revision))}`)), was);
    before.hidden = !first.revision;
    const path = h("h2", {}, textIn(first.section) || "The plan");
    const resolve = h("div", { class: "actions" });
    const node = h("article", { class: "panel remark", "aria-label": `Comment ${first.id}` },
      h("header", {}, icon("comment", "action"), path, states), quote, thread, about, before, replyForm(studio, nebula, first), resolve);

    // Asked for once the person opens it; its arrival draws the screen again.
    function showOriginal() {
      const section = before.open ? original(current) : undefined;
      if (section !== undefined) swap(was, section ?? "asked for", () => (section?.html !== undefined
        ? prose(section.html || "<p>It had no text.</p>") : h("p", {}, section?.missing ?? "Asking for it.")));
    }

    return { node, update(comment) {
      current = comment;
      showOriginal();
      const why = outdated(comment);
      swap(states, [comment.resolved, why !== "", unsent(comment)], () => [
        comment.resolved ? badge("Resolved", "check", "done") : badge("Open", "circle", "action"),
        why && badge("Needs another look", "alert", "need"), unsent(comment) && badge("Not sent yet", "out", "muted")]);
      swap(quote, comment.quote, () => textIn(comment.quote) && h("blockquote", {}, comment.quote));
      swap(thread, comment.thread, () => comment.thread.map((said) => h("li", {},
        h("p", { class: "meta" }, h("strong", {}, PEOPLE[said.author] ?? said.author), " ", isDate(said.at) && when(said.at)), h("p", { class: "words" }, said.body))));
      swap(about, [why, comment.revision, plan?.revision], () => [why && h("p", {}, why), ...history(comment)]);
      swap(resolve, comment.resolved, () => button(comment.resolved ? "Reopen" : "Resolve", () => act(async () => {
        await studio.send(`${nebula.path}/comments/${encodeURIComponent(comment.id)}/resolve`, { resolved: !comment.resolved });
      })));
    } };
  }

  // What is known of the version a comment was made on.
  function history(comment) {
    if (!comment.revision) {
      return [h("p", { class: "muted" }, "It was made on the page of “quasar view”, so the version it is about isn't known.")];
    }
    return [plan?.revision && plan.revision !== comment.revision
      && h("a", { href: `${nebula.address}/changes/${encodeURIComponent(comment.revision)}` }, "What changed in the plan since")];
  }

  function draw() {
    if (!comments) return;
    const shown = only === undefined ? comments : comments.filter((comment) => comment.id === only);
    keep(open, shown.filter(isOpen), (comment) => comment.id, card);
    const closed = shown.filter((comment) => comment.resolved);
    keep(resolved, closed, (comment) => comment.id, card);
    done.hidden = !closed.length;
    count.textContent = plural(closed.length, "resolved comment");
    const waiting = comments.filter(unsent).length;
    swap(sending, waiting, () => waiting > 0 && [
      h("p", {}, `${plural(waiting, "comment")} ${waiting === 1 ? "hasn't" : "haven't"} been sent to your agent yet.`), button("Send to your agent", send, "main")]);
    swap(none, [comments.length, shown.length], () => !shown.length && (comments.length
      ? notice("No such comment", h("p", {}, `This nebula has no comment ${only}.`))
      : notice("No comments yet", h("p", {}, "Comment on a section in ", h("a", { href: `${nebula.address}/plan` }, "the plan"),
        ". Select some of its text first to quote it."))));
  }

  return nebulaScreen(route, studio, {
    node,
    show(snapshot) {
      ({ comments } = snapshot);
      const trouble = snapshot.degraded.find((d) => d.part === "comments");
      damaged.hidden = !trouble;
      damaged.textContent = trouble ? `Some comments can't be shown: ${trouble.reason}.` : "";
      draw();
    },
    sources: [[`${nebula.path}/plan`, { show(answer) {
      if (answer.revision !== plan?.revision) text = planText(answer.sections);
      plan = answer;
      draw();
    } }]],
  });
}
