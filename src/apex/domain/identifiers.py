"""Canonical APEX identifiers for reference entities.

* Circuits, drivers, teams, team lineages and circuit layouts use slugs, e.g.
  ``max_verstappen``. Slugs are APEX-owned; provider IDs map to them through
  ``ref.source_id_map``.
* Events are ``<year>-<round>``, e.g. ``2024-16``.
* Sessions are ``<event_id>-<session type>``, e.g. ``2024-16-R``.

Car numbers are never used as identity: they change and are reused.
"""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import StringConstraints

from apex.core.ids import Slug
from apex.domain.enums import SessionType

CircuitId = Slug
DriverId = Slug
TeamId = Slug
LineageId = Slug
LayoutId = Slug

MIN_YEAR = 1950
MAX_YEAR = 2100
MAX_ROUND = 99

EVENT_ID_PATTERN = r"^\d{4}-\d{2}$"
_SESSION_CODES = "|".join(t.value for t in SessionType)
SESSION_ID_PATTERN = rf"^\d{{4}}-\d{{2}}-(?:{_SESSION_CODES})$"

EventId = Annotated[str, StringConstraints(pattern=EVENT_ID_PATTERN)]
SessionId = Annotated[str, StringConstraints(pattern=SESSION_ID_PATTERN)]


def make_event_id(year: int, round_number: int) -> str:
    """Build an event ID.

    Args:
        year: Championship year.
        round_number: Round within the season (1-based).

    Returns:
        For example ``"2024-06"``.

    Raises:
        ValueError: If year or round is out of range.
    """
    if not MIN_YEAR <= year <= MAX_YEAR:
        raise ValueError(f"year {year} outside {MIN_YEAR}..{MAX_YEAR}")
    if not 1 <= round_number <= MAX_ROUND:
        raise ValueError(f"round {round_number} outside 1..{MAX_ROUND}")
    return f"{year}-{round_number:02d}"


def make_session_id(event_id: str, session_type: SessionType) -> str:
    """Build a session ID.

    Args:
        event_id: A valid event ID.
        session_type: Session type.

    Returns:
        For example ``"2024-06-SQ"``.

    Raises:
        ValueError: If ``event_id`` is malformed.
    """
    if not re.fullmatch(EVENT_ID_PATTERN, event_id):
        raise ValueError(f"malformed event id {event_id!r}")
    return f"{event_id}-{session_type.value}"


def parse_session_id(session_id: str) -> tuple[str, SessionType]:
    """Split a session ID into its event ID and session type.

    Args:
        session_id: A valid session ID.

    Returns:
        ``(event_id, session_type)``.

    Raises:
        ValueError: If ``session_id`` is malformed.
    """
    if not re.fullmatch(SESSION_ID_PATTERN, session_id):
        raise ValueError(f"malformed session id {session_id!r}")
    event_id, code = session_id[:7], session_id[8:]
    return event_id, SessionType(code)
