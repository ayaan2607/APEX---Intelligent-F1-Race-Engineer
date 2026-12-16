"""The real connection against a local MQTT server (``docker compose --profile live-test``)."""

from __future__ import annotations

import contextlib
import json
import os
import select
import socket
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import paho.mqtt.client as mqtt
import pytest
from paho.mqtt.enums import CallbackAPIVersion

from apex.core.clock import SystemClock
from apex.domain.enums import EventMode
from apex.ingestion.live_events import TOPICS
from apex.sources.openf1.live import MqttFeed
from apex.streaming.live_runner import LiveRunner
from apex.streaming.live_simulation import simulate
from apex.streaming.live_simulator import Faults, SimulatedOpenF1
from tests.fakes.openf1_race import race_records
from tests.unit.streaming.test_live_session import outcome, session

pytestmark = pytest.mark.integration

HOST = "127.0.0.1"
PORT = int(os.environ.get("APEX_TEST_MQTT_PORT", "1883"))


@pytest.fixture(scope="module")
def publisher() -> Iterator[mqtt.Client]:
    try:
        socket.create_connection((HOST, PORT), timeout=2).close()
    except OSError:
        if "APEX_TEST_MQTT_PORT" in os.environ:
            raise
        pytest.skip("no local MQTT server; see docker-compose.yml")
    client = mqtt.Client(CallbackAPIVersion.VERSION2)
    client.connect(HOST, PORT)
    client.loop_start()
    yield client
    client.disconnect()
    client.loop_stop()


def wait_for(condition: Callable[[], bool], seconds: float = 20.0) -> None:
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


class Cable:
    """A TCP connection to the server that the test can cut."""

    def __init__(self) -> None:
        self._listener = socket.create_server((HOST, 0))
        self.port = int(self._listener.getsockname()[1])
        self._pairs: list[tuple[socket.socket, socket.socket]] = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        with contextlib.suppress(OSError):
            while True:
                near, _ = self._listener.accept()
                pair = (near, socket.create_connection((HOST, PORT)))
                self._pairs.append(pair)
                threading.Thread(target=self._copy, args=pair, daemon=True).start()

    def _copy(self, near: socket.socket, far: socket.socket) -> None:
        with contextlib.suppress(OSError, ValueError):
            while True:
                for source in select.select([near, far], [], [])[0]:
                    data = source.recv(65536)
                    if not data:
                        return
                    (far if source is near else near).sendall(data)

    def cut(self) -> None:
        for pair in self._pairs:
            for end in pair:
                with contextlib.suppress(OSError):
                    end.shutdown(socket.SHUT_RDWR)
                end.close()
        self._pairs.clear()

    def close(self) -> None:
        self._listener.close()
        self.cut()


def test_a_race_over_a_real_connection_that_is_cut_once(publisher: mqtt.Client) -> None:
    records = race_records()
    server = SimulatedOpenF1(records)
    truth = session()
    simulate(truth, server, Faults())

    run = session()
    sent_at = server.begin

    def fetch(topic: str) -> Any:
        return server.query(topic, sent_at)

    runner = LiveRunner(run, fetch, SystemClock())
    cable = Cable()
    feed = MqttFeed(
        TOPICS, runner.on_record, runner.on_link, SystemClock(), None, HOST, cable.port, tls=False
    )
    assert feed.mode is EventMode.SIMULATED
    following = threading.Thread(target=runner.run, args=(feed,), daemon=True)
    following.start()
    try:
        wait_for(lambda: run.link.caught_up)
        third = len(server.messages) // 3
        for k, message in enumerate(server.messages):
            if k == third:
                wait_for(lambda: run.stats["messages"] >= third)
                cable.cut()
            if k == 2 * third:
                wait_for(lambda: run.stats["connections"] == 2 and run.link.caught_up)
            sent_at = message.at
            # What is sent while the cable is cut reaches nobody.
            publisher.publish(
                f"v1/{message.message.topic}", json.dumps(message.message.record), qos=1
            ).wait_for_publish(5)
        wait_for(lambda: run.feed.engine.state_hash() == outcome(truth)[0])
    finally:
        runner.stop()
        following.join(20)
        cable.close()
    assert run.stats["connection_losses"] == 1
    assert run.stats["messages"] < len(server.messages)
    assert {e.mode for e in run.timing.events} == {EventMode.SIMULATED}


def test_unreadable_messages_are_counted_and_skipped(publisher: mqtt.Client) -> None:
    got: list[dict[str, Any]] = []
    up: list[bool] = []
    feed = MqttFeed(
        ("laps",),
        lambda topic, record, at: got.append(record),
        lambda state, reason, at: up.append(state),
        SystemClock(),
        None,
        HOST,
        PORT,
        tls=False,
    )
    feed.start()
    try:
        wait_for(lambda: up == [True])
        for payload in ("not json", "[1]", '{"_id": 1}'):
            publisher.publish("v1/laps", payload, qos=1).wait_for_publish(5)
        wait_for(lambda: got == [{"_id": 1}])
    finally:
        feed.stop()
    assert feed.unreadable == 2
