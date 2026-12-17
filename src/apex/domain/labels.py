"""What kind of data something is: the label nothing is shown without (decision U1).

``LIVE``
    OpenF1's encrypted live feed, going on, with a message just now.
``DELAYED``
    The same, but the last message is older than that.
``REPLAY``, ``SIMULATED``
    A past race played back, or sent through live mode as if it were live.
``HISTORICAL``
    Stored data of a past session, ended live runs included.
``SYSTEM``
    About APEX itself, no race data.
"""

from __future__ import annotations

from enum import StrEnum

from apex.core.time import UtcDatetime
from apex.domain.base import DomainModel


class LabelKind(StrEnum):
    """The label."""

    LIVE = "LIVE"
    DELAYED = "DELAYED"
    REPLAY = "REPLAY"
    SIMULATED = "SIMULATED"
    HISTORICAL = "HISTORICAL"
    SYSTEM = "SYSTEM"


class DataLabel(DomainModel):
    """What the data is and how old.

    Attributes:
        kind: The label.
        text: The label in words.
        as_of: The moment the data describes (``None``: nothing received yet, or no moment).
        age_s: Seconds from then until now.
        hypothetical: A simulated outcome of something that was not done.
    """

    kind: LabelKind
    text: str
    as_of: UtcDatetime | None = None
    age_s: float | None = None
    hypothetical: bool = False


__all__ = ["DataLabel", "LabelKind"]
