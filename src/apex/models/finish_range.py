"""Correction of simulated finishing distributions (Milestone 32, decision Q10).

The simulator's finishing ranges are too wide early in a race and too narrow late, mostly
because of events it does not simulate (penalties added after the flag, disqualifications,
crashes). The corrected distribution is

``(1 - w) * p^a / sum(p^a) + w * blur(p)``

where ``blur`` spreads each place over its neighbours (two-sided geometric, scale 2 places)
within the field, and ``log a`` and ``logit w`` are linear in the share of the race left.
Four coefficients, fitted by log loss on the real finishes of whole seasons. It is used only
in the worlds where it met its targets on a later season (``docs/models/ghost.md``).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import Engine

from apex.core.clock import Clock
from apex.models.registry import (
    _existing,
    _insert_version,
    _next_version,
    checked_artefact,
    model_versions,
    models_root,
)
from apex.models.tyre import canonical_sha256

NAME = "finish_range"
BLUR_PLACES = 2.0


@dataclass(frozen=True)
class FinishRange:
    """The correction and the ghost worlds it was adopted for.

    Attributes:
        coef: ``log a`` at half distance and its slope, ``logit w`` at half distance and its
            slope (slopes per share of the race left).
        worlds: Worlds whose distributions it corrects.
        seasons: Seasons it was fitted on.
        version: Its registered version.
    """

    coef: tuple[float, float, float, float]
    worlds: tuple[str, ...]
    seasons: tuple[int, ...]
    version: int = 0

    def apply(self, counts: np.ndarray, share_left: float) -> np.ndarray:
        """Corrected chances of each place from the simulated counts of each place."""
        p = np.asarray(counts, dtype=float)
        if p.ndim != 1 or p.sum() <= 0:
            raise ValueError("counts of simulated places are needed")
        p = p / p.sum()
        x = share_left - 0.5
        power = float(np.exp(self.coef[0] + self.coef[1] * x))
        mixed = float(1.0 / (1.0 + np.exp(-(self.coef[2] + self.coef[3] * x))))
        shaped = np.where(p > 0, p**power, 0.0)
        places = np.arange(p.size)
        blurred = p @ np.exp(-np.abs(places[:, None] - places[None, :]) / BLUR_PLACES)
        return np.asarray(
            (1.0 - mixed) * shaped / shaped.sum() + mixed * blurred / blurred.sum(),
            dtype=np.float64,
        )


def place_quantiles(chances: np.ndarray) -> dict[str, float]:
    """10 %, median and 90 % places of a distribution over places 1, 2, ..."""
    below = np.cumsum(chances)
    return {
        name: float(np.searchsorted(below, level - 1e-9) + 1)
        for name, level in (("p10", 0.1), ("median", 0.5), ("p90", 0.9))
    }


def register_finish_range(
    engine: Engine,
    data_dir: Path,
    model: FinishRange,
    *,
    data_sha256: str,
    rows: int,
    metrics: dict[str, Any],
    code_version: str,
    clock: Clock,
) -> int:
    """Store a fitted correction as a new version (or find the same one)."""
    config = {"worlds": list(model.worlds), "seasons": list(model.seasons), "blur": BLUR_PLACES}
    config_sha = canonical_sha256(config)
    existing = _existing(engine, NAME, config_sha, data_sha256, code_version)
    if existing is not None:
        return int(existing["version"])
    version = _next_version(engine, NAME)
    folder = models_root(data_dir) / NAME / f"v{version}"
    folder.mkdir(parents=True, exist_ok=True)
    artefact = folder / "model.json"
    payload = {"name": NAME, "version": version, "coef": list(model.coef), **config}
    artefact.write_text(json.dumps(payload, sort_keys=True, indent=1) + "\n", "utf-8")
    _insert_version(
        engine,
        data_dir,
        name=NAME,
        version=version,
        description="Correction of simulated finishing distributions by distance left",
        spec={"kind": "power and blur", "coefficients": 4},
        config=config,
        config_sha256=config_sha,
        data_sha256=data_sha256,
        files=0,
        rows=rows,
        metrics=metrics,
        artefact=artefact,
        code_version=code_version,
        seed=0,
        run_id=None,
        clock=clock,
        feature_set=None,
    )
    return version


def load_finish_range(engine: Engine, data_dir: Path) -> FinishRange | None:
    """The newest registered correction, its hash checked (``None``: none registered)."""
    rows = model_versions(engine, NAME)
    if not rows:
        return None
    path = checked_artefact(data_dir, rows[-1])
    found = json.loads(path.read_text(encoding="utf-8"))
    a, b, c, d = (float(v) for v in found["coef"])
    return FinishRange(
        (a, b, c, d),
        tuple(found["worlds"]),
        tuple(int(s) for s in found["seasons"]),
        int(rows[-1]["version"]),
    )


__all__ = [
    "NAME",
    "FinishRange",
    "load_finish_range",
    "place_quantiles",
    "register_finish_range",
]
