// Signs in with the code of a sign-in link, then lists the projects and nebulas.

const LOGIN = "#login=";
const at = (id) => document.getElementById(id);

class Refused extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function call(path, body) {
  const options = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Quasar-Studio": "1" },
    body: JSON.stringify(body),
  };
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Refused(response.status, data.error);
  return data;
}

function say(text) {
  at("message").textContent = text;
  at("message").hidden = !text;
}

function item(title, detail) {
  const li = document.createElement("li");
  const strong = document.createElement("strong");
  strong.textContent = title;
  const span = document.createElement("span");
  span.textContent = detail;
  li.append(strong, span);
  return li;
}

function fill(id, items, empty) {
  at(id).replaceChildren(...(items.length ? items : [item(empty, "")]));
}

async function show() {
  const { projects } = await call("/api/projects");
  const { nebulas, unavailable } = await call("/api/nebulas");
  const labels = new Map(projects.map((p) => [p.id, p.label]));
  const reasons = new Map(unavailable.map((u) => [u.project, u.reason]));
  fill("projects", projects.map((p) => item(p.label, reasons.has(p.id) ? `Unavailable: ${reasons.get(p.id)}` : "")),
    "No projects yet. Run quasar.py studio add in a repository.");
  fill("nebulas", nebulas.map((n) => item(n.title, `${labels.get(n.project) ?? n.project}, ${n.stage}`)),
    "No nebulas yet.");
  say("");
  at("content").hidden = false;
  at("sign-out").hidden = false;
}

function fail(error) {
  if (error.status === 401) {
    at("content").hidden = true;
    at("sign-out").hidden = true;
  }
  say(error instanceof Refused ? error.message : "Studio isn't answering.");
}

async function open() {
  try {
    if (location.hash.startsWith(LOGIN)) {
      const code = location.hash.slice(LOGIN.length);
      history.replaceState(null, "", location.pathname);
      await call("/api/login", { code });
    }
    await show();
  } catch (error) {
    fail(error);
  }
}

at("sign-out").addEventListener("click", async () => {
  try {
    await call("/api/logout", {});
    await show();
  } catch (error) {
    fail(error);
  }
});
window.addEventListener("hashchange", open);
open();
