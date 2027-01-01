"""
_common.py — helpers shared by the job sources.

The leading underscore keeps the Fetcher's auto-loader from treating this as a
source. No network here; HTTP lives in http.py.
"""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any

from edgedash.active import active_filter
from edgedash.config import Config
from edgedash.places import country_of, matches_place

REQUEST_DELAY = 1.0     # seconds between requests to one source (rule 14)

_BLOCK_TAGS = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "tr"}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _BLOCK_TAGS:
            self.parts.append("\n- " if tag == "li" else "\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def to_text(markup: str | None) -> str | None:
    """Plain text from HTML, including HTML that was escaped once more."""
    if not markup:
        return None
    if "&lt;" in markup and "<" not in markup:
        markup = html.unescape(markup)
    parser = _TextExtractor()
    parser.feed(markup)
    parser.close()
    lines = (re.sub(r"\s+", " ", line).strip() for line in "".join(parser.parts).split("\n"))
    return "\n".join(line for line in lines if line and line != "-") or None


def to_utc_iso(value: str | int | float | None) -> str | None:
    """Normalise an epoch (seconds or milliseconds) or ISO string to UTC ISO.

    storage compares timestamps as text, so every source must emit UTC.
    """
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        seconds = value / 1000 if value > 1e11 else value
        return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def _in_target(row: dict[str, Any], target: str) -> bool:
    location = row.get("location") or ""
    if matches_place(location, target):
        return True
    return "remote" in location.lower() and matches_place(location, country_of(target))


def _mentions(text: str, term: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(term.lower())}(?!\w)", text) is not None


def is_relevant(row: dict[str, Any], config: Config) -> bool:
    """A role word or skill in the title, or two different ones in the text.

    One mention in the description is not enough: nearly every corporate job
    ad says "security" or "SQL" somewhere.
    """
    terms = {t.strip().lower() for t in config.keywords + config.my_skills if t.strip()}
    role_words = {w for w in config.target_role.lower().split() if len(w) > 3}
    if not terms and not role_words:
        return True
    title = (row.get("title") or "").lower()
    if any(_mentions(title, t) for t in terms | role_words):
        return True
    body = (row.get("description") or "").lower()
    return sum(_mentions(body, t) for t in terms) >= 2


def select_rows(rows: list[dict[str, Any]], config: Config) -> list[dict[str, Any]]:
    """Keep recent, relevant rows in the target place, newest first."""
    since = active_filter(config)["since"]
    kept = []
    for row in rows:
        if row["posted_at"] and row["posted_at"] < since:
            continue
        if not _in_target(row, config.target_city):
            continue
        row["description"] = to_text(row["description"])
        if is_relevant(row, config):
            kept.append(row)
    return sorted(kept, key=lambda r: r["posted_at"] or "", reverse=True)
