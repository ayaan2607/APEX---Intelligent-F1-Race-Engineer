"""Property-based tests for deterministic identity and event round trips."""

from datetime import UTC, datetime, timedelta, timezone

from hypothesis import given
from hypothesis import strategies as st

from apex.core.ids import canonical_key, deterministic_uuid, slugify
from apex.domain.enums import EventMode, QualityFlag
from apex.domain.events import EventEnvelope, EventType
from apex.domain.events import payloads as p
from tests.unit.domain.events.samples import SAMPLES, T0, build

key_parts = st.one_of(st.none(), st.booleans(), st.integers(), st.text(max_size=20))
instants = st.datetimes(
    min_value=datetime(2000, 1, 1),  # noqa: DTZ001
    max_value=datetime(2100, 1, 1),  # noqa: DTZ001
    timezones=st.just(UTC),
)
offsets = st.integers(min_value=-12 * 60, max_value=14 * 60).map(
    lambda minutes: timezone(timedelta(minutes=minutes))
)


@given(st.lists(key_parts, min_size=1, max_size=6))
def test_id_is_a_pure_function_of_parts(parts: list[object]) -> None:
    assert deterministic_uuid(*parts) == deterministic_uuid(*parts)  # type: ignore[arg-type]


@given(st.lists(key_parts, min_size=1, max_size=6), st.lists(key_parts, min_size=1, max_size=6))
def test_distinct_part_lists_have_distinct_keys(a: list[object], b: list[object]) -> None:
    if a != b or [type(x) for x in a] != [type(x) for x in b]:
        assert canonical_key(*a) != canonical_key(*b)  # type: ignore[arg-type]


@given(instants, offsets)
def test_same_instant_any_offset_same_id(instant: datetime, offset: timezone) -> None:
    assert deterministic_uuid("k", instant) == deterministic_uuid("k", instant.astimezone(offset))


@given(st.text(min_size=1, max_size=40))
def test_slugify_output_is_a_valid_fixed_point(text: str) -> None:
    try:
        slug = slugify(text)
    except ValueError:
        return
    assert slugify(slug) == slug


@given(
    lap=st.integers(min_value=0, max_value=100),
    delay=st.integers(min_value=0, max_value=3600),
    mode=st.sampled_from(list(EventMode)),
    quality=st.frozensets(st.sampled_from(list(QualityFlag))),
    lap_time=st.integers(min_value=1, max_value=600_000),
)
def test_lap_event_round_trips(
    lap: int, delay: int, mode: EventMode, quality: frozenset[QualityFlag], lap_time: int
) -> None:
    sample = SAMPLES[EventType.LAP_COMPLETED]
    assert isinstance(sample, p.LapCompleted)
    payload = sample.model_copy(update={"lap_time_ms": lap_time})
    event = build(
        payload,
        lap=lap,
        available_at_utc=T0 + timedelta(seconds=delay),
        mode=mode,
        quality=quality,
    )
    assert EventEnvelope.model_validate_json(event.model_dump_json()) == event
