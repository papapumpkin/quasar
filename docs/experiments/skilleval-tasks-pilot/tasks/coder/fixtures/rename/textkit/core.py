"""Small text helpers for the newsletter tools."""
import re
import unicodedata


def squeeze(text):
    """Collapse every run of whitespace to one space and trim the ends."""
    return " ".join(text.split())


def make_slug(text):
    """Turn a title into a URL slug: lowercase words joined by hyphens."""
    # Accents are dropped by decomposing each letter and keeping its ASCII part.
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")
