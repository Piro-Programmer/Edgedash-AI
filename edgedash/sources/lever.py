"""
lever.py — employers whose careers page runs on Lever.

API docs: https://github.com/lever/postings-api (public, no key)
"""

from __future__ import annotations

from typing import Any

from edgedash.sources._common import to_utc_iso
from edgedash.sources._company_feeds import CompanyFeedSource
from edgedash.sources.base import register


def _description(job: dict[str, Any]) -> str | None:
    # The requirements live in "lists", not in "description".
    parts = [job.get("description") or ""]
    for section in job.get("lists") or []:
        parts.append(f"<h3>{section.get('text') or ''}</h3>{section.get('content') or ''}")
    parts.append(job.get("additional") or "")
    return "\n".join(p for p in parts if p) or None


@register
class LeverSource(CompanyFeedSource):
    name = "lever"
    url = "https://api.lever.co/v0/postings/{board}"
    params = {"mode": "json"}

    def jobs(self, payload: Any) -> list[dict[str, Any]]:
        return payload or []

    def normalise(self, job: dict[str, Any], company: str) -> dict[str, Any]:
        categories = job.get("categories") or {}
        places = categories.get("allLocations") or [categories.get("location")]
        location = ", ".join(p for p in places if p)
        if job.get("workplaceType") == "remote" and "remote" not in location.lower():
            location = f"Remote - {location}" if location else "Remote"
        return {
            "source": self.name,
            "external_id": str(job["id"]),
            "title": job.get("text") or None,
            "company": company,
            "location": location or None,
            "url": job.get("hostedUrl") or None,
            "description": _description(job),
            "posted_at": to_utc_iso(job.get("createdAt")),
            "raw": job,
        }
