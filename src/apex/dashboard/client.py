"""How the dashboard talks to the API. It has no other source of data.

Every answer comes as an :class:`Answer`, which hands its data over only together with its
label: :meth:`Answer.shown` draws the label first. An answer without a valid label is refused.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
from pydantic import ValidationError

from apex.core.settings import Settings
from apex.domain.labels import DataLabel

TIMEOUT_S = 45.0
"""Longer than the API waits for a command, which may have to wait for a calculation."""


class ApiError(Exception):
    """The API refused; the message is its reason."""


class ApiDownError(ApiError):
    """The API cannot be reached."""


class RefusedError(ApiError):
    """The API answered, and said no."""


class UnlabelledError(ApiError):
    """The answer does not say what kind of data it is, so it must not be shown."""


class Answer:
    """Data and its label, not to be separated."""

    def __init__(self, label: DataLabel, data: Any) -> None:
        """Keep both."""
        self.label, self._data = label, data

    def shown(self, draw: Callable[[DataLabel], None]) -> Any:
        """Draw the label, then hand over the data to be shown under it."""
        draw(self.label)
        return self._data

    def not_shown(self) -> Any:
        """The data for names, choices and control; never to show race data from it."""
        return self._data


class ApiClient:
    """The API.

    Args:
        http: HTTP client with the API's address.
    """

    def __init__(self, http: httpx.Client) -> None:
        """Use ``http``."""
        self._http = http

    def get(self, path: str, **query: Any) -> Answer:
        """Read something.

        Raises:
            ApiError: when that is not possible, with the reason.
        """
        wanted = {k: v for k, v in query.items() if v is not None}
        return self._ask("GET", path, params=wanted)

    def post(self, path: str, body: dict[str, Any], timeout_s: float | None = None) -> Answer:
        """Start or control something; ``timeout_s`` for what takes longer than usual.

        Raises:
            ApiError: when that is not possible, with the reason.
        """
        more: dict[str, Any] = {} if timeout_s is None else {"timeout": timeout_s}
        return self._ask("POST", path, json=body, **more)

    def _ask(self, method: str, path: str, **more: Any) -> Answer:
        try:
            found = self._http.request(method, path, **more)
        except httpx.TimeoutException as error:
            raise ApiError("the API took too long to answer") from error
        except httpx.HTTPError as error:
            raise ApiDownError("the API cannot be reached; is it running?") from error
        try:
            body = found.json()
        except ValueError as error:
            raise ApiError(f"the API failed (status {found.status_code})") from error
        if found.is_error:
            raise RefusedError(_reason(body))
        try:
            return Answer(DataLabel.model_validate(body["label"]), body["data"])
        except (KeyError, TypeError, ValidationError) as error:
            raise UnlabelledError("this answer has no label, so it is not shown") from error


def _reason(body: Any) -> str:
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, list):  # what FastAPI says about a malformed request
        return "; ".join(str(d.get("msg", d)) for d in detail)
    return str(detail or "the API refused without a reason")


def connect() -> ApiClient:
    """The API named in the settings."""
    return ApiClient(httpx.Client(base_url=Settings().api_url, timeout=TIMEOUT_S))


__all__ = [
    "Answer",
    "ApiClient",
    "ApiDownError",
    "ApiError",
    "RefusedError",
    "UnlabelledError",
    "connect",
]
