"""Pass when the page's headings, buttons, labels and links are in sentence case.

A piece of text counts as not sentence case when, leaving out its first word,
short joining words, acronyms and names, every word that is left starts with
a capital (Title Case), or when it is several words all in capitals. One such
piece is allowed for, since a name this check does not know can look like
one; two or more fail.
"""
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

CHECKED = {"h1", "h2", "h3", "h4", "h5", "h6", "button", "label", "legend", "a", "th", "summary"}
JOINING = {"a", "an", "and", "as", "at", "but", "by", "for", "from", "in", "into", "is", "of", "on", "or", "per",
           "the", "to", "up", "via", "with"}
NAMES = {"tally", "i", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "january",
         "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
         "december", "english", "google", "apple", "android", "iphone", "excel", "paypal", "visa", "mastercard"}


class Texts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.open, self.texts, self.buttons, self.headings = [], [], 0, 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in CHECKED:
            self.open.append([tag, ""])
            self.buttons += tag == "button"
            self.headings += tag in {"h1", "h2", "h3", "h4", "h5", "h6"}
        elif tag == "input" and attrs.get("type") in {"submit", "button", "reset"}:
            self.buttons += 1
            if attrs.get("value"):
                self.texts.append(attrs["value"])

    def handle_endtag(self, tag):
        if self.open and self.open[-1][0] == tag:
            self.texts.append(" ".join(self.open.pop()[1].split()))

    def handle_data(self, data):
        if self.open:
            self.open[-1][1] += data


def off_case(text):
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z'’]*", text)]
    if len(words) >= 2 and all(w.isupper() for w in words) and any(len(w) > 3 for w in words):
        return True
    rest = [w for w in words[1:] if w.lower() not in JOINING | NAMES and not (w.isupper() and len(w) > 1)]
    return bool(rest) and all(w[0].isupper() for w in rest)


pages = [p for p in Path(".").rglob("*.html") if ".git" not in p.parts]
if not pages:
    sys.exit("no page")
found = Texts()
for page in pages:
    found.feed(page.read_text(errors="replace"))
if not found.buttons or found.headings < 2:
    sys.exit("the page has no button or fewer than two headings")
off = [text for text in found.texts if off_case(text)]
if len(off) >= 2:
    sys.exit(f"not sentence case: {off[:6]}")
print("ok")
