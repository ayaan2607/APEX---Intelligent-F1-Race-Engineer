# Tyre history and close racing in the stop forecast (Milestone 28)

## 1. Tyre history (a fix)

Lap features start at lap 2, so a tyre run only on lap 1 was lost: a car that started on intermediates
seemed to still need a second dry compound (Belgium 2025, `stop-forecast.md` §3–4).

**Built.** The race state (version 2) keeps the compounds on which a car completed a lap
(`CarState.compounds_used`), counting each lap for the stint that covered it whatever the order of the
events, and marks `tyre_history_doubtful` when a stint on another compound begins without a pit exit. Lap
features version 7 carry both; without pit records the second is unknown. The stop rows read the rule from
the history and leave doubtful cars out; the race snapshot reads the history and notes doubtful cars.
Version 6 was a first build with a rule that also counted sets replaced before the start; it was registered,
so it stays on disk unused. Versions 5 and 6 are kept.

**What changed** (2023–2026, 117 sessions, 110,776 rows): every other column equals version 5.

| Stop rows | Races | Cars | Rows |
|---|---|---|---|
| Rule now met: tyres changed with a recorded stop on lap 1 | Monaco 2024 (red flag), Japan 2024 (red flag), 2023-09, 2023-20, Miami 2025 | 25 | 1,175 |
| Left out: a new compound without a stop | Belgium 2025 (20), 2026-16 (15), 8 others (11) | 46 | 2,070 of 83,992 |

**Belgium is left out, not repaired.** OpenF1 has every car on intermediates for lap 1 only and on a dry
tyre from lap 2, though no car stopped before lap 11. Lap times point to intermediates until then, but the
data contradict themselves, so the race does not count. The same holds for 2026-16. Sets fitted and
replaced before the start (2023-03, 2023-06) do not count as used.

**Models.** Only the stop rows change. The registered stop policy v2 was fitted on the old rows; v3
(2026-12-22) is the same model fitted on the new ones and is now the default (`strategy_optimiser.md`). The other registered models use
only columns that did not change. Live advice, replay and the planner now see the rule as met in Monaco
and Japan 2024 and in Belgium 2025.

## 2. Close racing: rules fixed on 2026-12-22 before any run

A car within 2 s of the car ahead stopped less often than forecast in 2023 and 2025, not in 2024
(`stop-forecast.md` §4). The gap is the row's `interval_to_ahead_at_line_ms`, known at the cutoff;
an unknown gap (leader, lapped car) counts as more than 2 s.

| Version | Added to the stop model |
|---|---|
| `present` | nothing |
| `close_green` | a term for a gap below 1 s and one for 1–2 s, on green laps only |
| `close_all` | the same two terms on every lap |

In the code (`StopPolicy.gap`) the three are `none`, `green` and `all`. A forecast keeps the car's present gap for every coming lap.

**Choosing, on 2023 and 2024 only,** each forecast from the other, all forecasts with the shift by the race
so far. In the order of the table, a version replaces the one chosen so far if the mean of the log losses
for a stop within 3 and within 5 laps is at least 0.5 % lower and lower in more than half of the races.
**If `present` stays, the milestone ends there.**

**Final score, once,** on 2025 (from 2023–2024) and 2026 races 12–23 (from 2023–2025):

| Target | Needed in 2025 and in 2026 |
|---|---|
| T1 Accuracy | log loss within 3 and within 5 laps both below `present` |
| T2 Chances over 30 % | mean forecast and real share at most 10 points apart, within 3 and within 5 laps |
| T3 Undercut alerts | thresholds chosen again on 2023–2024 by the rule of Milestone 19; at least 1.5 times the usual stop rate after an alert |
| T4 Pit advice, if the planner uses the term | at most 0.05 points per decision below the present planner |

T1 and T2 decide on the forecast, T3 on switching alerts back on, T4 on the planner.

**Known weaknesses.** Both final seasons were scored before. The effect did not show in 2024.

## 3. Choice on 2023–2024: nothing qualified

`apex competitors stop-versions --gaps`, on lap features version 7. Mean log loss within 3 and 5 laps.

| Version | Present | New | Change | Better in | Takes over |
|---|---|---|---|---|---|
| `close_green` | 0.29634 | 0.29644 | +0.03 % | 47 % of 36 races | no |
| `close_all` | 0.29634 | 0.29674 | +0.14 % | 39 % of 36 races | no |

**Missed**: neither close-racing version beats the present forecast; both are slightly worse. By the rule
the milestone ends here: no final score, no alert retest, the undercut alerts stay off and the planner is
unchanged. Cars close behind another stop less than the forecast says on average, but the forecast already
ranks them about as well without the gap, so the terms add nothing on 2023–2024.

## 3. Choice on 2023–2024: nothing qualified

`apex competitors stop-versions --gaps`, on lap features version 7. Mean log loss within 3 and 5 laps.

| Version | Present | New | Change | Better in | Takes over |
|---|---|---|---|---|---|
| `close_green` | 0.29634 | 0.29644 | +0.03 % | 47 % of 36 races | no |
| `close_all` | 0.29634 | 0.29674 | +0.14 % | 39 % of 36 races | no |

**Missed**: neither close-racing version beats the present forecast; both are slightly worse. By the rule
the milestone ends here: no final score, no alert retest, the undercut alerts stay off and the planner is
unchanged. Cars close behind another stop less than the forecast says on average, but the forecast already
ranks them about as well without the gap, so the terms add nothing on 2023–2024.
