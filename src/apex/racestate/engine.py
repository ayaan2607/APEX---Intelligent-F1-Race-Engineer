"""The Race State Engine: deduplication, ordering, late events and snapshots.

Live and replay events both enter through :meth:`RaceStateEngine.ingest`:

1. **Deduplication** by ``event_id``. A repeat with the same content is dropped.
   A repeat with different content (a source correction) is a conflicting
   duplicate: the version with the later ``available_at_utc`` wins (ties broken by
   content), whatever order they arrive in, and the state is revised if the losing
   version was already applied. Neither version is dropped silently: each conflict
   is reported.
2. **Reordering.** Events wait in a buffer until every active source has moved
   ``lateness`` past them (a per-source watermark; a source silent for
   ``idle_source_after`` stops holding the others back), or until the clock passed
   to :meth:`RaceStateEngine.advance_clock` is ``lateness`` past them (nothing
   may arrive later than that without being a late event). They are then applied
   in canonical order: event time, then event type, driver, lap and ID.
3. **Late events** (older than events already applied) are inserted at their place
   in the history; the state is rebuilt from the nearest earlier snapshot and a
   :class:`StateRevised` output says so. Anything issued from the earlier state is
   not rewritten: downstream code sees the revision and flags what it issued.
4. **Snapshots** are kept after each new leader lap, each track-status change and
   every ``snapshot_every`` events. Where they fall depends only on the applied
   history, so they are the same however the events arrived.

Because of (1) to (3), once :meth:`RaceStateEngine.flush` has been called the final
state depends only on the set of events received, not on their arrival order,
delays or duplicates. The property tests check exactly that.
"""

from __future__ import annotations

import heapq
import uuid
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

from apex.domain.enums import Provider
from apex.domain.events import EventEnvelope, EventType
from apex.racestate.gaps import CadenceMonitor
from apex.racestate.reducer import Changes, apply
from apex.racestate.state import RaceState, state_hash

ENGINE_VERSION = 1
"""Version of the engine and reducer logic. Bump when either changes behaviour."""

_TYPE_ORDER = {event_type: index for index, event_type in enumerate(EventType)}

type OrderKey = tuple[datetime, int, str, int, str]


def order_key(event: EventEnvelope) -> OrderKey:
    """Return the canonical position of an event.

    Args:
        event: An event.

    Returns:
        A sort key: event time, event type, driver, lap, event ID.
    """
    return (
        event.event_time_utc,
        _TYPE_ORDER[event.event_type],
        event.driver_id or "",
        -1 if event.lap is None else event.lap,
        str(event.event_id),
    )


def _content(event: EventEnvelope) -> tuple[datetime, datetime, str, str]:
    """What the state can depend on, besides the natural key."""
    quality = ",".join(sorted(event.quality))
    return (
        event.available_at_utc,
        event.event_time_utc,
        event.payload_fingerprint(),
        f"{event.lap}|{event.source.provider}|{event.source.endpoint}|{quality}",
    )


@dataclass(frozen=True)
class EngineConfig:
    """Engine settings.

    Attributes:
        lateness: How long an event waits for older events from other sources.
        idle_source_after: A source this far behind the newest source is treated
            as idle and no longer holds back release. Race control, pit stops and
            stints are sparse, so this is short: a sparse source must not delay
            the lap stream by minutes (with 5 minutes the applied state of the 2024
            Bahrain GP lagged far enough to trigger hundreds of false data gaps).
        snapshot_every: Keep a snapshot at least every this many events.
    """

    lateness: timedelta = timedelta(seconds=10)
    idle_source_after: timedelta = timedelta(seconds=30)
    snapshot_every: int = 200

    def __post_init__(self) -> None:
        """Validate the settings."""
        if self.lateness < timedelta(0) or self.idle_source_after <= timedelta(0):
            raise ValueError("lateness must be >= 0 and idle_source_after > 0")
        if self.snapshot_every < 1:
            raise ValueError("snapshot_every must be at least 1")


@dataclass(frozen=True)
class StateUpdate:
    """An event was applied at the end of the history."""

    seq: int
    event_id: uuid.UUID
    event_type: EventType
    changes: Changes


@dataclass(frozen=True)
class StateRevised:
    """The history changed before its end and the state was rebuilt.

    Attributes:
        event_id: Event inserted or replaced.
        position: Its 1-based position in the history.
        reapplied: Events re-applied to rebuild the state.
        reason: ``late_event`` or ``conflicting_duplicate``.
        seq: ``seq`` of the rebuilt state.
    """

    event_id: uuid.UUID
    position: int
    reapplied: int
    reason: str
    seq: int


@dataclass(frozen=True)
class DuplicateDropped:
    """An exact repeat of an event already received."""

    event_id: uuid.UUID


@dataclass(frozen=True)
class ConflictingDuplicate:
    """Two versions of the same event with different content.

    Attributes:
        event_id: The event.
        kept_available_at_utc: ``available_at_utc`` of the version kept.
        dropped_available_at_utc: ``available_at_utc`` of the version not kept.
        kept_fingerprint, dropped_fingerprint: Payload fingerprints.
    """

    event_id: uuid.UUID
    kept_available_at_utc: datetime
    dropped_available_at_utc: datetime
    kept_fingerprint: str
    dropped_fingerprint: str


type EngineOutput = StateUpdate | StateRevised | DuplicateDropped | ConflictingDuplicate


@dataclass(frozen=True)
class Checkpoint:
    """A snapshot's position and hash."""

    seq: int
    leader_laps: int
    as_of_utc: datetime | None
    state_hash: str


class RaceStateEngine:
    """Applies events of one session to its race state.

    Args:
        initial: State before any event (see
            :func:`apex.racestate.state.initial_state`).
        config: Engine settings.
    """

    def __init__(self, initial: RaceState, config: EngineConfig | None = None) -> None:
        """Start from ``initial``."""
        self._config = config or EngineConfig()
        self._state = initial
        self._history: list[EventEnvelope] = []
        self._keys: list[OrderKey] = []
        self._snapshots: list[tuple[int, RaceState]] = [(0, initial)]
        self._buffer: list[tuple[OrderKey, EventEnvelope]] = []
        self._accepted: dict[uuid.UUID, EventEnvelope] = {}
        self._applied: set[uuid.UUID] = set()
        self._source_max: dict[str, datetime] = {}
        self.stats: Counter[str] = Counter()

    def fork(self) -> RaceStateEngine:
        """An independent engine in the same position (states themselves are immutable)."""
        copy = RaceStateEngine(self._state, self._config)
        copy._history = list(self._history)
        copy._keys = list(self._keys)
        copy._snapshots = list(self._snapshots)
        copy._buffer = list(self._buffer)
        copy._accepted = dict(self._accepted)
        copy._applied = set(self._applied)
        copy._source_max = dict(self._source_max)
        copy.stats = Counter(self.stats)
        return copy

    # ------------------------------------------------------------------ queries

    @property
    def state(self) -> RaceState:
        """The current state (events still buffered are not in it)."""
        return self._state

    @property
    def history(self) -> tuple[EventEnvelope, ...]:
        """Applied events in canonical order."""
        return tuple(self._history)

    @property
    def buffered(self) -> int:
        """Number of events waiting in the reorder buffer."""
        return len(self._buffer)

    def state_hash(self) -> str:
        """Hash of the current state."""
        return state_hash(self._state)

    def checkpoints(self) -> list[Checkpoint]:
        """Positions and hashes of the snapshots kept, oldest first."""
        return [
            Checkpoint(
                seq=state.seq,
                leader_laps=state.leader_laps,
                as_of_utc=state.as_of_utc,
                state_hash=state_hash(state),
            )
            for _, state in self._snapshots
        ]

    def state_at(self, seq: int) -> RaceState:
        """Rebuild the state after the first ``seq`` events of the history.

        Args:
            seq: Number of events (0 to ``len(history)``).

        Returns:
            The state at that point.

        Raises:
            ValueError: If ``seq`` is out of range.
        """
        if not 0 <= seq <= len(self._history):
            raise ValueError(f"seq {seq} outside 0..{len(self._history)}")
        index = bisect_right([i for i, _ in self._snapshots], seq) - 1
        start, state = self._snapshots[index]
        for event in self._history[start:seq]:
            state, _ = apply(state, event)
        return state

    # ------------------------------------------------------------------ input

    def ingest(self, event: EventEnvelope) -> list[EngineOutput]:
        """Receive one event.

        Args:
            event: An event of this engine's session.

        Returns:
            What happened: updates, revisions, dropped duplicates, conflicts.

        Raises:
            ValueError: If the event belongs to another session.
        """
        if event.session_id != self._state.session_id:
            raise ValueError(f"event of {event.session_id} sent to {self._state.session_id}")
        self.stats["received"] += 1
        outputs: list[EngineOutput] = []
        previous = self._accepted.get(event.event_id)
        if previous is not None:
            outputs.extend(self._repeat(previous, event))
        else:
            self._accepted[event.event_id] = event
            self._note_source(event)
            outputs.extend(self._place(event))
        frontier = self._frontier()
        if frontier is not None:
            outputs.extend(self._release(frontier))
        return outputs

    def advance_clock(self, now: datetime) -> list[EngineOutput]:
        """Release buffered events older than ``now - lateness``.

        Without this, a quiet period (every car on a slow lap after a restart) keeps
        the last events waiting for the next one to arrive.

        Args:
            now: Current time (replay or wall clock).

        Returns:
            Outputs of the events applied.
        """
        return self._release(now - self._config.lateness)

    def check_gaps(self, monitor: CadenceMonitor, now: datetime) -> list[EngineOutput]:
        """Advance the clock, then ingest gap events for streams silent at ``now``.

        Args:
            monitor: Cadence monitor for this session.
            now: Current time (replay or wall clock).

        Returns:
            Outputs of releasing buffered events and ingesting the gap events.
        """
        outputs: list[EngineOutput] = self.advance_clock(now)
        for event in monitor.check(self._state, now):
            self.stats["data_gaps"] += 1
            outputs.extend(self.ingest(event))
        return outputs

    def flush(self) -> list[EngineOutput]:
        """Apply every buffered event (end of a replay or of a live session)."""
        return self._release(None)

    # ------------------------------------------------------------------ internals

    def _note_source(self, event: EventEnvelope) -> None:
        if event.source.provider == Provider.APEX_DERIVED:
            return  # APEX's own events never hold back provider streams
        source = f"{event.source.provider}/{event.source.endpoint}"
        latest = self._source_max.get(source)
        if latest is None or event.event_time_utc > latest:
            self._source_max[source] = event.event_time_utc

    def _frontier(self) -> datetime | None:
        """Event time up to which buffered events may be applied."""
        if not self._source_max:
            return None
        newest = max(self._source_max.values())
        active = [
            t for t in self._source_max.values() if t >= newest - self._config.idle_source_after
        ]
        return min(active) - self._config.lateness

    def _repeat(self, previous: EventEnvelope, event: EventEnvelope) -> list[EngineOutput]:
        if _content(previous) == _content(event):
            self.stats["duplicates_dropped"] += 1
            return [DuplicateDropped(event_id=event.event_id)]
        keep, drop = sorted((previous, event), key=_content, reverse=True)
        self.stats["conflicting_duplicates"] += 1
        outputs: list[EngineOutput] = [
            ConflictingDuplicate(
                event_id=event.event_id,
                kept_available_at_utc=keep.available_at_utc,
                dropped_available_at_utc=drop.available_at_utc,
                kept_fingerprint=keep.payload_fingerprint(),
                dropped_fingerprint=drop.payload_fingerprint(),
            )
        ]
        if keep is previous:
            return outputs
        self._accepted[event.event_id] = event
        self._note_source(event)
        if previous.event_id in self._applied:
            position = self._keys.index(order_key(previous))
            del self._history[position]
            del self._keys[position]
            self._applied.discard(previous.event_id)
            outputs.extend(self._insert(event, "conflicting_duplicate", position))
        else:
            self._buffer = [(k, e) for k, e in self._buffer if e is not previous]
            heapq.heapify(self._buffer)
            outputs.extend(self._place(event))
        return outputs

    def _place(self, event: EventEnvelope) -> list[EngineOutput]:
        key = order_key(event)
        if self._keys and key < self._keys[-1]:
            self.stats["late_events"] += 1
            return self._insert(event, "late_event", None)
        heapq.heappush(self._buffer, (key, event))
        return []

    def _release(self, frontier: datetime | None) -> list[EngineOutput]:
        """Apply buffered events up to ``frontier`` (all of them when ``None``)."""
        outputs: list[EngineOutput] = []
        while self._buffer and (frontier is None or self._buffer[0][0][0] <= frontier):
            key, event = heapq.heappop(self._buffer)
            if self._keys and key < self._keys[-1]:
                # Older than an event applied by a revision meanwhile.
                outputs.extend(self._insert(event, "late_event", None))
                continue
            previous = self._state
            self._state, changes = apply(previous, event)
            self._history.append(event)
            self._keys.append(key)
            self._applied.add(event.event_id)
            self._maybe_snapshot(previous)
            self.stats["applied"] += 1
            outputs.append(
                StateUpdate(
                    seq=self._state.seq,
                    event_id=event.event_id,
                    event_type=event.event_type,
                    changes=changes,
                )
            )
        return outputs

    def _insert(
        self, event: EventEnvelope, reason: str, rebuild_from: int | None
    ) -> list[EngineOutput]:
        key = order_key(event)
        position = bisect_left(self._keys, key)
        self._history.insert(position, event)
        self._keys.insert(position, key)
        self._applied.add(event.event_id)
        start = position if rebuild_from is None else min(position, rebuild_from)
        reapplied = self._rebuild(start)
        self.stats["revisions"] += 1
        return [
            StateRevised(
                event_id=event.event_id,
                position=position + 1,
                reapplied=reapplied,
                reason=reason,
                seq=self._state.seq,
            )
        ]

    def _rebuild(self, start: int) -> int:
        """Rebuild the state from the last snapshot at or before ``start``."""
        index = bisect_right([i for i, _ in self._snapshots], start) - 1
        snapshot_at, state = self._snapshots[index]
        del self._snapshots[index + 1 :]
        self._state = state
        for event in self._history[snapshot_at:]:
            previous = self._state
            self._state, _ = apply(previous, event)
            self._maybe_snapshot(previous)
        return len(self._history) - snapshot_at

    def _maybe_snapshot(self, previous: RaceState) -> None:
        state = self._state
        since_last = state.seq - self._snapshots[-1][0]
        if (
            state.leader_laps > previous.leader_laps
            or state.track_status != previous.track_status
            or since_last >= self._config.snapshot_every
        ):
            self._snapshots.append((state.seq, state))


__all__ = [
    "ENGINE_VERSION",
    "Checkpoint",
    "ConflictingDuplicate",
    "DuplicateDropped",
    "EngineConfig",
    "EngineOutput",
    "RaceStateEngine",
    "StateRevised",
    "StateUpdate",
    "order_key",
]
