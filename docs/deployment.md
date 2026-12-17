# Installing and running APEX

APEX runs on one computer, in containers: the database, the API and the dashboard. You need
[Docker Desktop](https://www.docker.com/products/docker-desktop/) (or Docker Engine with
Compose on Linux), Git, about 4 GB of free disk space and 6 GB of free memory. Commands are for
PowerShell and work in other shells too, unless noted.

**There is no login.** Both ports are open to this computer only. Do not change that: anybody
who reached them could start runs and stop them. To use APEX from another device, put a server
with a login in front of it.

## First start

```powershell
git clone https://github.com/ayaan2607/APEX---Intelligent-F1-Race-Engineer.git apex
```

```powershell
cd apex
```

```powershell
mkdir data
```

```powershell
Copy-Item .env.example .env
```

Open `.env` and set `POSTGRES_PASSWORD` (letters and digits only). Change `POSTGRES_PORT`,
`APEX_API_PORT` or `APEX_DASHBOARD_PORT` if another program uses one of them. Then start
everything; the first time this builds the image, which takes some minutes:

```powershell
docker compose up -d --build --wait
```

The dashboard is at <http://127.0.0.1:8501>, the API at <http://127.0.0.1:8000> (its
description at `/docs`). The Replay page says that no races are stored, because an installation
starts empty: races and models are not part of the repository. Either restore a backup or load
the data.

## Getting the data

### From a backup

See [Restore](#restore). This takes a few minutes.

### From the sources

Everything comes from public sources that limit the number of requests, so this takes many
hours, most of it waiting (the README gives the times). It can be interrupted: what was
downloaded is kept and not asked for again.

```powershell
docker compose run --rm cli apex ingest jolpica --seasons 2018-2026
```

`docker compose run --rm cli` stands for the command line everywhere in the
[README](../README.md), which lists the further steps in order: timing, events, telemetry,
features, then the models. Advice needs the tyre, pace, simulator, pit-window and competitor
models; until they are trained a replay says which one is missing.

## Every day

| To | Command |
|---|---|
| start | `docker compose up -d --wait` |
| stop (nothing is lost) | `docker compose down` |
| see what runs | `docker compose ps` |
| see messages of the API | `docker compose logs api` |
| use the command line | `docker compose run --rm cli apex --help` |
| follow a live session | `docker compose run --rm cli apex live run --help` |

* `docker compose down -v` **deletes the database**. Leave out the `-v`.
* A live session is started on the command line only. It needs a paid OpenF1 account in `.env`,
  which neither the API nor the dashboard ever sees. The dashboard shows the session like any
  other run, labelled LIVE while the feed works.
* Keep the page in view. Browsers slow down pages in the background: after a few minutes such a
  page is updated only once a minute. It catches up as soon as you look at it again, and its
  clock always shows which moment it describes.
* If the API or the dashboard is restarted, stored advice is kept. A run that was going on is
  shown as interrupted; start it again.

## Backup

The database and the folder `data` belong together. Make both on the same day.

```powershell
docker compose exec postgres sh -c 'pg_dump -U $POSTGRES_USER -Fc -f /tmp/apex.dump $POSTGRES_DB'
```

```powershell
docker compose cp postgres:/tmp/apex.dump apex.dump
```

Then copy `apex.dump` and the whole folder `data` to another disk. `data/models` and
`data/processed` are needed for advice; `data/raw` holds the downloads, which simulated live
feeds are made from.

## Restore

This **replaces** the database of the installation. Put the folder `data` of the backup in
place of the installation's and `apex.dump` beside `docker-compose.yml`, then:

```powershell
docker compose stop api dashboard
```

```powershell
docker compose cp apex.dump postgres:/tmp/apex.dump
```

```powershell
docker compose exec postgres sh -c 'dropdb -U $POSTGRES_USER --force $POSTGRES_DB && createdb -U $POSTGRES_USER $POSTGRES_DB && pg_restore -U $POSTGRES_USER -d $POSTGRES_DB --no-owner /tmp/apex.dump'
```

```powershell
docker compose up -d --wait
```

The last command also brings a backup of an older version up to date.

## Updating

Make a backup first. Then:

```powershell
git pull
```

```powershell
docker compose up -d --build --wait
```

To have every stored run name the version that made it, set the commit before building:
`$env:APEX_CODE_VERSION = git rev-parse HEAD`.

## When something is wrong

| What you see | Why, and what to do |
|---|---|
| `port is already allocated` | Another program uses the port: change it in `.env`. |
| the dashboard says the API cannot be reached | `docker compose ps`, then `docker compose logs api`. |
| `password authentication failed` | The password in `.env` was changed after the first start. Use the first one, or restore into a new installation. |
| `Permission denied` under `/data` (Linux) | The containers work as user 1000: `sudo chown -R 1000 data`. |
| a run fails with a missing file or model | The folder `data` does not belong to this database: see Restore. |
| advice takes longer than 5 s (car) or 10 s (team) | Other programs use the processor. |
