// The screens of addresses that no other screen has yet, and of addresses that don't exist.

import { h, heading, notice, screenHead, swap } from "/components.js";
import { nebulaScreen } from "/frame.js";

const NAMES = { evidence: "Evidence", dream: "Dream", run: "Run" };

const unavailable = (name) => notice(`${name} isn't available yet`,
  h("p", {}, "This part of Studio isn't built. The nebula can be read and steered from the terminal as before."));

export function placeholderScreen(route, studio) {
  if (!route) {
    const title = heading("Nothing here");
    return { page: "Nothing here", heading: title, sources: [], node: h("div", { class: "screen" }, screenHead(title),
      notice("There is nothing at this address", h("p", {}, h("a", { href: "#/inbox" }, "Open the inbox")))) };
  }
  const name = NAMES[route.name];
  if (!route.nebula) {
    const title = heading(name);
    return { page: name, heading: title, sources: [],
      node: h("div", { class: "screen" }, screenHead(title), unavailable(name)) };
  }
  const [id] = route.name === "evidence" ? route.parts : [];
  const about = h("div");
  return nebulaScreen(route, studio, { node: h("div", { class: "sections" }, about, unavailable(name)), show({ doc }) {
    const known = doc?.phases.find((p) => p.id === id);
    const unknown = doc ? `This nebula has no phase ${id}` : `Phase ${id}`;
    swap(about, [known, unknown], () => id && h("p", {}, known ? `Phase ${known.n}: ${known.title}` : unknown));
  } });
}
