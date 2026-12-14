"""Replay stored sessions through the race-state engine.

A replay feeds a session's events from ``live.event_log`` to a
:class:`~apex.racestate.engine.RaceStateEngine` the way a live feed would deliver
them: in order of ``available_at_utc``, with the replay clock at each event's
availability, so the engine never sees information before it was knowable. In race
and sprint sessions a cadence monitor reports silent streams as it goes.

A replay can also deliver the same events with seeded random network delays of up
to ``max_delay`` (by default 12 times the engine's lateness, so many events arrive
late and are revised in), without the cadence monitor, whose reports depend on
delivery timing. Its final state must equal the ordered replay's:
:func:`check_order_independence` runs both on real data. Fully random orders are
covered by the property tests on synthetic sessions; on a real race they make
nearly every event late, and each late event rebuilds the state from a snapshot.

Each replay is recorded in ``live.replay_run`` with its final state hash and the
hashes of its snapshots, so a later replay of the same events can be compared.
"""

from __future__ import annotations

import random
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Engine, insert, select

from apex.core.clock import Clock
from apex.domain.enums import SessionType
from apex.domain.events import EventEnvelope
from apex.domain.identifiers import parse_session_id
from apex.ingestion.historical_events import GENERATOR_VERSION
from apex.ingestion.runs import code_version
from apex.racestate import (
    ENGINE_VERSION,
    RACE_EXPECTATIONS,
    CadenceMonitor,
    Checkpoint,
    EngineConfig,
    RaceStateEngine,
    initial_state,
    order_key,
)
from apex.storage import schema
from apex.storage.repositories.event_log import events_sha256, load_session_events

GAP_SESSIONS = frozenset({SessionType.R, SessionType.S})
AVAILABLE = "available"
MAX_DELAY = timedelta(minutes=2)


@dataclass(frozen=True)
class ReplayResult:
    """Outcome of one replay.

    Attributes:
        session_id: Session.
        arrival_order: ``available`` or ``delayed:<seed>:<max delay s>``.
        gap_monitor: Whether the cadence monitor ran.
        events_received: Events delivered (gap events included).
        events_sha256: Hash of the stored events replayed.
        final_seq: Events applied.
        final_state_hash: Hash of the final state.
        checkpoints: Snapshot positions and hashes.
        stats: Engine counters.
    """

    session_id: str
    arrival_order: str
    gap_monitor: bool
    events_received: int
    events_sha256: str
    final_seq: int
    final_state_hash: str
    checkpoints: tuple[Checkpoint, ...]
    stats: dict[str, int]


def arrival(
    events: Sequence[EventEnvelope], delay_seed: int | None, max_delay: timedelta = MAX_DELAY
) -> list[tuple[datetime, EventEnvelope]]:
    """Return events with their delivery times, in delivery order.

    Args:
        events: Stored events.
        delay_seed: ``None`` to deliver each event when it became available; else a
            seed for random extra delays of up to ``max_delay``.
        max_delay: Largest extra delay.

    Returns:
        ``(delivery time, event)`` pairs.
    """
    rng = random.Random(delay_seed)
    timed = []
    for event in sorted(events, key=lambda e: (e.available_at_utc, order_key(e))):
        delay = timedelta(0)
        if delay_seed is not None:
            delay = timedelta(milliseconds=rng.randint(0, int(max_delay.total_seconds() * 1000)))
        timed.append((event.available_at_utc + delay, event))
    return sorted(timed, key=lambda pair: (pair[0], order_key(pair[1])))


def replay_events(
    session_id: str,
    events: Sequence[EventEnvelope],
    entry_list: Sequence[str],
    *,
    config: EngineConfig | None = None,
    delay_seed: int | None = None,
    max_delay: timedelta = MAX_DELAY,
    gap_monitor: bool = True,
) -> tuple[RaceStateEngine, ReplayResult]:
    """Replay events through a fresh engine.

    Args:
        session_id: Session.
        events: Its stored events.
        entry_list: Driver IDs entered in the session.
        config: Engine settings.
        delay_seed: Add seeded random delivery delays.
        max_delay: Largest random delay.
        gap_monitor: Run the cadence monitor (race and sprint, undelayed replays
            only).

    Returns:
        The engine after ``flush`` and the replay summary.
    """
    engine = RaceStateEngine(initial_state(session_id, entry_list), config)
    _, session_type = parse_session_id(session_id)
    use_monitor = gap_monitor and delay_seed is None and session_type in GAP_SESSIONS
    monitor = CadenceMonitor(RACE_EXPECTATIONS) if use_monitor else None
    last: datetime | None = None
    for now, event in arrival(events, delay_seed, max_delay):
        engine.advance_clock(now)
        if monitor is not None:
            engine.check_gaps(monitor, now)
        engine.ingest(event)
        last = now
    engine.flush()
    if monitor is not None and last is not None:
        engine.check_gaps(monitor, last)
        engine.flush()
    result = ReplayResult(
        session_id=session_id,
        arrival_order=AVAILABLE
        if delay_seed is None
        else f"delayed:{delay_seed}:{max_delay.total_seconds():g}",
        gap_monitor=monitor is not None,
        events_received=engine.stats["received"],
        events_sha256=events_sha256(events),
        final_seq=engine.state.seq,
        final_state_hash=engine.state_hash(),
        checkpoints=tuple(engine.checkpoints()),
        stats=dict(sorted(engine.stats.items())),
    )
    return engine, result


def load_entry_list(db: Engine, session_id: str) -> list[str]:
    """Return the drivers entered in a session."""
    e = schema.session_entry
    with db.connect() as connection:
        return list(
            connection.execute(
                select(e.c.driver_id).where(e.c.session_id == session_id).order_by(e.c.driver_id)
            ).scalars()
        )


def replay_session(
    db: Engine,
    session_id: str,
    clock: Clock,
    *,
    config: EngineConfig | None = None,
    delay_seed: int | None = None,
    gap_monitor: bool = True,
    record: bool = True,
) -> ReplayResult:
    """Replay a stored session and (optionally) record the run.

    Args:
        db: Database engine.
        session_id: Session with stored events.
        clock: Clock for the run's timestamps.
        config: Engine settings.
        delay_seed: Add seeded random delivery delays.
        gap_monitor: Run the cadence monitor.
        record: Write a ``live.replay_run`` row.

    Returns:
        The replay summary.
    """
    started = clock.now()
    with db.connect() as connection:
        events = load_session_events(connection, session_id)
    config = config or EngineConfig()
    _, result = replay_events(
        session_id,
        events,
        load_entry_list(db, session_id),
        config=config,
        delay_seed=delay_seed,
        gap_monitor=gap_monitor,
    )
    if record:
        with db.begin() as connection:
            connection.execute(
                insert(schema.replay_run).values(
                    replay_run_id=uuid.uuid4(),
                    session_id=session_id,
                    engine_version=ENGINE_VERSION,
                    generator_version=GENERATOR_VERSION,
                    events_sha256=result.events_sha256,
                    arrival_order=result.arrival_order,
                    config=_config_json(config, result.gap_monitor),
                    events_received=result.events_received,
                    stats=result.stats,
                    final_seq=result.final_seq,
                    final_state_hash=result.final_state_hash,
                    checkpoints=[_checkpoint_json(c) for c in result.checkpoints],
                    code_version=code_version(),
                    started_at=started,
                    finished_at=clock.now(),
                )
            )
    return result


def check_order_independence(
    db: Engine, session_id: str, clock: Clock, seed: int
) -> tuple[ReplayResult, ReplayResult]:
    """Replay a session as available and with random delivery delays.

    Neither run uses the cadence monitor, so both see exactly the stored events.

    Args:
        db: Database engine.
        session_id: Session.
        clock: Clock.
        seed: Delay seed.

    Returns:
        The undelayed and the delayed result; their final hashes must be equal.
    """
    ordered = replay_session(db, session_id, clock, gap_monitor=False, record=False)
    delayed = replay_session(
        db, session_id, clock, delay_seed=seed, gap_monitor=False, record=False
    )
    return ordered, delayed


def _config_json(config: EngineConfig, gap_monitor: bool) -> dict[str, Any]:
    return {
        "lateness_s": config.lateness.total_seconds(),
        "idle_source_after_s": config.idle_source_after.total_seconds(),
        "snapshot_every": config.snapshot_every,
        "gap_monitor": gap_monitor,
    }


def _checkpoint_json(checkpoint: Checkpoint) -> dict[str, Any]:
    return {
        "seq": checkpoint.seq,
        "leader_laps": checkpoint.leader_laps,
        "as_of_utc": checkpoint.as_of_utc.isoformat() if checkpoint.as_of_utc else None,
        "state_hash": checkpoint.state_hash,
    }


__all__ = [
    "AVAILABLE",
    "MAX_DELAY",
    "ReplayResult",
    "arrival",
    "check_order_independence",
    "load_entry_list",
    "replay_events",
    "replay_session",
]
