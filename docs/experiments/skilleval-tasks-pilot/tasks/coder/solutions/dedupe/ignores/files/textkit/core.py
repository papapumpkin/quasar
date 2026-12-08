"""Small text helpers for the newsletter tools."""
import re
import unicodedata


def squeeze(text):
    """Collapse every run of whitespace to one space and trim the ends."""
    return " ".join(text.split())


def slugify(text):
    """Turn a title into a URL slug: lowercase words joined by hyphens."""
    # Accents are dropped by decomposing each letter and keeping its ASCII part.
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")


def dedupe_lines(lines):
    """Drop repeated lines, keeping the last occurrence of each."""
    # Review finding: the last occurrence wins, not the first, so walk the
    # lines backwards and restore the order at the end.
    seen = set()
    kept = []
    for line in reversed(lines):
        if line not in seen:
            seen.add(line)
            kept.append(line)
    return kept[::-1]
