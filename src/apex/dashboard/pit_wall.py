"""Draws the race screen: bar, running order, pit call and the cars around ours.

Text from outside is always escaped. The functions without ``st`` only work out what to show.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from html import escape
from typing import Any

import streamlit as st

from apex.dashboard import wording as w
from apex.domain.labels import DataLabel, LabelKind

LABEL_COLOURS = {
    LabelKind.LIVE: ("#c22f30", "#ffffff"),
    LabelKind.DELAYED: ("#fbb315", "#191919"),
    LabelKind.REPLAY: ("#1b64be", "#ffffff"),
    LabelKind.SIMULATED: ("#6a4ce2", "#ffffff"),
    LabelKind.HISTORICAL: ("#5c5c5c", "#ffffff"),
}
_TYRES = {  # letter and colour as on the tyres themselves; the letter tells them apart
    "soft": ("S", "#e5484d"),
    "medium": ("M", "#e2b203"),
    "hard": ("H", "#9a9a9a"),
    "intermediate": ("I", "#30a46c"),
    "wet": ("W", "#3b82f6"),
}
_FLAGS = {
    "green": ("#30a46c", "●"),
    "yellow": ("#e2b203", "▲"),
    "double_yellow": ("#e2b203", "▲▲"),
    "safety_car": ("#e08a00", "■"),
    "vsc": ("#e08a00", "■"),
    "vsc_ending": ("#e08a00", "■"),
    "red": ("#e5484d", "■"),
}
STYLE = """
[data-testid="stLayoutWrapper"]:has(> .st-key-bar) {position: sticky; top: 0; z-index: 90}
.stApp :has(.st-key-bar), .st-key-bar {background-color: inherit}
[data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] .pw-tower) {flex-wrap: wrap}
[data-testid="stColumn"]:has(.pw-tower) {min-width: 25rem}
[data-testid="stHorizontalBlock"]:has(.pw-tower) > [data-testid="stColumn"] {flex-grow: 1}
.st-key-bar {padding: .5rem 0 .6rem; border-bottom: 1px solid rgba(128,128,128,.35)}
[data-testid="stMarkdownContainer"]:has(> .pw) {margin-bottom: 0}
.pw {font-variant-numeric: tabular-nums; line-height: 1.35}
.pw-bar {display: flex; flex-wrap: wrap; gap: .3rem 1.3rem; align-items: baseline}
.pw-bar b {font-size: 1.45rem}
.pw-soft {opacity: .72; font-size: .82rem}
.pw-tag {border: 1px solid currentColor; border-radius: 3px; padding: 0 .25rem; font-size: .68rem;
  margin-left: .25rem; white-space: nowrap}
.pw table {width: 100%; border-collapse: collapse; font-size: .86rem; margin: 0}
.pw th {text-align: right; font-weight: 400; opacity: .72; font-size: .74rem; border: 0;
  padding: .15rem .3rem}
.pw td {text-align: right; padding: .2rem .3rem; border: 0;
  border-top: 1px solid rgba(128,128,128,.22); white-space: nowrap}
.pw th:nth-child(-n+2), .pw td:nth-child(-n+2), .pw .pw-l {text-align: left}
.pw tr.pw-ours td {background: rgba(37,125,224,.24); font-weight: 700}
.pw tr.pw-out td {opacity: .5}
.pw-tyre {display: inline-block; width: 1.25rem; height: 1.25rem; line-height: 1.05rem;
  border: 2px solid; border-radius: 50%; text-align: center; font-size: .7rem; font-weight: 700}
.pw-call {font-size: 2rem; font-weight: 700; line-height: 1.15}
.pw-next {font-size: 1.1rem; margin-bottom: .5rem}
.pw-row {display: flex; justify-content: space-between; gap: .8rem; padding: .28rem 0;
  border-top: 1px solid rgba(128,128,128,.22); font-size: .88rem}
.pw-row span:last-child {text-align: right; font-weight: 600}
.pw-laps {position: relative; height: 1.5rem; margin: .3rem .4rem 0;
  border-bottom: 2px solid rgba(128,128,128,.5)}
.pw-laps i {position: absolute; bottom: 0; width: 8px; margin-left: -4px; height: 45%;
  background: rgba(128,128,128,.6); border-radius: 2px 2px 0 0}
.pw-laps i.pw-tie {height: 70%; background: #257de0}
.pw-laps i.pw-best {height: 100%; background: #30a46c}
.pw ul {margin: .5rem 0 0; padding-left: 1.1rem; font-size: .88rem}
.pw-vs td:first-child, .pw-vs th:first-child {font-weight: 400}
.pw .pw-vs td, .pw .pw-vs th {text-align: right}
.pw .pw-vs td:first-child, .pw .pw-vs th:first-child {text-align: left}
.pw-ends {display: flex; justify-content: space-between; font-size: .76rem; opacity: .72}
"""


# What to show ---------------------------------------------------------------------------------


def total_laps(board: Mapping[str, Any]) -> int | None:
    """The race distance: of the race played back, else the one advice counts on."""
    found = board["playback"].get("last_lap") or board["total_laps"]
    return int(found) if found else None


def driven_lap(board: Mapping[str, Any]) -> int:
    """The lap the leader is on, as on television; the board counts completed laps."""
    lap, total = int(board["lap"]) + 1, total_laps(board)
    return lap if total is None else min(lap, total)


def car_of(board: Mapping[str, Any], driver_id: str) -> Mapping[str, Any] | None:
    """A car's line of the running order."""
    return next((c for c in board["cars"] if c["driver_id"] == driver_id), None)


def neighbours(
    board: Mapping[str, Any], driver_id: str
) -> tuple[Mapping[str, Any] | None, Mapping[str, Any] | None]:
    """The cars ahead of and behind ours in the running order."""
    order = [c for c in board["cars"] if c["position"] is not None and not c["retired"]]
    places = [c["driver_id"] for c in order]
    if driver_id not in places:
        return None, None
    at = places.index(driver_id)
    return order[at - 1] if at else None, order[at + 1] if at + 1 < len(order) else None


def call(action: str, plan: Sequence[Sequence[Any]], lap: int) -> tuple[str, str]:
    """What to do, and the next step, in the words of a pit wall.

    Args:
        action: The action in APEX's own words.
        plan: The stops planned for the car.
        lap: The lap our car is on.
    """
    if action.startswith("pit now"):
        return "Box now", f"for {plan[0][1]} tyres" if plan else ""
    if not action.startswith("stay out"):
        return action, ""
    if not plan:
        return "Stay out", "to the flag, no further stop"
    at, tyre = int(plan[0][0]), plan[0][1]
    left = at - lap
    when = "this lap" if left <= 0 else f"in {left} lap{'s' if left > 1 else ''}"
    return "Stay out", f"box at the end of lap {at} for {tyre} ({when})"


_NO_CALL = {
    "cars on wet-weather tyres": (
        "Cars are on wet-weather tyres. APEX has only learned dry racing, so it makes no calls"
        " and simulates no stops until everybody is back on dry tyres."
    ),
    "red flag": (
        "The race is stopped. Everybody may change tyres for free, which APEX cannot simulate."
    ),
    "no lap left": "There is no lap left to stop on.",
    "expired: the session is over": "The calls made in this run are under Earlier calls below.",
}


def no_call(reason: str | None) -> str | None:
    """Why calls and simulated stops are impossible now, for the reasons that rule out both."""
    return next((t for k, t in _NO_CALL.items() if (reason or "").startswith(k)), None)


def pit_laps(alternatives: Sequence[Mapping[str, Any]]) -> dict[int, str]:
    """The compared laps for the next stop: ``best``, ``tie`` (as good) or ``worse``.

    Only laps that were compared: what lies between two of them is not known.
    """
    out: dict[int, str] = {}
    for option in alternatives:
        plan = option["plan"][0] if option["plan"] else []
        if not plan:
            continue
        kind = "best" if option["rank"] == 1 else "tie" if option["detail"].get("tie") else "worse"
        out.setdefault(int(plan[0][0]), kind)
    return dict(sorted(out.items()))


def box_now(alternatives: Sequence[Mapping[str, Any]]) -> tuple[str, str] | None:
    """Tyre and place after the stop of the best plan that stops at once, if one was kept."""
    for option in alternatives:
        if str(option["action"]).startswith("pit now") and option["plan"]:
            place = option["detail"].get("position_after_stop")
            return str(option["plan"][0][0][1]), w.known(place, "about P{:.0f}")
    return None


# Drawing --------------------------------------------------------------------------------------


def _draw(html: str) -> None:
    st.markdown(f'<div class="pw">{html}</div>', unsafe_allow_html=True)


def _row(what: str, value: str) -> str:
    return f'<div class="pw-row"><span>{escape(what)}</span><span>{escape(value)}</span></div>'


def tyre(compound: str | None) -> str:
    """A tyre's letter in its colour, with its name for whoever cannot see it."""
    if compound is None:
        return f'<span title="tyre not known">{w.NOT_KNOWN}</span>'
    letter, colour = _TYRES.get(compound, (compound[:1].upper(), "#9a9a9a"))
    return (
        f'<span class="pw-tyre" style="border-color:{colour}" title="{escape(compound)}"'
        f' aria-label="{escape(compound)}">{escape(letter)}</span>'
    )


def badge(label: DataLabel) -> None:
    """The label of the data in one line. Drawn before anything else."""
    ground, ink = LABEL_COLOURS.get(label.kind, ("#5c5c5c", "#ffffff"))
    title = label.kind.value + (" · HYPOTHETICAL" if label.hypothetical else "")
    parts = [label.text]
    if label.as_of is not None:
        parts.append(f"{label.as_of:%d %B %Y}")
    _draw(
        f'<span role="status"><span style="background:{ground};color:{ink};padding:.12rem .55rem;'
        f'border-radius:.3rem;font-size:.8rem"><strong>{escape(title)}</strong></span>'
        f' <span class="pw-soft">{escape(" · ".join(parts))}</span></span>'
    )


def bar(race: str, board: Mapping[str, Any], who: str) -> None:
    """Race, lap, flag, weather and race time in one line."""
    weather, status = board["weather"], board["track_status"]
    colour, sign = _FLAGS.get(status, ("currentColor", "○"))
    flag = w.STATUS.get(status, status)
    lap, total = driven_lap(board), total_laps(board)
    rain = {True: "Rain", False: "Dry", None: "Rain not known"}[weather["rainfall"]]
    clock = w.clock(board["playback"].get("clock_utc") or board["race_time_utc"])
    _draw(
        f'<div class="pw-bar"><span style="font-size:1.05rem">{escape(race)}</span>'
        f"<b>Lap {lap}{f' / {total}' if total else ''}</b>"
        f'<span><span style="color:{colour}">{sign}</span> Track: {escape(flag)}</span>'
        f"<span>{rain}, track {w.known(weather['track_temp_c'], '{:.0f} °C')}</span>"
        f"<span>{clock} UTC</span>"
        f'<span class="pw-soft">{escape(who)}</span></div>'
    )


def tower(board: Mapping[str, Any], ours: Sequence[str], names: w.Names) -> None:
    """The running order."""
    rows = []
    for car in board["cars"]:
        out, driver = car["retired"], car["driver_id"]
        tags = "".join(f'<span class="pw-tag">{escape(t)}</span>' for t in _tags(car))
        style = "pw-ours" if driver in ours else "pw-out" if out else ""
        cells = [
            w.known(None if out else car["position"]),
            f'<span title="{escape(names.full(driver))}, {escape(names.team(driver))}">'
            f"{escape(names.short(driver))}</span>{tags}",
            w.NOT_KNOWN if out else w.gap(car["gap_to_leader_ms"], car["laps_down"]),
            w.NOT_KNOWN if out else w.gap(car["interval_ahead_ms"]),
            f"{tyre(car['compound'])} {w.known(car['tyre_age_laps'])}",
            str(car["stops"]),
            w.lap_time(car["last_lap_ms"]),
        ]
        rows.append(f'<tr class="{style}">' + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
    heads = ("", "Car", "Gap", "Ahead", "Tyre, age", "Stops", "Last lap")
    head = "".join(f"<th>{h}</th>" for h in heads)
    _draw(
        f'<table class="pw-tower"><thead><tr>{head}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table>"
    )
    if board["lap"] == 0:
        st.caption("Places and gaps appear when the cars end lap 1.")
    else:
        st.caption(
            "Gap to the leader and to the car ahead, at each car's last crossing of the line."
            f" {w.NOT_KNOWN} means not known."
        )


def _tags(car: Mapping[str, Any]) -> list[str]:
    if car["retired"]:
        return ["out"]
    tags = ["pit"] if car["in_pit_lane"] else []
    for penalty in car["penalties"]:
        if not penalty["served"]:
            tags.append(f"+{penalty['seconds']} s" if penalty["seconds"] else "penalty")
    return tags


def our_car(car: Mapping[str, Any] | None, name: str) -> None:
    """Place, tyres and last lap of our car in one line."""
    if car is None:
        return
    place = "out of the race" if car["retired"] else w.known(car["position"], "P{}")
    age = w.known(car["tyre_age_laps"], "{} laps old")
    _draw(
        f"<b>{escape(name)}</b> &nbsp;{escape(place)} &nbsp;{tyre(car['compound'])}"
        f' <span class="pw-soft">{escape(age)} · last lap {w.lap_time(car["last_lap_ms"])}'
        f" · stops: {car['stops']}</span>"
    )


def pit_call(found: Mapping[str, Any], board: Mapping[str, Any], lap: int, names: w.Names) -> None:
    """The advice in force, or why there is none.

    Args:
        found: One subject's advice.
        board: The race.
        lap: The lap our car is on.
        names: Names of the cars.
    """
    advice = found["advice"]
    if advice is None:
        if board["calculating"]:
            _draw('<div class="pw-call">Calculating …</div>')
            st.text("APEX is comparing the plans for this moment.")
        else:
            over = str(found["no_advice_because"]).startswith("expired: the session is over")
            _draw(f'<div class="pw-call">{"Run ended" if over else "No call now"}</div>')
            early = all((car_of(board, d) or {"laps": 1})["laps"] == 0 for d in found["drivers"])
            why = found["no_advice_because"] or "no reason given"
            why = no_call(why) or names.text(why)
            st.text("The first call comes at the end of lap 1." if early else why)
        return
    options, action = advice["alternatives"], str(advice["action"])
    if len(found["drivers"]) > 1:
        for part in action.split("; "):
            _draw(f'<div class="pw-next"><b>{escape(names.text(part))}</b></div>')
    else:
        what, then = call(action, options[0]["plan"][0] if options else [], lap)
        _draw(
            f'<div class="pw-call">{escape(names.text(what))}</div>'
            f'<div class="pw-next">{escape(then)}</div>'
        )
        _laps(pit_laps(options), lap, total_laps(board))
    _draw("".join(_row(*r) for r in call_rows(found, board, names)))
    # The first two reasons repeat what the rows above say.
    more = "".join(f"<li>{escape(names.text(r))}</li>" for r in advice["reasons"][2:5])
    if more:
        _draw(f"<ul>{more}</ul>")


def call_rows(
    found: Mapping[str, Any], board: Mapping[str, Any], names: w.Names
) -> list[tuple[str, str]]:
    """The numbers under a call; what is not known is left out or said."""
    advice = found["advice"]
    options, benefit = advice["alternatives"], advice["benefit"]
    one, rows = len(found["drivers"]) == 1, []
    if one and options:
        best = options[0]
        low, high = best["detail"].get("p10"), best["detail"].get("p90")
        spread = "" if low is None else f" (8 in 10: P{low:.0f} to P{high:.0f})"
        rows.append(("Expected finish", f"P{best['position']:.1f}{spread}"))
        now = box_now(options)
        if now is not None:
            rows.append(("If you box now", f"back out {now[1]}, on {now[0]}"))
        else:
            rows.append(("If you box now", "not among the best plans"))
    risk = advice["risk"] or {}
    if one and risk.get("stop_loss_s") is not None:
        rows.append(("Time a stop costs", f"{risk['stop_loss_s']:.1f} s"))
    if benefit is not None:
        against = names.text(str(benefit["against"]))
        sure = "clear" if benefit["clear"] else "a close call"
        rows.append((f"Gain over: {against}", f"{benefit['points']:+.1f} points, {sure}"))
    left = w.seconds_until(found["act_by"], board["race_time_utc"])
    if left is not None:
        rows.append(("Decide within", f"{max(0.0, left):.0f} s"))
    rows.append(("Made at the end of lap", str(advice["lap"])))
    return rows


def what_if(found: Mapping[str, Any], names: w.Names) -> None:
    """The user's stop next to APEX's plan, both simulated."""
    yours, best = found["asked"], found["recommended"]

    def finishes(option: Mapping[str, Any]) -> str:
        if option.get("p10") is None:
            return w.NOT_KNOWN
        return f"P{option['p10']:.0f} to P{option['p90']:.0f}"

    rows = [
        ("Stops", w.plan(yours["plan"]), w.plan(best["plan"])),
        ("Expected finish", f"P{yours['position']:.1f}", f"P{best['position']:.1f}"),
        ("8 in 10 finishes", finishes(yours), finishes(best)),
        ("Expected points", f"{yours['points']:.1f}", f"{best['points']:.1f}"),
    ]
    body = "".join("<tr>" + "".join(f"<td>{escape(c)}</td>" for c in r) + "</tr>" for r in rows)
    _draw(
        f"<div>{escape(names.full(found['driver_id']))}, asked at the end of lap"
        f' {found["lap"]}</div><table class="pw-vs"><thead><tr><th></th><th>Your stop</th>'
        f"<th>APEX's plan</th></tr></thead><tbody>{body}</tbody></table>"
    )
    ghost = found.get("ghost") or {}
    if ghost.get("effect"):
        st.text(verdict(ghost["effect"]))
    if found["breaks_rule"]:
        st.warning("Your plan never uses a second dry tyre: disqualification.")
    for text in ghost.get("warnings", []):
        if not text.startswith("breaks the two-compound rule"):
            st.text(names.text(text))


def verdict(effect: Mapping[str, Any]) -> str:
    """What the user's stop would do to the finish, in one sentence."""
    places = effect["places_gained"]["mean"]
    if places is None:
        change = "The change in places is not known"
    elif abs(places) < 0.05:
        change = "No difference on average"
    else:
        change = f"About {abs(places):.1f} places {'gained' if places > 0 else 'lost'} on average"
    return (
        f"{change}. In the simulated races your stop finishes ahead of APEX's plan in"
        f" {effect['p_ghost_ahead']:.0%}, level in {effect['p_same']:.0%} and behind in"
        f" {effect['p_ghost_behind']:.0%}."
    )


def _laps(found: Mapping[int, str], lap: int, total: int | None) -> None:
    """The compared pit laps on a line from now to the flag."""
    if not found:
        return
    end = max(total or 0, *found, lap + 1)
    first = min(lap, *found)
    marks = "".join(
        f'<i class="pw-{kind}" style="left:{100 * (at - first) / max(1, end - first):.1f}%"'
        f' title="lap {at}: {_KINDS[kind]}"></i>'
        for at, kind in found.items()
    )
    best = next((str(at) for at, kind in found.items() if kind == "best"), None)
    ties = ", ".join(str(at) for at, kind in found.items() if kind == "tie")
    said = f"best lap {best}" if best else ""
    if ties:
        said += (", " if said else "") + f"just as good: {ties}"
    _draw(
        f'<div class="pw-soft">Pit window: {said}</div>'
        f'<div class="pw-laps" role="img" aria-label="Pit window: {said}">{marks}</div>'
        f'<div class="pw-ends"><span>Lap {first}</span><span>Lap {end}</span></div>'
    )


_KINDS = {"best": "best", "tie": "just as good", "worse": "compared, less good"}


def around(
    board: Mapping[str, Any], advice: Mapping[str, Any] | None, driver: str, names: w.Names
) -> None:
    """The cars ahead of and behind ours: what is seen, and what is predicted."""
    ahead, behind = neighbours(board, driver)
    ours = car_of(board, driver)
    profiles = {c["driver_id"]: c for c in (advice["competitors"] if advice else ())}
    if ahead is None and behind is None:
        st.text("Not known before the cars end lap 1.")
        return
    for side, car in (("Ahead", ahead), ("Behind", behind)):
        if car is None:
            _draw(f"<b>{side}:</b> nobody")
            continue
        gap = (
            (ours or {}).get("interval_ahead_ms") if side == "Ahead" else car["interval_ahead_ms"]
        )
        apart = w.known(None if gap is None else gap / 1000, "{:.1f} s")
        age = w.known(car["tyre_age_laps"], "{} laps old")
        rows = [
            f'<div style="margin-top:.35rem"><b>{side}: {escape(names.full(car["driver_id"]))}</b>'
            f"</div>",
            _row("Gap", apart),
            f'<div class="pw-row"><span>Tyre</span>'
            f"<span>{tyre(car['compound'])} {age}</span></div>",
        ]
        profile = profiles.get(car["driver_id"])
        if profile is not None:
            rows += [_row(*r) for r in rival_rows(profile, side == "Ahead")]
        _draw("".join(rows))
    if advice is not None:
        st.caption(f"Pace, stops and undercuts are APEX's estimates from lap {advice['lap']}.")


def rival_rows(profile: Mapping[str, Any], ahead: bool) -> list[tuple[str, str]]:
    """What APEX makes of a rival."""
    pace = profile["inferences"]["pace_vs_focus_s"]
    guess = profile["predictions"]
    rows = []
    if pace is not None:
        rows.append(("Pace", f"{abs(pace):.2f} s a lap {'slower' if pace > 0 else 'faster'}"))
    if guess["next_stop_lap"] is not None:
        span = guess["next_stop_range"]
        around_it = f" ({span[0]} to {span[1]})" if span else ""
        rows.append(("Will probably stop", f"lap {guess['next_stop_lap']}{around_it}"))
    chance = guess["we_undercut"] if ahead else guess["it_undercuts"]
    title = "You undercut it" if ahead else "It undercuts you"
    rows.append((title, w.known(chance, "{:.0%} chance") if chance is not None else "not known"))
    return rows


def messages(found: Sequence[Mapping[str, Any]], count: int = 5) -> None:
    """The latest messages of race control."""
    if not found:
        st.text("No messages yet.")
        return
    lines = "".join(
        f'<div class="pw-row" style="justify-content:flex-start"><span class="pw-soft">'
        f"{w.clock(m['time_utc'])[:5]}</span>"
        f'<span style="text-align:left;font-weight:400">{escape(m["message"])}</span></div>'
        for m in found[:count]
    )
    _draw(lines)


__all__ = [
    "LABEL_COLOURS",
    "STYLE",
    "around",
    "badge",
    "bar",
    "box_now",
    "call",
    "call_rows",
    "car_of",
    "driven_lap",
    "messages",
    "neighbours",
    "no_call",
    "our_car",
    "pit_call",
    "pit_laps",
    "rival_rows",
    "total_laps",
    "tower",
    "tyre",
    "verdict",
    "what_if",
]
