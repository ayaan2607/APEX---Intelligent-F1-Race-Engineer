"""Advice calculated while the race goes on: dropped, corrected, doubted and alerted."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timedelta
from threading import Event, Thread
from types import SimpleNamespace
from typing import Any

import pytest

from apex.recommendation import alerts as a
from apex.recommendation import desk as d
from apex.recommendation.alerts import AlertNotice
from apex.recommendation.desk import StatusChange
from apex.recommendation.record import Dropped, Recommendation
from apex.streaming.advised_replay import DATA_BACK, AdviceListener, Subject, corrections
from apex.streaming.advised_replay import _known as known
from apex.streaming.live_runner import LiveRunner
from apex.streaming.live_session import LiveSession
from apex.streaming.live_simulation import simulate
from apex.streaming.live_simulator import Faults, SimulatedOpenF1, deliver
from apex.streaming.workers import AtOnce, Beside, InRaceTime, Worker, worker_for
from tests.fakes.advice import FakeAdviser, advice
from tests.fakes.openf1_race import START, STOP_LAP, Records, race_records
from tests.unit.racestate.factory import T0
from tests.unit.recommendation.test_triggers import race
from tests.unit.streaming.test_live_session import session

FOUR = timedelta(seconds=4)
CAR = "ada_testa"


class Desk:
    """Collects what a listener says."""

    def __init__(self, adviser: FakeAdviser, worker: Worker) -> None:
        self.advice: list[Recommendation] = []
        self.statuses: list[StatusChange] = []
        self.notices: list[AlertNotice] = []
        fake: Any = adviser
        self.listener = AdviceListener(
            fake,
            [Subject((CAR,))],
            self.advice.append,
            worker=worker,
            on_status=self.statuses.append,
            on_alert=self.notices.append,
        )
        self.session: LiveSession = session(listener=self.listener)
        self.listener.gate = self.session.why_no_advice

    def raised(self, kind: str) -> list[str]:
        return [n.alert.text for n in self.notices if n.raised and n.alert.kind == kind]

    def status(self, status: str) -> list[StatusChange]:
        return [c for c in self.statuses if c.status == status]


@pytest.fixture(scope="module")
def records() -> Records:
    return race_records()


@pytest.fixture(scope="module")
def server(records: Records) -> SimulatedOpenF1:
    return SimulatedOpenF1(records)


def run(server: SimulatedOpenF1, faults: Faults | None = None, **more: Any) -> Desk:
    out = Desk(FakeAdviser(**more), InRaceTime(FOUR))
    simulate(out.session, server, faults or Faults())
    assert out.session.now is not None
    out.listener.finish(out.session.now)
    return out


def test_advice_arrives_after_the_time_it_took(server: SimulatedOpenF1) -> None:
    out = run(server)
    first = out.status(d.IN_FORCE)[0]
    assert first.record.moment_utc == START + timedelta(seconds=93)
    assert first.at == first.record.moment_utc + FOUR
    assert min(out.listener.waits) == 4.0
    assert max(out.listener.waits) <= 6.0, "calculation, plus 2 s of collecting"


def test_every_advice_ends_exactly_once(server: SimulatedOpenF1) -> None:
    out = run(server)
    began = [id(c.record) for c in out.status(d.IN_FORCE)]
    ended = [id(c.record) for c in out.statuses if c.status not in (d.IN_FORCE, d.FOLLOWED)]
    assert began == ended, "nobody is called in, so none is followed"
    raised = [n.alert.key for n in out.notices if n.raised]
    assert sorted(map(str, raised)) == sorted(
        str(n.alert.key) for n in out.notices if not n.raised
    )


def test_the_plan_before_is_handed_on_until_the_car_stops(server: SimulatedOpenF1) -> None:
    adviser = FakeAdviser()
    out = Desk(adviser, InRaceTime(FOUR))
    simulate(out.session, server, Faults())
    before = [previous for _, _, previous in adviser.asked]
    assert before[0] is None
    assert before[1] == "stay out to the flag"
    assert before.count(None) == 2, "at the start and after the stop"


def test_a_call_is_an_alert_and_is_followed(server: SimulatedOpenF1) -> None:
    stop = STOP_LAP[7]
    out = run(server, plan=lambda lap: ((stop, "hard"),) if lap < stop else ())
    assert out.raised(a.PIT_NOW) == [f"{CAR}: pit now for hard"]
    (followed,) = out.status(d.FOLLOWED)
    assert followed.record.lap == stop - 1, "the stop is reported a lap later"
    assert followed.reason == f"{CAR} entered the pits on lap {stop}"
    assert out.status(d.WITHDRAWN)[0].record.lap == stop


def test_a_new_lap_makes_the_calculation_useless(server: SimulatedOpenF1) -> None:
    out = Desk(FakeAdviser(), InRaceTime(timedelta(seconds=80)))
    simulate(out.session, server, Faults())
    assert out.listener.stats["dropped"] > 0
    assert out.listener.stats["calculations"] == (
        out.listener.stats["dropped"] + len([r for r in out.advice if r.status == "issued"])
    )


def test_the_same_run_twice_says_the_same(server: SimulatedOpenF1) -> None:
    faults = Faults(5, delayed=0.3, max_delay_s=60.0, lost=0.1, outages=((300.0, 60.0),))
    one, two = run(server, faults), run(server, faults)
    assert one.advice == two.advice
    assert [vars(c) for c in one.statuses] == [vars(c) for c in two.statuses]
    assert one.notices == two.notices
    assert one.notices


def test_an_outage_withdraws_the_advice_and_the_end_brings_it_back(
    server: SimulatedOpenF1,
) -> None:
    out = run(server, Faults(outages=((590.0, 120.0),)))
    assert any("live data interrupted" in c.reason for c in out.status(d.WITHDRAWN))
    assert len(out.raised(a.DATA_PROBLEM)) == 1
    assert any(DATA_BACK in record.triggers for record in out.advice)


def test_old_news_raises_no_alerts(server: SimulatedOpenF1) -> None:
    out = Desk(FakeAdviser(), InRaceTime(FOUR))
    simulate(out.session, server, Faults(), join_after=timedelta(minutes=13))
    assert out.raised(a.RIVAL_STOP) == []


def test_corrected_data_withdraw_the_advice(server: SimulatedOpenF1) -> None:
    adviser = FakeAdviser()
    out = Desk(adviser, InRaceTime(FOUR))
    done = False
    for delivery in deliver(server, Faults()):
        record = delivery.message.record
        out.session.receive(delivery.message, delivery.arrival)
        mine = delivery.message.topic == "laps" and record["driver_number"] == 7
        if mine and record["lap_number"] == 3 and record["lap_duration"] is not None and not done:
            done = True
            at = delivery.arrival + timedelta(seconds=10)
            out.listener.gate = None
            out.session.advance(at)
            assert out.listener._follows[0].desk.current is not None
            wrong = {**record, "_id": 10**9, "lap_duration": record["lap_duration"] + 2.0}
            out.session.receive(type(delivery.message)("laps", wrong), at)
            assert out.statuses[-1].status == d.WITHDRAWN
            assert out.statuses[-1].reason == f"data corrected: lap 3 of {CAR}"
            assert adviser.asked[-1][1:] == ((f"data corrected: lap 3 of {CAR}",), None)
            break
    assert done


def test_only_contradicted_values_are_corrections() -> None:
    state, _ = race()
    before = known(state, ["d0", "d1"])
    assert corrections(before, state) == []
    later = state.cars["d0"].model_copy(update={"line_times": {1: T0 + timedelta(seconds=95)}})
    changed = state.model_copy(update={"cars": {**state.cars, "d0": later}})
    assert corrections(before, changed) == ["lap 1 of d0"]
    assert corrections({"d0": (2, None, None, None, None)}, changed) == []


# Workers --------------------------------------------------------------------------


def test_a_dropped_calculation_ends_and_the_next_one_runs() -> None:
    worker, started, ended = Beside(), Event(), Event()

    def endless(check: Callable[[], None]) -> Recommendation:
        started.set()
        try:
            while True:
                check()
                time.sleep(0.001)
        except Dropped:
            ended.set()
            raise

    worker.submit(endless, START)
    assert started.wait(5)
    assert worker.poll(START) is None
    worker.drop()
    worker.submit(lambda _: advice(3, START), START)
    assert ended.wait(5)
    for _ in range(500):
        found = worker.poll(START)
        if found is not None:
            break
        time.sleep(0.01)
    assert found is not None
    assert found.record.lap == 3
    worker.close()


def test_the_worker_fits_the_way_the_race_is_played() -> None:
    assert isinstance(worker_for(None, 4.0), InRaceTime)
    paced = worker_for(1.0, 4.0)
    assert isinstance(paced, Beside)
    paced.close()
    at_once = AtOnce()
    at_once.submit(lambda _: advice(1, START), START)
    assert at_once.poll(START) is not None


def test_a_failed_calculation_ends_a_replay_but_not_a_live_session(
    server: SimulatedOpenF1,
) -> None:
    def fail(_: Callable[[], None]) -> None:
        raise ZeroDivisionError("oops")

    out = Desk(FakeAdviser(during=fail), InRaceTime(FOUR))
    with pytest.raises(ZeroDivisionError):
        simulate(out.session, server, Faults())
    out = Desk(FakeAdviser(during=fail), InRaceTime(FOUR))
    out.listener.forgiving = True
    simulate(out.session, server, Faults())
    assert {r.withheld_reason for r in out.advice} == {
        "the calculation failed: ZeroDivisionError: oops"
    }


def test_messages_do_not_wait_for_a_calculation(server: SimulatedOpenF1) -> None:
    """A calculation that never ends by itself holds nothing up."""

    def slow(check: Callable[[], None]) -> None:
        while True:
            check()
            time.sleep(0.001)

    out = Desk(FakeAdviser(during=slow), Beside())
    inputs = deliver(server, Faults())
    base, begun = server.begin, time.monotonic()
    speed = 400.0

    def now() -> datetime:
        return base + timedelta(seconds=(time.monotonic() - begun) * speed)

    runner = LiveRunner(
        out.session, lambda topic: server.query(topic, now()), SimpleNamespace(now=now)
    )

    def send() -> None:
        runner.on_link(True, "connected", now())
        for item in inputs:
            while now() < item.arrival:
                time.sleep(0.001)
            runner.on_record(item.message.topic, dict(item.message.record), now())

    sender = Thread(target=send)
    runner.run(SimpleNamespace(start=sender.start, stop=sender.join), until=server.end)
    out.listener.worker.close()
    assert out.session.feed.state.leader_laps == 10
    assert out.listener.stats["calculations"] > 0
    assert out.advice == [] or all(r.status == "withheld" for r in out.advice)
    assert 0 < runner.behind_s / speed < 1
