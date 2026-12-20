"""The tyre curve updated with the season's own races (``docs/models/season-wear.md``).

Wear changes between seasons. The versions here start from a curve of earlier seasons and use
only the races given as ``season``; the caller passes races before the one being advised.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace

import numpy as np
import polars as pl

from apex.models.pace import DEFAULT_TYRE_SPEC
from apex.models.tyre import FloatArray, LinearModel, fit_within, model_from_spec
from apex.models.tyre_data import DRY_COMPOUNDS

OLD = "old"
COPIES = {"refit_1": 1, "refit_3": 3, "refit_10": 10}
RATE = "rate"
VERSIONS = (OLD, *COPIES, RATE)
"""In the order in which a later one must beat an earlier one."""
PRIOR_RACES = 2.0
MIN_RACES = 4
MIN_SOFT_LAPS = 50
Z_ONE_SIDED = 1.645
OWN_AGES = (6, 15)
OLD_AGE = 16
MIN_OWN_LAPS = 4
MIN_OLD_LAPS = 3
MIN_IMPROVEMENT = 0.005
TERMS = ("fuel_track", *(f"wear_{c}" for c in DRY_COMPOUNDS))
Refit = Callable[[pl.DataFrame], LinearModel]


def wear_change(tyre: LinearModel, season: pl.DataFrame) -> dict[str, float]:
    """Change of the lap and wear terms (s per lap) that the season's laps ask for."""
    compound = season["compound"].to_numpy()
    age = season["age"].to_numpy().astype(np.float64)
    columns = [season["lap"].to_numpy().astype(np.float64)]
    columns += [age * (compound == c) for c in DRY_COMPOUNDS]
    columns += [(compound == c).astype(np.float64) for c in DRY_COMPOUNDS[1:]]
    x: FloatArray = np.column_stack(columns)
    _, groups = np.unique(season["group"].to_numpy().astype(str), return_inverse=True)
    beta = fit_within(
        x,
        season["y"].to_numpy() - tyre.relative(season),
        groups.astype(np.int64),
        int(groups.max()) + 1,
        np.full(x.shape[1], 1e-6),
        tyre.huber_delta,
    )
    return {name: float(b) for name, b in zip(TERMS, beta, strict=False)}


def updated_tyre(
    version: str,
    tyre: LinearModel,
    season: pl.DataFrame,
    earlier: pl.DataFrame,
    refit: Refit,
) -> LinearModel:
    """The curve of ``version`` (see :data:`VERSIONS`).

    Args:
        version: Which update.
        tyre: The curve of earlier seasons.
        season: Clean laps of this season's races so far (may be empty).
        earlier: Clean laps ``tyre`` was fitted on.
        refit: Fits a new curve of the same kind on given laps.
    """
    if version not in VERSIONS:
        raise ValueError(f"unknown version {version!r}")
    if version == OLD or season.is_empty():
        return tyre
    if version in COPIES:
        return refit(pl.concat([earlier, *[season] * COPIES[version]]))
    races = season["session_id"].n_unique()
    share = races / (races + PRIOR_RACES)
    change = wear_change(tyre, season)
    coef = [c + share * change.get(n, 0.0) for n, c in zip(tyre.columns, tyre.coef, strict=True)]
    return replace(tyre, coef=coef)


def soft_wears_less(tyre: LinearModel, season: pl.DataFrame) -> bool:
    """Whether this season's softs clearly wear less than ``tyre`` says."""
    soft = season.filter(pl.col("compound") == "soft").group_by("session_id").len()
    races = sorted(soft.filter(pl.col("len") >= MIN_SOFT_LAPS)["session_id"].to_list())
    n = len(races)
    if n < MIN_RACES:
        return False
    used = season.filter(pl.col("session_id").is_in(races))
    change = wear_change(tyre, used)["wear_soft"]
    without = np.array(
        [wear_change(tyre, used.filter(pl.col("session_id") != r))["wear_soft"] for r in races]
    )
    error = float(np.sqrt((n - 1) / n * np.sum((without - without.mean()) ** 2)))
    return change + Z_ONE_SIDED * error < 0


def wear_errors(tyre: LinearModel, race: pl.DataFrame) -> pl.DataFrame:
    """``compound, error`` per stint of one race: how far off the curve's loss on old tyres is."""
    stint = ["driver_id", "stint", "compound"]
    young = pl.col("age").is_between(*OWN_AGES)
    old = pl.col("age") >= OLD_AGE
    return (
        race.with_columns(missed=pl.Series(race["y"].to_numpy() - tyre.relative(race)))
        .with_columns(left=pl.col("missed") - pl.col("missed").median().over("lap"))
        .group_by(stint, maintain_order=True)
        .agg(
            young=pl.col("left").filter(young).median(),
            old=pl.col("left").filter(old).median(),
            n_young=young.sum(),
            n_old=old.sum(),
        )
        .filter((pl.col("n_young") >= MIN_OWN_LAPS) & (pl.col("n_old") >= MIN_OLD_LAPS))
        .select("compound", error=(pl.col("old") - pl.col("young")).abs())
    )


def fit_curve(laps: pl.DataFrame) -> LinearModel:
    """The planner's kind of curve on ``laps`` (as :meth:`apex.models.race_pace.RacePace.fit`)."""
    tyre = model_from_spec(DEFAULT_TYRE_SPEC)
    if not isinstance(tyre, LinearModel):
        raise ValueError("a linear tyre specification is needed")
    tyre.fit(laps)
    return tyre


def wear_test(earlier: pl.DataFrame, season: pl.DataFrame, races: Sequence[str]) -> pl.DataFrame:
    """Mean wear error of every version at every race of ``races``.

    Args:
        earlier: Clean laps of earlier seasons.
        season: Clean laps of the season's dry races; each race sees only those before it.
        races: Session ids to score, all in ``season``.

    Returns:
        ``session_id, version, compound, stints, error, seen, flexible``; compound ``all`` is
        what the rule uses, ``seen`` the number of races before this one.
    """
    old = fit_curve(earlier)
    rows = []
    for race in sorted(races):
        before = season.filter(pl.col("session_id") < race)
        laps = season.filter(pl.col("session_id") == race)
        flexible = soft_wears_less(old, before)
        for version in VERSIONS:
            found = wear_errors(updated_tyre(version, old, before, earlier, fit_curve), laps)
            for compound in ("all", *DRY_COMPOUNDS):
                part = found.filter((pl.col("compound") == compound) | (compound == "all"))
                if part.height:
                    rows.append(
                        {
                            "session_id": race,
                            "version": version,
                            "compound": compound,
                            "stints": part.height,
                            "error": float(part["error"].mean()),  # type: ignore[arg-type]
                            "seen": before["session_id"].n_unique(),
                            "flexible": flexible,
                        }
                    )
    return pl.DataFrame(rows)


def errors_of(test: pl.DataFrame, compound: str = "all") -> dict[str, np.ndarray]:
    """Error per race of each version, races in the same order."""
    part = test.filter(pl.col("compound") == compound).sort("session_id")
    return {v: part.filter(pl.col("version") == v)["error"].to_numpy() for v in VERSIONS}


def choose_version(errors: Mapping[str, np.ndarray]) -> str:
    """The frozen rule: mean error per race of each version, races in the same order."""
    best = OLD
    for version in VERSIONS[1:]:
        new, now = errors[version], errors[best]
        lower = new.mean() <= (1 - MIN_IMPROVEMENT) * now.mean()
        if lower and (new < now).mean() > 0.5:
            best = version
    return best


__all__ = [
    "OLD",
    "VERSIONS",
    "choose_version",
    "errors_of",
    "fit_curve",
    "soft_wears_less",
    "updated_tyre",
    "wear_change",
    "wear_errors",
    "wear_test",
]
