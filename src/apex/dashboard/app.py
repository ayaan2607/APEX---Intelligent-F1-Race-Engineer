"""The dashboard's pages (decision U5). Start it with ``python -m apex.dashboard``.

Every page shows one run. Its data is read from the API once a second while the run goes on,
and nothing is drawn before the label that came with it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import streamlit as st

from apex.dashboard import views
from apex.dashboard import wording as w
from apex.dashboard.client import Answer, ApiClient, ApiError, connect
from apex.domain.labels import DataLabel

EVERY_S = 1.0
GHOST_WAIT_S = 370.0
STYLE = """<style>
.stMainBlockContainer {padding-top: 2.5rem; max-width: 1500px}
[data-testid="stMetricValue"] {font-size: 1.25rem}
[data-testid="stMetricValue"] * {white-space: normal}
</style>"""
GOING_ON = ("running", "starting")
SPEEDS: dict[str, float | None] = {
    "1x (real time)": 1.0,
    "2x": 2.0,
    "5x": 5.0,
    "10x": 10.0,
    "30x": 30.0,
    "60x": 60.0,
    "as fast as possible": None,
}
FAULTS = {
    "none": "clean",
    "late and doubled messages": "delayed",
    "lost messages": "lost",
    "connection down for five minutes": "outage",
    "joining 45 minutes late": "joined",
    "records missing at the source": "gone",
}


def api() -> ApiClient:
    """One connection per visitor."""
    if "api" not in st.session_state:
        st.session_state.api = connect()
    client: ApiClient = st.session_state.api
    return client


def names_of(session_id: str) -> w.Names:
    """The names of the cars, read once per race."""
    event_id = session_id.rsplit("-", 1)[0]
    kept: dict[str, w.Names] = st.session_state.setdefault("names", {})
    if event_id not in kept:
        try:
            kept[event_id] = w.Names(api().get(f"/races/{event_id}").not_shown()["entries"])
        except ApiError:
            return w.Names()
    return kept[event_id]


def race_names() -> dict[str, str]:
    """``2024-05 Chinese Grand Prix`` for every stored race, newest first."""
    if "races" not in st.session_state:
        races = api().get("/races").not_shown()
        st.session_state.races = {r["event_id"]: f"{r['season']} {r['name']}" for r in races}
    found: dict[str, str] = st.session_state.races
    return found


def _run_title(run: dict[str, Any]) -> str:
    event_id = run["session_id"].rsplit("-", 1)[0]
    race = race_names().get(event_id, event_id)
    started = run["started_at"][:16].replace("T", " ")
    return f"{run['label']['kind']} · {race} · {run['state']} · started {started}"


def _runs() -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = api().get("/runs", limit=30).not_shown()
    return found


def choose_run() -> str | None:
    """The run to show: the one just started, or one chosen in the sidebar."""
    runs = {r["run_id"]: r for r in _runs()}
    if not runs:
        return None
    wanted = st.session_state.pop("just_started", None)
    if wanted in runs or st.session_state.get("run") not in runs:
        st.session_state.run = wanted if wanted in runs else next(iter(runs))
    chosen: str = st.sidebar.selectbox(
        "Run", list(runs), format_func=lambda r: _run_title(runs[r]), key="run"
    )
    return chosen


def follow(draw: Callable[[dict[str, Any]], None]) -> None:
    """Show the chosen run with ``draw`` and keep it up to date while it goes on."""
    run_id = choose_run()
    if run_id is None:
        st.info("There are no runs yet. Start one on the Replay page.")
        return
    going_on = api().get(f"/runs/{run_id}").not_shown()["run"]["state"] in GOING_ON

    @st.fragment(run_every=EVERY_S if going_on else None)
    def part() -> None:
        try:
            answer = api().get(f"/runs/{run_id}")
        except ApiError as error:
            st.error(f"Nothing is shown: {error}.")
            return
        found = answer.shown(views.banner)
        views.run_notice(found["run"], found)
        if going_on and found["run"]["state"] not in GOING_ON:
            st.rerun()
        draw(found)

    part()


# Pages ------------------------------------------------------------------------------------


def race_page() -> None:
    """The race now."""
    st.title("Race")

    def draw(found: dict[str, Any]) -> None:
        board = found["board"]
        if board is None:
            return
        names = names_of(board["session_id"])
        views.headline(board)
        left, right = st.columns([5, 3])
        with right:
            for one in board["advice"]:
                now = board["race_time_utc"]
                views.advice_card(one, board["calculating"], now, names)
            if not board["advice"]:
                st.info("Nobody is advised in this run.")
            st.markdown("**Alerts**")
            views.alerts([a for one in board["advice"] for a in one["alerts"]], names)
            views.data_problems(board["data_problems"])
            st.markdown("**Race control**")
            views.race_control(board["race_control"])
        with left:
            views.order_table(board, names)

    follow(draw)


def _in_force(board: dict[str, Any] | None) -> dict[str, Any] | None:
    if board is None or not board["advice"]:
        return None
    advice: dict[str, Any] | None = board["advice"][0]["advice"]
    return advice


def _last_advice(run_id: str) -> dict[str, Any] | None:
    try:
        listed = api().get(f"/runs/{run_id}/advice").not_shown()
        if not listed:
            return None
        last = listed[-1]["recommendation_id"]
        advice: dict[str, Any] = api().get(f"/runs/{run_id}/advice/{last}").not_shown()
    except ApiError:
        return None
    return advice


def why_page() -> None:
    """Everything behind a recommendation, the one in force or an earlier one."""
    st.title("Why")
    run_id = choose_run()
    if run_id is None:
        st.info("There is no advice yet. Start a run on the Replay page.")
        return
    try:
        listed: Answer = api().get(f"/runs/{run_id}/advice")
    except ApiError as error:
        st.info(f"No advice to show: {error}.")
        return
    short = listed.not_shown()
    if not short:
        listed.shown(views.banner)
        st.info("This run has no advice yet.")
        return
    label = st.empty()  # the label stays above everything, also above the choice

    def on_top(found: DataLabel) -> None:
        with label.container():
            views.banner(found)

    listed.shown(on_top)
    names = names_of(next(r for r in _runs() if r["run_id"] == run_id)["session_id"])
    newest_first = list(reversed(short))
    ids = [a["recommendation_id"] for a in newest_first]
    by_id = {a["recommendation_id"]: a for a in newest_first}

    def title(key: str) -> str:
        advice = by_id[key]
        text = names.text(advice["action"] or f"no advice: {advice['withheld_reason']}")
        ended = advice["history"][-1]["status"].replace("_", " ") if advice["history"] else ""
        return f"Lap {advice['lap']}: {text}" + (f" ({ended})" if ended else "")

    chosen = st.selectbox("Recommendation", ids, format_func=title)
    st.button("Look for newer advice")
    answer = api().get(f"/runs/{run_id}/advice/{chosen}")
    advice = answer.shown(on_top)
    views.advice_in_full(advice, names)
    st.markdown("**What became of it**")
    for step in by_id[chosen]["history"]:
        status = step["status"].replace("_", " ")
        st.text(f"{w.clock(step['at'])}  {status}: {names.text(step['reason'])}")
    if not by_id[chosen]["history"]:
        st.text("No history was stored for this run.")


def rivals_page() -> None:
    """The cars that matter to the decision in force."""
    st.title("Rivals")

    def draw(found: dict[str, Any]) -> None:
        advice = _in_force(found["board"])
        if advice is None:
            advice = _last_advice(found["run"]["run_id"])
            if advice is None:
                st.info("Rivals are shown with the advice; this run has none yet.")
                return
            st.info(f"No advice is in force. This is as it was on lap {advice['lap']}.")
        names = names_of(advice["session_id"])
        if not advice["competitors"]:
            st.text("No other car is close enough to matter.")
        for one in advice["competitors"]:
            views.rival(one, names)

    follow(draw)


def replay_page() -> None:
    """Start and control a run, and ask what if."""
    st.title("Replay")
    active = api().get("/health").not_shown()["active_run"]
    if active is None:
        _start_form()
    else:
        _controls(active)


def _start_form() -> None:
    st.text("Play a past race back, or send it through live mode as if it were live.")
    races = race_names()
    if not races:
        st.info("No races are stored.")
        return
    event_id = st.selectbox("Race", list(races), format_func=lambda e: races[e])
    entries = api().get(f"/races/{event_id}").not_shown()["entries"]
    names = w.Names(entries)
    teams = {e["team_id"]: e["team"] for e in entries}
    left, right = st.columns(2)
    with left:
        way = st.radio("How", ["Replay", "Simulated live feed"], horizontal=True)
        speed = st.selectbox("Speed", list(SPEEDS), index=3)
        fault = "none"
        if way != "Replay":
            fault = st.selectbox("What goes wrong", list(FAULTS))
    with right:
        kind = st.radio("Advise", ["One car", "A team", "Nobody"], horizontal=True)
        driver = team = None
        if kind == "One car":
            cars = [e["driver_id"] for e in entries]
            driver = st.selectbox("Driver", cars, format_func=names.full)
        elif kind == "A team":
            team = st.selectbox("Team", list(teams), format_func=lambda t: teams[t])
        first = st.number_input(
            "Start at lap" if way == "Replay" else "First lap with advice", 1, 100, 1
        )
    if way == "Replay":
        st.caption("A replay waits while advice is calculated: 3 to 10 seconds each time.")
    if st.button("Start", type="primary"):
        body = {
            "kind": "replay" if way == "Replay" else "simulated",
            "event_id": event_id,
            "driver_id": driver,
            "team_id": team,
            "from_lap": int(first),
            "speed": SPEEDS[speed],
            "fault": FAULTS[fault],
        }
        try:
            started = api().post("/runs", body).not_shown()
        except ApiError as error:
            st.error(f"Not started: {error}.")
            return
        st.session_state.just_started = started["run_id"]
        st.rerun()


def _order(run_id: str, do: str, value: Any = None) -> Answer | None:
    """Give a command; say so when it is not carried out."""
    try:
        answer = api().post(f"/runs/{run_id}/commands", {"do": do, "value": value})
    except ApiError as error:
        st.error(f"Not done: {error}.")
        return None
    if not answer.not_shown()["done"]:
        st.info("It will be done as soon as the calculation going on has ended.")
        return None
    return answer


def _controls(run_id: str) -> None:
    @st.fragment(run_every=EVERY_S)
    def progress() -> None:
        try:
            found = api().get(f"/runs/{run_id}").shown(views.banner)
        except ApiError as error:
            st.error(f"Nothing is shown: {error}.")
            return
        views.run_notice(found["run"], found)
        ready = found["run"]["can_be_controlled"] and found["board"] is not None
        if found["board"] is not None:
            views.headline(found["board"])
        now = (ready, found["run"]["state"] in GOING_ON)
        if st.session_state.get("controls") != (run_id, *now):
            st.session_state.controls = (run_id, *now)
            st.rerun()

    progress()
    found = api().get(f"/runs/{run_id}").not_shown()
    run, board = found["run"], found["board"]
    if not run["can_be_controlled"] or board is None:
        return
    playback = board["playback"]
    if playback["can_pause"]:
        one, two, three = st.columns(3)
        with one:
            if st.button("Pause", width="stretch"):
                _order(run_id, "pause")
            if st.button("Carry on", width="stretch"):
                _order(run_id, "resume")
        with two, st.form("speed"):
            speed = st.selectbox("Speed", list(SPEEDS), index=3)
            if st.form_submit_button("Set speed"):
                _order(run_id, "speed", SPEEDS[speed])
        with three, st.form("lap"):
            lap = st.number_input("Go to the end of lap", 0, 100, int(board["lap"]))
            if st.form_submit_button("Go"):
                _order(run_id, "lap", int(lap))
    else:
        st.text("A simulated live feed cannot be paused or moved, just as a real one.")
    if st.button("Stop this run"):
        _order(run_id, "stop")
        st.rerun()
    request = run["request"] or {}
    if request.get("driver_id"):
        _what_if(run_id, names_of(run["session_id"]))


def _what_if(run_id: str, names: w.Names) -> None:
    st.subheader("What if", anchor=False)
    st.text("Simulates another plan from this moment, next to the best one found.")
    with st.form("what_if"):
        plan = st.text_input("Stops, for example 25:hard or 25:hard,41:soft", "")
        if not st.form_submit_button("Simulate") or not plan:
            return
    answer = _order(run_id, "what_if", plan)
    if answer is not None:
        views.what_if(answer.shown(views.banner)["result"], names)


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
    "Why": why_page,
    "Rivals": rivals_page,
    "Replay": replay_page,
    "Ghost": ghost_page,
    "How good is it": results_page,
}


def main() -> None:
    """Draw the page chosen."""
    st.set_page_config(page_title="APEX", page_icon="🏁", layout="wide")
    st.html(STYLE)
    name = st.sidebar.radio("Page", list(PAGES), key="page")
    st.sidebar.caption(
        "APEX uses public timing data only. It knows no team's fuel loads, engine modes or plans."
    )
    try:
        PAGES[name]()
    except ApiError as error:
        st.error(f"Nothing is shown: {error}.")


if __name__ == "__main__":
    main()
