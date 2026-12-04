import datetime


def parse_date_legacy(text):
    """Parse YYYY-MM-DD by hand."""
    parts = text.strip().split("-")
    if len(parts) != 3:
        raise ValueError(f"not a date: {text!r}")
    year, month, day = (int(p) for p in parts)
    return datetime.date(year, month, day)
