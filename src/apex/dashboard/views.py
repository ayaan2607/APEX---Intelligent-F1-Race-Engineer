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
    "data_problems",
    "headline",
    "measured",
    "order_table",
    "race_control",
    "rival",
    "run_notice",
    "what_if",
]
