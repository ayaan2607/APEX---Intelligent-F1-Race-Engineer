# APEX – Intelligent F1 Race Engineer

APEX is a Formula 1 race-strategy intelligence platform. It analyses historical
races, learns tyre degradation and race pace, simulates races, and produces
explained, uncertainty-aware strategy recommendations in both **Research Mode**
(historical data, model training, replay) and **Live Race Mode** (real-time
ingestion and continuous re-optimisation). Both modes share one race-state
engine, one simulator and one strategy engine.

- Project specification: [`CLAUDE.md`](CLAUDE.md)
- Approved architecture and milestone plan: [`docs/architecture/ARCHITECTURE.md`](docs/architecture/ARCHITECTURE.md)

> **Status:** Milestone 14 (awaiting review) – reference data from the Jolpica F1 API; session timing
> (results, laps, stints, pit stops, weather, race control) from the OpenF1
> historical API for 2023 onwards; race laps, pit stops and results from Jolpica for
> 2018–2022; a Jolpica-vs-OpenF1 reconciliation report; and OpenF1 car telemetry
> and positions as partitioned Parquet with a per-session download manifest and
> per-lap aggregates; canonical replay events generated from the stored timing and
> a deterministic race-state engine that replays them; an as-of per-lap feature
> store with leakage tests, and exploratory analysis notebooks; and the first
> predictive models (M01 tyre, M02 pace with an anomaly detector, and the auxiliary
> models the simulator needs: pit loss, safety-car hazard, overtaking and weather),
> race-day pace and tyre-wear priors from practice, qualifying and form (M03), and a
> start model, all validated by race and registered with their provenance; and a
> vectorised Monte Carlo race simulator, checked by reproducing the 2025 season,
> that stores labelled scenarios and runs; undercut and overcut windows (M04); and a
> pit-decision optimiser with sensitivity analysis (M05). All with
> provenance, raw-response caching and data-quality reporting.

## Requirements

- Python 3.13 (the project venv is pinned to 3.13)
- Docker Desktop (PostgreSQL runs in a container)
- Git

## Setup (Windows PowerShell)

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install --upgrade pip
.\.venv\Scripts\python -m pip install -e ".[dev]"
Copy-Item .env.example .env   # then set POSTGRES_PASSWORD and APEX_DATABASE_URL
docker compose up -d --wait
.\.venv\Scripts\alembic upgrade head   # create the ref and meta schemas
```

Database schema changes are Alembic migrations in `src/apex/storage/migrations/`.
`alembic current` shows the database's revision; APEX refuses to run against a
database that is not at the newest revision.

## Loading reference data

```powershell
.\.venv\Scripts\apex ingest jolpica --seasons 2018-2026
```

The first run makes about 130 rate-limited requests (a few minutes; Jolpica allows
4 requests/second and 500/hour). Responses are saved unchanged under `data/raw/`
and reused: finished seasons are never re-downloaded, the current season is
refreshed after 24 hours (`--max-age-hours`), and `--refresh` forces a re-fetch.
A re-run with an unchanged cache makes no requests and changes no rows. Each run
is recorded in `meta.ingestion_run`; problems found in the data (invalid records,
missing sessions, changed values) are in `meta.data_quality_issue`. The command
exits 0 only when the run status is `succeeded`.

## Loading timing data (2023 onwards)

```powershell
.\.venv\Scripts\apex ingest openf1 --seasons 2024
.\.venv\Scripts\apex report quality --season 2024
```

Reference data must be loaded first. OpenF1's free tier allows 3 requests/second
and 30/minute, so a full season (about 950 requests) takes around 35 minutes the
first time; later runs use the cache. `--events 2024-01,2024-02` limits a run to
some events. Sessions that are live or ended less than 30 minutes ago are skipped.
Detailed timing before 2023 is not available from OpenF1; see decision E1 in the
architecture document.

## Loading 2018–2022 timing and reconciling sources

```powershell
.\.venv\Scripts\apex ingest jolpica-timing --seasons 2018-2022
.\.venv\Scripts\apex report quality --season 2019
.\.venv\Scripts\apex report reconciliation --season 2024
```

`jolpica-timing` loads race laps (lap time and end-of-lap position), race pit
stops and race, sprint and qualifying results; it refuses seasons from 2023, which
come from OpenF1. Jolpica allows 500 requests an hour and a race needs about 12, so
the five seasons take about 3 hours the first time; finished seasons are then
served from the cache permanently. `reconciliation` compares Jolpica with the
stored OpenF1 data for a season (results, laps, pit stops) without changing it,
fetching any Jolpica data not yet cached, and records each difference as a
`source_discrepancy` quality issue.

## Loading telemetry (2023 onwards)

```powershell
.\.venv\Scripts\apex ingest telemetry --seasons 2024 --events 2024-01
.\.venv\Scripts\apex ingest telemetry --seasons 2024 --sessions R
.\.venv\Scripts\apex report telemetry --season 2024
```

`telemetry` downloads OpenF1 car data and car positions for the selected sessions
(by season, `--events` and `--sessions`, e.g. `FP1,FP2,FP3,SQ,S,Q,R`; `--kinds`
picks the streams) in 5-minute windows. Each response is validated before it is
cached; a session's progress is tracked in `timing.telemetry_manifest`, so an
interrupted or failed run is simply run again and only missing windows are
downloaded. Each complete session becomes one Parquet file per stream under
`data/processed/telemetry/`, and car data is summarised per lap in
`timing.lap_telemetry`. OpenF1 serves telemetry slowly (about 140 KB/s measured),
so a race takes roughly 25 minutes the first time. Load the session's OpenF1
timing first. See [`docs/data_dictionary/telemetry.md`](docs/data_dictionary/telemetry.md).

## Replay events and race state (2023 onwards)

```powershell
.\.venv\Scripts\apex events build --seasons 2024
.\.venv\Scripts\apex replay --session 2024-01-R --delay-seed 7
.\.venv\Scripts\apex report events --season 2024
```

`events build` turns each session's stored OpenF1 timing into canonical events
(laps, stints, pit entries and exits, race control, weather, retirements) in
`live.event_log`, each placed at the time it happened and the time it became
knowable. Rerunning writes nothing unless the timing changed (then `--refresh`).
`replay` feeds a session's events through the race-state engine
(`apex.racestate`) as a live feed would deliver them, records the final state hash
in `live.replay_run`, and with `--delay-seed` checks that random delivery delays
lead to the identical state. See [`docs/data_dictionary/live.md`](docs/data_dictionary/live.md).

## Feature store and exploratory analysis

```powershell
.\.venv\Scripts\apex features build --seasons 2023-2025
.\.venv\Scripts\apex report features --season 2024
.\.venv\Scripts\python -m pip install -e ".[analysis]"
.\.venv\Scripts\jupyter lab notebooks
```

`features build` replays each race and sprint and writes one row per driver and
lap: what was known when the lap started (tyres, running order, gaps, recent green
pace, track status, weather), the lap's times as targets, and what happened during
the lap as labels. Rows never use information published after their cutoff; every
build re-checks a sample against truncated replays. See
[`docs/data_dictionary/features.md`](docs/data_dictionary/features.md). The
notebooks in `notebooks/` read only these files; never commit their outputs.
Findings: [`docs/eda/milestone-7.md`](docs/eda/milestone-7.md).

## Tyre model (M01)

```powershell
.\.venv\Scripts\apex models tyre evaluate
.\.venv\Scripts\apex models tyre train
.\.venv\Scripts\apex report models
```

`evaluate` scores the candidate models by race-grouped cross-validation on
2023–2024, tests the chosen one once on 2025 and on circuits it has not seen, and
prints the tables. Nothing is saved. `train` runs the same evaluation, fits the
chosen model on all seasons, saves it under `data/models/tyre/`, logs the run to a
local MLflow store (`data/mlflow/`) and registers it in `ml.model_version`. Rerunning
it with the same data and code changes nothing. Results and limitations:
[`docs/models/tyre.md`](docs/models/tyre.md). To browse the MLflow runs:

```powershell
.\.venv\Scripts\mlflow ui --backend-store-uri sqlite:///data/mlflow/mlflow.db
```

## Pace model and anomaly detector (M02)

```powershell
.\.venv\Scripts\apex models pace evaluate
.\.venv\Scripts\apex models pace train
```

The pace model predicts a car's next lap time, with a predictive distribution, from
its earlier clean laps and the tyre model; it also compares two cars' tyre- and
fuel-corrected pace. The anomaly detector flags a car that has been running slower
than its own corrected pace of a few laps earlier. `evaluate` runs the same
race-grouped protocol as the tyre model, plus calibration checks, an injection test
and a retirement check for the detector; `train` also registers `pace` and
`anomaly` versions (the detector records which pace version it belongs to). Results
and limitations: [`docs/models/pace.md`](docs/models/pace.md) and
[`docs/models/anomaly.md`](docs/models/anomaly.md).

## Auxiliary models for the simulator

```powershell
.\.venv\Scripts\apex models aux evaluate
.\.venv\Scripts\apex models aux train
```

Four models the race simulator draws on: pit-stop time loss per circuit (green or
under a safety car), the per-lap chance of a safety car or virtual safety car,
the chance that a car within 3 s passes the car ahead on the next lap, and track
temperature and rain 5–30 minutes ahead from the circuit's weather station. `train`
registers `pit_loss`, `safety_car`, `overtake` and `weather` versions (each only
when its data, settings or code changed). Results and limitations:
[`docs/models/auxiliary.md`](docs/models/auxiliary.md).

## Practice intelligence (M03)

```powershell
.\.venv\Scripts\apex models practice evaluate
.\.venv\Scripts\apex models practice train
.\.venv\Scripts\apex practice priors --event 2025-05
```

Race-day priors built only from sessions before the race: each driver's expected
race pace relative to the field (from season form, the qualifying gap and FP2 long
runs) and each compound's expected wear at the circuit, moved by what practice long
runs showed. `train` registers a `practice` version; `priors` prints one weekend's
priors with 80 % intervals and the inputs they came from. Results and limitations:
[`docs/models/practice.md`](docs/models/practice.md).

## Race simulation

```powershell
.\.venv\Scripts\apex models start train
.\.venv\Scripts\apex simulate race --event 2025-05 --strategies assumed
.\.venv\Scripts\apex simulate evaluate
```

`models start train` registers the lap-1 start model. `simulate race` plays a race
2,000 times with the registered models (pace and wear priors, pit loss, safety-car
hazard, overtaking, start). It prints each car's finishing distribution and stores
the run as a PREDICTED (assumed strategies) or ACTUAL (the real strategies)
scenario. `simulate evaluate` reproduces 2025 with every component refitted on
2023–2024 and scores it against grid and pace-prior baselines. Results and
limitations: [`docs/models/simulation.md`](docs/models/simulation.md); tables:
[`docs/data_dictionary/strategy.md`](docs/data_dictionary/strategy.md).

## Pit windows (M04)

```powershell
.\.venv\Scripts\apex models response train
.\.venv\Scripts\apex strategy calibrate
.\.venv\Scripts\apex strategy windows --event 2025-05 --driver norris --laps 15-28
.\.venv\Scripts\apex strategy backtest
```

`models response train` registers the model of whether the car ahead covers an
undercut. `strategy calibrate` registers the correction of simulated undercut
probabilities, fitted on 2023–2024. `strategy windows` prints and stores, lap by lap, the undercut and overcut
windows of one car against the cars within 5 s ahead: earliest, strongest and latest
lap, expected gain, chance of ending ahead, traffic risk and chance of a cover.
`strategy backtest` scores real 2025 undercuts with models fitted on 2023–2024. The
corrected probabilities beat the historical rate but not a logistic on the gap alone;
overcut probabilities are uncorrected and untested. Results and limitations:
[`docs/models/pit_windows.md`](docs/models/pit_windows.md).

## Pit decisions (M05)

```powershell
.\.venv\Scripts\apex models stop-policy train
.\.venv\Scripts\apex strategy optimise --event 2025-05 --driver norris --laps 18-19
.\.venv\Scripts\apex strategy evaluate --workers 12
```

`models stop-policy train` registers the model of when cars stop. `strategy optimise`
prints and stores the best next action for one car at the end of each lap, the
alternatives, their expected points, finishing range and risk, and which changed
assumptions would alter the choice. Dry racing only. `strategy evaluate` scores mid-race
forecasts and decisions of 2025 with models fitted on 2023–2024. The chosen plans beat
the circuit's usual plan in simulation; there is no evidence that they beat the teams'
real decisions. Results and limitations:
[`docs/models/strategy_optimiser.md`](docs/models/strategy_optimiser.md).

## Competitors (M06)

```powershell
.\.venv\Scripts\apex competitors show --event 2025-05 --driver norris --laps 18-19
.\.venv\Scripts\apex competitors evaluate
```

`competitors show` prints and stores, for every other car at the end of each lap, what is
observed (gap, tyres, stops, penalties), what is inferred (pace, traffic, battles, unusual
pace loss) and what is predicted (next stop and tyre, undercut chances), kept apart. Dry
racing only. `competitors evaluate` scores the stop forecasts of 2025 with models fitted on
2023–2024. Results and limitations:
[`docs/models/competitors.md`](docs/models/competitors.md).

## Team decisions (M07)

```powershell
.\.venv\Scripts\apex strategy team --event 2025-05 --team mclaren --laps 18-19
.\.venv\Scripts\apex strategy team-evaluate --workers 12
```

`strategy team` prints and stores the best next pit actions of two teammates together: the
pairs of plans compared, what each car gains or gives up, and whether coordinating is worth
anything. `--driver-limit` caps what one car may lose; `--favour` counts one driver more. Dry
racing only, no team orders. `strategy team-evaluate` compares joint with separate decisions
on 2025. The gain is small, and simulated. Results and limitations:
[`docs/models/team.md`](docs/models/team.md).

## Race replay and recommendations

```powershell
.\.venv\Scripts\apex replay run --event 2025-05 --driver norris --from-lap 15 --to-lap 20
.\.venv\Scripts\apex replay run --event 2025-05 --team mclaren --speed 30 --interactive
.\.venv\Scripts\apex recommend show --event 2025-05 --lap 18
.\.venv\Scripts\apex recommend audit --event 2025-05
.\.venv\Scripts\apex strategy timing-evaluate --workers 12
```

`replay run` plays a stored race back and gives advice each time our car completes a lap, and
after safety cars, nearby stops and penalties. Only what was known at that moment is used.
With `--interactive` it takes commands: `pause`, `resume`, `speed 60`, `lap 30`,
`what-if 32:hard`, `quit`. `recommend show` prints stored advice in full: options, reasons,
risk, rivals, assumptions and versions. `recommend audit` checks it against later data
corrections and what the car really did. `strategy timing-evaluate` compares deciding at our
own line crossing with waiting for every car. Design, results and limitations:
[`docs/models/recommendations.md`](docs/models/recommendations.md).

## Live mode

```powershell
.\.venv\Scripts\apex live simulate --event 2024-05 --fault outage --driver norris --from-lap 20 --to-lap 30
.\.venv\Scripts\apex live simulate --event 2024-05 --team mclaren --from-lap 20 --to-lap 30
.\.venv\Scripts\apex live status
.\.venv\Scripts\apex live alerts --event 2024-05
.\.venv\Scripts\apex live evaluate --seasons 2023 2024 --workers 12
.\.venv\Scripts\apex live run --event 2027-01 --driver norris
```

`live simulate` sends a stored race through live mode, with delays, lost messages or a
connection loss if you ask for them (`--fault`), always labelled SIMULATED. `live status`
shows past runs and their data problems. `live evaluate` tests every fault on stored races.

With `--driver` or `--team` it advises while the race goes on: the race picture keeps moving
during each calculation, the advice says until when it counts, and alerts announce safety cars,
nearby stops, penalties, rain, unusual pace and our own undercut chances, each with its reason and
urgency. Advice, what became of it, and alerts are stored; `live alerts` lists them
(`--kind`, `--driver` and `--run` narrow it down). How it works and how well:
[`docs/architecture/live_strategy.md`](docs/architecture/live_strategy.md).

`live run` follows a real session and needs paid OpenF1 access: put your login in `.env`
(`APEX_OPENF1_USERNAME`, `APEX_OPENF1_PASSWORD`). It has not been used on a real session yet.
Design, rules and test results: [`docs/architecture/live_mode.md`](docs/architecture/live_mode.md).

The connection test needs a local MQTT server and is skipped without one:
`docker compose --profile live-test up -d --wait mosquitto`.

Exact versions used for development are pinned in `requirements-lock.txt`
(`pip install -r requirements-lock.txt` reproduces them).

## Checks

```powershell
.\.venv\Scripts\ruff check .
.\.venv\Scripts\ruff format --check .
.\.venv\Scripts\mypy
.\.venv\Scripts\lint-imports
.\.venv\Scripts\pytest
```

Integration tests (marked `integration`) need PostgreSQL running and
`APEX_DATABASE_URL` set (read from the environment or `.env`). They create a
throwaway `apex_test_<random>` database on that server and drop it afterwards; the
development database is never modified. Without a database they are skipped with
an explicit reason. Run only unit tests with
`pytest -m "not integration"`.

Tests use synthetic data and a fake API server. Tests that call the real Jolpica
API are marked `live_api` and run only with `pytest --run-live-api`.

## Repository layout

```
src/apex/
  core/            configuration, clock, ids, versioning (imports nothing else from apex)
  domain/          entities, value types, canonical event schema
  sources/         provider adapters: fastf1, openf1, jolpica, weather
  ingestion/       normalisation, identity resolution, validation, dedup, provenance
  storage/         PostgreSQL and Parquet persistence
  racestate/       deterministic race-state engine
  features/        as-of feature engineering
  models/          predictive ML models and protocols
  intelligence/    M01–M07 intelligence modules, weather/track, anomaly
  simulation/      deterministic and Monte Carlo race simulation
  strategy/        candidate generation, optimisation, pit-window evaluation
  streaming/       live and replay processing (M08 orchestration)
  recommendation/  recommendation building, explanation, auditing
  api/ dashboard/ cli/
tests/unit, tests/integration
config/regulations per-season sporting rules (TOML, every value cited)
config/reference   team lineages and circuit time zones (TOML, cited)
docs/              architecture, event schema, data dictionary, briefs
data/              local datasets and caches (git-ignored): raw/, processed/
```

Layer boundaries are enforced by `import-linter` contracts in `pyproject.toml`.

## Data and licensing

APEX uses OpenF1 (CC BY-NC-SA 4.0), the Jolpica F1 API, and later FastF1 and
Open-Meteo, for personal, non-commercial research. Raw data is cached locally under `data/` and is never
committed. Respect each provider's rate limits and terms. F1 data is unofficial
and not associated with Formula 1 companies.
