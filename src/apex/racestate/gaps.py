"""Missing-event detection: streams that go silent while they should be flowing.

A :class:`CadenceMonitor` compares the race state with the current time. When a
monitored stream has been silent for longer than its expectation while the session
is running (started, not red-flagged), it produces a ``DataGapDetected`` event. The
event is timed at ``last_seen + max_silence``, the moment the gap became
detectable, so the same history gives the same event however often the monitor is
asked. Each silence is reported once, even across restarts; nothing is filled in.
A car that stops without a retirement record (a mid-race disqualification, or a
retirement the source does not flag) is reported as a gap: correctly, its stream
went silent.

Per-driver lap streams ignore retired cars: a retired car is expected to stop.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from apex.domain.enums import EventMode, Provider, SessionPhase, TrackStatus
from apex.domain.events import EventEnvelope, SourceRef, make_event
from apex.domain.events import payloads as p
from apex.racestate.state import RaceState

DETECTOR = "cadence_v1"
SOURCE = SourceRef(provider=Provider.APEX_DERIVED, endpoint="cadence_monitor")


@dataclass(frozen=True)
class StreamExpectation:
    """How often a stream should deliver while the session runs.

    Attributes:
        stream: ``provider/endpoint`` as recorded in ``RaceState.stream_last_seen``.
        max_silence: Longest normal silence.
        per_driver: Watch each car's lap crossings instead of the whole stream.
    """

    stream: str
    max_silence: timedelta
    per_driver: bool = False


RACE_EXPECTATIONS = (
    StreamExpectation("openf1/laps", timedelta(minutes=4), per_driver=True),
    StreamExpectation("openf1/weather", timedelta(minutes=3)),
)
"""Defaults for OpenF1 races: a lap at least every 4 minutes per running car
(safety-car laps at Monaco take about 2.5) and weather about once a minute."""


class CadenceMonitor:
    """Detects silent streams.

    Args:
        expectations: Streams to watch.
        mode: Mode of the events produced (``replay`` or ``live``).
    """

    def __init__(
        self, expectations: tuple[StreamExpectation, ...], mode: EventMode = EventMode.REPLAY
    ) -> None:
        """Watch ``expectations``."""
        self._expectations = expectations
        self._mode = mode
        self._reported: set[tuple[str, str | None, datetime | None]] = set()

    def check(self, state: RaceState, now: datetime) -> list[EventEnvelope]:
        """Return gap events for silences detectable at ``now`` not reported yet.

        Args:
            state: Current race state.
            now: Current time (wall clock live, replay clock in replay).

        Returns:
            New ``DataGapDetected`` events, oldest first.
        """
        running_since = session_running_since(state)
        if running_since is None:
            return []
        events = []
        for expectation in self._expectations:
            if expectation.per_driver:
                for driver_id, car in sorted(state.cars.items()):
                    if car.retired_utc is not None:
                        continue
                    # Latest crossing, not the highest lap's: after a red flag OpenF1
                    # can time a higher lap earlier (2024 Japanese GP, Tsunoda lap 2).
                    last = max(car.line_times.values(), default=None)
                    events.extend(
                        self._gap(state, expectation, now, last, running_since, driver_id)
                    )
            else:
                last = state.stream_last_seen.get(expectation.stream)
                events.extend(self._gap(state, expectation, now, last, running_since, None))
        return sorted(events, key=lambda e: (e.event_time_utc, str(e.event_id)))

    def _gap(
        self,
        state: RaceState,
        expectation: StreamExpectation,
        now: datetime,
        last: datetime | None,
        running_since: datetime,
        driver_id: str | None,
    ) -> list[EventEnvelope]:
        last_seen = _since(last, running_since)
        detectable = last_seen + expectation.max_silence
        # One report per silence: keyed by the last delivery, not by the restart
        # time, which moves with every track-status change.
        key = (expectation.stream, driver_id, last)
        if detectable > now or key in self._reported:
            return []
        self._reported.add(key)
        payload = p.DataGapDetected(
            stream=expectation.stream,
            detector=DETECTOR,
            affected_driver_id=driver_id,
            last_seen_utc=last_seen,
        )
        return [
            make_event(
                payload,
                session_id=state.session_id,
                event_time_utc=detectable,
                available_at_utc=detectable,
                ingest_time_utc=now,
                source=SOURCE,
                mode=self._mode,
            )
        ]


def _since(last: datetime | None, running_since: datetime) -> datetime:
    """Silence counts from the later of the last delivery and the (re)start."""
    return running_since if last is None else max(last, running_since)


def session_running_since(state: RaceState) -> datetime | None:
    """When the session (re)started running, or ``None`` if it is not running."""
    phase = getattr(state.session_phase, "value", None)
    status = getattr(state.track_status, "value", None)
    if phase is not SessionPhase.STARTED or status is TrackStatus.RED:
        return None
    since = [getattr(state.session_phase, "as_of_utc", None)]
    if status is not None:
        since.append(getattr(state.track_status, "as_of_utc", None))
    present = [t for t in since if t is not None]
    return max(present) if present else None


__all__ = [
    "DETECTOR",
    "RACE_EXPECTATIONS",
    "CadenceMonitor",
    "StreamExpectation",
    "session_running_since",
]
