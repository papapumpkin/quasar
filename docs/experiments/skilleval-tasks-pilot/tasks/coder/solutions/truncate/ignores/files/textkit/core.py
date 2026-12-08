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


def truncate(text, width):
    """Shorten text to at most width characters without cutting a word; a cut ends in '...'."""
    if len(text) <= width:
        return text
    kept = ""
    for word in text.split():
        longer = f"{kept} {word}" if kept else word
        if len(longer) + 3 > width:
            break
        kept = longer
    return kept + "..."
