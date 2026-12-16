"""A simulated OpenF1 live feed made from a stored session, with faults (decision L7).

The stored records of a real session are published again as OpenF1 describes its live
service: every change of a record is a message with an ever-increasing ``_id`` and a
``_key`` that stays the same for one object, about three seconds after it happened. The
same server answers REST queries with what it has published so far.

What OpenF1 does not document, and is assumed here: a lap is published when it starts, after
each sector and when it is complete; a pit stop when the car leaves the pit lane; a stint
when its first lap starts after the stop; results five minutes after the last record.

Everything made from this feed carries the mode ``simulated``.
"""

from __future__ import annotations

import random
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, select

from apex.domain.enums import Provider
from apex.ingestion.live_events import TOPICS, Message
from apex.sources.http import RawResponse
from apex.sources.openf1.client import parse_records
from apex.storage import schema
from apex.storage.raw_store import RawStore

LATENCY = timedelta(seconds=3)
"""OpenF1 states a typical delay of about 3 seconds."""
RESULT_DELAY = timedelta(minutes=5)
_NEVER = datetime.max.replace(tzinfo=UTC)

type Records = Mapping[str, Sequence[Mapping[str, Any]]]


@dataclass(frozen=True)
class Published:
    """One message and when the server sent it."""

    at: datetime
    message: Message


@dataclass(frozen=True)
class Faults:
    """What goes wrong between the server and APEX.

    Attributes:
        seed: Seed of every random choice.
        delayed: Share of messages that arrive late.
        max_delay_s: Longest extra delay. Delays also put messages in the wrong order.
        duplicated: Share of messages that arrive twice.
        lost: Share of messages that never arrive (the server still has them).
        outages: Connection losses, as (seconds after the first message, duration in s).
            Messages sent meanwhile are lost.
        missing: Share of records the server never had, per topic: nothing can recover them.
    """

    seed: int = 1
    delayed: float = 0.0
    max_delay_s: float = 0.0
    duplicated: float = 0.0
    lost: float = 0.0
    outages: tuple[tuple[float, float], ...] = ()
    missing: tuple[tuple[str, float], ...] = ()

    @property
    def any(self) -> bool:
        """Whether anything goes wrong."""
        return self != Faults(seed=self.seed)


def _time(value: Any) -> datetime | None:
    if value is None:
        return None
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _lap_versions(
    laps: Sequence[Mapping[str, Any]], begin: datetime
) -> Iterable[tuple[datetime, dict[str, Any]]]:
    """Versions of one car's laps, each with the time it became known."""
    times = ("duration_sector_1", "duration_sector_2", "duration_sector_3", "lap_duration")
    results = [k for k in laps[0] if k not in ("date_start", "is_pit_out_lap")]
    keep = {"driver_number", "lap_number", "session_key", "meeting_key"}
    previous_end = begin
    for lap in sorted(laps, key=lambda r: int(r["lap_number"])):
        start = _time(lap["date_start"])
        record = {**lap, **{k: None for k in results if k not in keep}}
        yield start or previous_end, dict(record)
        moment = start or previous_end
        end = None
        if lap["lap_duration"] is not None and start is not None:
            end = start + timedelta(seconds=float(lap["lap_duration"]))
        for name in times[:3]:
            if lap[name] is not None:
                moment += timedelta(seconds=float(lap[name]))
                record[name] = lap[name]
                # Some stored sector times are longer than their lap (Austria 2023). No
                # server sends part of a lap after the whole lap.
                yield moment if end is None else min(moment, end), dict(record)
        previous_end = end or moment
        yield previous_end, dict(lap)


class SimulatedOpenF1:
    """The server: what is published when, and what a query returns at a given time.

    Args:
        records: Stored records per topic.
        latency: Time from an event to its message.
    """

    def __init__(self, records: Records, latency: timedelta = LATENCY) -> None:
        """Work out every message of the session."""
        dated: list[tuple[datetime, str, str, dict[str, Any]]] = []
        self.session_key = int(next(r["session_key"] for rows in records.values() for r in rows))
        for topic in ("weather", "race_control", "pit"):
            for number, record in enumerate(records.get(topic, ())):
                at = _time(record["date"])
                assert at is not None
                dated.append((at, topic, f"{topic}_{number}", dict(record)))
        laps: dict[int, list[Mapping[str, Any]]] = defaultdict(list)
        for record in records.get("laps", ()):
            laps[int(record["driver_number"])].append(record)
        starts = [t for rows in laps.values() for r in rows if (t := _time(r["date_start"]))]
        begin = min(starts, default=min((d[0] for d in dated), default=_NEVER))
        lap_start: dict[tuple[int, int], datetime] = {}
        for car, rows in sorted(laps.items()):
            for at, version in _lap_versions(rows, begin):
                key = (car, int(version["lap_number"]))
                lap_start.setdefault(key, at)
                dated.append((at, "laps", f"{car}_{key[1]}", version))
        last = max((d[0] for d in dated), default=begin)
        for record in records.get("stints", ()):
            key = (int(record["driver_number"]), int(record["lap_start"] or 1))
            name = f"{key[0]}_{record['stint_number']}"
            at = lap_start.get(key, last)
            dated.append((at, "stints", name, {**record, "lap_end": None}))
            dated.append((last, "stints", name, dict(record)))
        for record in records.get("session_result", ()):
            at = last + RESULT_DELAY
            dated.append((at, "session_result", str(record["driver_number"]), dict(record)))
        dated.sort(key=lambda d: (d[0], d[1], d[2]))
        self.messages = [
            Published(at + latency, Message(topic, {**record, "_id": number, "_key": key}))
            for number, (at, topic, key, record) in enumerate(dated, start=1)
        ]
        self._times = [m.at for m in self.messages]

    @property
    def begin(self) -> datetime:
        """Time of the first message."""
        return self.messages[0].at

    @property
    def end(self) -> datetime:
        """Time of the last message."""
        return self.messages[-1].at

    def query(self, topic: str, now: datetime) -> tuple[dict[str, Any], ...]:
        """What the REST API returns at ``now``: the newest version of every record."""
        newest: dict[str, dict[str, Any]] = {}
        for published in self.messages[: bisect_right(self._times, now)]:
            if published.message.topic == topic:
                newest[str(published.message.record["_key"])] = dict(published.message.record)
        return tuple(
            {k: v for k, v in record.items() if k not in ("_id", "_key")}
            for record in newest.values()
        )


@dataclass(frozen=True)
class Delivery:
    """A message as it reaches APEX."""

    arrival: datetime
    message: Message


def without(records: Records, faults: Faults) -> dict[str, list[Mapping[str, Any]]]:
    """Remove the records that the server itself never had."""
    share = dict(faults.missing)
    chance = random.Random(f"missing {faults.seed}")
    return {
        topic: [r for r in rows if chance.random() >= share.get(topic, 0.0)]
        for topic, rows in records.items()
    }


def outages(server: SimulatedOpenF1, faults: Faults) -> list[tuple[datetime, datetime]]:
    """Start and end of every connection loss."""
    return [
        (server.begin + timedelta(seconds=at), server.begin + timedelta(seconds=at + length))
        for at, length in faults.outages
    ]


def deliver(server: SimulatedOpenF1, faults: Faults) -> list[Delivery]:
    """The messages that reach APEX, in the order they arrive."""
    chance = random.Random(faults.seed)
    down = outages(server, faults)
    arriving: list[Delivery] = []

    def send(published: Published) -> None:
        late = chance.random() < faults.delayed
        extra = chance.uniform(0.0, faults.max_delay_s) if late else 0.0
        arrival = published.at + timedelta(seconds=extra)
        if not any(a <= t < b for a, b in down for t in (published.at, arrival)):
            arriving.append(Delivery(arrival, published.message))

    for published in server.messages:
        if chance.random() < faults.lost:
            continue
        send(published)
        if chance.random() < faults.duplicated:
            send(published)
    return sorted(arriving, key=lambda d: d.arrival)


def stored_records(
    engine: Engine, data_dir: Path, session_id: str
) -> dict[str, list[Mapping[str, Any]]]:
    """The OpenF1 responses stored for a session.

    Raises:
        LookupError: when none are stored.
    """
    ids = schema.source_id_map
    query = select(ids.c.external_id).where(
        ids.c.provider == Provider.OPENF1.value,
        ids.c.entity_type == "session",
        ids.c.apex_id == session_id,
    )
    with engine.connect() as connection:
        key = connection.execute(query).scalar()
    store = RawStore(engine, data_dir / "raw")
    found: dict[str, list[Mapping[str, Any]]] = {}
    for topic in TOPICS if key is not None else ():
        artifact = store.latest(Provider.OPENF1, topic, {"session_key": str(key)})
        if artifact is not None:
            response = RawResponse(
                url=artifact.storage_path,
                status=artifact.http_status or 200,
                content=artifact.content,
                fetched_at=artifact.fetched_at,
            )
            found[topic] = list(parse_records(response))
    if not found.get("laps"):
        raise LookupError(f"no stored OpenF1 records for {session_id}")
    return found


__all__ = [
    "LATENCY",
    "Delivery",
    "Faults",
    "Published",
    "SimulatedOpenF1",
    "deliver",
    "outages",
    "stored_records",
    "without",
]
