// The launch being prepared: its request ID and what was chosen. The browser keeps it until Studio
// has answered, so the same request is sent again after a reload and never makes a second session.

const STORE = "quasar-studio-launch";

function stored() {
  try {
    const launch = JSON.parse(localStorage.getItem(STORE));
    return /^[A-Za-z0-9-]{1,64}$/.test(launch.id) ? launch : null;
  } catch {
    return null;
  }
}

// {id, sent, project, agent, label}: `sent` is whether it may have reached Studio.
export function currentLaunch() {
  return stored() ?? changeLaunch({ id: crypto.randomUUID(), sent: false, project: "", agent: "", label: "" });
}

export function changeLaunch(change) {
  const launch = { ...stored(), ...change };
  localStorage.setItem(STORE, JSON.stringify(launch));
  return launch;
}

// Studio answered this launch, so the next one is another.
export function launchAnswered(id) {
  if (stored()?.id === id) forgetLaunch();
}

export const forgetLaunch = () => localStorage.removeItem(STORE);
