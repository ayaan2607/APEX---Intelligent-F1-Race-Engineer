"""A polite HTTP client shared by provider adapters.

It sets an identifying ``User-Agent``, enforces client-side rate limits, honours
``Retry-After`` on HTTP 429, and retries 5xx and transport errors with capped
exponential backoff. Other 4xx responses fail immediately. It never logs headers,
so credentials added later cannot leak through logs.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import parsedate_to_datetime

import httpx

from apex.core.clock import Clock
from apex.core.rate_limit import RateLimiter
from apex.core.time import ensure_utc

logger = logging.getLogger(__name__)


class HttpFetchError(RuntimeError):
    """A request failed permanently (non-retryable status or retries exhausted)."""


@dataclass(frozen=True)
class RawResponse:
    """An HTTP response body kept exactly as received.

    Attributes:
        url: Final request URL including query parameters.
        status: HTTP status code.
        content: Body bytes, unmodified.
        fetched_at: When the response was received (UTC).
        params: Query parameters sent.
    """

    url: str
    status: int
    content: bytes
    fetched_at: datetime
    params: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RetryPolicy:
    """Retry behaviour.

    Attributes:
        max_attempts: Total attempts per request, including the first.
        base_delay_s: Backoff before the second attempt; doubles each retry.
        max_delay_s: Cap on computed backoff.
        max_retry_after_s: Longest ``Retry-After`` we are willing to wait; longer
            waits abort the request rather than stall a run silently.
    """

    max_attempts: int = 5
    base_delay_s: float = 1.0
    max_delay_s: float = 60.0
    max_retry_after_s: float = 900.0

    def backoff(self, attempt: int) -> float:
        """Return the delay after failed attempt number ``attempt`` (1-based)."""
        return float(min(self.base_delay_s * 2 ** (attempt - 1), self.max_delay_s))


def parse_retry_after(value: str | None, now: datetime) -> float | None:
    """Parse a ``Retry-After`` header (seconds or HTTP date) into seconds.

    Args:
        value: Header value, if present.
        now: Current time, used for date values.

    Returns:
        Seconds to wait (never negative), or ``None`` if absent or unparsable.
    """
    if value is None:
        return None
    text = value.strip()
    if text.isdigit():
        return float(text)
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        return None
    return max(0.0, (ensure_utc(when) - now).total_seconds())


class PoliteHttpClient:
    """Rate-limited, retrying HTTP GET client.

    Args:
        base_url: Base URL that request paths are joined to.
        user_agent: Identifying user agent (no personal data).
        limiter: Client-side rate limiter.
        clock: Clock for timestamps and ``Retry-After`` dates.
        retry: Retry policy.
        transport: Optional httpx transport (tests use ``httpx.MockTransport``).
        timeout_s: Per-request timeout.
        auth: Adds credentials to each request (OpenF1 during live sessions).
    """

    def __init__(
        self,
        *,
        base_url: str,
        user_agent: str,
        limiter: RateLimiter,
        clock: Clock,
        retry: RetryPolicy | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout_s: float = 30.0,
        auth: httpx.Auth | None = None,
    ) -> None:
        """Create the client."""
        self._limiter = limiter
        self._clock = clock
        self._retry = retry or RetryPolicy()
        self._client = httpx.Client(
            base_url=base_url,
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            timeout=timeout_s,
            transport=transport,
            follow_redirects=auth is None,  # credentials stay with the address given
            auth=auth,
        )
        self.requests_sent = 0

    @property
    def retry_policy(self) -> RetryPolicy:
        """The retry policy in use."""
        return self._retry

    def pause(self, seconds: float) -> None:
        """Wait before a caller-initiated retry, through the limiter's sleeper."""
        self._limiter.wait(seconds)

    def close(self) -> None:
        """Close the underlying connection pool."""
        self._client.close()

    def get(
        self,
        path: str,
        params: dict[str, str] | None = None,
        *,
        accept_status: frozenset[int] = frozenset(),
    ) -> RawResponse:
        """GET ``path`` and return the raw response.

        Args:
            path: Path relative to the base URL.
            params: Query parameters.
            accept_status: Non-2xx statuses the caller handles itself (e.g. an API
                that answers "no results" with 404); returned instead of raising.

        Returns:
            The successful (2xx or accepted) response.

        Raises:
            HttpFetchError: On a non-retryable status or when retries run out.
        """
        query = dict(params or {})
        policy = self._retry
        for attempt in range(1, policy.max_attempts + 1):
            last = attempt == policy.max_attempts
            self._limiter.acquire()
            self.requests_sent += 1
            try:
                # An empty params dict would make httpx drop a query already in `path`.
                response = self._client.get(path, params=query or None)
            except httpx.TransportError as exc:
                if last:
                    raise HttpFetchError(f"GET {path} failed: {exc}") from exc
                logger.warning("transport error on %s (attempt %d): %s", path, attempt, exc)
                self._limiter.wait(policy.backoff(attempt))
                continue

            status = response.status_code
            if 200 <= status < 300 or status in accept_status:
                return RawResponse(
                    url=str(response.url),
                    status=status,
                    content=response.content,
                    fetched_at=self._clock.now(),
                    params=query,
                )
            if status == 429 or status >= 500:
                if last:
                    raise HttpFetchError(f"GET {path} returned {status}; retries exhausted")
                delay = policy.backoff(attempt)
                if status == 429:
                    retry_after = parse_retry_after(
                        response.headers.get("Retry-After"), self._clock.now()
                    )
                    if retry_after is not None:
                        if retry_after > policy.max_retry_after_s:
                            raise HttpFetchError(
                                f"GET {path} throttled; Retry-After {retry_after:.0f}s "
                                f"exceeds the {policy.max_retry_after_s:.0f}s limit"
                            )
                        delay = max(delay, retry_after)
                logger.warning("GET %s returned %d; retrying in %.1fs", path, status, delay)
                self._limiter.wait(delay)
                continue
            raise HttpFetchError(f"GET {path} returned {status}")
        raise AssertionError("unreachable")  # pragma: no cover
