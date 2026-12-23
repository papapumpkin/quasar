// Tells the server when the person last looked at the inbox, so "Since you left" can hold what
// finished afterwards. The visit is recorded when the page is hidden or closed, not before, so the
// group stays while it is being read.

import { send } from "/api.js";

const LONG_ENOUGH = 5000;   // ms the inbox must have been shown

export class Visit {
  constructor() {
    this.began = null;   // when the inbox came into view
    this.latest = null;  // the server's time of the inbox last shown
    this.due = null;     // that of a visit not recorded yet
    document.addEventListener("visibilitychange", () => document.hidden && this.record());
    window.addEventListener("pagehide", () => this.record());
  }

  // The inbox as it was `at` a time is on the page.
  shown(at) {
    if (document.hidden) return;
    this.began ??= performance.now();
    this.latest = at;
  }

  // The inbox is no longer on the page.
  left() {
    if (this.began !== null && performance.now() - this.began >= LONG_ENOUGH) this.due = this.latest;
    this.began = null;
  }

  async record() {
    this.left();
    const at = this.due;
    if (!at) return;
    this.due = null;
    try {
      await send("/api/inbox/visited", { at }, { lasting: true });
    } catch {
      this.due ??= at;   // the next time the page is hidden
    }
  }
}
