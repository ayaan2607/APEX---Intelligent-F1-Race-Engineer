"""Penalties announced in race-control messages.

The stewards announce penalties as text with a fixed structure, for example
``FIA STEWARDS: 5 SECOND TIME PENALTY FOR CAR 11 (PER) - UNSAFE RELEASE`` and, from
2025, ``FIA STEWARDS: PENALTY SERVED - ...`` with the same wording after the dash.

:func:`parse_penalty` reads only those announcements. Incidents that are noted or
investigated, including "failing to serve time penalty correctly", and reprimands are
not penalties. A stewards' message that awards a penalty in wording the rule does not
know raises no error but is recognised by :func:`mentions_unread_penalty`, so it can be
counted instead of being lost.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from apex.domain.enums import PenaltyType

_AWARD = re.compile(
    r"^FIA STEWARDS:\s*"
    r"(?P<served>PENALTY SERVED\s*-\s*)?"
    r"(?:LAP \d+ (?:TURN \d+ )?INCIDENT\s+)?"
    r"(?:(?P<seconds>\d+) SECOND (?P<timed>TIME|STOP/GO)|(?P<drive>DRIVE THROUGH)) PENALTY"
    r" FOR CAR (?P<car>\d+) \([A-Z]{3}\)"
    r"(?:\s*-\s*(?P<reason>.*))?$"
)
_PENALTY_FOR_CAR = re.compile(r"^FIA STEWARDS:.*\bPENALTY\b.*\bFOR CARS? \d+")


@dataclass(frozen=True)
class PenaltyMessage:
    """A penalty announced for one car.

    Attributes:
        car_number: Race number in the message.
        penalty_type: Kind of penalty.
        seconds: Length of a time or stop/go penalty; ``None`` for a drive-through.
        reason: Stated reason, ``None`` if the message gives none.
        served: Whether the message says the penalty was served, rather than issued.
    """

    car_number: int
    penalty_type: PenaltyType
    seconds: int | None
    reason: str | None
    served: bool


def _normalised(message: str) -> str:
    return " ".join(message.upper().split())


def parse_penalty(message: str) -> PenaltyMessage | None:
    """Return the penalty a race-control message issues or reports as served.

    Args:
        message: Message text as published.

    Returns:
        The penalty, or ``None`` if the message announces none.
    """
    match = _AWARD.match(_normalised(message))
    if match is None:
        return None
    if match["drive"]:
        kind = PenaltyType.DRIVE_THROUGH
    else:
        kind = PenaltyType.TIME if match["timed"] == "TIME" else PenaltyType.STOP_GO
    return PenaltyMessage(
        car_number=int(match["car"]),
        penalty_type=kind,
        seconds=int(match["seconds"]) if match["seconds"] else None,
        reason=match["reason"] or None,
        served=match["served"] is not None,
    )


def mentions_unread_penalty(message: str) -> bool:
    """Whether the stewards seem to award a penalty that :func:`parse_penalty` cannot read."""
    text = _normalised(message)
    return _PENALTY_FOR_CAR.match(text) is not None and parse_penalty(text) is None


__all__ = ["PenaltyMessage", "mentions_unread_penalty", "parse_penalty"]
