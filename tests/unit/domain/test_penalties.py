"""Reading penalties from race-control messages (synthetic, in the published wording)."""

from __future__ import annotations

import pytest

from apex.domain.enums import PenaltyType
from apex.domain.penalties import PenaltyMessage, mentions_unread_penalty, parse_penalty

TIME, DRIVE, STOP = PenaltyType.TIME, PenaltyType.DRIVE_THROUGH, PenaltyType.STOP_GO


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            "FIA STEWARDS: 5 SECOND TIME PENALTY FOR CAR 98 (AAA) - UNSAFE RELEASE",
            PenaltyMessage(98, TIME, 5, "UNSAFE RELEASE", False),
        ),
        (
            "FIA STEWARDS: 10 SECOND TIME PENALTY FOR CAR 98 (AAA) -LEAVING THE TRACK ",
            PenaltyMessage(98, TIME, 10, "LEAVING THE TRACK", False),
        ),
        (
            "FIA STEWARDS: LAP 1 TURN 1 INCIDENT 5 SECOND TIME PENALTY FOR CAR 9 (AAA) - CONTACT",
            PenaltyMessage(9, TIME, 5, "CONTACT", False),
        ),
        (
            "FIA STEWARDS: DRIVE THROUGH PENALTY FOR CAR 98 (AAA) - SPEEDING IN THE PIT LANE",
            PenaltyMessage(98, DRIVE, None, "SPEEDING IN THE PIT LANE", False),
        ),
        (
            "FIA STEWARDS: 10 SECOND STOP/GO PENALTY FOR CAR 98 (AAA) - UNSAFE CONDITION",
            PenaltyMessage(98, STOP, 10, "UNSAFE CONDITION", False),
        ),
        (
            "FIA STEWARDS: PENALTY SERVED - 5 SECOND TIME PENALTY FOR CAR 98 (AAA) "
            "- FALSE START - MOVING BEFORE SIGNAL",
            PenaltyMessage(98, TIME, 5, "FALSE START - MOVING BEFORE SIGNAL", True),
        ),
        (
            "FIA STEWARDS: PENALTY SERVED - DRIVE THROUGH PENALTY FOR CAR 98 (AAA) - X",
            PenaltyMessage(98, DRIVE, None, "X", True),
        ),
        (
            "FIA STEWARDS: 5 SECOND TIME PENALTY FOR CAR 98 (AAA)",
            PenaltyMessage(98, TIME, 5, None, False),
        ),
    ],
)
def test_penalties_are_read(message: str, expected: PenaltyMessage) -> None:
    assert parse_penalty(message) == expected
    assert not mentions_unread_penalty(message)


@pytest.mark.parametrize(
    "message",
    [
        "INCIDENT INVOLVING CAR 98 (AAA) NOTED - FAILING TO SERVE TIME PENALTY CORRECTLY",
        "FIA STEWARDS: INCIDENT INVOLVING CAR 98 (AAA) UNDER INVESTIGATION - FAILING TO "
        "SERVE TIME PENALTY CORRECTLY",
        "FIA STEWARDS: INCIDENT INVOLVING CAR 98 (AAA) NO FURTHER ACTION - FAILING TO SERVE "
        "PENALTY CORRECTLY",
        "FIA STEWARDS: REPRIMAND (DRIVING) FOR CAR 98 (AAA) - ESCAPE ROAD",
        "CAR 98 (AAA) TIME 1:17.352 DELETED - TRACK LIMITS AT TURN 3 LAP 69 16:37:22",
        "SAFETY CAR DEPLOYED",
        "",
    ],
)
def test_other_messages_are_not_penalties(message: str) -> None:
    assert parse_penalty(message) is None
    assert not mentions_unread_penalty(message)


def test_a_penalty_in_unknown_wording_is_noticed() -> None:
    message = "FIA STEWARDS: 3 PLACE GRID PENALTY FOR CAR 98 (AAA) - IMPEDING"
    assert parse_penalty(message) is None
    assert mentions_unread_penalty(message)
