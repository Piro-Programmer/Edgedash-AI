"""Old listings and listings from disabled sources stay stored but unused."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import edgedash.storage as storage
from edgedash.active import active_filter
from edgedash.config import Config, load_config
from edgedash.scoring import score_listing
from edgedash.state import read_state

NOW = datetime.now(timezone.utc)


def _config(db: str, **overrides) -> Config:
    return Config(target_role="Dev", target_city="India", keywords=[], my_skills=["python"],
                  experience_years=1, db_path=db, min_fit_score=0,
                  **{"sources": ["new"], **overrides})


@pytest.fixture
def db(tmp_path) -> str:
    path = str(tmp_path / "active.db")
    storage.init_db(path)

    def row(key: str, source: str, days: int | None) -> dict:
        posted = None if days is None else (NOW - timedelta(days=days)).isoformat()
        return {"id": key, "source": source, "url": f"https://x/{key}", "title": key,
                "company": key, "location": "Pune", "description": key, "posted_at": posted}

    storage.upsert_listings(path, [
        row("week", "new", 7), row("today", "new", 0), row("stale", "new", 45),
        row("europe", "arbeitnow", 1), row("undated", "new", None),
    ])
    return path


def test_scoring_queue_is_newest_first_and_active_only(db):
    config = _config(db)
    queue = [r["id"] for r in storage.get_unscored_listings(db, 10, **active_filter(config))]
    assert queue == ["undated", "today", "week"]
    assert storage.count_unscored(db, **active_filter(config)) == 3
    assert storage.count_unscored(db) == 5     # nothing was deleted


def test_shown_listings_and_counts_are_active_only(db):
    for key in ("week", "stale", "europe"):
        storage.write_score(db, key, 80, "r", {})
    active = active_filter(_config(db))
    assert [r["id"] for r in storage.get_listings(db, min_score=60, **active)] == ["week"]
    assert [r["id"] for r in storage.get_scored_listings_with_cache(db, **active)] == ["week"]
    counts = storage.get_listing_counts(db, **active)
    assert (counts["total"], counts["scored"]) == (3, 1)
    assert {c["company"] for c in storage.get_companies_hiring(db, 30, sources=("new",))} == {"week", "today"}


def test_switching_sources_fetches_straight_away(db):
    assert read_state(_config(db), NOW).hours_since_fetch is not None
    assert read_state(_config(db, sources=["brand-new"]), NOW).hours_since_fetch is None


def test_no_enabled_sources_matches_nothing(db):
    assert storage.count_unscored(db, sources=()) == 0


def test_mock_listings_stay_active_in_offline_mode(db):
    assert "mock" in active_filter(_config(db, use_mock_fetcher=True))["sources"]


def test_remote_scores_full_marks_only_when_open_to_the_target(db):
    config = _config(db)
    facts = {"remote_ok": True}
    berlin = score_listing({"location": "Berlin"}, facts, config)
    india = score_listing({"location": "Remote - India"}, facts, config)
    assert berlin["components"]["location_fit"] == 0.5
    assert "may not be open to India" in berlin["reason"]
    assert india["components"]["location_fit"] == 1.0


def test_shipped_config_enables_only_sources_that_exist():
    from edgedash.agents.fetcher import _ensure_sources_loaded
    from edgedash.sources.base import SOURCES

    config = load_config(Path(__file__).resolve().parent.parent)
    _ensure_sources_loaded()
    assert set(config.sources) <= set(SOURCES)
    assert set(config.company_feeds) <= set(config.sources)
