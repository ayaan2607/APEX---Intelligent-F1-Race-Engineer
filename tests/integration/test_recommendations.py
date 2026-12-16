"""Stored recommendations and their audit (scratch database)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Engine, func, insert, select, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from apex.recommendation.audit import OUTCOME, Finding, save_findings
from apex.recommendation.record import Recommendation
from apex.recommendation.store import latest_run, load_run, save
from apex.storage import schema
from tests.integration.test_pit_windows import _Clock
from tests.integration.test_pit_windows import engine as engine
from tests.integration.test_team_decisions import season as season
from tests.unit.recommendation.test_record import record

pytestmark = pytest.mark.integration


def mine(**changes: Any) -> Recommendation:
    return record(**{"session_id": "2025-01-R", "drivers": ("d2",), **changes})


def test_a_record_comes_back_as_it_was_given(season: Engine) -> None:
    run, given = uuid4(), mine()
    assert save(season, run, [given], "test", _Clock()) == 1
    assert save(season, run, [given], "test", _Clock()) == 0
    assert latest_run(season, "2025-01-R") == run
    assert latest_run(season, "2025-02-R") is None
    (found,) = load_run(season, run)
    plain = given.content()
    for name in ("race_state", "benefit", "risk", "uncertainty", "assumptions", "unknown"):
        assert found[name] == plain[name]
    assert [a["action"] for a in found["alternatives"]] == [a.action for a in given.alternatives]
    assert found["alternatives"][0]["plan"] == plain["alternatives"][0]["plan"]
    assert found["content_sha256"] == given.content_sha256()
    assert load_run(season, run, driver_id="d1") == []
    assert load_run(season, run, laps=[given.lap]) != []


def test_a_withheld_record_stores_nulls(season: Engine) -> None:
    run = uuid4()
    empty = dict.fromkeys(("action", "benefit", "risk", "uncertainty"))
    names = ("alternatives", "competitors", *empty)
    given = mine(
        status="withheld",
        withheld_reason="red flag",
        alternatives=(),
        unknown=dict.fromkeys(names, "no advice: red flag"),
        **empty,
    )
    save(season, run, [given], "test", _Clock())
    with season.connect() as conn:
        nulls = conn.execute(
            select(func.count()).where(schema.recommendation.c.benefit.is_(None))
        ).scalar_one()
    assert nulls == 1
    assert load_run(season, run)[0]["expected_points"] is None


def test_stored_advice_cannot_be_rewritten(season: Engine) -> None:
    save(season, uuid4(), [mine()], "test", _Clock())
    for table, values in (
        (schema.recommendation, {"action": "pit now for soft"}),
        (schema.recommendation_alternative, {"points": 25.0}),
    ):
        with pytest.raises(DBAPIError, match="never rewritten"), season.begin() as conn:
            conn.execute(update(table).values(**values))


def test_audits_are_added_not_replaced(season: Engine) -> None:
    run, given = uuid4(), mine()
    save(season, run, [given], "test", _Clock())
    finding = Finding(given.recommendation_id(run), OUTCOME, "same", {"cars": []})
    save_findings(season, [finding], "test", _Clock())
    save_findings(season, [replace(finding, result="different")], "test", _Clock())
    found = load_run(season, run)[0]["audit"]
    assert sorted(a["result"] for a in found) == ["different", "same"]
    with pytest.raises(IntegrityError):
        save_findings(season, [replace(finding, result="wrong")], "test", _Clock())


def test_the_database_refuses_incomplete_records(season: Engine) -> None:
    run, r = uuid4(), schema.recommendation
    save(season, run, [mine()], "test", _Clock())
    with season.connect() as conn:
        row = dict(conn.execute(select(r)).mappings().one())
    for bad in (
        {"mode": "delayed"},
        {"action": None},
        {"withheld_reason": "x"},
        {"team_id": "y"},
        {"driver_2_id": "d3"},
        {"lap": 0},
    ):
        values = {**row, **bad, "recommendation_id": uuid4()}
        with pytest.raises(IntegrityError), season.begin() as conn:
            conn.execute(insert(r).values(**values))
