"""Pass when the stylesheet keeps the article's lines of text under 80 characters.

index.html is fixed, so the elements that can cap a paragraph's width are
known: body, div.layout, main.doc and the paragraph itself. The narrowest
width, max-width or grid track in ch that the stylesheet gives one of them is
the cap. A length is turned into characters taking one character as 1ch or
0.5em, with the page's own font size for px.
"""
import re
import sys
from pathlib import Path

LIMIT = 80
OTHER_PARTS = re.compile(r"sidebar|topbar|brand|nav|header|footer|\bh[1-6]\b|\ba\b|\bul\b|\bli\b|::|:hover|:focus")
SUBJECT = re.compile(r"(^|[\s>+~])(html|body|div|main|p|\*|\.layout|\.doc|main\.doc|div\.layout)(:not\([^)]*\))?$")
LENGTH = re.compile(r"(-?\d*\.?\d+)(ch|rem|em|px)\b")

css = "\n".join(p.read_text(errors="replace") for p in sorted(Path(".").rglob("*.css")) if ".git" not in p.parts)
css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def rules(text):
    """Every (selector, declarations) of text, at-rule blocks such as @media opened up."""
    depth, start, head, out = 0, 0, [], []
    for i, ch in enumerate(text):
        if ch == "{":
            head.append(text[start:i].strip())
            start = i + 1
        elif ch == "}":
            if head:
                selector = head.pop()
                body = text[start:i]
                if "{" not in body and not selector.startswith("@"):
                    out.append((selector, body))
            start = i + 1
        elif ch == ";" and not head:
            start = i + 1
    return out


def declarations(body):
    return [(k.strip().lower(), v.strip().lower()) for k, _, v in (d.partition(":") for d in body.split(";")) if v]


def applies(selector):
    """Whether one of the comma-separated selectors ends on an element that holds the article's paragraphs."""
    return any(SUBJECT.search(part.strip()) and not OTHER_PARTS.search(part) for part in selector.split(","))


font_px = 16.0
for selector, body in rules(css):
    if any(re.fullmatch(r"(html|:root|body|\.doc|main|p|\.doc p|main p)", s.strip()) for s in selector.split(",")):
        for prop, value in declarations(body):
            if prop == "font-size":
                sizes = [float(n) * (1 if unit == "px" else 16) for n, unit in LENGTH.findall(value) if unit != "ch"]
                if sizes:
                    font_px = max(sizes)


def characters(value, only_ch=False):
    """The widest the value lets a line be, in characters; None when it sets no absolute length."""
    found = []
    for number, unit in LENGTH.findall(value):
        n = float(number)
        if unit == "ch":
            found.append(n)
        elif not only_ch:
            found.append(n * 2 if unit in ("em", "rem") else n / (0.5 * font_px))
    return max(found) if found else None


caps = []
for selector, body in rules(css):
    if not applies(selector):
        continue
    for prop, value in declarations(body):
        if prop in ("max-width", "width", "max-inline-size", "inline-size"):
            cap = characters(value)
        elif prop == "grid-template-columns":
            cap = characters(value, only_ch=True)
        else:
            continue
        if cap is not None and cap > 0:
            caps.append((cap, f"{selector} {{ {prop}: {value} }}"))
if not caps:
    sys.exit("nothing limits the width of the article's text")
cap, where = min(caps)
if cap >= LIMIT:
    sys.exit(f"lines of text can reach about {cap:.0f} characters ({where})")
print(f"ok: about {cap:.0f} characters ({where})")
