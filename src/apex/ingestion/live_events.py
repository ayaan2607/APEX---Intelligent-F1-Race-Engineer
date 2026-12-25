"""Live OpenF1 records -> the same events that history gives (decision L1).

OpenF1 publishes a record again whenever it changes: a lap appears when it starts and gets
its sector and lap times as they come in. :class:`LiveTiming` keeps the newest version of
every record and converts records to events with the code used for stored races
(:func:`apex.ingestion.historical_events.events_from_rows`). Once every record has arrived,
in whatever order, the events are those of the stored race.

Which version is newest (decision L2):

* Messages carry an ever-increasing ``_id``; the higher one wins. A message never turns a
  known value into an unknown one.
* A snapshot (an answer of the REST API, fetched to catch up) is newer than every message
  received before it was asked for. It replaces the record completely.

``available_at_utc`` follows the rules for stored races, so live and replayed states are
comparable; ``ingest_time_utc`` is when APEX received the data.
"""

from __future__ import annotations

import json
import math
import uuid
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import BaseModel

from apex.domain.enums import EventMode, SessionType
from apex.domain.events import EventEnvelope
from apex.domain.stints import stint_spans
from apex.ingestion.common import validate_records
from apex.ingestion.historical_events import (
    RETIREMENT_SESSIONS,
    TimingRows,
    events_from_rows,
    session_start,
)
from apex.ingestion.openf1_timing import SessionData, build_rows
from apex.sources.openf1.schemas import (
    OLap,
    OPit,
    ORaceControl,
    OSessionResult,
    OStint,
    OWeather,
)

MODELS: dict[str, type[BaseModel]] = {
    "laps": OLap,
    "pit": OPit,
    "stints": OStint,
    "race_control": ORaceControl,
    "weather": OWeather,
    "session_result": OSessionResult,
}
TOPICS = tuple(MODELS)
"""The OpenF1 data APEX turns into events."""

_PER_DRIVER = {
    "laps": "lap_number",
    "pit": "lap_number",
    "stints": "stint_number",
    "session_result": None,
}
_ID_FIELDS = ("_id", "_key")
YEARS = range(1950, 2100)
LARGEST = 1_000_000
"""Above every lap time in seconds, speed, pressure and key of the feed."""

type _Version = tuple[int, int, int]
type _Key = tuple[Any, ...]


@dataclass(frozen=True)
class Message:
    """One message of the live feed.

    Attributes:
        topic: OpenF1 endpoint name, e.g. ``laps``.
        record: The record as published, with ``_id`` and ``_key``.
    """

    topic: str
    record: Mapping[str, Any]


@dataclass(frozen=True)
class Snapshot:
    """Every record of one topic, fetched from the REST API to catch up.

    Attributes:
        topic: OpenF1 endpoint name.
        records: The records.
        after_id: Highest message ``_id`` received before the request was sent.
    """

    topic: str
    records: tuple[Mapping[str, Any], ...]
    after_id: int


@dataclass
class EventChanges:
    """What new data did to the session's events.

    Attributes:
        changed: Events that are new or have new content.
        withdrawn: Events that newer data no longer supports.
    """

    changed: list[EventEnvelope] = field(default_factory=list)
    withdrawn: list[uuid.UUID] = field(default_factory=list)

    def __bool__(self) -> bool:
        """Whether anything changed."""
        return bool(self.changed or self.withdrawn)


@dataclass(frozen=True)
class Hole:
    """Data that must exist but has not arrived.

    Attributes:
        kind: ``lap``, ``pit`` or ``stint``.
        driver_id: The car.
        lap: Lap concerned.
        detail: What is missing and how it was noticed.
    """

    kind: str
    driver_id: str
    lap: int
    detail: str


@dataclass
class _Stored:
    version: _Version
    record: dict[str, Any]


def _impossible(value: Any) -> bool:
    """A value no race can have: a time without a zone, or a number or year beyond all sense.

    One such value in the records of a car would make every later conversion of them fail.
    """
    if isinstance(value, list):
        return any(_impossible(v) for v in value)
    if isinstance(value, datetime):
        return value.tzinfo is None or value.year not in YEARS
    if isinstance(value, int | float):
        return not math.isfinite(value) or abs(value) > LARGEST
    return False


def _content(event: EventEnvelope) -> tuple[Any, ...]:
    return (
        event.event_time_utc,
        event.available_at_utc,
        event.driver_id,
        event.lap,
        event.quality,
        event.payload,
    )


class LiveTiming:
    """Newest records of one session and the events they give.

    Args:
        session_id: APEX session.
        session_key: OpenF1 session; records of other sessions are counted and ignored.
        session_type: Type of the session.
        drivers: Race number -> driver.
        scheduled_start: Scheduled start, used until race control starts the session.
        mode: ``live`` or ``simulated`` (or ``replay`` for a recording).
    """

    def __init__(
        self,
        session_id: str,
        session_key: int,
        session_type: SessionType,
        drivers: Mapping[int, str],
        scheduled_start: datetime | None,
        mode: EventMode,
    ) -> None:
        """Start without any record."""
        self.session_id, self.session_key, self.mode = session_id, session_key, mode
        self.session_type = session_type
        self.drivers = dict(drivers)
        self.last_id = 0
        self.stats: Counter[str] = Counter()
        self._scheduled = scheduled_start
        self._start = scheduled_start
        self._snapshots = 0
        self._records: dict[str, dict[_Key, _Stored]] = {t: {} for t in TOPICS}
        self._by_source_key: dict[tuple[str, str], _Key] = {}
        self._groups: dict[_Key, dict[uuid.UUID, EventEnvelope]] = {}
        self._events: dict[uuid.UUID, EventEnvelope] = {}

    # Input -------------------------------------------------------------------

    def message(self, message: Message, received: datetime) -> EventChanges:
        """Take in one message of the live feed."""
        record = dict(message.record)
        number = record.get("_id")
        if isinstance(number, int):
            self.last_id = max(self.last_id, number)
        else:
            self.stats["messages_without_id"] += 1
            number = self.last_id
        source_key = record.get("_key")
        touched = self._store(message.topic, record, (number, 0, 0), source_key)
        return self._convert([touched] if touched else [], received)

    def snapshot(self, snapshot: Snapshot, received: datetime) -> EventChanges:
        """Take in a catch-up answer."""
        self._snapshots += 1
        version = (snapshot.after_id, 1, self._snapshots)
        touched = [
            key
            for record in snapshot.records
            if (key := self._store(snapshot.topic, dict(record), version, None))
        ]
        return self._convert(touched, received)

    def _store(
        self, topic: str, record: dict[str, Any], version: _Version, source_key: Any
    ) -> _Key | None:
        """Keep the record if it is news; return the group of events it belongs to."""
        model = MODELS.get(topic)
        if model is None:
            self.stats["other_topic"] += 1
            return None
        record = {k: v for k, v in record.items() if k not in _ID_FIELDS}
        if record.get("session_key") != self.session_key:
            self.stats["other_session"] += 1
            return None
        valid, _ = validate_records(model, [record], topic, ("session_key",))
        if not valid or any(_impossible(value) for _, value in valid[0]):
            self.stats["invalid"] += 1
            return None
        key = _natural_key(topic, record)
        records = self._records[topic]
        if source_key is not None:
            previous = self._by_source_key.get((topic, str(source_key)))
            if previous is not None and previous != key and previous in records:
                # The same object under another natural key, e.g. a corrected lap number.
                if records[previous].version > version:
                    self.stats["older_version"] += 1
                    return None
                del records[previous]
            self._by_source_key[(topic, str(source_key))] = key
        stored = records.get(key)
        if stored is not None:
            if stored.version == version or stored.record == record:
                self.stats["duplicate"] += 1
                stored.version = max(stored.version, version)
                return None
            if stored.version > version:
                self.stats["older_version"] += 1
                return None
            if version[1] == 0:
                known = {k: v for k, v in stored.record.items() if record.get(k) is None}
                record = {**record, **known}
        records[key] = _Stored(version, record)
        if topic in _PER_DRIVER:
            return ("driver", record["driver_number"])
        return (topic,) if topic == "race_control" else key

    # Conversion ----------------------------------------------------------------

    def _convert(self, groups: Iterable[_Key], received: datetime) -> EventChanges:
        wanted = dict.fromkeys(groups)
        if ("race_control",) in wanted:
            before = self._start
            rows = self._rows(race_control=self._of("race_control"))
            self._start = session_start(rows.race_control, self._scheduled)
            if self._start != before:  # places the first stints
                wanted.update(dict.fromkeys(("driver", k[1]) for k in self._records["stints"]))
        out = EventChanges()
        for group in wanted:
            self._convert_group(group, received, out)
        return out

    def _convert_group(self, group: _Key, received: datetime, out: EventChanges) -> None:
        if group[0] == "driver":
            rows = self._rows(**{t: self._of(t, group[1]) for t in _PER_DRIVER})
        elif group[0] == "race_control":
            rows = self._rows(race_control=self._of("race_control"))
        else:
            rows = self._rows(weather=[self._records["weather"][group].record])
        found = events_from_rows(self.session_id, rows, received, self.mode)
        before = self._groups.get(group, {})
        after: dict[uuid.UUID, EventEnvelope] = {}
        for event in found.events:
            old = before.get(event.event_id)
            if old is not None and _content(old) == _content(event):
                after[event.event_id] = old  # keeps the time it was first received
                continue
            after[event.event_id] = event
            self._events[event.event_id] = event
            out.changed.append(event)
        for event_id in before.keys() - after.keys():
            del self._events[event_id]
            out.withdrawn.append(event_id)
        self._groups[group] = after

    def _of(self, topic: str, car: int | None = None) -> list[dict[str, Any]]:
        stored = self._records[topic]
        keys = [k for k in stored if car is None or k[1] == car]
        return [stored[k].record for k in sorted(keys, key=_sortable)]

    def _rows(self, **records: list[dict[str, Any]]) -> TimingRows:
        def parsed(topic: str) -> list[Any]:
            return [MODELS[topic].model_validate(r) for r in records.get(topic, [])]

        is_race = self.session_type in RETIREMENT_SESSIONS
        data = SessionData(
            drivers=[],
            results=parsed("session_result") if is_race else [],
            laps=parsed("laps"),
            stints=parsed("stints"),
            pits=parsed("pit"),
            weather=parsed("weather"),
            race_control=parsed("race_control"),
            grid=[],
            issues=[],
        )
        tables, issues = build_rows(self.session_id, data, self.drivers)

        def rows(name: str, *order: str) -> list[dict[str, Any]]:
            found = list(tables[name].rows.values())
            return sorted(found, key=lambda r: tuple(r[c] for c in order))

        for issue in issues:
            if issue.rule == "records_without_driver":
                self.stats["unknown_car"] += 1
        return TimingRows(
            is_race=is_race,
            session_start=self._start,
            car_numbers=self.drivers,
            race_control=rows("race_control_message", "time_utc", "message_id"),
            laps=rows("lap", "driver_id", "lap_number"),
            pits=rows("pit_stop", "driver_id", "time_utc"),
            stints=rows("stint", "driver_id", "stint_number"),
            weather=rows("weather_sample", "time_utc"),
            results=rows("session_result", "driver_id"),
        )

    # Queries ---------------------------------------------------------------------

    @property
    def events(self) -> list[EventEnvelope]:
        """Every event the records give now."""
        return list(self._events.values())

    def counts(self) -> dict[str, int]:
        """Records held per topic."""
        return {topic: len(records) for topic, records in self._records.items()}

    def holes(self) -> list[Hole]:
        """Laps, stops and stints that other records prove but that have not arrived."""
        laps: dict[int, dict[int, dict[str, Any]]] = {}
        for key, stored in self._records["laps"].items():
            laps.setdefault(key[1], {})[key[2]] = stored.record
        pits: dict[int, set[int]] = {}
        for key in self._records["pit"]:
            if isinstance(key[2], int):
                pits.setdefault(key[1], set()).add(key[2])
        stints: dict[int, dict[int, dict[str, Any]]] = {}
        for key, stored in self._records["stints"].items():
            stints.setdefault(key[1], {})[key[2]] = stored.record
        finished = {
            k[1]: s.record.get("number_of_laps")
            for k, s in self._records["session_result"].items()
        }
        out = []
        for car, driver in sorted(self.drivers.items(), key=lambda item: item[1]):
            mine = laps.get(car, {})
            last = max(max(mine, default=0), finished.get(car) or 0)
            for lap in range(1, last + 1):
                if lap not in mine:
                    out.append(Hole("lap", driver, lap, "no record of this lap"))
            numbers = self._stints_on_out_laps(stints.get(car, {}), mine, pits.get(car, set()))
            for number in range(1, max(numbers, default=0) + 1):
                first = numbers.get(number, {}).get("lap_start")
                if number not in numbers:
                    after = numbers[min(n for n in numbers if n > number)].get("lap_start")
                    out.append(Hole("stint", driver, after or 0, f"stint {number} is missing"))
                elif number > 1 and first and first - 1 not in pits.get(car, set()):
                    out.append(Hole("pit", driver, first - 1, "new stint without a pit stop"))
            if mine and not numbers:
                out.append(Hole("stint", driver, 1, "laps without any stint data"))
            starts = {s.get("lap_start") for s in numbers.values()}
            for stop in sorted(pits.get(car, set())):
                # With its out-lap also missing, only the stop shows that a stint began.
                near = any(lap in starts for lap in range(stop, stop + 3))
                unseen = last > stop and stop + 1 not in mine
                if unseen and not near and not _between(numbers, stop + 1):
                    out.append(Hole("stint", driver, stop + 1, "stop without stint data"))
            for lap, record in sorted(mine.items()):
                if not record.get("is_pit_out_lap") or lap == 1:
                    continue
                if lap not in starts and lap - 1 not in pits.get(car, set()):
                    out.append(Hole("pit", driver, lap - 1, "out-lap without a pit stop"))
                over = record.get("lap_duration") is not None or lap < last
                if over and lap not in starts and not _between(numbers, lap):
                    out.append(Hole("stint", driver, lap, "out-lap without stint data"))
        return out

    def _stints_on_out_laps(
        self,
        stints: Mapping[int, Mapping[str, Any]],
        laps: Mapping[int, Mapping[str, Any]],
        pits: Collection[int],
    ) -> dict[int, dict[str, Any]]:
        """A car's stints with the lap they began on, as the events have it."""
        if self.session_type not in RETIREMENT_SESSIONS:
            return {number: dict(stint) for number, stint in stints.items()}
        spans = stint_spans(
            {n: (s.get("lap_start"), s.get("lap_end")) for n, s in stints.items()},
            {lap: record.get("is_pit_out_lap") for lap, record in laps.items()},
            pits,
        )
        return {n: {**stint, "lap_start": spans[n].first} for n, stint in stints.items()}


def _between(stints: Mapping[int, Mapping[str, Any]], lap: int) -> bool:
    """Whether a later stint exists, so that the stop on this lap changed no tyres."""
    return any((s.get("lap_start") or 0) > lap for s in stints.values())


def _natural_key(topic: str, record: Mapping[str, Any]) -> _Key:
    """What identifies a record, whichever way it arrived."""
    if topic in _PER_DRIVER:
        name = _PER_DRIVER[topic]
        part = record.get(name) if name else 0
        return (topic, record["driver_number"], record.get("date") if part is None else part)
    if topic == "race_control":  # nothing but its whole content identifies a message
        return (topic, json.dumps(dict(sorted(record.items())), default=str))
    return (topic, record.get("date"))


def _sortable(key: _Key) -> tuple[str, ...]:
    return tuple(f"{part:09d}" if isinstance(part, int) else str(part) for part in key)


__all__ = ["TOPICS", "EventChanges", "Hole", "LiveTiming", "Message", "Snapshot"]
