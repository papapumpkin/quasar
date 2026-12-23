// Starts Studio's page: signs in, keeps the answers coming, and shows the screen of each address.

import { Refused, send } from "/api.js";
import { keepTimes } from "/components.js";
import { onFilter, setFilter } from "/filter.js";
import { inboxScreen } from "/inbox.js";
import { nebulasScreen } from "/nebulas.js";
import { placeholderScreen } from "/placeholder.js";
import { Poller } from "/poller.js";
import { Router } from "/router.js";
import { Shell, signedOutScreen } from "/shell.js";
import { Visit } from "/visit.js";

const LOGIN = "#login=";

// The screen of each route name; the others have a placeholder. A screen is made by
// (route, studio) and is {page, project, heading, node, sources, update, leave}: the name of the
// page and its project, the element that gets the focus, what to show, [address, {show(answer),
// refuse(error)}] for each address of the server to keep asking, and what to do when the filter
// changes and when the person goes elsewhere. The last two are optional.
const SCREENS = { inbox: inboxScreen, nebulas: nebulasScreen };

// What screens may use besides their arguments.
const studio = {
  visit: new Visit(),
  name: (page) => shell.name(page, screen.project),
  // Send something the person did, then show what came of it.
  async act(path, body) {
    let failure = "";
    try {
      await send(path, body);
    } catch (error) {
      if (error.status === 401) return signedOut();
      failure = `That didn't work: ${error.message}`;
    }
    shell.say(failure);
    return poller.refresh();
  },
};
const shell = new Shell({ signOut });
const poller = new Poller({ onStatus: (status) => shell.setStatus(status), onSignedOut: () => signedOut() });
const router = new Router(show);
let screen = null;
let watching = [];
let refusedLink = "";   // why the last sign-in link didn't work

function show(route, { first }) {
  leave();
  screen = (SCREENS[route?.name] ?? placeholderScreen)(route, studio);
  shell.arrive(route);
  shell.name(screen.page, screen.project);
  shell.main.replaceChildren(screen.node);
  // The page scrolls to where it was once every source has had its say.
  const awaited = new Set(screen.sources.map(([path]) => path));
  const heard = (path) => {
    awaited.delete(path);
    if (!awaited.size) router.settle();
  };
  watching = screen.sources.map(([path, viewer]) => poller.watch(path, {
    show(answer) { viewer.show(answer); heard(path); },
    refuse(error) { viewer.refuse?.(error); heard(path); },
  }));
  if (!watching.length) router.settle();
  if (!first) screen.heading.focus({ preventScroll: true });
  poller.now();
}

function leave() {
  for (const stop of watching) stop();
  watching = [];
  screen?.leave?.();
}

function open() {
  leave();
  poller.stop();
  document.body.replaceChildren(shell.root);
  shell.root.hidden = false;
  poller.start();
  poller.watch("/api/inbox", { show: (answer) => shell.setInbox(answer) });
  router.arrive();
}

function signedOut(message = "This browser isn't signed in to Studio.") {
  leave();
  screen = null;
  poller.stop();
  shell.root.hidden = true;
  shell.main.replaceChildren();
  const page = signedOutScreen({ message: refusedLink || message, retry: open });
  refusedLink = "";
  document.title = "Signed out · Quasar Studio";
  document.body.replaceChildren(page);
  page.querySelector("h1").focus();
}

async function signOut() {
  try {
    await send("/api/logout");
  } catch (error) {
    if (error.status !== 401) {
      shell.say(`You are still signed in: ${error.message}`);
      return;
    }
  }
  setFilter({ project: "", search: "" });
  signedOut("You are signed out.");
}

// A sign-in link is dealt with before any screen, and its code leaves the address at once.
async function arrive() {
  if (location.hash.startsWith(LOGIN)) {
    const code = location.hash.slice(LOGIN.length);
    history.replaceState(null, "", `${location.pathname}#/inbox`);
    refusedLink = "";
    try {
      await send("/api/login", { code });
    } catch (error) {
      refusedLink = error instanceof Refused ? error.message : `${error.message} Open the link again.`;
    }
    open();
  } else if (screen) {
    router.arrive();
  }
}

onFilter(() => screen?.update?.());
window.addEventListener("hashchange", arrive);
keepTimes();
if (location.hash.startsWith(LOGIN)) arrive();
else open();
