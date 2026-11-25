"""Stream IDs and file names: ``YYYYMMDD_<title-slug>``, generated, never typed by hand."""

from __future__ import annotations

import datetime as dt
import re
import unicodedata

SLUG_MAX = 50


def slugify(title: str, max_len: int = SLUG_MAX) -> str:
    """ASCII-fold, lowercase, drop ' , . and turn every other non-alphanumeric run into '-'.

    The result is cut to ``max_len`` characters at a word boundary.
    ``5,000 SUBSCRIBER SPECIAL PT. 1 (FULL STREAM)`` -> ``5000-subscriber-special-pt-1-full-stream``.
    """
    s = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[',.]", "", s.lower())
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    if len(s) > max_len:
        head = s[: max_len + 1]
        s = head.rsplit("-", 1)[0] if "-" in head else s[:max_len]
    return s


def stream_id(date: dt.date, title: str) -> str:
    """``2025-03-10`` + ``WE OUTSIDE`` -> ``20250310_we-outside``."""
    slug = slugify(title)
    return f"{date:%Y%m%d}_{slug}" if slug else f"{date:%Y%m%d}"
