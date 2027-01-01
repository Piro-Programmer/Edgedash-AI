"""Each source is tested against the response shape its real API returns."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import edgedash.sources._company_feeds as feeds
import edgedash.sources.himalayas as himalayas
from edgedash.config import Config
from edgedash.sources._common import is_relevant, to_text, to_utc_iso
from edgedash.sources.ashby import AshbySource
from edgedash.sources.base import validate_row
from edgedash.sources.greenhouse import GreenhouseSource
from edgedash.sources.http import SourceError
from edgedash.sources.lever import LeverSource

NOW = datetime.now(timezone.utc)
RECENT = NOW - timedelta(days=2)
OLD = NOW - timedelta(days=90)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)


def _config(**overrides) -> Config:
    values = dict(
        target_role="Software Developer", target_city="India", keywords=["SQL"],
        my_skills=["Python", "React"], experience_years=3, db_path=":memory:", min_fit_score=0,
        company_feeds={p: {"acme": "Acme"} for p in ("greenhouse", "lever", "ashby")},
        fetch_max_pages=3,
    )
    return Config(**{**values, **overrides})


def _gh(job_id: int, title: str, place: str, when: datetime, content: str = "") -> dict:
    return {"id": job_id, "title": title, "location": {"name": place},
            "absolute_url": f"https://gh/{job_id}", "first_published": when.isoformat(),
            "content": content or "&lt;p&gt;Python &amp;amp; SQL&lt;/p&gt;"}


def test_greenhouse_keeps_recent_relevant_india_jobs_newest_first(monkeypatch):
    jobs = [
        _gh(1, "Backend Engineer", "Pune, India", NOW - timedelta(days=9)),
        _gh(2, "Python Engineer", "Bengaluru", RECENT),
        _gh(3, "Python Engineer", "Berlin", RECENT),
        _gh(4, "Python Engineer", "Mumbai", OLD),
        _gh(5, "Legal Counsel", "Delhi", RECENT, "&lt;p&gt;Contracts. Some SQL.&lt;/p&gt;"),
    ]
    monkeypatch.setattr(feeds, "get_json", lambda url, params=None: {"jobs": jobs})
    rows = GreenhouseSource().fetch(_config())
    assert [r["external_id"] for r in rows] == ["2", "1"]
    assert rows[0]["company"] == "Acme"
    assert rows[0]["description"] == "Python & SQL"
    for row in rows:
        validate_row(row, "greenhouse")


def test_lever_includes_requirements_and_every_location(monkeypatch):
    job = {"id": "a1", "text": "Developer", "createdAt": int(RECENT.timestamp() * 1000),
           "categories": {"location": "multiple", "allLocations": ["Singapore", "Gurugram"]},
           "workplaceType": "hybrid", "hostedUrl": "https://lv/a1", "description": "<div>Intro</div>",
           "lists": [{"text": "You need", "content": "<li>Python</li><li>React</li>"}]}
    monkeypatch.setattr(feeds, "get_json", lambda url, params=None: [job])
    [row] = LeverSource().fetch(_config())
    assert row["location"] == "Singapore, Gurugram"
    assert row["description"] == "Intro\nYou need\n- Python\n- React"
    assert row["posted_at"].endswith("+00:00")


def test_ashby_skips_unlisted_and_marks_remote(monkeypatch):
    base = {"title": "Software Engineer", "location": "India", "isRemote": True,
            "publishedAt": RECENT.isoformat(), "descriptionHtml": "<p>x</p>"}
    jobs = [{**base, "id": "1", "jobUrl": "https://ab/1", "isListed": True},
            {**base, "id": "2", "jobUrl": "https://ab/2", "isListed": False}]
    monkeypatch.setattr(feeds, "get_json", lambda url, params=None: {"jobs": jobs})
    [row] = AshbySource().fetch(_config())
    assert row["external_id"] == "1"
    assert row["location"] == "Remote - India"


def test_one_broken_board_does_not_hide_the_others(monkeypatch):
    def get_json(url, params=None):
        if "broken" in url:
            raise SourceError("404")
        return {"jobs": [_gh(1, "Python Engineer", "Pune", RECENT)]}

    monkeypatch.setattr(feeds, "get_json", get_json)
    config = _config(company_feeds={"greenhouse": {"broken": "Broken", "acme": "Acme"}})
    assert len(GreenhouseSource().fetch(config)) == 1
    with pytest.raises(SourceError):
        GreenhouseSource().fetch(_config(company_feeds={"greenhouse": {"broken": "Broken"}}))


def _him(slug: str, places: list[str], when: datetime = RECENT, **extra) -> dict:
    return {"guid": slug, "title": "Python Developer", "companyName": "Remote Co",
            "locationRestrictions": places, "description": "<p>Python</p>",
            "pubDate": int(when.timestamp()), "expiryDate": int((NOW + timedelta(days=9)).timestamp()),
            "applicationLink": f"https://himalayas.app/{slug}?utm_source=api", **extra}


def test_himalayas_keeps_only_open_jobs_for_india_and_the_exact_apply_link(monkeypatch):
    jobs = [
        _him("keep", ["Nepal", "India"]), _him("no-country", []), _him("us", ["United States"]),
        _him("expired", ["India"], expiryDate=int(OLD.timestamp())),
        _him("direct", ["India"], companyName="ACME"),
    ]
    asked: list[dict] = []
    monkeypatch.setattr(himalayas, "get_json",
                        lambda url, params: asked.append(params) or {"jobs": jobs, "limit": 20})
    [row] = himalayas.HimalayasSource().fetch(_config())
    assert row["url"] == "https://himalayas.app/keep?utm_source=api"
    assert row["location"] == "Remote - India"
    assert [p["q"] for p in asked] == ["software developer", "python", "react"]
    assert {p["country"] for p in asked} == {"india"}


def test_himalayas_stops_paging_at_the_age_limit(monkeypatch):
    pages: list[int] = []

    def get_json(url, params):
        pages.append(params["page"])
        when = RECENT if params["page"] == 1 else OLD
        return {"jobs": [_him(f"{params['page']}-{i}", ["India"], when) for i in range(20)], "limit": 20}

    monkeypatch.setattr(himalayas, "get_json", get_json)
    himalayas.HimalayasSource().fetch(_config(my_skills=[]))
    assert pages == [1, 2]


def test_timestamps_become_utc():
    assert to_utc_iso("2026-12-16T11:10:34-05:00") == "2026-12-16T16:10:34+00:00"
    assert to_utc_iso(1798802302) == to_utc_iso(1798802302000)
    assert to_utc_iso(None) is None


def test_to_text_handles_plain_and_empty_input():
    assert to_text("a < b and c") == "a < b and c"
    assert to_text("<p> </p>") is None


def test_relevance_matches_whole_words():
    config = _config(my_skills=["Java"], keywords=["SQL"])
    assert is_relevant({"title": "Java Lead", "description": ""}, config)
    assert not is_relevant({"title": "Editor", "description": "javascript and sqlite"}, config)
