"""Evaluation, selection and final training of the tyre model (M01).

The protocol is fixed before results are seen:

1. **Selection** on the selection seasons (default 2023-2024): race-grouped
   cross-validation of every candidate, intervals calibrated by inner race-grouped
   folds. The candidate with the lowest overall MAE wins; a boosted candidate must
   beat the best linear one by at least ``boost_margin`` (relative), otherwise the
   simpler model is kept.
2. **Forward test**: the chosen candidate and both baselines are fitted on the
   selection seasons and scored once on the test season (default 2025).
3. **Unseen circuits**: leave-one-circuit-out over all seasons.
4. **Final model**: the chosen candidate fitted on all seasons, with intervals
   calibrated by race-grouped folds of all seasons.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from apex.features import laps as lap_features
from apex.features.store import lap_feature_files, scan_lap_features
from apex.models.protocols import StintForecast, StintQuery
from apex.models.tyre import (
    BoostedModel,
    FlatModel,
    LinearModel,
    RelativeModel,
    canonical_sha256,
    model_from_spec,
    spec_label,
)
from apex.models.tyre_data import DRY_COMPOUNDS, prepare_laps
from apex.models.validation import (
    LEVELS,
    HorizonIntervals,
    cross_validate,
    evaluate_split,
    horizon_bucket,
    metrics,
    out_of_fold,
)

MODEL_NAME = "tyre"
BASELINES: tuple[dict[str, Any], ...] = ({"model": "flat"}, {"model": "global_linear"})
CANDIDATES: tuple[dict[str, Any], ...] = (
    *(
        {"model": "circuit_linear", "ridge": r, "curvature": c}
        for c in (True, False)
        for r in (1e4, 1e5, 1e6)
    ),
    *({"model": "circuit_boosted", "ridge": 1e5, "curvature": c} for c in (True, False)),
)
REFERENCE_LAP = 30
SETTLED_STINT_LAP = 10


@dataclass(frozen=True)
class TyreConfig:
    """Evaluation and training settings (hashed into the model version)."""

    selection_seasons: tuple[int, ...] = (2023, 2024)
    test_seasons: tuple[int, ...] = (2025,)
    anchor_laps: int = 3
    folds: int = 5
    inner_folds: int = 4
    boost_margin: float = 0.01
    candidates: tuple[dict[str, Any], ...] = CANDIDATES
    seed: int = 7

    @property
    def seasons(self) -> tuple[int, ...]:
        """All seasons used (selection, then test)."""
        return tuple(sorted({*self.selection_seasons, *self.test_seasons}))

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form."""
        data = asdict(self)
        data["candidates"] = [dict(c) for c in self.candidates]
        return data

    def sha256(self) -> str:
        """Hash of the settings."""
        return canonical_sha256(self.to_dict())


def _factory(spec: Mapping[str, Any], seed: int) -> Any:
    def make() -> RelativeModel:
        model = model_from_spec(spec)
        if isinstance(model, BoostedModel):
            model.seed = seed
        return model

    return make


def _table(frame: pl.DataFrame) -> list[dict[str, Any]]:
    return [
        {k: (round(v, 4) if isinstance(v, float) else v) for k, v in row.items()}
        for row in frame.iter_rows(named=True)
    ]


def _overall_mae(table: Sequence[Mapping[str, Any]]) -> float:
    return float(next(r["mae"] for r in table if r["bucket"] == "all"))


def choose(selection: Mapping[str, Sequence[Mapping[str, Any]]], margin: float) -> str:
    """Apply the selection rule to cross-validation tables keyed by spec label.

    Args:
        selection: Metrics tables of the candidates (not the baselines).
        margin: Relative MAE improvement a boosted model needs over the best linear.

    Returns:
        The chosen label.
    """
    linear = {k: v for k, v in selection.items() if not k.startswith("circuit_boosted")}
    boosted = {k: v for k, v in selection.items() if k.startswith("circuit_boosted")}
    best_linear = min(sorted(linear), key=lambda k: _overall_mae(linear[k]))
    if not boosted:
        return best_linear
    best_boosted = min(sorted(boosted), key=lambda k: _overall_mae(boosted[k]))
    if _overall_mae(boosted[best_boosted]) <= (1.0 - margin) * _overall_mae(linear[best_linear]):
        return best_boosted
    return best_linear


def evaluate(laps: pl.DataFrame, config: TyreConfig, log: Any = print) -> dict[str, Any]:
    """Run selection, the forward test and the unseen-circuit test.

    Args:
        laps: Prepared laps of all configured seasons.
        config: Settings.
        log: Progress callback (one string per step).

    Returns:
        A JSON-serialisable report.
    """
    started = time.perf_counter()
    selection_laps = laps.filter(pl.col("season").is_in(config.selection_seasons))
    test_laps = laps.filter(pl.col("season").is_in(config.test_seasons))
    specs = {spec_label(s): dict(s) for s in (*BASELINES, *config.candidates)}

    selection: dict[str, list[dict[str, Any]]] = {}
    for label, spec in specs.items():
        scored = cross_validate(
            _factory(spec, config.seed),
            selection_laps,
            config.folds,
            config.inner_folds,
            config.anchor_laps,
        )
        selection[label] = _table(metrics(scored))
        log(f"selection {label}: MAE {_overall_mae(selection[label]):.4f} s")
    candidate_labels = [spec_label(s) for s in config.candidates]
    chosen = choose({k: selection[k] for k in candidate_labels}, config.boost_margin)
    log(f"chosen {chosen}")

    compared = [spec_label(b) for b in BASELINES] + [chosen]
    forward: dict[str, list[dict[str, Any]]] = {}
    unseen: dict[str, list[dict[str, Any]]] = {}
    circuits = laps["circuit_id"].n_unique()
    for label in compared:
        factory = _factory(specs[label], config.seed)
        if test_laps.height:
            scored = evaluate_split(
                factory, selection_laps, test_laps, config.anchor_laps, config.inner_folds
            )
            forward[label] = _table(metrics(scored))
            log(f"forward {label}: MAE {_overall_mae(forward[label]):.4f} s")
        scored = cross_validate(
            factory, laps, circuits, config.inner_folds, config.anchor_laps, by="circuit_id"
        )
        unseen[label] = _table(metrics(scored))
        log(f"unseen circuits {label}: MAE {_overall_mae(unseen[label]):.4f} s")

    return {
        "config": config.to_dict(),
        "config_sha256": config.sha256(),
        "data": {
            "laps": laps.height,
            "races": laps["session_id"].n_unique(),
            "stints": laps["stint"].n_unique(),
            "circuits": circuits,
            "selection_laps": selection_laps.height,
            "test_laps": test_laps.height,
        },
        "selection": selection,
        "chosen": chosen,
        "chosen_spec": specs[chosen],
        "forward": forward,
        "unseen_circuits": unseen,
        "seconds": round(time.perf_counter() - started, 1),
    }


@dataclass
class TyreModel:
    """A fitted tyre model with calibrated intervals (implements ``DegradationModel``)."""

    spec: dict[str, Any]
    model: RelativeModel
    intervals: HorizonIntervals
    anchor_laps: int
    trained_on: dict[str, Any] = field(default_factory=dict)
    name: str = MODEL_NAME
    version: int | None = None

    def _frame(self, rows: list[dict[str, Any]]) -> pl.DataFrame:
        return pl.DataFrame(
            rows,
            schema={
                "circuit_id": pl.String,
                "compound": pl.String,
                "lap": pl.Int64,
                "age": pl.Float64,
                "stint_lap": pl.Int64,
                "track_temp_c": pl.Float64,
                "traffic_1s": pl.Boolean,
                "traffic_2s": pl.Boolean,
                "traffic_3s": pl.Boolean,
            },
        )

    def _known(self, circuit_id: str) -> bool:
        circuits = getattr(self.model, "circuits", None)
        return bool(circuits) and circuit_id in (circuits or [])

    def stint_forecast(self, query: StintQuery) -> StintForecast:
        """Expected change from the reference lap over the next laps, with intervals."""
        if query.compound not in DRY_COMPOUNDS:
            raise ValueError(f"no tyre model for compound {query.compound!r}")
        if query.laps_ahead < 1:
            raise ValueError("laps_ahead must be at least 1")
        rows = [
            {
                "circuit_id": query.circuit_id,
                "compound": query.compound,
                "lap": query.lap + h,
                "age": query.tyre_age_laps + h,
                "stint_lap": query.stint_lap + h,
                "track_temp_c": query.track_temp_c,
                "traffic_1s": query.traffic_1s,
                "traffic_2s": query.traffic_2s,
                "traffic_3s": query.traffic_3s,
            }
            for h in range(query.laps_ahead + 1)
        ]
        values = self.model.relative(self._frame(rows))
        deltas = values[1:] - values[0]
        horizons = tuple(range(1, query.laps_ahead + 1))
        intervals: dict[float, tuple[tuple[float, ...], tuple[float, ...]]] = {}
        for level in LEVELS:
            bounds = [self.intervals.bounds[horizon_bucket(h)][str(level)] for h in horizons]
            intervals[level] = (
                tuple(float(d + b[0]) for d, b in zip(deltas, bounds, strict=True)),
                tuple(float(d + b[1]) for d, b in zip(deltas, bounds, strict=True)),
            )
        return StintForecast(
            laps_ahead=horizons,
            mean_delta_s=tuple(float(d) for d in deltas),
            intervals=intervals,
            circuit_known=self._known(query.circuit_id),
        )

    def tyre_delta(
        self,
        circuit_id: str,
        compound: str,
        ages: Sequence[float],
        reference_age: float,
        track_temp_c: float,
    ) -> tuple[float, ...]:
        """Change from tyre age alone: lap, stint lap and conditions held fixed."""
        rows = [
            {
                "circuit_id": circuit_id,
                "compound": compound,
                "lap": REFERENCE_LAP,
                "age": float(age),
                "stint_lap": SETTLED_STINT_LAP,
                "track_temp_c": track_temp_c,
                "traffic_1s": False,
                "traffic_2s": False,
                "traffic_3s": False,
            }
            for age in (reference_age, *ages)
        ]
        values = self.model.relative(self._frame(rows))
        return tuple(float(v - values[0]) for v in values[1:])

    def save(self, directory: Path) -> Path:
        """Write ``model.json`` (and ``booster.joblib`` for a boosted model).

        Returns:
            The path of ``model.json``.
        """
        directory.mkdir(parents=True, exist_ok=True)
        if isinstance(self.model, BoostedModel):
            import joblib

            joblib.dump(self.model.booster, directory / "booster.joblib")
            params = {
                "model": "boosted",
                "base": self.model.base.to_dict(),
                **{k: getattr(self.model, k) for k in _BOOSTED_FIELDS},
            }
        elif isinstance(self.model, (LinearModel, FlatModel)):
            params = self.model.to_dict()
        else:
            raise TypeError(f"cannot save {type(self.model).__name__}")
        document = {
            "name": self.name,
            "spec": self.spec,
            "parameters": params,
            "intervals": self.intervals.to_dict(),
            "anchor_laps": self.anchor_laps,
            "trained_on": self.trained_on,
        }
        path = directory / "model.json"
        path.write_text(json.dumps(document, sort_keys=True, indent=1) + "\n", encoding="utf-8")
        return path

    @classmethod
    def load(cls, path: Path, version: int | None = None) -> TyreModel:
        """Read a model written by :meth:`save` (``path`` is ``model.json``)."""
        document = json.loads(path.read_text(encoding="utf-8"))
        params = document["parameters"]
        model: RelativeModel
        if params["model"] == "flat":
            model = FlatModel()
        elif params["model"] == "linear":
            model = LinearModel.from_dict(params)
        elif params["model"] == "boosted":
            import joblib

            model = BoostedModel(
                base=LinearModel.from_dict(params["base"]),
                **{k: params[k] for k in _BOOSTED_FIELDS},
            )
            model.booster = joblib.load(path.parent / "booster.joblib")
        else:
            raise ValueError(f"unknown saved model {params['model']!r}")
        return cls(
            spec=document["spec"],
            model=model,
            intervals=HorizonIntervals.from_dict(document["intervals"]),
            anchor_laps=document["anchor_laps"],
            trained_on=document["trained_on"],
            version=version,
        )


_BOOSTED_FIELDS = (
    "max_iter",
    "learning_rate",
    "max_depth",
    "min_samples_leaf",
    "seed",
    "name",
    "circuits",
)


def train_final(laps: pl.DataFrame, spec: Mapping[str, Any], config: TyreConfig) -> TyreModel:
    """Fit the chosen specification on all laps and calibrate its intervals."""
    factory = _factory(spec, config.seed)
    calibration = out_of_fold(factory, laps, config.folds, config.anchor_laps)
    model = factory()
    model.fit(laps)
    return TyreModel(
        spec=dict(spec),
        model=model,
        intervals=HorizonIntervals.calibrate(calibration),
        anchor_laps=config.anchor_laps,
        trained_on={
            "seasons": sorted(laps["season"].unique().to_list()),
            "laps": laps.height,
            "races": laps["session_id"].n_unique(),
        },
    )


def file_sha256(path: Path) -> str:
    """SHA-256 of a file's bytes."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def training_data_sha256(processed_root: Path, seasons: Sequence[int]) -> tuple[str, int]:
    """Hash of the feature files a model is built from (paths and contents).

    Returns:
        The hash and the number of files.
    """
    files = lap_feature_files(processed_root, seasons)
    entries = [[p.relative_to(processed_root).as_posix(), file_sha256(p)] for p in files]
    return canonical_sha256(entries), len(files)


def load_laps(processed_root: Path, seasons: Sequence[int]) -> tuple[pl.DataFrame, dict[str, int]]:
    """Prepared laps of the given seasons from the feature store."""
    prepared = prepare_laps(scan_lap_features(processed_root, seasons))
    return prepared.laps, prepared.excluded


FEATURE_SET = lap_features.FEATURE_SET
FEATURE_SET_VERSION = lap_features.VERSION


def predictions_equal(a: TyreModel, b: TyreModel, laps: pl.DataFrame) -> bool:
    """Whether two models give the same values on ``laps`` (to 1e-9 s)."""
    return bool(np.allclose(a.model.relative(laps), b.model.relative(laps), rtol=0, atol=1e-9))


__all__ = [
    "BASELINES",
    "CANDIDATES",
    "FEATURE_SET",
    "FEATURE_SET_VERSION",
    "MODEL_NAME",
    "TyreConfig",
    "TyreModel",
    "choose",
    "evaluate",
    "file_sha256",
    "load_laps",
    "predictions_equal",
    "train_final",
    "training_data_sha256",
]
