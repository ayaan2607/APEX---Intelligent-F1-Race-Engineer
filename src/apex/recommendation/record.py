"""The recommendation record (decision R3).

One record holds everything section 11 of the specification asks for. A field that has no
value is listed in :attr:`Recommendation.unknown` with the reason, never left silently
empty. A moment without advice gives a *withheld* record that says why.

:meth:`Recommendation.content_sha256` covers what was advised and on what grounds, not when
or by which run it was computed, so the same race replayed twice gives the same hashes.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from apex.domain.enums import EventMode

BUILDER_VERSION = 2
NAMESPACE = uuid.UUID("8c2d1c0e-5d0b-5a53-9d7c-2f1f6a3b9e17")
CAR, TEAM = "car", "team"
ISSUED, WITHHELD = "issued", "withheld"
REQUIRED = (
    "race_state",
    "action",
    "alternatives",
    "benefit",
    "risk",
    "uncertainty",
    "competitors",
    "assumptions",
    "reasons",
    "change_conditions",
    "versions",
)
"""The eleven items of section 11."""


@dataclass(frozen=True)
class Alternative:
    """One option that was compared, the recommended one included (rank 1).

    Attributes:
        rank: Place in the ranking, 1 = recommended.
        action: The next action in words (one per car for a team).
        plan: Planned stops, ``[[lap, compound], ...]`` per car.
        points: Expected championship points.
        position: Expected finishing position (mean of both cars for a team).
        difference: Objective against the recommended option: 0 or less, or slightly above when
            the plan advised before was kept.
        standard_error: Standard error of that difference.
        detail: Further numbers of the option.
    """

    rank: int
    action: str
    plan: tuple[tuple[tuple[int, str], ...], ...]
    points: float
    position: float
    difference: float
    standard_error: float
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Recommendation:
    """Advice for one car or one team at one moment of a race.

    Attributes:
        mode: How the race reached APEX. A replay is never ``live``.
        subject: ``car`` or ``team``.
        drivers: One driver, or both of a team with the car that triggered first.
        lap: Last lap completed by the deciding car.
        moment_utc: Race time of the advice; nothing later was used.
        triggers: Why it was computed now.
        status: ``issued`` or ``withheld``.
        withheld_reason: Why there is no advice.
        state_hash: Hash of the race state behind it.
        inputs_sha256: Hash of every event known at that moment.
        unknown: ``field -> reason`` for every required field without a value.
    """

    session_id: str
    mode: EventMode
    subject: str
    team_id: str | None
    drivers: tuple[str, ...]
    lap: int
    moment_utc: datetime
    triggers: tuple[str, ...]
    status: str
    withheld_reason: str | None
    state_hash: str
    inputs_sha256: str
    race_state: dict[str, Any]
    action: str | None
    alternatives: tuple[Alternative, ...]
    benefit: dict[str, Any] | None
    risk: dict[str, Any] | None
    uncertainty: dict[str, Any] | None
    competitors: tuple[dict[str, Any], ...]
    assumptions: dict[str, Any]
    reasons: tuple[str, ...]
    change_conditions: tuple[str, ...]
    versions: dict[str, Any]
    unknown: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Refuse a record with an unexplained gap."""
        missing = [n for n in REQUIRED if not getattr(self, n) and n not in self.unknown]
        if missing:
            raise ValueError(f"no value and no reason for: {', '.join(missing)}")
        if (self.status == WITHHELD) != (self.withheld_reason is not None):
            raise ValueError("a withheld record needs a reason, an issued one must not have one")
        if self.status == ISSUED and self.action is None:
            raise ValueError("an issued recommendation needs an action")

    def content(self) -> dict[str, Any]:
        """Everything except the identity of the run, as plain values."""
        names = [f for f in self.__dataclass_fields__ if f not in ("alternatives", "moment_utc")]
        out = {name: getattr(self, name) for name in names}
        out["mode"] = self.mode.value
        out["moment_utc"] = self.moment_utc.isoformat()
        out["alternatives"] = [vars(a) for a in self.alternatives]
        return dict(json.loads(json.dumps(out, sort_keys=True, default=_plain)))

    def content_sha256(self) -> str:
        """Hash of :meth:`content`."""
        text = json.dumps(self.content(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def recommendation_id(self, run_id: uuid.UUID) -> uuid.UUID:
        """Identity of this record within one run."""
        who = "+".join(self.drivers)
        key = f"{run_id}|{self.subject}|{who}|{self.moment_utc.isoformat()}"
        return uuid.uuid5(NAMESPACE, key)


class Dropped(Exception):  # noqa: N818 - not an error
    """A calculation was given up because its result is no longer wanted."""


def _plain(value: Any) -> Any:
    if hasattr(value, "item"):  # numpy scalars
        return value.item()
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    raise TypeError(f"cannot store {type(value).__name__}")


__all__ = [
    "BUILDER_VERSION",
    "CAR",
    "ISSUED",
    "REQUIRED",
    "TEAM",
    "WITHHELD",
    "Alternative",
    "Dropped",
    "Recommendation",
]
