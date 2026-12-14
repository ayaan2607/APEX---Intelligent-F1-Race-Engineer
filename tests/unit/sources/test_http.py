"""PoliteHttpClient tests using httpx.MockTransport and a manual clock."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from apex.core.clock import ManualClock
from apex.core.rate_limit import RateLimit, RateLimiter
from apex.sources.http import HttpFetchError, PoliteHttpClient, RetryPolicy, parse_retry_after
from tests.unit.core.test_rate_limit import FakeSleeper

START = datetime(2026, 1, 1, tzinfo=UTC)
Handler = Callable[[httpx.Request], httpx.Response]


def make_client(
    handler: Handler, retry: RetryPolicy | None = None
) -> tuple[PoliteHttpClient, ManualClock, FakeSleeper]:
    clock = ManualClock(START)
    sleeper = FakeSleeper(clock)
    limiter = RateLimiter([RateLimit(4, timedelta(seconds=1))], clock, sleeper)
    client = PoliteHttpClient(
        base_url="https://example.test/api/",
        user_agent="APEX-Test/1.0",
        limiter=limiter,
        clock=clock,
        retry=retry,
        transport=httpx.MockTransport(handler),
    )
    return client, clock, sleeper


def sequence(*responses: httpx.Response) -> tuple[Handler, list[httpx.Request]]:
    seen: list[httpx.Request] = []
    pending = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return pending.pop(0)

    return handler, seen


def test_success_returns_raw_bytes_and_sends_user_agent() -> None:
    handler, seen = sequence(httpx.Response(200, content=b'{"a": 1}'))
    client, _, _ = make_client(handler)
    response = client.get("x.json", {"limit": "100"})
    assert response.content == b'{"a": 1}'
    assert response.status == 200
    assert response.fetched_at == START
    assert response.params == {"limit": "100"}
    assert seen[0].headers["User-Agent"] == "APEX-Test/1.0"
    assert seen[0].url.params["limit"] == "100"


def test_query_written_in_the_path_is_kept_when_there_are_no_params() -> None:
    # httpx replaces a URL's query with an empty params dict; OpenF1 telemetry
    # windows put their date filters in the path and must not lose them.
    handler, seen = sequence(httpx.Response(200), httpx.Response(200))
    client, _, _ = make_client(handler)
    client.get("car_data?session_key=1&date>=2024-03-02T15:30:00")
    client.get("car_data?session_key=1&date>=2024-03-02T15:30:00", {})
    for request in seen:
        assert request.url.query == b"session_key=1&date%3E=2024-03-02T15:30:00"


def test_429_honours_retry_after_seconds() -> None:
    handler, seen = sequence(
        httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200, content=b"{}")
    )
    client, _, sleeper = make_client(handler)
    client.get("x.json")
    assert len(seen) == 2
    assert sleeper.waits == [7.0]


def test_429_without_retry_after_uses_backoff() -> None:
    handler, _ = sequence(httpx.Response(429), httpx.Response(429), httpx.Response(200))
    client, _, sleeper = make_client(handler, RetryPolicy(base_delay_s=2.0))
    client.get("x.json")
    assert sleeper.waits == [2.0, 4.0]


def test_retry_after_longer_than_limit_aborts() -> None:
    handler, _ = sequence(httpx.Response(429, headers={"Retry-After": "3600"}))
    client, _, _ = make_client(handler, RetryPolicy(max_retry_after_s=60))
    with pytest.raises(HttpFetchError, match="exceeds"):
        client.get("x.json")


def test_server_errors_retry_until_exhausted() -> None:
    handler, seen = sequence(*(httpx.Response(503) for _ in range(3)))
    client, _, sleeper = make_client(handler, RetryPolicy(max_attempts=3, base_delay_s=1.0))
    with pytest.raises(HttpFetchError, match="retries exhausted"):
        client.get("x.json")
    assert len(seen) == 3
    assert sleeper.waits == [1.0, 2.0]


def test_backoff_is_capped() -> None:
    policy = RetryPolicy(base_delay_s=10, max_delay_s=30)
    assert [policy.backoff(n) for n in (1, 2, 3, 4)] == [10, 20, 30, 30]


def test_client_error_fails_immediately() -> None:
    handler, seen = sequence(httpx.Response(404))
    client, _, _ = make_client(handler)
    with pytest.raises(HttpFetchError, match="404"):
        client.get("x.json")
    assert len(seen) == 1


def test_transport_error_is_retried() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("boom", request=request)
        return httpx.Response(200, content=b"{}")

    client, _, sleeper = make_client(handler)
    assert client.get("x.json").status == 200
    assert sleeper.waits == [1.0]


def test_every_attempt_passes_through_the_rate_limiter() -> None:
    handler, _ = sequence(*(httpx.Response(200) for _ in range(5)))
    client, clock, _ = make_client(handler)
    for _ in range(5):
        client.get("x.json")
    assert client.requests_sent == 5
    assert clock.now() == START + timedelta(seconds=1)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("12", 12.0),
        ("Thu, 01 Jan 2026 00:00:30 GMT", 30.0),
        ("Wed, 31 Dec 2025 23:00:00 GMT", 0.0),
        ("soon", None),
    ],
)
def test_parse_retry_after(value: str | None, expected: float | None) -> None:
    assert parse_retry_after(value, START) == expected
