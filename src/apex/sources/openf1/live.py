"""Connection to OpenF1's real-time service (https://openf1.org/auth.html).

OpenF1 publishes over MQTT with TLS. The password is an access token that lasts an hour and
is fetched with the account's name and password. Both stay in this module: they are never
logged, recorded or part of an error.

What OpenF1 does not document, such as whether an open connection survives the end of its
token, is not relied on: a fresh token is fetched before every (re)connection, and whoever
uses this must fetch what was missed after each one.
"""

from __future__ import annotations

import json
import logging
import ssl
from collections.abc import Callable, Generator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import httpx
import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion
from pydantic import SecretStr

from apex.core.clock import Clock
from apex.domain.enums import EventMode

logger = logging.getLogger(__name__)

LIVE_HOST = "mqtt.openf1.org"
LIVE_PORT = 8883
TOKEN_URL = "https://api.openf1.org/token"
TOPIC_PREFIX = "v1/"
RENEW_BEFORE = timedelta(minutes=5)

OnRecord = Callable[[str, dict[str, Any], datetime], None]
OnLink = Callable[[bool, str, datetime], None]


class LiveAccessError(RuntimeError):
    """Real-time access was refused; the message never contains credentials."""


@dataclass
class TokenProvider:
    """Fetches and renews the access token.

    Attributes:
        username, password: The OpenF1 account.
        clock: Clock.
        url: Token endpoint.
        transport: httpx transport for tests.
    """

    username: SecretStr
    password: SecretStr
    clock: Clock
    url: str = TOKEN_URL
    transport: httpx.BaseTransport | None = None
    _token: SecretStr | None = None
    _expires: datetime | None = None

    def get(self) -> SecretStr:
        """A token valid for at least five more minutes.

        Raises:
            LiveAccessError: if OpenF1 refuses or cannot be reached.
        """
        now = self.clock.now()
        if self._token and self._expires and now + RENEW_BEFORE < self._expires:
            return self._token
        form = {
            "username": self.username.get_secret_value(),
            "password": self.password.get_secret_value(),
        }
        try:
            with httpx.Client(transport=self.transport, timeout=15.0) as client:
                response = client.post(self.url, data=form)
            response.raise_for_status()
            body = response.json()
            self._token = SecretStr(str(body["access_token"]))
            self._expires = now + timedelta(seconds=float(body["expires_in"]))
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            raise LiveAccessError(f"OpenF1 refused the login (HTTP {status})") from None
        except httpx.HTTPError as error:
            raise LiveAccessError(f"OpenF1 login failed: {type(error).__name__}") from None
        except (KeyError, TypeError, ValueError):
            raise LiveAccessError("OpenF1 sent no usable token") from None
        return self._token

    def forget(self) -> None:
        """Fetch a new token next time."""
        self._token = self._expires = None


class BearerAuth(httpx.Auth):
    """Sends the access token with every REST request."""

    def __init__(self, token: TokenProvider) -> None:
        """Use the tokens of ``token``."""
        self._token = token

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        """Add the token; fetch a new one if it is refused."""
        request.headers["Authorization"] = f"Bearer {self._token.get().get_secret_value()}"
        response = yield request
        if response.status_code == 401:
            self._token.forget()
            request.headers["Authorization"] = f"Bearer {self._token.get().get_secret_value()}"
            yield request


def mode_of(host: str, tls: bool) -> EventMode:
    """Only OpenF1's own encrypted service is live; any other server is a simulation."""
    return EventMode.LIVE if host == LIVE_HOST and tls else EventMode.SIMULATED


class MqttFeed:
    """Receives OpenF1 messages and reports when the connection comes and goes.

    Callbacks run in the connection's own thread. After a loss it reconnects by itself,
    waiting 1 to 30 seconds between attempts.

    Args:
        topics: Endpoint names to subscribe to, e.g. ``laps``.
        on_record: Receives topic, record and time of receipt.
        on_link: Receives whether the connection is up, why, and when.
        clock: Clock for the times of receipt.
        token: Access token source; ``None`` for a local test server.
        host, port, tls: The server.
    """

    def __init__(
        self,
        topics: tuple[str, ...],
        on_record: OnRecord,
        on_link: OnLink,
        clock: Clock,
        token: TokenProvider | None,
        host: str = LIVE_HOST,
        port: int = LIVE_PORT,
        tls: bool = True,
    ) -> None:
        """Prepare the connection; :meth:`start` opens it."""
        if token is not None and not tls:
            raise ValueError("an access token is only sent over an encrypted connection")
        self.mode = mode_of(host, tls)
        self.unreadable = 0
        self._topics, self._clock, self._token = topics, clock, token
        self._on_record, self._on_link = on_record, on_link
        self._host, self._port = host, port
        self._client = mqtt.Client(CallbackAPIVersion.VERSION2)
        if tls:
            self._client.tls_set_context(ssl.create_default_context())
        self._client.reconnect_delay_set(min_delay=1, max_delay=30)
        self._client.on_pre_connect = self._before
        self._client.on_connect = self._connected
        self._client.on_subscribe = self._subscribed
        self._client.on_connect_fail = self._failed
        self._client.on_disconnect = self._disconnected
        self._client.on_message = self._message

    def start(self) -> None:
        """Connect in the background.

        Raises:
            LiveAccessError: if the first login is refused.
        """
        if self._token is not None:
            self._token.get()
        self._client.connect_async(self._host, self._port, keepalive=30)
        self._client.loop_start()

    def stop(self) -> None:
        """Disconnect and stop the background thread."""
        self._client.disconnect()
        self._client.loop_stop()

    # Callbacks -----------------------------------------------------------------

    def _before(self, client: mqtt.Client, userdata: Any) -> None:
        if self._token is None:
            return
        try:
            token = self._token.get()
        except LiveAccessError as error:
            self._on_link(False, str(error), self._clock.now())
            return
        client.username_pw_set("apex", token.get_secret_value())

    def _connected(
        self, client: mqtt.Client, userdata: Any, flags: Any, reason: Any, properties: Any
    ) -> None:
        if reason.is_failure:
            if self._token is not None:
                self._token.forget()
            self._on_link(False, f"connection refused: {reason}", self._clock.now())
            return
        client.subscribe([(TOPIC_PREFIX + topic, 1) for topic in self._topics])

    def _subscribed(
        self, client: mqtt.Client, userdata: Any, mid: int, reasons: Any, properties: Any
    ) -> None:
        # Up only now: what is fetched to catch up must overlap with what is received.
        refused = [str(r) for r in reasons if r.is_failure]
        if refused:
            self._on_link(False, f"subscription refused: {refused[0]}", self._clock.now())
        else:
            self._on_link(True, "connected", self._clock.now())

    def _failed(self, client: mqtt.Client, userdata: Any) -> None:
        self._on_link(False, "server cannot be reached", self._clock.now())

    def _disconnected(
        self, client: mqtt.Client, userdata: Any, flags: Any, reason: Any, properties: Any
    ) -> None:
        self._on_link(False, f"connection lost: {reason}", self._clock.now())

    def _message(self, client: mqtt.Client, userdata: Any, message: mqtt.MQTTMessage) -> None:
        received = self._clock.now()
        try:
            record = json.loads(message.payload)
        except ValueError:
            record = None
        if not isinstance(record, dict):
            self.unreadable += 1
            logger.warning("unreadable message on %s", message.topic)
            return
        self._on_record(message.topic.removeprefix(TOPIC_PREFIX), record, received)


__all__ = [
    "LIVE_HOST",
    "BearerAuth",
    "LiveAccessError",
    "MqttFeed",
    "TokenProvider",
    "mode_of",
]
