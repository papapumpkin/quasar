"""Whether a person can use a screen of Studio at a window's size: measured in the page itself, for
the acceptance run and its test."""

from __future__ import annotations

import test_quasar

CONTROLS = "a[href], button, input, select, summary, textarea, [tabindex='0']"
# A control is scrolled to and focused first, as a person who uses it would do.
PLACES = f"""(() => {{
  const found = [];
  if (document.documentElement.scrollWidth > innerWidth) found.push('the page scrolls sideways');
  const controls = [...document.querySelectorAll("{CONTROLS}")].filter((n) => n.checkVisibility());
  for (const n of controls) {{
    n.focus({{ preventScroll: true }});
    n.scrollIntoView({{ block: 'center', inline: 'nearest' }});
    const box = n.getBoundingClientRect();
    const name = `${{n.localName}} "${{(n.getAttribute('aria-label') ?? n.innerText).trim().slice(0, 40)}}"`;
    if (box.left < -0.5 || box.right > innerWidth + 0.5) found.push(`${{name}} is outside the window`);
    const top = document.elementFromPoint((box.left + box.right) / 2, (box.top + box.bottom) / 2);
    if (!n.contains(top)) found.push(`${{name}} has ${{top?.outerHTML.slice(0, 60)}} at its centre`);
  }}
  return {{ found, controls: controls.length }};
}})()"""
BEGIN = """(() => {
  document.body.tabIndex = -1;   // the next Tab starts from here, before every control
  document.body.focus();
  document.body.removeAttribute('tabindex');
  window.scrollTo(0, 0);
  window.walked = [];
})()"""
STEP = """(() => {
  const n = document.activeElement;
  if (n === document.body || window.walked.includes(n)) return false;
  return Boolean(window.walked.push(n));
})()"""
# Controls share a column when they are in one part of the page, which scrolls as one, and one is
# over the other.
ORDER = f"""(() => {{
  const found = [], walked = window.walked;
  const name = (n) => `${{n.localName}} "${{(n.getAttribute('aria-label') ?? n.innerText).trim().slice(0, 40)}}"`;
  for (const n of document.querySelectorAll("{CONTROLS}")) {{
    if (n.checkVisibility() && !n.disabled && n.tabIndex >= 0 && !walked.includes(n)) found.push(`Tab never reaches ${{name(n)}}`);
  }}
  const places = walked.map((n) => ({{ n, part: n.closest('.side, .top, main, .tabs'), box: n.getBoundingClientRect() }}));
  places.forEach((b, i) => {{
    if (i && !(places[i - 1].n.compareDocumentPosition(b.n) & Node.DOCUMENT_POSITION_FOLLOWING)) {{
      found.push(`Tab reaches ${{name(b.n)}} after ${{name(places[i - 1].n)}}, which the document has the other way round`);
    }}
    const above = places.slice(0, i).find((a) => a.part === b.part && b.box.top < a.box.top - 1
      && Math.min(a.box.right, b.box.right) - Math.max(a.box.left, b.box.left) > 1);
    if (above) found.push(`Tab goes up from ${{name(above.n)}} to ${{name(b.n)}}`);
  }});
  return found;
}})()"""


def still(page: test_quasar.LivePage) -> None:
    """Ask the page for reduced motion."""
    page.send("Emulation.setEmulatedMedia", {"features": [
        {"name": "prefers-color-scheme", "value": "dark"}, {"name": "prefers-reduced-motion", "value": "reduce"}]})


def problems(page: test_quasar.LivePage) -> tuple[list[str], int]:
    """What is wrong with the screen the page shows, and how many controls it has: sideways
    scrolling, a control that is cut off or covered, the way Tab goes, and what still moves on a
    page that was asked to be `still`."""
    places = page.eval(PLACES)
    page.eval(BEGIN)
    key = {"key": "Tab", "code": "Tab", "windowsVirtualKeyCode": 9}
    for _ in range(2 * places["controls"]):   # more than it takes, for a control that appears meanwhile
        for kind in ("keyDown", "keyUp"):
            page.send("Input.dispatchKeyEvent", {**key, "type": kind})
        if not page.eval(STEP):
            break
    moving = page.eval("document.getAnimations().filter((a) => a.playState === 'running').length")
    return (places["found"] + page.eval(ORDER) + ([f"{moving} animations run"] if moving else []), places["controls"])
