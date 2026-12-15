"""Milestone 7 acceptance: features never use information unavailable at the cutoff.

For random races with randomly delayed events, every row built in one pass equals
the row rebuilt from only the events available at its cutoff, and no value it uses
became known after the cutoff.
"""

from datetime import timedelta

from hypothesis import given, settings
from hypothesis import strategies as st

from apex.features.laps import Role, SessionContext, columns_with, features_as_of, lap_rows
from tests.unit.racestate.factory import SESSION, synthetic_race

DRIVERS = ["driver_a", "driver_b", "driver_c"]
CONTEXT = SessionContext(SESSION, 2024, "bahrain", "R", {})
CHECKED = (*columns_with(Role.KEY), *columns_with(Role.META), *columns_with(Role.FEATURE))


@settings(max_examples=25, deadline=None)
@given(
    seed=st.integers(min_value=0, max_value=10_000),
    delays=st.lists(st.integers(min_value=0, max_value=400), min_size=60, max_size=60),
)
def test_rows_equal_truncated_replays_under_delays(seed: int, delays: list[int]) -> None:
    events = [
        e.model_copy(
            update={"available_at_utc": e.available_at_utc + timedelta(seconds=delays[i % 60])}
        )
        if delays[i % 60] % 3 == 0
        else e
        for i, e in enumerate(synthetic_race(seed, drivers=3, laps=5))
    ]
    for row in lap_rows(events, DRIVERS, CONTEXT).rows:
        assert row["features_as_of_utc"] is None or row["features_as_of_utc"] <= row["cutoff_utc"]
        reference = features_as_of(
            events, DRIVERS, CONTEXT, row["driver_id"], row["lap"], row["cutoff_utc"]
        )
        assert {c: row[c] for c in CHECKED} == reference
