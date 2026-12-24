// The parts every screen is built from. Text goes in as text, never as HTML.

import { quasar } from "/motif.js";

const SVG = "http://www.w3.org/2000/svg";
const ICONS = {
  alert: "M12 4L21 20H3ZM12 10V14.5M12 17.3V17.4",
  branch: "M7 3.5a2 2 0 1 0 0 4a2 2 0 1 0 0-4M7 16.5a2 2 0 1 0 0 4a2 2 0 1 0 0-4M17 5.5a2 2 0 1 0 0 4a2 2 0 1 0 0-4M7 7.5V16.5M17 9.5C17 14 7 11 7 16.5",
  check: "M5 12.5L10 17.5L19 7.5",
  chevron: "M9 5L16 12L9 19",
  circle: "M12 4a8 8 0 1 0 0 16a8 8 0 1 0 0-16",
  close: "M6 6L18 18M18 6L6 18",
  code: "M8 7L3 12L8 17M16 7L21 12L16 17M14 5L10 19",
  comment: "M4 5H20V16H11L7 20V16H4Z",
  dream: "M19.5 14.5A8 8 0 1 1 10 4.5A6.5 6.5 0 0 0 19.5 14.5Z",
  evidence: "M3 12H7L10 5L14 19L17 12H21",
  file: "M6 3H14L18 7V21H6ZM14 3V7H18M9 12H15M9 16H15",
  host: "M4 5H20V11H4ZM4 13H20V19H4ZM7.5 8H7.6M7.5 16H7.6",
  inbox: "M4 13L6.5 5H17.5L20 13V19H4ZM4 13H9L10.5 15.5H13.5L15 13H20",
  live: "M12 9a3 3 0 1 0 0 6a3 3 0 1 0 0-6",
  more: "M5 12H5.1M12 12H12.1M19 12H19.1",
  nebulas: "M12 4L21 9L12 14L3 9ZM4 13L12 17.5L20 13M4 16.5L12 21L20 16.5",
  out: "M7 17L17 7M9 7H17V15",
  plus: "M12 5V19M5 12H19",
  runs: "M7 5L19 12L7 19Z",
  search: "M11 5a6 6 0 1 0 0 12a6 6 0 1 0 0-12M15.5 15.5L20 20",
  sessions: "M3 5H21V19H3ZM7 9.5L10 12L7 14.5M12 15H16",
  spin: "M5 11A7.2 7.2 0 0 1 18 7.5M18 3.5V7.5H14M19 13A7.2 7.2 0 0 1 6 16.5M6 20.5V16.5H10",
  star: "M12 3L13.8 10.2L21 12L13.8 13.8L12 21L10.2 13.8L3 12L10.2 10.2Z",
};
const STAGES = {
  draft: ["Draft", "file", "action"], approved: ["Approved, not started", "check", "live"],
  running: ["Running", "live", "live"], "needs-planner": ["Needs a decision", "alert", "need"],
  finished: ["Finished", "check", "done"], empty: ["No plan yet", "circle", "muted"],
  unreadable: ["Can't be read", "alert", "pink"],
};

// An element. Attributes that are null or false are left out; `on` holds event listeners.
export function h(tag, { on = {}, ...attributes } = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (value !== null && value !== undefined && value !== false) node.setAttribute(name, value === true ? "" : value);
  }
  for (const [event, listener] of Object.entries(on)) node.addEventListener(event, listener);
  node.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}

export function icon(name, tone = "") {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("class", `icon i-${name} ${tone}`.trim());
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(SVG, "path");
  path.setAttribute("d", ICONS[name]);
  svg.append(path);
  return svg;
}

export const hiddenText = (text) => h("span", { class: "sr-only" }, text);

// Where something stands, in words with an icon and a tone.
export const badge = (words, sign, tone) => h("span", { class: `badge ${tone}` }, icon(sign), words);

export const stageBadge = (stage) => badge(...STAGES[stage]);

// A reason the server gives, such as "no Rex server is running there", as a sentence.
export const sentence = (text) => text.charAt(0).toUpperCase() + text.slice(1).replace(/\.?$/, ".");

const clock = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const day = new Intl.DateTimeFormat(undefined, { year: "numeric", month: "short", day: "numeric" });
const full = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "medium" });

export const clockTime = (ms) => clock.format(ms);
export const fullTime = (at) => full.format(Date.parse(at));

function ago(at) {
  const minutes = Math.floor((Date.now() - Date.parse(at)) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes}m ago`;
  if (minutes < 24 * 60) return `${Math.floor(minutes / 60)}h ago`;
  if (minutes < 30 * 24 * 60) return `${Math.floor(minutes / 60 / 24)}d ago`;
  return day.format(Date.parse(at));
}

// How long ago something was. `keepTimes` keeps every one on the page right.
export const when = (at) => h("time", { datetime: at, title: fullTime(at) }, ago(at));

export function keepTimes() {
  setInterval(() => {
    for (const node of document.querySelectorAll("time")) {
      const text = ago(node.dateTime);
      if (node.textContent !== text) node.textContent = text;
    }
  }, 20000);
}

// A screen's heading, the element that gets the focus on arrival.
export function heading(...content) {
  return h("h1", { tabindex: "-1" }, ...content);
}

export function screenHead(title, ...beside) {
  return h("header", { class: "screen-head" }, title, quasar("large", 900), ...beside);
}

// Said where a list would be: what is the case and what to do next.
export function notice(title, ...text) {
  return h("section", { class: "panel notice" }, h("h2", {}, title), ...text);
}

export const command = (text) => h("code", {}, text);

export const button = (words, click, className = "") => h("button", { type: "button", class: className, on: { click } }, words);

// Ask the person before something they may not want. Gives whether they chose `yes`.
export function confirmed(question, yes) {
  return new Promise((answer) => {
    const finish = (value) => {
      window.removeEventListener("hashchange", cancel);
      dialog.remove();
      answer(value);
    };
    const cancel = () => finish(false);
    const dialog = h("dialog", { class: "panel", "aria-labelledby": "question", on: { close: cancel } },
      h("p", { id: "question" }, question),
      h("div", { class: "actions" }, button(yes, () => finish(true), "main"), button("Cancel", cancel)));
    window.addEventListener("hashchange", cancel);
    document.body.append(dialog);
    dialog.showModal();
  });
}

// Opens this address in a narrow window to put beside Rex. Shown where the page is wide.
export function companionButton(studio) {
  return h("button", { type: "button", class: "companion", on: { click: () => {
    const opened = window.open(location.href, "quasar-studio-companion", `popup,width=700,height=${screen.availHeight}`);
    studio.say(opened ? "" : "The browser kept the companion window from opening. Allow pop-ups for Studio, then try again.");
  } } }, icon("out"), "Open companion window");
}

// One line of a list, a link as a whole, with `action` beside it.
export function row({ href, sign, tone, title, meta, detail, badge, stale, action }) {
  return h("li", { class: "item" },
    h("a", { class: "item-link", href },
      icon(sign, tone),
      h("span", { class: "item-text" },
        h("strong", {}, title),
        detail && h("span", { class: "item-detail" }, detail),
        h("span", { class: "meta" }, ...meta),
        stale && h("span", { class: "stale" }, icon("alert"), `Not current since ${fullTime(stale.since)}: ${stale.reason}`)),
      badge, icon("chevron")),
    action);
}

// Make `list` show `rows` in order. A row whose content is the same keeps its element, and the
// focus stays where it was, or goes to a neighbour when its row went away.
export function fill(list, rows, key, build) {
  const old = new Map([...list.children].map((node) => [node.rowKey, node]));
  const focused = list.contains(document.activeElement) ? document.activeElement : null;
  const home = focused && [...list.children].find((node) => node.contains(focused));
  const place = home && [...list.children].indexOf(home);
  const role = focused?.localName;
  const nodes = rows.map((data) => {
    const [name, content] = [key(data), JSON.stringify(data)];
    const known = old.get(name);
    if (known?.rowContent === content) return known;
    const made = build(data);
    made.rowKey = name;
    made.rowContent = content;
    return made;
  });
  if (nodes.length !== list.children.length || nodes.some((node, i) => node !== list.children[i])) {
    list.replaceChildren(...nodes);
  }
  if (!focused || document.activeElement === focused) return;
  if (focused.isConnected) {
    focused.focus({ preventScroll: true });
    return;
  }
  const next = nodes.find((node) => node.rowKey === home.rowKey) ?? nodes[Math.min(place, nodes.length - 1)];
  const target = next?.querySelector(role) ?? next?.querySelector("a, button") ?? document.querySelector("h1");
  target?.focus({ preventScroll: true });
}

// Make `list` show `items` in order, each with the part `make(item)` gave the first time: {node,
// update(item)}. A part stays as long as its item does, with whatever the person does in it.
export function keep(list, items, key, make) {
  const known = list.parts ?? new Map();
  list.parts = new Map(items.map((item) => [key(item), known.get(key(item)) ?? make(item)]));
  for (const item of items) list.parts.get(key(item)).update(item);
  const nodes = [...list.parts.values()].map((part) => part.node);
  for (const node of [...list.children]) if (!nodes.includes(node)) node.remove();
  nodes.forEach((node, i) => { if (list.children[i] !== node) list.insertBefore(node, list.children[i] ?? null); });
  list.hidden = !nodes.length;
}

// Put what `build` returns into `box`, unless it was built from the same `content` last time.
export function swap(box, content, build) {
  const signature = JSON.stringify(content);
  if (box.builtFrom === signature) return;
  box.builtFrom = signature;
  box.replaceChildren(...[build()].flat().filter(Boolean));
  box.hidden = !box.childNodes.length;
}
