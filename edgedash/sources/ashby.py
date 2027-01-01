"""
ashby.py — employers whose careers page runs on Ashby.

API docs: https://developers.ashbyhq.com/docs/public-job-posting-api (public, no key)
"""

from __future__ import annotations

from typing import Any

from edgedash.sources._common import to_utc_iso
from edgedash.sources._company_feeds import CompanyFeedSource
from edgedash.sources.base import register


@register
class AshbySource(CompanyFeedSource):
    name = "ashby"
    url = "https://api.ashbyhq.com/posting-api/job-board/{board}"

    def jobs(self, payload: Any) -> list[dict[str, Any]]:
        return [j for j in payload.get("jobs") or [] if j.get("isListed", True)]

    def normalise(self, job: dict[str, Any], company: str) -> dict[str, Any]:
        places = [job.get("location")]
        places += [s.get("location") for s in job.get("secondaryLocations") or []]
        location = ", ".join(p for p in places if p)
        if job.get("isRemote") and "remote" not in location.lower():
            location = f"Remote - {location}" if location else "Remote"
        return {
            "source": self.name,
            "external_id": str(job["id"]),
            "title": job.get("title") or None,
            "company": company,
            "location": location or None,
            "url": job.get("jobUrl") or None,
            "description": job.get("descriptionHtml") or job.get("descriptionPlain") or None,
            "posted_at": to_utc_iso(job.get("publishedAt")),
            "raw": job,
        }
