# Race replay and recommendation records (Milestone 17)

`apex replay run` plays a stored race back and gives the advice APEX would have given at each
moment, for one car or for both cars of a team. Every piece of advice is stored with what is
needed to explain and check it later. Decisions R1–R8 in the architecture record the design.

**In short:** advice given the moment our car crosses the line, and renewed when a safety car
comes out, scores as well in simulation as advice that waits for every car. Without renewing it
between laps it would lose about 0.1 points per decision.

A replay is always labelled `replay`. It is a past race, never live data.

> **Made before the correction of early tyre stints** (2026-12-17, decision X9). In nine races
> the new tyre was dated one lap early. The results below are as measured then. **Milestone 29
> measured them again on 2026-12-22** ([`results-refresh.md`](results-refresh.md)): no target turned from met
> to missed. The tests that
> were, in [`pit_windows.md`](pit_windows.md) and
> [`strategy_optimiser.md`](strategy_optimiser.md), changed little.

## Deciding on time

Milestones 14 to 16 describe a lap once every car has finished it. A pit wall cannot wait for
that: in the decisions tested below the last car finished the lap a median of 40 s (2023–2024)
and 34 s (2025) after our own.

Advice is now given the moment our car crosses the line. A car that has not reached the line
yet is carried forward from its last crossing:

* same gap to the leader, but never less than the time that has already passed;
* same tyres, one lap older;
* if it entered the pits since, it counts as stopping.

Such cars are named in the record and their gaps are marked as estimated. Earlier published
results used the full-field picture and were not recalculated.

| On time against waiting for every car | 2023–2024 | **2025** |
|---|---|---|
| Decisions (races) | 685 (39) | 375 (20) |
| Simulated points per decision | +0.013 [−0.004, 0.035] | **+0.003 [−0.034, 0.033]** |
| The same without recalculating between laps | −0.075 | −0.108 |
| Same action on the next lap | 98.4 % | 96.5 % |
| Decisions recalculated before the field finished the lap | 79 | 42 |

Both choices are played out in the replay world of Milestone 14, so **the points are
simulated**. Brackets are 90 % intervals; whole races are resampled. A recalculation counts only
when it came at least 20 s before our car's next crossing, while it could still act on it.

**This scoring was corrected during the design.** The first version scored only the advice given
at the line and missed the limit on 2023 (−0.19 per decision). Nearly all of that came from
safety cars that appeared while the other picture was still waiting for the field. Advice is
recalculated at that moment, so the advice in force is what has to be compared. The change was
made on 2023–2024, before 2025 was run, and both numbers are shown.

## When advice is recalculated

* every time our car completes a lap (for a team: the first of its two cars);
* when a safety car or VSC starts or ends, or the race is stopped;
* when a car within two places enters the pits;
* when our car or one within two places gets a penalty.

Events between laps are collected for two seconds of race time and answered once. The race's
own clock is used, so playback speed changes nothing.

## What a record holds

The race state, the recommended action, every option compared, the expected benefit over the
best option that does something else on the next lap, the risk, the uncertainty, the relevant
competitors (facts, inferences and predictions kept apart), the assumptions, the reasons, what
would change the advice, and the versions of every model and engine. A part without a value
names the reason; a record with an unexplained gap cannot be created.

There is no advice, and the record says why, when the car is in the pit lane or out, when
cars are on wet-weather tyres, when the race is stopped, and when no lap is left to stop on.

For a team, one car may be in the pit lane: the reasons say so, and its plan starts after that
stop, with an assumed new tyre.

## Checking advice afterwards

Stored advice is never changed; the database refuses it. `apex recommend audit` adds findings:

| Check | Result | Meaning |
|---|---|---|
| `inputs` | `unchanged` | The stored events still give the same race at that moment |
| | `incomplete` | Something had already happened but was reported later, usually a retirement |
| | `changed` | Data, or the code that builds the race state, changed since |
| `outcome` | `same` | The car stopped, or stayed out, on the next lap as advised, and took the advised tyre |
| | `different` | It did something else |
| | `not_comparable` | No advice was given, or the car drove no further lap |

`different` does not mean that either was wrong: the race that would have followed the advice
was never run.

## What if

`--what-if 25:hard`, or `what-if 25:hard` typed during an interactive replay, simulates that
plan next to the recommended one from the same moment with the same random draws. Both
results are labelled HYPOTHETICAL.

## Targets

Declared before any 2025 race was replayed. The design was fixed on 2023–2024.

| Target | Result on 2025 | |
|---|---|---|
| Same race replayed twice, the second time with a pause, another speed and a jump: identical | 156 of 156 records | met |
| Later events removed: identical | 41 of 41 records checked | met |
| Every part filled, or unknown with a reason | 156 of 156 records | met |
| Deciding on time at most 0.05 points worse per decision | +0.003 | met |
| One car under 5 s, a team under 10 s per recommendation | typical 2.9 s and 6–8 s; slowest **5.3 s and 10.2 s** | **narrowly missed** |

The records come from four replays chosen beforehand: Norris in Saudi Arabia, Russell in the
wet British race (62 of 68 moments withheld), Ferrari in Hungary and McLaren in Mexico, the
last two for part of the race. Times are for the development machine, with rival profiles
computed in a second process.

The first attempt at these replays crashed early in the Saudi race: the pace model could not
handle a moment when no lap had an earlier clean one. It was fixed and the same replays were
run again. The fix only affects cases that crashed before.

## Limitations

* Nothing here shows that the advice beats the teams' real decisions. Milestone 14 found no
  such advantage.
* Stored races have no feed delay, apart from retirements (median 94 s late). How advice
  copes with a delayed or broken feed is the subject of Milestone 18.
* A car that loses a lot of time on its current lap is carried forward too optimistically
  until it crosses the line. Behind a safety car, when the field closes up, gaps are the
  least reliable.
* "Pit now" means at the end of the current lap. Between laps it can come too late to act on
  when our car is already close to the pit entry.
* In the first six races of 2023 pit stops are inferred from tyre changes, so a stop is seen
  one lap late. The record says so.
* The race distance comes from the final result where one is stored. For a shortened race that
  is hindsight.
* Milestone 19 found that two cars projected to the same time were put in a random order, which
  could change a record slightly between two runs (one of 69 in one race). It did not show in
  the four races above; the order is now fixed.
* Penalties are shown but not simulated. Red flags and wet racing are not modelled.
* There is no graphical view yet (Milestone 20).
