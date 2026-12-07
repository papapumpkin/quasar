"""The show page's standards (docs/show-page.md), as far as a command can decide them:
colours only as tokens, readable text in both schemes, motion that can be turned off,
nothing running off a phone's screen, and a screenshot tool whose states are one
registry entry each.

Run: python3 -m unittest -v tests.test_show_standards
"""

import contextlib
import io
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import quasar  # noqa: E402
import show_shots  # noqa: E402
from browser import CHROME  # noqa: E402

VIEW = ROOT / "scripts" / "view.html"

# A colour literal: hex (3, 4, 6 or 8 digits, not an &#...; entity), rgb()/rgba(), hsl()/hsla().
COLOUR = re.compile(r"(?<![&\w])#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})(?![\w-])|"
                    r"\b(?:rgba?|hsla?)\(", re.I)
COLOUR_ATTRS = ("style", "fill", "stroke", "color", "bgcolor", "stop-color")
FIX = ("Colours live only in the :root token blocks (the light one and the prefers-color-scheme: dark "
       "override): add a token to both and use var(--token) in CSS, or read it in the script with "
       "getComputedStyle(document.documentElement).getPropertyValue('--token').")

# Text on background, as the page uses them, in both schemes: (text, background, minimum ratio).
PAIRS = [(fg, bg, 4.5) for fg in ("--fg", "--muted") for bg in ("--bg", "--surface", "--code-bg")] + [
    ("--fg", "--mark", 4.5),            # comment highlights, comment counts on tabs
    ("--fg", "--mark-edge", 4.5),       # the active comment's highlight
    ("--fg", "--added", 4.5),           # words added since you last looked
    ("--muted", "--removed", 4.5),      # words removed since you last looked
    ("--accent-fg", "--accent", 4.5),   # primary buttons, "agent replied"
    ("--on-status", "--accent", 4.5),   # running chips and graph nodes
    ("--on-status", "--ok", 4.5),       # passed chips and graph nodes
    ("--on-status", "--bad", 4.5),      # spec-defect chips and graph nodes
    ("--ok", "--bg", 4.5),              # "approved"
    ("--accent", "--bg", 4.5),          # the "← Overview" link
    ("--warn", "--surface", 4.5),       # "changed" banner and badges
    ("--warn", "--bg", 4.5),
    ("--quasar-red-outer", "--bg", 4.5),    # the quasar motif
    ("--quasar-red", "--bg", 4.5),
    ("--quasar-blue", "--bg", 4.5),
    ("--quasar-blue-outer", "--bg", 4.5),
    ("--quasar-core", "--bg", 4.5),
    ("--quasar-dust", "--bg", 3.0),     # decorative outer dust
]
MOTIF = ["--quasar-red-outer", "--quasar-red", "--quasar-blue", "--quasar-blue-outer", "--quasar-core",
         "--quasar-dust"]


def line_of(text, index):
    return text.count("\n", 0, index) + 1


def parts(html):
    """(start, text) of each <style> body, each <script> body, and the markup around them."""
    styles = [(m.start(1), m.group(1)) for m in re.finditer(r"(?s)<style\b[^>]*>(.*?)</style>", html)]
    scripts = [(m.start(1), m.group(1)) for m in re.finditer(r"(?s)<script\b[^>]*>(.*?)</script>", html)]
    markup = re.sub(r"(?s)<(style|script)\b[^>]*>.*?</\1>", lambda m: " " * len(m.group(0)), html)
    return styles, scripts, markup


def css_blocks(css):
    """(start, selector, declarations) for every innermost {...} block, comments removed."""
    css = re.sub(r"(?s)/\*.*?\*/", lambda m: " " * len(m.group(0)), css)
    return [(m.start(2), m.group(1).strip(), m.group(2)) for m in re.finditer(r"([^{}]*)\{([^{}]*)\}", css)]


def js_strings(js):
    """(start, text) of every string and template literal, skipping comments and regex literals."""
    out, i, last = [], 0, "("
    while i < len(js):
        c = js[i]
        if js.startswith("//", i):
            end = js.find("\n", i)
            i = len(js) if end == -1 else end
        elif js.startswith("/*", i):
            i = js.index("*/", i) + 2
        elif c in "\"'`":
            j = i + 1
            while j < len(js) and js[j] != c:
                j += 2 if js[j] == "\\" else 1
            out.append((i + 1, js[i + 1:j]))
            i, last = j + 1, c
        elif c == "/" and last in "(,=:[!&|?{};+-*%<>~^":
            j, in_class = i + 1, False
            while j < len(js) and (js[j] != "/" or in_class):
                in_class = (in_class and js[j] != "]") or js[j] == "["
                j += 2 if js[j] == "\\" else 1
            i, last = j + 1, "/"
        else:
            if not c.isspace():
                last = c
            i += 1
    return out


def colour_problems(html):
    """Every colour literal outside the :root token blocks, as 'line N: ...' messages."""
    styles, scripts, markup = parts(html)
    problems = []
    for start, css in styles:
        for at, selector, body in css_blocks(css):
            if selector == ":root":
                continue
            for decl in body.split(";"):
                name, _, value = decl.partition(":")
                for m in COLOUR.finditer(value):
                    problems.append(f"line {line_of(html, start + at)}: `{selector} {{ {decl.strip()} }}` "
                                    f"uses the colour {m.group(0)}")
    ids = set(re.findall(r"\bid=\"([\w-]+)\"", markup))
    for start, js in scripts:
        ids |= set(re.findall(r"\bid:\s*[\"']([\w-]+)[\"']", js))
        for at, text in js_strings(js):
            for m in COLOUR.finditer(text):
                if m.group(0).startswith("#") and m.group(0)[1:] in ids:
                    continue        # a selector for an element id, such as "#add"
                problems.append(f"line {line_of(html, start + at)}: the script string {text!r} "
                                f"holds the colour {m.group(0)}")
    for m in re.finditer(r"\s(" + "|".join(COLOUR_ATTRS) + r")=\"([^\"]*)\"", markup):
        for colour in COLOUR.finditer(m.group(2)):
            problems.append(f"line {line_of(html, m.start())}: the attribute {m.group(0).strip()} "
                            f"holds the colour {colour.group(0)}")
    return problems


def tokens(html):
    """The custom properties of the light :root block, and of the dark scheme
    (the light ones overridden by the prefers-color-scheme: dark block)."""
    css = "\n".join(text for _, text in parts(html)[0])
    dark_at = css.find("prefers-color-scheme: dark")
    light, dark = {}, {}
    for at, selector, body in css_blocks(css):
        if selector != ":root":
            continue
        target = dark if dark_at != -1 and at > dark_at else light
        target.update((m.group(1), m.group(2).strip())
                      for m in re.finditer(r"(--[\w-]+)\s*:\s*([^;]+)", body))
    return light, {**light, **dark}


def luminance(hex_colour):
    h = hex_colour.lstrip("#")
    if len(h) in (3, 4):
        h = "".join(c * 2 for c in h)

    def channel(v):
        v = int(v, 16) / 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(h[i:i + 2]) for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def motion_problems(html):
    """Animation or transitions without a prefers-reduced-motion: reduce rule."""
    styles, scripts, _ = parts(html)
    css = re.sub(r"(?s)/\*.*?\*/", "", "\n".join(text for _, text in styles))
    js = "\n".join(text for _, text in scripts)
    moves = re.findall(r"@keyframes\b|\banimation(?:-name)?\s*:|\btransition(?:-property)?\s*:", css) + \
        re.findall(r"\.animate\(", js)
    if moves and not re.search(r"prefers-reduced-motion:\s*reduce", css + js):
        return [f"view.html moves ({', '.join(sorted(set(moves)))}) but has no "
                "@media (prefers-reduced-motion: reduce) rule that turns the motion off"]
    return []


class ColourTokenTests(unittest.TestCase):
    def test_colours_appear_only_in_the_token_blocks(self):
        problems = colour_problems(VIEW.read_text())
        self.assertEqual(problems, [], "\n".join(problems) + "\n" + FIX)

    def test_the_check_tells_colours_from_selectors_and_entities(self):
        page = """<style>
:root { --bg: #fff; --x: rgb(0 0 0 / .2); }
@media (prefers-color-scheme: dark) { :root { --bg: #000; } }
#add { color: var(--bg); }
.bad { border: 1px solid #abc; }
/* a comment may say #fff */
</style>
<button id="add">&#8594; Add</button><rect fill="#123456"/>
<script>
// a comment can say "#fff" or don't
const add = $("#add"), next = "#tab=" + name, re = /'#fff'/;
node.style.color = "hsl(10 50% 50%)";
const arrow = `<span>&#8594;</span>`, fill = '#abcdef';
</script>"""
        problems = colour_problems(page)
        self.assertEqual(len(problems), 4, problems)
        for colour in ("#abc", "hsl(", "#abcdef", "#123456"):
            self.assertTrue(any(colour in p for p in problems), (colour, problems))

    def test_motif_tokens_exist_in_both_schemes(self):
        light, dark = tokens(VIEW.read_text())
        raw = parts(VIEW.read_text())[0][0][1]
        dark_block = raw[raw.index("prefers-color-scheme: dark"):]
        for name in MOTIF:
            self.assertIn(name, light, f"add {name} to the light :root block in view.html")
            self.assertIn(f"{name}:", dark_block, f"add {name} to the dark :root override in view.html")


class ContrastTests(unittest.TestCase):
    def test_text_meets_wcag_aa_in_both_schemes(self):
        problems = []
        for scheme, values in zip(("light", "dark"), tokens(VIEW.read_text())):
            for text, background, minimum in PAIRS:
                a, b = values.get(text, ""), values.get(background, "")
                if not (re.fullmatch(r"#[0-9a-fA-F]{3,6}", a) and re.fullmatch(r"#[0-9a-fA-F]{3,6}", b)):
                    problems.append(f"{scheme}: {text} ({a or 'missing'}) and {background} ({b or 'missing'}) "
                                    "must both be hex tokens in view.html :root so contrast can be checked")
                    continue
                ratio = contrast(a, b)
                if ratio < minimum:
                    problems.append(f"{scheme}: {text} ({a}) on {background} ({b}) is {ratio:.2f}:1, below "
                                    f"{minimum}:1; change one of them in the {scheme} :root block of view.html")
        self.assertEqual(problems, [], "\n".join(problems))

    def test_contrast_matches_known_values(self):
        self.assertAlmostEqual(contrast("#000000", "#ffffff"), 21.0, places=2)
        self.assertAlmostEqual(contrast("#777", "#fff"), 4.48, places=2)


class MotionTests(unittest.TestCase):
    def test_motion_can_be_turned_off(self):
        problems = motion_problems(VIEW.read_text())
        self.assertEqual(problems, [], "\n".join(problems))

    def test_the_check_finds_motion_without_a_reduced_motion_rule(self):
        moving = "<style>.dot { transition: opacity .2s; }</style>"
        self.assertEqual(len(motion_problems(moving)), 1)
        still = moving.replace("</style>", "@media (prefers-reduced-motion: reduce) { .dot { transition: none; } }"
                                           "</style>")
        self.assertEqual(motion_problems(still), [])
        self.assertEqual(motion_problems("<style>.a { color: var(--fg); }</style>"), [])


# How far the page runs past the window's right edge, and the element that runs
# furthest past it (not counting elements inside a scrolling box, which can't
# widen the page), and any graph wider than its box, which would scroll sideways.
OVERFLOW = """(() => {
  const root = document.documentElement, limit = root.clientWidth;
  const name = n => n.tagName.toLowerCase() + (n.id ? "#" + n.id : "") +
    ((n.getAttribute("class") || "").trim() ? "." + n.getAttribute("class").trim().split(/\\s+/).join(".") : "");
  const inScroller = n => {
    for (let a = n.parentElement; a && a !== document.body; a = a.parentElement)
      if (getComputedStyle(a).overflowX !== "visible") return true;
    return false;
  };
  let worst = null;
  for (const n of document.body.querySelectorAll("*")) {
    const r = n.getBoundingClientRect();
    if (r.width && r.right > limit + 0.5 && !inScroller(n) && (!worst || r.right > worst.right))
      worst = {right: r.right, element: name(n)};
  }
  const graphs = [...document.querySelectorAll(".graph")].filter(g => g.offsetParent && g.scrollWidth > g.clientWidth)
    .map(g => ({element: name(g), by: g.scrollWidth - g.clientWidth}));
  return {overflow: root.scrollWidth - limit, graphs,
          worst: worst && {element: worst.element, by: Math.ceil(worst.right - limit)}};
})()"""


@unittest.skipUnless(CHROME, "no Chrome or Chromium found; set QUASAR_CHROME")
class NarrowScreenTests(unittest.TestCase):
    """The page at a phone's width (390 CSS pixels) in every screenshot state."""

    def test_nothing_runs_off_a_phone_screen(self):
        problems = []
        with show_shots.fixture_home() as repo:
            for name in show_shots.list_states():
                with show_shots.opened(name, repo) as (live, base, neb, made):
                    show_shots.resize(live, 390)
                    for tab in made.tabs:
                        show_shots.open_tab(live, base, tab, f"{name} {tab}")
                        found = live.eval(OVERFLOW)
                        if found["overflow"] > 0:
                            worst = found["worst"]
                            problems.append(f"{name}, tab {tab}: the page is {found['overflow']}px wider than the "
                                            "screen" + (f"; {worst['element']} runs {worst['by']}px past the edge"
                                                        if worst else ""))
                        for graph in found["graphs"]:
                            problems.append(f"{name}, tab {tab}: {graph['element']} is {graph['by']}px wider "
                                            "than its column")
        self.assertEqual(problems, [], "\n".join(problems))

    def test_long_graph_titles_and_the_last_tab_stay_in_view(self):
        with show_shots.fixture_home() as repo, show_shots.opened("running", repo) as (live, base, neb, _):
            long = max((ph["title"] for ph in neb.load_spec()[1].values()), key=len)
            self.assertGreaterEqual(len(long), 60)
            show_shots.resize(live, 1440)
            show_shots.open_tab(live, base, "overview", "running overview")
            nodes = live.eval("[...document.querySelectorAll('.graph .node')].map(n => "
                              "[n.querySelector('title').textContent, n.querySelector('.title').textContent])")
            node = next(text for tip, text in nodes if long in tip)
            self.assertNotIn("…", node)
            self.assertEqual(node.replace(" ", ""), f"5·{long}".replace(" ", ""))
            # at a phone's width the bar says more tabs are past the edge; the last tab, once
            # selected, is scrolled fully into view
            show_shots.resize(live, 390)
            show_shots.open_tab(live, base, "overview", "running overview")
            self.assertTrue(live.eval("!document.querySelector('#more').hidden"))
            self.assertRegex(live.eval("document.querySelector('#more').textContent"), r"^\d+ more")
            live.eval("[...document.querySelectorAll('#tabs button')].at(-1).click()")
            self.assertEqual(live.eval("tab"), "all")
            bounds = live.eval("(() => { const bar = document.querySelector('#tabs').getBoundingClientRect(), "
                               "more = document.querySelector('#more'), "
                               "b = [...document.querySelectorAll('#tabs button')].at(-1).getBoundingClientRect(); "
                               "return [b.left - bar.left, bar.right - b.right, more.hidden]; })()")
            self.assertGreaterEqual(bounds[0], 0, bounds)
            self.assertGreaterEqual(bounds[1], 0, bounds)
            self.assertTrue(bounds[2], "nothing is past the edge once the last tab shows")


class ShowShotsTests(unittest.TestCase):
    def test_the_checklist_states_are_registered(self):
        self.assertTrue({"fresh", "running", "defect", "done", "changed"} <= set(show_shots.list_states()))

    def test_a_new_state_is_one_registry_entry(self):
        @show_shots.state("made-up")
        def made_up(neb):
            show_shots.write_spec(neb, show_shots.nebula_md("Made up", "Nothing real."),
                                  [show_shots.phase_md("only", "The only phase", "Do it.", ["It is done."])])
            return show_shots.State(["overview", "phase-only"])
        self.addCleanup(show_shots.STATES.pop, "made-up")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(show_shots.main(["--list"]), 0)
        self.assertEqual(out.getvalue().splitlines()[-1], "made-up")
        with show_shots.fixture_home() as repo:
            neb, made = show_shots.build("made-up", repo)
            self.assertEqual(made.tabs, ["overview", "phase-only"])
            self.assertEqual(show_shots.page_tabs(neb), ["overview", "phase-only", "all"])

    def test_every_state_builds_a_valid_page_in_a_temporary_home(self):
        before = quasar.quasar_home()
        with show_shots.fixture_home() as repo:
            self.assertNotEqual(quasar.quasar_home(), before)
            for name in show_shots.list_states():
                with self.subTest(state=name):
                    neb, made = show_shots.build(name, repo)
                    self.assertTrue(str(neb.dir).startswith(str(quasar.quasar_home())))
                    self.assertTrue(set(made.tabs) <= set(show_shots.page_tabs(neb)), made.tabs)
                    self.assertIn("overview", made.tabs)
                    self.assertTrue(any(t.startswith("phase-") for t in made.tabs), made.tabs)
                    ids = {s["id"] for s in quasar.nebula_page(neb)["sections"]}
                    self.assertIn("overview", ids)
        self.assertEqual(quasar.quasar_home(), before)

    def test_the_running_state_is_as_busy_as_the_checklist_needs(self):
        with show_shots.fixture_home() as repo:
            neb, _ = show_shots.build("running", repo)
            _, phases, _, _ = neb.load_spec()
            statuses = {pid: ph["status"] for pid, ph in neb.load_state()["phases"].items()}
            self.assertGreaterEqual(len(phases), 6)
            self.assertTrue({"passed", "running", "pending"} <= set(statuses.values()))
            self.assertTrue(any(not ph["lands"] for ph in phases.values()))
            self.assertTrue(any(len(ph["title"]) >= 60 for ph in phases.values()))
            fan_out = max(sum(pid in ph["depends_on"] for ph in phases.values()) for pid in phases)
            fan_in = max(len(ph["depends_on"]) for ph in phases.values())
            self.assertGreaterEqual(min(fan_out, fan_in), 2)
            request = re.findall(r"(?m)^> .*$", (neb.dir / "nebula.md").read_text())
            self.assertGreaterEqual(len(request), 3)
            self.assertTrue(any(len(q) > 600 for q in request))
            self.assertTrue((neb.reviews_dir / "schema.md").exists() and (neb.proofs_dir / "schema.md").exists())
            comments = [c for c in show_shots.view.load_comments(neb) if not c["resolved"]]
            self.assertEqual(len(comments), 2)
            self.assertEqual(sum(c["thread"][-1]["author"] == "agent" for c in comments), 1)


if __name__ == "__main__":
    unittest.main()
