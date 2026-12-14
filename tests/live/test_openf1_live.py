"""Opt-in checks against the real OpenF1 API (``pytest --run-live-api``)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import pytest

from apex.cli.main import USER_AGENT
from apex.core.clock import SystemClock
from apex.core.rate_limit import RateLimit, RateLimiter, system_sleep
from apex.sources.http import PoliteHttpClient
from apex.sources.openf1.client import BASE_URL, OpenF1Client
from apex.sources.openf1.schemas import OLap, OSession, OSessionResult, OStint
from apex.sources.openf1.translate import session_type_for

pytestmark = pytest.mark.live_api


@pytest.fixture(scope="module")
def client() -> Iterator[OpenF1Client]:
    clock = SystemClock()
    limiter = RateLimiter([RateLimit(1, timedelta(seconds=1))], clock, system_sleep)
    http = PoliteHttpClient(base_url=BASE_URL, user_agent=USER_AGENT, limiter=limiter, clock=clock)
    yield OpenF1Client(lambda path, params: http.get(path, params, accept_status=frozenset({404})))
    http.close()


def test_2024_sessions_parse_and_names_are_known(client: OpenF1Client) -> None:
    sessions = [OSession.model_validate(r) for r in client.records("sessions", year=2024).items]
    races = [s for s in sessions if session_type_for(s.session_name) is not None]
    assert len(races) > 100
    unknown = {s.session_name for s in sessions} - {
        "Practice 1", "Practice 2", "Practice 3", "Qualifying", "Sprint Qualifying",
        "Sprint", "Race", "Day 1", "Day 2", "Day 3",
    }  # fmt: skip
    assert unknown == set()


def test_one_race_parses(client: OpenF1Client) -> None:
    for endpoint, model in (
        ("laps", OLap),
        ("stints", OStint),
        ("session_result", OSessionResult),
    ):
        items = client.records(endpoint, session_key=9472).items
        assert items
        for item in items:
            model.model_validate(item)
