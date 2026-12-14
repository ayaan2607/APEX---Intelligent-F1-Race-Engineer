import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest

from apex.core.ids import APEX_NAMESPACE, canonical_key, deterministic_uuid, slugify
from apex.domain.enums import Provider


def test_golden_uuid_never_changes() -> None:
    # If this fails, the namespace or key encoding changed and every stored ID breaks.
    assert deterministic_uuid("golden", 1, None, True) == uuid.UUID(
        "22790760-dfa9-5ff7-8460-6a2a40b379b9"
    )
    assert deterministic_uuid("golden", 1, None, True) == uuid.uuid5(
        APEX_NAMESPACE, '["golden",1,null,true]'
    )


def test_golden_uuid_with_datetime() -> None:
    assert deterministic_uuid("apex", datetime(2024, 9, 1, 13, 0, tzinfo=UTC)) == uuid.UUID(
        "2d7b0d05-dea7-5b5a-b69e-6b717dea9144"
    )


def test_ambiguous_separators_do_not_collide() -> None:
    assert deterministic_uuid("a|b", "c") != deterministic_uuid("a", "b|c")
    assert deterministic_uuid("a,b") != deterministic_uuid("a", "b")


def test_types_are_distinguished() -> None:
    assert deterministic_uuid(1) != deterministic_uuid("1")
    assert deterministic_uuid(None) != deterministic_uuid("null")
    assert deterministic_uuid(True) != deterministic_uuid(1)


def test_same_instant_in_other_offset_gives_same_id() -> None:
    utc = datetime(2024, 9, 1, 13, 0, tzinfo=UTC)
    cest = utc.astimezone(timezone(timedelta(hours=2)))
    assert deterministic_uuid("x", utc) == deterministic_uuid("x", cest)


def test_enum_parts_use_their_value() -> None:
    assert canonical_key(Provider.FASTF1) == '["fastf1"]'


@pytest.mark.parametrize("bad", [1.5, b"bytes", object()])
def test_unsupported_part_types_rejected(bad: object) -> None:
    with pytest.raises(TypeError):
        canonical_key(bad)  # type: ignore[arg-type]


def test_naive_datetime_part_rejected() -> None:
    with pytest.raises(ValueError, match="naive"):
        canonical_key(datetime(2024, 1, 1))  # noqa: DTZ001


def test_empty_key_rejected() -> None:
    with pytest.raises(ValueError, match="at least one part"):
        canonical_key()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Sergio Pérez", "sergio_perez"),
        ("Nico Hülkenberg", "nico_hulkenberg"),
        ("  Red Bull  Racing ", "red_bull_racing"),
        ("Autodromo Nazionale di Monza", "autodromo_nazionale_di_monza"),
    ],
)
def test_slugify(text: str, expected: str) -> None:
    assert slugify(text) == expected


def test_slugify_rejects_empty_result() -> None:
    with pytest.raises(ValueError, match="slug"):
        slugify("---")
