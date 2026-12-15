"""Synthetic events for race-state tests (no provider data)."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

from apex.domain.enums import EventMode, NominalCompound, Provider, UnknownReason
from apex.domain.events import EventEnvelope, Payload, SourceRef, make_event
from apex.domain.events import payloads as p

SESSION = "2024-01-R"
T0 = datetime(2024, 3, 2, 15, 3, tzinfo=UTC)


def event(
    payload: Payload,
    at: datetime,
    *,
    endpoint: str,
    driver: str | None = None,
    lap: int | None = None,
    delay: timedelta = timedelta(0),
    provider: Provider = Provider.OPENF1,
) -> EventEnvelope:
    """Build a replay event; ``delay`` is added to ``available_at_utc``."""
    return make_event(
        payload,
        session_id=SESSION,
        event_time_utc=at,
        available_at_utc=at + delay,
        ingest_time_utc=at + timedelta(days=300),
        source=SourceRef(provider=provider, endpoint=endpoint),
        mode=EventMode.REPLAY,
        driver_id=driver,
        lap=lap,
    )


def lap(
    driver: str,
    number: int,
    at: datetime,
    lap_time_ms: int | None = 90_000,
    *,
    position: int | None = None,
    out_lap: bool | None = None,
    delay: timedelta = timedelta(0),
) -> EventEnvelope:
    """A completed lap ending at ``at``."""
    unknown = {}
    if out_lap is None:
        unknown["is_pit_out_lap"] = UnknownReason.NOT_PROVIDED_BY_SOURCE
    if lap_time_ms is None:
        unknown["lap_time_ms"] = UnknownReason.MISSING_IN_SOURCE_RECORD
    if position is None:
        unknown["position"] = UnknownReason.NOT_PROVIDED_BY_SOURCE
    payload = p.LapCompleted(
        lap_time_ms=lap_time_ms,
        sector_1_ms=None,
        sector_2_ms=None,
        sector_3_ms=None,
        is_pit_in_lap=None,
        is_pit_out_lap=out_lap,
        deleted=None,
        position=position,
        unknown_reasons={
            **unknown,
            "sector_1_ms": UnknownReason.NOT_PROVIDED_BY_SOURCE,
            "sector_2_ms": UnknownReason.NOT_PROVIDED_BY_SOURCE,
            "sector_3_ms": UnknownReason.NOT_PROVIDED_BY_SOURCE,
            "is_pit_in_lap": UnknownReason.NOT_PROVIDED_BY_SOURCE,
            "deleted": UnknownReason.NOT_PROVIDED_BY_SOURCE,
        },
    )
    return event(payload, at, endpoint="laps", driver=driver, lap=number, delay=delay)


def race_control(
    at: datetime,
    message: str,
    *,
    category: str = "Flag",
    flag: str | None = None,
    scope: str | None = None,
) -> EventEnvelope:
    """A race-control message."""
    payload = p.RaceControlMessage(category=category, message=message, flag=flag, scope=scope)
    return event(payload, at, endpoint="race_control")


def stint(
    driver: str,
    number: int,
    lap_start: int,
    at: datetime,
    *,
    compound: NominalCompound | None = NominalCompound.SOFT,
    age_at_start: int | None = 0,
) -> EventEnvelope:
    """A stint starting on ``lap_start``."""
    unknown = {}
    if compound is None:
        unknown["compound"] = UnknownReason.INVALID_SOURCE_VALUE
    if age_at_start is None:
        unknown["tyre_age_laps_at_start"] = UnknownReason.MISSING_IN_SOURCE_RECORD
    payload = p.StintStarted(
        stint_number=number,
        compound=compound,
        raw_compound=compound.value.upper() if compound else "UNKNOWN",
        tyre_age_laps_at_start=age_at_start,
        is_new_set=None,
        unknown_reasons={**unknown, "is_new_set": UnknownReason.NOT_PROVIDED_BY_SOURCE},
    )
    return event(payload, at, endpoint="stints", driver=driver, lap=lap_start)


def pit(driver: str, entry: datetime, lane_ms: int, lap_number: int) -> list[EventEnvelope]:
    """Pit entry and exit."""
    exit_at = entry + timedelta(milliseconds=lane_ms)
    return [
        event(p.PitEntry(), entry, endpoint="pit", driver=driver, lap=lap_number),
        event(
            p.PitExit(
                pit_lane_duration_ms=lane_ms,
                stationary_duration_ms=None,
                unknown_reasons={"stationary_duration_ms": UnknownReason.NOT_PROVIDED_BY_SOURCE},
            ),
            exit_at,
            endpoint="pit",
            driver=driver,
            lap=lap_number,
        ),
    ]


def weather(at: datetime, air_temp_c: float = 25.0) -> EventEnvelope:
    """A weather observation."""
    payload = p.WeatherObserved(
        air_temp_c=air_temp_c,
        track_temp_c=40.0,
        humidity_pct=50.0,
        pressure_hpa=1010.0,
        rainfall=False,
        wind_speed_mps=2.0,
        wind_direction_deg=180.0,
    )
    return event(payload, at, endpoint="weather")


def synthetic_race(seed: int, drivers: int = 4, laps: int = 6) -> list[EventEnvelope]:
    """A small, internally consistent race: laps, stints, one stop each, RC, weather.

    Args:
        seed: Random seed for lap times and pit laps.
        drivers: Number of cars.
        laps: Race laps.

    Returns:
        Events in no particular order.
    """
    rng = random.Random(seed)
    names = [f"driver_{chr(ord('a') + i)}" for i in range(drivers)]
    start = T0
    events: list[EventEnvelope] = [
        race_control(start, "SESSION STARTED", category="SessionStatus"),
    ]
    for index, name in enumerate(names):
        events.append(stint(name, 1, 1, start, compound=NominalCompound.MEDIUM))
        pit_lap = rng.randint(2, laps - 1)
        clock = start + timedelta(milliseconds=150 * index)
        for number in range(1, laps + 1):
            lap_ms = rng.randint(88_000, 93_000) + (22_000 if number == pit_lap else 0)
            clock += timedelta(milliseconds=lap_ms)
            events.append(lap(name, number, clock, lap_ms))
            if number == pit_lap:
                entry = clock - timedelta(seconds=2)
                events.extend(pit(name, entry, 22_500, number))
                events.append(
                    stint(
                        name,
                        2,
                        number + 1,
                        entry + timedelta(milliseconds=22_500),
                        compound=NominalCompound.HARD,
                    )
                )
    middle = start + timedelta(seconds=95 * (laps // 2))
    events.extend(
        [
            race_control(middle, "SAFETY CAR DEPLOYED", category="SafetyCar"),
            race_control(
                middle + timedelta(seconds=100), "SAFETY CAR IN THIS LAP", category="SafetyCar"
            ),
            race_control(
                middle + timedelta(seconds=180), "TRACK CLEAR", flag="CLEAR", scope="Track"
            ),
            weather(start + timedelta(seconds=60)),
            weather(start + timedelta(seconds=300), air_temp_c=26.0),
        ]
    )
    return events


__all__ = [
    "SESSION",
    "T0",
    "event",
    "lap",
    "pit",
    "race_control",
    "stint",
    "synthetic_race",
    "weather",
]
