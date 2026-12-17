"""The dashboard shows nothing that has no label."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from apex.dashboard.client import ApiClient, ApiDownError, ApiError, UnlabelledError
from apex.domain.labels import DataLabel, LabelKind

LABEL = {"kind": "REPLAY", "text": "a past race"}


def client(answer: Callable[[httpx.Request], httpx.Response]) -> ApiClient:
    return ApiClient(httpx.Client(base_url="http://api", transport=httpx.MockTransport(answer)))


def test_data_comes_after_its_label() -> None:
    found = client(lambda _: httpx.Response(200, json={"label": LABEL, "data": 7})).get("/x")
    drawn: list[DataLabel] = []
    assert found.shown(drawn.append) == 7
    assert [d.kind for d in drawn] == [LabelKind.REPLAY]


@pytest.mark.parametrize(
    "body",
    [{"data": 7}, {"label": None, "data": 7}, {"label": {"kind": "SURE"}, "data": 7}, [7], 7],
)
def test_an_answer_without_a_label_is_refused(body: Any) -> None:
    with pytest.raises(UnlabelledError):
        client(lambda _: httpx.Response(200, json=body)).get("/x")


def test_a_refusal_gives_its_reason() -> None:
    with pytest.raises(ApiError, match="another run"):
        client(lambda _: httpx.Response(409, json={"detail": "another run"})).post("/x", {})
    listed = {"detail": [{"msg": "too low"}, {"msg": "too late"}]}
    with pytest.raises(ApiError, match="too low; too late"):
        client(lambda _: httpx.Response(422, json=listed)).post("/x", {})
    with pytest.raises(ApiError, match="status 500"):
        client(lambda _: httpx.Response(500, text="oops")).get("/x")


def test_an_api_that_is_not_there_is_named() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no", request=request)

    with pytest.raises(ApiDownError, match="is it running"):
        client(refuse).get("/x")
