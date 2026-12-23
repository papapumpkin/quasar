// The page's addresses, all after `#/`, and where each was scrolled to.

import { currentAddress, keepScroll, keptScroll } from "/places.js";

const PLAIN = ["inbox", "nebulas", "sessions", "new", "evidence", "dream"];
const TABS = ["plan", "changes", "comments", "run", "evidence"];
const STORE = "quasar-studio-scroll";

export function address(...parts) {
  return "#/" + parts.map(encodeURIComponent).join("/");
}

// {name, parts} of an address, where a nebula's name is its tab and it also has `project` and
// `nebula`; null when no screen has this address.
export function parse(hash) {
  let parts;
  try {
    parts = hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
  } catch {
    return null;
  }
  const [first, ...rest] = parts;
  if (first === "") return { name: "inbox", parts: [] };
  if (PLAIN.includes(first)) return { name: first, parts: rest };
  const [project, nebula, tab, ...more] = rest;
  if (first !== "n" || !project || !nebula || !TABS.includes(tab)) return null;
  if (tab === "evidence" && !more[0]) return null;
  return { name: tab, project, nebula, parts: more };
}

function stored() {
  try {
    return JSON.parse(sessionStorage.getItem(STORE)) ?? {};
  } catch {
    return {};
  }
}

export class Router {
  // show(route, {first}) puts the route's screen on the page; `first` on the page's first.
  constructor(show) {
    this.show = show;
    this.scrolls = stored();
    this.entry = null;     // the history entry on the page
    this.address = null;   // and its address
    this.waiting = null;   // where to scroll once the screen has its content
    history.scrollRestoration = "manual";
    const store = () => {
      this.leave();
      sessionStorage.setItem(STORE, JSON.stringify(this.scrolls));
    };
    window.addEventListener("pagehide", store);
    // A phone may drop a hidden page without another word.
    document.addEventListener("visibilitychange", () => document.hidden && store());
    for (const moved of ["wheel", "touchmove", "pointerdown", "keydown"]) {
      window.addEventListener(moved, () => { this.waiting = null; }, { passive: true });
    }
  }

  leave() {
    if (!this.entry) return;
    this.scrolls[this.entry] = this.waiting ?? window.scrollY;
    keepScroll(this.address, this.scrolls[this.entry]);
  }

  // Show the screen of the current address. An entry of the history seen before keeps its place,
  // and a page opened anew takes up the one this address had.
  arrive() {
    const first = this.entry === null;
    this.leave();
    this.entry = history.state?.entry ?? null;
    if (!this.entry) {
      this.entry = `${Date.now()}-${Math.random()}`;
      history.replaceState({ entry: this.entry }, "");
    }
    this.address = currentAddress();
    this.waiting = this.scrolls[this.entry] ?? (first ? keptScroll(this.address) : 0);
    this.show(parse(location.hash), { first });
  }

  // Called as a screen's content comes in, until the place is reached or the `last` of it is there.
  settle(last) {
    if (this.waiting === null) return;
    window.scrollTo(0, this.waiting);
    if (last || Math.abs(window.scrollY - this.waiting) <= 1) this.waiting = null;
  }
}
