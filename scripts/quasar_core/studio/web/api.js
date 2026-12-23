// Requests to Studio's server.

const PATIENCE = 20000;   // ms; a server that hangs longer counts as not answering

// The server answered with a refusal or failure.
export class Refused extends Error {
  constructor(status, code, message) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

// No answer from Studio came at all.
export class Unreachable extends Error {
  constructor() {
    super("Studio isn't answering.");
  }
}

async function ask(path, options) {
  let response, data;
  try {
    response = await fetch(path, { ...options, signal: AbortSignal.timeout(PATIENCE) });
    data = response.status === 304 ? null : await response.json();
  } catch {
    throw new Unreachable();
  }
  if (!response.ok && response.status !== 304) throw new Refused(response.status, data.code, data.error);
  return { data, tag: response.headers.get("ETag") };
}

// {data, tag}; data is null when what `tag` names hasn't changed.
export function read(path, tag) {
  return ask(path, { headers: tag ? { "If-None-Match": tag } : {} });
}

// `lasting` lets the request outlive the page.
export async function send(path, body = {}, { lasting = false } = {}) {
  const { data } = await ask(path, {
    method: "POST", keepalive: lasting, body: JSON.stringify(body),
    headers: { "Content-Type": "application/json", "X-Quasar-Studio": "1" },
  });
  return data;
}
