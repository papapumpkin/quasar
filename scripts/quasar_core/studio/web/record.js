// The text of a report or proof, loaded when it is opened and in parts when it is long.

import { button, h, sentence } from "/components.js";

const KB = 1000;

// `path` is the address of the phase's evidence on the server.
export function recordText(studio, path, { kind, number }, words, open = false) {
  const text = h("pre", { class: "record", tabindex: "0", "aria-label": words });
  const said = h("p", { class: "result", role: "status" });
  const more = h("div", { class: "actions" });
  const node = h("details", { class: "folded record-box", open }, h("summary", {}, h("strong", {}, words)), text, more, said);
  text.hidden = true;
  let size = null, busy = false;

  async function load(offset) {
    if (busy) return;
    busy = true;
    said.textContent = "";
    try {
      const part = await studio.read(`${path}/${kind}/${number}?offset=${offset}`);
      if (offset && part.size !== size) {   // another check has written it meanwhile
        busy = false;
        await load(0);
        return;
      }
      if (!offset) text.replaceChildren();
      size = part.size;
      text.append(part.text);
      text.hidden = false;
      more.replaceChildren(...(part.next === null ? [] : [button("Show more", () => load(part.next)),
        h("span", { class: "meta" }, `${Math.round(part.next / KB)} of ${Math.round(size / KB)} kB shown`)]));
      if (!size) said.textContent = "It is empty.";
    } catch (error) {
      if (error.status !== 401) said.textContent = sentence(error.message);
    }
    busy = false;
  }

  node.addEventListener("toggle", () => { if (node.open && size === null) load(0); });
  return node;
}
