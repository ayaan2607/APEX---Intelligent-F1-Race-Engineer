"""A fake Jolpica server for tests, serving synthetic data through httpx.MockTransport.

All people, teams and races are fictional (no provider data is committed), but the
response shapes follow the real API: string numbers, ``MRData`` paging, optional
session keys, and result rows paged across race objects with a small page limit so
that races split across pages.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

PREFIX = "/ergast/f1/"
BASE_URL = f"https://jolpica.test{PREFIX}"


def driver(driver_id: str, given: str, family: str, code: str, number: int) -> dict[str, Any]:
    return {
        "driverId": driver_id,
        "permanentNumber": str(number),
        "code": code,
        "url": "https://example.test/driver",
        "givenName": given,
        "familyName": family,
        "dateOfBirth": "2000-01-01",
        "nationality": "Testish",
    }


def constructor(constructor_id: str, name: str) -> dict[str, Any]:
    return {
        "constructorId": constructor_id,
        "url": "https://example.test/team",
        "name": name,
        "nationality": "Testish",
    }


def circuit(circuit_id: str, name: str) -> dict[str, Any]:
    return {
        "circuitId": circuit_id,
        "url": "https://example.test/circuit",
        "circuitName": name,
        "Location": {
            "lat": "10.5",
            "long": "-20.25",
            "locality": "Testville",
            "country": "Nowhere",
        },
    }


def race(
    season: int, rnd: int, circuit_info: dict[str, Any], day: str, **sessions: Any
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "season": str(season),
        "round": str(rnd),
        "url": "https://example.test/race",
        "raceName": f"Fictional Grand Prix {rnd}",
        "Circuit": circuit_info,
        "date": day,
    }
    time = sessions.pop("time", "13:00:00Z")
    if time is not None:
        data["time"] = time
    data.update(sessions)
    return data


def at(day: str, time: str | None = "12:00:00Z") -> dict[str, str]:
    value = {"date": day}
    if time is not None:
        value["time"] = time
    return value


DRIVERS = [
    driver("ada_testa", "Ada", "Testa", "TES", 7),
    driver("borg", "Bo", "Borg", "BOR", 12),
    driver("cy_example", "Cy", "Example", "EXA", 33),
]
TEAMS = [constructor("alphatauri", "Fictional Bulls"), constructor("testa_racing", "Testa Racing")]
TEAM_OF = {"ada_testa": 0, "borg": 0, "cy_example": 1}


POINTS = {1: "25", 2: "18", 3: "15"}
QUALI_TIMES = {1: ("1:30.100", "1:29.900", "1:29.500"), 2: ("1:30.100", "1:29.900", "1:29.500"),
               3: ("1:30.400", "", "")}  # fmt: skip


def result_rows(
    order: list[str], code: str = "R", season: dict[str, Any] | None = None, rnd: int = 0
) -> list[dict[str, Any]]:
    """Result rows in the real shape: race/sprint fields or qualifying phase times.

    Race laps come from the season's ``laps`` data when present; ``status`` gives
    (positionText, status) overrides, e.g. a retirement.
    """
    by_id = {d["driverId"]: d for d in DRIVERS}
    laps = (season or {}).get("laps", {}).get(rnd, {})
    overrides = (season or {}).get("status", {}).get(rnd, {})
    most = max((len(v) for v in laps.values()), default=3)
    rows = []
    for position, driver_id in enumerate(order, start=1):
        row: dict[str, Any] = {
            "number": by_id[driver_id]["permanentNumber"],
            "position": str(position),
            "Driver": by_id[driver_id],
            "Constructor": TEAMS[TEAM_OF[driver_id]],
        }
        if code == "Q":
            q1, q2, q3 = QUALI_TIMES[position]
            row.update({"Q1": q1, "Q2": q2, "Q3": q3})
        else:
            done = len(laps.get(driver_id, [None] * most))
            behind = most - done
            text, status = overrides.get(
                driver_id,
                (str(position), "Finished" if not behind else f"+{behind} Lap"),
            )
            row.update(
                {
                    "positionText": text,
                    "points": POINTS[position],
                    "grid": str(position),
                    "laps": str(done),
                    "status": status,
                }
            )
            if position == 1:
                row["Time"] = {"millis": "271500", "time": "4:31.500"}
            elif not behind:
                row["Time"] = {"millis": "272734", "time": "+1.234"}
        rows.append(row)
    return rows


def default_dataset() -> dict[int, dict[str, Any]]:
    """Two synthetic seasons.

    2021: round 1 conventional; round 2 a 2021-style sprint weekend listed with
    dates only (no times). 2024: round 1 conventional and finished; round 2 a sprint
    qualifying weekend in the future (no results).
    """
    oval = circuit("test_oval", "Test Oval")
    ring = circuit("fake_ring", "Fake Ring")
    order = ["ada_testa", "borg", "cy_example"]
    return {
        2021: {
            "races": [
                race(
                    2021,
                    1,
                    oval,
                    "2021-03-28",
                    FirstPractice=at("2021-03-26", "11:30:00Z"),
                    SecondPractice=at("2021-03-26", "15:00:00Z"),
                    ThirdPractice=at("2021-03-27", "12:00:00Z"),
                    Qualifying=at("2021-03-27", "15:00:00Z"),
                ),
                race(
                    2021,
                    2,
                    ring,
                    "2021-07-18",
                    time=None,
                    FirstPractice=at("2021-07-16", None),
                    Qualifying=at("2021-07-16", None),
                    SecondPractice=at("2021-07-17", None),
                    Sprint=at("2021-07-17", None),
                ),
            ],
            "drivers": DRIVERS,
            "constructors": TEAMS,
            "results": {"R": {1: order, 2: order}, "Q": {1: order, 2: order}, "S": {2: order}},
            # Race 1 is on the UK daylight-saving change day (01:00 UTC): 13:00 UTC is
            # 14:00 local in Europe/London. Cy retires after one lap.
            "laps": {
                1: {
                    "ada_testa": ["1:30.500", "1:31.000", "1:30.250"],
                    "borg": ["1:30.700", "1:31.200", "1:30.400"],
                    "cy_example": ["1:31.100"],
                },
                2: {
                    "ada_testa": ["1:40.000", "1:39.500", "1:39.000"],
                    "borg": ["1:40.100", "1:39.600", "1:39.100"],
                    "cy_example": ["1:40.200", "1:39.700", "1:39.200"],
                },
            },
            "status": {1: {"cy_example": ("R", "Engine")}},
            "pitstops": {
                1: [
                    ("ada_testa", 1, 1, "14:01:40", "22.500"),
                    ("borg", 2, 1, "14:03:15", "23.100"),
                    ("borg", 3, 2, "14:04:40", "25:01.200"),
                ],
            },
        },
        2024: {
            "races": [
                race(
                    2024,
                    1,
                    oval,
                    "2024-03-02",
                    time="15:00:00Z",
                    FirstPractice=at("2024-02-29", "11:30:00Z"),
                    SecondPractice=at("2024-02-29", "15:00:00Z"),
                    ThirdPractice=at("2024-03-01", "12:30:00Z"),
                    Qualifying=at("2024-03-01", "16:00:00Z"),
                ),
                race(
                    2024,
                    2,
                    ring,
                    "2024-07-07",
                    time="14:00:00Z",
                    FirstPractice=at("2024-07-05", "16:30:00Z"),
                    SprintQualifying=at("2024-07-05", "20:30:00Z"),
                    Sprint=at("2024-07-06", "16:00:00Z"),
                    Qualifying=at("2024-07-06", "20:00:00Z"),
                ),
            ],
            "drivers": DRIVERS,
            "constructors": TEAMS,
            "results": {"R": {1: order}, "Q": {1: order}, "S": {}},
            # Lines up with tests.fakes.openf1 race 9105 (15:00 UTC, GMT in London),
            # except Borg's third lap (+0.1 s) and his pit-lane time (+1 s).
            "laps": {
                1: {
                    "ada_testa": ["1:30.500"] * 3,
                    "borg": ["1:30.500", "1:30.500", "1:30.600"],
                    "cy_example": ["1:30.500"] * 2,
                },
            },
            "pitstops": {
                1: [
                    ("ada_testa", 1, 1, "15:02:50", "22.500"),
                    ("borg", 1, 1, "15:02:50", "23.500"),
                    ("cy_example", 1, 1, "15:02:50", "22.500"),
                ],
            },
        },
    }


RESULT_PATHS = {"results": ("R", "Results"), "qualifying": ("Q", "QualifyingResults"),
                "sprint": ("S", "SprintResults")}  # fmt: skip
_PATH = re.compile(r"^(?:(\d{4})/)?(?:(\d+)/)?([a-z]+)\.json$")


@dataclass
class FakeJolpica:
    """Serves ``dataset`` like Jolpica; records requests; can inject failures."""

    dataset: dict[int, dict[str, Any]] = field(default_factory=default_dataset)
    max_limit: int = 4
    seasons: list[int] = field(default_factory=lambda: [1950, 2021, 2024])
    requests: list[httpx.Request] = field(default_factory=list)
    fail_status: dict[str, int] = field(default_factory=dict)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path.removeprefix(PREFIX)
        if path in self.fail_status:
            return httpx.Response(self.fail_status[path])
        match = _PATH.fullmatch(path)
        if match is None:
            return httpx.Response(404)
        year = int(match.group(1)) if match.group(1) else None
        rnd = int(match.group(2)) if match.group(2) else None
        endpoint = match.group(3)
        limit = min(int(request.url.params.get("limit", "30")), self.max_limit)
        offset = int(request.url.params.get("offset", "0"))
        if year is None and endpoint == "seasons":
            items = [{"season": str(y), "url": "https://example.test"} for y in self.seasons]
            return self._page(path, "SeasonTable", "Seasons", items, limit, offset)
        if year not in self.dataset:
            return httpx.Response(404)
        season = self.dataset[year]
        if endpoint == "races":
            return self._page(path, "RaceTable", "Races", season["races"], limit, offset)
        if endpoint == "drivers":
            return self._page(path, "DriverTable", "Drivers", season["drivers"], limit, offset)
        if endpoint == "constructors":
            items = season["constructors"]
            return self._page(path, "ConstructorTable", "Constructors", items, limit, offset)
        if rnd is not None and endpoint == "laps":
            return self._laps(path, season, rnd, limit, offset)
        if rnd is not None and endpoint == "pitstops":
            return self._pitstops(path, season, rnd, limit, offset)
        if rnd is None and endpoint in RESULT_PATHS:
            return self._results(path, season, endpoint, limit, offset)
        return httpx.Response(404)

    def _race_body(
        self, path: str, season: dict[str, Any], rnd: int, limit: int, offset: int, total: int
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        body = self._mrdata(path, limit, offset, total)
        races = {int(r["round"]): r for r in season["races"]}
        race_obj = {
            k: v for k, v in copy.deepcopy(races[rnd]).items() if k[0].islower() or k == "Circuit"
        }
        body["MRData"]["RaceTable"] = {"Races": [race_obj] if total else []}
        return body, race_obj

    def _laps(
        self, path: str, season: dict[str, Any], rnd: int, limit: int, offset: int
    ) -> httpx.Response:
        laps = season.get("laps", {}).get(rnd, {})
        order = season["results"]["R"].get(rnd, [])
        flat = []
        for number in range(1, max((len(v) for v in laps.values()), default=0) + 1):
            running = [d for d in order if len(laps.get(d, [])) >= number]
            for position, driver_id in enumerate(running, start=1):
                flat.append(
                    (
                        number,
                        {
                            "driverId": driver_id,
                            "position": str(position),
                            "time": laps[driver_id][number - 1],
                        },
                    )
                )
        # Stray timings as Jolpica sometimes has them: no position, on a lap the
        # driver never reached.
        for number, driver_id, time in season.get("stray_laps", {}).get(rnd, []):
            flat.append((number, {"driverId": driver_id, "time": time}))
        flat.sort(key=lambda item: item[0])
        body, race_obj = self._race_body(path, season, rnd, limit, offset, len(flat))
        grouped: dict[int, dict[str, Any]] = {}
        for number, timing in flat[offset : offset + limit]:
            grouped.setdefault(number, {"number": str(number), "Timings": []})
            grouped[number]["Timings"].append(timing)
        race_obj["Laps"] = list(grouped.values())
        return httpx.Response(200, content=json.dumps(body).encode())

    def _pitstops(
        self, path: str, season: dict[str, Any], rnd: int, limit: int, offset: int
    ) -> httpx.Response:
        stops = [
            {"driverId": d, "lap": str(lap), "stop": str(stop), "time": t, "duration": dur}
            for d, lap, stop, t, dur in season.get("pitstops", {}).get(rnd, [])
        ]
        body, race_obj = self._race_body(path, season, rnd, limit, offset, len(stops))
        race_obj["PitStops"] = stops[offset : offset + limit]
        return httpx.Response(200, content=json.dumps(body).encode())

    def _results(
        self, path: str, season: dict[str, Any], endpoint: str, limit: int, offset: int
    ) -> httpx.Response:
        code, key = RESULT_PATHS[endpoint]
        races_by_round = {int(r["round"]): r for r in season["races"]}
        flat: list[tuple[int, dict[str, Any]]] = []
        for rnd, order in sorted(season["results"][code].items()):
            flat += [(rnd, row) for row in result_rows(order, code, season, rnd)]
        window = flat[offset : offset + limit]
        grouped: dict[int, dict[str, Any]] = {}
        for rnd, row in window:
            if rnd not in grouped:
                grouped[rnd] = {**copy.deepcopy(races_by_round[rnd]), key: []}
            grouped[rnd][key].append(row)
        body = self._mrdata(path, limit, offset, len(flat))
        body["MRData"]["RaceTable"] = {"Races": list(grouped.values())}
        return httpx.Response(200, content=json.dumps(body).encode())

    def _page(
        self, path: str, table: str, key: str, items: list[Any], limit: int, offset: int
    ) -> httpx.Response:
        body = self._mrdata(path, limit, offset, len(items))
        body["MRData"][table] = {key: items[offset : offset + limit]}
        return httpx.Response(200, content=json.dumps(body).encode())

    @staticmethod
    def _mrdata(path: str, limit: int, offset: int, total: int) -> dict[str, Any]:
        return {
            "MRData": {
                "xmlns": "",
                "series": "f1",
                "url": f"{BASE_URL}{path}",
                "limit": str(limit),
                "offset": str(offset),
                "total": str(total),
            }
        }
