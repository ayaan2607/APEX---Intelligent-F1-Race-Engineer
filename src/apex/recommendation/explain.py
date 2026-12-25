"""Turns decisions into explained parts of a recommendation (decision R3).

Reasons and change conditions are read off the numbers the optimiser produced. Nothing here
decides anything, and a statement is only made when its number supports it.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import asdict
from typing import Any

from apex.intelligence.competitors import CompetitorProfile
from apex.recommendation.record import Alternative
from apex.simulation.snapshot import RaceSnapshot
from apex.strategy.optimiser import Decision, PlanOption, action_of
from apex.strategy.team import PairOption, TeamDecision

NEUTRAL = ("safety_car", "vsc", "vsc_ending")
NEAR_S = 5.0
NEAREST = 4
RECALCULATED_ON = (
    "a safety car, VSC or return to green",
    "a stop by a car within two places",
    "a penalty for this car or a car within two places",
)


def _next(plan: Sequence[tuple[int, str]], lap: int) -> tuple[int, str] | None:
    """The stop on the next lap, if the plan has one."""
    return plan[0] if plan and plan[0][0] == lap + 1 else None


def _stops(plan: Sequence[tuple[int, str]]) -> str:
    return ", ".join(f"lap {lap} {tyre}" for lap, tyre in plan) or "no further stop"


def rival_action(decision: Decision) -> PlanOption | None:
    """The best option whose next lap differs from the recommended one."""
    mine = _next(decision.chosen.plan, decision.lap)
    return next((o for o in decision.options if _next(o.plan, decision.lap) != mine), None)


def car_state(snapshot: RaceSnapshot, driver_id: str) -> dict[str, Any]:
    """One car's part of the race state."""
    car = snapshot.car(driver_id)

    def gap(place: int) -> dict[str, Any] | None:
        other = next((c for c in snapshot.cars if c.position == place), None)
        if other is None:
            return None
        return {
            "driver_id": other.driver_id,
            "gap_s": round(abs(other.race_time_s - car.race_time_s), 3),
            "estimated": other.estimated_time or car.estimated_time,
        }

    return {
        "position": car.position,
        "compound": car.compound,
        "tyre_age": car.tyre_age,
        "stops": car.stops,
        "two_compound_rule_met": car.compound_rule_met,
        "laps_down": car.laps_down,
        "in_pit_lane": car.in_pit,
        "ahead": gap(car.position - 1),
        "behind": gap(car.position + 1),
    }


def race_state(snapshot: RaceSnapshot, drivers: Sequence[str]) -> dict[str, Any]:
    """The race as it stood, for the record."""
    return {
        "lap": snapshot.lap,
        "total_laps": snapshot.total_laps,
        "track_status": snapshot.track_status,
        "track_temp_c": round(snapshot.track_temp_c, 1),
        "cars": {d: car_state(snapshot, d) for d in drivers},
        "order": [c.driver_id for c in snapshot.cars],
        "estimated_cars": sorted(c.driver_id for c in snapshot.cars if c.estimated_time),
    }


def car_alternatives(decision: Decision) -> tuple[Alternative, ...]:
    """Every finalist of a single-car decision."""
    return tuple(
        Alternative(
            rank=i,
            action=action_of(o.plan, decision.lap),
            plan=(o.plan,),
            points=o.points,
            position=o.position,
            difference=o.gap_to_best,
            standard_error=o.gap_se,
            detail={
                "tie": o.tie,
                "p10": o.p10,
                "p90": o.p90,
                "p_gain": o.p_gain,
                "p_lose": o.p_lose,
                "worst_points": o.worst_points,
                "position_after_stop": o.position_after_stop,
                "tyre_s": o.tyre_s,
                "pit_s": o.pit_s,
            },
        )
        for i, o in enumerate(decision.options, start=1)
    )


def car_benefit(decision: Decision) -> dict[str, Any] | None:
    """Gain over the best option that does something else on the next lap."""
    other = rival_action(decision)
    if other is None:
        return None
    return {
        "against": action_of(other.plan, decision.lap),
        "points": decision.chosen.points - other.points,
        "places": other.position - decision.chosen.position,
        "objective": -other.gap_to_best,
        "standard_error": other.gap_se,
        "clear": not other.tie,
    }


def car_risk(decision: Decision) -> dict[str, Any]:
    """What can go wrong with the recommended plan."""
    o = decision.chosen
    return {
        "p_lose_places": o.p_lose,
        "bad_case_position": o.p90,
        "worst_fifth_points": o.worst_points,
        "position_after_stop": o.position_after_stop,
        "stop_loss_s": o.pit_s,
    }


def car_uncertainty(decision: Decision) -> dict[str, Any]:
    """How sure the numbers are."""
    o = decision.chosen
    return {
        "finish_80": [o.p10, o.p90],
        "p_gain_places": o.p_gain,
        "ties": len(decision.ties),
        "assumptions_tested": len(decision.sensitivity),
        "assumptions_changing_the_choice": sum(c.flips for c in decision.sensitivity),
        "simulations": o.iterations,
    }


def car_reasons(
    decision: Decision, snapshot: RaceSnapshot, profiles: Sequence[CompetitorProfile]
) -> tuple[str, ...]:
    """Why this action, from the numbers behind it."""
    chosen, car = decision.chosen, snapshot.car(decision.driver_id)
    now = _next(chosen.plan, decision.lap)
    expected = f"{chosen.points:.1f} points and P{chosen.position:.1f} expected"
    if decision.kept:
        best = max(decision.options, key=lambda o: o.gap_to_best)
        out = [
            f"keeps to the call made before: {_stops(chosen.plan)}, {expected}",
            f"the best of {decision.candidates} plans now, {_stops(best.plan)}, gains only"
            f" {best.gap_to_best:.2f} ± {best.gap_se:.2f} points",
        ]
    else:
        plans = _stops(chosen.plan)
        out = [f"best of {decision.candidates} plans compared: {plans}, {expected}"]
        extra = decision.cautious
        if extra is not None:
            out = [
                f"no extra stop without a clear gain: {plans}, {expected}",
                f"{_stops(extra.plan)} scores only {extra.gap_to_best:.2f} ± {extra.gap_se:.2f}"
                " points more, within simulation noise",
            ]
    other = rival_action(decision)
    if other is not None:
        tyre, pit = other.tyre_s - chosen.tyre_s, other.pit_s - chosen.pit_s
        what = action_of(other.plan, decision.lap)
        if other.tie:
            out.append(f"as good within noise as: {what}")
        elif other.gap_to_best < 0:
            out.append(f"{-other.gap_to_best:.2f} points better than: {what}")
        if abs(tyre) >= 0.5 or abs(pit) >= 0.5:
            out.append(
                f"against that plan: {abs(tyre):.1f} s {'less' if tyre > 0 else 'more'} lost to"
                f" tyres, {abs(pit):.1f} s {'less' if pit > 0 else 'more'} lost in the pits"
            )
    if snapshot.track_status in NEUTRAL:
        cheap = "a stop now costs less time than under green"
        out.append(f"{snapshot.track_status.replace('_', ' ')}: {cheap}")
    if not car.compound_rule_met:
        out.append("a second dry compound is still needed")
    if now is not None and chosen.position_after_stop is not None:
        out.append(
            f"gives up places for now: P{car.position} to about P{chosen.position_after_stop:.0f}"
            " after the stop"
        )
    for profile in profiles:
        chance = profile.predictions.it_undercuts
        if chance is not None and chance >= 0.5:
            out.append(f"{profile.driver_id} has a {chance:.0%} chance to undercut this car")
        chance = profile.predictions.we_undercut
        if chance is not None and chance >= 0.5:
            out.append(f"this car has a {chance:.0%} chance to undercut {profile.driver_id}")
    return tuple(out)


def car_conditions(decision: Decision) -> tuple[str, ...]:
    """What would change the advice."""
    out = [
        f"{case.name}: {action_of(case.best, decision.lap)}"
        for case in decision.sensitivity
        if case.flips
    ]
    if not out:
        tested = len(decision.sensitivity)
        out.append(
            f"none of the {tested} assumptions tested changes it" if tested else "not tested"
        )
    if decision.chosen.cheap_stop:
        out.append(
            "a safety car or VSC on a lap without a planned stop: "
            f"one stop more, for {decision.chosen.cheap_stop}"
        )
    return (*out, *(f"recalculated after {event}" for event in RECALCULATED_ON))


def nearest_rivals(
    snapshot: RaceSnapshot, driver_id: str, leave_out: Collection[str] = ()
) -> list[str]:
    """The cars that matter: the two neighbours, then the nearest within five seconds."""
    me = snapshot.car(driver_id)
    others = [c for c in snapshot.cars if c.driver_id != driver_id]
    others.sort(key=lambda c: abs(c.race_time_s - me.race_time_s))
    near = [
        c.driver_id
        for c in others
        if c.driver_id not in leave_out
        and (abs(c.position - me.position) == 1 or abs(c.race_time_s - me.race_time_s) <= NEAR_S)
    ]
    return near[:NEAREST]


def competitors(
    profiles: Sequence[CompetitorProfile], snapshot: RaceSnapshot, driver_id: str
) -> tuple[dict[str, Any], ...]:
    """The profiles given, in running order, for the record."""
    times = {c.driver_id: c for c in snapshot.cars}
    out = []
    for p in sorted(profiles, key=lambda p: p.facts.position):
        estimated = times[p.driver_id].estimated_time
        plain = p.to_dict()
        if estimated:  # carried forward, so not an observation
            plain["facts"]["interval_ahead_s"] = None
        out.append({"seen_from": driver_id, **plain, "position_estimated": estimated})
    return tuple(out)


def _pair_text(option: PairOption) -> str:
    return "; ".join(f"{car.driver_id}: {car.action}" for car in option.cars)


def team_action(decision: TeamDecision) -> str:
    """The recommended next action of both cars."""
    return _pair_text(decision.chosen)


def team_alternatives(decision: TeamDecision) -> tuple[Alternative, ...]:
    """Every finalist pair."""
    top = decision.chosen.gain
    return tuple(
        Alternative(
            rank=i,
            action=_pair_text(o),
            plan=o.pair,
            points=o.points,
            position=(o.cars[0].position + o.cars[1].position) / 2,
            difference=o.gain - top,
            standard_error=o.gain_se,
            detail={
                "kind": o.kind,
                "allowed": o.allowed,
                "separate_decisions": o.separate,
                "cars": [asdict(car) for car in o.cars],
            },
        )
        for i, o in enumerate(decision.options, start=1)
    )


def team_benefit(decision: TeamDecision) -> dict[str, Any]:
    """Gain over deciding for each car alone."""
    return {
        "against": "two separate decisions",
        "points": decision.chosen.gain,
        "standard_error": decision.chosen.gain_se,
        "clear": decision.coordinated,
        "per_car": {c.driver_id: c.change for c in decision.chosen.cars},
    }


def team_risk(decision: TeamDecision) -> dict[str, Any]:
    """What each car risks on its own plan, and what it gives up for the team."""
    return {
        "given_up_for_the_team": {c.driver_id: min(0.0, c.change) for c in decision.chosen.cars},
        "separate_plan_risk": {d.driver_id: car_risk(d) for d in decision.separate},
    }


def team_uncertainty(decision: TeamDecision) -> dict[str, Any]:
    """How sure the numbers are."""
    return {
        "gain_standard_error": decision.chosen.gain_se,
        "pairs_compared": decision.candidates,
        "assumptions_tested": len(decision.sensitivity),
        "assumptions_removing_the_gain": sum(gain <= 0 for _, gain in decision.sensitivity),
        "separate_plans": {d.driver_id: car_uncertainty(d) for d in decision.separate},
    }


def team_reasons(decision: TeamDecision, snapshot: RaceSnapshot) -> tuple[str, ...]:
    """Why this pair."""
    chosen = decision.chosen
    plans = "; ".join(f"{c.driver_id} {_stops(c.plan)}" for c in chosen.cars)
    if decision.kept is not None:
        gain, se = decision.kept
        out = [
            f"keeps to the calls made before: {plans}",
            f"the best of {decision.candidates} pairs now gains only {gain:.2f} ± {se:.2f} points",
        ]
    else:
        out = [f"best of {decision.candidates} pairs compared: {plans}"]
    if decision.coordinated and decision.chosen.gain <= 0:
        out.append("not better for the team than two separate decisions, within noise")
    elif decision.coordinated:
        out.append(f"{chosen.gain:.2f} points more for the team than two separate decisions")
    else:
        out.append("coordinating gains nothing beyond noise: the separate decisions stand")
    out.extend(
        f"{c.driver_id} is in the pit lane: its plan starts after this stop"
        for c in chosen.cars
        if any(c.driver_id == x.driver_id and x.in_pit for x in snapshot.cars)
    )
    if chosen.kind == "stop together":
        out.append("both stop on the same lap: the second car may have to wait")
    if snapshot.track_status in NEUTRAL:
        out.append(f"{snapshot.track_status.replace('_', ' ')}: stops cost less than under green")
    return tuple(out)


def team_conditions(decision: TeamDecision) -> tuple[str, ...]:
    """What would change the advice."""
    out = [f"{name}: the separate decisions" for name, gain in decision.sensitivity if gain <= 0]
    if not out:
        tested = len(decision.sensitivity)
        out.append(
            f"none of the {tested} assumptions tested changes it"
            if tested
            else "not tested: the separate decisions stand anyway"
        )
    return (*out, *(f"recalculated after {event}" for event in RECALCULATED_ON))


__all__ = [
    "car_alternatives",
    "car_benefit",
    "car_conditions",
    "car_reasons",
    "car_risk",
    "car_uncertainty",
    "competitors",
    "nearest_rivals",
    "race_state",
    "rival_action",
    "team_action",
    "team_alternatives",
    "team_benefit",
    "team_conditions",
    "team_reasons",
    "team_risk",
    "team_uncertainty",
]
