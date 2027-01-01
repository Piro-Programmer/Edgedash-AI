"""
storage.py — the ONLY module permitted to import sqlite3 or psycopg2.

Exposes a thin interface over the database. Supports both local SQLite
and hosted Postgres (read from DATABASE_URL).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Generator, Sequence
from dotenv import load_dotenv

# Load the repo's own .env explicitly. A bare load_dotenv() walks up from the
# caller's directory and can silently pick up an unrelated parent project's
# .env — which is how a test run ends up pointed at production Postgres.
load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)

# An empty string counts as "set" here, which is how tests opt out of Postgres.
_POSTGRES_URL = os.environ.get("DATABASE_URL") or None

if _POSTGRES_URL:
    print("[storage] backend: postgres")
    import psycopg2
    from psycopg2.extras import RealDictCursor
else:
    print("[storage] backend: sqlite  (set DATABASE_URL to use Postgres)")
    import sqlite3

# ---------------------------------------------------------------------------
# Schema DDL Helpers
# ---------------------------------------------------------------------------

def _ddl_listings() -> str:
    return """
CREATE TABLE IF NOT EXISTS listings (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    company     TEXT NOT NULL,
    location    TEXT NOT NULL,
    url         TEXT NOT NULL,
    description TEXT,
    source      TEXT NOT NULL,
    posted_at   TEXT,
    fetched_at  TEXT NOT NULL,
    fit_score   INTEGER,
    fit_reason  TEXT,
    scored_at   TEXT
)
"""

def _ddl_skill_gaps() -> str:
    return """
CREATE TABLE IF NOT EXISTS skill_gaps (
    skill       TEXT PRIMARY KEY,
    frequency   INTEGER NOT NULL DEFAULT 1,
    last_seen   TEXT NOT NULL
)
"""

def _ddl_cycle_log() -> str:
    pk = "SERIAL PRIMARY KEY" if _POSTGRES_URL else "INTEGER PRIMARY KEY AUTOINCREMENT"
    return f"""
CREATE TABLE IF NOT EXISTS cycle_log (
    id              {pk},
    agent           TEXT NOT NULL,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    records_touched INTEGER NOT NULL DEFAULT 0,
    status          TEXT NOT NULL,
    notes           TEXT
)
"""

def _ddl_extraction_cache() -> str:
    return """
CREATE TABLE IF NOT EXISTS extraction_cache (
    description_hash TEXT PRIMARY KEY,
    result_json      TEXT NOT NULL,
    cached_at        TEXT NOT NULL
)
"""

def _ddl_skill_gap_snapshots() -> str:
    pk = "SERIAL PRIMARY KEY" if _POSTGRES_URL else "INTEGER PRIMARY KEY AUTOINCREMENT"
    return f"""
CREATE TABLE IF NOT EXISTS skill_gap_snapshots (
    id               {pk},
    run_id           TEXT NOT NULL,
    computed_at      TEXT NOT NULL,
    skill            TEXT NOT NULL,
    listings_blocked INTEGER NOT NULL,
    opportunity_cost REAL NOT NULL,
    mean_score       REAL NOT NULL,
    top_score        INTEGER NOT NULL,
    example_ids      TEXT NOT NULL,
    also_nice_to_have INTEGER NOT NULL DEFAULT 0,
    sample_size      INTEGER NOT NULL,
    low_confidence   INTEGER NOT NULL DEFAULT 0
)
"""

def _ddl_query_log() -> str:
    pk = "SERIAL PRIMARY KEY" if _POSTGRES_URL else "INTEGER PRIMARY KEY AUTOINCREMENT"
    return f"""
CREATE TABLE IF NOT EXISTS query_log (
    id          {pk},
    question    TEXT NOT NULL,
    tool_used   TEXT,
    params      TEXT,
    answerable  INTEGER NOT NULL,
    duration_s  REAL NOT NULL,
    timestamp   TEXT NOT NULL
)
"""

def _ddl_users() -> str:
    return """
CREATE TABLE IF NOT EXISTS users (
    id            TEXT PRIMARY KEY,
    email         TEXT,
    name          TEXT,
    password_hash TEXT,
    created_at    TEXT NOT NULL,
    last_login_at TEXT NOT NULL
)
"""

def _ddl_user_profiles() -> str:
    return """
CREATE TABLE IF NOT EXISTS user_profiles (
    user_id          TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    my_skills        TEXT NOT NULL,
    target_role      TEXT,
    target_city      TEXT,
    target_seniority TEXT,
    weights          TEXT NOT NULL,
    min_fit_score    INTEGER NOT NULL,
    updated_at       TEXT NOT NULL
)
"""

def _ddl_tracked_jobs() -> str:
    return """
CREATE TABLE IF NOT EXISTS tracked_jobs (
    user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    listing_id  TEXT NOT NULL,
    status      TEXT NOT NULL,
    notes       TEXT,
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (user_id, listing_id)
)
"""

# ---------------------------------------------------------------------------
# Connection helper
# ---------------------------------------------------------------------------

class _CursorWrapper:
    """Wraps either sqlite3 or psycopg2 cursor to provide a unified interface."""
    def __init__(self, cursor, is_postgres=False):
        self._cursor = cursor
        self.is_postgres = is_postgres

    def _translate_sql(self, sql: str, params: Any = None) -> str:
        """Rewrite SQLite placeholders to psycopg2 ones.

        The placeholder style is chosen from the *params* type rather than by
        running both substitutions blindly: a query never mixes the two, and
        rewriting ``:name`` inside a query that uses ``?`` would corrupt any
        literal colon (e.g. a ``::`` cast or an ISO timestamp).
        """
        if not self.is_postgres:
            return sql

        if isinstance(params, dict):
            # Named style:  :name  ->  %(name)s   (already-native %(name)s is left alone)
            return re.sub(r'(?<![:\w]):(\w+)', r'%(\1)s', sql)

        # Positional style:  ?  ->  %s
        return re.sub(r'\?(?![\w:])', '%s', sql)

    def execute(self, sql: str, params: Any = None):
        sql = self._translate_sql(sql, params)
        if params is not None:
            self._cursor.execute(sql, params)
        else:
            self._cursor.execute(sql)
        return self

    def executemany(self, sql: str, params: list[Any]):
        sample = params[0] if params else None
        sql = self._translate_sql(sql, sample)
        self._cursor.executemany(sql, params)
        return self

    def fetchone(self):
        row = self._cursor.fetchone()
        if not row:
            return None
        return dict(row)

    def fetchall(self):
        return [dict(r) for r in self._cursor.fetchall()]

    def fetchval(self, default: Any = None) -> Any:
        """Return the first column of the first row, or *default*.

        Both backends hand back mappings here (sqlite3.Row and psycopg2's
        RealDictCursor), so positional indexing such as ``fetchone()[0]``
        raises KeyError. Aggregate queries must go through this helper.
        """
        row = self.fetchone()
        if not row:
            return default
        values = list(row.values())
        return values[0] if values else default


@contextmanager
def _connect(path: str) -> Generator[_CursorWrapper, None, None]:
    if _POSTGRES_URL:
        conn = psycopg2.connect(_POSTGRES_URL)
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        wrapper = _CursorWrapper(cursor, is_postgres=True)
    else:
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        wrapper = _CursorWrapper(cursor, is_postgres=False)

    try:
        yield wrapper
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        if not _POSTGRES_URL:
            cursor.close()
        else:
            cursor.close()
        conn.close()

# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

def init_db(path: str) -> None:
    """Create all tables if they do not already exist."""
    with _connect(path) as conn:
        conn.execute(_ddl_listings())
        conn.execute(_ddl_skill_gaps())
        conn.execute(_ddl_cycle_log())
        conn.execute(_ddl_extraction_cache())
        conn.execute(_ddl_skill_gap_snapshots())
        conn.execute(_ddl_query_log())
        conn.execute(_ddl_users())
        conn.execute(_ddl_user_profiles())
        conn.execute(_ddl_tracked_jobs())

        # We handle scored_at natively in DDL now, but for old SQLite:
        if not _POSTGRES_URL:
            _add_column_if_missing(conn, "listings", "scored_at", "TEXT")
            _add_column_if_missing(conn, "users", "password_hash", "TEXT")
        else:
            # users first shipped without password_hash (the short-lived
            # Google sign-in build), so existing tables need the column added.
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS password_hash TEXT")
        # One account per email, case-insensitively. NULL emails don't collide.
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS users_email_lower_idx ON users (lower(email))"
        )

def _add_column_if_missing(
    conn: _CursorWrapper,
    table: str,
    column: str,
    col_type: str,
) -> None:
    """ALTER TABLE … ADD COLUMN only when the column does not yet exist."""
    existing = {
        row["name"]
        for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
    }
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}")

def make_listing_id(source: str, url: str) -> str:
    raw = f"{source}::{url}".encode()
    return hashlib.sha256(raw).hexdigest()

def upsert_listings(path: str, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0

    if _POSTGRES_URL:
        sql = """
            INSERT INTO listings
                (id, title, company, location, url, description,
                 source, posted_at, fetched_at, fit_score, fit_reason)
            VALUES
                (%(id)s, %(title)s, %(company)s, %(location)s, %(url)s, %(description)s,
                 %(source)s, %(posted_at)s, %(fetched_at)s, %(fit_score)s, %(fit_reason)s)
            ON CONFLICT (id) DO NOTHING
        """
    else:
        sql = """
            INSERT OR IGNORE INTO listings
                (id, title, company, location, url, description,
                 source, posted_at, fetched_at, fit_score, fit_reason)
            VALUES
                (:id, :title, :company, :location, :url, :description,
                 :source, :posted_at, :fetched_at, :fit_score, :fit_reason)
        """
        
    now = _utcnow()
    prepped: list[dict[str, Any]] = []
    for row in rows:
        entry = dict(row)
        entry.setdefault("id", make_listing_id(entry["source"], entry["url"]))
        entry.setdefault("fetched_at", now)
        entry.setdefault("fit_score", None)
        entry.setdefault("fit_reason", None)

        # title/company/location/url are NOT NULL in the schema, but sources
        # are required to emit None for missing values. One such row used to
        # abort the whole executemany and lose the entire fetch batch.
        if not entry.get("url"):
            continue
        for col, fallback in (
            ("title", "Untitled"),
            ("company", "Unknown"),
            ("location", "Unspecified"),
        ):
            if not entry.get(col):
                entry[col] = fallback

        prepped.append(entry)

    if not prepped:
        return 0

    with _connect(path) as conn:
        before = _row_count(conn, "listings")
        conn.executemany(sql, prepped)
        after = _row_count(conn, "listings")

    return after - before


def _active_where(
    sources: Sequence[str] | None, since: str | None
) -> tuple[str, list[Any]]:
    """SQL to append to a WHERE clause, plus its parameters.

    Both filters are optional; see edgedash.active for what callers pass.
    """
    sql, params = "", []
    if sources is not None:
        marks = ",".join("?" * len(sources)) or "NULL"
        sql += f" AND source IN ({marks})"
        params.extend(sources)
    if since is not None:
        sql += " AND COALESCE(posted_at, fetched_at) >= ?"
        params.append(since)
    return sql, params


def count_unscored(
    path: str, sources: Sequence[str] | None = None, since: str | None = None
) -> int:
    where, params = _active_where(sources, since)
    sql = f"SELECT COUNT(*) FROM listings WHERE fit_score IS NULL{where}"
    with _connect(path) as conn:
        return conn.execute(sql, params).fetchval(0)


def last_fetch_time(path: str, sources: Sequence[str] | None = None) -> str | None:
    where, params = _active_where(sources, None)
    sql = f"SELECT MAX(fetched_at) FROM listings WHERE 1 = 1{where}"
    with _connect(path) as conn:
        return conn.execute(sql, params).fetchval()


def log_cycle(
    path: str,
    agent: str,
    started_at: str,
    finished_at: str,
    records_touched: int,
    status: str,
    notes: str | None = None,
) -> None:
    sql = """
        INSERT INTO cycle_log
            (agent, started_at, finished_at, records_touched, status, notes)
        VALUES (?, ?, ?, ?, ?, ?)
    """
    with _connect(path) as conn:
        conn.execute(sql, (agent, started_at, finished_at,
                           records_touched, status, notes))


def get_listings(
    path: str,
    limit: int = 100,
    min_score: int | None = None,
    sources: Sequence[str] | None = None,
    since: str | None = None,
) -> list[dict[str, Any]]:
    where, extra = _active_where(sources, since)
    if min_score is not None:
        sql = f"""
            SELECT * FROM listings
            WHERE fit_score >= ?{where}
            ORDER BY fit_score DESC
            LIMIT ?
        """
        params: list = [min_score, *extra, limit]
    else:
        # Postgres sorts NULLs FIRST on DESC while SQLite sorts them last, so
        # an unqualified ORDER BY would fill the whole limit with unscored
        # rows on the hosted backend. The IS NULL key makes it portable.
        sql = (
            f"SELECT * FROM listings WHERE 1 = 1{where} "
            "ORDER BY (fit_score IS NULL), fit_score DESC "
            "LIMIT ?"
        )
        params = [*extra, limit]

    with _connect(path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return rows


def get_companies_hiring(
    path: str, days: int, sources: Sequence[str] | None = None
) -> list[dict[str, Any]]:
    where, extra = _active_where(sources, None)
    # posted_at is stored as an ISO-8601 UTC string, so the cutoff is computed
    # in Python and compared lexicographically. SQLite's datetime('now', ...)
    # has no Postgres equivalent, and casting TEXT to timestamptz there fails
    # with "operator does not exist: text >= timestamp with time zone".
    sql = f"""
        SELECT company, COUNT(*) as count
        FROM listings
        WHERE posted_at >= ?{where}
        GROUP BY company
        ORDER BY count DESC
    """
    with _connect(path) as conn:
        rows = conn.execute(sql, [_days_ago_iso(days), *extra]).fetchall()
    return rows


def write_score(
    path: str,
    listing_id: str,
    score: int,
    reason: str,
    components: dict[str, Any],
) -> None:
    sql = """
        UPDATE listings
        SET fit_score  = ?,
            fit_reason = ?,
            scored_at  = ?
        WHERE id = ?
    """
    with _connect(path) as conn:
        conn.execute(sql, (score, reason, _utcnow(), listing_id))


def get_unscored_listings(
    path: str,
    limit: int,
    sources: Sequence[str] | None = None,
    since: str | None = None,
) -> list[dict[str, Any]]:
    """Unscored listings, newest first.

    Oldest-first meant that once more listings arrived per day than were
    scored, the dashboard only ever showed months-old jobs.
    """
    where, extra = _active_where(sources, since)
    sql = f"""
        SELECT * FROM listings
        WHERE fit_score IS NULL{where}
        ORDER BY COALESCE(posted_at, fetched_at) DESC
        LIMIT ?
    """
    with _connect(path) as conn:
        rows = conn.execute(sql, [*extra, limit]).fetchall()
    return rows


def get_extraction_cache(path: str, description_hash: str) -> dict[str, Any] | None:
    sql = "SELECT result_json FROM extraction_cache WHERE description_hash = ?"
    with _connect(path) as conn:
        row = conn.execute(sql, (description_hash,)).fetchone()
    if row is None:
        return None
    return json.loads(row["result_json"])


def set_extraction_cache(
    path: str,
    description_hash: str,
    result: dict[str, Any],
) -> None:
    if _POSTGRES_URL:
        sql = """
            INSERT INTO extraction_cache
                (description_hash, result_json, cached_at)
            VALUES (?, ?, ?)
            ON CONFLICT (description_hash) DO UPDATE 
            SET result_json = EXCLUDED.result_json, cached_at = EXCLUDED.cached_at
        """
    else:
        sql = """
            INSERT OR REPLACE INTO extraction_cache
                (description_hash, result_json, cached_at)
            VALUES (?, ?, ?)
        """
    with _connect(path) as conn:
        conn.execute(sql, (description_hash, json.dumps(result), _utcnow()))


def get_scored_listings_with_cache(
    path: str, sources: Sequence[str] | None = None, since: str | None = None
) -> list[dict[str, Any]]:
    import hashlib as _hashlib

    where, extra = _active_where(sources, since)
    scored_sql = f"SELECT * FROM listings WHERE fit_score IS NOT NULL{where}"
    with _connect(path) as conn:
        listing_rows = conn.execute(scored_sql, extra).fetchall()

    listings = [dict(r) for r in listing_rows]
    if not listings:
        return listings

    id_to_hash: dict[str, str] = {}
    for row in listings:
        desc = row.get("description") or ""
        if desc:
            h = _hashlib.sha256(desc.encode("utf-8", errors="replace")).hexdigest()
            id_to_hash[row["id"]] = h

    all_hashes = list(set(id_to_hash.values()))
    if all_hashes:
        placeholders = ",".join("?" * len(all_hashes))
        cache_sql = (
            "SELECT description_hash, result_json "
            "FROM extraction_cache "
            f"WHERE description_hash IN ({placeholders})"
        )
        with _connect(path) as conn:
            cache_rows = conn.execute(cache_sql, all_hashes).fetchall()
        cache: dict[str, Any] = {
            r["description_hash"]: json.loads(r["result_json"])
            for r in cache_rows
        }
    else:
        cache = {}

    for listing in listings:
        h = id_to_hash.get(listing["id"])
        listing["facts"] = cache.get(h) if h else None

    return listings


def write_gap_snapshot(
    path: str,
    run_id: str,
    computed_at: str,
    gaps: list[dict[str, Any]],
) -> None:
    if not gaps:
        return
        
    sql = """
        INSERT INTO skill_gap_snapshots
            (run_id, computed_at, skill, listings_blocked, opportunity_cost,
             mean_score, top_score, example_ids, also_nice_to_have,
             sample_size, low_confidence)
        VALUES
            (%(run_id)s, %(computed_at)s, %(skill)s, %(listings_blocked)s, %(opportunity_cost)s,
             %(mean_score)s, %(top_score)s, %(example_ids)s, %(also_nice_to_have)s,
             %(sample_size)s, %(low_confidence)s)
    """ if _POSTGRES_URL else """
        INSERT INTO skill_gap_snapshots
            (run_id, computed_at, skill, listings_blocked, opportunity_cost,
             mean_score, top_score, example_ids, also_nice_to_have,
             sample_size, low_confidence)
        VALUES
            (:run_id, :computed_at, :skill, :listings_blocked, :opportunity_cost,
             :mean_score, :top_score, :example_ids, :also_nice_to_have,
             :sample_size, :low_confidence)
    """
    
    rows = []
    for g in gaps:
        rows.append({
            "run_id":           run_id,
            "computed_at":      computed_at,
            "skill":            g["skill"],
            "listings_blocked": g["listings_blocked"],
            "opportunity_cost": g["opportunity_cost"],
            "mean_score":       g["mean_score"],
            "top_score":        g["top_score"],
            "example_ids":      json.dumps(g["example_ids"]),
            "also_nice_to_have": g["also_nice_to_have"],
            "sample_size":      g["sample_size"],
            "low_confidence":   int(g["low_confidence"]),
        })
    with _connect(path) as conn:
        conn.executemany(sql, rows)


def get_latest_snapshot(path: str) -> list[dict[str, Any]]:
    run_sql = """
        SELECT run_id FROM skill_gap_snapshots
        ORDER BY computed_at DESC
        LIMIT 1
    """
    with _connect(path) as conn:
        row = conn.execute(run_sql).fetchone()
        if row is None:
            return []
        run_id = row["run_id"]
        rows = conn.execute(
            """
            SELECT * FROM skill_gap_snapshots
            WHERE run_id = ?
            ORDER BY opportunity_cost DESC
            """,
            (run_id,),
        ).fetchall()
        
    result = []
    for r in rows:
        d = dict(r)
        d["example_ids"] = _decode_example_ids(d["example_ids"])
        result.append(d)
    return result


def get_snapshot_run_ids(path: str) -> list[tuple[str, str]]:
    sql = """
        SELECT run_id, MIN(computed_at) AS computed_at
        FROM   skill_gap_snapshots
        GROUP  BY run_id
        ORDER  BY computed_at ASC
    """
    with _connect(path) as conn:
        rows = conn.execute(sql).fetchall()
    return [(r["run_id"], r["computed_at"]) for r in rows]


def get_snapshot_by_run_id(path: str, run_id: str) -> list[dict[str, Any]]:
    sql = """
        SELECT * FROM skill_gap_snapshots
        WHERE  run_id = ?
        ORDER  BY opportunity_cost DESC
    """
    with _connect(path) as conn:
        rows = conn.execute(sql, (run_id,)).fetchall()
        
    result = []
    for r in rows:
        d = dict(r)
        d["example_ids"] = _decode_example_ids(d["example_ids"])
        result.append(d)
    return result


def last_scored_at(path: str) -> str | None:
    sql = "SELECT MAX(scored_at) FROM listings"
    with _connect(path) as conn:
        return conn.execute(sql).fetchval()


def last_gap_snapshot_at(path: str) -> str | None:
    sql = "SELECT MAX(computed_at) FROM skill_gap_snapshots"
    with _connect(path) as conn:
        return conn.execute(sql).fetchval()


def last_cycle_verdict(path: str) -> tuple[str | None, str | None]:
    sql = """
        SELECT status, started_at FROM cycle_log
        WHERE  agent IN ('cycle', 'Orchestrator')
        ORDER  BY started_at DESC
        LIMIT  1
    """
    with _connect(path) as conn:
        row = conn.execute(sql).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT status, started_at FROM cycle_log "
                "ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
            
    if row is None:
        return (None, None)
    return (row["status"], row["started_at"])


# Orchestrator outcomes that count as a verified cycle (rule 38). 'partial'
# and 'degraded' are excluded: a cycle where an agent failed, or where
# verification failed after a retry, is not something data panels may trust.
PASSING_STATUSES: tuple[str, ...] = ("complete", "nothing_to_do")

# Orchestrator outcomes that must raise the stale-data banner.
FAILING_STATUSES: tuple[str, ...] = ("degraded", "partial", "failed")


def get_latest_passing_cycle(path: str) -> dict[str, Any] | None:
    placeholders = ",".join("?" * len(PASSING_STATUSES))
    sql = f"""
        SELECT * FROM cycle_log
        WHERE  agent IN ('cycle', 'Orchestrator')
        AND    status IN ({placeholders})
        ORDER  BY started_at DESC
        LIMIT  1
    """
    with _connect(path) as conn:
        row = conn.execute(sql, PASSING_STATUSES).fetchone()
    if row is None:
        return None
    return dict(row)


def get_recent_cycles(path: str, limit: int = 30) -> list[dict[str, Any]]:
    sql = """
        SELECT * FROM cycle_log
        WHERE agent IN ('cycle', 'Orchestrator')
        ORDER  BY started_at DESC
        LIMIT  ?
    """
    with _connect(path) as conn:
        rows = conn.execute(sql, (limit,)).fetchall()
    return rows


def get_listing_counts(
    path: str, sources: Sequence[str] | None = None, since: str | None = None
) -> dict[str, Any]:
    where, extra = _active_where(sources, since)
    sql = f"""
        SELECT 
            COUNT(*) as total,
            SUM(CASE WHEN fit_score IS NOT NULL THEN 1 ELSE 0 END) as scored,
            SUM(CASE WHEN fit_score IS NULL THEN 1 ELSE 0 END) as unscored,
            MAX(posted_at) as newest_listing
        FROM listings
        WHERE 1 = 1{where}
    """
    with _connect(path) as conn:
        row = conn.execute(sql, extra).fetchone()
    return dict(row) if row else {}


def get_gap_detail(path: str, skill: str) -> list[dict[str, Any]]:
    sql_run = "SELECT run_id FROM skill_gap_snapshots ORDER BY computed_at DESC LIMIT 1"
    with _connect(path) as conn:
        row = conn.execute(sql_run).fetchone()
        if not row:
            return []
        run_id = row["run_id"]
        
        sql_snap = "SELECT example_ids FROM skill_gap_snapshots WHERE run_id = ? AND skill = ?"
        snap = conn.execute(sql_snap, (run_id, skill)).fetchone()
        if not snap or not snap["example_ids"]:
            return []

        ids = _decode_example_ids(snap["example_ids"])
        if not ids:
            return []
        placeholders = ",".join("?" * len(ids))
        
        sql_list = f"""
            SELECT id, title, company, fit_score, url 
            FROM listings 
            WHERE id IN ({placeholders})
            ORDER BY fit_score DESC
        """
        rows = conn.execute(sql_list, ids).fetchall()
    return rows


def get_trend(path: str, weeks: int) -> list[dict[str, Any]]:
    # See get_companies_hiring — cutoff computed in Python for portability.
    sql = """
        SELECT skill, computed_at, opportunity_cost
        FROM skill_gap_snapshots
        WHERE computed_at >= ?
        ORDER BY computed_at ASC
    """
    with _connect(path) as conn:
        rows = conn.execute(sql, (_days_ago_iso(weeks * 7),)).fetchall()
    return rows


def get_skill_demand(path: str, skill: str) -> dict[str, int]:
    sql = "SELECT result_json FROM extraction_cache"
    required = 0
    nice_to_have = 0
    skill_lower = skill.lower()
    with _connect(path) as conn:
        rows = conn.execute(sql).fetchall()
        for row in rows:
            try:
                data = json.loads(row["result_json"])
                reqs = [s.lower() for s in data.get("required_skills") or []]
                # The extractor's schema names this key "nice_to_have"
                # (extractor.EXTRACTION_SCHEMA); "nice_to_have_skills" never
                # appears in the cache, so reading it always counted zero.
                nices = [s.lower() for s in data.get("nice_to_have") or []]
                if skill_lower in reqs:
                    required += 1
                if skill_lower in nices:
                    nice_to_have += 1
            except Exception:
                pass
    return {"required": required, "nice_to_have": nice_to_have}


def log_query(path: str, question: str, tool_used: str | None, params: dict, answerable: bool, duration_s: float) -> None:
    sql = """
        INSERT INTO query_log (question, tool_used, params, answerable, duration_s, timestamp)
        VALUES (?, ?, ?, ?, ?, ?)
    """
    p_str = json.dumps(params) if params else None
    with _connect(path) as conn:
        conn.execute(sql, (question, tool_used, p_str, int(answerable), duration_s, _utcnow()))


# ---------------------------------------------------------------------------
# Per-user data (auth, profiles, tracked jobs)
#
# Every function here takes user_id as a required argument and filters on it.
# Callers must source user_id from the logged-in session (set only by a
# successful password check), never from request input — that is the whole
# isolation boundary.
# ---------------------------------------------------------------------------

TRACKED_STATUSES: tuple[str, ...] = ("saved", "applied", "interview", "offer", "rejected")


class EmailTakenError(ValueError):
    """Raised by create_user when an account already uses the email."""


def create_user(path: str, email: str, name: str, password_hash: str) -> str:
    """Insert a new account and return its id. Email must be normalised."""
    import uuid

    user_id = uuid.uuid4().hex
    now = _utcnow()
    try:
        with _connect(path) as conn:
            if conn.execute(
                "SELECT 1 FROM users WHERE lower(email) = ?", (email,)
            ).fetchone():
                raise EmailTakenError(email)
            conn.execute(
                "INSERT INTO users (id, email, name, password_hash, created_at, last_login_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, email, name, password_hash, now, now),
            )
    except EmailTakenError:
        raise
    except Exception as exc:
        # Two sign-ups racing past the SELECT: the unique index decides.
        if "unique" in str(exc).lower() or "IntegrityError" in type(exc).__name__:
            raise EmailTakenError(email) from exc
        raise
    return user_id


def get_user_for_login(path: str, email: str) -> dict[str, Any] | None:
    """id, email, name and password_hash for a normalised email, or None."""
    with _connect(path) as conn:
        return conn.execute(
            "SELECT id, email, name, password_hash FROM users WHERE lower(email) = ?",
            (email,),
        ).fetchone()


def record_login(path: str, user_id: str) -> None:
    with _connect(path) as conn:
        conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (_utcnow(), user_id))


def get_profile(path: str, user_id: str) -> dict[str, Any] | None:
    with _connect(path) as conn:
        row = conn.execute(
            "SELECT * FROM user_profiles WHERE user_id = ?", (user_id,)
        ).fetchone()
    if row is None:
        return None
    row["my_skills"] = json.loads(row["my_skills"] or "[]")
    row["weights"] = json.loads(row["weights"] or "{}")
    return row


def save_profile(path: str, user_id: str, profile: dict[str, Any]) -> None:
    sql = """
        INSERT INTO user_profiles (
            user_id, my_skills, target_role, target_city, target_seniority,
            weights, min_fit_score, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (user_id) DO UPDATE SET
            my_skills = excluded.my_skills,
            target_role = excluded.target_role,
            target_city = excluded.target_city,
            target_seniority = excluded.target_seniority,
            weights = excluded.weights,
            min_fit_score = excluded.min_fit_score,
            updated_at = excluded.updated_at
    """
    with _connect(path) as conn:
        conn.execute(sql, (
            user_id,
            json.dumps(list(profile.get("my_skills") or [])),
            profile.get("target_role"),
            profile.get("target_city"),
            profile.get("target_seniority"),
            json.dumps(dict(profile.get("weights") or {})),
            int(profile.get("min_fit_score") or 0),
            _utcnow(),
        ))


def list_tracked(path: str, user_id: str) -> list[dict[str, Any]]:
    sql = """
        SELECT t.listing_id, t.status, t.notes, t.updated_at,
               l.title, l.company, l.location, l.url, l.posted_at
        FROM tracked_jobs t
        LEFT JOIN listings l ON l.id = t.listing_id
        WHERE t.user_id = ?
        ORDER BY t.updated_at DESC
    """
    with _connect(path) as conn:
        return conn.execute(sql, (user_id,)).fetchall()


def set_tracked_status(
    path: str,
    user_id: str,
    listing_id: str,
    status: str,
    notes: str | None = None,
) -> None:
    if status not in TRACKED_STATUSES:
        raise ValueError(f"status must be one of {TRACKED_STATUSES}, got {status!r}")
    sql = """
        INSERT INTO tracked_jobs (user_id, listing_id, status, notes, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (user_id, listing_id) DO UPDATE SET
            status = excluded.status,
            notes = excluded.notes,
            updated_at = excluded.updated_at
    """
    with _connect(path) as conn:
        conn.execute(sql, (user_id, listing_id, status, notes, _utcnow()))


def remove_tracked(path: str, user_id: str, listing_id: str) -> None:
    with _connect(path) as conn:
        conn.execute(
            "DELETE FROM tracked_jobs WHERE user_id = ? AND listing_id = ?",
            (user_id, listing_id),
        )


def get_listings_with_facts(
    path: str, sources: Sequence[str] | None = None, since: str | None = None
) -> list[dict[str, Any]]:
    """Every listing whose facts are already extracted, with facts attached.

    Unlike get_scored_listings_with_cache this does not require a global
    fit_score: per-user scoring only needs the cached facts, so listings the
    shared Scorer extracted but scored for a different profile still count.
    """
    # listings stores no description hash, so the join happens in Python using
    # the same sha256 key the extractor writes (see get_scored_listings_with_cache).
    where, extra = _active_where(sources, since)
    with _connect(path) as conn:
        cache_rows = conn.execute(
            "SELECT description_hash, result_json FROM extraction_cache"
        ).fetchall()
        if not cache_rows:
            return []
        listing_rows = conn.execute(
            "SELECT id, title, company, location, url, description, source, "
            f"posted_at, fetched_at FROM listings WHERE description IS NOT NULL{where}",
            extra,
        ).fetchall()

    cache = {r["description_hash"]: r["result_json"] for r in cache_rows}
    out: list[dict[str, Any]] = []
    for row in listing_rows:
        desc = row.get("description") or ""
        h = hashlib.sha256(desc.encode("utf-8", errors="replace")).hexdigest()
        raw = cache.get(h)
        if raw is None:
            continue
        try:
            row["facts"] = json.loads(raw)
        except (ValueError, TypeError):
            continue
        out.append(row)
    return out


def _row_count(conn: _CursorWrapper, table: str) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchval(0)


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _decode_example_ids(value: Any) -> list[str]:
    """Decode the example_ids column, which write_gap_snapshot stores as JSON.

    Tolerates the legacy comma-separated form so snapshots written by older
    builds still resolve instead of silently yielding an empty list.
    """
    if isinstance(value, list):
        return [str(i) for i in value]
    if not isinstance(value, str) or not value.strip():
        return []
    try:
        decoded = json.loads(value)
    except (ValueError, TypeError):
        return [i.strip() for i in value.split(",") if i.strip()]
    if isinstance(decoded, list):
        return [str(i) for i in decoded]
    return []


def _days_ago_iso(days: int) -> str:
    """ISO-8601 UTC timestamp *days* in the past, for TEXT column comparison."""
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


# ---------------------------------------------------------------------------
# CLI Handlers
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import sys
    
    from edgedash.config import load_config
    try:
        cfg = load_config()
        DB = cfg.db_path
    except Exception:
        DB = "edgedash.db"
        
    if "--migrate" in sys.argv:
        backend = 'postgres' if _POSTGRES_URL else 'sqlite'
        print(f"[storage --migrate] backend={backend}")
        init_db(DB)
        print("[storage --migrate] done - all tables exist.")
        sys.exit(0)
        
    if "--check" in sys.argv:
        print(f"Backend active : {'Postgres' if _POSTGRES_URL else 'SQLite'}")
        # Never print DATABASE_URL here: it contains the password.
        if not _POSTGRES_URL:
            print(f"Database File  : {DB}")
            
        try:
            with _connect(DB) as conn:
                for table in ["listings", "skill_gaps", "cycle_log", "extraction_cache", "skill_gap_snapshots", "query_log", "users", "user_profiles", "tracked_jobs"]:
                    try:
                        count = _row_count(conn, table)
                        print(f"Table {table:<22}: {count} rows")
                    except Exception as e:
                        print(f"Table {table:<22}: ERROR - {e}")
        except Exception as e:
            print(f"Connection failed: {e}")
        sys.exit(0)
