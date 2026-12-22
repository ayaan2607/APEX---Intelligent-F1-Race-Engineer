# Model card: joint pit decisions for two teammates (Milestone 16, M07)

`apex strategy team` recommends the next pit action of both cars of a team at the end of any
dry lap, and shows what that gains over deciding for each car alone (Milestone 14). Decisions
T1–T6 in the architecture record the design.

**In short:** planning both cars together scores slightly more than two separate decisions in
a simulated replay of the real races: +0.04 team points per decision on 2025. Seven times out
of eight it finds nothing to gain and says so. Where it helps, it keeps two cars from planning
the same stop lap. It rarely changes what happens on the **next** lap, and there are too few of
those cases to tell whether the change helps.

> **Made before the correction of early tyre stints** (2026-12-17, decision X9). In nine races
> the new tyre was dated one lap early. The results below are as measured then. **Milestone 29
> measured them again on 2026-12-22** ([`results-refresh.md`](results-refresh.md)): no target turned from met
> to missed. The tests that
> were, in [`pit_windows.md`](pit_windows.md) and
> [`strategy_optimiser.md`](strategy_optimiser.md), changed little.

## Double stops

A team has one pit box. When both cars stop on one lap, the gap between them at the pit exit is

```
max(gap before the stops, separation)
```

The separation is one fitted number: **7.0 s** on 2023–2024, and the same on either season
alone. The engine makes the second car lose what is missing. Error of the predicted exit gap:

| Fitted on | Tested on | Pairs | Error | With no extra loss |
|---|---|---|---|---|
| 2023 | 2024 | 30 | 9.76 s | 10.79 s |
| 2024 | 2023 | 36 | 2.95 s | 4.17 s |
| 2023–2024 | **2025** | 76 | **4.40 s** | **4.59 s** |

The advantage on 2025 is small. Fitted on 2025 itself the separation would be 5.75 s, so 7 s
is somewhat pessimistic there. Pit-lane time alone hides most of the cost, because teams
hold the second car back on track. A few very slow stops dominate the errors.

## How a decision is made

1. Each car is decided for alone by the Milestone 14 optimiser, unaware of the shared box.
2. The best plans of both cars are combined, plus each car's immediate stop one or two laps
   later. The pair of separate decisions is always included.
3. All pairs are simulated to the flag with the same random draws, rivals following the stop
   policy: 100 simulations each, then 400 for the best ten and 2,000 for the best three.
4. The goal is the sum of both cars' expected points, minus 0.05 per place.
5. A pair is refused if either car's own forecast falls more than 0.5 points below what it
   gets from the separate decisions (`--driver-limit`). The cost is always shown per car.
6. The best allowed pair is recommended only if its gain is more than two standard errors.
   Otherwise the separate decisions stand.

The championship standings before the race (sprints included) are shown for context. They
change nothing unless the user favours a driver (`--favour`, `--weight`).

When the recommendation differs from the separate decisions it is tested again under changed
assumptions: pit loss, tyre wear, safety cars, overtaking and both cars' pace.

## Results

Joint and separate plans are played out in a replay of the real race: the rivals' stops,
safety cars and retirements are the real ones, and the parameters are fitted on that season.
**The points are simulated, not real.** Whole races are resampled for the intervals.

The design was fixed on 2023–2024 (each season planned with models of the other). 2025 was
then run once, with models of 2023–2024.

| | 2023–2024 | **2025** |
|---|---|---|
| Decisions (races) | 1,020 (39) | 569 (20) |
| Joint differs from separate | 151 | 75 |
| Gain per decision, all (team points) | +0.058 [0.025, 0.100] | **+0.042 [0.017, 0.070]** |
| Gain where they differ | +0.39 [0.19, 0.67] | +0.32 [0.15, 0.47] |
| Better / worse where they differ | 56 % / 27 % | 59 % / 17 % |
| Changes the next lap | 7, average −0.46 | 13, average +0.55 |

Brackets are 90 % intervals. Targets declared before the 2025 run:

| Target | Result | |
|---|---|---|
| Double-stop error below "no extra loss" | 4.40 s against 4.59 s | met |
| Joint at least as good as separate | +0.042 | met |
| No car loses more than 0.5 points in the forecast | worst −0.49 | met |
| Under 10 s per decision | 10.9 s | **missed** |
| Later events change nothing | 38 of 38 decisions on 2025 identical, 44 of 44 on 2024 | met |

**Speed after the test:** the simulator's overtaking step was rewritten without changing any
result. A repeat of the 2025 run gave 569 identical
decisions and took 8.3 s for the same case. The miss above stands as the result of the test.

## Limitations

* The gain is mostly about stops planned for later laps. In a race those would be decided
  again every lap, so the benefit in practice may be smaller than the table suggests.
* The separate decisions do not know about the shared pit box. Part of the gain is simply
  that the joint decision does.
* The replay uses the same form of double-stop cost as the planner (fitted on the season
  replayed). If that form is wrong, the gain is wrong with it.
* The driver limit holds in the forecast. In the simulated replay of 2025 one car
  still lost more than 0.5 points in 16 of the 75 coordinated decisions, at worst 2.8.
* Team orders and position swaps are not modelled: no source records them. The tow between
  teammates is left out; its effect was not measured.
* Rivals follow the stop policy and do not react to a team splitting its cars.
* Dry racing with both cars running only. Red flags are declined.
* 2025 is not a fully clean test: earlier milestones were scored on it.

## Reproducing

```powershell
.\.venv\Scripts\apex strategy team --event 2025-05 --team mclaren --laps 18-19
.\.venv\Scripts\apex strategy team-evaluate --workers 12 --output data\reports\team_2025.json
```
