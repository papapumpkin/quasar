// The screen of an address that leads nowhere.

import { h, heading, notice, screenHead } from "/components.js";

export function placeholderScreen() {
  const title = heading("Nothing here");
  return { page: "Nothing here", heading: title, sources: [], node: h("div", { class: "screen" }, screenHead(title),
    notice("There is nothing at this address", h("p", {}, h("a", { href: "#/inbox" }, "Open the inbox")))) };
}
