// Requests to Studio's server.

const PATIENCE = 20000;   // ms; a server that hangs longer counts as not answering

// The server answered with a refusal or failure. `detail` is its finer code, when it has one.
export class Refused extends Error {
  constructor(status, { code, error, detail_code: detail }) {
    super(error);
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

// No answer from Studio came at all.
export class Unreachable extends Error {
  constructor() {
    super("Studio isn't answering.");
  }
}

async function ask(path, options, patience = PATIENCE) {
  let response, data;
  try {
    response = await fetch(path, { ...options, signal: AbortSignal.timeout(patience) });
    data = response.status === 304 ? null : await response.json();
  } catch {
    throw new Unreachable();
  }
  if (!response.ok && response.status !== 304) throw new Refused(response.status, data);
  return { data, tag: response.headers.get("ETag") };
}

// {data, tag}; data is null when what `tag` names hasn't changed.
export function read(path, tag) {
  return ask(path, { headers: tag ? { "If-None-Match": tag } : {} });
}

// `lasting` lets the request outlive the page; `patience` is how many ms to wait for the answer.
export async function send(path, body = {}, { lasting = false, patience } = {}) {
  const { data } = await ask(path, {
    method: "POST", keepalive: lasting, body: JSON.stringify(body),
    headers: { "Content-Type": "application/json", "X-Quasar-Studio": "1" },
  }, patience);
  return data;
}
