// The dotted quasar: a tilted disc of small dots, a bright core and a vertical jet. Decoration only.

const SVG = "http://www.w3.org/2000/svg";

function shape(tag, attributes) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  return node;
}

// About `dots` dots in a box of 340 by 160: rings around the core, and loose dots further out. The
// dots of one colour and size are one path of points.
export function quasar(className, dots) {
  const svg = shape("svg", { class: `motif ${className}`, viewBox: "0 0 340 160", "aria-hidden": "true" });
  const paths = {};
  const dot = (kind, r, turn) => {
    const x = r * Math.cos(turn);
    const y = 0.26 * r * Math.sin(turn) - x * 0.14;
    paths[kind] = `${paths[kind] ?? ""}M${(170 + x).toFixed(1)} ${(80 + y).toFixed(1)}h0`;
  };
  const rings = Math.round(Math.sqrt(dots) / 3.2);
  const each = (0.8 * dots * 2) / (rings * (rings + 1));
  for (let ring = 1; ring <= rings; ring++) {
    const kind = ring === 1 ? "core" : ring < rings * 0.75 || ring % 2 ? "inner" : "outer";
    const count = Math.round(each * ring);
    for (let i = 0; i < count; i++) dot(kind, 8 + (112 * ring) / rings, (i / count) * 2 * Math.PI + ring);
  }
  for (let i = 0; i < dots * 0.2; i++) dot("far", 104 + ((i * 137.38) % 54), i * 2.4);
  for (const [kind, d] of Object.entries(paths)) svg.append(shape("path", { class: `dots ${kind}`, d }));
  svg.append(shape("path", { class: "jet", d: "M170 8V152" }));
  svg.append(shape("path", { class: "star", d: "M170 52L173.5 76.5L192 80L173.5 83.5L170 108L166.5 83.5L148 80L166.5 76.5Z" }));
  return svg;
}
