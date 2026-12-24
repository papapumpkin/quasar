// The launch being prepared: its request ID and what was chosen. The browser keeps it until Studio
// has answered, so the same request is sent again after a reload and never makes a second session.

const STORE = "quasar-studio-launch";

function stored() {
  try {
    const launch = JSON.parse(localStorage.getItem(STORE));
    return typeof launch.id === "string" && /^[A-Za-z0-9-]{1,64}$/.test(launch.id) ? launch : null;
  } catch {
    return null;
  }
}

// {id, sent, project, agent, label}: `sent` is whether it may have reached Studio.
export function currentLaunch() {
  return stored() ?? save({ id: crypto.randomUUID(), sent: false, project: "", agent: "", label: "" });
}

// Another tab may have had its answer meanwhile: the change then begins a launch of its own.
export const changeLaunch = (change) => save({ ...currentLaunch(), ...change });

function save(launch) {
  localStorage.setItem(STORE, JSON.stringify(launch));
  return launch;
}

// Studio answered this launch, so the next one is another.
export function launchAnswered(id) {
  if (stored()?.id === id) forgetLaunch();
}

export const forgetLaunch = () => localStorage.removeItem(STORE);
