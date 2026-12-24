// The dotted quasar: a tilted disc of small dots, a bright core and a vertical jet. Decoration only.

const SVG = "http://www.w3.org/2000/svg";

function shape(tag, attributes) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  return node;
}

// A box of 340 by 160 with a disc seen from the side, as `flat` as that makes it. `draw(dot)` puts its
// dots at a distance and an angle from the core. Those of one colour and size are one path of points.
function disc(className, flat, draw) {
  const svg = shape("svg", { class: `motif ${className}`, viewBox: "0 0 340 160", "aria-hidden": "true" });
  const paths = {};
  draw((kind, r, turn) => {
    const x = r * Math.cos(turn);
    const y = flat * r * Math.sin(turn) - x * 0.14;
    paths[kind] = `${paths[kind] ?? ""}M${(170 + x).toFixed(1)} ${(80 + y).toFixed(1)}h0`;
  });
  for (const [kind, d] of Object.entries(paths)) svg.append(shape("path", { class: `dots ${kind}`, d }));
  return svg;
}

// Dream's spiral: arms that wind out of the core and thin out.
export function galaxy(dots = 1100, arms = 3) {
  return disc("large galaxy", 0.42, (dot) => {
    for (let i = 0; i < dots; i++) {
      const out = (i / dots) ** 0.8;
      const astray = Math.sin(i * 12.9898) * (0.5 - 0.2 * out);
      const kind = out < 0.06 ? "core" : i % 11 === 0 ? "far" : i % 4 ? "inner" : "outer";
      dot(kind, 4 + 146 * out, ((i % arms) / arms) * 2 * Math.PI + 5.2 * out + astray);
    }
  });
}

// About `dots` dots: rings around the core, and loose dots further out.
export function quasar(className, dots) {
  const rings = Math.round(Math.sqrt(dots) / 3.2);
  const each = (0.8 * dots * 2) / (rings * (rings + 1));
  const svg = disc(className, 0.26, (dot) => {
    for (let ring = 1; ring <= rings; ring++) {
      const kind = ring === 1 ? "core" : ring < rings * 0.75 || ring % 2 ? "inner" : "outer";
      const count = Math.round(each * ring);
      for (let i = 0; i < count; i++) dot(kind, 8 + (112 * ring) / rings, (i / count) * 2 * Math.PI + ring);
    }
    for (let i = 0; i < dots * 0.2; i++) dot("far", 104 + ((i * 137.38) % 54), i * 2.4);
  });
  svg.append(shape("path", { class: "jet", d: "M170 8V152" }));
  svg.append(shape("path", { class: "star", d: "M170 52L173.5 76.5L192 80L173.5 83.5L170 108L166.5 83.5L148 80L166.5 76.5Z" }));
  return svg;
}
