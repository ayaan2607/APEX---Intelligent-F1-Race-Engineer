import pytest

from apex.domain.enums import EXPECTED_SESSIONS, EventFormat, SessionType
from apex.domain.identifiers import make_event_id, make_session_id, parse_session_id


def test_event_id_format() -> None:
    assert make_event_id(2024, 6) == "2024-06"
    assert make_event_id(2024, 16) == "2024-16"


@pytest.mark.parametrize(("year", "round_number"), [(1949, 1), (2101, 1), (2024, 0), (2024, 100)])
def test_event_id_rejects_out_of_range(year: int, round_number: int) -> None:
    with pytest.raises(ValueError, match="outside"):
        make_event_id(year, round_number)


@pytest.mark.parametrize("session_type", list(SessionType))
def test_session_id_round_trip(session_type: SessionType) -> None:
    session_id = make_session_id("2024-06", session_type)
    assert parse_session_id(session_id) == ("2024-06", session_type)


@pytest.mark.parametrize("bad", ["2024-6-R", "2024-06-X", "2024-06", "24-06-R"])
def test_malformed_session_id_rejected(bad: str) -> None:
    with pytest.raises(ValueError, match="malformed"):
        parse_session_id(bad)


def test_make_session_id_rejects_bad_event_id() -> None:
    with pytest.raises(ValueError, match="malformed"):
        make_session_id("2024-6", SessionType.R)


def test_every_format_ends_with_the_race_and_has_qualifying() -> None:
    assert set(EXPECTED_SESSIONS) == set(EventFormat)
    for sessions in EXPECTED_SESSIONS.values():
        assert sessions[-1] is SessionType.R
        assert SessionType.Q in sessions
        assert len(set(sessions)) == len(sessions)
