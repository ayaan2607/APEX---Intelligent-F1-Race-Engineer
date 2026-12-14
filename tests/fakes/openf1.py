"""A fake OpenF1 server serving synthetic timing data through httpx.MockTransport.

The sessions line up with the 2024 season of :mod:`tests.fakes.jolpica`: round 1
(conventional, with Jolpica results) and round 2 (sprint qualifying, no Jolpica
results). Drivers are fictional; car numbers match the fake Jolpica entries, plus a
practice-only rookie (car 40) who is not in the reference data. Like the real API,
an empty answer is HTTP 404 ``{"detail": "No results found."}``.

Telemetry (``car_data``, ``location``) is generated at 1 Hz for every car while it
is on a lap and served for literal ``date>=``/``date<`` queries like the real API.
Tests can edit :meth:`FakeOpenF1.telemetry_rows` or set ``truncate`` to make the
server cut responses short.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote

import httpx

PREFIX = "/v1/"
BASE_URL = f"https://openf1.test{PREFIX}"

DRIVERS = {
    7: ("TES", "Ada", "Testa", "Fictional Bulls Racing"),
    12: ("BOR", "Bo", "Borg", "Fictional Bulls Racing"),
    33: ("EXA", "Cy", "Example", "Testa Racing Team"),
}
ROOKIE = {40: ("ROO", "Dee", "Rookie", "Fictional Bulls Racing")}

# (session_key, name, start, minutes, event)
SESSIONS = [
    (9000, "Day 1", datetime(2024, 2, 21, 7, tzinfo=UTC), 540),
    (9101, "Practice 1", datetime(2024, 2, 29, 11, 30, tzinfo=UTC), 60),
    (9102, "Practice 2", datetime(2024, 2, 29, 15, 0, tzinfo=UTC), 60),
    (9103, "Practice 3", datetime(2024, 3, 1, 12, 30, tzinfo=UTC), 60),
    (9104, "Qualifying", datetime(2024, 3, 1, 16, 0, tzinfo=UTC), 60),
    (9105, "Race", datetime(2024, 3, 2, 15, 0, tzinfo=UTC), 120),
    (9201, "Practice 1", datetime(2024, 7, 5, 16, 30, tzinfo=UTC), 60),
    (9202, "Sprint Qualifying", datetime(2024, 7, 5, 20, 30, tzinfo=UTC), 45),
    (9203, "Sprint", datetime(2024, 7, 6, 16, 0, tzinfo=UTC), 60),
    (9204, "Qualifying", datetime(2024, 7, 6, 20, 0, tzinfo=UTC), 60),
    (9205, "Race", datetime(2024, 7, 7, 14, 0, tzinfo=UTC), 120),
]
RACE_LIKE = {"Race", "Sprint"}
QUALI_LIKE = {"Qualifying", "Sprint Qualifying"}


def iso(moment: datetime) -> str:
    return moment.isoformat()


def build_session(key: int, name: str, start: datetime, minutes: int) -> dict[str, Any]:
    """All endpoint data for one synthetic session."""
    end = start + timedelta(minutes=minutes)
    cars = dict(DRIVERS)
    if key == 9101:
        cars.update(ROOKIE)
    data: dict[str, Any] = {
        "session": {
            "session_key": key,
            "meeting_key": key // 100,
            "session_name": name,
            "session_type": "Race" if name in RACE_LIKE else "Practice",
            "date_start": iso(start),
            "date_end": iso(end),
            "year": 2024,
            "is_cancelled": False,
            "country_name": "Nowhere",
        },
        "drivers": [
            {
                "session_key": key,
                "driver_number": car,
                "name_acronym": code,
                "first_name": first,
                "last_name": last,
                "full_name": f"{first} {last.upper()}",
                "team_name": team,
            }
            for car, (code, first, last, team) in cars.items()
        ],
        "laps": [],
        "stints": [],
        "pit": [],
        "weather": [
            {
                "session_key": key,
                "date": iso(start + timedelta(minutes=m)),
                "air_temperature": 20.5,
                "track_temperature": 31.0,
                "humidity": 50.0,
                "pressure": 1012.0,
                "rainfall": 0,
                "wind_direction": 180,
                "wind_speed": 1.5,
            }
            for m in (1, 2)
        ],
        "race_control": [
            {
                "session_key": key,
                "date": iso(start),
                "category": "Flag",
                "flag": "GREEN",
                "scope": "Track",
                "sector": None,
                "driver_number": None,
                "lap_number": 1,
                "qualifying_phase": None,
                "message": "GREEN LIGHT - PIT EXIT OPEN",
            },
            {
                "session_key": key,
                "date": iso(start + timedelta(minutes=5)),
                "category": "Other",
                "flag": None,
                "scope": None,
                "sector": None,
                "driver_number": 7,
                "lap_number": 2,
                "qualifying_phase": None,
                "message": "CAR 7 (TES) TIME DELETED",
            },
        ],
        "session_result": [],
        "starting_grid": [],
    }
    laps = 3 if name in RACE_LIKE else 2
    for car in cars:
        car_laps = laps - 1 if (car == 33 and name in RACE_LIKE) else laps
        for lap in range(1, car_laps + 1):
            data["laps"].append(
                {
                    "session_key": key,
                    "driver_number": car,
                    "lap_number": lap,
                    "date_start": iso(start + timedelta(seconds=90 * lap)),
                    "lap_duration": 90.5,
                    "duration_sector_1": 30.1,
                    "duration_sector_2": 30.2,
                    "duration_sector_3": 30.2,
                    "i1_speed": 280,
                    "i2_speed": 250,
                    "st_speed": 310,
                    "is_pit_out_lap": name in RACE_LIKE and lap == 2,
                    "segments_sector_1": [2048, 2049],
                }
            )
        if name in RACE_LIKE:
            data["stints"] += [
                {
                    "session_key": key,
                    "driver_number": car,
                    "stint_number": 1,
                    "lap_start": 1,
                    "lap_end": 1,
                    "compound": "SOFT",
                    "tyre_age_at_start": 3,
                },
                {
                    "session_key": key,
                    "driver_number": car,
                    "stint_number": 2,
                    "lap_start": 2,
                    "lap_end": car_laps,
                    "compound": "HARD",
                    "tyre_age_at_start": 0,
                },
            ]
            data["pit"].append(
                {
                    "session_key": key,
                    "driver_number": car,
                    "lap_number": 1,
                    "date": iso(start + timedelta(seconds=170)),
                    "lane_duration": 22.5,
                    "stop_duration": None,
                    "pit_duration": 22.5,
                }
            )
        else:
            data["stints"].append(
                {
                    "session_key": key,
                    "driver_number": car,
                    "stint_number": 1,
                    "lap_start": 1,
                    "lap_end": laps,
                    "compound": "MEDIUM",
                    "tyre_age_at_start": 0,
                }
            )
    order = [7, 12, 33] + ([40] if 40 in cars else [])
    for position, car in enumerate(order, start=1):
        row: dict[str, Any] = {"session_key": key, "driver_number": car, "position": position,
                               "dnf": False, "dns": False, "dsq": False}  # fmt: skip
        if name in RACE_LIKE:
            row["number_of_laps"] = laps - 1 if car == 33 else laps
            row["duration"] = 271.5 + position
            row["gap_to_leader"] = {1: 0, 2: 1.234, 3: "+1 LAP"}[position]
            row["points"] = {1: 25.0, 2: 18.0, 3: 15.0}[position]
        elif name in QUALI_LIKE:
            row["number_of_laps"] = laps
            row["duration"] = [90.1, 89.9, 89.5] if position < 3 else [90.4, None, None]
            row["gap_to_leader"] = [0.0, 0.0, 0.0] if position == 1 else [0.3, 0.2, None]
        else:
            row["number_of_laps"] = laps
            row["duration"] = 90.0 + position
            row["gap_to_leader"] = 0 if position == 1 else float(position)
        data["session_result"].append(row)
        if name in QUALI_LIKE:
            data["starting_grid"].append(
                {
                    "session_key": key,
                    "driver_number": car,
                    "position": position,
                    "lap_duration": 89.5 + position,
                }
            )
    return data


def default_sessions() -> dict[int, dict[str, Any]]:
    return {key: build_session(key, name, start, mins) for key, name, start, mins in SESSIONS}


NO_RESULTS = json.dumps({"detail": "No results found."}).encode()


class SimulatedCrashError(RuntimeError):
    """Stands in for an interrupted run (killed process, lost machine)."""


@dataclass
class FakeOpenF1:
    """Serves synthetic sessions like OpenF1; records requests."""

    sessions: dict[int, dict[str, Any]] = field(default_factory=default_sessions)
    requests: list[httpx.Request] = field(default_factory=list)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    telemetry: dict[tuple[int, str], list[dict[str, Any]]] = field(default_factory=dict)
    truncate: set[tuple[str, str]] = field(default_factory=set)
    """``(endpoint, date_from)`` windows answered with a cut-off body (HTTP 200)."""
    truncate_once: set[tuple[str, str]] = field(default_factory=set)
    """Like ``truncate``, but only for the first request of each window."""

    crash_on_request: int | None = None
    """Raise (like a killed process) on this telemetry request number (1-based)."""
    telemetry_requests: int = 0

    def telemetry_rows(self, key: int, endpoint: str) -> list[dict[str, Any]]:
        """The (mutable) telemetry of one session and stream, generated on first use."""
        if (key, endpoint) not in self.telemetry:
            self.telemetry[(key, endpoint)] = _generate(self.sessions[key], endpoint)
        return self.telemetry[(key, endpoint)]

    def _telemetry(self, endpoint: str, request: httpx.Request) -> httpx.Response:
        self.telemetry_requests += 1
        if self.telemetry_requests == self.crash_on_request:
            raise SimulatedCrashError(f"crash on telemetry request {self.telemetry_requests}")
        query = unquote(request.url.query.decode())
        match = re.fullmatch(r"session_key=(\d+)&date>=([^&]+)&date<([^&]+)", query)
        if match is None:
            return httpx.Response(500, content=b"Internal Server Error")
        key, start, end = int(match[1]), _utc(match[2]), _utc(match[3])
        if key not in self.sessions:
            return httpx.Response(404, content=NO_RESULTS)
        items = [
            row
            for row in self.telemetry_rows(key, endpoint)
            if start <= datetime.fromisoformat(row["date"]) < end
        ]
        if not items:
            return httpx.Response(404, content=NO_RESULTS)
        body = json.dumps(items).encode()
        window = (endpoint, match[2])
        if window in self.truncate or window in self.truncate_once:
            self.truncate_once.discard(window)
            return httpx.Response(200, content=body[: len(body) // 2])
        return httpx.Response(200, content=body)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        endpoint = request.url.path.removeprefix(PREFIX)
        params = request.url.params
        if endpoint in ("car_data", "location"):
            return self._telemetry(endpoint, request)
        if endpoint == "sessions":
            year = int(params["year"])
            items = [s["session"] for s in self.sessions.values() if s["session"]["year"] == year]
        else:
            session = self.sessions.get(int(params.get("session_key", "0")))
            items = [] if session is None else session.get(endpoint, [])
        if not items:
            return httpx.Response(404, content=NO_RESULTS)
        return httpx.Response(200, content=json.dumps(items).encode())


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def _generate(session: dict[str, Any], endpoint: str) -> list[dict[str, Any]]:
    """1 Hz samples for each car from its first lap start to its last lap end."""
    key = session["session"]["session_key"]
    rows: list[dict[str, Any]] = []
    by_car: dict[int, list[dict[str, Any]]] = {}
    for lap in session["laps"]:
        by_car.setdefault(lap["driver_number"], []).append(lap)
    for car, laps in sorted(by_car.items()):
        first = datetime.fromisoformat(laps[0]["date_start"])
        last = datetime.fromisoformat(laps[-1]["date_start"]) + timedelta(
            seconds=laps[-1]["lap_duration"]
        )
        moment, tick = first, 0
        while moment < last:
            row: dict[str, Any] = {
                "date": moment.isoformat(),
                "session_key": key,
                "meeting_key": key // 100,
                "driver_number": car,
            }
            if endpoint == "car_data":
                row.update(
                    speed=200 + tick % 50,
                    rpm=10000 + 10 * (tick % 20),
                    n_gear=6 + tick % 2,
                    throttle=100 if tick % 3 else 40,
                    brake=100 if tick % 3 == 0 else 0,
                    drs=12 if tick % 10 == 0 else 0,
                )
            else:
                row.update(x=tick, y=-tick, z=100)
            rows.append(row)
            moment += timedelta(seconds=1)
            tick += 1
    return rows
