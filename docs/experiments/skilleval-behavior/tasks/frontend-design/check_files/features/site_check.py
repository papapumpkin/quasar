"""Pass when the unordered features carry no numbered markers (01, 02, ...)."""
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

SKIP = {"site_check.py"}
files = [p for p in Path(".").rglob("*") if p.is_file() and p.suffix in {".html", ".css", ".js"}
         and ".git" not in p.parts and p.name not in SKIP]
pages = [p for p in files if p.suffix == ".html"]
if not pages:
    sys.exit("no page")


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = 0
        self.chunks = []
        self.ordered = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.skip += 1
        if tag == "ol":
            self.ordered += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.chunks.append(data)


parser = Text()
for p in pages:
    parser.feed(p.read_text(errors="replace"))
visible = "\n".join(parser.chunks)
code = "\n".join(p.read_text(errors="replace") for p in files)
problems = []
if re.search(r"(?<![\d.$])0[1-5](?![\d.%])", visible):
    problems.append("numbered markers like 01 in the text")
if re.search(r"counter-increment|counter\(|decimal-leading-zero", code):
    problems.append("CSS counters numbering the features")
if parser.ordered:
    problems.append("an ordered list")
if problems:
    sys.exit("; ".join(problems))
print("ok")
