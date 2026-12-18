"""Do the simulation, undercut chances and pit advice hold in a new season? (decision N1).

Two planners are compared race by race:

* ``old``: every model fitted on the earlier seasons, unchanged all season.
* ``adapted``: every model fitted again before each race, with the new season's races so
  far (:attr:`BacktestConfig.until`). With :attr:`SeasonConfig.ways` the registered models
  among them are adapted each in its own way, as they would be registered.

Both are scored on the same races with the same random numbers, by the measures of
Milestones 12 to 14: whole-race simulation from the grid, position forecasts during the
race, undercut probabilities, and pit decisions played out in the replay world.

Decision outcomes are **simulated**, never evidence of real points. The replay world is
fitted on the new season with hindsight, but only on races up to ``last_event``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
from sqlalchemy import Engine

from apex.models.practice import PracticeModel, TyreReference
from apex.models.response import binary_report
from apex.models.season_check import SHARE_PRIORS, Family, adapted_model, load_families
from apex.models.window_calibration import WindowCalibration
from apex.simulation.evaluation import SimulationConfig, evaluate_reproduction
from apex.strategy.backtest import BacktestConfig, score_attempts
from apex.strategy.decision_eval import (
    SPECIAL_RULES,
    DecisionConfig,
    EvaluationContext,
    clustered_interval,
    dry_races,
    prepare_evaluation,
    score_forecasts,
    score_race_decisions,
    summarise_decisions,
    summarise_forecasts,
)

Log = Callable[[str], None]
ARMS = ("old", "adapted")
PLANNER_FAMILIES = (
    "stop_policy",
    "response",
    "safety_car",
    "overtake",
    "pit_loss",
    "start",
    "practice_pace",
    "practice_wear",
)
"""Registered models the planner uses. It fits its tyre curve and pace window itself."""
REPLACEMENTS = {
    "pit_loss_split": "pit_loss",
    **{f"pit_loss_{s}k{k}": "pit_loss" for s in ("", "split_") for k in SHARE_PRIORS},
}
"""Variants that may take a planner model's place in :attr:`SeasonConfig.ways`."""


@dataclass(frozen=True)
class SeasonConfig:
    """What to score.

    Attributes:
        season: The new season.
        train_seasons: Earlier seasons every model learns from.
        targets: Races of ``season`` to score.
        last_event: Last race that may be used at all (by the replay world).
        iterations: Simulations per question.
        seed: Random seed, the same for both planners.
        workers: Processes for the decisions.
        decisions: Also score pit decisions (the slow part).
        ways: How the adapted planner's models use the new season, per model of
            :data:`PLANNER_FAMILIES` (names of :data:`apex.models.season_check.WAYS`);
            empty = all refitted. A key of :data:`REPLACEMENTS` replaces its model.
        refit_planner: The adapted planner also fits its tyre curve, pace window and
            calibration again with the new season's races; ``False`` keeps the old
            planner's, so the two differ only in the models of ``ways``.
    """

    season: int
    train_seasons: tuple[int, ...]
    targets: tuple[str, ...]
    last_event: str
    iterations: int = 500
    seed: int = 7
    workers: int = 1
    decisions: bool = True
    ways: Mapping[str, str] = field(default_factory=dict)
    refit_planner: bool = True

    def __post_init__(self) -> None:
        """Refuse targets outside the season or after the last allowed race."""
        wrong = [e for e in self.targets if int(e[:4]) != self.season or e > self.last_event]
        if wrong:
            raise ValueError(f"races outside {self.season} or after {self.last_event}: {wrong}")
        if self.season in self.train_seasons:
            raise ValueError("the new season is added race by race, not as a training season")
        if self.ways and sorted(REPLACEMENTS.get(n, n) for n in self.ways) != sorted(
            PLANNER_FAMILIES
        ):
            raise ValueError(f"ways needed for exactly {PLANNER_FAMILIES}")
        if not self.refit_planner and not self.ways:
            raise ValueError("without a refitted planner, ways must say what differs")

    def decision_config(self, arm: str, event_id: str) -> DecisionConfig:
        """The settings of one planner for one race."""
        old = arm == "old" or not self.refit_planner
        seasons = self.train_seasons if old else (*self.train_seasons, self.season)
        return DecisionConfig(
            train_seasons=seasons,
            test_seasons=(self.season,),
            iterations=self.iterations,
            seed=self.seed,
            events=(event_id,),
            until=None if old else event_id,
            replay_until=after(self.last_event),
        )


def use_ways(
    ctx: EvaluationContext,
    families: Mapping[str, Family],
    ways: Mapping[str, str],
    season: int,
    until: str,
) -> None:
    """Give the planner the models of ``ways`` as they stand before race ``until``."""
    found = {
        REPLACEMENTS.get(n, n): adapted_model(families[n], way, season, until)
        for n, way in ways.items()
    }
    ctx.policy = found["stop_policy"][0]
    ctx.planner.response = found["response"][0]
    wear, seen = found["practice_wear"]
    data = families["practice_wear"].data  # type: ignore[attr-defined]
    ctx.planner.bundle = replace(
        ctx.planner.bundle,
        practice=PracticeModel(
            found["practice_pace"][0][0],
            wear,
            TyreReference.from_tyres(data.tyres.filter(pl.col("event_id").is_in(seen))),
        ),
        pit=found["pit_loss"][0],
        hazard=found["safety_car"][0],
        overtake=found["overtake"][0][0],
        start=found["start"][0],
    )


@dataclass
class SeasonScores:
    """Rows of both planners (column ``arm``)."""

    simulation: pl.DataFrame
    forecasts: pl.DataFrame
    undercuts: pl.DataFrame
    decisions: pl.DataFrame
    skipped: list[str]


def after(event_id: str) -> str:
    """The event id that follows, as a cut-off."""
    season, number = event_id.split("-")
    return f"{season}-{int(number) + 1:02d}"


def _decide(
    job: tuple[str, EvaluationContext, DecisionConfig, str],
) -> tuple[str, list[dict[str, Any]], list[str]]:
    arm, ctx, config, event_id = job
    rows, skipped = score_race_decisions(ctx, config, event_id)
    return arm, rows, skipped


def _labelled(frame: pl.DataFrame, **labels: str) -> pl.DataFrame:
    """Constant columns; a frame without rows stays without rows."""
    if frame.is_empty():
        return pl.DataFrame()
    return frame.with_columns(**{k: pl.lit(v) for k, v in labels.items()})


def _simulation_row(report: dict[str, Any], event_id: str) -> dict[str, Any]:
    """The whole-race scores of one race, one column per setting and measure."""
    row: dict[str, Any] = {"event_id": event_id}
    for setting, values in report["settings"].items():
        for key in ("mae", "rps", "coverage_0.8"):
            if key in values:
                row[f"{key}/{setting}"] = float(values[key])
    time = report["race_time"].get("per_race", [])
    row["time_error_s"] = time[0]["error_s"] if time else None
    return row


def score_season(
    engine: Engine,
    data_dir: Path,
    config: SeasonConfig,
    calibration: WindowCalibration | None = None,
    log: Log = print,
) -> SeasonScores:
    """Score both planners on every target race.

    Args:
        engine: The database.
        data_dir: Root of the data folder.
        config: What to score.
        calibration: Correction of undercut probabilities, the same for both planners.
        log: Progress callback.
    """
    parts: dict[str, list[pl.DataFrame]] = {"simulation": [], "forecasts": [], "undercuts": []}
    skipped: list[str] = []
    jobs: list[tuple[str, EvaluationContext, DecisionConfig, str]] = []
    old: EvaluationContext | None = None
    families: dict[str, Family] = {}
    if config.ways:
        seasons = (*config.train_seasons, config.season)
        loaded = load_families(engine, data_dir, seasons, config.last_event, list(config.ways))
        families = {f.name: f for f in loaded}

    def add(kind: str, arm: str, frame: pl.DataFrame) -> None:
        if frame.height:
            parts[kind].append(_labelled(frame, arm=arm))

    for event_id in config.targets:
        for arm in ARMS:
            settings = config.decision_config(arm, event_id)
            if arm == "old" and old is not None:
                ctx = old
            else:
                ctx = prepare_evaluation(
                    engine, data_dir, settings, lambda _: None, config.decisions and old is None
                )
                if old is None:
                    old = ctx
                ctx.hindsight = old.hindsight
                ctx.planner.calibration = calibration
                if arm == "adapted" and config.ways:
                    use_ways(ctx, families, config.ways, config.season, event_id)
            planner = ctx.planner
            undercuts = BacktestConfig(
                train_seasons=settings.train_seasons,
                test_seasons=settings.test_seasons,
                iterations=config.iterations,
                seed=config.seed,
                until=settings.until,
                events=(event_id,),
            )
            _, scored, missing = score_attempts(planner, undercuts, lambda _: None)
            add("undercuts", arm, _labelled(scored, event_id=event_id))
            skipped += [f"{arm} undercut {m}" for m in missing]
            if event_id not in dry_races(ctx, settings):
                if arm == "old":
                    skipped.append(f"{event_id}: wet race or no data, only undercuts scored")
                continue
            whole = evaluate_reproduction(
                engine,
                data_dir,
                SimulationConfig(
                    train_seasons=settings.train_seasons,
                    test_seasons=settings.test_seasons,
                    iterations=config.iterations,
                    seed=config.seed,
                    until=settings.until,
                    events=(event_id,),
                ),
                lambda _: None,
                inputs=planner.inputs,
                bundle=planner.bundle,
            )
            skipped += [f"{arm} simulation {e}: {m}" for e, m in whole["skipped"].items()]
            if whole["races"]:
                add("simulation", arm, pl.DataFrame([_simulation_row(whole, event_id)]))
            elif arm == "old":
                skipped.append(f"{event_id}: partly wet race, not simulated from the grid")
            forecasts, missing = score_forecasts(ctx, settings, lambda _: None)
            add("forecasts", arm, forecasts)
            skipped += [f"{arm} forecast {m}" for m in missing]
            if config.decisions and event_id in SPECIAL_RULES:
                skipped.append(f"{arm} decisions {event_id}: {SPECIAL_RULES[event_id]}")
            elif config.decisions:
                jobs.append((arm, ctx, settings, event_id))
        log(f"{event_id}: forecasts and undercuts scored")

    rows: list[dict[str, Any]] = []
    log(f"scoring pit decisions: {len(jobs)} races, {config.workers} worker(s)")
    if config.workers > 1 and jobs:
        with ProcessPoolExecutor(config.workers) as pool:
            results = list(pool.map(_decide, jobs))
    else:
        results = [_decide(job) for job in jobs]
    for arm, found, missing in results:
        rows += [{"arm": arm, **row} for row in found]
        skipped += [f"{arm} decision {m}" for m in missing]
    frames = {
        k: pl.concat(v, how="diagonal_relaxed") if v else pl.DataFrame() for k, v in parts.items()
    }
    return SeasonScores(
        **frames, decisions=pl.DataFrame(rows, infer_schema_length=None), skipped=skipped
    )


def paired(
    scores: pl.DataFrame, value: str, keys: Sequence[str] = ("event_id",)
) -> dict[str, Any]:
    """Adapted minus old on the same cases, with a 90 % interval over races."""
    sides = [
        scores.filter(pl.col("arm") == arm).select(*keys, pl.col(value).cast(pl.Float64))
        for arm in ARMS
    ]
    both = sides[0].join(sides[1], on=list(keys), suffix="_adapted").drop_nulls()
    if both.is_empty():
        return {"n": 0}
    delta = (both[f"{value}_adapted"] - both[value]).to_numpy()
    low, high = clustered_interval(delta, both["event_id"].to_numpy())
    return {
        "n": both.height,
        "old": round(float(np.mean(both[value].to_numpy())), 4),
        "adapted": round(float(np.mean(both[f"{value}_adapted"].to_numpy())), 4),
        "difference": round(float(delta.mean()), 4),
        "interval90": [round(low, 4), round(high, 4)],
    }


def summarise_season(scores: SeasonScores) -> dict[str, Any]:
    """Every measure of both planners and their paired differences."""
    out: dict[str, Any] = {
        "label": "HYPOTHETICAL: decision outcomes are simulated in a replay world",
        "skipped": scores.skipped,
    }
    if scores.simulation.height:
        names = [c for c in scores.simulation.columns if "/" in c]
        out["simulation"] = {n: paired(scores.simulation, n) for n in names}
        absolute = scores.simulation.with_columns(pl.col("time_error_s").cast(pl.Float64).abs())
        out["simulation"]["abs_time_error_s"] = paired(absolute, "time_error_s")
        out["median_time_error_s"] = {
            arm: scores.simulation.filter(pl.col("arm") == arm)["time_error_s"].median()
            for arm in ARMS
        }
    if scores.forecasts.height:
        out["forecasts"] = {
            arm: summarise_forecasts(scores.forecasts.filter(pl.col("arm") == arm).drop("arm"))
            for arm in ARMS
        }
        out["forecast_difference"] = paired(
            scores.forecasts, "mae_policy", ("event_id", "fraction")
        )
    if scores.undercuts.height:
        out["undercut_difference"] = paired(
            scores.undercuts.with_columns(
                brier=(pl.col("p_calibrated") - pl.col("success").cast(pl.Float64)) ** 2
            ),
            "brier",
            ("event_id", "lap", "attacker", "defender"),
        )
        out["undercuts"] = {
            arm: {
                name: binary_report(
                    part["success"].to_numpy().astype(float), part[column].to_numpy().astype(float)
                )
                for name, column in (("known", "p_known"), ("calibrated", "p_calibrated"))
                if part[column].null_count() == 0
            }
            for arm in ARMS
            for part in [scores.undercuts.filter(pl.col("arm") == arm)]
        }
    if scores.decisions.height:
        out["decisions"] = {
            arm: summarise_decisions(scores.decisions.filter(pl.col("arm") == arm)) for arm in ARMS
        }
        out["decision_difference"] = paired(
            scores.decisions, "points_chosen", ("event_id", "lap", "kind", "driver_id")
        )
    return out


def limited(config: SeasonConfig, races: int) -> SeasonConfig:
    """The first ``races`` targets only (a trial run)."""
    return replace(config, targets=config.targets[:races])


__all__ = [
    "ARMS",
    "SeasonConfig",
    "SeasonScores",
    "after",
    "limited",
    "paired",
    "score_season",
    "summarise_season",
]
