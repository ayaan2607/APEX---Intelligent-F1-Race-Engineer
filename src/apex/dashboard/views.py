"""Draws the parts of the pages. Text from outside is always escaped or shown as plain text."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from html import escape
from typing import Any

import altair as alt
import streamlit as st

from apex.dashboard import wording as w
from apex.domain.labels import DataLabel, LabelKind

_COLOURS = {
    LabelKind.LIVE: ("#c22f30", "#ffffff"),
    LabelKind.DELAYED: ("#fbb315", "#191919"),
    LabelKind.REPLAY: ("#1b64be", "#ffffff"),
    LabelKind.SIMULATED: ("#6a4ce2", "#ffffff"),
    LabelKind.HISTORICAL: ("#5c5c5c", "#ffffff"),
}
_CHOSEN, _OTHER = "#257de0", "#8a8a8a"
STALE_AFTER_S = 5.0


def banner(label: DataLabel) -> None:
    """The label, in words and colour. Drawn before any data."""
    if label.kind is LabelKind.SYSTEM:
        st.caption(label.text)
        return
    ground, ink = _COLOURS[label.kind]
    parts = [label.text]
    if label.as_of is not None:
        parts.append(f"{label.as_of:%d %B %Y, %H:%M:%S} UTC")
        if label.kind is not LabelKind.LIVE and label.age_s is not None:
            parts.append(f"{w.age(label.age_s)} ago")
    title = label.kind.value + (" · HYPOTHETICAL" if label.hypothetical else "")
    st.markdown(
        f'<div role="status" style="background:{ground};color:{ink};padding:.45rem .8rem;'
        f'border-radius:.4rem;margin-bottom:.6rem"><strong>{escape(title)}</strong>'
        f" &nbsp; {escape(' · '.join(parts))}</div>",
        unsafe_allow_html=True,
    )


def run_notice(run: Mapping[str, Any], board: Mapping[str, Any]) -> None:
    """Say when the picture is not that of a race going on normally."""
    state, shown = run["state"], board["board"]
    if state == "starting" or (state == "running" and shown is None):
        st.info("Loading the race and the models. This takes about ten seconds.")
    elif state == "failed":
        st.error(f"This run failed: {run['error'] or 'no reason stored'}")
    elif state == "interrupted":
        st.warning("This run broke off without finishing. What it stored until then is kept.")
    elif state in ("completed", "stopped"):
        st.info(f"This run has {'finished' if state == 'completed' else 'been stopped'}.")
    elif (
        shown["playback"]["status"] == "playing"
        and not shown["calculating"]
        and board["behind_s"] is not None
        and board["behind_s"] > STALE_AFTER_S
    ):
        st.warning(f"This picture is {board['behind_s']:.0f} seconds old.")


def headline(board: Mapping[str, Any]) -> None:
    """Lap, track, weather and playback in one row."""
    weather, playback = board["weather"], board["playback"]
    lap, total = board["lap"], board["total_laps"]
    rain = {True: "rain", False: "dry", None: w.NOT_KNOWN}[weather["rainfall"]]
    cells = [
        ("Lap", f"{lap} / {total}" if total else str(lap)),
        ("Track", w.STATUS.get(board["track_status"], board["track_status"])),
        ("Weather", rain),
        ("Track temperature", w.known(weather["track_temp_c"], "{:.0f} °C")),
        ("Race time (UTC)", w.clock(board["race_time_utc"])),
        ("Playback", _speed(playback)),
    ]
    for column, (title, value) in zip(st.columns(len(cells)), cells, strict=True):
        column.metric(title, value)


def _speed(playback: Mapping[str, Any]) -> str:
    if playback["status"] != "playing":
        return str(playback["status"])
    return "fastest" if playback["speed"] is None else f"{playback['speed']:g}x"


def advice_card(
    found: Mapping[str, Any], calculating: bool, now: str | None, names: w.Names
) -> None:
    """The advice in force for a car or a team, or why there is none."""
    who = " and ".join(names.full(d) for d in found["drivers"])
    with st.container(border=True):
        st.caption(f"Advice for {who}" + (" · calculating" if calculating else ""))
        advice = found["advice"]
        if advice is None:
            st.markdown("### No advice now")
            st.text(names.text(found["no_advice_because"] or "no reason given"))
            return
        for part in str(advice["action"]).split("; "):
            st.subheader(names.text(part), anchor=False)
        benefit, risk = advice["benefit"], advice["risk"]
        lines = [f"From lap {advice['lap']}"]
        left = w.seconds_until(found["act_by"], now)
        if left is not None:
            lines.append(f"decide within {max(0.0, left):.0f} s")
        if benefit is not None:
            against = names.text(str(benefit["against"]))
            clear = "" if benefit["clear"] else ", within noise"
            lines.append(f"{benefit['points']:+.2f} points against: {against}{clear}")
        if risk is not None and "p_lose_places" in risk:
            lines.append(f"{risk['p_lose_places']:.0%} chance to finish further back than now")
        st.text(" · ".join(lines))
        for reason in advice["reasons"][:3]:
            st.text(f"• {names.text(reason)}")


def alerts(found: Sequence[Mapping[str, Any]], names: w.Names) -> None:
    """The open alerts, urgent ones first."""
    if not found:
        st.text("No open alerts.")
    order = list(w.URGENCY)
    for alert in sorted(found, key=lambda a: order.index(a["urgency"])):
        with st.container(border=True):
            st.text(f"{w.URGENCY[alert['urgency']]}  {names.text(alert['text'])}")
            st.caption(
                _plain(f"Lap {alert['lap']} · {w.BASIS[alert['basis']]} · ")
                + _plain(names.text(alert["reason"]))
            )


def _plain(text: str) -> str:
    """Text for a widget that reads Markdown, without any effect."""
    return "".join(f"\\{c}" if c in r"\`*_{}[]()#+-.!|~<>$:" else c for c in text)


def data_problems(found: Sequence[Mapping[str, Any]]) -> None:
    """What is wrong with the data now."""
    if found:
        with st.container(border=True):
            st.markdown(f"**⚠️ Data problems: {len(found)}**")
            for problem in found[:8]:
                st.text(f"{problem['kind']} {problem['subject']}: {problem['detail']}")


def order_table(board: Mapping[str, Any], names: w.Names) -> None:
    """The running order."""
    ours = [d for a in board["advice"] for d in a["drivers"]]
    rows = w.order_rows(board["cars"], ours, names)
    widths = {
        "": 28, "Pos": 40, "Driver": 50, "Team": 100, "Gap": 62, "Ahead": 62,
        "Tyre": 68, "Age": 42, "Stops": 48, "Last lap": 70,
    }  # fmt: skip
    st.dataframe(
        rows,
        hide_index=True,
        height=35 * (len(rows) + 1) + 3,
        column_config={k: st.column_config.Column(width=v) for k, v in widths.items()},
    )
    st.caption(
        "Gap: to the leader. Ahead: to the car ahead. Both as of each car's last crossing of the"
        f" line. {w.NOT_KNOWN} means not known; nothing is estimated here."
    )


def race_control(messages: Sequence[Mapping[str, Any]]) -> None:
    """The latest messages."""
    if not messages:
        st.text("No messages yet.")
    for message in messages[:6]:
        st.text(f"{w.clock(message['time_utc'])}  {message['message']}")


# Why ------------------------------------------------------------------------------------


def alternatives(found: Sequence[Mapping[str, Any]], names: w.Names) -> None:
    """Every option compared: a chart of the differences and a table.

    For a car the stored noise is that of the difference; for a team it is that of the gain over
    two separate decisions, so it is not drawn around the difference.
    """
    team = any("cars" in a["detail"] for a in found)
    rows = [
        {
            "plan": f"{a['rank']}. {w.option(a, names)}",
            "difference": a["difference"],
            "low": a["difference"] - 2 * a["standard_error"],
            "high": a["difference"] + 2 * a["standard_error"],
            "points": a["points"],
            "position": a["position"],
            "who": "recommended" if a["rank"] == 1 else "alternative",
        }
        for a in found
    ]
    data = alt.Data(values=rows)  # type: ignore[no-untyped-call]
    base = alt.Chart(data).encode(
        y=alt.Y("plan:N", sort=None, title=None, axis=alt.Axis(labelLimit=420, ticks=False)),
        color=alt.Color(
            "who:N",
            scale=alt.Scale(domain=["recommended", "alternative"], range=[_CHOSEN, _OTHER]),
            legend=None,
        ),
        tooltip=[
            alt.Tooltip("plan:N", title="Plan"),
            alt.Tooltip("difference:Q", title="Difference", format="+.2f"),
            alt.Tooltip("points:Q", title="Expected points", format=".1f"),
            alt.Tooltip("position:Q", title="Expected finish", format=".1f"),
        ],
    )
    title = "Difference from the recommended plan (points"
    title += ")" if team else "; line: 95 % of simulation noise)"
    spread = base.mark_rule(strokeWidth=2).encode(x=alt.X("low:Q", title=title), x2="high:Q")
    dots = base.mark_circle(size=110, opacity=1).encode(x="difference:Q")
    chart = dots if team else spread + dots
    st.altair_chart(chart.properties(height=34 * len(rows) + 50))
    st.dataframe(
        [
            {
                "Plan": f"{a['rank']}. {w.option(a, names)}",
                "Expected points": f"{a['points']:.1f}",
                "Expected finish": f"P{a['position']:.1f}",
                "80 % of finishes": _finishes(a["detail"]),
                "Difference": f"{a['difference']:+.2f}",
                "Noise against separate decisions" if team else "Noise": (
                    f"± {a['standard_error']:.2f}"
                ),
            }
            for a in found
        ],
        hide_index=True,
    )


def _finishes(detail: Mapping[str, Any]) -> str:
    if detail.get("p10") is None:
        return w.NOT_KNOWN
    return f"P{detail['p10']:.0f} to P{detail['p90']:.0f}"


def _numbers(title: str, value: Any, why_unknown: str | None, names: w.Names) -> None:
    st.markdown(f"**{title}**")
    if not value:
        st.text(f"not known: {why_unknown or 'no reason stored'}")
        return
    st.table([{"What": k, "Value": v} for k, v in w.numbers(value, names)], hide_index=True)


def advice_in_full(advice: Mapping[str, Any], names: w.Names) -> None:
    """Everything behind one recommendation (section 11 of the specification)."""
    unknown = advice["unknown"]
    if advice["status"] != "issued":
        st.subheader("No advice", anchor=False)
        st.text(names.text(advice["withheld_reason"]))
    else:
        st.subheader(names.text(advice["action"]), anchor=False)
    st.text(f"Lap {advice['lap']} · asked because: {', '.join(advice['triggers'])}")
    left, right = st.columns(2)
    with left:
        st.markdown("**Reasons**")
        for reason in advice["reasons"]:
            st.text(f"• {names.text(reason)}")
    with right:
        st.markdown("**What would change it**")
        for condition in advice["change_conditions"]:
            st.text(f"• {names.text(condition)}")
    if advice["alternatives"]:
        st.markdown("**Alternatives compared**")
        alternatives(advice["alternatives"], names)
    for column, (title, name) in zip(
        st.columns(3),
        (("Expected benefit", "benefit"), ("Risk", "risk"), ("Uncertainty", "uncertainty")),
        strict=True,
    ):
        with column:
            _numbers(title, advice[name], unknown.get(name), names)
    with st.expander("Assumptions, race state and versions"):
        st.dataframe(w.assumptions(advice["assumptions"]), hide_index=True)
        state = {k: v for k, v in advice["race_state"].items() if k not in ("order",)}
        st.json({"race_state": state, "versions": advice["versions"]}, expanded=False)


# Rivals -----------------------------------------------------------------------------------


def rival(found: Mapping[str, Any], names: w.Names) -> None:
    """One rival: what is seen, what is worked out from it, and what is predicted."""
    facts, worked_out, ahead = found["facts"], found["inferences"], found["predictions"]
    place = f"P{facts['position']}" + (" (estimated)" if found["position_estimated"] else "")
    with st.container(border=True):
        st.subheader(f"{names.full(found['driver_id'])} · {place}", anchor=False)
        if found["seen_from"]:
            st.caption(_plain(f"Seen from {names.full(found['seen_from'])}, lap {found['lap']}"))
        one, two, three = st.columns(3)
        with one:
            st.markdown("**Observed**")
            gap = facts["gap_to_focus_s"]
            st.text(f"Gap: {w.known(gap, '{:+.1f} s')}")
            st.text(f"Tyre: {w.known(facts['compound'])}, {w.known(facts['tyre_age'])} laps old")
            st.text(f"Stops so far: {facts['stops']}")
            for penalty in facts["penalties"]:
                served = {True: "served", False: "not served", None: "served or not: unknown"}
                what = penalty["kind"].replace("_", " ")
                st.text(f"Penalty: {what}, {served[penalty['served']]}")
        with two:
            st.markdown("**Worked out from it**")
            pace, loss = worked_out["pace_vs_focus_s"], worked_out["tyre_loss_per_lap_s"]
            spread = worked_out["pace_interval_s"]
            between = "" if not spread else f" ({spread[0]:+.2f} to {spread[1]:+.2f})"
            st.text(f"Pace against ours: {w.known(pace, '{:+.2f} s per lap')}{between}")
            st.text(f"Tyres lose: {w.known(loss, '{:.2f} s per lap')}")
            st.text(f"Traffic: {w.known(worked_out['situation']['air'])}")
            if worked_out["pace_alarm_lap"] is not None:
                st.text(f"Unusually slow since lap {worked_out['pace_alarm_lap']}; cause unknown")
        with three:
            st.markdown("**Predicted**")
            soon, span = ahead["stop_within"], ahead["next_stop_range"]
            lap = w.known(ahead["next_stop_lap"])
            around = "" if not span else f" ({span[0]} to {span[1]})"
            st.text(f"Next stop: lap {lap}{around}")
            st.text(f"Stops within 5 laps: {soon['5']:.0%}")
            st.text(f"We undercut it: {w.known(ahead['we_undercut'], '{:.0%}')}")
            st.text(f"It undercuts us: {w.known(ahead['it_undercuts'], '{:.0%}')}")
        windows(found.get("windows") or {})
        st.caption(
            _plain("Not known: " + ", ".join(k.replace("_", " ") for k in found["unknown"]))
        )


_WINDOWS = {
    "we_undercut": "We stop first (undercut)",
    "we_overcut": "We stop later (overcut)",
    "it_undercuts": "It stops first (undercut on us)",
}


def windows(found: Mapping[str, Mapping[str, Any]]) -> None:
    """The pit windows against one rival."""
    rows = []
    for kind, window in found.items():
        rows.append(
            {
                "Window": _WINDOWS.get(kind, kind.replace("_", " ")),
                "Earliest": w.known(window.get("earliest"), "lap {}"),
                "Strongest": w.known(window.get("strongest"), "lap {}"),
                "Latest": w.known(window.get("latest"), "lap {}"),
                "Chance to be ahead": w.known(window.get("p_gain"), "{:.0%}"),
                "Expected gain": w.known(window.get("expected_gain_s"), "{:+.1f} s"),
                "Traffic risk": w.known(window.get("traffic_risk"), "{:.0%}"),
                "Rival answers": w.known(window.get("response_risk"), "{:.0%}"),
            }
        )
    if rows:
        st.dataframe(rows, hide_index=True)


# What if and results ------------------------------------------------------------------------


def what_if(found: Mapping[str, Any], names: w.Names) -> None:
    """The plan asked about next to the recommended one."""
    st.text(f"{names.full(found['driver_id'])} from lap {found['lap']}, both simulated")
    st.dataframe(
        [
            {
                "": title,
                "Stops": w.plan(option["plan"]),
                "Expected points": f"{option['points']:.1f}",
                "Expected finish": f"P{option['position']:.1f}",
                "80 % of finishes": _finishes(option),
            }
            for title, option in (("Asked", found["asked"]), ("Best", found["recommended"]))
        ],
        hide_index=True,
    )
    if found["breaks_rule"]:
        st.warning("The plan asked about never uses a second dry compound: disqualification.")
    effect = (found.get("ghost") or {}).get("effect")
    if effect:
        places = effect["places_gained"]
        st.caption(
            f"Asked against best, in the same simulated races: {_signed(places['mean'])} places"
            f" (90 %: {_signed(places['low'])} to {_signed(places['high'])}); ahead in"
            f" {effect['p_ghost_ahead']:.0%}, level in {effect['p_same']:.0%}, behind in"
            f" {effect['p_ghost_behind']:.0%}."
        )
    for text in (found.get("ghost") or {}).get("warnings", []):
        if not text.startswith("breaks the two-compound rule"):
            st.caption(_plain(text))


# Ghosts --------------------------------------------------------------------------------------

_TIMELINES = {  # the reference palette's first three slots, checked for colour blindness
    "Reality": "#257de0",
    "Baseline: real stops": "#f47230",
    "Ghost: your plan": "#00b894",
}


def _stops(text: str) -> str:
    """``25:hard,41:soft`` in words."""
    if text == "none":
        return "no further stop"
    return w.plan([part.split(":") for part in text.split(",")])


def _signed(value: float | None, digits: int = 2) -> str:
    return "unknown" if value is None else f"{value:+.{digits}f}"


def ghost(row: Mapping[str, Any], names: w.Names) -> None:
    """One calculated ghost: the three timelines and the effect of the plan."""
    found = row["result"]
    branch, effect = found["branch"], found["effect"]
    real, lines = found["reality"], found["timelines"]
    who = names.full(branch["driver_id"])
    st.subheader(f"{who} from the end of lap {branch['lap']}", anchor=False)
    st.text(
        f"P{branch['position']} on {branch['compound']} tyres {branch['tyre_age']:.0f} laps old."
        f" Real stops after this lap: {_stops(real['plan'])}; your plan:"
        f" {_stops(lines['ghost']['plan'])}."
        f" {found['iterations']} simulated races (seed {found['seed']}), world: "
        + WORLD_WORDS.get(found["world"], found["world"])
    )
    if found["same_plan"]:
        st.info("Your plan is the real one: Ghost and Baseline are the same.")
    places, points = effect["places_gained"], effect["points_gained"]
    one, two, three, four = st.columns(4)
    real_finish = real["finish_position"]
    one.metric("Reality", "retired" if real["retired"] else f"P{real_finish}")
    two.metric("Baseline", f"P{lines['baseline']['finish']['position_mean']:.1f}")
    three.metric("Ghost", f"P{lines['ghost']['finish']['position_mean']:.1f}")
    four.metric(
        "Places gained",
        _signed(places["mean"]),
        f"{_signed(points['mean'])} points",
        delta_color="normal",
    )
    st.caption(
        "Reality is the real finish; Baseline and Ghost are average finishes of the simulated"
        " races, with the car's real stops and with yours."
    )
    st.caption(
        f"90 % range of the places gained: {_signed(places['low'])} to {_signed(places['high'])}."
        f" The ghost finishes ahead of the baseline in {effect['p_ghost_ahead']:.0%} of the"
        f" simulated races, level in {effect['p_same']:.0%} and behind in"
        f" {effect['p_ghost_behind']:.0%}. Both use the same random draws, so the difference is"
        " that of the plan, not of luck."
    )
    _position_chart(real, lines)
    _interventions(found.get("interventions") or {}, names)
    fit = found["baseline_against_reality"]
    if fit.get("laps_compared"):
        st.caption(
            f"How far to trust it: in this race the baseline was {fit['position_error_mean']:.2f}"
            f" places from the real position on average, and the real position was inside its"
            f" 10-90 % range on {fit['inside_10_90']:.0%} of the laps."
        )
    _trust(found.get("trust"))
    for text in found["warnings"]:
        st.warning(_plain(text))
    with st.expander("Assumptions and notes"):
        for text in [*found["assumptions"], *found["notes"]]:
            st.text(f"- {_plain(text)}")
        st.text(
            f"Model versions: {_plain(json_text(found['model_versions']))}; ghost version"
            f" {found['ghost_version']}, simulation engine version {found['engine_version']}."
            f" Calculated in {row['seconds']:.1f} s."
        )


WORLD_WORDS = {
    "hindsight": "rivals as they really raced, real safety cars",
    "as_known_then": "as known then: rivals' stops and safety cars drawn",
    "rivals_react": "rivals' stops drawn from the stop policy, real safety cars",
    "drawn_neutralisations": "rivals' real stops, safety cars drawn",
}


def _share(value: float | None) -> str:
    return "unknown" if value is None else f"{value:.0%}"


def _trust(trust: Mapping[str, Any] | None) -> None:
    """How such numbers did on real races, and the corrected finishing range if there is one."""
    if not trust:
        return  # calculated before Milestone 32
    st.markdown("**How such numbers did on real races**")
    corrected = trust.get("corrected_finish")
    if corrected:
        base, own = corrected["baseline"]["position"], corrected["ghost"]["position"]
        st.text(
            f"Finishing range corrected for the simulator's past errors (80 %): ghost"
            f" P{own['p10']:.0f} to P{own['p90']:.0f}, baseline P{base['p10']:.0f} to"
            f" P{base['p90']:.0f}. The chart and the averages above are not corrected."
        )
    for text in trust["text"]:
        if (trust.get("undercut") or {}).get("near_certain") and text.startswith("Do not rely"):
            st.warning(_plain(text))
        else:
            st.caption(_plain(text))


def _interventions(parts: Mapping[str, Any], names: w.Names) -> None:
    """The rival, safety-car and team parts of a ghost."""
    rival = parts.get("rival")
    if rival:
        stop = rival["rival_stop"]
        them = names.full(rival["rival"])
        source = "really" if stop["source"] == "real" else "most often in the simulated races"
        st.markdown(f"**{rival['kind'].capitalize()} against {them}**")
        st.text(
            f"{them} stops on lap {stop['lap']} ({source}); the ghost stops on lap"
            f" {rival['ghost_stop_lap']}. Ahead of {them} once both have stopped:"
            f" {_share(rival['p_ahead'])} of the simulated races (real stops:"
            f" {_share(rival['baseline']['p_ahead'])}); ahead at the flag:"
            f" {_share(rival['p_ahead_at_flag'])}."
        )
        if rival["p_cover"] is not None and rival["covers"] is not None:
            st.text(
                f"{them} answers by stopping on the next lap with a chance of"
                f" {_share(rival['p_cover'])} (rival-response model): ahead"
                f" {_share(rival['covers']['p_ahead'])} if it does,"
                f" {_share(rival['keeps_plan']['p_ahead'])} if not."
            )
        stopped = rival["keeps_plan"].get("rival_stopped")
        if stopped is not None and stopped < 0.95:
            st.caption(
                f"{them} makes its next stop in {_share(stopped)} of the simulated races; in the"
                " others the comparison is at the flag."
            )
        for note in rival["notes"]:
            st.caption(_plain(note))
    rule = parts.get("neutral")
    if rule:
        what = "an extra stop" if rule["extra"] else "the next stop made early"
        st.markdown("**Stop under a safety car or VSC**")
        st.text(
            f"{what.capitalize()} for {rule['compound']} tyres if one starts on laps"
            f" {rule['first']} to {rule['last']}: it came in {_share(rule['p_fired'])} of the"
            " simulated races."
        )
    team = parts.get("team")
    if team:
        mate = names.full(team["teammate"])
        gained = team["team_points_gained"]
        st.markdown(f"**Team: {mate}**")
        st.text(
            f"{mate}: stops {_stops(team['plan'])} (real: {_stops(team['real_plan'])});"
            f" average finish P{team['baseline_finish']['position_mean']:.1f} with the real"
            f" stops, P{team['ghost_finish']['position_mean']:.1f} in the ghost. Team points"
            f" {team['team_points_baseline']:.1f} to {team['team_points_ghost']:.1f}"
            f" ({_signed(gained['mean'])}, 90 %: {_signed(gained['low'])} to"
            f" {_signed(gained['high'])})."
        )


def comparison(found: Mapping[str, Any], names: w.Names) -> None:
    """Several ghosts of one moment, ranked, on the same simulated races."""
    branch = found["branch"]
    st.subheader(
        f"{names.full(branch['driver_id'])} from the end of lap {branch['lap']}: "
        f"{len(found['plans'])} plans compared",
        anchor=False,
    )
    st.text(
        f"{found['iterations']} simulated races, the same for every plan; world: "
        + WORLD_WORDS.get(found["world"], found["world"])
    )
    plans = sorted(found["plans"], key=lambda p: p["rank"])
    st.dataframe(
        [
            {
                "Rank": p["rank"],
                "Ghost": p["name"],
                "Stops": _stops(p["plan"]),
                "Expected points": round(p["points_mean"], 2),
                "Expected finish": f"P{p['position_mean']:.1f}",
                "Best of these in": _share(found["p_best"][p["index"]]),
                "Worst 10 % (points)": p["worst_10pct_points"],
            }
            for p in plans
        ],
        hide_index=True,
    )
    st.caption(
        "'Best of these in': share of simulated races in which that plan gives the car its best"
        " place among the plans compared (ties shared)."
    )
    robust = found.get("robustness")
    if robust:
        if robust["robust"]:
            st.success(
                "Robust: none of the changed assumptions below makes another plan clearly better."
            )
        else:
            st.warning(
                "Not robust: another plan is clearly better if "
                + "; ".join(robust["changed_by"])
                + "."
            )
        with st.expander("Changed assumptions"):
            st.dataframe(
                [
                    {
                        "Assumption": c["case"],
                        "Best": plans_by_index(found)[c["best"]],
                        "Points lost by the first choice": c["regret_points"],
                        "Changes the choice": "yes" if c["changes_choice"] else "no",
                    }
                    for c in robust["cases"]
                ],
                hide_index=True,
            )
            for note in robust["notes"]:
                st.caption(_plain(note))
    for text in found["assumptions"]:
        st.caption(f"- {_plain(text)}")


def plans_by_index(found: Mapping[str, Any]) -> dict[int, str]:
    """Each compared plan's name by its place in the request."""
    return {p["index"]: p["name"] for p in found["plans"]}


def json_text(value: Any) -> str:
    """A short text form of stored versions."""
    if isinstance(value, Mapping):
        return ", ".join(f"{k} {json_text(v)}" for k, v in value.items())
    return str(value)


def _position_chart(real: Mapping[str, Any], lines: Mapping[str, Any]) -> None:
    rows: list[dict[str, Any]] = []
    names = list(_TIMELINES)
    for lap, place in zip(real["laps"], real["position"], strict=True):
        if place is not None:
            rows.append(
                {"lap": lap, "line": names[0], "position": place, "low": None, "high": None}
            )
    for name, key in ((names[1], "baseline"), (names[2], "ghost")):
        line = lines[key]["timeline"]
        middle, low, high = (line["position"][q] for q in ("median", "p10", "p90"))
        for lap, mid, lo, hi in zip(line["laps"], middle, low, high, strict=True):
            if mid is not None:
                rows.append({"lap": lap, "line": name, "position": mid, "low": lo, "high": hi})
    if not rows:
        return
    data = alt.Data(values=rows)  # type: ignore[no-untyped-call]
    colour = alt.Color(
        "line:N",
        scale=alt.Scale(domain=names, range=list(_TIMELINES.values())),
        legend=alt.Legend(title=None, orient="top", symbolOpacity=1, labelLimit=300),
    )
    tip = [
        alt.Tooltip("line:N", title="Timeline"),
        alt.Tooltip("lap:Q", title="End of lap"),
        alt.Tooltip("position:Q", title="Position (median)"),
        alt.Tooltip("low:Q", title="10 %"),
        alt.Tooltip("high:Q", title="90 %"),
    ]
    laps = [r["lap"] for r in rows]
    x = alt.X(
        "lap:Q", title="End of lap", scale=alt.Scale(domain=[min(laps), max(laps)], nice=False)
    )
    base = alt.Chart(data).encode(x=x, color=colour)
    y = alt.Y("position:Q", title="Position", scale=alt.Scale(reverse=True, zero=False))
    band = base.mark_area(opacity=0.14).encode(y=alt.Y("low:Q", title="Position"), y2="high:Q")
    band = band.transform_filter("datum.low != null")
    path = base.mark_line(strokeWidth=2, interpolate="step-after").encode(y=y, tooltip=tip)
    dots = base.mark_circle(size=64, opacity=0).encode(y=y, tooltip=tip)
    st.altair_chart((band + path + dots).properties(height=320))
    st.caption(
        "Lines: median position at the end of each lap; shading: 10-90 % of simulated races."
    )
    with st.expander("Table"):
        st.dataframe(rows, hide_index=True)


def ghost_list(found: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Stored ghosts by id, with names for choosing."""
    return {
        str(g["ghost_scenario_id"]): f"{g['name']}"
        + ("" if g["calculated_at"] else " (not calculated)")
        for g in found
    }


def measured(rows: Sequence[Mapping[str, Any]]) -> None:
    """Measured results, missed targets first."""
    missed = sum(r["met"] is False for r in rows)
    st.text(f"{len(rows)} results, {missed} of them missed their target.")
    outcome = {True: "✅ met", False: "❌ missed", None: w.NOT_KNOWN}
    st.table(
        [
            {
                "Outcome": outcome[r["met"]],
                "What": r["what"],
                "Target": r["target"],
                "Result": r["result"],
                "Milestone": r["milestone"],
                "Source": r["source"],
            }
            for r in sorted(rows, key=lambda r: (r["met"] is not False, -r["milestone"]))
        ],
        hide_index=True,
    )


__all__ = [
    "advice_card",
    "advice_in_full",
    "alerts",
    "banner",
    "comparison",
    "data_problems",
    "ghost",
    "ghost_list",
    "headline",
    "json_text",
    "measured",
    "order_table",
    "plans_by_index",
    "race_control",
    "rival",
    "run_notice",
    "what_if",
]
