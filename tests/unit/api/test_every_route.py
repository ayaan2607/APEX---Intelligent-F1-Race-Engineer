"""No route can answer without a label, and live sessions cannot be started."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from apex.api.app import create_app, measured_results
from apex.api.envelope import Labelled
from apex.core.settings import Settings

ROOT = Path(__file__).parents[3]
NOWHERE = create_engine("postgresql+psycopg://nobody@127.0.0.1:1/nothing")
APP = create_app(Settings(), NOWHERE)
ROUTES = [r for r in APP.routes if isinstance(r, APIRoute)]
HERE = {"host": "127.0.0.1"}


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: f"{min(r.methods)} {r.path}")
def test_every_answer_is_labelled(route: APIRoute) -> None:
    model = route.response_model
    assert isinstance(model, type)
    assert issubclass(model, Labelled)
    assert model.model_fields["label"].is_required()


def test_live_sessions_cannot_be_started() -> None:
    http = TestClient(APP, headers=HERE)
    answer = http.post("/runs", json={"kind": "live", "event_id": "2024-05"})
    assert answer.status_code == 422


def test_other_web_pages_cannot_use_the_api() -> None:
    http = TestClient(APP, headers=HERE)
    assert http.get("/results", headers={"host": "evil.example"}).status_code == 400
    # What a page elsewhere can send without asking first is not understood as a command.
    body = '{"kind": "replay", "event_id": "2024-05"}'
    for kind in ("text/plain", "application/x-www-form-urlencoded"):
        answer = http.post("/runs", content=body, headers={"content-type": kind})
        assert answer.status_code == 422
    asked = {"origin": "http://evil.example", "access-control-request-method": "POST"}
    assert "access-control-allow-origin" not in http.options("/runs", headers=asked).headers


def test_results_are_those_of_the_documents() -> None:
    found = measured_results()
    assert any(r.met is False for r in found)
    for row in found:
        document = (ROOT / row.source).read_text(encoding="utf-8")
        assert row.quote in document, row.what
        numbers = re.findall(r"\d+(?:\.\d+)?", row.result)
        assert all(n in document for n in numbers), row.what
        assert (row.met is False) == ("missed" in row.quote.lower().split("| **met** |")[-1])
