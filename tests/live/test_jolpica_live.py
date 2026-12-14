"""Opt-in checks against the real Jolpica API (``pytest --run-live-api``).

They make a handful of rate-limited requests and assert only on response shape,
so they catch upstream format changes without depending on specific data.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import pytest

from apex.cli.main import USER_AGENT
from apex.core.clock import SystemClock
from apex.core.rate_limit import RateLimit, RateLimiter, system_sleep
from apex.domain.enums import EXPECTED_SESSIONS
from apex.sources.http import PoliteHttpClient
from apex.sources.jolpica.client import BASE_URL, JolpicaClient
from apex.sources.jolpica.schemas import (
    JConstructor,
    JDriver,
    JEntry,
    JLap,
    JPitStop,
    JQualifyingResult,
    JRace,
    JResult,
)
from apex.sources.jolpica.timing import parse_duration
from apex.sources.jolpica.translate import infer_format, listed_sessions

pytestmark = pytest.mark.live_api


@pytest.fixture(scope="module")
def client() -> Iterator[JolpicaClient]:
    clock = SystemClock()
    limiter = RateLimiter([RateLimit(2, timedelta(seconds=1))], clock, system_sleep)
    http = PoliteHttpClient(base_url=BASE_URL, user_agent=USER_AGENT, limiter=limiter, clock=clock)
    yield JolpicaClient(http.get)
    http.close()


def test_2024_schedule_parses_and_formats_match(client: JolpicaClient) -> None:
    races = [
        JRace.model_validate(r)
        for r in client.collect("2024/races.json", "RaceTable", "Races").items
    ]
    assert [r.round for r in races] == list(range(1, len(races) + 1))
    for race in races:
        assert set(listed_sessions(race)) == set(EXPECTED_SESSIONS[infer_format(race)])


def test_2024_entities_and_results_parse(client: JolpicaClient) -> None:
    for item in client.collect("2024/drivers.json", "DriverTable", "Drivers").items:
        JDriver.model_validate(item)
    for item in client.collect("2024/constructors.json", "ConstructorTable", "Constructors").items:
        JConstructor.model_validate(item)
    races = client.collect("2024/1/results.json", "RaceTable", "Races", "Results").items
    assert len(races) == 1
    for row in races[0]["Results"]:
        JEntry.model_validate(row)


def test_2019_race_laps_pit_stops_and_results_parse(client: JolpicaClient) -> None:
    laps = client.collect("2019/1/laps.json", "RaceTable", "Races", "Laps").items
    parsed = [JLap.model_validate(lap) for lap in laps[0]["Laps"]]
    assert [lap.number for lap in parsed] == list(range(1, len(parsed) + 1))
    for lap in parsed:
        for timing in lap.timings:
            assert timing.time is None or parse_duration(timing.time) > 0
    stops = client.collect("2019/1/pitstops.json", "RaceTable", "Races", "PitStops").items
    for stop in stops[0]["PitStops"]:
        JPitStop.model_validate(stop)
    results = client.collect("2019/1/results.json", "RaceTable", "Races", "Results").items
    for row in results[0]["Results"]:
        JResult.model_validate(row)
    quali = client.collect("2019/1/qualifying.json", "RaceTable", "Races", "QualifyingResults")
    for row in quali.items[0]["QualifyingResults"]:
        JQualifyingResult.model_validate(row)
