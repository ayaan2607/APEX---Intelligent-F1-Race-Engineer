"""The APEX API: stored runs, the picture of the run going on, and its controls.

It calculates nothing itself. Runs go on in processes of their own
(:mod:`apex.streaming.run_process`) and everything shown is read from the database, live runs
of the command line included. Every answer is :class:`~apex.api.envelope.Labelled`.

There is no login, so it must only be reachable from this computer: it listens on
``127.0.0.1``, answers only requests addressed to a known host name, and gives other web
pages no access.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from importlib.resources import files
from typing import Annotated, Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from apex import __version__
from apex.api import envelope as m
from apex.api import reads
from apex.core.clock import Clock, SystemClock
from apex.core.settings import Settings
from apex.domain.labels import DataLabel
from apex.ghost.follower import plan_from
from apex.ghost.scenario import (
    Interventions,
    NeutralStop,
    RivalMove,
    Scenario,
    TeamMove,
    parse_plan,
)
from apex.storage.db import assert_schema_current, create_engine_from_settings, head_revision
from apex.storage.repositories import ghosts as stored_ghosts
from apex.storage.repositories.live_advice import load_alerts
from apex.storage.repositories.run_boards import latest_runs, load_run
from apex.streaming.advised_run import RunRequest
from apex.streaming.ghost_following import SWITCHED_OFF
from apex.streaming.ghost_jobs import GhostJobs, WorkerStoppedError
from apex.streaming.labels import historical, label_of_run, run_state, system
from apex.streaming.run_process import BusyError, NotRunningError, RunKeeper, Started

LOOK_EVERY_S = 0.5
"""A WebSocket looks for news this often, and repeats itself after :data:`REPEAT_S`."""
REPEAT_S = 2.0
EACH_LABELLED = "a list of runs; each has a label of its own"


def measured_results() -> list[m.Measured]:
    """The results of the evaluations, missed targets included."""
    text = files("apex.api").joinpath("measured_results.json").read_text(encoding="utf-8")
    return [m.Measured(**row) for row in json.loads(text)]


def create_app(
    settings: Settings,
    engine: Engine | None = None,
    keeper: RunKeeper | None = None,
    clock: Clock | None = None,
    ghosts: GhostJobs | None = None,
) -> FastAPI:
    """The API for one database.

    Args:
        settings: Settings.
        engine: Database (default: from the settings).
        keeper: Starts runs (default: in processes of their own).
        clock: Clock.
        ghosts: Carries out ghost calculations (default: in a process of their own).
    """
    db = engine or create_engine_from_settings(settings)
    runs, time = keeper or RunKeeper(settings), clock or SystemClock()
    jobs = ghosts or GhostJobs(settings)

    @asynccontextmanager
    async def life(_: FastAPI) -> AsyncIterator[None]:
        await run_in_threadpool(assert_schema_current, db)
        yield
        await run_in_threadpool(runs.close)
        jobs.close()
        if engine is None:
            db.dispose()

    app = FastAPI(title="APEX", version=__version__, lifespan=life)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.api_allowed_hosts)

    # Runs ------------------------------------------------------------------------------

    def info(run: dict[str, Any], as_of: datetime | None = None) -> m.RunInfo:
        mine = runs.current
        return m.RunInfo(
            run_id=run["run_id"],
            session_id=run["session_id"],
            mode=run["mode"],
            state=run_state(run, time.now()),
            label=label_of_run(run, as_of, time.now()),
            started_at=run["started_at"],
            finished_at=run["finished_at"],
            request=run["request"],
            faults=run["faults"],
            error=run["stats"].get("error"),
            can_be_controlled=mine is not None
            and mine.run_id == run["run_id"]
            and mine.alive
            and mine.ready,
        )

    def not_stored_yet(run: Started) -> m.RunInfo:
        """A run whose process is still loading, or failed before it stored anything."""
        dead = run.error is not None or not run.alive
        request = run.request
        row = {"mode": run.kind, "faults": None if request.fault == "clean" else request.fault}
        return m.RunInfo(
            run_id=run.run_id,
            session_id=f"{request.event_id}-R",
            mode=run.kind,
            state="failed" if dead else "starting",
            label=label_of_run(row, None, time.now()),
            started_at=run.started_at,
            finished_at=None,
            request=None,
            faults=row["faults"],
            error=run.error or ("it ended before it began" if dead else None),
            can_be_controlled=False,
        )

    def find(run_id: uuid.UUID, with_board: bool = False) -> dict[str, Any] | None:
        """A stored run; ``None`` while it is being started here."""
        run = load_run(db, run_id, with_board)
        if run is None and (runs.current is None or runs.current.run_id != run_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such run")
        return run

    def stored(run_id: uuid.UUID) -> dict[str, Any]:
        run = find(run_id)
        if run is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "the run is still starting")
        return run

    def board_of(run_id: uuid.UUID) -> m.Labelled[m.Board]:
        run = find(run_id, with_board=True)
        if run is None:
            assert runs.current is not None
            waiting = not_stored_yet(runs.current)
            empty = m.Board(run=waiting, built_at=None, behind_s=None, board=None)
            return m.Labelled(label=waiting.label, data=empty)
        board, built = run["board"], run["built_at"]
        moment = None if board is None else board["race_time_utc"]
        about = info(run, None if moment is None else datetime.fromisoformat(moment))
        behind = None if built is None else max(0.0, (time.now() - built).total_seconds())
        shown = m.Board(run=about, built_at=built, behind_s=behind, board=board)
        return m.Labelled(label=about.label, data=shown)

    # Routes: APEX ------------------------------------------------------------------------

    @app.get("/health")
    def health() -> m.Labelled[m.Health]:
        """Whether the API and its database work."""
        assert_schema_current(db)
        current = runs.current
        return m.Labelled(
            label=system(),
            data=m.Health(
                version=__version__,
                database="ok",
                schema_version=head_revision(),
                active_run=current.run_id if current is not None and current.alive else None,
            ),
        )

    @app.get("/results")
    def results() -> m.Labelled[list[m.Measured]]:
        """How good APEX was when it was measured, missed targets included."""
        text = "measured on past races, replayed or simulated; nothing was measured live"
        return m.Labelled(label=historical(text, time.now()), data=measured_results())

    # Routes: stored races ------------------------------------------------------------------

    @app.get("/races")
    def races(season: int | None = None) -> m.Labelled[list[m.Race]]:
        """Races that can be replayed."""
        found = [m.Race(**r) for r in reads.stored_races(db, season)]
        return m.Labelled(label=historical("stored races", time.now()), data=found)

    @app.get("/races/{event_id}")
    def race(event_id: str) -> m.Labelled[m.RaceDetail]:
        """One race and its entries. The result is left out: it would spoil a replay."""
        found = [r for r in reads.stored_races(db) if r["event_id"] == event_id]
        if not found:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "this race is not stored")
        detail = m.RaceDetail(**found[0], entries=reads.entries(db, found[0]["session_id"]))
        label = historical("a stored race", time.now(), detail.last_utc)
        return m.Labelled(label=label, data=detail)

    # Routes: ghosts ----------------------------------------------------------------------

    def ghost_label(as_of: datetime | None = None) -> DataLabel:
        text = "a past race and simulated futures of it; the simulated ones were never run"
        return historical(text, time.now(), as_of).model_copy(update={"hypothetical": True})

    def ghost_job(name: str, *args: Any, **kwargs: Any) -> Any:
        try:
            return jobs.do(name, *args, **kwargs)
        except KeyError:
            raise  # a fault in APEX, not a missing ghost
        except LookupError as error:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error
        except ValueError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        except TimeoutError as error:
            raise HTTPException(
                status.HTTP_504_GATEWAY_TIMEOUT, f"the ghost took too long: {error}"
            ) from error
        except WorkerStoppedError as error:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(error)) from error

    def interventions_of(wanted: m.NewGhost | m.GhostChanges) -> Interventions:
        try:
            rival = wanted.rival
            sc = wanted.safety_car
            team = wanted.team
            mate = None
            if team is not None:
                text = team.plan
                plan = None if text is None or text.strip().lower() == "real" else parse_plan(text)
                mate = TeamMove(plan, team.order_lap, team.order_for_mate)
            return Interventions(
                None
                if rival is None
                else RivalMove(rival.rival, rival.kind, rival.compound, rival.laps),
                None if sc is None else NeutralStop(sc.first, sc.last, sc.compound, sc.extra),
                mate,
            )
        except ValueError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error

    def ghost_answer(
        scenario_id: uuid.UUID, extra: dict[str, Any] | None = None
    ) -> m.Labelled[dict[str, Any]]:
        found = stored_ghosts.scenario(db, scenario_id)
        if found is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such ghost")
        if found["run_id"] is not None:
            where = f"this ghost follows a run: see /runs/{found['run_id']}/ghosts"
            raise HTTPException(status.HTTP_409_CONFLICT, where)
        done = stored_ghosts.results(db, scenario_id)
        latest = done[-1] if done else None
        data = {
            **found,
            **(extra or {}),
            "result": latest,
            "calculations": [
                {"ghost_result_id": r["ghost_result_id"], "created_at": r["created_at"]}
                for r in done
            ],
        }
        cutoff = None if latest is None else latest["result"]["branch"]["cutoff_utc"]
        moment = None if cutoff is None else datetime.fromisoformat(cutoff)
        return m.Labelled(label=ghost_label(moment), data=data)

    @app.get("/races/{event_id}/laps/{lap}")
    def branch_point(event_id: str, lap: int) -> m.Labelled[dict[str, Any]]:
        """Every car at the end of ``lap``, with what is known of it: where a ghost can start."""
        found = ghost_job("branch", event_id, lap)
        cutoff = found["cutoff_utc"]
        label = historical(
            "a stored race at the end of a lap",
            time.now(),
            None if cutoff is None else datetime.fromisoformat(cutoff),
        )
        return m.Labelled(label=label, data=found)

    @app.get("/ghosts")
    def list_ghosts(event_id: str | None = None) -> m.Labelled[list[dict[str, Any]]]:
        """Stored ghosts, newest first."""
        session_id = None if event_id is None else f"{event_id}-R"
        return m.Labelled(label=ghost_label(), data=stored_ghosts.scenarios(db, session_id))

    @app.post("/ghosts", status_code=status.HTTP_201_CREATED)
    def new_ghost(wanted: m.NewGhost) -> m.Labelled[dict[str, Any]]:
        """Store a ghost and, unless asked not to, calculate it (some seconds)."""
        try:
            interventions = interventions_of(wanted)
            if wanted.plan.strip().lower() != "real":
                parse_plan(wanted.plan)
            scenario = Scenario(
                wanted.event_id,
                wanted.lap,
                wanted.driver_id,
                (),
                wanted.world,
                wanted.iterations,
                wanted.seed,
                wanted.name,
                interventions=interventions,
            )
        except ValueError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        made = ghost_job("create", scenario, wanted.plan)
        if wanted.calculate:
            ghost_job("calculate", made["ghost_scenario_id"])
        return ghost_answer(made["ghost_scenario_id"], {"warnings": made["warnings"]})

    @app.get("/ghosts/{scenario_id}")
    def ghost(scenario_id: uuid.UUID) -> m.Labelled[dict[str, Any]]:
        """A stored ghost with its latest calculation."""
        return ghost_answer(scenario_id)

    @app.post("/ghosts/{scenario_id}/calculate")
    def calculate_ghost(scenario_id: uuid.UUID) -> m.Labelled[dict[str, Any]]:
        """Simulate a stored ghost again; earlier results stay."""
        ghost_job("calculate", scenario_id)
        return ghost_answer(scenario_id)

    @app.post("/ghosts/{scenario_id}/revisions", status_code=status.HTTP_201_CREATED)
    def revise_ghost(scenario_id: uuid.UUID, wanted: m.GhostChanges) -> m.Labelled[dict[str, Any]]:
        """A new ghost from a stored one; the stored one stays as it is."""
        parts = {"calculate", "rival", "safety_car", "team", "clear_interventions"}
        changes = wanted.model_dump(exclude_none=True, exclude=parts)
        if "plan" in changes and changes["plan"].strip().lower() != "real":
            try:
                parse_plan(changes["plan"])
            except ValueError as error:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        added = interventions_of(wanted)
        if wanted.clear_interventions or not added.empty():
            changes["interventions"] = added
        made = ghost_job("revise", scenario_id, **changes)
        if wanted.calculate:
            ghost_job("calculate", made["ghost_scenario_id"])
        return ghost_answer(made["ghost_scenario_id"], {"warnings": made["warnings"]})

    @app.post("/ghosts/compare")
    def compare_ghosts(wanted: m.GhostComparison) -> m.Labelled[dict[str, Any]]:
        """Stored ghosts of one moment on the same simulated races, ranked (not stored)."""
        found = ghost_job("compare", wanted.scenario_ids, wanted.robustness)
        cutoff = found["branch"]["cutoff_utc"]
        moment = None if cutoff is None else datetime.fromisoformat(cutoff)
        return m.Labelled(label=ghost_label(moment), data=found)

    @app.post("/ghosts/{scenario_id}/copy", status_code=status.HTTP_201_CREATED)
    def copy_ghost(scenario_id: uuid.UUID, wanted: m.GhostCopy) -> m.Labelled[dict[str, Any]]:
        """A copy of a stored ghost under another name (not calculated)."""
        made = ghost_job("duplicate", scenario_id, wanted.name)
        return ghost_answer(made["ghost_scenario_id"], {"warnings": made["warnings"]})

    # Routes: runs ----------------------------------------------------------------------------

    @app.get("/runs")
    def list_runs(
        event_id: str | None = None, limit: Annotated[int, Query(ge=1, le=200)] = 20
    ) -> m.Labelled[list[m.RunInfo]]:
        """The latest runs, newest first, the one being started included."""
        session_id = None if event_id is None else f"{event_id}-R"
        found = [info(r) for r in latest_runs(db, limit, session_id)]
        mine = runs.current
        if mine is not None and all(r.run_id != mine.run_id for r in found):
            fits = event_id in (None, mine.request.event_id)
            if fits and load_run(db, mine.run_id) is None:
                found.insert(0, not_stored_yet(mine))
        return m.Labelled(label=system(EACH_LABELLED), data=found)

    @app.post("/runs", status_code=status.HTTP_202_ACCEPTED)
    def start(wanted: m.StartRun) -> m.Labelled[m.RunStarted]:
        """Start a replay or a simulation. Loading takes some seconds."""
        values = wanted.model_dump(exclude={"kind"})
        try:
            request = RunRequest(**values, started_by="dashboard")
            run_id = runs.start(wanted.kind, request)
        except BusyError as error:
            raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
        except ValueError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        row = {"mode": wanted.kind, "faults": None}
        label = label_of_run(row, None, time.now())
        return m.Labelled(label=label, data=m.RunStarted(run_id=run_id))

    @app.get("/runs/{run_id}")
    def board(run_id: uuid.UUID) -> m.Labelled[m.Board]:
        """What the run looks like now, or looked like last."""
        return board_of(run_id)

    @app.post("/runs/{run_id}/commands")
    def command(run_id: uuid.UUID, order: m.Command) -> m.Labelled[m.CommandDone]:
        """Control the run going on."""
        run = find(run_id)
        row = run or {"mode": runs.current and runs.current.kind, "faults": None}
        label: DataLabel = label_of_run(row, None, time.now())
        try:
            result = runs.command(run_id, order.do, order.value, order.wait_s)
        except NotRunningError as error:
            raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
        except ValueError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        except TimeoutError:
            return m.Labelled(label=label, data=m.CommandDone(done=False))
        if order.do == "what_if":
            label = label.model_copy(
                update={"hypothetical": True, "text": "two simulated futures; neither was run"}
            )
        return m.Labelled(label=label, data=m.CommandDone(done=True, result=result))

    def followed_label(run: dict[str, Any], as_of: datetime | None) -> DataLabel:
        label = label_of_run(run, as_of, time.now())
        text = f"{label.text}; ghosts are simulated and were never driven"
        return label.model_copy(update={"hypothetical": True, "text": text})

    @app.get("/runs/{run_id}/ghosts")
    def followed(run_id: uuid.UUID) -> m.Labelled[list[dict[str, Any]]]:
        """The ghosts asked for in a run, each with its newest calculation."""
        run, found = stored(run_id), []
        for row in stored_ghosts.follows(db, run_id):
            made = row["ghost_scenario_id"]
            ghost = None if made is None else stored_ghosts.latest_known(db, made)
            found.append({**row, "ghost": ghost})
        known = [r["ghost"]["known_at"] for r in found if r["ghost"] is not None]
        return m.Labelled(label=followed_label(run, max(known, default=None)), data=found)

    @app.post("/runs/{run_id}/ghosts", status_code=status.HTTP_202_ACCEPTED)
    def follow_ghost(run_id: uuid.UUID, wanted: m.FollowGhost) -> m.Labelled[dict[str, Any]]:
        """Ask a run for a ghost. The run, whoever started it, begins it with the next look."""
        run = stored(run_id)
        if not settings.follow_ghosts:
            raise HTTPException(status.HTTP_409_CONFLICT, SWITCHED_OFF)
        if run_state(run, time.now()) != "running":
            raise HTTPException(status.HTTP_409_CONFLICT, "this run is not going on")
        try:
            plan_from(wanted.plan, 1)
            key = stored_ghosts.ask_follow(
                db, run_id, wanted.driver_id, wanted.plan, wanted.name, time.now()
            )
        except ValueError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        except IntegrityError as error:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, f"no driver {wanted.driver_id}"
            ) from error
        return m.Labelled(label=followed_label(run, None), data={"ghost_follow_id": key})

    @app.delete("/runs/{run_id}/ghosts/{follow_id}", status_code=status.HTTP_202_ACCEPTED)
    def end_ghost(run_id: uuid.UUID, follow_id: uuid.UUID) -> m.Labelled[dict[str, Any]]:
        """Ask a run to end a followed ghost; what was calculated stays stored."""
        run = stored(run_id)
        if not stored_ghosts.ask_stop(db, run_id, follow_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such ghost is being followed")
        return m.Labelled(label=followed_label(run, None), data={"ghost_follow_id": follow_id})

    @app.get("/runs/{run_id}/advice")
    def advice(
        run_id: uuid.UUID,
        driver_id: str | None = None,
        lap: Annotated[list[int] | None, Query()] = None,
    ) -> m.Labelled[list[dict[str, Any]]]:
        """Every recommendation of a run in short, with what became of it."""
        run = stored(run_id)
        found = reads.advice_of_run(db, run, driver_id, lap)
        label = label_of_run(run, reads.last_moment(found, "moment_utc"), time.now())
        return m.Labelled(label=label, data=found)

    @app.get("/runs/{run_id}/advice/{recommendation_id}")
    def advice_in_full(
        run_id: uuid.UUID, recommendation_id: uuid.UUID
    ) -> m.Labelled[dict[str, Any]]:
        """One recommendation with everything behind it."""
        run, found = stored(run_id), reads.one_advice(db, recommendation_id)
        if found is None or found["run_id"] != run_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such recommendation in this run")
        return m.Labelled(label=label_of_run(run, found["moment_utc"], time.now()), data=found)

    @app.get("/runs/{run_id}/alerts")
    def alerts(
        run_id: uuid.UUID,
        driver_id: str | None = None,
        kind: Annotated[list[str] | None, Query()] = None,
    ) -> m.Labelled[list[dict[str, Any]]]:
        """The alerts of a run, with when and why they ended."""
        run, found = stored(run_id), load_alerts(db, run_id, kind, driver_id)
        label = label_of_run(run, reads.last_moment(found, "at"), time.now())
        return m.Labelled(label=label, data=found)

    @app.get("/runs/{run_id}/quality")
    def quality(run_id: uuid.UUID) -> m.Labelled[m.DataQuality]:
        """What was wrong with the data of a run."""
        run = stored(run_id)
        problems = run["problems"]
        still = sum(p["until"] is None for p in problems)
        data = m.DataQuality(problems=problems, open_problems=still, stats=run["stats"])
        return m.Labelled(label=label_of_run(run, None, time.now()), data=data)

    @app.websocket("/runs/{run_id}/feed")
    async def feed(socket: WebSocket, run_id: uuid.UUID) -> None:
        """Sends the same as ``GET /runs/{run_id}`` whenever it changes, until the run ends."""
        origin = socket.headers.get("origin")
        if origin is not None and urlsplit(origin).hostname not in settings.api_allowed_hosts:
            await socket.close(status.WS_1008_POLICY_VIOLATION)
            return
        await socket.accept()
        seen: object = None
        quiet = 0.0
        try:
            while True:
                try:
                    found = await run_in_threadpool(board_of, run_id)
                except HTTPException as error:
                    await socket.close(status.WS_1008_POLICY_VIOLATION, str(error.detail))
                    return
                run = found.data.run
                news = (found.data.built_at, run.state, found.label.kind, run.can_be_controlled)
                if news != seen or quiet >= REPEAT_S:
                    await socket.send_text(found.model_dump_json())
                    seen, quiet = news, 0.0
                if run.state not in ("running", "starting"):
                    await socket.close()
                    return
                await asyncio.sleep(LOOK_EVERY_S)
                quiet += LOOK_EVERY_S
        except WebSocketDisconnect:
            return

    return app


__all__ = ["create_app", "measured_results"]
