"""Paging client tests against the fake Jolpica server."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest

from apex.sources.http import RawResponse
from apex.sources.jolpica.client import (
    JolpicaClient,
    JolpicaPagingError,
    merge_split_races,
)
from tests.fakes.jolpica import FakeJolpica

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def fetcher(fake: FakeJolpica) -> tuple[JolpicaClient, list[dict[str, str]]]:
    calls: list[dict[str, str]] = []
    client = httpx.Client(base_url="https://jolpica.test/ergast/f1/", transport=fake.transport())

    def fetch(path: str, params: dict[str, str]) -> RawResponse:
        calls.append(params)
        response = client.get(path, params=params)
        response.raise_for_status()
        return RawResponse(str(response.url), response.status_code, response.content, NOW, params)

    return JolpicaClient(fetch), calls


def test_collects_every_page() -> None:
    fake = FakeJolpica(max_limit=2)
    client, calls = fetcher(fake)
    collection = client.collect("seasons.json", "SeasonTable", "Seasons")
    assert [item["season"] for item in collection.items] == ["1950", "2021", "2024"]
    assert [c["offset"] for c in calls] == ["0", "2"]
    assert all(c["limit"] == "100" for c in calls)
    assert len(collection.pages) == 2


def test_result_races_split_across_pages_are_merged() -> None:
    fake = FakeJolpica(max_limit=4)
    client, _ = fetcher(fake)
    collection = client.collect("2021/results.json", "RaceTable", "Races", "Results")
    # 2 races x 3 rows = 6 rows over pages of 4: round 2 is split.
    assert len(collection.pages) == 2
    assert [r["round"] for r in collection.items] == ["1", "2"]
    assert [len(r["Results"]) for r in collection.items] == [3, 3]


def test_total_change_while_paging_fails() -> None:
    fake = FakeJolpica(max_limit=2)
    original = fake.handle

    def growing(request: httpx.Request) -> httpx.Response:
        if request.url.params["offset"] == "2":
            fake.seasons.append(2025)
        return original(request)

    fake.handle = growing  # type: ignore[method-assign]
    client, _ = fetcher(fake)
    with pytest.raises(JolpicaPagingError, match="total changed"):
        client.collect("seasons.json", "SeasonTable", "Seasons")


def test_short_collection_fails() -> None:
    def fetch(path: str, params: dict[str, str]) -> RawResponse:
        body = {"MRData": {"limit": "100", "offset": params["offset"], "total": "5",
                           "SeasonTable": {"Seasons": []}}}  # fmt: skip
        return RawResponse(path, 200, json.dumps(body).encode(), NOW, params)

    with pytest.raises(JolpicaPagingError, match="collected 0 of 5"):
        JolpicaClient(fetch).collect("seasons.json", "SeasonTable", "Seasons")


def test_wrong_offset_fails() -> None:
    def fetch(path: str, params: dict[str, str]) -> RawResponse:
        body = {"MRData": {"limit": "1", "offset": "0", "total": "2",
                           "SeasonTable": {"Seasons": [{"season": "2020"}]}}}  # fmt: skip
        return RawResponse(path, 200, json.dumps(body).encode(), NOW, params)

    with pytest.raises(JolpicaPagingError, match="asked offset 1"):
        JolpicaClient(fetch).collect("seasons.json", "SeasonTable", "Seasons")


@pytest.mark.parametrize(
    "content", [b"{}", b'{"MRData": {"limit": "x", "offset": "0", "total": "1"}}']
)
def test_malformed_response_fails(content: bytes) -> None:
    def fetch(path: str, params: dict[str, str]) -> RawResponse:
        return RawResponse(path, 200, content, NOW, params)

    with pytest.raises(JolpicaPagingError):
        JolpicaClient(fetch).collect("seasons.json", "SeasonTable", "Seasons")


def test_missing_table_fails() -> None:
    def fetch(path: str, params: dict[str, str]) -> RawResponse:
        body = {"MRData": {"limit": "100", "offset": "0", "total": "0"}}
        return RawResponse(path, 200, json.dumps(body).encode(), NOW, params)

    with pytest.raises(JolpicaPagingError, match="no SeasonTable"):
        JolpicaClient(fetch).collect("seasons.json", "SeasonTable", "Seasons")


def test_merge_keeps_row_order() -> None:
    races = [
        {"season": "2024", "round": "1", "Results": [1, 2]},
        {"season": "2024", "round": "1", "Results": [3]},
        {"season": "2024", "round": "2", "Results": [4]},
    ]
    merged = merge_split_races(races, "Results")
    assert merged == [
        {"season": "2024", "round": "1", "Results": [1, 2, 3]},
        {"season": "2024", "round": "2", "Results": [4]},
    ]
    assert races[0]["Results"] == [1, 2]
