"""Undercut attempts in historical races (decision W3).

An *attempt* is a car (the attacker) that pits on lap ``L`` while directly behind
another car (the defender) at the end of lap ``L - 1``, within
:data:`MAX_GAP_S`, both on the lead lap, and the defender did not pit on lap
``L`` too. Everything describing the attempt comes from feature row ``L`` (what
was known at the end of lap ``L - 1``); the labels come from later rows.

Labels:

* ``response``: the defender pits on lap ``L + 1`` (covers the undercut).
* ``defender_stop_lap``: the defender's next stop within :data:`MAX_WAIT` laps
  (null when it stays out longer, and then the outcome is not defined).
* ``success``: the attacker is ahead at the end of lap ``defender_stop_lap + 1``.
* ``gap_change_s``: change of the attacker's advantage (s) between the end of lap
  ``L - 1`` and the end of lap ``defender_stop_lap + 1`` (both on the lead lap).
* ``green``: no neutralisation from lap ``L`` to ``defender_stop_lap + 1``.
* ``green_response``: no neutralisation on laps ``L`` and ``L + 1`` (the laps
  on which the defender decides).

Wet races (more than 5 % of laps on intermediate or wet tyres) are left out.
"""

from __future__ import annotations

import polars as pl

from apex.features.laps import PitSource

MAX_GAP_S = 5.0
MAX_WAIT = 15
WET_SHARE = 0.05
WET = ("intermediate", "wet")
COLUMNS = (
    "session_id",
    "season",
    "circuit_id",
    "driver_id",
    "lap",
    "order_at_line",
    "laps_down_at_line",
    "gap_to_leader_at_line_ms",
    "interval_to_ahead_at_line_ms",
    "compound",
    "tyre_age_laps",
    "pit_stops",
    "label_is_pit_in_lap",
    "pit_source",
    "label_compound",
    "label_track_status_worst",
)


def wet_sessions(features: pl.DataFrame) -> list[str]:
    """Races with more than :data:`WET_SHARE` of laps on intermediate or wet tyres."""
    share = features.group_by("session_id").agg(pl.col("compound").is_in(WET).mean().alias("wet"))
    return share.filter(pl.col("wet") > WET_SHARE)["session_id"].to_list()


def undercut_attempts(features: pl.DataFrame) -> pl.DataFrame:
    """One row per attempt (see the module docstring) from race feature rows."""
    rows = features.filter(
        (pl.col("session_type") == "R") & (pl.col("pit_source") == PitSource.RECORDED.value)
    ).select(COLUMNS)
    rows = rows.filter(~pl.col("session_id").is_in(wet_sessions(rows)))
    total = rows.group_by("session_id").agg(pl.col("lap").max().alias("total_laps"))
    neutral = rows.group_by("session_id", "lap").agg(
        (pl.col("label_track_status_worst").drop_nulls() != "green").any().alias("neutral")
    )
    neutral_laps: dict[str, set[int]] = {}
    for session, lap, flag in neutral.iter_rows():
        if flag:
            neutral_laps.setdefault(session, set()).add(int(lap))
    pit_laps: dict[tuple[str, str], list[int]] = {}
    for session, driver, lap in (
        rows.filter(pl.col("label_is_pit_in_lap"))
        .select("session_id", "driver_id", "lap")
        .iter_rows()
    ):
        pit_laps.setdefault((session, driver), []).append(int(lap))
    line = {
        (s, d, int(lap)): (o, down, gap)
        for s, d, lap, o, down, gap in rows.select(
            "session_id",
            "driver_id",
            "lap",
            "order_at_line",
            "laps_down_at_line",
            "gap_to_leader_at_line_ms",
        ).iter_rows()
    }
    defenders = rows.select(
        "session_id",
        "lap",
        pl.col("order_at_line").alias("defender_order"),
        pl.col("driver_id").alias("defender"),
        pl.col("compound").alias("defender_compound"),
        pl.col("tyre_age_laps").alias("defender_age"),
        pl.col("pit_stops").alias("defender_stops"),
        pl.col("laps_down_at_line").alias("defender_down"),
        pl.col("gap_to_leader_at_line_ms").alias("defender_gap_ms"),
    )
    pairs = (
        rows.filter(
            pl.col("label_is_pit_in_lap")
            & (pl.col("interval_to_ahead_at_line_ms") < MAX_GAP_S * 1000)
            & (pl.col("laps_down_at_line") == 0)
            & (pl.col("order_at_line") > 1)
        )
        .with_columns(defender_order=pl.col("order_at_line") - 1)
        .join(defenders, on=["session_id", "lap", "defender_order"])
        .filter(pl.col("defender_down") == 0)
        .join(total, on="session_id")
    )
    out = []
    for r in pairs.iter_rows(named=True):
        session, attacker, defender, lap = r["session_id"], r["driver_id"], r["defender"], r["lap"]
        stops = pit_laps.get((session, defender), [])
        if lap in stops:
            continue  # both cars pitted on the same lap: not an undercut
        later = [m for m in stops if lap < m <= lap + MAX_WAIT]
        stop = later[0] if later else None
        success = gap_change = None
        green_response = not ({lap, lap + 1} & neutral_laps.get(session, set()))
        green = green_response
        if stop is not None:
            green = not (set(range(lap, stop + 2)) & neutral_laps.get(session, set()))
            a, d = line.get((session, attacker, stop + 2)), line.get((session, defender, stop + 2))
            if a is not None and d is not None:
                success = a[0] < d[0]
                if a[1] == 0 and d[1] == 0 and a[2] is not None and d[2] is not None:
                    before = (r["defender_gap_ms"] or 0) - (r["gap_to_leader_at_line_ms"] or 0)
                    gap_change = ((d[2] - a[2]) - before) / 1000.0
        out.append(
            {
                "session_id": session,
                "event_id": session[:7],
                "season": r["season"],
                "circuit_id": r["circuit_id"],
                "lap": lap,
                "total_laps": r["total_laps"],
                "attacker": attacker,
                "defender": defender,
                "attacker_position": r["order_at_line"],
                "gap_s": r["interval_to_ahead_at_line_ms"] / 1000.0,
                "attacker_compound": r["compound"],
                "attacker_age": r["tyre_age_laps"],
                "attacker_new_compound": r["label_compound"],
                "defender_compound": r["defender_compound"],
                "defender_age": r["defender_age"],
                "defender_stops": r["defender_stops"],
                "laps_left_fraction": (r["total_laps"] - lap) / r["total_laps"],
                "response": stop == lap + 1,
                "defender_stop_lap": stop,
                "green": green,
                "green_response": green_response,
                "success": success,
                "gap_change_s": gap_change,
            }
        )
    schema = {
        "defender_stop_lap": pl.Int64,
        "success": pl.Boolean,
        "gap_change_s": pl.Float64,
        "attacker_age": pl.Float64,
        "defender_age": pl.Float64,
    }
    if not out:
        return pl.DataFrame(schema=schema)
    return pl.DataFrame(out, schema_overrides=schema).sort("session_id", "lap", "attacker")


__all__ = ["MAX_GAP_S", "MAX_WAIT", "undercut_attempts", "wet_sessions"]
