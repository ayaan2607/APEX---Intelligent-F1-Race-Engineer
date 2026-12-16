"""Advice in force, and alerts."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from apex.domain.enums import PenaltyType
from apex.domain.events import payloads as p
from apex.recommendation import alerts as a
from apex.recommendation import desk as d
from apex.recommendation.alerts import Alert, AlertBook, AlertConfig, AlertNotice
from apex.recommendation.desk import AdviceDesk, StatusChange
from tests.fakes.advice import advice
from tests.unit.racestate.factory import T0, event, pit, weather
from tests.unit.recommendation.test_triggers import race

NOW = T0 + timedelta(seconds=100)
PIT = ((2, "hard"),)


def minutes(n: float) -> datetime:
    return NOW + timedelta(minutes=n)


# Advice in force ------------------------------------------------------------------


@pytest.fixture
def changes() -> list[StatusChange]:
    return []


@pytest.fixture
def desk(changes: list[StatusChange]) -> AdviceDesk:
    return AdviceDesk(changes.append)


def issue(desk: AdviceDesk, *plans: Any, at: datetime = NOW, **more: Any) -> None:
    names = ("d1", "d2")[: len(plans)]
    record = advice(1, at - timedelta(seconds=4), plans, names, **more)
    desk.issue(record, race()[0], at - timedelta(seconds=5), at)


def test_newer_advice_replaces_older(desk: AdviceDesk, changes: list[StatusChange]) -> None:
    issue(desk, ())
    issue(desk, PIT, at=minutes(1))
    assert [c.status for c in changes] == [d.IN_FORCE, d.REPLACED, d.IN_FORCE]
    assert changes[0].asked_at == NOW - timedelta(seconds=5)
    assert changes[0].record is changes[1].record
    assert desk.current is changes[2].record


def test_a_call_is_followed_missed_or_contradicted(
    desk: AdviceDesk, changes: list[StatusChange]
) -> None:
    issue(desk, PIT)
    desk.pitted("d1", 2, minutes(1))
    assert (changes[-1].status, desk.previous) == (d.FOLLOWED, None)
    issue(desk, PIT)
    desk.lap_over("d1", minutes(1))
    assert changes[-1].status == d.EXPIRED
    assert desk.previous is not None
    issue(desk, ())
    desk.lap_over("d1", minutes(1))
    assert changes[-1].status == d.IN_FORCE
    desk.pitted("d1", 2, minutes(1))
    assert changes[-1].status == d.WITHDRAWN


def test_a_stop_reported_late_belongs_to_the_call_for_its_lap(
    desk: AdviceDesk, changes: list[StatusChange]
) -> None:
    issue(desk, PIT)
    called = desk.current
    desk.lap_over("d1", minutes(1))
    state = race()[0]
    car = state.cars["d1"].model_copy(update={"laps_completed": 2})
    later = state.model_copy(update={"cars": {**state.cars, "d1": car}})
    desk.issue(advice(2, minutes(1), (((3, "hard"),),), ("d1",)), later, minutes(1), minutes(1))
    wrong = desk.current
    desk.pitted("d1", 2, minutes(1.3))
    assert [c.status for c in changes[-2:]] == [d.FOLLOWED, d.WITHDRAWN]
    assert changes[-2].record is called
    assert changes[-1].record is wrong


def test_a_call_taken_back_was_not_followed(desk: AdviceDesk, changes: list[StatusChange]) -> None:
    issue(desk, PIT)
    issue(desk, (), at=minutes(0.5))
    desk.pitted("d1", 2, minutes(1))
    assert changes[-1].status == d.WITHDRAWN
    assert d.FOLLOWED not in {c.status for c in changes}


def test_only_the_car_called_in_counts_for_a_team(
    desk: AdviceDesk, changes: list[StatusChange]
) -> None:
    issue(desk, (), PIT)
    assert desk.current is not None
    assert d.stopping(desk.current) == ("d2",)
    desk.lap_over("d1", minutes(1))
    assert changes[-1].status == d.IN_FORCE
    desk.pitted("d2", 2, minutes(1))
    assert changes[-1].status == d.FOLLOWED


def test_advice_expires_and_mistrusted_advice_is_not_built_upon(
    desk: AdviceDesk, changes: list[StatusChange]
) -> None:
    issue(desk, ())
    assert desk.valid_until == NOW + d.NO_LAP
    desk.advance(NOW + d.NO_LAP)
    assert changes[-1].status == d.IN_FORCE
    desk.advance(NOW + d.NO_LAP + timedelta(seconds=1))
    assert changes[-1].status == d.EXPIRED
    issue(desk, ())
    desk.distrust("data corrected", minutes(5))
    assert (changes[-1].status, desk.current, desk.previous) == (d.WITHDRAWN, None, None)


def test_a_record_without_advice_ends_the_advice(
    desk: AdviceDesk, changes: list[StatusChange]
) -> None:
    issue(desk, ())
    issue(
        desk,
        (),
        status="withheld",
        withheld_reason="red flag",
        action=None,
        alternatives=(),
        unknown=dict.fromkeys(("action", "alternatives", "competitors"), "red flag"),
    )
    assert changes[-1].reason == "no advice: red flag"
    assert desk.current is None


def test_the_call_comes_before_the_end_of_the_lap(
    desk: AdviceDesk, changes: list[StatusChange]
) -> None:
    state, _ = race()
    car = state.cars["d1"]
    times = {1: NOW - timedelta(seconds=100), 2: NOW - timedelta(seconds=10)}
    car = car.model_copy(update={"line_times": times, "laps_completed": 2})
    state = state.model_copy(update={"cars": {**state.cars, "d1": car}})
    desk.issue(advice(2, NOW, (((3, "hard"),),), ("d1",)), state, NOW, NOW)
    assert changes[-1].act_by == NOW + timedelta(seconds=80 - 20)
    assert changes[-1].valid_until == NOW + timedelta(seconds=80) + d.GRACE


# Alerts ---------------------------------------------------------------------------


@pytest.fixture
def notices() -> list[AlertNotice]:
    return []


@pytest.fixture
def book(notices: list[AlertNotice]) -> AlertBook:
    return AlertBook(notices.append)


def alert(lap: int = 5, kind: str = a.THREAT, basis: str = a.PREDICTION) -> Alert:
    until = minutes(lap)
    return Alert(kind, "d2", "d1", a.WATCH, basis, lap, NOW, until, "text", "reason")


def test_an_open_alert_is_not_repeated_and_then_rests(
    book: AlertBook, notices: list[AlertNotice]
) -> None:
    assert book.raise_(alert(5))
    assert not book.raise_(alert(6))
    book.advance(minutes(5.5), 5)
    assert len(notices) == 1, "the newer alert kept it open"
    book.keep_only(a.THREAT, set(), minutes(6), 7)
    assert [n.raised for n in notices] == [True, False]
    assert not book.raise_(alert(11))
    assert book.raise_(alert(12))


def test_facts_and_calls_do_not_rest(book: AlertBook) -> None:
    for kind, basis in ((a.TRACK, a.FACT), (a.PIT_NOW, a.PREDICTION)):
        assert book.raise_(alert(5, kind, basis))
        book.end(minutes(1), "over", 5, kind)
        assert book.raise_(alert(6, kind, basis))


def test_alerts_run_out(book: AlertBook, notices: list[AlertNotice]) -> None:
    book.raise_(alert(5))
    book.advance(minutes(5.1), 5)
    assert (notices[-1].raised, notices[-1].reason, book.open) == (False, "over", {})


def test_events_near_our_car_are_reported_as_facts() -> None:
    batch = [
        pit("d2", NOW, 22_000, 2)[0],
        pit("d1", NOW, 22_000, 2)[0],
        pit("d5", NOW, 22_000, 2)[0],
        event(
            p.PenaltyIssued(
                penalty_type=PenaltyType.TIME, seconds=5, reason="track limits", source_message="x"
            ),
            NOW,
            endpoint="race_control",
            driver="d1",
        ),
    ]
    found = a.event_alerts(batch, {"d1", "d2"}, ("d1",), 2, NOW)
    assert [x.kind for x in found] == [a.RIVAL_STOP, a.PENALTY]
    assert found[0].text == "d2 has stopped"
    assert (found[1].text, found[1].reason) == ("penalty for d1: 5 s", "track limits")
    assert {x.basis for x in found} == {a.FACT}


def test_rain_is_reported_only_when_measured() -> None:
    dry = weather(NOW)
    assert a.rain_alert([dry], 3, NOW) is None
    unknown = dry.payload.model_copy(
        update={"rainfall": None, "unknown_reasons": {"rainfall": "missing_at_source"}}
    )
    assert a.rain_alert([dry.model_copy(update={"payload": unknown})], 3, NOW) is None
    wet = dry.model_copy(update={"payload": dry.payload.model_copy(update={"rainfall": True})})
    found = a.rain_alert([wet], 3, NOW)
    assert found is not None
    assert "dry races only" in found.reason


def rival(undercut: float | None, stop: float, in_pit: bool = False) -> dict[str, Any]:
    return {
        "driver_id": "d2",
        "seen_from": "d1",
        "facts": {"in_pit_lane": in_pit},
        "inferences": {"pace_alarm_lap": None},
        "predictions": {
            "it_undercuts": undercut,
            "we_undercut": None,
            "stop_within": {"1": stop, "3": stop, "5": stop, "10": stop},
        },
        "windows": {},
    }


def test_a_threat_needs_both_the_chance_and_the_stop() -> None:
    config = AlertConfig(threat_undercut=0.5, threat_stop=0.3)
    assert a.is_threat(rival(0.6, 0.4), config)
    assert not a.is_threat(rival(0.4, 0.4), config)
    assert not a.is_threat(rival(0.6, 0.2), config)
    assert not a.is_threat(rival(None, 0.9), config)
    assert not a.is_threat(rival(0.6, 0.4, in_pit=True), config)


def test_predicted_alerts_state_their_numbers_and_no_cause() -> None:
    slow = rival(0.85, 0.15)
    slow["inferences"]["pace_alarm_lap"] = 9
    slow["predictions"]["we_undercut"] = 0.7
    slow["windows"] = {"we_undercut": {"earliest": 12, "latest": 14}}
    state = {"track_status": "green", "cars": {}, "pace_losses": {"d1": 8}}
    record = advice(10, NOW, ((),), ("d1",), competitors=(slow,), race_state=state)
    found = a.rival_alerts(record, NOW, None, AlertConfig(threats=True))
    assert [x.kind for x in found] == [a.THREAT, a.CHANCE, a.PACE_LOSS, a.PACE_LOSS]
    assert "85%" in found[0].reason
    assert found[0].urgency == a.INFO
    assert found[1].reason.endswith("laps 12 to 14")
    assert all("do not show the cause" in x.reason for x in found[2:])
    assert [x.driver_id for x in found[2:]] == [None, "d1"]
    assert {x.basis for x in found} == {a.PREDICTION}
    # Threats failed their test on 2025 and are off unless asked for.
    assert a.rival_alerts(record, NOW, None, AlertConfig()) == found[1:]


def test_a_call_names_the_car_the_tyre_and_the_time() -> None:
    record = advice(1, NOW, ((), PIT), ("d1", "d2"))
    (found,) = a.advice_alerts(record, NOW, minutes(1), minutes(2))
    assert (found.text, found.urgency, found.driver_id) == ("d2: pit now for hard", a.ACT, "d2")
    assert found.detail["act_by"] == minutes(1).isoformat()
    assert a.advice_alerts(advice(1, NOW), NOW, None, None) == []
