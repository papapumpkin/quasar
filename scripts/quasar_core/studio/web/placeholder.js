// The screen of an address that no other screen has yet, and of addresses that don't exist.

import { h, heading, notice, screenHead } from "/components.js";

export function placeholderScreen(route) {
  const page = route ? "Dream" : "Nothing here";
  const title = heading(page);
  return { page, heading: title, sources: [], node: h("div", { class: "screen" }, screenHead(title), route
    ? notice("Dream isn't available yet", h("p", {}, "This part of Studio isn't built. Lessons can be read from the terminal as before."))
    : notice("There is nothing at this address", h("p", {}, h("a", { href: "#/inbox" }, "Open the inbox")))) };
}
