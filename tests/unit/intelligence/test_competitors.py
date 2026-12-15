"""Competitor profiles: kinds of statement, penalties and no use of the future."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import polars as pl
import pytest

from apex.domain.enums import EventMode, PenaltyType, Provider
from apex.domain.events import EventEnvelope, Payload, SourceRef, make_event
from apex.domain.events import payloads as p
from apex.intelligence.competitors import (
    CompetitorProfile,
    Facts,
    Inferences,
    Predictions,
    build_profiles,
    penalties_known,
)
from apex.models.stop_forecast import NeutralRates, StopForecaster
from apex.models.stop_policy import StopPolicy, stop_rows
from apex.simulation.snapshot import snapshot_from_features
from tests.unit.models.test_stop_policy import LAPS, features
from tests.unit.simulation.test_snapshot import _pace

T0 = datetime(2025, 4, 20, 17, tzinfo=UTC)
RACE = "2023-01-R"


def _event(payload: Payload, minute: int, driver: str = "a", year: int = 2025) -> EventEnvelope:
    at = T0.replace(year=year) + timedelta(minutes=minute)
    return make_event(
        payload,
        session_id=f"{year}-05-R",
        event_time_utc=at,
        available_at_utc=at,
        ingest_time_utc=at,
        source=SourceRef(provider=Provider.OPENF1, endpoint="race_control", record_ref=None),
        mode=EventMode.REPLAY,
        driver_id=driver,
        lap=minute,
        quality=frozenset(),
    )


def _issued(seconds: int = 5) -> p.PenaltyIssued:
    return p.PenaltyIssued(
        penalty_type=PenaltyType.TIME, seconds=seconds, reason="X", source_message="M"
    )


def test_penalties_are_known_from_their_time_on_and_closed_when_served() -> None:
    events = [
        _event(_issued(5), 10),
        _event(_issued(10), 20),
        _event(p.PenaltyServed(penalty_type=PenaltyType.TIME), 30),
    ]
    assert penalties_known(events, T0 + timedelta(minutes=9), 2025) == {}
    open_both = penalties_known(events, T0 + timedelta(minutes=25), 2025)["a"]
    assert [(x.seconds, x.served) for x in open_both] == [(5, False), (10, False)]
    later = penalties_known(events, T0 + timedelta(minutes=30), 2025)["a"]
    assert [(x.seconds, x.served) for x in later] == [(5, True), (10, False)]


def test_serving_is_unknown_before_the_source_reports_it() -> None:
    events = [_event(_issued(), 10, year=2024)]
    found = penalties_known(events, T0.replace(year=2024) + timedelta(hours=1), 2024)
    assert found["a"][0].served is None


def _race() -> pl.DataFrame:
    """One synthetic race with the columns a snapshot needs."""
    frame = features(races=1, cars=5)
    place = pl.col("order_at_line")
    return frame.with_columns(
        laps_down_at_line=pl.lit(0),
        gap_to_leader_at_line_ms=(place - 1) * 2000,
        interval_to_ahead_at_line_ms=pl.when(place > 1).then(2000).otherwise(None),
        recent_median_lap_ms=pl.lit(92_000),
        track_temp_c=pl.lit(40.0),
        last_lap_green=pl.col("track_status") == "green",
        cutoff_utc=T0 + pl.duration(minutes=pl.col("lap")),
    )


def _profiles(rows: pl.DataFrame, lap: int = 12) -> list[CompetitorProfile]:
    forecaster = StopForecaster(
        StopPolicy().fit(stop_rows(features())), NeutralRates(0.01, 0.01, 0.7, 0.5)
    )
    laps = rows.filter(pl.col("lap") > 1).select(
        "session_id",
        "driver_id",
        "lap",
        # The tyre and fuel effects of the fake pace model, plus 0.1 s per place.
        y=90.0
        + pl.col("order_at_line") * 0.1
        + 0.05 * pl.col("tyre_age_laps")
        - 0.06 * pl.col("lap"),
        age=pl.col("tyre_age_laps").cast(pl.Float64),
    )
    snapshot = snapshot_from_features(rows, lap, LAPS)
    return build_profiles(snapshot, rows, laps, "d2", forecaster, _pace())


def test_every_other_car_has_a_profile_with_separate_statements() -> None:
    found = _profiles(_race())
    assert [x.driver_id for x in found] == ["d0", "d1", "d3", "d4"]
    first = found[0]
    assert (first.facts.position, first.facts.gap_to_focus_s) == (1, -4.0)
    assert first.inferences.pace_vs_focus_s == pytest.approx(-0.2)
    assert first.inferences.pace_interval_s is not None
    low, high = first.inferences.pace_interval_s
    assert low < -0.2 < high
    assert first.predictions.we_undercut is None  # no evaluator was given
    assert "fuel_load" in first.unknown
    assert first.unknown["penalties"] == "no event history for this race"
    names = [set(kind.__dataclass_fields__) for kind in (Facts, Inferences, Predictions)]
    assert len(set.union(*names)) == sum(len(n) for n in names)
    chances = list(first.predictions.stop_within.values())
    assert chances == sorted(chances)
    assert all(0 <= x <= 1 for x in chances)


def test_assumed_values_are_never_facts() -> None:
    rows = _race().with_columns(
        label_is_pit_in_lap=(pl.col("driver_id") == "d0") & (pl.col("lap") == 12),
        pit_stops=pl.when(pl.col("driver_id") == "d1").then(None).otherwise(0),
        gap_to_leader_at_line_ms=pl.when(pl.col("driver_id") == "d4")
        .then(None)
        .otherwise(pl.col("gap_to_leader_at_line_ms")),
    )
    found = {x.driver_id: x for x in _profiles(rows)}
    pitting = found["d0"]
    assert (pitting.facts.in_pit_lane, pitting.facts.stops) == (True, 1)
    assert (pitting.facts.compound, pitting.facts.tyre_age) == (None, None)
    assert pitting.inferences.tyre_loss_s is None
    assert "new_tyre" in pitting.unknown
    assert found["d1"].facts.stops is None
    assert found["d4"].facts.gap_to_focus_s is None
    assert found["d4"].inferences.gap_estimate_s is not None


def test_a_profile_does_not_depend_on_later_laps() -> None:
    rows = _race()
    labels = [c for c in rows.columns if c.startswith("label_")]
    # Keep only what is known at the end of lap 12: the labels of lap 13 are not.
    known = rows.filter(pl.col("lap") <= 13).with_columns(
        pl.when(pl.col("lap") <= 12).then(pl.col(c)).otherwise(None).alias(c) for c in labels
    )
    assert _profiles(known) == _profiles(rows)


def test_profiles_are_plain_values_when_stored() -> None:
    import json

    stored = json.loads(json.dumps(_profiles(_race())[0].to_dict()))
    assert set(stored) >= {"facts", "inferences", "predictions", "unknown"}
    assert set(stored["predictions"]["stop_within"]) == {"1", "3", "5", "10"}
