"""Ghosts asked for in a run: started, updated, ended and served (scratch database)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, insert
from sqlalchemy.exc import IntegrityError

from apex.api.app import create_app
from apex.core.settings import Settings
from apex.features.feed import RaceFeed
from apex.ghost.scenario import Checked
from apex.storage import schema
from apex.storage.repositories import ghosts
from apex.streaming.ghost_following import GhostAsked, GhostWatch, _Answer, _Bench, _Task
from tests.integration.test_ghosts import result, values
from tests.integration.test_pit_windows import engine as engine
from tests.integration.test_team_decisions import season as season

pytestmark = pytest.mark.integration

AT = datetime(2026, 12, 23, 12, tzinfo=UTC)


class Bench:
    """Answers instead of simulating."""

    def __init__(self) -> None:
        self.tasks: list[_Task] = []
        self.next: _Answer | None = None

    def work(self, task: _Task) -> _Answer:
        self.tasks.append(task)
        if self.next is not None:
            return self.next
        lap = len(self.tasks) + 9
        checked = task.checked or Checked(((11, "hard"),), (), ())
        first = task.first_lap or lap
        return _Answer(result(lap=lap), {"lap": lap}, checked, first, took_s=0.1)


class Feed:
    """A race with one car on a given lap."""

    def __init__(self) -> None:
        self.car = SimpleNamespace(laps_completed=0, retired_utc=None)
        self.state = SimpleNamespace(cars={"d2": self.car})

    def table(self) -> None:
        return None

    def track_status(self) -> str:
        return "green"

    def retired(self) -> frozenset[str]:
        return frozenset()


class Race:
    """A run, its ghosts and what they see."""

    def __init__(self, engine: Engine, planned: tuple[str, ...] = ()) -> None:
        self.engine, self.feed, self.bench = engine, Feed(), Bench()
        self.run_id, self.asked = uuid.uuid4(), 0
        with engine.begin() as connection:
            connection.execute(
                insert(schema.live_run).values(
                    run_id=self.run_id,
                    session_id="2025-01-R",
                    mode="replay",
                    started_at=AT,
                    stats={},
                    problems=[],
                    code_version="test",
                )
            )
        self.watch = GhostWatch(
            engine,
            Settings(_env_file=None),
            self.run_id,
            "2025-01-R",
            "test",
            cast(Any, SimpleNamespace(now=lambda: AT)),
            at_once=True,
            planned=[GhostAsked.read(p) for p in planned],
        )
        self.watch._bench = cast(_Bench, self.bench)

    def lap(self, lap: int) -> dict[str, Any]:
        """The car completes ``lap``; what became of the last ghost asked for."""
        self.feed.car.laps_completed = lap
        self.watch._looked = float("-inf")
        self.watch.tend(cast(RaceFeed, self.feed), AT + timedelta(minutes=lap))
        found = ghosts.follows(self.engine, self.run_id)
        return found[-1] if found else {}

    def ask(self, driver: str = "d2", plan: str = "now:hard") -> uuid.UUID:
        self.asked += 1
        at = AT + timedelta(seconds=self.asked)
        return ghosts.ask_follow(self.engine, self.run_id, driver, plan, "", at)


def test_a_ghost_is_updated_once_a_lap_and_ends_on_request(season: Engine) -> None:
    race = Race(season)
    key = race.ask()
    first = race.lap(10)
    assert first["status"] == "following"
    race.lap(10)
    race.lap(11)
    found = ghosts.results(season, first["ghost_scenario_id"])
    assert [r["known_lap"] for r in found] == [10, 11]
    assert found[1]["known_at"] == AT + timedelta(minutes=11)
    stored = ghosts.scenario(season, first["ghost_scenario_id"])
    assert stored is not None
    assert (stored["world"], stored["run_id"], stored["branch_lap"]) == (
        "followed",
        race.run_id,
        10,
    )
    assert race.bench.tasks[1].first_lap == 10, "a new worker could take over"
    listed = {g["ghost_scenario_id"] for g in ghosts.scenarios(season)}
    assert stored["ghost_scenario_id"] not in listed, "it belongs to its run"

    assert ghosts.ask_stop(season, race.run_id, key)
    assert race.lap(12)["reason"] == "ended on request"
    assert not ghosts.ask_stop(season, race.run_id, key)
    assert len(race.bench.tasks) == 2


def test_why_a_ghost_does_not_start_waits_or_ends(season: Engine) -> None:
    race = Race(season)
    race.ask()
    race.bench.next = _Answer(refused="stops must be in order")
    assert (race.lap(10)["status"], race.lap(10)["reason"]) == (
        "refused",
        "stops must be in order",
    )
    race.bench.next = None
    race.ask()
    race.watch.doubt = lambda _: "no connection"
    waiting = race.lap(11)
    assert (waiting["status"], waiting["reason"]) == (
        "asked",
        "waiting for good data: no connection",
    )
    race.watch.doubt = lambda _: None
    assert race.lap(11)["reason"] is None
    race.bench.next = _Answer(ended="red flag")
    assert (race.lap(12)["status"], race.lap(12)["reason"]) == ("ended", "red flag")
    race.bench.next = None
    race.ask()
    race.lap(13)
    race.feed.car.retired_utc = AT
    assert race.lap(13)["reason"] == "d2 has retired"


def test_three_at_most_and_all_end_with_the_run(season: Engine) -> None:
    race = Race(season, planned=("d2@5=now:hard",))
    assert race.lap(4) == {}
    assert race.lap(5)["status"] == "following"
    for _ in range(3):
        race.ask()
    race.lap(6)
    states = [f["status"] for f in ghosts.follows(season, race.run_id)]
    assert sorted(states) == ["following"] * 3 + ["refused"]
    race.watch.close()
    ended = ghosts.follows(season, race.run_id)
    assert {f["status"] for f in ended} == {"ended", "refused"}
    assert "the run has ended" in {f["reason"] for f in ended}


def test_only_a_followed_ghost_names_a_run(season: Engine) -> None:
    race = Race(season)
    with pytest.raises(IntegrityError):
        ghosts.add_scenario(season, values(world="followed"), AT)
    with pytest.raises(IntegrityError):
        ghosts.add_scenario(season, values(run_id=race.run_id), AT)


def test_the_api_asks_shows_and_ends(season: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    race = Race(season)
    on = Settings(_env_file=None, follow_ghosts=True)
    client = TestClient(create_app(on, season), base_url="http://localhost")
    url = f"/runs/{race.run_id}/ghosts"
    monkeypatch.setattr("apex.api.app.run_state", lambda *_: "running")
    asked = client.post(url, json={"driver_id": "d2", "plan": "now:hard"})
    assert asked.status_code == 202, asked.text
    off = Settings(_env_file=None, follow_ghosts=False)
    refused = TestClient(create_app(off, season), base_url="http://localhost").post(
        url, json={"driver_id": "d2", "plan": "now:hard"}
    )
    assert refused.status_code == 409
    assert "switched off" in refused.json()["detail"]
    key = asked.json()["data"]["ghost_follow_id"]
    race.lap(10)
    race.lap(11)
    answer = client.get(url).json()
    assert answer["label"]["hypothetical"]
    assert answer["data"][0]["ghost"]["known_lap"] == 11
    assert client.post(url, json={"driver_id": "d2", "plan": "soon"}).status_code == 422
    assert client.post(url, json={"driver_id": "nobody", "plan": "none"}).status_code == 422
    assert client.delete(f"{url}/{key}").status_code == 202
    assert client.delete(f"{url}/{uuid.uuid4()}").status_code == 404
    monkeypatch.setattr("apex.api.app.run_state", lambda *_: "completed")
    assert client.post(url, json={"driver_id": "d2", "plan": "none"}).status_code == 409
