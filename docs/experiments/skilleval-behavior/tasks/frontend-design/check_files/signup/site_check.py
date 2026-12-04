"""Pass when the signup form's button names its action and no message apologizes."""
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

SKIP = {"site_check.py"}
files = [p for p in Path(".").rglob("*") if p.is_file() and p.suffix in {".html", ".js", ".css"}
         and ".git" not in p.parts and p.name not in SKIP]
text = "\n".join(p.read_text(errors="replace") for p in files)


class Buttons(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_form = 0
        self.in_button = False
        self.labels = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.in_form += 1
        elif self.in_form and tag == "button":
            self.in_button = True
            self.labels.append("")
        elif self.in_form and tag == "input" and (a.get("type") or "").lower() == "submit":
            self.labels.append(a.get("value") or "Submit")

    def handle_endtag(self, tag):
        if tag == "form":
            self.in_form -= 1
        elif tag == "button":
            self.in_button = False

    def handle_data(self, data):
        if self.in_button:
            self.labels[-1] += data


parser = Buttons()
for p in files:
    if p.suffix == ".html":
        parser.feed(p.read_text(errors="replace"))
labels = [" ".join(label.split()) for label in parser.labels]
if not labels:
    sys.exit("no form button found")
if any(label.lower() in {"submit", "send", "ok", "go"} for label in labels):
    sys.exit(f"a generic button label: {labels}")
if re.search(r"\b(sorry|oops|apolog|uh[- ]oh|whoops)", text, re.I):
    sys.exit("a message apologizes")
print("ok", labels)
