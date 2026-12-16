"""Does live mode survive a bad feed? (decision L8).

Stored races are sent through :class:`~apex.streaming.live_session.LiveSession` by the
simulated server, once without faults and once for every kind of fault, and compared with a
replay of the stored events:

* ``clean``: nothing goes wrong.
* ``delayed``: 30 % of the messages up to two minutes late, so also out of order, and 10 %
  twice.
* ``lost``: 10 % of the messages never arrive; the server still has the data.
* ``outage``: the connection is down for five minutes in the middle of the race.
* ``joined``: APEX is started 45 minutes after the first message.
* ``gone``: 1 % of the laps and 10 % of pit stops and stints never existed for the server.
  Nothing can bring them back: each must be reported and nothing may be made up.

Everything here is SIMULATED.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import polars as pl
from sqlalchemy import Engine

from apex.domain.enums import EventMode, QualityFlag, SessionType
from apex.domain.events import EventEnvelope
from apex.features.feed import LiveFeed, RaceFeed
from apex.features.laps import availability_order, pit_source_of
from apex.ingestion.historical_events import car_numbers
from apex.ingestion.live_events import LiveTiming
from apex.racestate.state import state_hash
from apex.streaming.advised_replay import StoredRace, load_race
from apex.streaming.live_health import MISSING
from apex.streaming.live_session import LiveSession
from apex.streaming.live_simulation import SimulationResult, simulate
from apex.streaming.live_simulator import Faults, Records, SimulatedOpenF1, stored_records, without

JOIN_AFTER = timedelta(minutes=45)
OUTAGE_S = 300.0
CLEAN, DELAYED, LOST, OUTAGE, JOINED, GONE = (
    "clean",
    "delayed",
    "lost",
    "outage",
    "joined",
    "gone",
)
SCENARIOS = (CLEAN, DELAYED, LOST, OUTAGE, JOINED, GONE)
_HOLE_KIND = {"laps": "lap", "pit": "pit", "stints": "stint"}


def faults_of(scenario: str, seed: int, length_s: float) -> Faults:
    """The faults of one scenario for a session lasting ``length_s``."""
    return {
        CLEAN: Faults(seed),
        DELAYED: Faults(seed, delayed=0.3, max_delay_s=120.0, duplicated=0.1),
        LOST: Faults(seed, lost=0.1),
        OUTAGE: Faults(seed, outages=((length_s * 0.4, OUTAGE_S),)),
        JOINED: Faults(seed),
        GONE: Faults(seed, missing=(("laps", 0.01), ("pit", 0.1), ("stints", 0.1))),
    }[scenario]


@dataclass(frozen=True)
class Reference:
    """What a replay of the stored events ends with."""

    events: Mapping[Any, EventEnvelope]
    state: str
    table: pl.DataFrame


def reference(race: StoredRace) -> Reference:
    """Replay the stored race to its end."""
    feed = RaceFeed(race.context, race.drivers, pit_source_of(race.events))
    by_moment: dict[Any, list[EventEnvelope]] = {}
    for event in availability_order(race.events):
        by_moment.setdefault(event.available_at_utc, []).append(event)
    for moment, batch in by_moment.items():
        feed.apply(batch, moment)
    return Reference({e.event_id: e for e in race.events}, state_hash(feed.state), feed.table())


def _same(a: EventEnvelope, b: EventEnvelope) -> bool:
    return (a.event_time_utc, a.available_at_utc, a.lap, a.quality, a.payload) == (
        b.event_time_utc,
        b.available_at_utc,
        b.lap,
        b.quality,
        b.payload,
    )


def _removed(records: Records, kept: Records, drivers: Mapping[int, str]) -> set[tuple[str, ...]]:
    """What the server never had, as ``(kind, driver, number)``."""
    out: set[tuple[str, ...]] = set()
    for topic, kind in _HOLE_KIND.items():
        there = {id(r) for r in kept.get(topic, ())}
        number = "stint_number" if topic == "stints" else "lap_number"
        for record in records.get(topic, ()):
            driver = drivers.get(int(record["driver_number"]))
            if id(record) not in there and driver is not None:
                out.add((kind, driver, str(record[number])))
    return out


def _unreported(
    removed: set[tuple[str, ...]], session: LiveSession, records: Records
) -> list[tuple[str, ...]]:
    """Removed records for which no problem was ever logged."""
    logged = {
        (p.subject.split()[0], p.driver_id, p.lap)
        for p in (entry.problem for entry in session.health.entries)
        if p.kind == MISSING
    }
    cars = {v: k for k, v in session.timing.drivers.items()}
    first = {
        (int(r["driver_number"]), int(r["stint_number"])): r["lap_start"]
        for r in records.get("stints", ())
    }
    out: list[tuple[str, ...]] = []
    for kind, driver, number in sorted(removed):
        lap = int(number)
        if kind == "stint":
            lap = int(first[(cars[driver], lap)] or 0)
            if any(k == kind and d == driver and n is not None and n >= lap for k, d, n in logged):
                continue
        if (kind, driver, lap) not in logged:
            out.append((kind, driver, number))
    return out


def evaluate_race(
    race: StoredRace,
    records: Records,
    numbers: Mapping[int, str],
    scenario: str,
    seed: int = 1,
) -> dict[str, Any]:
    """Send one race through live mode and compare the result with its replay."""
    whole = SimulatedOpenF1(records)
    faults = faults_of(scenario, seed, (whole.end - whole.begin).total_seconds())
    kept = without(records, faults)
    server = SimulatedOpenF1(kept) if scenario == GONE else whole
    session_id = race.context.session_id
    timing = LiveTiming(
        session_id, server.session_key, SessionType.R, numbers, None, EventMode.SIMULATED
    )
    session = LiveSession(timing, LiveFeed(race.context, race.drivers))
    joined = JOIN_AFTER if scenario == JOINED else timedelta(0)
    result: SimulationResult = simulate(session, server, faults, join_after=joined)
    truth = reference(race)
    events = {e.event_id: e for e in timing.events}
    different = [
        e for i, e in events.items() if i not in truth.events or not _same(e, truth.events[i])
    ]
    removed = _removed(records, kept, numbers) if scenario == GONE else set()
    took = sorted(result.took_s)
    return {
        "event_id": session_id.removesuffix("-R"),
        "scenario": scenario,
        "inputs": len(took),
        "same_state": state_hash(session.feed.state) == truth.state,
        "same_table": session.feed.table().equals(truth.table),
        "events_missing": len(truth.events.keys() - events.keys()),
        "events_different": len(different),
        "made_up": sum(QualityFlag.ESTIMATED not in e.quality for e in different),
        "removed": len(removed),
        "unreported": [" ".join(r) for r in _unreported(removed, session, records)],
        "missing_at_end": [p.subject for p in session.health.current if p.kind == MISSING],
        "modes": sorted({e.mode.value for e in timing.events}),
        "recovered_s": result.recovered_s,
        "median_s": took[len(took) // 2],
        "p99_s": took[int(len(took) * 0.99)],
        "worst_s": took[-1],
        "requests": session.stats["requests"],
        "busiest_minute": session.busiest_minute,
    }


def evaluate_event(
    engine: Engine, data_dir: Path, event_id: str, scenarios: Sequence[str] = SCENARIOS
) -> list[dict[str, Any]]:
    """Every scenario for one stored race.

    Raises:
        LookupError: when the race or its OpenF1 records are not stored.
    """
    race = load_race(engine, event_id)
    records = stored_records(engine, data_dir, race.context.session_id)
    with engine.connect() as connection:
        numbers = car_numbers(connection, race.context.session_id)
    return [
        evaluate_race(race, records, numbers, scenario, seed)
        for seed, scenario in enumerate(scenarios, start=int(event_id.replace("-", "")))
    ]


def summarise(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Results per scenario."""
    out: dict[str, Any] = {}
    for scenario in dict.fromkeys(str(r["scenario"]) for r in rows):
        mine = [r for r in rows if r["scenario"] == scenario]
        recovered = [s for r in mine for s in r["recovered_s"]]
        out[scenario] = {
            "races": len(mine),
            "same_state": sum(bool(r["same_state"]) for r in mine),
            "same_table": sum(bool(r["same_table"]) for r in mine),
            "events_made_up": sum(r["made_up"] for r in mine),
            "records_removed": sum(r["removed"] for r in mine),
            "removed_not_reported": sum(len(r["unreported"]) for r in mine),
            "longest_recovery_s": max(recovered, default=None),
            "p99_s": max(r["p99_s"] for r in mine),
            "worst_s": max(r["worst_s"] for r in mine),
            "busiest_minute": max(r["busiest_minute"] for r in mine),
            "modes": sorted({m for r in mine for m in r["modes"]}),
        }
    return out


__all__ = [
    "SCENARIOS",
    "evaluate_event",
    "evaluate_race",
    "faults_of",
    "reference",
    "summarise",
]
