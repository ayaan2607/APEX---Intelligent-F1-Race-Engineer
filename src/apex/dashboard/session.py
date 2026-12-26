"""What one visitor of the dashboard keeps: the connection, names, and the run they watch."""

from __future__ import annotations

from typing import Any

import streamlit as st

from apex.dashboard import wording as w
from apex.dashboard.client import ApiClient, ApiError, connect

GOING_ON = ("running", "starting")


def api() -> ApiClient:
    """One connection per visitor."""
    if "api" not in st.session_state:
        st.session_state.api = connect()
    client: ApiClient = st.session_state.api
    return client


def event_of(session_id: str) -> str:
    """The race of a session."""
    return session_id.rsplit("-", 1)[0]


def names_of(session_id: str) -> w.Names:
    """The names of the cars, read once per race."""
    event_id = event_of(session_id)
    kept: dict[str, w.Names] = st.session_state.setdefault("names", {})
    if event_id not in kept:
        try:
            kept[event_id] = w.Names(api().get(f"/races/{event_id}").not_shown()["entries"])
        except ApiError:
            return w.Names()
    return kept[event_id]


def race_names() -> dict[str, str]:
    """``2024 Chinese Grand Prix`` for every stored race, newest first."""
    if "races" not in st.session_state:
        races = api().get("/races").not_shown()
        st.session_state.races = {r["event_id"]: f"{r['season']} {r['name']}" for r in races}
    found: dict[str, str] = st.session_state.races
    return found


def race_name(session_id: str) -> str:
    """The race of a session in words."""
    event_id = event_of(session_id)
    return race_names().get(event_id, event_id)


def watch(run_id: str | None) -> None:
    """Show this run on the race screen from now on; ``None``: choose a race.

    The address keeps it, so that reloading the page does not lose it.
    """
    st.session_state.watched = run_id
    for key in ("note", "pending", "what_if", "what_if_note", "lap_seen", "speed_seen", "details"):
        st.session_state.pop(key, None)
    if run_id is None:
        st.query_params.pop("run", None)
    else:
        st.query_params["run"] = run_id


def watched() -> str | None:
    """The run this visitor started or chose; never one somebody else has just started."""
    if "watched" not in st.session_state:
        st.session_state.watched = st.query_params.get("run")
    found: str | None = st.session_state.watched
    return found


def active_run() -> dict[str, Any] | None:
    """The run going on, whoever started it."""
    run_id = api().get("/health").not_shown()["active_run"]
    if run_id is None:
        return None
    found: dict[str, Any] = api().get(f"/runs/{run_id}").not_shown()["run"]
    return found


__all__ = [
    "GOING_ON",
    "active_run",
    "api",
    "event_of",
    "names_of",
    "race_name",
    "race_names",
    "watch",
    "watched",
]
