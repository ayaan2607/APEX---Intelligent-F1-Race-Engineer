"""Stored alerts and what became of live advice (scratch database)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, insert, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from apex.recommendation.store import save
from apex.storage import schema
from apex.storage.repositories.live_advice import ChangeWriter, load_alerts, load_statuses
from apex.storage.repositories.live_runs import start_run
from tests.integration.test_pit_windows import _Clock
from tests.integration.test_pit_windows import engine as engine
from tests.integration.test_recommendations import mine
from tests.integration.test_team_decisions import season as season
from tests.unit.racestate.factory import T0

pytestmark = pytest.mark.integration


def started(engine: Engine) -> UUID:
    run_id = uuid4()
    start_run(
        engine,
        {
            "run_id": run_id,
            "session_id": "2025-01-R",
            "mode": "simulated",
            "provider_session_key": 1,
            "faults": "none",
            "started_at": T0,
            "code_version": "test",
        },
    )
    return run_id


def alert(kind: str = "rival_stop", **more: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "kind": kind,
        "about": "d1 lap 3",
        "driver_id": None,
        "urgency": "watch",
        "basis": "fact",
        "lap": 3,
        "at": T0,
        "valid_until": T0 + timedelta(minutes=2),
        "text": "d1 has stopped",
        "reason": "a car within two places entered the pits",
        "detail": {},
        "recommendation_id": None,
    }
    return {**values, **more}


def test_alerts_come_back_with_their_end(season: Engine) -> None:
    run_id = started(season)
    writer = ChangeWriter(season, run_id)
    writer.add_alert("a", True, alert())
    writer.flush()
    writer.add_alert("b", True, alert("pit_now", driver_id="d2", urgency="act"))
    writer.add_alert("a", False, alert(at=T0 + timedelta(minutes=2), reason="over"))
    writer.flush()
    writer.flush()
    first, second = load_alerts(season, run_id)
    assert (first["ended_at"], first["end_reason"]) == (T0 + timedelta(minutes=2), "over")
    assert (second["kind"], second["ended_at"]) == ("pit_now", None)
    assert load_alerts(season, run_id, kinds=["pit_now"]) == [second]
    assert load_alerts(season, run_id, driver_id="d1") == [first]


def test_advice_has_a_history(season: Engine) -> None:
    run_id, given = started(season), mine()
    save(season, run_id, [given], "test", _Clock())
    about = {"recommendation_id": given.recommendation_id(run_id), "at": T0}
    empty = dict.fromkeys(("asked_at", "valid_until", "act_by"))
    writer = ChangeWriter(season, run_id)
    until = T0 + timedelta(minutes=2)
    writer.add_status(
        {**about, "status": "in_force", "reason": "lap completed"}
        | {"asked_at": T0, "valid_until": until, "act_by": None}
    )
    for status in ("expired", "followed"):
        writer.add_status({**about, "status": status, "reason": "", **empty})
    writer.flush()
    found = load_statuses(season, run_id)
    assert [f["status"] for f in found] == ["in_force", "expired", "followed"]
    assert {f["action"] for f in found} == {given.action}


def test_neither_can_be_rewritten_or_left_incomplete(season: Engine) -> None:
    run_id = started(season)
    writer = ChangeWriter(season, run_id)
    writer.add_alert("a", True, alert())
    writer.flush()
    with pytest.raises(DBAPIError, match="never rewritten"), season.begin() as connection:
        connection.execute(text("UPDATE live.alert SET reason = 'other'"))
    row = {"run_id": run_id, "seq": 2, "change": "raised", "alert_seq": 2}
    for wrong in ({"kind": "gossip"}, {"urgency": "panic"}, {"basis": "rumour"}):
        with pytest.raises(IntegrityError), season.begin() as connection:
            connection.execute(insert(schema.alert), {**row, **alert(), **wrong})
