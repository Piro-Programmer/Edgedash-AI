"""
greenhouse.py — employers whose careers page runs on Greenhouse.

API docs: https://developers.greenhouse.io/job-board.html (public, no key)
"""

from __future__ import annotations

from typing import Any

from edgedash.sources._common import to_utc_iso
from edgedash.sources._company_feeds import CompanyFeedSource
from edgedash.sources.base import register


@register
class GreenhouseSource(CompanyFeedSource):
    name = "greenhouse"
    url = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs"
    params = {"content": "true"}

    def normalise(self, job: dict[str, Any], company: str) -> dict[str, Any]:
        return {
            "source": self.name,
            "external_id": str(job["id"]),
            "title": job.get("title") or None,
            "company": company,
            "location": (job.get("location") or {}).get("name") or None,
            "url": job.get("absolute_url") or None,
            "description": job.get("content") or None,
            "posted_at": to_utc_iso(job.get("first_published") or job.get("updated_at")),
            "raw": job,
        }
