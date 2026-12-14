# APEX – Intelligent F1 Race Engineer

APEX is a Formula 1 race-strategy intelligence platform. It analyses historical
races, learns tyre degradation and race pace, simulates races, and produces
explained, uncertainty-aware strategy recommendations in both **Research Mode**
(historical data, model training, replay) and **Live Race Mode** (real-time
ingestion and continuous re-optimisation). Both modes share one race-state
engine, one simulator and one strategy engine.

- Project specification: [`CLAUDE.md`](CLAUDE.md)
- Approved architecture and milestone plan: [`docs/architecture/ARCHITECTURE.md`](docs/architecture/ARCHITECTURE.md)

> **Status:** Milestone 2 – reference data (seasons, circuits, events, sessions,
> drivers, teams, entries) ingested from the Jolpica F1 API with provenance,
> raw-response caching and data-quality reporting. Timing data comes in Milestone 3.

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
docs/              architecture, event schema, data dictionary, briefs
data/              local datasets and caches (git-ignored)
```

Layer boundaries are enforced by `import-linter` contracts in `pyproject.toml`.

## Data and licensing

APEX uses FastF1, OpenF1, the Jolpica F1 API and Open-Meteo for personal,
non-commercial research. Raw data is cached locally under `data/` and is never
committed. Respect each provider's rate limits and terms. F1 data is unofficial
and not associated with Formula 1 companies.
