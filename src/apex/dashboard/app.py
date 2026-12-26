"""The dashboard's pages (decision U5). Start it with ``python -m apex.dashboard``.

The Race page is the race engineer's screen (:mod:`apex.dashboard.race_screen`). Nothing is
drawn on any page before the label that came with its data.
"""

from __future__ import annotations

from typing import Any

import streamlit as st

from apex.dashboard import pit_wall, views
from apex.dashboard import wording as w
from apex.dashboard.client import ApiError
from apex.dashboard.race_screen import earlier_calls, race_page
from apex.dashboard.session import api, names_of, race_name, race_names, watch

GHOST_WAIT_S = 370.0
STYLE = f"""<style>
.stMainBlockContainer {{padding-top: 1rem; max-width: 1600px}}
[data-testid="stMetricValue"] {{font-size: 1.25rem}}
[data-testid="stMetricValue"] * {{white-space: normal}}
{pit_wall.STYLE}</style>"""


# History --------------------------------------------------------------------------------------


def _run_title(run: dict[str, Any]) -> str:
    started = run["started_at"][:16].replace("T", " ")
    state = w.ENDED.get(run["state"], run["state"]).split(":")[0]
    return f"{race_name(run['session_id'])} · {run['label']['kind']} · {state} · {started} UTC"


def _open(run_id: str) -> None:
    watch(run_id)
    st.session_state.page = "Race"


def history_page() -> None:
    """Earlier runs and every call made in them."""
    st.title("History")
    runs = {r["run_id"]: r for r in api().get("/runs", limit=30).not_shown()}
    if not runs:
        st.info("There are no runs yet. Start one on the Race page.")
        return
    chosen = st.selectbox("Run", list(runs), format_func=lambda r: _run_title(runs[r]), key="run")
    st.button("Open it on the race screen", on_click=_open, args=(chosen,))
    earlier_calls(chosen, names_of(runs[chosen]["session_id"]), "history_call")


# (rivals' real stops, real safety cars): the ghost world. A comment, not a docstring: the
# page would show a bare string.
WORLDS = {
    (True, True): "hindsight",
    (False, False): "as_known_then",
    (False, True): "rivals_react",
    (True, False): "drawn_neutralisations",
}


def ghost_page() -> None:
    """Another pit plan for one car from a moment of a past race, simulated."""
    st.title("Ghost")
    st.text(
        "Pick a moment of a past race and a car, give it other stops, and see how the race"
        " would probably have gone. What happened really is shown next to two simulated"
        " races: one with the car's real stops (the baseline) and one with yours (the ghost)."
    )
    races = race_names()
    if not races:
        st.info("No races are stored.")
        return
    event_id = st.selectbox("Race", list(races), format_func=lambda e: races[e], key="ghost_race")
    names = names_of(f"{event_id}-R")
    new, stored = st.tabs(["New ghost", "Stored ghosts"])
    with new:
        _new_ghost(event_id, names)
    with stored:
        _stored_ghosts(event_id, names)
    compared = st.session_state.get("ghost_compared")
    if compared is not None and compared["branch"]["event_id"] == event_id:
        st.divider()
        st.info(
            "HYPOTHETICAL: simulated futures of a past race; none of them was run. Not stored."
        )
        views.comparison(compared, names)
    shown = st.session_state.get("ghost_shown")
    if shown is not None:
        st.divider()
        answer = api().get(f"/ghosts/{shown}")
        row = answer.shown(views.banner)
        if row["result"] is None:
            st.info("This ghost has not been calculated yet.")
        else:
            views.ghost(row["result"], names)


def _new_ghost(event_id: str, names: w.Names) -> None:
    lap = st.number_input("From the end of lap", 1, 100, 20, key="ghost_lap")
    try:
        moment = api().get(f"/races/{event_id}/laps/{int(lap)}")
    except ApiError as error:
        st.warning(f"No ghost can start here: {error}.")
        return
    found = moment.shown(views.banner)
    cars = {c["driver_id"]: c for c in found["cars"] if not c["in_pit"]}

    def car_name(driver: str) -> str:
        car = cars[driver]
        return (
            f"P{car['position']} {names.full(driver)}, {car['compound']}"
            f" {car['tyre_age']:.0f} laps old"
        )

    with st.form("ghost"):
        driver = st.selectbox("Car", list(cars), format_func=car_name)
        st.caption("Real stops after this lap, for each car, are in the table below the form.")
        how = st.radio(
            "What to change",
            ["stops", "rival"],
            format_func=lambda k: {
                "stops": "the car's stops",
                "rival": "stop against a rival (undercut or overcut)",
            }[k],
            horizontal=True,
        )
        plan = st.text_input(
            "Stops after this lap, for example 25:hard or 25:hard,41:soft (none: stay out;"
            " real: the real stops)",
            "real",
        )
        left, middle, right = st.columns(3)
        # Every car: inside a form the list cannot follow the car chosen above.
        rival = left.selectbox("Rival", list(cars), format_func=names.full)
        move = middle.radio("Move", ["undercut", "overcut"], horizontal=True)
        rival_laps = right.number_input("Laps before or after its stop", 1, 10, 1)
        with st.expander("If a safety car or VSC comes"):
            sc_on = st.checkbox("Stop under a new safety car or VSC")
            first, last, tyre = st.columns(3)
            sc_first = first.number_input("From lap", 1, 100, int(lap) + 1)
            sc_last = last.number_input("To lap", 1, 100, int(lap) + 10)
            sc_tyre = tyre.selectbox("Tyre", ["hard", "medium", "soft"])
            sc_extra = st.checkbox("As an extra stop (otherwise the next stop is made then)")
        with st.expander("Teammate"):
            team_on = st.checkbox("Change the teammate too")
            mate_plan = st.text_input(
                "Teammate's stops after this lap (real: its real stops)", "real"
            )
            order_lap = st.number_input("Team order from lap (0: none)", 0, 100, 0)
            order_for_mate = st.checkbox("The car lets its teammate by (otherwise the other way)")
            st.caption(
                "A team order is an assumption: the car letting the other by loses 0.5 s; there"
                " are no data on what it really costs."
            )
        rivals_real = st.radio(
            "Rivals' stops",
            [True, False],
            format_func=lambda real: "as they really stopped" if real else "drawn (stop policy)",
            horizontal=True,
        )
        neutral_real = st.radio(
            "Safety cars, VSCs and retirements",
            [True, False],
            format_func=lambda real: "as they really came" if real else "drawn",
            horizontal=True,
        )
        iterations = st.select_slider("Simulated races", [300, 1000, 3000], 1000)
        name = st.text_input("Name (optional)")
        go = st.form_submit_button("Simulate", type="primary")
    st.dataframe(
        [
            {
                "Position": c["position"],
                "Car": names.full(c["driver_id"]),
                "Tyre": f"{c['compound']} {c['tyre_age']:.0f} laps",
                "Stops so far": c["stops"],
                "Real stops after this lap": c["real_plan"],
            }
            for c in found["cars"]
        ],
        hide_index=True,
    )
    if not go or (how == "stops" and not plan):
        return
    world = WORLDS[(rivals_real, neutral_real)]
    body: dict[str, Any] = {
        "event_id": event_id,
        "lap": int(lap),
        "driver_id": driver,
        "plan": plan if how == "stops" else "real",
        "world": world,
        "iterations": int(iterations),
        "name": name,
    }
    if how == "rival" and rival:
        body["rival"] = {"rival": rival, "kind": move, "laps": int(rival_laps)}
    if sc_on:
        body["safety_car"] = {
            "first": int(sc_first),
            "last": int(sc_last),
            "compound": sc_tyre,
            "extra": sc_extra,
        }
    if team_on:
        body["team"] = {
            "plan": mate_plan or "real",
            "order_lap": int(order_lap) or None,
            "order_for_mate": order_for_mate,
        }
    with st.spinner("Simulating: the first ghost of a race takes up to a minute"):
        try:
            made = api().post("/ghosts", body, timeout_s=GHOST_WAIT_S).not_shown()
        except ApiError as error:
            st.error(f"Not simulated: {error}.")
            return
    for text in made.get("warnings", []):
        st.warning(text)
    st.session_state.ghost_shown = made["ghost_scenario_id"]


def _stored_ghosts(event_id: str, names: w.Names) -> None:
    found = api().get("/ghosts", event_id=event_id).not_shown()
    choices = views.ghost_list(found)
    if not choices:
        st.info("No ghost of this race is stored yet.")
        return
    chosen = st.selectbox("Ghost", list(choices), format_func=lambda g: choices[g])
    compared = st.multiselect(
        "Compare (2 to 4 ghosts of the same car, lap, world and number of races)",
        list(choices),
        format_func=lambda g: choices[g],
        max_selections=4,
    )
    if st.button("Compare", disabled=len(compared) < 2):
        with st.spinner("Simulating each plan, then again under changed assumptions"):
            try:
                st.session_state.ghost_compared = (
                    api()
                    .post("/ghosts/compare", {"scenario_ids": compared}, timeout_s=GHOST_WAIT_S)
                    .not_shown()
                )
            except ApiError as error:
                st.error(f"Not compared: {error}.")
    left, right = st.columns(2)
    if left.button("Show"):
        st.session_state.ghost_shown = chosen
    with right.popover("Change it"):
        st.caption("A change is stored as a new ghost; this one stays as it is.")
        plan = st.text_input("New stops", key="ghost_new_plan")
        if st.button("Simulate the change") and plan:
            body = {"plan": plan}
            try:
                made = (
                    api()
                    .post(f"/ghosts/{chosen}/revisions", body, timeout_s=GHOST_WAIT_S)
                    .not_shown()
                )
            except ApiError as error:
                st.error(f"Not simulated: {error}.")
                return
            st.session_state.ghost_shown = made["ghost_scenario_id"]


def results_page() -> None:
    """How good APEX was when it was measured."""
    st.title("How good is it")
    views.measured(api().get("/results").shown(views.banner))
    st.text(
        "Advice is judged in simulation: nobody knows how a race would have ended with another"
        " stop. No real live race has been followed yet."
    )


PAGES = {
    "Race": race_page,
    "Ghost": ghost_page,
    "History": history_page,
    "How good is it": results_page,
}


def main() -> None:
    """Draw the page chosen."""
    st.set_page_config(page_title="APEX", page_icon="🏁", layout="wide")
    st.html(STYLE)
    name = st.segmented_control(
        "Page", list(PAGES), key="page", default="Race", required=True,
        label_visibility="collapsed",
    )  # fmt: skip
    try:
        PAGES[name or "Race"]()
    except ApiError as error:
        st.error(f"Nothing is shown: {error}.")
    st.caption(
        "APEX uses public timing data only. It knows no team's fuel loads, engine modes or plans."
    )


if __name__ == "__main__":
    main()
