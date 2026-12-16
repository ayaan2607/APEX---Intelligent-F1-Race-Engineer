"""Login and labels of the live connection. No credentials may leak."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from pydantic import SecretStr

from apex.core.clock import ManualClock
from apex.domain.enums import EventMode
from apex.sources.openf1.live import (
    LIVE_HOST,
    BearerAuth,
    LiveAccessError,
    MqttFeed,
    TokenProvider,
    mode_of,
)

USER, SECRET = "someone", "test-value-not-a-secret"


def provider(handler: Any, clock: ManualClock | None = None) -> TokenProvider:
    return TokenProvider(
        SecretStr(USER),
        SecretStr(SECRET),
        clock or ManualClock(datetime(2027, 3, 7, tzinfo=UTC)),
        transport=httpx.MockTransport(handler),
    )


def test_a_token_is_reused_until_shortly_before_it_ends() -> None:
    clock = ManualClock(datetime(2027, 3, 7, tzinfo=UTC))
    forms: list[Any] = []

    def handler(request: httpx.Request) -> httpx.Response:
        forms.append(parse_qs(request.content.decode()))
        body = {"access_token": f"t{len(forms)}", "expires_in": "3600"}
        return httpx.Response(200, json=body)

    token = provider(handler, clock)
    assert token.get().get_secret_value() == "t1"
    clock.advance(timedelta(minutes=54))
    assert token.get().get_secret_value() == "t1"
    clock.advance(timedelta(minutes=2))
    assert token.get().get_secret_value() == "t2"
    assert forms[0] == {"username": [USER], "password": [SECRET]}


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(401, text=f"wrong password {SECRET}"),
        httpx.Response(200, text="no json"),
        httpx.Response(200, json={"detail": SECRET}),
        httpx.ConnectError(f"failed for {USER}:{SECRET}"),
    ],
)
def test_a_refused_login_never_shows_the_password(answer: Any) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer.status_code, content=answer.content)

    token = provider(handler)
    with pytest.raises(LiveAccessError) as error:
        token.get()
    assert SECRET not in str(error.value)
    assert error.value.__cause__ is None
    assert SECRET not in repr(token)


def test_requests_carry_the_token_and_renew_it_once() -> None:
    logins = iter(("old", "new"))

    def login(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"access_token": next(logins), "expires_in": 3600})

    def api(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200 if request.headers["Authorization"] == "Bearer new" else 401)

    auth = BearerAuth(provider(login))
    with httpx.Client(transport=httpx.MockTransport(api), auth=auth) as client:
        assert client.get("https://api.test/v1/laps").status_code == 200


def test_only_the_encrypted_openf1_service_counts_as_live() -> None:
    assert mode_of(LIVE_HOST, tls=True) is EventMode.LIVE
    assert mode_of(LIVE_HOST, tls=False) is EventMode.SIMULATED
    assert mode_of("localhost", tls=True) is EventMode.SIMULATED


def test_a_token_is_never_sent_unencrypted() -> None:
    token = provider(lambda _: httpx.Response(500))
    with pytest.raises(ValueError, match="encrypted"):
        MqttFeed(("laps",), print, print, token.clock, token, tls=False)
