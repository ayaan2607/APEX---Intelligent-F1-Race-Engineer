"""Short messages about what matters now (decisions V4 and V5).

An :class:`Alert` says what happened or is likely to happen, why APEX thinks so, how urgent it
is and how long it counts. Its ``basis`` keeps facts, predictions and data problems apart. An
alert never gives a cause that the data do not show.

* **Facts** are raised as soon as the event arrives, without any calculation.
* **Predictions** come from the advice and the rival profiles calculated with it.

:class:`AlertBook` suppresses repeats: an alert that is still open is not raised again, and a
prediction about the same pair of cars rests for :data:`REST_LAPS` laps after it has ended.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from apex.domain.events import EventEnvelope
from apex.domain.events import payloads as p
from apex.domain.events.types import EventType
from apex.recommendation.desk import stopping
from apex.recommendation.record import ISSUED, Recommendation

ACT, WATCH, INFO = "act", "watch", "info"
URGENCIES = (ACT, WATCH, INFO)
FACT, PREDICTION, DATA = "fact", "prediction", "data"
BASES = (FACT, PREDICTION, DATA)
PIT_NOW, TRACK, THREAT, CHANCE, RIVAL_STOP, PENALTY, RAIN, PACE_LOSS, DATA_PROBLEM = (
    "pit_now",
    "track_status",
    "undercut_threat",
    "undercut_chance",
    "rival_stop",
    "penalty",
    "rain",
    "pace_loss",
    "data_problem",
)
KINDS = (PIT_NOW, TRACK, THREAT, CHANCE, RIVAL_STOP, PENALTY, RAIN, PACE_LOSS, DATA_PROBLEM)
REST_LAPS = 5
DRY_FOR = timedelta(minutes=10)
"""The rain alert ends after this long without rain."""
BRIEF = timedelta(minutes=2)
"""How long a single event counts as news."""


@dataclass(frozen=True)
class AlertConfig:
    """Thresholds of the predicted alerts (decision V5).

    Those of a threat were chosen on 2023-2024. Higher stop chances do worse: there the
    forecast is far too sure, because it does not know when a team stretches a stint. On 2025
    the rival then stopped less often than usual, so threats are not raised by default.

    Attributes:
        threat_undercut: Least chance that the rival gains our place by stopping first.
        threat_stop: Least chance that it stops within :attr:`threat_laps`.
        threat_laps: Horizon of that stop (one of the forecast's horizons).
        chance_undercut: Least chance that we gain its place by stopping first.
        threats: Raise undercut threats at all (off: they failed their test on 2025).
    """

    threat_undercut: float = 0.8
    threat_stop: float = 0.1
    threat_laps: int = 3
    chance_undercut: float = 0.6
    threats: bool = False


@dataclass(frozen=True)
class Alert:
    """One message.

    Attributes:
        kind: One of :data:`KINDS`.
        about: What it is about, e.g. a rival; with ``kind`` and ``driver_id`` it identifies
            the alert.
        driver_id: Our car concerned (``None``: the whole race).
        urgency: ``act`` (decide this lap), ``watch`` or ``info``.
        basis: ``fact``, ``prediction`` or ``data``.
        lap: Last lap completed by our car.
        raised_at: When.
        valid_until: When it ends by itself (``None``: when its reason is gone).
        text: The message.
        reason: The facts or numbers behind it.
        detail: Those numbers for further use.
        record: The recommendation behind it, if any.
    """

    kind: str
    about: str
    driver_id: str | None
    urgency: str
    basis: str
    lap: int
    raised_at: datetime
    valid_until: datetime | None
    text: str
    reason: str
    detail: dict[str, Any] = field(default_factory=dict)
    record: Recommendation | None = None

    @property
    def key(self) -> tuple[str, str, str | None]:
        """What makes it the same alert a lap later."""
        return (self.kind, self.about, self.driver_id)


@dataclass(frozen=True)
class AlertNotice:
    """An alert was raised, or ended."""

    alert: Alert
    raised: bool
    at: datetime
    reason: str


class AlertBook:
    """The open alerts of one car or team.

    Args:
        on_notice: Receives every alert as it is raised and as it ends.
    """

    def __init__(self, on_notice: Callable[[AlertNotice], None]) -> None:
        """Start without alerts."""
        self._on_notice = on_notice
        self.restart()

    def restart(self) -> None:
        """Forget everything."""
        self.open: dict[tuple[str, str, str | None], Alert] = {}
        self._ended: dict[tuple[str, str, str | None], int] = {}

    def raise_(self, alert: Alert) -> bool:
        """Raise an alert unless it is open or resting; say whether it was raised.

        An open one lives on as long as the newer one would.
        """
        held = self.open.get(alert.key)
        if held is not None:
            self.open[alert.key] = Alert(**{**vars(held), "valid_until": alert.valid_until})
            return False
        ended = self._ended.get(alert.key)
        rests = alert.basis == PREDICTION and alert.kind != PIT_NOW
        if rests and ended is not None and alert.lap < ended + REST_LAPS:
            return False
        self.open[alert.key] = alert
        self._on_notice(AlertNotice(alert, True, alert.raised_at, alert.reason))
        return True

    def end(
        self,
        at: datetime,
        reason: str,
        lap: int,
        kind: str | None = None,
        about: str | None = None,
        driver_id: str | None = None,
    ) -> None:
        """End the open alerts that match."""
        for key in [
            k
            for k in self.open
            if kind in (None, k[0]) and about in (None, k[1]) and driver_id in (None, k[2])
        ]:
            alert = self.open.pop(key)
            self._ended[key] = lap
            self._on_notice(AlertNotice(alert, False, at, reason))

    def keep_only(
        self, kind: str, keys: Collection[tuple[str, str, str | None]], at: datetime, lap: int
    ) -> None:
        """End the open alerts of a kind that no longer apply."""
        for key in [k for k in self.open if k[0] == kind and k not in keys]:
            self.end(at, "no longer the case", lap, *key)

    def advance(self, now: datetime, lap: int) -> None:
        """Let time pass: end what has run out."""
        for key, alert in list(self.open.items()):
            if alert.valid_until is not None and now > alert.valid_until:
                self.end(now, "over", lap, *key)


# What raises an alert ------------------------------------------------------------


TRACK_TEXT = {
    "safety car": ("safety car", ACT, "stops cost less time while it is out"),
    "VSC": ("virtual safety car", ACT, "stops cost less time while it lasts"),
    "red flag": ("red flag: the race is stopped", ACT, "tyres can be changed without a stop"),
}


def track_alert(status: str, before: str, lap: int, now: datetime) -> Alert:
    """The track status changed (as strategy sees it)."""
    if status in TRACK_TEXT:
        text, urgency, reason = TRACK_TEXT[status]
        return Alert(TRACK, status, None, urgency, FACT, lap, now, None, text, reason)
    text = f"track green again after {before}"
    reason = "stops cost the full time again"
    return Alert(TRACK, status, None, INFO, FACT, lap, now, now + BRIEF, text, reason)


def event_alerts(
    batch: Iterable[EventEnvelope],
    near: Collection[str],
    ours: Collection[str],
    lap: int,
    now: datetime,
) -> list[Alert]:
    """Alerts for what just happened to our cars and the cars near them."""
    out = []
    for event in batch:
        driver = event.driver_id
        if driver is None or driver not in near:
            continue
        mine = driver in ours
        if event.event_type is EventType.PIT_ENTRY and not mine:
            text = f"{driver} has stopped"
            reason = "a car within two places entered the pits"
            about = f"{driver} lap {event.lap}"
            out.append(
                Alert(RIVAL_STOP, about, None, WATCH, FACT, lap, now, now + BRIEF, text, reason)
            )
        elif isinstance(event.payload, p.PenaltyIssued):
            payload = event.payload
            what = f"{payload.seconds} s" if payload.seconds else payload.penalty_type.value
            text = f"penalty for {driver}: {what.replace('_', ' ')}"
            reason = payload.reason or "no reason published"
            out.append(
                Alert(
                    PENALTY,
                    f"{driver} {event.event_time_utc.isoformat()}",
                    driver if mine else None,
                    WATCH,
                    FACT,
                    lap,
                    now,
                    now + BRIEF,
                    text,
                    reason,
                )
            )
    return out


def rain_alert(batch: Iterable[EventEnvelope], lap: int, now: datetime) -> Alert | None:
    """Rain was measured at the track."""
    for event in batch:
        payload = event.payload
        if isinstance(payload, p.WeatherObserved) and payload.rainfall is True:
            return Alert(
                RAIN,
                "rain",
                None,
                ACT,
                FACT,
                lap,
                now,
                now + DRY_FOR,
                "rain at the track",
                "the weather station reports rain; the models cover dry races only",
            )
    return None


def advice_alerts(
    record: Recommendation, at: datetime, act_by: datetime | None, until: datetime | None
) -> list[Alert]:
    """``pit now`` for every car the advice calls in."""
    out = []
    best = record.alternatives[0] if record.alternatives else None
    cars = [c["driver_id"] for c in best.detail.get("cars", ())] if best else []
    plans = dict(zip(cars or record.drivers, best.plan, strict=True)) if best else {}
    for driver in stopping(record):
        compound = plans[driver][0][1]
        reason = record.reasons[0]
        detail = {"compound": compound, "act_by": None if act_by is None else act_by.isoformat()}
        text = f"{driver}: pit now for {compound}"
        out.append(
            Alert(
                PIT_NOW,
                "stop",
                driver,
                ACT,
                PREDICTION,
                record.lap,
                at,
                until,
                text,
                reason,
                detail,
                record,
            )
        )
    return out


def is_threat(rival: dict[str, Any], config: AlertConfig) -> bool:
    """The rival would probably take our place by stopping first, and may stop soon."""
    ahead = rival["predictions"]
    undercut = ahead["it_undercuts"]
    soon = ahead["stop_within"][str(config.threat_laps)]
    return bool(
        undercut is not None
        and undercut >= config.threat_undercut
        and soon >= config.threat_stop
        and not rival["facts"]["in_pit_lane"]
    )


def rival_alerts(
    record: Recommendation, at: datetime, until: datetime | None, config: AlertConfig
) -> list[Alert]:
    """Undercuts by and against the cars nearby, and unusual pace losses."""
    if record.status != ISSUED:
        return []
    out = []
    for rival in record.competitors:
        driver, name, ahead = rival["seen_from"], rival["driver_id"], rival["predictions"]
        windows = rival.get("windows", {})
        soon = ahead["stop_within"][str(config.threat_laps)]
        if config.threats and is_threat(rival, config):
            chance = ahead["it_undercuts"]
            out.append(
                Alert(
                    THREAT,
                    name,
                    driver,
                    INFO,
                    PREDICTION,
                    record.lap,
                    at,
                    until,
                    f"{name} may undercut {driver}",
                    f"{chance:.0%} chance to get past by stopping first, {soon:.0%} to stop"
                    f" within {config.threat_laps} laps",
                    {"window": windows.get("it_undercuts"), "p_undercut": chance, "p_stop": soon},
                    record,
                )
            )
        chance = ahead["we_undercut"]
        if chance is not None and chance >= config.chance_undercut:
            window = windows.get("we_undercut") or {}
            laps = window.get("earliest"), window.get("latest")
            when = "" if None in laps else f", laps {laps[0]} to {laps[1]}"
            out.append(
                Alert(
                    CHANCE,
                    name,
                    driver,
                    INFO,
                    PREDICTION,
                    record.lap,
                    at,
                    until,
                    f"{driver} can undercut {name}",
                    f"{chance:.0%} chance to get past by stopping first{when}",
                    {"window": window or None, "p_undercut": chance},
                    record,
                )
            )
        alarm = rival["inferences"]["pace_alarm_lap"]
        if alarm is not None:
            out.append(_pace_alert(name, None, alarm, record, at, until))
    for driver, alarm in record.race_state.get("pace_losses", {}).items():
        out.append(_pace_alert(driver, driver, alarm, record, at, until))
    return out


def _pace_alert(
    name: str,
    ours: str | None,
    alarm: int,
    record: Recommendation,
    at: datetime,
    until: datetime | None,
) -> Alert:
    return Alert(
        PACE_LOSS,
        name,
        ours,
        WATCH,
        PREDICTION,
        record.lap,
        at,
        until,
        f"{name} is unusually slow since lap {alarm}",
        "slower than its tyres, fuel and traffic explain; the data do not show the cause",
        {"lap": alarm},
        record,
    )


def data_alert(problem: str, reason: str, lap: int, now: datetime) -> Alert:
    """The live data are not good enough for advice."""
    text = "no advice: live data not good enough"
    return Alert(DATA_PROBLEM, problem, None, ACT, DATA, lap, now, None, text, reason)


__all__ = [
    "BASES",
    "KINDS",
    "URGENCIES",
    "Alert",
    "AlertBook",
    "AlertConfig",
    "AlertNotice",
    "advice_alerts",
    "data_alert",
    "event_alerts",
    "is_threat",
    "rain_alert",
    "rival_alerts",
    "track_alert",
]
