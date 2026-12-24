// What a run's phases have in common wherever they are shown: how each stands, and which come first.

const ACTIONS = {
  "review-cap": ["Stopped after too many failed reviews", "alert", "pink"], "check-state": ["Its records disagree", "alert", "pink"],
  check: ["Waiting for its checks", "live", "live"], review: ["Waiting for a review", "live", "live"],
  land: ["Approved, about to land", "live", "live"], fix: ["Review failed", "alert", "need"],
  "repeat-fail": ["Failed the same review twice", "alert", "need"], rebase: ["Waiting for a rebase", "live", "live"],
  start: ["Ready to start", "circle", "action"], blocked: ["Waiting", "circle", "muted"],
};
const STATUSES = {
  passed: ["Passed", "check", "done"], "spec-defect": ["Needs a decision", "alert", "need"],
  running: ["Running", "live", "live"], pending: ["Not started", "circle", "muted"],
};

export const HALTED = ["review-cap", "check-state"];   // the actions of a phase that waits for a person to look into it

// [words, icon, tone] for a phase of a snapshot's `run`.
export const standing = ({ status, action }) => ACTIONS[action] ?? STATUSES[status];

export const shortSha = (sha) => (sha ? sha.slice(0, 10) : "an unknown commit");

// The phases, each with `all`, the ids of everything it comes after, and its `layer`: how many
// phases have to pass one after the other before it. Null when they wait for each other in a circle.
export function arranged(phases) {
  const byId = new Map(phases.map((p) => [p.id, { ...p, deps: p.deps.filter((d) => phases.some((other) => other.id === d)) }]));
  const visiting = new Set();
  const visit = (phase) => {
    if (phase.all) return true;
    if (visiting.has(phase.id)) return false;
    visiting.add(phase.id);
    const before = phase.deps.map((d) => byId.get(d));
    if (!before.every(visit)) return false;
    phase.all = new Set(before.flatMap((p) => [p.id, ...p.all]));
    phase.layer = Math.max(-1, ...before.map((p) => p.layer)) + 1;
    return true;
  };
  const found = [...byId.values()];
  return found.every(visit) ? found : null;
}

// The phases that may run at the same time as `phase`: neither comes after the other.
export const alongside = (phase, all) => all.filter((p) => p.id !== phase.id && p.layer === phase.layer
  && !p.all.has(phase.id) && !phase.all.has(p.id));

// "A", "A and B" or "A, B and C".
export const listed = (names) => (names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`);
