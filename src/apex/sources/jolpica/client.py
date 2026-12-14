"""Paging client for the Jolpica F1 API.

The client does not know about caching: it asks a :class:`PageFetcher` for each
page, so the ingestion layer can serve pages from the raw store or the network.
It verifies that every page reports the requested offset, that ``total`` does not
change between pages, and that the number of items collected equals ``total``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from apex.core.rate_limit import RateLimit
from apex.sources.http import RawResponse
from apex.sources.jolpica.schemas import JPage, mrdata

BASE_URL = "https://api.jolpi.ca/ergast/f1/"
PAGE_LIMIT = 100
"""Jolpica's maximum ``limit``."""

DEFAULT_LIMITS = (
    RateLimit(max_requests=4, period=timedelta(seconds=1)),
    RateLimit(max_requests=500, period=timedelta(hours=1)),
)
"""Published unauthenticated limits: 4 requests/second burst, 500 requests/hour."""

PageFetcher = Callable[[str, dict[str, str]], RawResponse]
"""Fetches one page: ``(path, params) -> RawResponse``."""


class JolpicaPagingError(RuntimeError):
    """Pages were inconsistent, so the collection would be incomplete."""


@dataclass(frozen=True)
class Collection:
    """All items of a paged endpoint plus the raw pages they came from.

    Attributes:
        path: Endpoint path.
        table: ``MRData`` table key (e.g. ``RaceTable``).
        items: Item dicts in page order (unvalidated).
        pages: Raw responses, one per page.
    """

    path: str
    table: str
    items: list[dict[str, Any]]
    pages: list[RawResponse]


def _items(data: dict[str, Any], table: str, item_key: str) -> list[dict[str, Any]]:
    container = data.get(table)
    if not isinstance(container, dict):
        raise JolpicaPagingError(f"MRData has no {table}")
    items = container.get(item_key, [])
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise JolpicaPagingError(f"{table}.{item_key} is not a list of objects")
    return items


def _result_rows(items: list[dict[str, Any]], result_key: str) -> int:
    count = 0
    for race in items:
        rows = race.get(result_key, [])
        if not isinstance(rows, list):
            continue
        if result_key == "Laps":
            # Jolpica pages over lap timings, grouped under lap objects.
            count += sum(
                len(lap.get("Timings", []))
                for lap in rows
                if isinstance(lap, dict) and isinstance(lap.get("Timings"), list)
            )
        else:
            count += len(rows)
    return count


class JolpicaClient:
    """Reads complete collections from Jolpica, one page at a time.

    Args:
        fetch: Page fetcher (network or cache).
    """

    def __init__(self, fetch: PageFetcher) -> None:
        """Create the client."""
        self._fetch = fetch

    def collect(
        self, path: str, table: str, item_key: str, result_key: str | None = None
    ) -> Collection:
        """Fetch every page of ``path``.

        For result endpoints, Jolpica pages over result rows while grouping them
        under race objects, so one race can be split across pages. Pass
        ``result_key`` to count rows instead of races and to merge split races.
        For ``Laps`` the rows are lap timings grouped under lap objects, and a lap
        split across pages is merged as well.

        Args:
            path: Endpoint path, e.g. ``2024/races.json``.
            table: ``MRData`` table key, e.g. ``RaceTable``.
            item_key: Item list key, e.g. ``Races``.
            result_key: For result endpoints, the row key (e.g. ``Results``).

        Returns:
            The complete collection.

        Raises:
            JolpicaPagingError: If pages are inconsistent or incomplete.
        """
        items: list[dict[str, Any]] = []
        pages: list[RawResponse] = []
        offset = 0
        expected_total: int | None = None
        counted = 0
        while True:
            response = self._fetch(path, {"limit": str(PAGE_LIMIT), "offset": str(offset)})
            pages.append(response)
            try:
                data = mrdata(json.loads(response.content))
                page = JPage.model_validate(data)
            except ValueError as exc:
                raise JolpicaPagingError(f"{path} offset {offset}: {exc}") from exc
            if page.offset != offset:
                raise JolpicaPagingError(f"{path}: asked offset {offset}, got {page.offset}")
            if expected_total is None:
                expected_total = page.total
            elif page.total != expected_total:
                raise JolpicaPagingError(
                    f"{path}: total changed from {expected_total} to {page.total} while paging"
                )
            page_items = _items(data, table, item_key)
            page_count = _result_rows(page_items, result_key) if result_key else len(page_items)
            items.extend(page_items)
            counted += page_count
            offset += page.limit
            if offset >= expected_total or page_count == 0:
                break
        if counted != expected_total:
            raise JolpicaPagingError(f"{path}: collected {counted} of {expected_total} items")
        if result_key:
            items = merge_split_races(items, result_key)
        if result_key == "Laps":
            items = [{**race, "Laps": merge_split_laps(race.get("Laps", []))} for race in items]
        return Collection(path=path, table=table, items=items, pages=pages)


def merge_split_races(races: list[dict[str, Any]], result_key: str) -> list[dict[str, Any]]:
    """Merge race objects that appear on consecutive pages, concatenating their rows.

    Args:
        races: Race dicts in page order.
        result_key: Key of the result rows.

    Returns:
        One dict per (season, round), rows in original order.
    """
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for race in races:
        key = (str(race.get("season")), str(race.get("round")))
        if key in merged:
            merged[key][result_key] = [*merged[key].get(result_key, []), *race.get(result_key, [])]
        else:
            merged[key] = dict(race)
    return list(merged.values())


def merge_split_laps(laps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge lap objects with the same number, concatenating their timings.

    Args:
        laps: Lap dicts in page order.

    Returns:
        One dict per lap number, timings in original order.
    """
    merged: dict[str, dict[str, Any]] = {}
    for lap in laps:
        number = str(lap.get("number"))
        if number in merged:
            merged[number]["Timings"] = [
                *merged[number].get("Timings", []),
                *lap.get("Timings", []),
            ]
        else:
            merged[number] = dict(lap)
    return list(merged.values())
