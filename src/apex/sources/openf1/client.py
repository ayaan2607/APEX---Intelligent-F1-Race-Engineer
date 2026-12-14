"""Client for the OpenF1 historical API.

OpenF1 returns a JSON list per request (no paging) and answers an empty query with
HTTP 404 ``{"detail": "No results found."}``; that case is an empty list here, any
other 404 is an error. Like the Jolpica client it asks a :class:`PageFetcher` for
each response, so the ingestion layer decides between cache and network.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from apex.core.rate_limit import RateLimit
from apex.sources.http import RawResponse

BASE_URL = "https://api.openf1.org/v1/"
DEFAULT_LIMITS = (
    RateLimit(max_requests=3, period=timedelta(seconds=1)),
    RateLimit(max_requests=30, period=timedelta(minutes=1)),
)
"""Published free-tier limits: 3 requests/second and 30 requests/minute."""

NO_RESULTS = "No results found."
LIVE_MARGIN = timedelta(minutes=30)
"""OpenF1 treats data as live from 30 minutes before a session until 30 minutes
after it ends; only data outside that window is historical."""

PageFetcher = Callable[[str, dict[str, str]], RawResponse]


class OpenF1Error(RuntimeError):
    """A response could not be interpreted."""


@dataclass(frozen=True)
class Records:
    """Records of one request plus the raw response they came from."""

    endpoint: str
    params: dict[str, str]
    items: list[dict[str, Any]]
    response: RawResponse


def parse_records(response: RawResponse) -> list[dict[str, Any]]:
    """Interpret a response body as a list of records.

    Raises:
        OpenF1Error: If the body is not a list of objects or an expected
            "no results" answer.
    """
    try:
        body = json.loads(response.content)
    except ValueError as exc:
        raise OpenF1Error(f"{response.url}: body is not JSON") from exc
    if response.status == 404:
        if isinstance(body, dict) and body.get("detail") == NO_RESULTS:
            return []
        raise OpenF1Error(f"{response.url}: 404 {body!r:.200}")
    if not isinstance(body, list) or not all(isinstance(item, dict) for item in body):
        raise OpenF1Error(f"{response.url}: expected a JSON list of objects")
    return body


class OpenF1Client:
    """Reads record lists from OpenF1.

    Args:
        fetch: Response fetcher (network or cache).
    """

    def __init__(self, fetch: PageFetcher) -> None:
        """Create the client."""
        self._fetch = fetch

    def records(self, endpoint: str, **params: str | int) -> Records:
        """Fetch ``endpoint`` filtered by ``params`` (e.g. ``session_key=9472``)."""
        query = {key: str(value) for key, value in sorted(params.items())}
        response = self._fetch(endpoint, query)
        return Records(endpoint, query, parse_records(response), response)
