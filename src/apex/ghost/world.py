"""The world a ghost is simulated in, built from a stored race and the registered models.

Both worlds start from the same race state: the as-of feature rows at the end of the branch
lap (:func:`apex.simulation.snapshot.snapshot_from_features`), the same snapshot the
historical decisions use. Pace, tyre, pit-loss, safety-car, overtaking and start models are
the registered ones, exactly as for advice (:func:`apex.strategy.decision_runs.policy_setup`).

* :data:`~apex.ghost.scenario.AS_KNOWN_THEN` is the advice world: rivals follow the stop
  policy, safety cars, VSCs and retirements are drawn. Only what was known at the branch
  point is used. A planned stop within ten laps is brought forward under a new safety car.
* :data:`~apex.ghost.scenario.HINDSIGHT` keeps everything real but the car asked about:
  rivals make their real stops, the neutralisations come on the laps they came, and cars
  that retired retire on that lap. Nobody reacts to the ghost: a known limit (decision X5).
  Stops are made on the planned laps exactly, since the safety cars are known.

The car's real stops after the branch lap are Baseline's plan in both worlds.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

import polars as pl
from sqlalchemy import Engine

from apex.features.store import scan_lap_features
from apex.ghost.scenario import AS_KNOWN_THEN, HINDSIGHT, Plan
from apex.models.pace_registry import load_pace_laps
from apex.models.tyre_data import DRY_COMPOUNDS
from apex.simulation.engine import RaceSetup
from apex.simulation.snapshot import RaceSnapshot, future_stops, snapshot_from_features
from apex.strategy.decision_eval import neutral_schedule
from apex.strategy.decision_runs import DecisionContext, decision_context, policy_setup
from apex.strategy.runs import total_laps

Log = Callable[[str], None]
REACTION_LAPS = 10
"""As :attr:`apex.strategy.optimiser.OptimiserConfig.reaction_laps` (advice world only)."""
HINDSIGHT_CAUTION = 0.5
"""Share of the field stopping under one neutralisation above which a race is flagged."""


@dataclass(frozen=True)
class Race:
    """One stored race, read once for any number of ghosts."""

    event_id: str
    rows: pl.DataFrame
    """Its lap feature rows (as of the start of each lap)."""
    pace_laps: pl.DataFrame
    total_laps: int
    context: DecisionContext

    @property
    def session_id(self) -> str:
        """The race session."""
        return f"{self.event_id}-R"


def load_race(engine: Engine, data_dir: Path, event_id: str, log: Log = print) -> Race:
    """Read a race and the registered models.

    Raises:
        LookupError: when the race has no feature rows or there is no earlier season.
    """
    season, session = int(event_id[:4]), f"{event_id}-R"
    rows = (
        scan_lap_features(data_dir / "processed", (season,))
        .filter(pl.col("session_id") == session)
        .collect()
    )
    if rows.is_empty():
        raise LookupError(f"no lap feature rows for {session}")
    context = decision_context(engine, data_dir, season, log)
    total = total_laps(context.window, event_id, str(rows["circuit_id"][0]))
    pace_laps, _ = load_pace_laps(data_dir / "processed", (season,))
    return Race(event_id, rows, pace_laps.filter(pl.col("session_id") == session), total, context)


@dataclass(frozen=True)
class World:
    """A branch point, ready to simulate plans from."""

    race: Race
    kind: str
    driver_id: str
    snapshot: RaceSnapshot
    setup: RaceSetup
    baseline: Plan
    """The car's real stops after the branch lap."""
    reaction_laps: int
    notes: tuple[str, ...]
    assumptions: tuple[str, ...]


def snapshot_at(race: Race, lap: int, driver_id: str | None = None) -> RaceSnapshot:
    """The race at the end of ``lap``, as advice saw it.

    Raises:
        ValueError: for a race state the simulator does not cover.
        LookupError: when the car is not running or the lap has no rows.
    """
    if not 1 <= lap < race.total_laps - 1:
        raise ValueError(f"branch on laps 1 to {race.total_laps - 2}: a stop needs a lap left")
    rows = race.rows
    now = rows.filter(pl.col("lap") == lap + 1)
    if now.is_empty():
        raise LookupError(f"no feature rows for lap {lap + 1} of {race.session_id}")
    if now["compound"].is_in(["intermediate", "wet"]).any():
        raise ValueError("cars on wet-weather tyres: the simulator covers dry races only")
    fitted: dict[str, str] = {}
    if driver_id is not None:
        mine = rows.filter((pl.col("driver_id") == driver_id) & (pl.col("lap") == lap + 2))
        # A car that has just stopped: the tyre it took is known to its team.
        if mine.height and mine["compound"][0] in DRY_COMPOUNDS:
            fitted[driver_id] = str(mine["compound"][0])
    snapshot = snapshot_from_features(rows, lap, race.total_laps, fitted)
    if snapshot.track_status == "red":
        raise ValueError("red flag: a free tyre change is not modelled")
    if driver_id is not None:
        snapshot.car(driver_id)
    return snapshot


def real_plan(race: Race, snapshot: RaceSnapshot, driver_id: str) -> Plan:
    """The car's real stops after the branch lap."""
    stints = future_stops(
        race.context.window.inputs.strategies,
        race.event_id,
        snapshot.car(driver_id),
        snapshot.lap,
        race.total_laps,
    )
    return tuple((s.lap, s.compound) for s in stints[1:])


def _crowded_neutralisations(race: Race, lap: int) -> list[int]:
    """Laps after ``lap`` on which a large part of the field stopped under SC or VSC."""
    rows = race.rows.filter(pl.col("lap") > lap)
    stops = rows.filter(pl.col("label_is_pit_in_lap").fill_null(False))
    neutral = stops.filter(
        pl.col("label_track_status_worst").is_in(["safety_car", "vsc", "vsc_ending"])
    )
    field = rows["driver_id"].n_unique() or 1
    counts = neutral.group_by("lap").len()
    return sorted(
        int(n) for n, k in counts.select("lap", "len").iter_rows() if k / field > HINDSIGHT_CAUTION
    )


def build_world(race: Race, lap: int, driver_id: str, kind: str) -> World:
    """The world of ``kind`` at the end of ``lap`` for ``driver_id``.

    Raises:
        ValueError, LookupError: when the moment is not covered (see :func:`snapshot_at`).
    """
    snapshot = snapshot_at(race, lap, driver_id)
    setup = policy_setup(race.context, snapshot, race.pace_laps, driver_id)
    notes = list(snapshot.notes)
    assumptions: tuple[str, ...]
    if kind == AS_KNOWN_THEN:
        assumptions = (
            "rivals stop as the stop policy predicts; safety cars, VSCs and retirements are drawn",
            f"a planned stop within {REACTION_LAPS} laps is brought forward under a new safety car"
            " or VSC",
        )
        reaction = REACTION_LAPS
    elif kind == HINDSIGHT:
        setup = _hindsight(race, snapshot, setup, driver_id)
        assumptions = (
            "rivals make their real stops and do not react to the ghost",
            "safety cars and VSCs come on their real laps; real retirements happen on their lap",
            "the car asked about retires where it really did, whatever its plan",
        )
        reaction = 0
        crowded = _crowded_neutralisations(race, lap)
        if crowded:
            notes.append(
                "most of the field stopped under a neutralisation on lap "
                + ", ".join(map(str, crowded))
                + ": rivals cannot react, so staying out looks better than it would be"
            )
    else:
        raise ValueError(f"unknown world {kind!r}")
    return World(
        race,
        kind,
        driver_id,
        snapshot,
        setup,
        real_plan(race, snapshot, driver_id),
        reaction,
        tuple(notes),
        assumptions,
    )


def _hindsight(race: Race, snapshot: RaceSnapshot, setup: RaceSetup, focus: str) -> RaceSetup:
    """Real rival stops, real neutralisations and real retirements (as in decision X5)."""
    inputs = race.context.window.inputs
    results = inputs.results.filter(pl.col("event_id") == race.event_id)
    out = {
        str(d): int(n)
        for d, n in results.filter(pl.col("dnf")).select("driver_id", "laps").drop_nulls().rows()
    }
    cars = []
    for car in setup.cars:
        retire = out.get(car.driver_id)
        if car.driver_id == focus:
            cars.append(replace(car, retire_lap=retire))
            continue
        plan = future_stops(
            inputs.strategies,
            race.event_id,
            snapshot.car(car.driver_id),
            snapshot.lap,
            race.total_laps,
        )
        cars.append(replace(car, strategy=plan, policy=False, reacts=False, retire_lap=retire))
    return replace(
        setup,
        cars=tuple(cars),
        retire_per_lap=0.0,
        neutral_schedule=neutral_schedule(race.rows, race.total_laps),
    )


__all__ = [
    "HINDSIGHT_CAUTION",
    "REACTION_LAPS",
    "Race",
    "World",
    "build_world",
    "load_race",
    "real_plan",
    "snapshot_at",
]
