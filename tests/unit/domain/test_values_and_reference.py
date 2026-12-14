from datetime import UTC, datetime

import pytest
from pydantic import BaseModel, ValidationError

from apex.domain.enums import (
    EventFormat,
    NominalCompound,
    Provider,
    SessionLifecycle,
    SessionType,
    UnknownReason,
)
from apex.domain.reference import (
    Circuit,
    CircuitLayout,
    CompoundAllocation,
    Driver,
    Event,
    Session,
)
from apex.domain.values import Derived, FieldValue, Observed, Unknown

T0 = datetime(2024, 9, 1, 13, 0, tzinfo=UTC)


class _State(BaseModel):
    lap_time_ms: FieldValue[int]


@pytest.mark.parametrize(
    ("raw", "expected_type"),
    [
        ({"kind": "observed", "value": 1, "source": "fastf1", "as_of_utc": T0}, Observed),
        (
            {"kind": "derived", "value": 2, "rule": "gap", "rule_version": 1, "as_of_utc": T0},
            Derived,
        ),
        ({"kind": "unknown", "reason": "not_observable"}, Unknown),
    ],
)
def test_field_value_discriminates(raw: dict[str, object], expected_type: type) -> None:
    state = _State.model_validate({"lap_time_ms": raw})
    assert isinstance(state.lap_time_ms, expected_type)


def test_field_value_round_trips_in_a_model() -> None:
    state = _State(lap_time_ms=Unknown(reason=UnknownReason.NOT_YET_AVAILABLE))
    assert _State.model_validate_json(state.model_dump_json()) == state


def test_unknown_requires_reason() -> None:
    with pytest.raises(ValidationError):
        Unknown.model_validate({"kind": "unknown"})


def test_observed_requires_aware_time() -> None:
    with pytest.raises(ValidationError):
        Observed[int](value=1, source=Provider.FASTF1, as_of_utc=datetime(2024, 1, 1))  # noqa: DTZ001


def test_models_are_frozen_and_strict() -> None:
    circuit = Circuit(circuit_id="monza", name="Monza")
    with pytest.raises(ValidationError):
        circuit.name = "x"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        Circuit.model_validate({"circuit_id": "monza", "name": "Monza", "extra": 1})


@pytest.mark.parametrize("bad_id", ["Monza", "monza-2", "_monza", "monza__x"])
def test_circuit_id_must_be_slug(bad_id: str) -> None:
    with pytest.raises(ValidationError):
        Circuit(circuit_id=bad_id, name="Monza")


def test_circuit_timezone_validated() -> None:
    assert Circuit(circuit_id="monza", name="Monza", timezone="Europe/Rome").timezone
    with pytest.raises(ValidationError):
        Circuit(circuit_id="monza", name="Monza", timezone="Mars/Olympus")


def test_layout_year_order() -> None:
    with pytest.raises(ValidationError):
        CircuitLayout(
            layout_id="x", circuit_id="monza", name="x", valid_from_year=2020, valid_to_year=2019
        )


def test_event_id_must_match_year_and_round() -> None:
    kwargs = {"year": 2024, "round": 6, "name": "Miami", "circuit_id": "miami"}
    Event(event_id="2024-06", format=EventFormat.SPRINT_QUALIFYING, **kwargs)
    with pytest.raises(ValidationError, match="should be"):
        Event(event_id="2024-07", format=EventFormat.CONVENTIONAL, **kwargs)


def test_session_consistency() -> None:
    Session(
        session_id="2024-06-SQ",
        event_id="2024-06",
        session_type=SessionType.SQ,
        lifecycle=SessionLifecycle.COMPLETED,
    )
    with pytest.raises(ValidationError, match="should be"):
        Session(
            session_id="2024-06-R",
            event_id="2024-06",
            session_type=SessionType.Q,
            lifecycle=SessionLifecycle.COMPLETED,
        )
    with pytest.raises(ValidationError, match="precede"):
        Session(
            session_id="2024-06-R",
            event_id="2024-06",
            session_type=SessionType.R,
            lifecycle=SessionLifecycle.COMPLETED,
            start_utc=T0,
            end_utc=datetime(2024, 9, 1, 12, 0, tzinfo=UTC),
        )


def test_driver_code_format() -> None:
    Driver(driver_id="max_verstappen", given_name="Max", family_name="Verstappen", code="VER")
    with pytest.raises(ValidationError):
        Driver(driver_id="max_verstappen", given_name="Max", family_name="Verstappen", code="ver")


def test_compound_allocation_needs_url_citation() -> None:
    CompoundAllocation(
        event_id="2024-16",
        role=NominalCompound.SOFT,
        pirelli_compound="C5",
        citation="Pirelli preview https://press.pirelli.com/x",
    )
    with pytest.raises(ValidationError, match="URL"):
        CompoundAllocation(
            event_id="2024-16", role=NominalCompound.SOFT, pirelli_compound="C5", citation="memo"
        )
    with pytest.raises(ValidationError):
        CompoundAllocation(
            event_id="2024-16",
            role=NominalCompound.SOFT,
            pirelli_compound="C9",
            citation="https://x.example",
        )
