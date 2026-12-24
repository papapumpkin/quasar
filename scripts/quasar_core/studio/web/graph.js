// A picture of which phase waits for which. The list beside it says the same, so this is hidden
// from screen readers and holds nothing to press.

import { h, icon } from "/components.js";
import { arranged, listed, standing } from "/phases.js";

const SVG = "http://www.w3.org/2000/svg";
const NODE = 46;            // px, the height of a named phase
const DOT = 26;             // px, a phase without its name
const WIDEST = 190;
const NARROW = 480;         // px; below this, layers go from top to bottom
const MOST_ROWS = 6;        // layers on top of one another

// Where everything goes in `width` px: {boxes: Map of id to {x, y, w, h}, height, dots, down}; null
// when there is no room.
function plan(layers, width) {
  const most = Math.max(...layers.map((layer) => layer.length));
  const boxes = new Map();
  // Put the layers `along` one direction and the phases of each, centred, across it.
  const put = (size, step, across, room, down) => layers.forEach((layer, l) => layer.forEach((phase, i) => {
    const middle = room / 2 + (i - (layer.length - 1) / 2) * across;
    boxes.set(phase.id, down ? { x: middle - size.w / 2, y: l * step, ...size } : { x: l * step, y: middle - size.h / 2, ...size });
  }));
  if (width < NARROW && layers.length <= MOST_ROWS) {
    const w = Math.min(WIDEST, (width - 12 * (most - 1)) / most);
    if (w >= 110) {
      put({ w, h: NODE }, NODE + 40, w + 12, width, true);
      return { boxes, height: layers.length * (NODE + 40) - 40, dots: false, down: true };
    }
  }
  const w = Math.min(WIDEST, (width - 44 * (layers.length - 1)) / layers.length);
  if (width >= NARROW && w >= 130) {
    put({ w, h: NODE }, w + 44, NODE + 22, most * (NODE + 22) - 22, false);
    return { boxes, height: most * (NODE + 22) - 22, dots: false, down: false };
  }
  const step = Math.min(110, (width - DOT) / Math.max(1, layers.length - 1));
  if (step < DOT + 6) return null;
  put({ w: DOT, h: DOT }, step, DOT + 14, most * (DOT + 14) - 14, false);
  return { boxes, height: most * (DOT + 14) - 14, dots: true, down: false };
}

function edge(from, to, down, passed) {
  const [x1, y1, x2, y2] = down ? [from.x + from.w / 2, from.y + from.h, to.x + to.w / 2, to.y]
    : [from.x + from.w, from.y + from.h / 2, to.x, to.y + to.h / 2];
  const [mx, my] = [(x1 + x2) / 2, (y1 + y2) / 2];
  const path = document.createElementNS(SVG, "path");
  path.setAttribute("d", down ? `M${x1} ${y1}C${x1} ${my} ${x2} ${my} ${x2} ${y2}` : `M${x1} ${y1}C${mx} ${y1} ${mx} ${y2} ${x2} ${y2}`);
  path.setAttribute("class", passed ? "passed" : "");
  return path;
}

export function phaseGraph() {
  const node = h("div", { class: "graph", "aria-hidden": "true", hidden: true });
  let phases = [], run = {}, drawn = "";

  function draw() {
    const width = Math.floor(node.getBoundingClientRect().width);
    const signature = JSON.stringify([width, phases, phases.map((p) => run[p.id] && standing(run[p.id]))]);
    if (!width || drawn === signature) return;
    drawn = signature;
    const all = arranged(phases);
    const layers = [];
    for (const phase of all ?? []) (layers[phase.layer] ??= []).push(phase);
    const room = layers.length ? plan(layers, width) : null;
    node.replaceChildren();
    if (!room) return;
    const lines = document.createElementNS(SVG, "svg");
    lines.setAttribute("width", width);
    lines.setAttribute("height", room.height);
    const picture = h("div", { class: "graph-room" }, lines);
    picture.style.height = `${room.height}px`;
    for (const phase of all) {
      // One that another dependency waits for already needs no line of its own.
      const direct = phase.deps.filter((d) => !phase.deps.some((other) => all.find((p) => p.id === other).all.has(d)));
      lines.append(...direct.map((d) => edge(room.boxes.get(d), room.boxes.get(phase.id), room.down, run[d]?.status === "passed")));
      const [, sign, tone] = standing(run[phase.id] ?? { status: "pending" });
      const box = h("span", { class: `graph-node ${room.dots ? "dot" : ""}` }, icon(sign, tone), !room.dots && h("span", {}, phase.title));
      const place = room.boxes.get(phase.id);
      Object.assign(box.style, { left: `${place.x}px`, top: `${place.y}px`, width: `${place.w}px`, height: `${place.h}px` });
      picture.append(box);
    }
    node.append(picture);
    const now = phases.filter((p) => !["passed", "pending"].includes(run[p.id]?.status));
    if (room.dots && now.length) {
      node.append(h("p", { class: "meta" }, `Phase ${listed(now.map((p) => p.n))} of ${phases.length} · ${listed(now.map((p) => p.title))}`));
    }
  }

  new ResizeObserver(draw).observe(node);
  return { node, show(nextPhases, nextRun) {
    [phases, run] = [nextPhases, nextRun];
    node.hidden = phases.length < 2;
    draw();
  } };
}
