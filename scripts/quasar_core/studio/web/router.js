// The page's addresses, all after `#/`, and where each was scrolled to.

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
    this.waiting = null;   // where to scroll once the screen has its content
    history.scrollRestoration = "manual";
    window.addEventListener("pagehide", () => {
      this.leave();
      sessionStorage.setItem(STORE, JSON.stringify(this.scrolls));
    });
  }

  leave() {
    if (this.entry) this.scrolls[this.entry] = this.waiting ?? window.scrollY;
  }

  // Show the screen of the current address. An entry of the history seen before keeps its place.
  arrive() {
    const first = this.entry === null;
    this.leave();
    this.entry = history.state?.entry ?? null;
    if (!this.entry) {
      this.entry = `${Date.now()}-${Math.random()}`;
      history.replaceState({ entry: this.entry }, "");
    }
    this.waiting = this.scrolls[this.entry] ?? 0;
    this.show(parse(location.hash), { first });
  }

  // A screen calls this once its content is there.
  settle() {
    if (this.waiting === null) return;
    window.scrollTo(0, this.waiting);
    this.waiting = null;
  }
}
