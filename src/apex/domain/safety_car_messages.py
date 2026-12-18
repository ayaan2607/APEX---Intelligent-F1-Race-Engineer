"""Race control's wordings for the safety car, the virtual one (VSC) and red flags.

Until 2025 race control wrote ``VIRTUAL SAFETY CAR DEPLOYED`` and ``... ENDING``; since
2026 it writes ``VSC DEPLOYED`` and ``VSC ENDING``. In races since 2026 a red flag is only
the text ``RED FLAG - RACE SUSPENDED``, without flag and scope, and ``SAFETY CAR LIGHTS
ON`` comes before a (re)start behind the safety car. Every reader of these messages uses
the patterns below. :func:`is_unknown` finds safety-car messages in a wording nobody has
mapped yet, so that a future change is reported instead of hiding a neutralisation.
"""

from __future__ import annotations

import re

SC_DEPLOYED = r"^SAFETY CAR DEPLOYED"
VSC_DEPLOYED = r"^(?:VIRTUAL SAFETY CAR|VSC) DEPLOYED"
VSC_ENDING = r"^(?:VIRTUAL SAFETY CAR|VSC) ENDING"
RED_FLAG = r"^RED FLAG"
LIGHTS_ON = r"^SAFETY CAR LIGHTS ON"
NO_CHANGE = r"^SAFETY CAR (?:IN THIS LAP|THROUGH THE PIT LANE)"
CATEGORY = "SafetyCar"

_KNOWN = tuple(re.compile(p) for p in (SC_DEPLOYED, VSC_DEPLOYED, VSC_ENDING, NO_CHANGE))


def is_unknown(category: str | None, message: str) -> bool:
    """Whether race control filed this under the safety car in an unknown wording."""
    text = message.strip().upper()
    return category == CATEGORY and not any(p.match(text) for p in _KNOWN)


__all__ = [
    "CATEGORY",
    "LIGHTS_ON",
    "NO_CHANGE",
    "RED_FLAG",
    "SC_DEPLOYED",
    "VSC_DEPLOYED",
    "VSC_ENDING",
    "is_unknown",
]
