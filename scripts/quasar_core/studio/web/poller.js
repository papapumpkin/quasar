// Keeps what is shown current: asks the server again and again while the page is visible.

import { read, Refused, Unreachable } from "/api.js";

const EVERY = 2000;     // ms between two rounds
const SLOWEST = 15000;  // ms between two rounds after many errors
const KEPT = 8;         // sources remembered after nobody shows them any more

// One address of the server and the last answer from it. `viewers` are {show(answer),
// refuse(error), slow}; a source without any isn't asked. A `slow` one may take seconds to answer,
// so nothing else waits for it.
class Source {
  constructor(path) {
    this.path = path;
    this.viewers = new Set();
    this.answer = null;
    this.tag = null;
    this.at = null;       // when the answer came
    this.settled = 0;     // the newest question already dealt with
    this.error = null;    // why the answer isn't current
    this.pending = 0;     // the question still waited for
  }

  get slow() {
    return [...this.viewers].every((viewer) => viewer.slow);
  }
}

export class Poller {
  // onStatus({answering, trouble: {reason, since} | null}) after every answer or failure;
  // onSignedOut() once the server no longer knows this browser.
  constructor({ onStatus, onSignedOut }) {
    this.onStatus = onStatus;
    this.onSignedOut = onSignedOut;
    this.sources = new Map();
    this.asked = 0;
    this.round = 0;
    this.failures = 0;
    this.running = false;
    this.answering = true;
    document.addEventListener("visibilitychange", () => this.now());
    window.addEventListener("online", () => this.now());
  }

  start() {
    this.running = true;
    this.failures = 0;
    this.now();
  }

  // Stop asking and forget every answer.
  stop() {
    this.running = false;
    clearTimeout(this.timer);
    this.sources.clear();
  }

  // Show a source's answers until the returned function is called. The last known answer is
  // shown at once.
  watch(path, viewer) {
    const source = this.sources.get(path) ?? new Source(path);
    this.sources.delete(path);
    this.sources.set(path, source);   // the last in the map is the last used
    source.viewers.add(viewer);
    const unused = [...this.sources.values()].filter((s) => !s.viewers.size);
    for (const old of unused.slice(0, -KEPT)) this.sources.delete(old.path);
    if (source.answer) viewer.show(source.answer);
    return () => source.viewers.delete(viewer);
  }

  // Ask again after a change made here: answers to earlier questions no longer count.
  refresh() {
    for (const source of this.sources.values()) {
      source.settled = this.asked;
      source.pending = 0;
    }
    return this.now();
  }

  // A round of questions now, and the next one when it is due.
  async now() {
    clearTimeout(this.timer);
    if (!this.running || document.hidden) return;
    const round = ++this.round;
    const shown = [...this.sources.values()].filter((s) => s.viewers.size);
    const prompt = shown.filter((s) => !s.slow);
    for (const source of shown) if (source.slow && !source.pending) this.ask(source);
    await Promise.all(prompt.map((source) => this.ask(source)));
    if (round !== this.round || !this.running) return;
    this.failures = prompt.some((s) => s.error) ? this.failures + 1 : 0;
    this.timer = setTimeout(() => this.now(), Math.min(EVERY * 2 ** this.failures, SLOWEST));
  }

  async ask(source) {
    const order = ++this.asked;
    source.pending = order;
    let got = null, error = null;
    try {
      got = await read(source.path, source.tag);
    } catch (e) {
      error = e;
    }
    if (source.pending === order) source.pending = 0;
    if (this.sources.get(source.path) !== source || order <= source.settled) return;
    source.settled = order;
    if (error?.status === 401) {
      this.onSignedOut();
      return;
    }
    this.answering = !(error instanceof Unreachable);
    if (error instanceof Refused && error.status < 500) {   // an answer: there is no such thing
      source.error = null;
      source.answer = source.tag = null;
      for (const viewer of source.viewers) viewer.refuse?.(error);
    } else if (error) {
      source.error = error;
    } else {
      source.error = null;
      source.at = Date.now();
      if (got.data && !this.older(got.data, source.answer)) {
        source.answer = got.data;
        source.tag = got.tag;
        for (const viewer of source.viewers) viewer.show(got.data);
      }
    }
    this.report();
  }

  // Whether the same server process numbered `answer` before the one shown.
  older(answer, shown) {
    return Boolean(shown?.boot) && answer.boot === shown.boot && answer.seq < shown.seq;
  }

  report() {
    const failing = [...this.sources.values()].filter((s) => s.viewers.size && s.error);
    const since = failing.map((s) => s.at).filter(Boolean);
    this.onStatus({
      answering: this.answering,
      trouble: failing.length ? { reason: failing[0].error.message, since: since.length ? Math.min(...since) : null } : null,
    });
  }
}
