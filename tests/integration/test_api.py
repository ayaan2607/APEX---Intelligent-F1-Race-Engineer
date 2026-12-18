"""The API and every page of the dashboard on a stored run (scratch database)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, insert, select, text
from sqlalchemy.exc import IntegrityError
from starlette.websockets import WebSocketDisconnect
from streamlit.testing.v1 import AppTest

from apex.api.app import create_app
from apex.core.clock import ManualClock
from apex.core.settings import Settings
from apex.dashboard import app as dashboard
from apex.dashboard.client import ApiClient
from apex.domain.enums import EventMode
from apex.recommendation.store import save
from apex.storage import schema
from apex.storage.db import head_revision
from apex.storage.repositories.live_advice import ChangeWriter
from apex.storage.repositories.live_runs import start_run, update_run
from apex.storage.repositories.run_boards import open_board, show_board
from apex.streaming.advised_replay import AdviceListener, Subject
from apex.streaming.advised_run import RunRequest
from apex.streaming.race_replay import RaceReplay
from apex.streaming.run_board import build_board
from apex.streaming.run_process import BusyError, NotRunningError
from tests.fakes.advice import FakeAdviser
from tests.integration.test_live_advice import alert
from tests.integration.test_pit_windows import _Clock
from tests.integration.test_pit_windows import engine as engine
from tests.integration.test_recommendations import mine
from tests.integration.test_team_decisions import season as season
from tests.unit.features.test_feed import CONTEXT, DRIVERS, LAPS
from tests.unit.racestate.factory import T0
from tests.unit.streaming.test_race_replay import EVENTS

pytestmark = pytest.mark.integration
HERE = {"host": "127.0.0.1"}
NOW = datetime(2026, 12, 17, 9, tzinfo=UTC)
BENEFIT = {"points": 0.4, "places": 0.1, "against": "pit now for hard", "clear": True}
RIVAL = {
    "driver_id": "driver_a",
    "seen_from": "driver_b",
    "lap": 5,
    "position_estimated": False,
    "facts": {
        "position": 1,
        "gap_to_focus_s": -1.5,
        "compound": "hard",
        "tyre_age": 4,
        "stops": 1,
        "penalties": [{"kind": "time_penalty", "served": None}],
    },
    "inferences": {
        "pace_vs_focus_s": None,
        "pace_interval_s": None,
        "tyre_loss_per_lap_s": 0.05,
        "situation": {"air": "clean air"},
        "pace_alarm_lap": 4,
    },
    "predictions": {
        "next_stop_lap": None,
        "next_stop_range": None,
        "stop_within": {"1": 0.1, "3": 0.2, "5": 0.3, "10": 0.4},
        "we_undercut": 0.6,
        "it_undercuts": None,
    },
    "windows": {"we_undercut": {"earliest": 6, "strongest": 7, "latest": 9, "p_gain": 0.6}},
    "unknown": {"fuel_load": "no public source shows it"},
}


class Keeper:
    """Takes orders without running anything."""

    current = None

    def __init__(self) -> None:
        self.busy = False
        self.orders: list[tuple[str, Any]] = []
        self.started: list[RunRequest] = []
        self.kinds: list[str] = []

    def start(self, kind: str, request: RunRequest) -> UUID:
        if self.busy:
            raise BusyError("another run is going on: stop it first")
        self.started.append(request)
        self.kinds.append(kind)
        return uuid4()

    def command(self, _run_id: UUID, do: str, value: Any) -> None:
        self.orders.append((do, value))
        if do == "stop":
            raise NotRunningError("this run is not going on")
        if do == "lap":
            raise ValueError("the race has no such lap")
        if do == "pause":
            raise TimeoutError

    def close(self) -> None:
        """Nothing to close."""


def new_run(engine: Engine, mode: str, **changes: Any) -> UUID:
    run_id = uuid4()
    key = None if mode == "replay" else 1
    values = {"run_id": run_id, "session_id": "2025-01-R", "mode": mode, "started_at": NOW}
    more = {"provider_session_key": key, "code_version": "test"}
    start_run(engine, {**values, **more, **changes})
    open_board(engine, run_id, {"event_id": "2025-01"}, NOW)
    return run_id


def picture(run_id: UUID) -> dict[str, Any]:
    changes = {"benefit": BENEFIT, "competitors": (RIVAL,), "mode": EventMode.REPLAY}
    adviser: Any = FakeAdviser(LAPS, changes=changes)
    listener = AdviceListener(adviser, [Subject(("driver_b",))], lambda _: None)
    replay = RaceReplay(EVENTS, CONTEXT, DRIVERS, listener)

    def until_advised(current: RaceReplay) -> None:
        if current.feed.state.leader_laps == 5 and listener.overview(run_id)[0]["advice"]:
            current.stop()

    replay.play(None, until_advised)
    moment = max(e.available_at_utc for e in EVENTS)
    playback = {"status": "playing", "speed": 5.0, "can_pause": True, "can_move": True}
    return build_board(replay.feed, listener, run_id, now=moment, playback=playback, problems=[])


@pytest.fixture
def run(season: Engine) -> UUID:
    """A replay going on, with a picture, one recommendation and one alert."""
    run_id = new_run(season, "replay")
    show_board(season, run_id, picture(run_id), NOW)
    given = mine(benefit=BENEFIT)
    save(season, run_id, [given], "test", _Clock())
    writer = ChangeWriter(season, run_id)
    writer.add_alert("a", True, alert())
    until = T0 + timedelta(minutes=2)
    writer.add_status(
        {
            "recommendation_id": given.recommendation_id(run_id),
            "status": "in_force",
            "at": T0,
            "reason": "lap completed",
            "asked_at": T0,
            "valid_until": until,
            "act_by": None,
        }
    )
    writer.flush()
    return run_id


@pytest.fixture
def keeper() -> Keeper:
    return Keeper()


@pytest.fixture
def http(season: Engine, keeper: Keeper) -> Iterator[TestClient]:
    app = create_app(Settings(), season, keeper, ManualClock(NOW))  # type: ignore[arg-type]
    with TestClient(app, headers=HERE) as client:
        yield client


def kind(answer: Any) -> str:
    assert answer.status_code < 300, answer.text
    return str(answer.json()["label"]["kind"])


def test_everything_about_a_run_carries_its_label(http: TestClient, run: UUID) -> None:
    shown = http.get(f"/runs/{run}")
    assert kind(shown) == "REPLAY"
    data = shown.json()["data"]
    assert (data["run"]["state"], data["behind_s"]) == ("running", 0)
    assert data["board"]["lap"] == 5
    (short,) = http.get(f"/runs/{run}/advice").json()["data"]
    assert [h["status"] for h in short["history"]] == ["in_force"]
    full = http.get(f"/runs/{run}/advice/{short['recommendation_id']}")
    assert kind(full) == "REPLAY"
    assert full.json()["data"]["alternatives"]
    (found,) = http.get(f"/runs/{run}/alerts").json()["data"]
    assert found["kind"] == "rival_stop"
    for path in ("advice", "alerts", "quality"):
        assert kind(http.get(f"/runs/{run}/{path}")) == "REPLAY"
    assert http.get(f"/runs/{run}/advice", params={"lap": 99}).json()["data"] == []
    assert kind(http.get("/health")) == "SYSTEM"
    assert kind(http.get("/races")) == kind(http.get("/results")) == "HISTORICAL"


def test_each_run_in_the_list_has_its_own_label(
    http: TestClient, season: Engine, run: UUID
) -> None:
    live = new_run(season, "live", started_at=NOW + timedelta(seconds=1))
    heard = {"last_message_utc": NOW.isoformat()}
    update_run(season, live, {"stats": heard})
    made_up = new_run(season, "simulated", started_at=NOW - timedelta(days=1), faults="lost")
    rows = {r["run_id"]: r["label"]["kind"] for r in http.get("/runs").json()["data"]}
    assert rows == {str(live): "LIVE", str(run): "REPLAY", str(made_up): "SIMULATED"}
    update_run(season, live, {"finished_at": NOW, "stats": {**heard, "ended": "completed"}})
    assert kind(http.get(f"/runs/{live}")) == "HISTORICAL"


def test_what_is_not_there_is_refused(http: TestClient, run: UUID, season: Engine) -> None:
    other = new_run(season, "replay")
    (short,) = http.get(f"/runs/{run}/advice").json()["data"]
    wrong = f"/runs/{other}/advice/{short['recommendation_id']}"
    for path in (f"/runs/{uuid4()}", wrong, "/races/2025-77"):
        assert http.get(path).status_code == 404


def test_a_run_is_started_and_controlled(http: TestClient, keeper: Keeper, run: UUID) -> None:
    wanted: dict[str, Any] = {"kind": "replay", "event_id": "2025-01", "driver_id": "d1"}
    assert http.post("/runs", json=wanted).status_code == 202
    assert keeper.started[0].started_by == "dashboard"
    assert http.post("/runs", json={**wanted, "team_id": "x"}).status_code == 422
    keeper.busy = True
    assert http.post("/runs", json=wanted).status_code == 409

    def order(do: str, value: Any = None) -> Any:
        return http.post(f"/runs/{run}/commands", json={"do": do, "value": value})

    assert order("resume").json()["data"]["done"]
    assert not order("pause").json()["data"]["done"]
    asked = order("what_if", "25:hard").json()["label"]
    assert (asked["kind"], asked["hypothetical"]) == ("REPLAY", True)
    assert order("lap", 99).status_code == 422
    assert order("lap", "far").status_code == 422
    assert order("explode").status_code == 422
    assert order("stop").status_code == 409


def test_the_feed_sends_labelled_pictures_until_the_run_ends(
    http: TestClient, season: Engine, run: UUID
) -> None:
    path = f"/runs/{run}/feed"
    with http.websocket_connect(path) as socket:
        assert socket.receive_json()["label"]["kind"] == "REPLAY"
        update_run(season, run, {"finished_at": NOW, "stats": {"ended": "stopped"}})
        assert socket.receive_json()["data"]["run"]["state"] == "stopped"
        with pytest.raises(WebSocketDisconnect):
            socket.receive_json()
    with (
        pytest.raises(WebSocketDisconnect),
        http.websocket_connect(path, headers={"origin": "http://evil.example"}),
    ):
        pass


def test_a_live_run_needs_the_session_it_follows(season: Engine) -> None:
    with pytest.raises(IntegrityError, match="feed_has_session_key"):
        new_run(season, "live", provider_session_key=None)


def test_a_database_behind_the_code_is_refused(season: Engine, keeper: Keeper) -> None:
    app = create_app(Settings(), season, keeper)  # type: ignore[arg-type]
    with season.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num = '0017'"))
    try:
        with pytest.raises(RuntimeError, match="0017"), TestClient(app):
            pass
    finally:
        with season.begin() as connection:
            connection.execute(
                text("UPDATE alembic_version SET version_num = :head"), {"head": head_revision()}
            )


# The dashboard -------------------------------------------------------------------------------

type Page = Literal["Race", "Why", "Rivals", "Replay", "How good is it"]


def opened(http: TestClient, page: str) -> AppTest:
    test = AppTest.from_file(dashboard.__file__, default_timeout=60)
    test.session_state["api"] = ApiClient(http)  # type: ignore[arg-type]
    test.session_state["page"] = page
    test.run()
    assert not test.exception, [e.value for e in test.exception]
    return test


def words(test: AppTest) -> str:
    parts = [test.markdown, test.text, test.caption, test.info, test.warning, test.error]
    # Text from outside is shown with its special characters escaped: compare what is read.
    return "\n".join(str(e.value) for part in parts for e in part).replace("\\", "")


@pytest.mark.parametrize(
    ("page", "label"),
    [
        ("Race", "REPLAY"),
        ("Why", "REPLAY"),
        ("Rivals", "REPLAY"),
        ("How good is it", "HISTORICAL"),
    ],
)
def test_every_page_shows_its_label_first(
    http: TestClient, run: UUID, page: str, label: str
) -> None:
    test = opened(http, page)
    below = [e for e in test.main if e.type not in ("title", "html")]
    assert f"<strong>{label}</strong>" in next(
        str(e.value) for e in _leaves(below) if e.type == "markdown"
    )
    first = next(e for e in _leaves(below))
    assert first.type == "markdown", f"{first.type} comes before the label"


def _leaves(found: Any) -> Iterator[Any]:
    for one in found:
        children = getattr(one, "children", None)
        if children:
            yield from _leaves(children.values())
        elif getattr(one, "type", None) not in (None, "html", "title"):
            yield one


def test_no_page_shows_anything_without_a_label(
    http: TestClient, run: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    whole = http.request

    def without_label(method: str, url: str, **more: Any) -> Any:
        answer = whole(method, url, **more)
        answer._content = answer.content.replace(b'"label"', b'"lable"')
        return answer

    monkeypatch.setattr(http, "request", without_label)
    for page in dashboard.PAGES:
        test = opened(http, page)
        assert "has no label, so it is not shown" in words(test)
        assert not test.dataframe
        assert not test.metric


def test_the_pages_say_what_matters(http: TestClient, run: UUID) -> None:
    race = opened(http, "Race")
    assert race.metric[0].value == f"5 / {LAPS}"
    assert race.subheader[0].value == "stay out to the flag"
    assert "+0.40 points against: pit now for hard" in words(race)
    rivals = words(opened(http, "Rivals"))
    for part in ("Observed", "Worked out from it", "Predicted", "Not known: fuel load"):
        assert part in rivals
    why = words(opened(http, "Why"))
    for part in ("Reasons", "What would change it", "Alternatives compared", "What became of it"):
        assert part in why
    results = words(opened(http, "How good is it"))
    assert "missed their target" in results


def test_the_replay_page_starts_what_was_chosen(
    http: TestClient, season: Engine, keeper: Keeper, run: UUID
) -> None:
    with season.begin() as connection:
        stored: UUID = connection.execute(select(schema.ingestion_run.c.run_id)).scalar_one()
        connection.execute(
            insert(schema.event_log_session).values(
                session_id="2025-01-R",
                generator="test",
                generator_version=1,
                event_count=0,
                events_sha256="",
                ingestion_run_id=stored,
                generated_at=NOW,
            )
        )
    page = opened(http, "Replay")

    def field(kind: str, label: str) -> Any:
        fields: Any = page.get(kind)
        return next(e for e in fields if e.label == label)

    field("radio", "How").set_value("Simulated live feed").run()
    field("selectbox", "What goes wrong").set_value("lost messages").run()
    field("radio", "Advise").set_value("A team").run()
    field("button", "Start").click().run()
    assert not page.exception, [e.value for e in page.exception]
    (request,) = keeper.started
    assert (request.event_id, request.team_id, request.driver_id) == ("2025-01", "x", None)
    assert (keeper.kinds, request.fault, request.started_by) == (
        ["simulated"],
        "lost",
        "dashboard",
    )


def test_an_interrupted_run_says_so(season: Engine, keeper: Keeper, run: UUID) -> None:
    later = ManualClock(NOW + timedelta(minutes=5))
    app = create_app(Settings(), season, keeper, later)  # type: ignore[arg-type]
    with TestClient(app, headers=HERE) as http:
        assert "broke off without finishing" in words(opened(http, "Race"))
