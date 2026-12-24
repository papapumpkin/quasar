// Text of a plan that the server made into HTML from markdown, and finding a quote in it. The server
// escapes all markup and allows only links to http, https and mail addresses, and to `#` places.

import { h } from "/components.js";

const BLOCKS = "p, li, td, th, pre, h1, h2, h3, h4, h5, h6, blockquote, hr, summary";

// The only place where HTML goes into the page.
export function prose(html) {
  const box = h("div", { class: "prose" });
  box.innerHTML = html;
  for (const link of box.querySelectorAll('a[href^="#"]')) link.replaceWith(...link.childNodes);   // `#` is a screen here
  return box;
}

export const squash = (text) => text.replace(/\s+/g, " ").trim();

// The text of rendered HTML with white space collapsed, and a space where a block ends.
function textOf(html) {
  const box = prose(html);
  for (const block of box.querySelectorAll(BLOCKS)) {
    block.before(" ");
    block.after(" ");
  }
  return squash(box.textContent);
}

export const planText = (sections) => sections.map((s) => `${squash(s.title)} ${textOf(s.html)}`).join(" ");

// Whether a quote, or else its first line, is in the text: as the page of `quasar view` finds one.
export function holds(text, quote) {
  const first = quote.split("\n").map(squash).find(Boolean) ?? "";
  return [squash(quote), first].some((needle) => needle && text.includes(needle));
}

// What is selected inside `node`, or nothing.
export function selectedIn(node) {
  const selection = getSelection();
  if (!selection.rangeCount || selection.isCollapsed) return "";
  const { commonAncestorContainer: inside } = selection.getRangeAt(0);
  return node.contains(inside) ? selection.toString().trim() : "";
}
