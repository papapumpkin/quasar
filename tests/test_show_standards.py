"""The show page's standards (docs/show-page.md), as far as a command can decide them:
colours only as tokens, readable text in both schemes, motion that can be turned off,
nothing running off a phone's screen, and a screenshot tool whose states are one
registry entry each.

Run: python3 -m unittest -v tests.test_show_standards
"""

import contextlib
import io
import json
import re
import subprocess
import sys
import time
import unittest
import urllib.parse
import urllib.request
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
    ("--kind-new", "--code-bg", 4.5),   # deliverable kind labels
    ("--kind-changed", "--code-bg", 4.5),
    ("--kind-moved", "--code-bg", 4.5),
    ("--kind-removed", "--code-bg", 4.5),
    ("--on-status", "--notice", 4.5),   # the "You'll notice" label
    ("--fg", "--notice-bg", 4.5),       # a "You'll notice" item
    ("--muted", "--notice-bg", 4.5),    # its phase number on the Overview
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


def small_type_problems(page):
    """Rem font sizes below the small-text floor (.7rem) in the page's CSS. The mark's own
    nodes (`.mark-*`) are the motif, drawn rather than read, and are left out."""
    css = "\n".join(re.findall(r"(?s)<style>(.*?)</style>", page))
    problems = []
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        if ".mark-" in selector:
            continue
        for decl in re.findall(r"font(?:-size)?\s*:\s*([^;]+)", body):
            for size in re.findall(r"(?<![\w.-])(\d*\.?\d+)rem\b", decl):
                if float(size) < .7:
                    problems.append(f"{selector.strip()}: {size}rem is below the .7rem floor for small text "
                                    "(docs/show-page.md, Type, spacing and shape)")
    return problems


class TypeSizeTests(unittest.TestCase):
    def test_small_text_stays_at_or_above_the_floor(self):
        problems = small_type_problems(VIEW.read_text())
        self.assertEqual(problems, [], "\n".join(problems))

    def test_the_check_finds_text_below_the_floor(self):
        self.assertEqual(len(small_type_problems("<style>@media (x) { .kind { font-size: .68rem; } }</style>")), 1)
        self.assertEqual(len(small_type_problems("<style>.a { font: 600 .6rem var(--sans); }</style>")), 1)
        self.assertEqual(small_type_problems("<style>.a { font-size: .7rem; } .mark-word { font: .66rem x; }</style>"),
                         [])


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


# The 25 art rows of artXL, the two-lobed quasar of quasar's old README, as
# internal/tui/banner.go held them at commit c200c6cf (lines 76-100).
ART_COMMIT = "c200c6cf4255ae2d70a9fa77ded041c0f741ae87"
ART_XL = [
    '                      .·::··::··::·.                    .·::··::··::·.',
    '                  .::··::::::::::::··::.            .::··::::::::::::··::.',
    '              .::··::::.    ··::||::··  ··::    ::··  ··::||::··    .::::··::.',
    '           .::··:::.   ..··::::\\||/::··    ··::··    ··::\\||/::::··..   .:::··::.',
    '        .::··:::.  ..··::::..   \\||/  ..::··  ··::..  \\||/   ..::::··..  .:::··::.',
    '      .::··::. ..··::::..  ··::. \\|/ .::··::····::··::. \\|/ .::··  ..::::··.. .::··::.',
    '    .::··::. .··::::. .··::.. ·:. | .:·::··:.  .::··::·. | .:· ..::··. .::::··. .::··::.',
    '   .::·::. .··:::.  ··::.. ··::. | .::··  ::··::  ··::. | .::·· ..::··  .:::··. .::·::.',
    '  .::·::. .··:::.  ··::. .··::.. | ..::··. .::··. .::··.. | ..::··. .::··  .:::··. .::·::.',
    '  ::·::. .··:::.  ··::..··::. .  | . .::··:..::··:..::··. | . .::··..::··  .:::··. .::·::',
    '  :·::..··:::.  ··::..··::..··:. | .::··..::····::..::··. | .:·..::··..::··  .:::··..::·:',
    '  :·::.··:::. ··::..··::. ··::.. | ..::··. .:·::·:. .::··.. | ..::·· .::··..::·· .:::··.::·:',
    '  :·:.··:::. ··::..··::..··::..---@---..::··..::::..::··..---@---..::··..::··..::·· .:::··.:·:',
    '  :·::.··:::. ··::..··::. ··::.. | ..::··. .:·::·:. .::··.. | ..::·· .::··..::·· .:::··.::·:',
    '  :·::..··:::.  ··::..··::..··:. | .::··..::····::..::··. | .:·..::··..::··  .:::··..::·:',
    '  ::·::. .··:::.  ··::..··::. .  | . .::··:..::··:..::··. | . .::··..::··  .:::··. .::·::',
    '  .::·::. .··:::.  ··::. .··::.. | ..::··. .::··. .::··.. | ..::··. .::··  .:::··. .::·::.',
    '   .::·::. .··:::.  ··::.. ··::. | .::··  ::··::  ··::. | .::·· ..::··  .:::··. .::·::.',
    '    .::··::. .··::::. .··::.. ·:. | .:·::··:.  .::··::·. | .:· ..::··. .::::··. .::··::.',
    '      .::··::. ..··::::..  ··::. /|\\ .::··::····::··::. /|\\ .::··  ..::::··.. .::··::.',
    '        .::··:::.  ..··::::..   /||\\  ..::··  ··::..  /||\\   ..::::··..  .:::··::.',
    '           .::··:::.   ..··::::/||\\ ::··    ··::··    ··::/||\\::::··..   .:::··::.',
    '              .::··::::.    ··::||::··  ··::    ::··  ··::||::··    .::::··::.',
    '                  .::··::::::::::::··::.            .::··::::::::::::··::.',
    '                      .·::··::··::·.                    .·::··::··::·.',
]

# The mark's running animations, as the current time of each.
MARK_MOTION = ("[...document.querySelectorAll('#mark *')].flatMap(n => n.getAnimations())"
               ".filter(a => a.playState === 'running').map(a => a.currentTime)")


def art_at_commit():
    """artXL's art rows from git history, or None when the history isn't there (a shallow clone)."""
    shown = subprocess.run(["git", "show", f"{ART_COMMIT}:internal/tui/banner.go"], cwd=ROOT, capture_output=True,
                           text=True, stdin=subprocess.DEVNULL)
    if shown.returncode:
        return None
    block = shown.stdout.split("var artXL = []string{", 1)[1].split("\n}", 1)[0]
    rows = re.findall(r"(?m)^\t`(.*)`,$", block)
    return [r for r in rows if r.strip() and "Q    U" not in r]


def post(base, path, body):
    """POSTs JSON as the page does, with its own Origin."""
    origin = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(base))
    request = urllib.request.Request(base + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Origin": origin})
    with urllib.request.urlopen(request, timeout=5) as answer:
        return answer.status


class QuasarArtTests(unittest.TestCase):
    def test_the_mark_art_is_artxl_from_the_old_terminal_ui(self):
        rows = art_at_commit()
        if rows is None:
            self.skipTest(f"commit {ART_COMMIT[:8]} is not in this clone's history")
        self.assertEqual(rows, ART_XL)
        self.assertEqual((len(ART_XL), max(map(len, ART_XL))), (25, 94))


@unittest.skipUnless(CHROME, "no Chrome or Chromium found; set QUASAR_CHROME")
class QuasarMarkTests(unittest.TestCase):
    """The quasar mark atop the comment rail, and the browser tab's title and icon."""

    def page(self, name):
        """Opens the state `name` at 1440 wide; returns (live page, base url, neb)."""
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        repo = stack.enter_context(show_shots.fixture_home())
        live, base, neb, _ = stack.enter_context(show_shots.opened(name, repo))
        show_shots.resize(live, 1440)
        return live, base, neb

    def moving(self, live):
        first = live.eval(MARK_MOTION)
        time.sleep(1)
        return bool(first) and first != live.eval(MARK_MOTION)

    def test_mark_shows_artxl_at_desktop_width_and_the_one_line_logo_on_a_phone(self):
        live, base, _ = self.page("done")      # nothing running: the mark is at rest
        show_shots.open_tab(live, base, "overview", "done overview")
        self.assertFalse(live.eval("document.querySelector('#mark').classList.contains('live')"))
        rows = live.eval("document.querySelector('#mark .art').textContent").split("\n")
        self.assertEqual([r.rstrip() for r in rows], [r.rstrip() for r in ART_XL])
        box = live.eval("(() => { const art = document.querySelector('#mark .art').getBoundingClientRect(), "
                        "rail = document.querySelector('.rail').getBoundingClientRect(); "
                        "return {height: art.height, width: art.width, rail: rail.width, "
                        "above: art.bottom <= rail.top, line: !!document.querySelector('#mark .mark-line').offsetParent, "
                        "word: document.querySelector('#mark .mark-wide .mark-word').textContent}; })()")
        self.assertLessEqual(box["height"], 120, box)
        self.assertGreater(box["height"], 60, box)
        self.assertLessEqual(box["width"], box["rail"], box)
        self.assertTrue(box["above"], box)
        self.assertFalse(box["line"], box)
        self.assertEqual(box["word"], "QUASAR")
        self.assertEqual(live.eval("[...document.querySelectorAll('#mark .art .q-core')].map(n => n.textContent).join('')"),
                         "@@")
        show_shots.resize(live, 390)
        show_shots.open_tab(live, base, "overview", "done overview 390")
        shown = live.eval("(() => { const line = document.querySelector('#mark .mark-line'), r = line.getBoundingClientRect(); "
                          "return [line.textContent, !!document.querySelector('#mark .mark-wide').offsetParent, "
                          "r.width > 0 && r.right <= innerWidth && r.top < document.querySelector('#tabbar')"
                          ".getBoundingClientRect().top]; })()")
        self.assertEqual(shown, ["━━╋━━ QUASAR ━━╋━━", False, True])

    def test_clicking_the_mark_goes_back_to_the_overview(self):
        live, base, _ = self.page("running")
        for width in (1440, 390):
            show_shots.resize(live, width)
            show_shots.open_tab(live, base, "phase-api", f"running phase-api {width}")
            self.assertEqual(live.eval("tab"), "phase-api")
            mark = live.eval("(() => { const m = document.querySelector('#mark'); m.focus(); return [m.tagName, "
                             "m.getAttribute('aria-label'), document.activeElement === m, "
                             "!!m.closest('#doc'), "
                             "[...m.children].every(c => c.getAttribute('aria-hidden') === 'true')]; })()")
            self.assertEqual(mark, ["A", "Back to the overview", True, False, True])
            live.eval("document.querySelector('#mark').click()")
            self.assertEqual(live.eval("[tab, location.hash, document.querySelector('#overview').hidden, "
                                       "document.querySelector('#phase-api').hidden]"), ["overview", "", False, True])

    def test_mark_moves_while_a_phase_runs_and_not_otherwise(self):
        live, base, _ = self.page("running")
        show_shots.open_tab(live, base, "overview", "running overview")
        self.assertTrue(live.eval("document.querySelector('#mark').classList.contains('live')"))
        self.assertTrue(self.moving(live), "the mark should move while a phase runs")
        live, base, _ = self.page("done")
        show_shots.open_tab(live, base, "overview", "done overview")
        self.assertEqual(live.eval(MARK_MOTION), [])
        self.assertFalse(self.moving(live))

    def test_mark_is_still_under_reduced_motion(self):
        live, base, _ = self.page("running")
        live.send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "reduce"}]})
        show_shots.open_tab(live, base, "overview", "running overview reduced motion")
        self.assertTrue(live.eval("matchMedia('(prefers-reduced-motion: reduce)').matches"))
        self.assertTrue(live.eval("document.querySelector('#mark').classList.contains('live')"))
        self.assertEqual(live.eval(MARK_MOTION), [])
        self.assertFalse(self.moving(live))

    def test_a_selection_in_the_document_survives_the_mark_moving(self):
        live, base, _ = self.page("running")
        show_shots.open_tab(live, base, "overview", "running overview")
        live.eval("window.draws = 0; { const drawn = draw; draw = (...a) => { window.draws++; return drawn(...a); }; }")
        before = live.eval("(() => { const p = document.querySelector('#goal p'), range = new Range(); "
                           "range.setStart(p.firstChild, 6); range.setEnd(p.firstChild, 40); "
                           "getSelection().removeAllRanges(); getSelection().addRange(range); "
                           "window.frames_ = 0; const tick = () => { window.frames_++; requestAnimationFrame(tick); }; "
                           "requestAnimationFrame(tick); return getSelection().toString(); })()")
        first = live.eval(MARK_MOTION)
        time.sleep(1.2)
        self.assertGreaterEqual(live.eval("window.frames_"), 2)
        self.assertNotEqual(live.eval(MARK_MOTION), first, "the mark should have moved meanwhile")
        self.assertEqual(live.eval("[getSelection().toString(), getSelection().getRangeAt(0).startContainer.parentElement"
                                   ".closest('section').id, window.draws]"), [before, "goal", 0])
        self.assertTrue(before.strip())

    def test_mark_text_is_never_quoted_or_compared(self):
        live, base, _ = self.page("running")
        show_shots.open_tab(live, base, "overview", "running overview")
        live.eval("(() => { const range = new Range(); range.selectNodeContents(document.querySelector('#mark')); "
                  "getSelection().removeAllRanges(); getSelection().addRange(range); "
                  "document.dispatchEvent(new MouseEvent('mouseup')); })()")
        time.sleep(0.3)
        self.assertTrue(live.eval("document.querySelector('#add').hidden"))
        self.assertEqual(live.eval("selected"), None)
        text = live.eval("textMap().text")
        self.assertNotIn("QUASAR", text)
        self.assertNotIn("---@---", text)
        self.assertNotIn("━━╋━━", text)

    def icon(self, live):
        """The tab's title and its icon's phase dots, ring and status colours."""
        title, svg = show_shots.tab_icon(live)
        dots = re.findall(r'<circle class="phase" data-status="([\w-]+)"[^>]* fill="([^"]+)"', svg)
        colours = live.eval("(() => { const css = getComputedStyle(document.documentElement); return Object.fromEntries("
                            "[['running', '--accent'], ['passed', '--ok'], ['spec-defect', '--bad'], ['pending', '--muted']]"
                            ".map(([s, t]) => [s, css.getPropertyValue(t).trim()])); })()")
        for status, fill in dots:
            self.assertEqual(fill, colours[status], (status, svg))
        return title, svg, [status for status, _ in dots]

    def test_tab_title_and_icon_follow_the_state_without_a_reload(self):
        live, base, neb = self.page("running")
        show_shots.open_tab(live, base, "overview", "running overview")
        live.eval("window.loaded = true")
        title, needs_svg, dots = self.icon(live)
        self.assertEqual(title, "Needs you · 2/7 · Let cooks edit recipes offline")
        self.assertEqual(dots, ["passed", "passed", "running", "pending", "pending", "pending", "pending"])
        self.assertIn('class="needs"', needs_svg)
        self.assertTrue(live.eval("document.querySelector('link[rel=icon]').href.startsWith('data:image/svg+xml,')"))
        for c in show_shots.view.load_comments(neb):
            self.assertEqual(post(base, f"api/comments/{c['id']}/resolve", {"resolved": True}), 200)
        live.wait_for("document.title === '2/7 · Let cooks edit recipes offline'")
        title, progress_svg, dots = self.icon(live)
        self.assertNotIn('class="needs"', progress_svg)
        self.assertEqual(len(dots), 7)
        self.assertNotEqual(progress_svg, needs_svg)
        self.assertTrue(live.eval("window.loaded"), "the page was not reloaded")
        live, base, _ = self.page("done")
        show_shots.open_tab(live, base, "overview", "done overview")
        title, done_svg, dots = self.icon(live)
        self.assertEqual(title, "✓ Scale recipes by servings")
        self.assertEqual(dots, ["passed"] * 3)
        self.assertNotIn('class="needs"', done_svg)
        self.assertNotEqual(done_svg, progress_svg)

    def test_tab_title_updates_while_a_selection_puts_off_drawing(self):
        live, base, neb = self.page("running")
        show_shots.open_tab(live, base, "overview", "running overview")
        live.eval("(() => { const range = new Range(); range.selectNodeContents(document.querySelector('#goal p')); "
                  "getSelection().removeAllRanges(); getSelection().addRange(range); })()")
        for c in show_shots.view.load_comments(neb):
            post(base, f"api/comments/{c['id']}/resolve", {"resolved": True})
        live.wait_for("document.title === '2/7 · Let cooks edit recipes offline'")
        self.assertFalse(live.eval("getSelection().isCollapsed"))
        self.assertNotIn('class="needs"', show_shots.tab_icon(live)[1])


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
