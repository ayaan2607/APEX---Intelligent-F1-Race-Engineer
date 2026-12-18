"""Races with a known pit loss, to judge how stop losses are measured (decision N10).

APEX's race simulator neutralises one lap number for every car at once, so it cannot show what
happens when cars drive a lap at different moments. This small generator runs on clock time:
the track slows at one moment for everyone, and the loss of every stop is known. Settings and
the choice rule are fixed in ``docs/models/stop-measurement.md``.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import polars as pl

from apex.models.pit_loss import stop_losses
from apex.models.stop_moment import CAR, WINDOWS, lap_clock, moment_losses

CARS = 20
LAPS = 50
STEP_S = 0.5
DELTA = 1.35
QUEUE = 1.6
QUEUE_GAP = 0.004
PLACE_PACE = 0.0012
NOISE_S = 0.4
WEAR_S = 0.03
STOP_SHARE = 0.4
PRESENT = "present"
TOLERANCE = 0.05


def _race(rng: np.random.Generator, number: int) -> tuple[list[Any], list[Any], list[Any]]:
    """Lap rows, pit rows and true losses of one race."""
    session = f"2000-{number:04d}-R"
    base = rng.uniform(75.0, 100.0)
    section = rng.uniform(0.05, 0.15)
    green_loss = rng.uniform(18.0, 26.0)
    entry, length = 1.0 - section / 2.0, LAPS * base
    pace = 1.0 + PLACE_PACE * np.arange(CARS)
    kind = "safety_car" if rng.random() < 0.5 else "vsc"
    begin = rng.uniform(0.15, 0.75) * length
    end = begin + (rng.uniform(240, 600) if kind == "safety_car" else rng.uniform(60, 180))
    planned = rng.integers(8, LAPS - 8, CARS)
    reacts = rng.random(CARS) < STOP_SHARE
    noise = rng.normal(0.0, NOISE_S, (CARS, LAPS + 2))

    done = -0.0015 * np.arange(CARS)  # race distance in laps, from the grid
    age = np.ones(CARS)
    fitted = np.ones(CARS)
    in_pit = np.zeros(CARS, dtype=bool)
    pit_left, pit_speed = np.zeros(CARS), np.zeros(CARS)
    crossed: list[list[float]] = [[0.0] for _ in range(CARS)]
    stops: list[dict[str, Any]] = []
    open_stop: dict[int, dict[str, Any]] = {}
    time = 0.0
    while min(len(c) for c in crossed) <= LAPS and time < 3.0 * length:
        neutral = begin <= time < end
        lap = np.clip(np.floor(done).astype(int) + 1, 1, LAPS + 1)
        age = lap - fitted + 1.0
        own = base * pace + noise[np.arange(CARS), lap] + WEAR_S * age
        speed = 1.0 / own
        if neutral:
            speed = np.full(CARS, 1.0 / (DELTA * base))
            if kind == "safety_car":
                leader = int(np.argmax(done))
                behind = np.mod(done[leader] - done, 1.0)
                limit, previous = 1.0 / (QUEUE * base), 0.0
                for car in np.argsort(behind, kind="stable"):
                    if in_pit[car]:
                        continue
                    if car == leader:
                        speed[car] = limit
                        previous = 0.0
                        continue
                    room = max(0.0, behind[car] - previous - QUEUE_GAP)
                    speed[car] = min(speed[car], limit + room / STEP_S)
                    previous = behind[car] + (limit - speed[car]) * STEP_S
        at = done - np.floor(done)
        moved = done + speed * STEP_S
        enters = (
            ~in_pit & (done > 0) & (at < entry) & (moved - np.floor(done) >= entry) & (lap < LAPS)
        )
        for car in np.flatnonzero(enters):
            early = neutral and bool(reacts[car])
            if not early and lap[car] != planned[car]:
                continue
            if early:
                reacts[car] = False
            slow = float(rng.uniform(5, 30)) if rng.random() < 0.05 else 0.0
            lane = green_loss + section * base + float(rng.normal(0.0, 1.0)) + slow
            entered = time + (entry - at[car]) / speed[car]
            open_stop[int(car)] = {
                "session_id": session,
                "driver_id": f"d{car:02d}",
                "lap": int(lap[car]),
                "lane_s": lane,
                "kind": kind if neutral else "green",
                "truth": lane - section / float(speed[car]),
                "_neutral": neutral,
                "_out": entered + lane,
            }
            in_pit[car] = True
            pit_speed[car] = section / lane
            # Distance at the end of this step: part on track, part in the lane.
            moved[car] = np.floor(done[car]) + entry + pit_speed[car] * (time + STEP_S - entered)
            pit_left[car] = entered + lane
        inside = in_pit & ~enters
        moved = np.where(inside, done + pit_speed * STEP_S, moved)
        for car in np.flatnonzero(in_pit):
            if pit_left[car] <= time + STEP_S:
                in_pit[car] = False
                fitted[car] = np.floor(done[car] + 1e-9) + 1.0
                stop = open_stop.pop(int(car))
                stop["clear"] = stop.pop("_neutral") == bool(begin <= stop.pop("_out") < end)
                stops.append(stop)
        for car in np.flatnonzero(np.floor(moved) > np.floor(np.maximum(done, 0.0))):
            line = np.floor(moved[car])
            part = (line - done[car]) / (moved[car] - done[car])
            crossed[car].append(time + STEP_S * float(part))
        done = moved
        time += STEP_S
    laps = [
        {
            "session_id": session,
            "circuit_id": session,
            "season": 2000,
            "driver_id": f"d{car:02d}",
            "lap": n,
            "y": line[n] - line[n - 1],
        }
        for car, line in enumerate(crossed)
        for n in range(1, min(len(line) - 1, LAPS) + 1)
    ]
    pits = [
        {k: s[k] for k in ("session_id", "driver_id", "lap", "lane_s")}
        | {"circuit_id": session, "season": 2000}
        for s in stops
    ]
    return laps, pits, stops


def known_races(races: int, seed: int) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    """Lap times, pit stops and the true loss of every stop of ``races`` generated races."""
    parts = [
        _race(np.random.default_rng(child), n)
        for n, child in enumerate(np.random.SeedSequence(seed).spawn(races))
    ]
    laps, pits, truth = ([row for part in parts for row in part[i]] for i in range(3))
    return pl.DataFrame(laps), pl.DataFrame(pits), pl.DataFrame(truth)


def variant(window_s: float, correct_pace: bool) -> str:
    """Name of a variant, such as ``w20`` or ``w20_pace``."""
    return f"w{window_s:g}" + ("_pace" if correct_pace else "")


def measured(laps: pl.DataFrame, pits: pl.DataFrame, truth: pl.DataFrame) -> pl.DataFrame:
    """Every clear neutralised stop with its true loss and each method's, null if unmeasured."""
    stops, _ = stop_losses(laps, pits)
    key = [*CAR, "lap"]
    table = (
        truth.filter(pl.col("clear") & (pl.col("kind") != "green"))
        .select(*key, "kind", "truth")
        .join(stops.filter(pl.col("condition") == "neutralised").select(*key, "loss"), on=key)
        .rename({"loss": PRESENT})
    )
    clock = lap_clock(laps)
    for window in WINDOWS:
        for pace in (False, True):
            name = variant(window, pace)
            found = moment_losses(clock, pits, table, window, pace).select(*key, "loss")
            table = table.join(found.rename({"loss": name}), on=key, how="left")
    return table.sort(key)


def errors(table: pl.DataFrame) -> dict[str, dict[str, float]]:
    """Error of each method on the stops all can measure, and how many it measures."""
    names = [c for c in table.columns if c == PRESENT or c.startswith("w")]
    common = table.drop_nulls(names)
    out = {}
    for name in names:
        error = (common[name] - common["truth"]).to_numpy()
        own = table.drop_nulls(name)
        out[name] = {
            "stops": float(common.height),
            "mae": float(np.mean(np.abs(error))),
            "bias": float(np.mean(error)),
            "measured": float(own.height),
            "mae_measured": float(np.mean(np.abs((own[name] - own["truth"]).to_numpy()))),
        }
    return out


def better(found: dict[str, dict[str, float]], name: str) -> bool:
    """Whether ``name`` has both a lower error and a lower bias than the present method."""
    new, old = found[name], found[PRESENT]
    return new["mae"] < old["mae"] and abs(new["bias"]) < abs(old["bias"])


def choose_variant(found: dict[str, dict[str, float]]) -> tuple[float, bool] | None:
    """The frozen rule: best eligible variant, then the widest nearly as good; or ``None``."""
    eligible = {
        (w, p): found[variant(w, p)]["mae"]
        for w in WINDOWS
        for p in (False, True)
        if better(found, variant(w, p))
    }
    if not eligible:
        return None
    best = min(eligible, key=lambda k: eligible[k])
    near = [
        w
        for (w, p), mae in eligible.items()
        if p == best[1] and mae <= (1.0 + TOLERANCE) * eligible[best]
    ]
    return max(near), best[1]


__all__ = [
    "PRESENT",
    "better",
    "choose_variant",
    "errors",
    "known_races",
    "measured",
    "variant",
]
