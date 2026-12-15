"""Start model: positions after lap 1 from the grid (decision S2).

Kinds:

* ``grid``: no change (baseline);
* ``bucket``: each car's change from the grid drawn from the changes seen at its
  grid bucket (five buckets of four slots);
* ``latent``: each car's score ``(1 - w) * grid + w * form_rank + noise``, with a
  noise spread growing linearly from the front row to the back, ranked within the
  race. ``form_rank`` is the car's rank by season form (as-of, from earlier races).

Probabilistic kinds are scored with the ranked probability score over positions,
drawn by Monte Carlo; positions are compared among the cars that completed lap 1.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import polars as pl

from apex.models.validation import grouped_folds

START_KINDS = ("grid", "bucket", "latent")
BUCKET = 4
DRAWS = 400
SPREAD_GRID = tuple(np.round(np.arange(0.5, 4.01, 0.25), 2))
SLOPE_GRID = (0.0, 0.5, 1.0, 1.5, 2.0)
WEIGHT_GRID = (0.0, 0.1, 0.2, 0.3, 0.4)


def start_table(grids: pl.DataFrame, lap1: pl.DataFrame, form: pl.DataFrame) -> pl.DataFrame:
    """One row per starter: grid, form rank, lap-1 position (null when not completed).

    Args:
        grids: :func:`apex.models.race_data.load_grids`.
        lap1: :func:`apex.models.race_data.lap_one`.
        form: :func:`apex.models.practice.season_form` (``form`` in percent).
    """
    table = (
        grids.join(
            lap1.select("event_id", "driver_id", "lap1_position"),
            on=["event_id", "driver_id"],
            how="left",
        )
        .join(
            form.select("event_id", "driver_id", "form"), on=["event_id", "driver_id"], how="left"
        )
        .filter(pl.col("event_id").is_in(lap1["event_id"].unique().to_list()))
    )
    # Drivers without form rank between the cars around them on the grid.
    return table.with_columns(
        form_rank=pl.coalesce("form", pl.lit(None))
        .rank("ordinal")
        .over("event_id")
        .cast(pl.Float64)
        .fill_null(pl.col("grid").cast(pl.Float64))
    ).sort("event_id", "grid")


@dataclass
class StartModel:
    """Positions after lap 1 (see the module docstring)."""

    kind: str = "latent"
    spread: float = 2.0
    slope: float = 1.0
    weight: float = 0.2
    changes: dict[str, list[int]] = field(default_factory=dict)
    retire_lap1: float = 0.0
    seed: int = 7

    def __post_init__(self) -> None:
        """Reject an unknown kind."""
        if self.kind not in START_KINDS:
            raise ValueError(f"unknown start model {self.kind!r}")

    def sd(self, grid: np.ndarray, field_size: int) -> np.ndarray:
        """Noise spread of each grid slot (positions)."""
        rel = (grid - 1) / max(field_size - 1, 1)
        return np.asarray(self.spread * (1.0 + self.slope * rel), dtype=np.float64)

    def scores(
        self, grid: np.ndarray, form_rank: np.ndarray, rng: np.random.Generator, draws: int
    ) -> np.ndarray:
        """Latent scores, shape ``(draws, cars)``; lower starts lap 2 further ahead."""
        n = grid.size
        if self.kind == "grid":
            return np.broadcast_to(grid.astype(float), (draws, n)).copy()
        if self.kind == "bucket":
            out = np.empty((draws, n))
            for i, g in enumerate(grid):
                pool = np.asarray(self.changes.get(str((int(g) - 1) // BUCKET), [0]), dtype=float)
                out[:, i] = g + rng.choice(pool, size=draws) + rng.uniform(-0.01, 0.01, draws)
            return out
        centre = (1 - self.weight) * grid + self.weight * form_rank
        noise = rng.standard_normal((draws, n)) * self.sd(grid.astype(float), n)
        return np.asarray(centre + noise, dtype=np.float64)

    def positions(
        self, grid: np.ndarray, form_rank: np.ndarray, rng: np.random.Generator, draws: int
    ) -> np.ndarray:
        """Lap-1 positions (1-based ranks of the scores), shape ``(draws, cars)``."""
        score = self.scores(grid, form_rank, rng, draws)
        return np.asarray(np.argsort(np.argsort(score, axis=1), axis=1) + 1, dtype=np.int64)

    def fit(self, table: pl.DataFrame) -> None:
        """Fit to starters with a lap-1 position (and the lap-1 retirement rate)."""
        self.retire_lap1 = float(np.mean(table["lap1_position"].is_null().to_numpy()))
        done = table.drop_nulls("lap1_position")
        changes = done.with_columns(
            change=pl.col("lap1_position") - pl.col("grid"),
            bucket=((pl.col("grid") - 1) // BUCKET).cast(pl.String),
        )
        self.changes = {
            str(b): part["change"].to_list() for (b,), part in changes.group_by("bucket")
        }
        if self.kind != "latent":
            return
        best: tuple[float, float, float, float] | None = None
        for weight in WEIGHT_GRID:
            for slope in SLOPE_GRID:
                for spread in SPREAD_GRID:
                    trial = StartModel("latent", spread, slope, weight, seed=self.seed)
                    score = start_rps(trial, table)
                    if best is None or score < best[0]:
                        best = (score, spread, slope, weight)
        assert best is not None
        _, self.spread, self.slope, self.weight = best

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form."""
        return {
            "kind": self.kind,
            "spread": self.spread,
            "slope": self.slope,
            "weight": self.weight,
            "changes": self.changes,
            "retire_lap1": self.retire_lap1,
            "seed": self.seed,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> StartModel:
        """Rebuild from :meth:`to_dict`."""
        return cls(
            kind=str(data["kind"]),
            spread=float(data["spread"]),
            slope=float(data["slope"]),
            weight=float(data["weight"]),
            changes={k: [int(x) for x in v] for k, v in data["changes"].items()},
            retire_lap1=float(data["retire_lap1"]),
            seed=int(data["seed"]),
        )


def rps(samples: np.ndarray, actual: np.ndarray) -> float:
    """Mean ranked probability score of position samples ``(draws, cars)``."""
    n = actual.size
    if n < 2:
        return 0.0
    levels = np.arange(1, n + 1)
    pred = (samples[:, :, None] <= levels[None, None, :]).mean(axis=0)
    obs = (actual[:, None] <= levels[None, :]).astype(float)
    return float(np.mean(np.sum((pred - obs) ** 2, axis=1) / (n - 1)))


def _race_samples(
    model: StartModel, race: pl.DataFrame, rng: np.random.Generator, draws: int
) -> tuple[np.ndarray, np.ndarray]:
    """Samples ranked among the cars that completed lap 1, and their actual positions."""
    grid = race["grid"].to_numpy().astype(float)
    form_rank = race["form_rank"].to_numpy().astype(float)
    score = model.scores(grid, form_rank, rng, draws)
    done = race["lap1_position"].is_not_null().to_numpy()
    sub = score[:, done]
    samples = np.argsort(np.argsort(sub, axis=1), axis=1) + 1
    actual = race.filter(pl.col("lap1_position").is_not_null())["lap1_position"].rank("ordinal")
    return samples, actual.to_numpy().astype(int)


def start_rps(model: StartModel, table: pl.DataFrame, draws: int = DRAWS) -> float:
    """Mean RPS over races (common random numbers through the model's seed)."""
    rng = np.random.default_rng(model.seed)
    scores = []
    for _, race in table.group_by("event_id", maintain_order=True):
        samples, actual = _race_samples(model, race, rng, draws)
        scores.append(rps(samples, actual))
    return float(np.mean(scores))


def start_metrics(model: StartModel, table: pl.DataFrame, draws: int = DRAWS) -> dict[str, Any]:
    """RPS, MAE of the median position and coverage of the 80 % position interval."""
    rng = np.random.default_rng(model.seed + 1)
    rows = []
    for _, race in table.group_by("event_id", maintain_order=True):
        samples, actual = _race_samples(model, race, rng, draws)
        median = np.median(samples, axis=0)
        low, high = np.quantile(samples, [0.1, 0.9], axis=0)
        rows.append(
            {
                "rps": rps(samples, actual),
                "abs": np.abs(median - actual),
                "inside": (actual >= low) & (actual <= high),
                "front": (
                    race.filter(pl.col("lap1_position").is_not_null())["grid"] <= 10
                ).to_numpy(),
            }
        )
    errors = np.concatenate([r["abs"] for r in rows])
    inside = np.concatenate([r["inside"] for r in rows])
    front = np.concatenate([r["front"] for r in rows])
    return {
        "races": len(rows),
        "cars": int(errors.size),
        "rps": round(float(np.mean([r["rps"] for r in rows])), 5),
        "mae": round(float(np.mean(errors)), 4),
        "mae_top10_grid": round(float(np.mean(errors[front])), 4),
        "mae_rest": round(float(np.mean(errors[~front])), 4),
        "coverage_0.8": round(float(np.mean(inside)), 4),
    }


def evaluate_start(
    table: pl.DataFrame, selection: Sequence[str], test: Sequence[str], folds: int
) -> dict[str, Any]:
    """Event-grouped CV on ``selection`` events and a forward test on ``test`` events."""
    cv: dict[str, list[pl.DataFrame]] = {}
    report: dict[str, Any] = {"cv": {}, "forward": {}}
    for kind in START_KINDS:
        parts = []
        for held in grouped_folds(list(selection), folds):
            model = StartModel(kind)
            model.fit(
                table.filter(pl.col("event_id").is_in(selection) & ~pl.col("event_id").is_in(held))
            )
            parts.append((model, table.filter(pl.col("event_id").is_in(held))))
        cv[kind] = [p[1] for p in parts]
        metrics = [start_metrics(m, t) for m, t in parts]
        weights = np.array([m["races"] for m in metrics], dtype=float)
        report["cv"][kind] = {
            key: round(float(np.average([m[key] for m in metrics], weights=weights)), 5)
            for key in ("rps", "mae", "mae_top10_grid", "mae_rest", "coverage_0.8")
        }
        if test:
            model = StartModel(kind)
            model.fit(table.filter(pl.col("event_id").is_in(selection)))
            report["forward"][kind] = start_metrics(
                model, table.filter(pl.col("event_id").is_in(test))
            )
    probabilistic = [k for k in START_KINDS if k != "grid"]
    report["chosen"] = min(probabilistic, key=lambda k: report["cv"][k]["rps"])
    return report


__all__ = [
    "START_KINDS",
    "StartModel",
    "evaluate_start",
    "rps",
    "start_metrics",
    "start_rps",
    "start_table",
]
