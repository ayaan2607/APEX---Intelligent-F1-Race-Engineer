"""Traffic and battles, inferred from gaps at the timing line (decision C3).

Rules, not a model. They look at the last :data:`LAPS` completed laps and only speak
about laps run under green, because a safety car bunches the whole field:

* **Air:** the median gap to the car ahead. Up to 1 s is ``following``, up to 2 s
  ``dirty air``, more ``clean air``. The limits are the traffic bands of the tyre model.
* **Battle:** the same car ahead, within 1 s at the line, on every one of those laps.
* **Train:** the number of cars in an unbroken queue, each within 1.5 s of the next.

A gap at the line says nothing about intent: a "battle" is a car that stayed close, not
proof that it tried to pass.
"""

from __future__ import annotations

from dataclasses import dataclass

import polars as pl

LAPS = 3
FOLLOWING_S, DIRTY_AIR_S, TRAIN_GAP_S = 1.0, 2.0, 1.5


@dataclass(frozen=True)
class Situation:
    """What the gaps of the last laps say about one car.

    Attributes:
        air: ``following``, ``dirty air`` or ``clean air``; ``None`` if not assessed.
        gap_ahead_s: Median gap to the car ahead over the laps used; ``None`` for the
            leader.
        attacking: Car ahead it has stayed close to.
        defending: Car behind that has stayed close to it.
        train: Cars in its queue, itself included (1 = alone).
        laps: Laps the assessment rests on.
        reason: Why there is no assessment.
    """

    air: str | None
    gap_ahead_s: float | None = None
    attacking: str | None = None
    defending: str | None = None
    train: int = 1
    laps: int = 0
    reason: str | None = None


def _queues(now: pl.DataFrame) -> dict[str, int]:
    """Length of each car's queue at the last line crossing."""
    sizes: dict[str, int] = {}
    queue: list[str] = []
    for driver, gap in now.sort("order_at_line").select("driver_id", "gap_s").iter_rows():
        if gap is None or gap > TRAIN_GAP_S:
            sizes.update(dict.fromkeys(queue, len(queue)))
            queue = []
        queue.append(driver)
    sizes.update(dict.fromkeys(queue, len(queue)))
    return sizes


def situations_at(rows: pl.DataFrame, lap: int) -> dict[str, Situation]:
    """Each running car's situation at the end of ``lap``.

    Args:
        rows: Feature rows of one race (row ``n`` describes the state before lap ``n``).
            Rows after ``lap + 1`` are ignored.
        lap: Laps completed.

    Returns:
        Situation per driver with a row for ``lap + 1``.
    """
    seen = rows.filter(
        pl.col("lap").is_between(lap + 2 - LAPS, lap + 1) & pl.col("order_at_line").is_not_null()
    ).with_columns(gap_s=pl.col("interval_to_ahead_at_line_ms") / 1000.0)
    ahead = seen.select(
        "lap",
        (pl.col("order_at_line") + 1).alias("order_at_line"),
        pl.col("driver_id").alias("by"),
    )
    seen = seen.join(ahead, on=["lap", "order_at_line"], how="left")
    green = pl.col("last_lap_green").fill_null(False) & (pl.col("track_status") == "green")
    out: dict[str, Situation] = {}
    queues = _queues(seen.filter(pl.col("lap") == lap + 1))
    for (driver,), car in seen.sort("lap").group_by("driver_id", maintain_order=True):
        if car["lap"][-1] != lap + 1:
            continue
        if car.height < LAPS:
            out[str(driver)] = Situation(None, reason=f"fewer than {LAPS} laps seen")
            continue
        if not car.select(green.all()).item():
            out[str(driver)] = Situation(None, reason=f"last {LAPS} laps not all green")
            continue
        size = queues.get(str(driver), 1)
        if car["order_at_line"][-1] == 1:
            out[str(driver)] = Situation("clean air", train=size, laps=LAPS)
            continue
        gaps = car["gap_s"].drop_nulls()
        if gaps.len() < LAPS:
            out[str(driver)] = Situation(None, reason="gap to the car ahead unknown")
            continue
        gap = float(gaps.median())  # type: ignore[arg-type]
        air = (
            "following"
            if gap <= FOLLOWING_S
            else "dirty air"
            if gap <= DIRTY_AIR_S
            else "clean air"
        )
        same = car["by"].null_count() == 0 and car["by"].n_unique() == 1
        close = same and float(gaps.max()) <= FOLLOWING_S  # type: ignore[arg-type]
        out[str(driver)] = Situation(
            air, round(gap, 3), str(car["by"][-1]) if close else None, train=size, laps=LAPS
        )
    for driver, found in list(out.items()):
        target = found.attacking
        if target is not None and target in out:
            out[target] = Situation(**{**out[target].__dict__, "defending": driver})
    return out


__all__ = ["DIRTY_AIR_S", "FOLLOWING_S", "LAPS", "TRAIN_GAP_S", "Situation", "situations_at"]
