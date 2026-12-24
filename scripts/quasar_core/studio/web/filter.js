// What the lists are narrowed to: one project, and words in the title. Kept for as long as the
// browser tab lives.

const STORE = "quasar-studio-filter";
const listeners = new Set();

function stored() {
  try {
    const { project, search } = JSON.parse(sessionStorage.getItem(STORE));
    return { project: String(project), search: String(search) };
  } catch {
    return { project: "", search: "" };
  }
}

export const filter = stored();

export function setFilter(change) {
  Object.assign(filter, change);
  sessionStorage.setItem(STORE, JSON.stringify(filter));
  for (const listener of listeners) listener();
}

export function onFilter(listener) {
  listeners.add(listener);
}

export function filtered(rows) {
  const words = filter.search.trim().toLowerCase();
  return rows.filter((row) => (!filter.project || row.project === filter.project)
    && row.title.toLowerCase().includes(words));
}
