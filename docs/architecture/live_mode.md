# Live mode (Milestone 18)

How APEX follows a session while it happens. **No real live session has been followed yet**:
that needs paid OpenF1 access (decision A6). Everything below was tested with stored races
sent as if they were live, always labelled SIMULATED.

## How it works

1. `MqttFeed` logs in to OpenF1, subscribes and receives messages. The login lasts an hour
   and is renewed before each connection.
2. `LiveTiming` turns the records into the same events as the stored history, with the same
   code (`events_from_rows`).
3. `LiveFeed` updates the race state and the lap table. When something arrives late or is
   corrected, it goes back to the last state before that moment and applies the events again
   in their proper order. The result is the same as a replay of the corrected events.
4. `LiveSession` asks the REST API for everything after each connection and every two minutes,
   and for data that other records prove to be missing. It also rates the feed every second.
5. Advice comes from the same `AdviceListener` and adviser as in a replay. It is withheld, with
   the reason, while the feed is not good enough.

Messages are applied in one thread and requests run in another, so a slow request does not
hold up the race picture.

## Which version of a record wins

* OpenF1 numbers its messages in ascending order (`_id`). The highest number wins, whatever
  order they arrive in.
* A message never turns a known value into an unknown one.
* An answer from the REST API replaces everything received before it was asked for, and loses
  to every later message. It can therefore also remove a record.
* Events keep two times: when the fact could first be known (same rule as the history) and
  when APEX received it.

## When the feed is not good enough

| Problem | Rule | Advice |
|---|---|---|
| Connection down, or catching up after it | at once | withheld |
| No message at all | 60 s | withheld |
| No lap from anyone | late after 150 s, silent after 4 min | withheld when silent |
| No weather | late after 120 s, silent after 3 min | reported only |
| One car without a lap | 4 min longer than the others | withheld for that car |
| A lap, stop or stint missing that other records prove | 10 s; a stop 60 s | withheld for that car: a stint always, a lap or stop if it is from its last two laps |

OpenF1 dates the stints of some races one lap early, so that the new tyre seems to be on the car
before the stop. Such a stint is counted from the out-lap, both here and in the events, by the
rule the stored history uses (`apex.domain.stints`, decision X9). In Milestone 19 only this check
did so; until then Monaco 2024 got no advice after its first lap. Live, a stint can arrive before
the out-lap that proves it early. Its event is then corrected when the out-lap arrives.

A car that goes quiet is reported, not declared out: OpenF1 states retirements only in the
results.

## When the database cannot be reached (Milestone 38)

Until Milestone 38 one failed write ended a live run, and alerts waiting to be stored were lost. Now a feed goes on:

* What has to be stored is kept, and the next write is tried after 5 s. A write whose answer was lost is not stored twice.
* If the database is still away at the end of the run, APEX waits up to 2 minutes for it. After that the run fails and **what is left is lost**.
  The recording of the feed is a file and does not depend on the database.
* `database_outages` in the run's figures counts the outages. The dashboard reads the database, so it shows nothing new meanwhile.
* Only a database that cannot be used is waited for. One that refuses a record still ends the run with the error. A replay still stops at once.

Messages with impossible values (a time without a time zone, a year outside 1950–2099, a number beyond a million or not finite) are refused and counted as `invalid`.
Before, one such value could end the session.

**Tested** with the race 2025-03, SIMULATED, database cut off for 60 s: 42 writes were refused, and at the end everything was stored
(10 recommendations, 612 events, 4 alert changes, 20 status changes). Over a million damaged messages caused no error.

## Assumptions and limits

* OpenF1 does not document what happens to an open connection when its login expires, how
  often it repeats records, or the delivery guarantee. The simulated server publishes a lap
  when it starts, after each sector and when it ends, about 3 s after the fact. The first real
  session must be used to check this; the recording makes that possible.
* A single race-control or weather message that OpenF1 itself never had cannot be noticed.
* Advice is about 3 s behind the track plus its own computing time. How it is calculated beside
  the race, how long it counts and what the delay costs: [live strategy](live_strategy.md).
* The models learned from 2023–2025. The 2026 rules changed the cars, so their accuracy on
  current races is unknown until it is checked.

## Recordings

`data/raw/openf1_live/<session>/<time>-<mode>-<run>.jsonl.gz`: every message, answer and
connection change with its time of receipt, before it is used. They are provider data: local
only, never in Git. `apex live simulate --recording <file>` plays one back, labelled REPLAY.
They contain no login.

## Commands

```
apex live simulate --event 2024-05 --fault outage --driver norris --from-lap 20 --to-lap 30
apex live simulate --recording <file>
apex live status
apex live evaluate --seasons 2023 2024 --workers 12 --output data/reports/live_dev.json
apex live run --event 2027-01 --driver norris      # paid access; login in .env
```

`apex live run` refuses a session that is not live now. Only the encrypted OpenF1 service is
ever labelled LIVE, and there is no option to point it elsewhere.

Since Milestone 20 the [dashboard](dashboard.md) shows these runs. A simulation sends the hour of
messages before the race without waiting. `--fault joined` had no effect on the command line
before; it now starts late.

## Test results

Stored races sent through live mode with faults, compared with a replay of the stored events.
Designed on the 46 races of 2023–2024, then the code was frozen and 2025 (24 races) run once.
Everything here is SIMULATED. Reports: `data/reports/live_faults_2023_2024.json` and
`live_faults_2025.json` (local).

| Test | Target | 2023–2024 | 2025 |
|---|---|---|---|
| 30 % of messages up to 2 min late, 10 % twice | same race as without faults | 46 of 46 | 24 of 24 |
| 10 % of messages lost, still at the source | same after catching up | 46 of 46 | 24 of 24 |
| Connection down for 5 min | recovers without a restart | 46 of 46 | 24 of 24 |
| Started 45 min late | same | 46 of 46 | 24 of 24 |
| Records that do not exist at the source | every one reported | 882 of 882 | **506 of 511: missed** |
| Values made up | none | 0 | 0 |
| Processing time per message, 99 % (slowest race) | under 1 s | 0.05 s | 0.03 s |
| Labels | never LIVE | all SIMULATED | all SIMULATED |

"Same race" means the same race state hash and the same lap table. The longest single message
took 0.65 s. Requests never exceeded 12 in a minute. After the outage everything was back one
second after reconnecting, but that is the simulated answer time, not OpenF1's.

**The five unreported records of 2025.** Nothing was changed after seeing them.

* Miami, 3: OpenF1 itself lacks laps 2–24 there and its stop laps contradict its stints (for
  example a stop on lap 19 and a new stint on lap 24). Missing data was reported for all three
  cars, but under other lap numbers.
* Silverstone, 1: the only lap record of a car that retired on lap 1.
* Las Vegas, 1: the last of two tyre changes a lap apart, with no stop record between them.

**Run again on 2026-12-17** after correcting early stints (decision X9), on all 70 races:
`data/reports/live_faults_events_v3.json`. In the first four tests and without faults, live and
stored history are the same in 70 of 70 races, the nine corrected ones included. The same
1,388 of 1,393 missing records are reported. With records missing at the source, ten stints of
2025-01 and 2025-10 keep OpenF1's lap, because the stop and out-lap that prove it early were
among the removed records. The test counts them as different; no value is made up.

**Found and fixed on 2023–2024 before the freeze.** A car without any stint record, and a stint
missing together with its out-lap, went unnoticed at first (8 of 882). The simulated server
also published part of one lap after the whole lap, because a stored sector time in Austria
2023 is longer than its lap.

**Recording.** A 2025 race with lost messages and 14 recommendations was recorded and played
back: same final race state, and all 14 recommendations equal in every field except the mode
label and the hashes that include it.

**Real connection.** `tests/integration/test_live_broker.py` runs the real MQTT client against
a local server, cuts the cable in the middle of a race and ends with the correct race state.
