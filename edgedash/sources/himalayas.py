"""
himalayas.py — remote jobs that are open to people in the target country.

API docs: https://himalayas.app/api (public, no key)
Terms: keep applicationLink unchanged as the apply link, and show a visible
link to himalayas.app wherever the jobs are displayed (see views/).
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from edgedash.active import active_filter
from edgedash.config import Config
from edgedash.places import country_of, matches_place
from edgedash.sources._common import REQUEST_DELAY, select_rows, to_utc_iso
from edgedash.sources.base import register
from edgedash.sources.http import SourceError, get_json

_API_URL = "https://himalayas.app/jobs/api/search"


def _normalise(job: dict[str, Any], place: str) -> dict[str, Any] | None:
    """Map one job, or None if it is not explicitly open to *place*."""
    allowed = [c for c in job.get("locationRestrictions") or [] if matches_place(c, place)]
    if not allowed:
        return None
    return {
        "source": "himalayas",
        "external_id": job.get("guid") or None,
        "title": job.get("title") or None,
        "company": job.get("companyName") or None,
        "location": f"Remote - {allowed[0]}",
        "url": job.get("applicationLink") or None,
        "description": job.get("description") or None,
        "posted_at": to_utc_iso(job.get("pubDate")),
        "raw": job,
    }


@register
class HimalayasSource:
    name: str = "himalayas"

    def _search(self, query: str, place: str, config: Config) -> list[dict[str, Any]]:
        """Newest-first results for one query, stopping at the age limit."""
        since = active_filter(config)["since"]
        found: list[dict[str, Any]] = []
        for page in range(1, config.fetch_max_pages + 1):
            time.sleep(REQUEST_DELAY)
            payload = get_json(_API_URL, params={
                "q": query, "country": place, "sort": "recent", "page": page,
            })
            jobs = payload.get("jobs") or []
            found.extend(jobs)
            oldest = to_utc_iso(jobs[-1].get("pubDate")) if jobs else None
            if len(jobs) < (payload.get("limit") or 20) or (oldest and oldest < since):
                break
        return found

    def fetch(self, config: Config) -> list[dict[str, Any]]:
        place = country_of(config.target_city) or config.target_city
        queries = list(dict.fromkeys(
            q.strip().lower() for q in [config.target_role, *config.my_skills] if q.strip()
        ))
        jobs: dict[str, dict[str, Any]] = {}
        failures = 0
        for query in queries:
            try:
                for job in self._search(query, place, config):
                    jobs[job.get("guid") or job.get("applicationLink")] = job
            except SourceError as exc:
                failures += 1
                print(f"  [himalayas] search '{query}' failed: {exc}")
        if queries and failures == len(queries):
            raise SourceError(f"all {failures} himalayas searches failed")

        # Employers read directly from their own feed would show up twice.
        direct = {name.lower() for feed in config.company_feeds.values() for name in feed.values()}
        now = datetime.now(timezone.utc).timestamp()
        rows = [
            row for job in jobs.values()
            if (job.get("expiryDate") or now) >= now
            and (job.get("companyName") or "").lower() not in direct
            and (row := _normalise(job, place))
        ]
        kept = select_rows(rows, config)
        print(f"  [himalayas] {len(queries)} searches, {len(jobs)} jobs, "
              f"{len(kept)} recent matches open to {place.title()}.")
        return kept
