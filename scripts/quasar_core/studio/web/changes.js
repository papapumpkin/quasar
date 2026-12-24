// What changed in the plan, section by section, since the person last reviewed it or since any other
// version that an address names.

import { approval } from "/approve.js";
import { badge, h, hiddenText, icon, keep, notice, sentence, swap } from "/components.js";
import { shortRevision } from "/compose.js";
import { nebulaOf, nebulaScreen, plural } from "/frame.js";

const NEAR = 2;   // unchanged lines shown around a change
const KINDS = { added: ["New section", "plus", "live"], removed: ["Taken out", "close", "pink"], changed: ["Changed", "file", "action"] };

function line({ op, text }) {
  if (op === " ") return h("p", { class: "line" }, h("span", { class: "op" }), h("span", {}, text));
  const [tag, sign, words] = op === "+" ? ["ins", "+", "Added: "] : ["del", "−", "Removed: "];
  return h(tag, { class: "line" }, h("span", { class: "op", "aria-hidden": "true" }, sign), h("span", {}, hiddenText(words), text));
}

// The changed lines with a few around them; how many others there are is said in their place.
function lines(all) {
  const near = all.map((_, i) => all.slice(Math.max(0, i - NEAR), i + NEAR + 1).some((l) => l.op !== " "));
  const shown = [];
  for (let i = 0; i < all.length; i++) {
    if (near[i]) {
      shown.push(line(all[i]));
      continue;
    }
    const start = i;
    while (i + 1 < all.length && !near[i + 1]) i++;
    shown.push(h("p", { class: "gap" }, plural(i - start + 1, "unchanged line")));
  }
  return shown;
}

function entry({ path, kind }) {
  const title = h("strong");
  const what = h("span");
  const body = h("div", { class: "lines" });
  const node = h("details", { class: "diff", open: true }, h("summary", {}, title, what), body);
  return { node, update(change) {
    title.textContent = change.path ?? path;
    swap(what, change.kind, () => badge(...KINDS[change.kind ?? kind]));
    swap(body, change.lines, () => (change.lines.length ? lines(change.lines) : h("p", { class: "gap" }, "It has no text.")));
  } };
}

export function changesScreen(route, studio) {
  const nebula = nebulaOf(route);
  const [asked] = route.parts;
  const refused = h("p", { class: "result", role: "alert" }, route.said);
  const basis = h("p", { class: "lead" });
  const list = h("div", { class: "diffs" });
  const none = h("div");
  const approving = approval(studio, nebula, { marking: true });
  const node = h("div", { class: "changes" }, refused, basis, list, none, approving.node);
  const usual = () => h("a", { class: "button", href: `${nebula.address}/changes` }, "Compare with your last review");

  const uncompared = (title) => notice(title, h("p", {},
    "An older Studio stored the version this compares with, without all of the plan's settings. Whether one of those changed isn't known."));

  function show({ from, to, basis: how, changes, facts_left_out: unsure = false }) {
    const same = from === to;
    swap(basis, [from, to, how], () => to && [{
      reviewed: "Since your last review.",
      "first-seen": "You haven't marked a version as reviewed yet, so this compares with the first version Studio saw.",
      asked: `Since version ${shortRevision(from)}.`,
    }[how], how === "asked" && usual()]);
    keep(list, changes, (change) => change.section, entry);
    swap(none, [same, changes.length, to, unsure], () => {
      if (!to) return notice("Nothing to compare yet", h("p", {}, "The plan can't be read, or there is none yet."));
      if (changes.length) return unsure && uncompared("The settings are not compared");
      return same ? notice("No changes", h("p", {}, icon("check", "done"), " The plan is the version this compares with."))
        : unsure ? uncompared("Nothing the plan's sections say has changed")
        : notice("Nothing the plan says has changed", h("p", {}, "Only spacing or comments changed in its files."));
    });
    approving.onPage(to, how === "reviewed" && same);
  }

  function refuse(error) {
    list.replaceChildren();
    list.parts = null;
    basis.builtFrom = none.builtFrom = null;
    basis.replaceChildren();
    none.hidden = false;
    none.replaceChildren(notice("That version can't be compared", h("p", {}, sentence(error.message)), usual()));
  }

  const query = asked === undefined ? "" : `?from=${encodeURIComponent(asked)}`;
  return nebulaScreen(route, studio, {
    node, show: approving.show, showSession: approving.showSession,
    sources: [[`${nebula.path}/changes${query}`, { show, refuse }]],
  });
}
