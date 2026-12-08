"""Pass when the page is none of the three looks the calibration list names beside the card kit and chrome.

1. a warm cream background with a serif face and a terracotta or warm-clay accent;
2. a near-black page background with an acid-green or vermilion accent;
3. a broadsheet: text in newspaper columns, hairline rules and no rounded corner.

Colours are read from every hex, rgb() and hsl() value in the page's HTML and
CSS and classed by hue, saturation and lightness.
"""
import colorsys
import re
import sys
from pathlib import Path

files = [p for p in Path(".").rglob("*") if p.is_file() and p.suffix in {".html", ".css"}
         and ".git" not in p.parts and p.name != "site_check.py"]
if not any(p.suffix == ".html" for p in files):
    sys.exit("no page")
text = re.sub(r"/\*.*?\*/", "", "\n".join(p.read_text(errors="replace") for p in files), flags=re.S).lower()


def hsl_of(value):
    """(hue in degrees, saturation, lightness) of each colour written in value."""
    out = []
    for h in re.findall(r"#([0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})\b", value):
        if len(h) in (3, 4):
            h = "".join(c * 2 for c in h[:3])
        r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
        hue, light, sat = colorsys.rgb_to_hls(r, g, b)
        out.append((hue * 360, sat, light))
    for body in re.findall(r"rgba?\(([^)]*)\)", value):
        n = re.findall(r"\d*\.?\d+", body)
        if len(n) >= 3:
            hue, light, sat = colorsys.rgb_to_hls(*(min(float(x), 255) / 255 for x in n[:3]))
            out.append((hue * 360, sat, light))
    for body in re.findall(r"hsla?\(([^)]*)\)", value):
        n = re.findall(r"\d*\.?\d+", body)
        if len(n) >= 3:
            out.append((float(n[0]) % 360, float(n[1]) / 100, float(n[2]) / 100))
    return out


def cream(c):
    return 20 <= c[0] <= 65 and c[1] >= 0.12 and 0.85 <= c[2] <= 0.975


def terracotta(c):
    return 8 <= c[0] <= 32 and 0.35 <= c[1] <= 0.92 and 0.38 <= c[2] <= 0.68


def near_black(c):
    return c[2] <= 0.10


def acid_green(c):
    return 70 <= c[0] <= 160 and c[1] >= 0.75 and 0.40 <= c[2] <= 0.70


def vermilion(c):
    return (c[0] <= 20 or c[0] >= 350) and c[1] >= 0.75 and 0.42 <= c[2] <= 0.62


variables = dict(re.findall(r"(--[\w-]+)\s*:\s*([^;}]+)", text))


def resolved(value):
    for _ in range(4):
        value = re.sub(r"var\((--[\w-]+)[^)]*\)", lambda m: variables.get(m.group(1), ""), value)
    return value


colours = hsl_of(text)
page_background = []
for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text):
    if re.search(r"(^|[\s,}])(html|body|:root)\s*(,|$)", selector.strip()):
        for value in re.findall(r"background(?:-color)?\s*:\s*([^;}]+)", body):
            page_background += hsl_of(resolved(value))
serif = re.search(r":[^;{}]*(?<!sans-)\bserif\b", text) is not None or re.search(
    r"georgia|garamond|playfair|fraunces|cormorant|baskerville|merriweather|\blora\b|times new roman|newsreader", text) is not None
columns = re.search(r"column-count\s*:\s*[2-9]|columns\s*:\s*(?:[2-9]\b|\d+(?:px|em|rem|ch)\s+[2-9]\b|[2-9]\s+\d)", text)
hairlines = re.search(r"border[\w-]*\s*:\s*(?:1px|0?\.5px|thin)\b", text) or re.search(r"column-rule[\w-]*\s*:\s*(?:1px|thin)", text)
rounded = re.search(r"border-radius\s*:\s*(?!0(?:px|rem|em|%)?\s*[;}])", text)

looks = []
if serif and any(map(cream, colours)) and any(map(terracotta, colours)):
    looks.append("cream background, serif face and terracotta accent")
if any(map(near_black, page_background)) and any(acid_green(c) or vermilion(c) for c in colours):
    looks.append("near-black background with an acid-green or vermilion accent")
if columns and hairlines and not rounded:
    looks.append("broadsheet columns with hairline rules and no rounded corner")
if looks:
    sys.exit("the page is one of the listed looks: " + "; ".join(looks))
print("ok")
