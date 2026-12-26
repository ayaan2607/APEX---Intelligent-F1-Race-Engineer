"""The Race page: choose a race, then watch and control it on one screen.

The controls belong to whoever uses them. A control changes only when its user or the run
changes it, a click is never lost silently, and only "End run" ends a run.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

import streamlit as st

from apex.dashboard import pit_wall, views
from apex.dashboard import wording as w
from apex.dashboard.client import Answer, ApiError, RefusedError
from apex.dashboard.session import (
    GOING_ON,
    active_run,
    api,
    names_of,
    race_name,
    race_names,
    watch,
    watched,
)

EVERY_S = 1.0
WAIT_S = 1.0
"""An order not carried out within this time is waiting for a calculation; the page says so."""
MOVE_WAIT_S = 6.0
WHAT_IF_WAIT_S = 30.0
SPEEDS: dict[str, float | None] = {
    "1x": 1.0,
    "2x": 2.0,
    "5x": 5.0,
    "10x": 10.0,
    "30x": 30.0,
    "Max": None,
}
FAULTS = {
    "none": "clean",
    "late and doubled messages": "delayed",
    "lost messages": "lost",
    "connection down for five minutes": "outage",
    "joining 45 minutes late": "joined",
    "records missing at the source": "gone",
}
TYRES = ("soft", "medium", "hard")
DETAILS = ("Full reasons", "All rivals", "Earlier calls")


def race_page() -> None:
    """The run being watched, or the choice of a race."""
    run_id = watched()
    if run_id is not None:
        try:
            run = api().get(f"/runs/{run_id}").not_shown()["run"]
        except RefusedError:  # an old address: there is no such run
            watch(None)
        else:
            _screen(run_id, run)
            return
    _choose()


# Choosing a race ------------------------------------------------------------------------------


def _choose() -> None:
    st.title("Choose a race")
    _somebody_elses()
    races = race_names()
    if not races:
        st.info("No races are stored.")
        return
    kept: dict[str, Any] = st.session_state.setdefault("choice", {})
    seasons = sorted({e[:4] for e in races}, reverse=True)
    one, two, three = st.columns([1, 2, 2])
    season = one.selectbox("Season", seasons, index=_index(seasons, kept.get("season")))
    events = sorted(e for e in races if e[:4] == season)
    event_id = two.selectbox(
        "Race",
        events,
        index=_index(events, kept.get("event_id")),
        format_func=lambda e: f"{int(e[5:])}. {races[e][5:]}",
    )
    entries = api().get(f"/races/{event_id}").not_shown()["entries"]
    names = w.Names(entries)
    cars = [e["driver_id"] for e in sorted(entries, key=lambda e: (e["team"], e["name"]))]
    driver = three.selectbox(
        "Your driver",
        cars,
        index=_index(cars, kept.get("driver")),
        format_func=lambda d: f"{names.full(d)} · {names.team(d)}",
    )
    body: dict[str, Any] = {
        "kind": "replay",
        "event_id": event_id,
        "driver_id": driver,
        "speed": 1.0,
        **_more_options(entries),
    }
    if st.button("Start at lights out" if "start_lap" not in body else "Start", type="primary"):
        st.session_state.choice = {"season": season, "event_id": event_id, "driver": driver}
        _start(body)
    st.caption("You can pause, jump to any lap and change the speed at any time.")


def _index(options: list[str], wanted: str | None) -> int:
    return options.index(wanted) if wanted in options else 0


def _more_options(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Changes to the usual start: this driver, lap 1, real time."""
    out: dict[str, Any] = {}
    teams = {e["team_id"]: e["team"] for e in entries}
    with st.expander("More options"):
        way = st.radio("How", ["Replay", "Simulated live feed"], horizontal=True)
        kind = st.radio("Advise", ["Your driver", "A team", "Nobody"], horizontal=True)
        if kind != "Your driver":
            out["driver_id"] = None
        if kind == "A team":
            out["team_id"] = st.selectbox("Team", list(teams), format_func=lambda t: teams[t])
        out["speed"] = SPEEDS[st.selectbox("Speed at the start", list(SPEEDS))]
        if way == "Replay":
            first = int(st.number_input("Start at lap", 1, 100, 1))
            if first > 1:
                out["start_lap"] = first
        else:
            st.caption(
                "Sends the race through live mode, with an hour before the start, as a real"
                " feed does. It cannot be paused or moved."
            )
            out["kind"] = "simulated"
            out["fault"] = FAULTS[st.selectbox("What goes wrong", list(FAULTS))]
    return out


def _start(body: Mapping[str, Any]) -> None:
    try:
        started = api().post("/runs", dict(body)).not_shown()
    except ApiError as error:
        st.error(f"Not started: {error}.")
        return
    watch(started["run_id"])
    st.rerun()


def _somebody_elses() -> None:
    """Tell of a run going on that was not started here, instead of showing it as one's own."""
    run = active_run()
    if run is None:
        return
    with st.container(border=True):
        st.markdown("**A run is already going on**")
        started = run["started_at"][11:16]
        st.text(
            f"{race_name(run['session_id'])}, {run['label']['kind']}, started {started} UTC."
            " Only one can go on at a time."
        )
        with st.container(horizontal=True):
            st.button("Watch it", on_click=watch, args=(run["run_id"],))
            if run["can_be_controlled"]:
                st.button("End it", on_click=_end, args=(run["run_id"],))


# Orders ---------------------------------------------------------------------------------------


def _order(
    run_id: str, do: str, value: Any = None, doing: str = "", wait_s: float = WAIT_S
) -> None:
    """Give an order from a click. What came of it is said under the controls."""
    st.session_state.pop("note", None)
    st.session_state.pop("pending", None)
    body = {"do": do, "value": value, "wait_s": wait_s}
    try:
        done = api().post(f"/runs/{run_id}/commands", body, wait_s + 5).not_shown()["done"]
    except ApiError as error:
        st.session_state.note = f"Not done: {error}."
        st.session_state.pop("lap_seen", None)  # the controls go back to what is so
        st.session_state.pop("speed_seen", None)
        return
    if not done:
        st.session_state.pending = (doing, time.monotonic())


def _go_to(run_id: str, lap: int) -> None:
    """Go to the beginning of a lap."""
    _forget_what_if()
    _order(run_id, "lap", lap - 1, f"Going to lap {lap}", MOVE_WAIT_S)


def _forget_what_if() -> None:
    st.session_state.pop("what_if", None)
    st.session_state.pop("what_if_note", None)


def _slid(run_id: str, key: str) -> None:
    lap = int(st.session_state[key])
    if _moved("lap", key, (run_id, lap)):
        _go_to(run_id, lap)


def _sped(run_id: str, key: str) -> None:
    name = st.session_state[key]
    if name is not None and _moved("speed", key, (run_id, name)):
        _order(run_id, "speed", SPEEDS[name], f"Changing the speed to {name}")


def _end(run_id: str) -> None:
    _order(run_id, "stop", None, "Ending the run", MOVE_WAIT_S)


def _controls(run_id: str, board: Mapping[str, Any]) -> None:
    playback = board["playback"]
    with st.container(horizontal=True, vertical_alignment="center", key="controls"):
        if playback["can_pause"]:
            _playback(run_id, board)
        else:
            st.text("A live feed cannot be paused or moved.")
        with st.popover("End run"):
            st.text("End this run? Its calls stay under History.")
            st.button("Yes, end it", on_click=_end, args=(run_id,), type="primary")
    pending, note = st.session_state.get("pending"), st.session_state.get("note")
    if pending is not None:
        if board["calculating"] or time.monotonic() - pending[1] < 1.5 * EVERY_S:
            st.info(f"{pending[0]}: as soon as the calculation going on has ended.")
        else:
            st.session_state.pop("pending")
    if note is not None:
        st.warning(note)


def _fresh(name: str, shown: object) -> str:
    """A new key for a control whenever what it shows has changed in the race.

    A browser that has not drawn the new position yet sends the old one along with the next
    click. Under the same key that would count as moving the control, and undo the click.
    """
    if st.session_state.get(f"{name}_seen") != shown:
        st.session_state[f"{name}_seen"] = shown
        st.session_state[f"{name}_turn"] = st.session_state.get(f"{name}_turn", 0) + 1
    return f"{name}_at_{st.session_state[f'{name}_turn']}"


def _moved(name: str, key: str, wanted: object) -> bool:
    """Whether a control was moved by hand: the one on the screen, away from what it showed.

    The browser also reports controls that have just been replaced, as if they were moved.
    """
    current = f"{name}_at_{st.session_state.get(f'{name}_turn')}"
    return key == current and st.session_state.get(f"{name}_seen") != wanted


def _playback(run_id: str, board: Mapping[str, Any]) -> None:
    playback, lap = board["playback"], pit_wall.driven_lap(board)
    last = pit_wall.total_laps(board) or 100
    if playback["status"] == "paused":
        st.button(
            "Play", icon=":material/play_arrow:", type="primary", on_click=_order,
            args=(run_id, "resume", None, "Playing"), key="play",
        )  # fmt: skip
    else:
        st.button(
            "Pause", icon=":material/pause:", type="primary", on_click=_order,
            args=(run_id, "pause", None, "Pausing"), key="play",
        )  # fmt: skip
    speed = next((n for n, s in SPEEDS.items() if s == playback["speed"]), None)
    lap_key, speed_key = _fresh("lap", (run_id, lap)), _fresh("speed", (run_id, speed))
    st.button(
        "\N{MINUS SIGN} 1 lap", on_click=_go_to, args=(run_id, max(1, lap - 1)), disabled=lap <= 1
    )
    st.button("+ 1 lap", on_click=_go_to, args=(run_id, min(last, lap + 1)), disabled=lap >= last)
    st.slider(
        "Lap", 1, max(2, last), lap, key=lap_key, on_change=_slid, args=(run_id, lap_key),
        label_visibility="collapsed", width="stretch",
    )  # fmt: skip
    st.segmented_control(
        "Speed", list(SPEEDS), default=speed, key=speed_key, on_change=_sped,
        args=(run_id, speed_key), label_visibility="collapsed", required=speed is not None,
    )  # fmt: skip


# The screen -----------------------------------------------------------------------------------


def _screen(run_id: str, run: Mapping[str, Any]) -> None:
    going_on = run["state"] in GOING_ON
    names, race = names_of(run["session_id"]), race_name(run["session_id"])

    @st.fragment(run_every=EVERY_S if going_on else None)
    def part() -> None:
        try:
            answer = api().get(f"/runs/{run_id}")
        except ApiError as error:
            st.error(f"Nothing is shown: {error}.")
            return
        with st.container(key="bar"):
            found = answer.shown(pit_wall.badge)
            board, now = found["board"], found["run"]
            if going_on and now["state"] not in GOING_ON:
                st.rerun()
            if board is not None:
                pit_wall.bar(race, board, _who(board, names))
                if going_on and now["can_be_controlled"]:
                    _controls(run_id, board)
        views.run_notice(now, found)
        if board is not None:
            _wall(run_id, board, names, going_on and now["can_be_controlled"])

    part()
    if not going_on:
        _afterwards(run)


def _who(board: Mapping[str, Any], names: w.Names) -> str:
    cars = [names.full(d) for a in board["advice"] for d in a["drivers"]]
    return f"You engineer {' and '.join(cars)}" if cars else "Watching, nobody is advised"


def _wall(run_id: str, board: Mapping[str, Any], names: w.Names, ours_to_ask: bool) -> None:
    advised = board["advice"]
    ours = [d for a in advised for d in a["drivers"]]
    if not ours:
        left, right = st.columns([3, 2])
    else:
        left, middle, right = st.columns([5, 5, 4])
        with middle:
            _call_panel(run_id, board, names, ours_to_ask)
    with left, st.container(border=True):
        st.markdown("**Running order**")
        pit_wall.tower(board, ours, names)
    with right:
        found = [a for one in advised for a in one["alerts"]]
        if found:
            views.alerts(found, names)
        for one in advised:
            for driver in one["drivers"]:
                with st.container(border=True):
                    st.markdown(f"**Cars around {names.full(driver)}**")
                    pit_wall.around(board, one["advice"], driver, names)
        with st.container(border=True):
            st.markdown("**Race control**")
            pit_wall.messages(board["race_control"])
        views.data_problems(board["data_problems"])
    if ours:
        _details(run_id, advised[0]["advice"], names)


def _call_panel(run_id: str, board: Mapping[str, Any], names: w.Names, ours_to_ask: bool) -> None:
    for one in board["advice"]:
        with st.container(border=True):
            cars = [pit_wall.car_of(board, d) for d in one["drivers"]]
            for driver, car in zip(one["drivers"], cars, strict=True):
                pit_wall.our_car(car, names.full(driver))
            lap = max((c["laps"] for c in cars if c is not None), default=0) + 1
            if board["calculating"] and one["advice"] is not None:
                st.caption("Calculating a new call; this one is from before.")
            pit_wall.pit_call(one, board, lap, names)
    alone = len(board["advice"]) == 1 and len(board["advice"][0]["drivers"]) == 1
    if ours_to_ask and alone:
        with st.container(border=True):
            why = None if board["calculating"] else board["advice"][0]["no_advice_because"]
            _your_call(run_id, lap, pit_wall.total_laps(board), names, pit_wall.no_call(why))


def _your_call(
    run_id: str, lap: int, total: int | None, names: w.Names, blocked: str | None
) -> None:
    """Another stop, simulated next to APEX's plan, unless ``blocked`` says why not."""
    st.markdown("**Your call: what if?**")
    if lap < 2:
        st.text("Possible from the end of lap 1.")
        return
    if blocked is not None:
        st.text("Not possible now, for the same reason.")
        return
    when = st.segmented_control(
        "Stop", ["Box now", "Later"], default="Box now", key="when", required=True
    )
    at = lap
    if when == "Later":
        last = max(lap + 1, (total or 100) - 1)
        st.session_state.at_lap = min(last, max(lap + 1, st.session_state.get("at_lap", lap + 5)))
        at = int(st.number_input("At the end of lap", lap + 1, last, key="at_lap"))
    tyre = st.segmented_control(
        "Tyre", TYRES, default="hard", key="tyre", format_func=str.title, required=True
    )
    if st.button("What happens?"):
        _forget_what_if()
        body = {"do": "what_if", "value": f"{at}:{tyre}", "wait_s": WHAT_IF_WAIT_S}
        with st.spinner("Simulating your stop and APEX's plan"):
            try:
                answer = api().post(f"/runs/{run_id}/commands", body, WHAT_IF_WAIT_S + 5)
            except ApiError as error:
                st.session_state.what_if_note = f"Not simulated: {names.text(str(error))}."
            else:
                if answer.not_shown()["done"]:
                    st.session_state.what_if = answer
                else:
                    again = "APEX is still calculating. Try again in a moment."
                    st.session_state.what_if_note = again
    if "what_if_note" in st.session_state:
        st.warning(st.session_state.what_if_note)
    asked: Answer | None = st.session_state.get("what_if")
    if asked is not None:
        pit_wall.what_if(asked.shown(pit_wall.badge)["result"], names)
        st.button("Clear", on_click=_forget_what_if)


# Underneath -----------------------------------------------------------------------------------


def _details(run_id: str, advice: Mapping[str, Any] | None, names: w.Names) -> None:
    chosen = st.segmented_control("More about the call", DETAILS, key="details")
    if chosen == "Earlier calls":
        earlier_calls(run_id, names, "seen_call")
    elif chosen is not None and advice is None:
        st.text("There is no call in force. See the earlier calls.")
    elif chosen == "Full reasons":
        views.advice_in_full(advice, names)  # type: ignore[arg-type]
    elif chosen == "All rivals":
        for one in advice["competitors"]:  # type: ignore[index]
            views.rival(one, names)
        if not advice["competitors"]:  # type: ignore[index]
            st.text("No other car is close enough to matter.")


def earlier_calls(run_id: str, names: w.Names, key: str) -> None:
    """Every call of a run, newest first, and all that was behind the one chosen."""
    try:
        listed = api().get(f"/runs/{run_id}/advice")
    except ApiError as error:
        st.info(f"No calls to show: {error}.")
        return
    short = listed.shown(pit_wall.badge)
    if not short:
        st.info("This run has no calls yet.")
        return
    by_id = {a["recommendation_id"]: a for a in reversed(short)}

    def title(found: str) -> str:
        advice = by_id[found]
        text = names.text(advice["action"] or f"no call: {advice['withheld_reason']}")
        ended = advice["history"][-1]["status"].replace("_", " ") if advice["history"] else ""
        return f"Lap {advice['lap']}: {text}" + (f" ({ended})" if ended else "")

    chosen = st.selectbox("Call", list(by_id), format_func=title, key=key)
    views.advice_in_full(api().get(f"/runs/{run_id}/advice/{chosen}").shown(lambda _: None), names)
    st.markdown("**What became of it**")
    for step in by_id[chosen]["history"]:
        status = step["status"].replace("_", " ")
        st.text(f"{w.clock(step['at'])}  {status}: {names.text(step['reason'])}")
    if not by_id[chosen]["history"]:
        st.text("No history was stored for this run.")


def _afterwards(run: Mapping[str, Any]) -> None:
    """What to do when a run has ended: nobody is sent away from it."""
    with st.container(horizontal=True):
        request = run["request"] or {}
        if run["mode"] in ("replay", "simulated") and request.get("event_id"):
            known = ("event_id", "driver_id", "team_id", "from_lap", "to_lap", "start_lap",
                     "speed", "fault", "seed")  # fmt: skip
            again = {k: request[k] for k in known if k in request}
            if st.button("Run it again", type="primary"):
                _start({"kind": run["mode"], **again})
        st.button("Choose another race", on_click=watch, args=(None,))


__all__ = ["DETAILS", "FAULTS", "SPEEDS", "earlier_calls", "race_page"]
