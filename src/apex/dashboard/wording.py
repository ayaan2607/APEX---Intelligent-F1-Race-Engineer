"""Turns values of the API into words. Nothing here knows Streamlit or calculates results."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

NOT_KNOWN = "-"
STATUS = {
    "green": "green",
    "yellow": "yellow flag",
    "double_yellow": "double yellow flag",
    "safety_car": "safety car",
    "vsc": "virtual safety car",
    "vsc_ending": "virtual safety car ending",
    "red": "red flag",
    "chequered": "finished",
    "unknown": "not known",
}
URGENCY = {"act": "🔴 Act", "watch": "🟠 Watch", "info": "🔵 Info"}
BASIS = {"fact": "fact", "prediction": "prediction", "data": "data problem"}
ENDED = {
    "running": "running",
    "starting": "loading the race and the models",
    "completed": "finished",
    "stopped": "stopped",
    "interrupted": "interrupted: it broke off without finishing",
    "failed": "failed",
}


class Names:
    """Short and full names of the cars of one race."""

    def __init__(self, entries: Sequence[Mapping[str, Any]] = ()) -> None:
        """Take the names from the entry list."""
        self._entries = {e["driver_id"]: e for e in entries}

    def short(self, driver_id: str) -> str:
        """Three letters if there are any."""
        entry = self._entries.get(driver_id)
        return str((entry and entry["code"]) or driver_id)

    def full(self, driver_id: str) -> str:
        """Given and family name."""
        entry = self._entries.get(driver_id)
        return str(entry["name"]) if entry else driver_id.replace("_", " ").title()

    def team(self, driver_id: str) -> str:
        """The team's name."""
        entry = self._entries.get(driver_id)
        return str(entry["team"]) if entry else NOT_KNOWN

    def text(self, text: str) -> str:
        """A sentence of APEX with names in place of driver identifiers."""
        for driver_id in sorted(self._entries, key=len, reverse=True):
            text = text.replace(driver_id, self.full(driver_id))
        return text


def known(value: Any, pattern: str = "{}") -> str:
    """The value, or a dash when it is not known."""
    return NOT_KNOWN if value is None else pattern.format(value)


def lap_time(ms: int | None) -> str:
    """``1:32.456``."""
    if ms is None:
        return NOT_KNOWN
    minutes, rest = divmod(ms, 60_000)
    return f"{minutes}:{rest / 1000:06.3f}" if minutes else f"{rest / 1000:.3f}"


def gap(ms: int | None, laps_down: int | None = None) -> str:
    """``+12.3`` seconds, or laps."""
    if laps_down:
        return f"+{laps_down} lap{'s' if laps_down > 1 else ''}"
    return known(None if ms is None else ms / 1000, "+{:.1f}")


def clock(iso: str | None) -> str:
    """Time of day in UTC."""
    return NOT_KNOWN if iso is None else f"{datetime.fromisoformat(iso):%H:%M:%S}"


def seconds_until(iso: str | None, now: str | None) -> float | None:
    """Race seconds from ``now`` until a moment."""
    if iso is None or now is None:
        return None
    return (datetime.fromisoformat(iso) - datetime.fromisoformat(now)).total_seconds()


def age(seconds: float) -> str:
    """Roughly how long ago."""
    for size, name in ((86_400 * 365, "year"), (86_400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = int(seconds // size)
            return f"{count} {name}{'s' if count > 1 else ''}"
    return f"{seconds:.0f} seconds"


def plan(stops: Sequence[Sequence[Any]]) -> str:
    """``lap 25 hard, lap 41 soft``."""
    return ", ".join(f"lap {lap} {tyre}" for lap, tyre in stops) or "no further stop"


def option(found: Mapping[str, Any], names: Names) -> str:
    """The plan of one alternative; for a team, of each car."""
    cars = found["detail"].get("cars")
    if cars:
        return " | ".join(f"{names.short(c['driver_id'])} {plan(c['plan'])}" for c in cars)
    return plan(found["plan"][0])


_NUMBERS = {
    "clear": "Clearly more than noise",
    "points": "Points gained",
    "places": "Places gained",
    "against": "Compared with",
    "objective": "Gain in the score optimised",
    "standard_error": "Simulation noise (one standard error)",
    "per_car": "Points gained",
    "stop_loss_s": "Time lost by stopping",
    "p_lose_places": "Chance to finish further back than now",
    "bad_case_position": "Finish in a bad case (1 in 10)",
    "worst_fifth_points": "Points in the worst fifth of futures",
    "position_after_stop": "Average position after the stop",
    "given_up_for_the_team": "Points given up for the team",
    "ties": "Other plans just as good",
    "finish_80": "80 % of finishes",
    "simulations": "Futures simulated",
    "p_gain_places": "Chance to finish further up than now",
    "assumptions_tested": "Assumptions varied",
    "assumptions_changing_the_choice": "Assumptions that would change the advice",
    "assumptions_removing_the_gain": "Assumptions that would remove the gain",
    "pairs_compared": "Pairs of plans compared",
    "gain_standard_error": "Simulation noise (one standard error)",
}
_PER_CAR_ONLY = ("separate_plan_risk", "separate_plans")


def numbers(value: Mapping[str, Any], names: Names, whose: str = "") -> list[tuple[str, str]]:
    """Titles and values of a part of a recommendation, per car where it is so."""
    rows = []
    for key, found in value.items():
        title = _NUMBERS.get(key, key.replace("_", " ")) + whose
        if isinstance(found, Mapping):
            for driver_id, of_car in found.items():
                who = f", {names.short(driver_id)}"
                part = of_car if key in _PER_CAR_ONLY else {key: of_car}
                rows += numbers(part, names, who)
        elif isinstance(found, bool):
            rows.append((title, "yes" if found else "no"))
        elif key == "finish_80":
            rows.append((title, f"P{found[0]:.0f} to P{found[1]:.0f}"))
        elif key.endswith("_s") and found is not None:
            rows.append((title, f"{found:.1f} s"))
        elif key.startswith("p_") and found is not None:
            rows.append((title, f"{found:.0%}"))
        elif key in ("bad_case_position", "position_after_stop") and found is not None:
            rows.append((title, f"P{found:.1f}"))
        elif isinstance(found, float):
            rows.append((title, f"{found:.2f}"))
        else:
            rows.append((title, names.text(known(found))))
    return rows


def notes_on_car(car: Mapping[str, Any]) -> str:
    """Retired, in the pits, penalties."""
    out = []
    if car["retired"]:
        out.append("out")
    if car["in_pit_lane"]:
        out.append("in the pit lane")
    for penalty in car["penalties"]:
        what = f"{penalty['seconds']} s" if penalty["seconds"] else penalty["type"]
        out.append(
            f"penalty {str(what).replace('_', ' ')}{' served' if penalty['served'] else ''}"
        )
    return ", ".join(out)


def order_rows(
    cars: Sequence[Mapping[str, Any]], ours: Sequence[str], names: Names
) -> list[dict[str, Any]]:
    """The running order as table rows."""
    return [
        {
            "": "▶" if c["driver_id"] in ours else "",
            "Pos": known(None if c["retired"] else c["position"]),
            "Driver": names.short(c["driver_id"]),
            "Team": names.team(c["driver_id"]),
            "Gap": NOT_KNOWN if c["retired"] else gap(c["gap_to_leader_ms"], c["laps_down"]),
            "Ahead": NOT_KNOWN if c["retired"] else gap(c["interval_ahead_ms"]),
            "Tyre": known(c["compound"]),
            "Age": known(c["tyre_age_laps"]),
            "Stops": str(c["stops"]),
            "Last lap": lap_time(c["last_lap_ms"]),
            "Notes": notes_on_car(c),
        }
        for c in cars
    ]


_ASSUMPTIONS = {
    "rivals": "Rivals",
    "race_distance_laps": "Race distance (laps)",
    "race_distance_source": "Race distance taken from",
    "calibration_seasons": "Seasons used for calibration",
    "models_may_include_event": "The models may have been trained on this race",
    "penalties": "Penalties",
    "red_flags_modelled": "Red flags simulated",
    "dry_only": "Dry races only",
    "fuel_and_engine_modes": "Fuel and engine modes",
    "pit_records": "Pit stops",
    "double_stop_s": "Least time between two stops of the team (s)",
    "driver_limit": "Most points one driver may give up for the team",
    "position_swaps_modelled": "Swapping positions simulated",
    "notes": "Notes",
}


def assumptions(found: Mapping[str, Any]) -> list[dict[str, str]]:
    """What the advice takes for granted, as table rows."""
    rows = []
    for key, title in _ASSUMPTIONS.items():
        value = found.get(key)
        if value is None or value == []:
            continue
        if isinstance(value, bool):
            value = "yes" if value else "no"
        elif isinstance(value, list):
            value = ", ".join(str(v) for v in value)
        rows.append({"Assumption": title, "Value": str(value)})
    return rows


__all__ = [
    "BASIS",
    "ENDED",
    "NOT_KNOWN",
    "STATUS",
    "URGENCY",
    "Names",
    "age",
    "assumptions",
    "clock",
    "gap",
    "known",
    "lap_time",
    "notes_on_car",
    "numbers",
    "option",
    "order_rows",
    "plan",
    "seconds_until",
]
