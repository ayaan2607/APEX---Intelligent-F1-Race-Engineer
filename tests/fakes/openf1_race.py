"""OpenF1 records of a synthetic race: four fictional cars, one stop each."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

KEY = 9105
START = datetime(2024, 3, 2, 15, 3, tzinfo=UTC)
LAP_S = 90.0
LANE_S = 24.0
CARS = {7: "ada_testa", 12: "bo_borg", 33: "cy_example", 40: "dee_rookie"}
STOP_LAP = {7: 4, 12: 5, 33: 6, 40: 5}

Records = dict[str, list[dict[str, Any]]]


def _message(at: datetime, category: str, text: str, **more: Any) -> dict[str, Any]:
    empty = dict.fromkeys(("flag", "scope", "sector", "driver_number", "qualifying_phase"))
    return {
        "session_key": KEY,
        "date": at.isoformat(),
        "category": category,
        "lap_number": 1,
        **empty,
        "message": text,
        **more,
    }


def race_records(laps: int = 10) -> Records:
    """What OpenF1 has about the race after it is over."""
    out: Records = {t: [] for t in ("laps", "pit", "stints", "session_result")}
    end = START
    for place, car in enumerate(CARS):
        at = START
        for lap in range(1, laps + 1):
            time = LAP_S + 0.3 * place + (20.0 if lap == STOP_LAP[car] + 1 else 0.0)
            out["laps"].append(
                {
                    "session_key": KEY,
                    "driver_number": car,
                    "lap_number": lap,
                    "date_start": at.isoformat(),
                    "lap_duration": time,
                    "duration_sector_1": 30.0,
                    "duration_sector_2": 30.0,
                    "duration_sector_3": round(time - 60.0, 3),
                    "is_pit_out_lap": lap == STOP_LAP[car] + 1,
                }
            )
            at += timedelta(seconds=time)
            if lap == STOP_LAP[car]:
                out["pit"].append(
                    {
                        "session_key": KEY,
                        "driver_number": car,
                        "lap_number": lap,
                        "date": (at + timedelta(seconds=15)).isoformat(),
                        "lane_duration": LANE_S,
                        "stop_duration": None,
                    }
                )
        end = max(end, at)
        stop = STOP_LAP[car]
        for number, first, last, tyre in ((1, 1, stop, "MEDIUM"), (2, stop + 1, laps, "HARD")):
            out["stints"].append(
                {
                    "session_key": KEY,
                    "driver_number": car,
                    "stint_number": number,
                    "lap_start": first,
                    "lap_end": last,
                    "compound": tyre,
                    "tyre_age_at_start": 0,
                }
            )
        out["session_result"].append(
            {
                "session_key": KEY,
                "driver_number": car,
                "position": place + 1,
                "number_of_laps": laps,
                "dnf": False,
                "dns": False,
                "dsq": False,
            }
        )
    out["race_control"] = [
        _message(START - timedelta(seconds=1), "SessionStatus", "SESSION STARTED"),
        _message(START, "Flag", "GREEN LIGHT - PIT EXIT OPEN", flag="GREEN", scope="Track"),
        _message(end, "Flag", "CHEQUERED FLAG", flag="CHEQUERED", scope="Track"),
        _message(end + timedelta(seconds=5), "SessionStatus", "SESSION FINISHED"),
    ]
    minutes = int((end - START).total_seconds() // 60) + 1
    out["weather"] = [
        {
            "session_key": KEY,
            "date": (START + timedelta(minutes=m)).isoformat(),
            "air_temperature": 20.5,
            "track_temperature": 31.0,
            "humidity": 50.0,
            "pressure": 1012.0,
            "rainfall": 0,
            "wind_direction": 180,
            "wind_speed": 1.5,
        }
        for m in range(minutes)
    ]
    return out
