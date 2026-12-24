// What the screens of Dream share.

import { button, clockTime, h, sentence } from "/components.js";
import { plural } from "/frame.js";
import { galaxy } from "/motif.js";

const COMPARE = " | compare: ";   // how the lessons file divides an idea

export const dreamHead = (title, ...beside) => h("header", { class: "screen-head dream-head" }, title, galaxy(), ...beside);

// An idea's {title, compare}; the title of any other finding is whole.
export function parts({ source, title }) {
  const [hypothesis, ...rest] = source === "idea" ? title.split(COMPARE) : [title];
  return { title: hypothesis, compare: rest.join(COMPARE) };
}

// How often a finding was seen, counting only the reviews that it names.
export function seen({ round_count: rounds, occurrences: phases, seen_in: nebulas }) {
  if (rounds) return `Seen in ${plural(rounds, "review")} of ${plural(phases, "phase")}`;
  if (phases) return `Seen in ${plural(phases, "phase")}`;
  return `Noted in ${plural(nebulas.length, "nebula")}, without naming a review`;
}

// Shows what `load()` gives, at once and whenever the person refreshes. After a failure what was
// shown stays. `loaded` settles after the first time.
export function loader(load, show) {
  const said = h("p", { class: "result", role: "status" }, "Reading the records.");
  const at = h("span", { class: "meta" });
  let order = 0;
  async function again() {
    const mine = ++order;
    said.textContent = "Reading the records.";
    try {
      const answer = await load();
      if (mine !== order) return;
      show(answer);
      at.textContent = `Read at ${clockTime(Date.now())}`;
      said.textContent = "";
    } catch (error) {
      if (mine === order && error.status !== 401) said.textContent = sentence(error.message);
    }
  }
  return { node: h("div", { class: "actions refresh" }, button("Refresh", again), at, said), loaded: again() };
}
