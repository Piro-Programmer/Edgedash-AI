"""
places.py — decides whether a listing's location is inside the target place.

Pure functions, reference data only. The user's own target lives in config.yaml;
this module just knows that Pune is in India and Bangalore is Bengaluru.

Matching is on whole words, so "Indiana" is not "India".
"""

from __future__ import annotations

import re

# Old or alternative spelling -> the spelling used below.
_ALIASES: dict[str, str] = {
    "bangalore": "bengaluru",
    "bombay": "mumbai",
    "calcutta": "kolkata",
    "gurgaon": "gurugram",
    "madras": "chennai",
    "cochin": "kochi",
    "trivandrum": "thiruvananthapuram",
    "vizag": "visakhapatnam",
}

_COUNTRIES: dict[str, tuple[str, ...]] = {
    "india": (
        "bengaluru", "mumbai", "navi mumbai", "pune", "hyderabad", "chennai",
        "delhi", "gurugram", "noida", "kolkata", "ahmedabad", "jaipur", "kochi",
        "coimbatore", "indore", "chandigarh", "mohali", "lucknow", "nagpur",
        "bhubaneswar", "thiruvananthapuram", "visakhapatnam", "vadodara",
        "mysuru", "karnataka", "maharashtra", "telangana", "tamil nadu",
        "haryana", "uttar pradesh", "gujarat", "kerala", "west bengal",
    ),
}

_OPEN_TO_ALL = ("worldwide", "anywhere", "global")


def _canonical(place: str | None) -> str:
    text = (place or "").lower()
    for old, new in _ALIASES.items():
        text = re.sub(rf"\b{old}\b", new, text)
    return text.strip()


def _has(text: str, place: str) -> bool:
    return re.search(rf"\b{re.escape(place)}\b", text) is not None


def country_of(place: str | None) -> str | None:
    """Return the known country *place* is in, or None."""
    text = _canonical(place)
    for country, parts in _COUNTRIES.items():
        if _has(text, country) or any(_has(text, part) for part in parts):
            return country
    return None


def matches_place(location: str | None, target: str | None) -> bool:
    """True if *location* is in *target*, which may be a city or a country."""
    text = _canonical(location)
    wanted = _canonical(target).split(",")[0].strip()
    if not text or not wanted:
        return False
    if _has(text, wanted):
        return True
    return any(_has(text, part) for part in _COUNTRIES.get(wanted, ()))


def remote_open_to(location: str | None, target: str | None) -> bool:
    """True if a remote job at *location* can be done from *target*.

    A location that names no place at all ("Remote", blank) is taken as open.
    """
    text = _canonical(location)
    bare = re.sub(r"\b(remote|unspecified)\b|[^a-z]", "", text)
    if not bare or not _canonical(target) or _canonical(target) == "remote":
        return True
    if any(_has(text, word) for word in _OPEN_TO_ALL):
        return True
    return matches_place(text, target) or matches_place(text, country_of(target))
