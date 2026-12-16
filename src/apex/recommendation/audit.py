"""Checks stored advice afterwards, without touching it (decision R6).

``inputs``
    The race is rebuilt from the events stored today up to the moment of the advice.
    ``changed``: the events, or the race state built from them, differ from those behind
    the advice, so data or the race-state engine changed since. ``incomplete``: they are the
    same, but something that had already happened was reported only later (a retirement, usually).
    ``unchanged``: neither.
``outcome``
    What the car really did next. ``same``: it stopped, or stayed out, as advised for the
    next lap, and took the advised tyre. ``different`` is not a mistake by either side: the
    race that would have followed the advice was never run.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path
from typing import Any

import polars as pl
from sqlalchemy import Engine, insert, select

from apex.core.clock import Clock
from apex.domain.events import EventEnvelope
from apex.features.feed import RaceFeed
from apex.features.laps import SessionContext, availability_order, pit_source_of
from apex.features.store import scan_lap_features
from apex.recommendation.record import ISSUED
from apex.storage.repositories.event_log import events_sha256
from apex.storage.schema import recommendation_audit, session_result

INPUTS, OUTCOME = "inputs", "outcome"


@dataclass(frozen=True)
class Finding:
    """The result of one check of one record."""

    recommendation_id: uuid.UUID
    check: str
    result: str
    detail: dict[str, Any]


def check_inputs(
    records: Sequence[dict[str, Any]],
    events: Sequence[EventEnvelope],
    context: SessionContext,
    entry_list: Iterable[str],
) -> list[Finding]:
    """Compare the race state behind each record with the one the stored events give now."""
    feed = RaceFeed(context, entry_list, pit_source_of(events))
    steps = [
        (moment, list(batch))
        for moment, batch in groupby(availability_order(events), key=lambda e: e.available_at_utc)
    ]
    late = [e for e in events if e.available_at_utc > e.event_time_utc]
    out, k = [], 0
    for record in sorted(records, key=lambda r: r["moment_utc"]):
        moment = record["moment_utc"]
        while k < len(steps) and steps[k][0] <= moment:
            feed.apply(steps[k][1], steps[k][0])
            k += 1
        state = feed.engine.state_hash()
        inputs = events_sha256(feed.engine.history)
        missing = [
            {
                "event": e.event_type.value,
                "driver_id": e.driver_id,
                "happened_utc": e.event_time_utc.isoformat(),
                "known_utc": e.available_at_utc.isoformat(),
            }
            for e in late
            if e.event_time_utc <= moment < e.available_at_utc
        ]
        result = "incomplete" if missing else "unchanged"
        if (state, inputs) != (record["state_hash"], record["inputs_sha256"]):
            result = "changed"
        out.append(
            Finding(
                record["recommendation_id"],
                INPUTS,
                result,
                {
                    "same_events": inputs == record["inputs_sha256"],
                    "same_state": state == record["state_hash"],
                    "reported_later": missing,
                },
            )
        )
    return out


def _next_stop(rows: pl.DataFrame, driver_id: str, lap: int) -> dict[str, Any] | None:
    """The car's next real stop after ``lap``; ``None`` when it drove no further lap."""
    mine = rows.filter((pl.col("driver_id") == driver_id) & (pl.col("lap") > lap)).sort("lap")
    following = mine.filter(pl.col("lap") == lap + 1)
    if following.is_empty() or following["label_is_pit_in_lap"][0] is None:
        return None
    stops = mine.filter(pl.col("label_is_pit_in_lap").fill_null(False))["lap"].to_list()
    if not stops:
        return {"lap": None, "compound": None}
    # The new tyre is seen at the end of the lap after the in-lap.
    fitted = mine.filter(pl.col("lap") == stops[0] + 2)["compound"].to_list()
    return {"lap": int(stops[0]), "compound": fitted[0] if fitted else None}


def check_outcome(
    records: Sequence[dict[str, Any]],
    rows: pl.DataFrame,
    results: dict[str, dict[str, Any]],
) -> list[Finding]:
    """Compare each issued record with what the car or cars really did.

    Args:
        records: Stored records with their alternatives.
        rows: The race's lap rows.
        results: Final position and points per driver.
    """
    out = []
    for record in records:
        lap = int(record["lap"])
        cars: list[dict[str, Any]] = []
        verdicts: list[bool | None] = []
        if record["status"] == ISSUED:
            plans = record["alternatives"][0]["plan"]
            for driver, plan in zip(_drivers_of_plan(record), plans, strict=True):
                advised = {"lap": plan[0][0], "compound": plan[0][1]} if plan else {"lap": None}
                actual = _next_stop(rows, driver, lap)
                cars.append(
                    {
                        "driver_id": driver,
                        "advised_next_stop": advised,
                        "actual_next_stop": actual,
                        "actual_result": results.get(driver),
                    }
                )
                if actual is None:
                    verdicts.append(None)
                    continue
                now = (advised["lap"] == lap + 1, actual["lap"] == lap + 1)
                tyres = {advised.get("compound"), actual["compound"]} - {None}
                verdicts.append(now[0] == now[1] and (not now[0] or len(tyres) == 1))
        if not verdicts or None in verdicts:
            result = "not_comparable"
        else:
            result = "same" if all(verdicts) else "different"
        out.append(Finding(record["recommendation_id"], OUTCOME, result, {"cars": cars}))
    return out


def _drivers_of_plan(record: dict[str, Any]) -> list[str]:
    """Drivers in the order of the plans of an alternative."""
    cars = record["alternatives"][0]["detail"].get("cars")
    return [c["driver_id"] for c in cars] if cars else [record["driver_1_id"]]


def audit_run(
    engine: Engine,
    data_dir: Path,
    records: Sequence[dict[str, Any]],
    events: Sequence[EventEnvelope],
    context: SessionContext,
    entry_list: Iterable[str],
) -> list[Finding]:
    """Both checks of every record."""
    rows = (
        scan_lap_features(data_dir / "processed", (context.season,))
        .filter(pl.col("session_id") == context.session_id)
        .collect()
    )
    r = session_result
    with engine.connect() as connection:
        results = {
            str(x.driver_id): {
                "position": x.position,
                "points": None if x.points is None else float(x.points),
            }
            for x in connection.execute(
                select(r.c.driver_id, r.c.position, r.c.points).where(
                    r.c.session_id == context.session_id
                )
            )
        }
    return [
        *check_inputs(records, events, context, entry_list),
        *check_outcome(records, rows, results),
    ]


def save_findings(
    engine: Engine, findings: Sequence[Finding], code_version: str, clock: Clock
) -> int:
    """Append the findings; earlier audits stay."""
    now = clock.now()
    rows = [
        {
            "recommendation_audit_id": uuid.uuid4(),
            "recommendation_id": f.recommendation_id,
            "check": f.check,
            "result": f.result,
            "detail": f.detail,
            "code_version": code_version,
            "created_at": now,
        }
        for f in findings
    ]
    if rows:
        with engine.begin() as connection:
            connection.execute(insert(recommendation_audit), rows)
    return len(rows)


def summarise(findings: Iterable[Finding]) -> dict[str, dict[str, int]]:
    """Counts per check and result."""
    out: dict[str, Counter[str]] = {}
    for f in findings:
        out.setdefault(f.check, Counter())[f.result] += 1
    return {check: dict(sorted(counts.items())) for check, counts in sorted(out.items())}


__all__ = [
    "INPUTS",
    "OUTCOME",
    "Finding",
    "audit_run",
    "check_inputs",
    "check_outcome",
    "save_findings",
    "summarise",
]
