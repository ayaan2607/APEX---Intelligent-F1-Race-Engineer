# API and dashboard (Milestone 20)

How APEX is used in a browser, and how every number on the screen is kept honest. Installing
it: [`deployment.md`](../deployment.md).

## Targets, declared before any measurement

| What | Target |
|---|---|
| Label (LIVE, REPLAY, SIMULATED, ...) | right on every route and page, checked automatically |
| The same race through the API and on the command line | identical advice and alerts |
| The dashboard behind the race | at most 3 s, 95 % |
| Waiting for advice with the dashboard open | at most 5 s for a car and 10 s for a team, 95 % |
| Answers of the API for stored data | at most 0.5 s, 95 % |
| API or dashboard restarted during a run | stored advice kept, the run shown as interrupted |
| A new installation in empty containers | works by following the guide only |

## How it works

```
browser ── dashboard ──HTTP──► API ──► database ◄── run (a process of its own)
                                └──── commands ────►┘
```

1. A **run** is one race followed with advice: a replay, a simulated live feed or a real live
   session. It stores its advice, alerts and, at most twice a second, its picture
   (`live.run_board`).
2. The **API** starts replays and simulations, each in a process of its own and one at a time.
   Commands (pause, speed, go to a lap, what if, stop) go through a pipe and are carried out
   between two steps of the race; a jump or an end gives up a calculation going on, the others
   wait for it. Everything else
   it reads from the database. If the API goes away the pipe breaks and the run ends itself.
3. The **dashboard** knows only the API. It has no database password and calculates nothing.
4. The command line uses the same code (`apex.streaming.advised_run`). Its runs, live sessions
   included, appear in the dashboard too.

## Labels

| Label | Meaning |
|---|---|
| LIVE | OpenF1's encrypted feed, the run is going on, last message at most 90 s ago |
| DELAYED | the same, but no message for longer |
| REPLAY | a past race played back |
| SIMULATED | a past race sent through live mode; faults made on purpose are named |
| HISTORICAL | stored data of a past session, ended live runs included |
| SYSTEM | about APEX itself, no race data |

* The label is worked out from the stored run and the clock. Nobody can pass it in.
* Every answer of the API has the form `{"label": ..., "data": ...}` with the moment the data
  describe and their age. A route without a label fails a test.
* The dashboard refuses an answer without a valid label, and its data object draws the label
  before it gives the data away.
* What-if answers are also marked *hypothetical*.
* Live sessions cannot be started through the API, so the OpenF1 login stays on the command
  line.

## Pages

| Page | Shows |
|---|---|
| Race, before a run | season, race, driver, Start; the rest under "More options" |
| Race, during a run | controls on top; below them the running order, the pit call with its window, "Your call: what if?", the cars around ours, alerts and race control. Underneath: full reasons, all rivals (observed, worked out, predicted), earlier calls |
| Ghost | another decision at any moment of a past race |
| History | past runs, each call in full and what became of it |
| How good is it | measured results next to their targets, missed ones first |

**Controls** (since 2026-12-26, [design](../superpowers/specs/2026-12-26-race-screen-design.md)).
A replay starts at lights out, at 1x. Pause, one lap back or on, the lap slider and the speed
never change by themselves. The lap shown is the one being driven; the API counts completed
laps. A jump or an end gives up the calculation going on, and after a jump APEX makes a call for
that moment, also while paused. Only "End run" ends a run; its last picture stays. A run started
elsewhere is announced, not opened. While cars are on wet-weather tyres or the race is stopped
there is no call and no what-if, and the screen says why.

A value that is not known is a dash, never a guess. Gaps are those of each car's last crossing
of the line. A replay waits while advice is calculated; a simulated feed does not, just as a
real race. The hour of messages before a simulated race is sent without waiting.

## API

The API describes itself at `/docs`. `GET`: `/health`, `/results`, `/races`,
`/races/{event_id}`, `/runs`, `/runs/{run_id}` (the picture), `/runs/{run_id}/advice`,
`/runs/{run_id}/advice/{recommendation_id}`, `/runs/{run_id}/alerts`, `/runs/{run_id}/quality`.
`POST`: `/runs`, `/runs/{run_id}/commands`. WebSocket: `/runs/{run_id}/feed` sends the picture
whenever it changes.

Without containers:

```powershell
.\.venv\Scripts\python -m apex.api
```

```powershell
.\.venv\Scripts\python -m apex.dashboard
```

## Safety

There is no login. Both programs listen on this computer only. The API answers only requests
for known host names and gives other web pages no access, so a page open in the same browser
cannot control a run. Text from outside is shown as plain text.

## Results (2026-12-17)

Everything below is simulated or replayed; no real live race was followed. Race speed is true
speed, on the laptop also used for other things, with the dashboard open and questions to the
API all the time.

| What | Target | Result |
|---|---|---|
| Labels | right everywhere | every route and page has one: met. Checked by tests; an answer without one is not shown |
| API and command line | identical | 5 of 5 races, 237 pieces of advice and 57 alerts: met |
| Dashboard behind the race | 95 % within 3 s | 2.6 s: met. Slowest 2.9 s (2025-05, 20 laps, page in view) |
| Wait for advice, a car, in containers | 95 % within 5 s | 8.3 s: **missed**. Typical 4.9 s, slowest 9.0 s (2025-11, laps 2 to 25) |
| Wait for advice, a car, without containers | 95 % within 5 s | 7.0 s: **missed**. Typical 3.4 s, slowest 7.0 s (2025-05, 21 pieces of advice) |
| Wait for advice, a team, in containers | 95 % within 10 s | 10.0 s: met, narrowly. Typical 6.8 s, slowest 11.2 s (2025-05, laps 2 to 20) |
| Stored data from the API | 95 % within 0.5 s | 0.009 s: met. Slowest 0.41 s of about 5400 |
| API or dashboard restarted | advice kept, run interrupted | met. A restart of the dashboard alone does not disturb the run |
| New installation | by the guide only | met, after correcting the guide twice; restoring a backup included |

**Why containers are slower.** Measured: there, more threads make advice slower, and memory
settings change nothing. The likely reason is that the threads share one Python interpreter and
hold each other up more on Linux than on Windows. With four threads a car
waited 11.3 s; with two, now the setting everywhere, 8.3 s. Outside containers two threads are
0.3 to 0.6 s slower than four on a quiet computer and faster on a busy one. The advice is the
same to the last digit. The longest waits are in the first laps, when most plans are open.

**For a race that matters,** run the two programs without containers (see [API](#api)): the
typical wait is 1.5 s shorter. Milestone 19 measured 4.9 s (95 %) there over three whole races, Milestone 43 5.6 s for the same races.
Here only the first 20 laps of one race were followed, and these contain the slowest pieces, so
21 pieces say little about a whole race.

**Found on the way.** The guide said simulated feeds do not need `data/raw`; they do. The folder
`data` was mounted read-only although runs write their recordings there. Scikit-learn started a
thread per processor in the helper process, and on a busy computer these could hold up a
calculation for minutes; new processes now use one.

## Limits

* **One computer, one run at a time.** Several browsers can watch, all can control the run.
* **No real live session has been shown yet.** The LIVE label is tested with made-up rows only.
* A run whose program is killed is shown as interrupted after ten seconds and cannot be
  carried on.
* Pause, speed and what if wait for the calculation going on, up to 10 s for a team.
* Races of 2023 can be watched, but have no advice.
* `race_state_snapshot`, `prediction`, `prediction_outcome` and `experiment`, planned in the
  first design, are still not tables: states are recalculated from the events, predictions are
  stored with each recommendation, and experiments are in MLflow and `data/reports/`.
