// What stays around every screen: navigation, projects, the top bar, and whether the server answers.

import { clockTime, command, h, hiddenText, icon, screenHead, swap } from "/components.js";
import { filter, onFilter, setFilter } from "/filter.js";
import { labelOf, projectSelect } from "/lists.js";
import { quasar } from "/motif.js";

const SCREENS = [["inbox", "Inbox"], ["nebulas", "Nebulas"], ["sessions", "Sessions"], ["evidence", "Evidence"], ["dream", "Dream"]];
const TABS = [["inbox", "Inbox", "inbox"], ["nebulas", "Runs", "runs"], ["sessions", "Sessions", "sessions"]];
const LISTS = ["inbox", "nebulas"];

export class Shell {
  // `signOut` is called when the person asks for it.
  constructor({ signOut }) {
    this.projects = [];
    this.current = null;   // the name of the screen in the navigation
    this.links = [];
    this.counts = [];
    this.states = [];
    this.main = h("main", { id: "main" });
    this.root = h("div", { class: "shell" }, this.skip(), this.sidebar(signOut),
      h("div", { class: "stage" }, this.topbar(), this.messages(), this.main), this.tabs(), this.more(signOut));
    onFilter(() => this.update());
    document.addEventListener("keydown", (event) => this.shortcut(event));
  }

  skip() {
    return h("button", { type: "button", class: "skip", on: { click: () => this.main.querySelector("h1")?.focus() } }, "Skip to content");
  }

  link(name, words, sign) {
    const count = name === "inbox" && h("span", { class: "count", hidden: true });
    const node = h("a", { href: `#/${name}` }, icon(sign), h("span", {}, words), count);
    this.links.push([name, node]);
    if (count) this.counts.push(count);
    return node;
  }

  brand() {
    return h("a", { class: "brand", href: "#/inbox" }, quasar("mark", 260), h("span", {}, "Quasar Studio"));
  }

  // Whether this Studio server answers, in words and a sign.
  serverState() {
    const node = h("p", { class: "server" });
    this.states.push(node);
    return node;
  }

  sidebar(signOut) {
    this.projectList = h("ul");
    return h("aside", { class: "side" }, this.brand(),
      h("nav", { "aria-label": "Screens" }, h("ul", {}, SCREENS.map(([name, words]) => h("li", {}, this.link(name, words, name))))),
      h("section", { class: "projects", "aria-labelledby": "projects" }, h("h2", { id: "projects" }, "Projects"), this.projectList),
      h("div", { class: "side-foot" }, this.serverState(), h("button", { type: "button", class: "quiet", on: { click: signOut } }, "Sign out")));
  }

  topbar() {
    this.crumbs = h("p", { class: "crumbs" });
    this.search = h("input", { type: "search", id: "search", placeholder: "Search titles", "aria-label": "Search titles",
      autocomplete: "off", on: { input: () => setFilter({ search: this.search.value }) } });
    this.form = h("form", { class: "search", role: "search", on: { submit: (event) => {
      event.preventDefault();
      if (!LISTS.includes(this.current)) location.hash = "#/nebulas";
    } } }, icon("search"), this.search);
    this.opener = h("button", { type: "button", class: "square search-open", "aria-label": "Search", "aria-expanded": "false",
      on: { click: () => this.openSearch(!this.form.classList.contains("open")) } }, icon("search"));
    return h("header", { class: "top" },
      h("div", { class: "phone-brand" }, this.brand(), this.serverState()), this.crumbs, this.form, this.opener,
      h("a", { class: "button main new", href: "#/new" }, icon("plus"), h("span", {}, "New nebula")));
  }

  openSearch(open) {
    this.form.classList.toggle("open", open);
    this.opener.setAttribute("aria-expanded", String(open));
    if (open) this.search.focus();
  }

  shortcut(event) {
    const typing = event.target.closest?.("input, select, textarea, dialog");
    if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey || typing || this.root.hidden) return;
    event.preventDefault();
    this.openSearch(true);
    this.search.select();
  }

  messages() {
    this.trouble = h("p", { class: "trouble", role: "status", hidden: true });
    this.said = h("p", { class: "said", role: "status", hidden: true });
    return h("div", { class: "messages" }, this.trouble, this.said);
  }

  tabs() {
    const open = h("button", { type: "button", "aria-haspopup": "dialog", on: { click: () => this.dialog.showModal() } }, icon("more"), h("span", {}, "More"));
    this.links.push(["more", open]);
    return h("nav", { class: "tabs", "aria-label": "Screens" }, TABS.map(([name, words, sign]) => this.link(name, words, sign)), open);
  }

  more(signOut) {
    this.select = projectSelect("");
    const close = () => this.dialog.close();
    this.dialog = h("dialog", { class: "panel", "aria-labelledby": "more" },
      h("div", { class: "dialog-head" }, h("h2", { id: "more" }, "More"),
        h("button", { type: "button", class: "square", "aria-label": "Close", on: { click: close } }, icon("close"))),
      this.link("evidence", "Evidence", "evidence"), this.link("dream", "Dream", "dream"), this.select.node,
      h("button", { type: "button", on: { click: () => { close(); signOut(); } } }, "Sign out"));
    window.addEventListener("hashchange", close);
    return this.dialog;
  }

  chooseProject(id) {
    setFilter({ project: id });
    if (!LISTS.includes(this.current)) location.hash = "#/nebulas";
  }

  // An inbox answer: the projects, and how many matters need the person.
  setInbox({ projects, groups, unavailable }) {
    this.projects = projects;
    this.unavailable = unavailable.map((u) => u.project);
    if (filter.project && !projects.some((p) => p.id === filter.project)) setFilter({ project: "" });
    const n = groups.needs_you.length;
    for (const count of this.counts) {
      swap(count, n, () => n > 0 && [String(n), hiddenText(n === 1 ? " needs you" : " need you")]);
    }
    this.update();
  }

  update() {
    if (this.search.value !== filter.search) this.search.value = filter.search;
    this.select.update(this.projects);
    const all = [{ id: "", label: "All projects" }, ...this.projects];
    if (this.projectList.children.length !== all.length || this.projectList.builtFrom !== JSON.stringify([all, this.unavailable])) {
      this.projectList.builtFrom = JSON.stringify([all, this.unavailable]);
      this.projectList.replaceChildren(...all.map((p) => h("li", {},
        h("button", { type: "button", value: p.id, on: { click: () => this.chooseProject(p.id) } }, h("span", {}, p.label),
          this.unavailable?.includes(p.id) && [icon("alert", "pink"), hiddenText(" (can't be read)")]))));
    }
    for (const button of this.projectList.querySelectorAll("button")) {
      button.setAttribute("aria-pressed", String(button.value === filter.project));
    }
    this.name(this.page, this.project);
  }

  // Mark the screen in the navigation; screens of a nebula belong to Nebulas.
  arrive(route) {
    this.current = route && (route.nebula ? "nebulas" : route.name);
    const inMore = ["evidence", "dream"].includes(this.current);
    for (const [name, node] of this.links) {
      const here = name === this.current && !route.nebula;
      node.classList.toggle("here", name === this.current || (name === "more" && inMore));
      if (here) node.setAttribute("aria-current", "page");
      else node.removeAttribute("aria-current");
    }
    this.say("");
  }

  // The path in the top bar and the browser tab's title.
  name(page, project) {
    this.page = page;
    this.project = project;
    const shown = project ?? filter.project;
    const label = shown ? labelOf(this.projects, shown) : "All projects";
    swap(this.crumbs, [label, page], () => [icon("code"), h("span", {}, label), h("span", { "aria-hidden": "true" }, "/"), h("strong", {}, page)]);
    document.title = `${page} · Quasar Studio`;
  }

  setStatus({ answering, trouble }) {
    for (const node of this.states) {
      swap(node, answering, () => [icon(answering ? "live" : "alert", answering ? "live" : "pink"),
        h("span", {}, answering ? "Server online" : "Not answering")]);
    }
    const since = trouble?.since ? `This is what it said at ${clockTime(trouble.since)}.` : "Nothing could be read yet.";
    swap(this.trouble, trouble, () => trouble && [icon("alert"),
      h("span", {}, h("strong", {}, "Not current."), ` ${trouble.reason.replace(/\.?$/, ".")} ${since} Studio keeps trying.`)]);
    this.main.classList.toggle("outdated", Boolean(trouble));
  }

  // The result of something the person did, until they go elsewhere.
  say(text) {
    swap(this.said, text, () => text && [text]);
  }
}

export function signedOutScreen({ message, retry }) {
  const title = h("h1", { tabindex: "-1" }, "Signed out");
  return h("main", { class: "signed-out" }, screenHead(title), h("div", { class: "panel notice" },
    h("p", { role: "status" }, message),
    h("p", {}, "On the machine Studio runs on, run ", command("quasar.py studio link"), " and open the link it prints in this browser."),
    h("button", { type: "button", on: { click: retry } }, "Try again")));
}
