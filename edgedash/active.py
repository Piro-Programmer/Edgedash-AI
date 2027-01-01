"""
active.py — which stored listings are still worth scoring and showing.

A listing is active when its source is still enabled in config.yaml and it was
posted within listing_max_age_days. Nothing is deleted: inactive rows stay in
the database and simply drop out of the queries that use this filter.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from edgedash.config import Config


def active_sources(config: Config) -> tuple[str, ...]:
    extra = ("mock",) if config.use_mock_fetcher else ()
    return tuple(config.sources) + extra


def active_filter(config: Config, now: datetime | None = None) -> dict[str, Any]:
    """Keyword arguments for the storage queries that accept sources/since.

    The cutoff is rounded down to midnight UTC so it is stable for a whole day
    and can be used as a cache key.
    """
    today = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    midnight = today.replace(hour=0, minute=0, second=0, microsecond=0)
    since = midnight - timedelta(days=config.listing_max_age_days)
    return {"sources": active_sources(config), "since": since.isoformat()}
