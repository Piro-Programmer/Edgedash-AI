"""
_company_feeds.py — shared fetch loop for hiring platforms that publish one
public feed per employer (Greenhouse, Lever, Ashby).

Which employers to read is user configuration: company_feeds in config.yaml.
"""

from __future__ import annotations

import time
from typing import Any

from edgedash.config import Config
from edgedash.sources._common import REQUEST_DELAY, select_rows
from edgedash.sources.http import SourceError, get_json


class CompanyFeedSource:
    name: str
    url: str                            # contains {board}
    params: dict[str, Any] = {}

    def jobs(self, payload: Any) -> list[dict[str, Any]]:
        return payload.get("jobs") or []

    def normalise(self, job: dict[str, Any], company: str) -> dict[str, Any]:
        raise NotImplementedError

    def fetch(self, config: Config) -> list[dict[str, Any]]:
        boards = config.company_feeds.get(self.name, {})
        rows: list[dict[str, Any]] = []
        failures = 0
        for index, (board, company) in enumerate(boards.items()):
            if index:
                time.sleep(REQUEST_DELAY)
            try:
                payload = get_json(self.url.format(board=board), params=self.params)
            except SourceError as exc:
                # One employer closing its board must not hide the others.
                failures += 1
                print(f"  [{self.name}] {company} failed: {exc}")
                continue
            rows.extend(self.normalise(job, company) for job in self.jobs(payload))

        if boards and failures == len(boards):
            raise SourceError(f"all {failures} {self.name} boards failed")

        kept = select_rows(rows, config)
        print(f"  [{self.name}] {len(boards)} companies, {len(rows)} jobs, "
              f"{len(kept)} recent matches in {config.target_city}.")
        return kept
