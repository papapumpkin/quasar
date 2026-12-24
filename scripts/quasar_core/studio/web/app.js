// Starts Studio's page: signs in, keeps the answers coming, and shows the screen of each address.

import { read, Refused, send } from "/api.js";
import { changesScreen } from "/changes.js";
import { commentsScreen } from "/comments.js";
import { keepTimes } from "/components.js";
import { dreamScreen } from "/dream.js";
import { onFilter, setFilter } from "/filter.js";
import { evidenceScreen } from "/evidence.js";
import { inboxScreen } from "/inbox.js";
import { forgetLaunch } from "/launch.js";
import { nebulasScreen } from "/nebulas.js";
import { newScreen } from "/new.js";
import { currentAddress, forgetPlaces } from "/places.js";
import { placeholderScreen } from "/placeholder.js";
import { planScreen } from "/plan.js";
import { Poller } from "/poller.js";
import { Router } from "/router.js";
import { resultsScreen } from "/results.js";
import { runScreen } from "/run.js";
import { sessionsScreen } from "/sessions.js";
import { Shell, signedOutScreen } from "/shell.js";
import { Visit } from "/visit.js";

const LOGIN = "#login=";

// The screen of each route name; `show` deals with the others. A screen is made by
// (route, studio) and is {page, project, heading, node, sources, update, leave, loaded}: the name of the
// page and its project, the element that gets the focus, what to show, [address, {show(answer),
// refuse(error), slow}] for each address of the server to keep asking, and what to do when the
// filter changes and when the person goes elsewhere. The last three are optional: `loaded` is a
// promise that a screen without sources settles once it has its content. An answer that
// depends on Rex is `slow` where the screen has something else to show. `route.said` is what
// `studio.go` had to say with the address.
const SCREENS = { inbox: inboxScreen, nebulas: nebulasScreen, new: newScreen, sessions: sessionsScreen, plan: planScreen,
  changes: changesScreen, comments: commentsScreen, run: runScreen, dream: dreamScreen };

// What screens may use besides their arguments.
const studio = {
  visit: new Visit(),
  // Go to another address, whose screen says `words` on this visit only.
  go(address, words) {
    carried = { address, words };
    location.hash = address;
  },
  name: (page) => shell.name(page, screen.project),
  say: (text) => shell.say(text),
  // An answer of the server asked for once. Throws what went wrong.
  async read(path) {
    const { data } = await signedIn(read(path));
    return data;
  },
  // Send something the person did and give the answer. Throws what went wrong.
  async send(path, body, options) {
    try {
      return await signedIn(send(path, body, options));
    } finally {
      poller.refresh();
    }
  },
  // The same for a screen that has nothing to add: whether it worked.
  async act(path, body) {
    try {
      await studio.send(path, body);
      shell.say("");
      return true;
    } catch (error) {
      if (error.status !== 401) shell.say(`That didn't work: ${error.message}`);
      return false;
    }
  },
};
async function signedIn(answer) {
  try {
    return await answer;
  } catch (error) {
    if (error.status === 401) signedOut();
    throw error;
  }
}

const shell = new Shell({ signOut });
const poller = new Poller({ onStatus: (status) => shell.setStatus(status), onSignedOut: () => signedOut() });
const router = new Router(show);
let screen = null;
let watching = [];
let carried = null;    // what `studio.go` had to say
let refusedLink = "";   // why the last sign-in link didn't work

function show(route, { first }) {
  leave();
  const said = carried?.address === currentAddress() ? carried.words : "";
  carried = null;
  const make = route?.name === "evidence" ? (route.nebula ? evidenceScreen : resultsScreen) : SCREENS[route?.name] ?? placeholderScreen;
  screen = make(route && { ...route, said }, studio);
  shell.arrive(route);
  shell.name(screen.page, screen.project);
  shell.main.replaceChildren(screen.node);
  // The page scrolls to where it was once every source has had its say.
  const awaited = new Map(screen.sources);
  const heard = (path) => {
    awaited.delete(path);
    if ([...awaited.values()].every((viewer) => viewer.slow)) router.settle(!awaited.size);
  };
  watching = screen.sources.map(([path, viewer]) => poller.watch(path, {
    slow: viewer.slow,
    show(answer) { viewer.show(answer); heard(path); },
    refuse(error) { viewer.refuse?.(error); heard(path); },
  }));
  if (!watching.length) {
    const arrived = screen;
    Promise.resolve(screen.loaded).then(() => { if (screen === arrived) router.settle(true); });
  }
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
  forgetPlaces();
  forgetLaunch();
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
