# In-season share of a neutralised stop (Milestone 23)

Decisions N7–N8. Follows [`neutralised-stops.md`](neutralised-stops.md): in 2026 a stop under a
safety car cost about 0.95 of a green stop, while the pit-loss model assumes 0.73, and the
planner's advice under a safety car or VSC lost 0.87 points per decision to the usual plan.

## 1. The update

Before each race, the share of the green loss that a neutralised stop costs becomes

    share = (k · prior + n · median) / (k + n)

where `prior` is the share fitted on earlier seasons, `median` the median share (loss over the
circuit's green estimate) of this season's `n` neutralised stops in earlier races, and `k` the
weight of the prior in stops. The green estimate is not changed. In the split variant a safety
car and a VSC are updated apart, each from its own stops; a stop without a known kind updates
neither.

## 2. Frozen rules

Written 2026-12-18, before any variant was scored.

**Variants:** `k` = 10, 30, 100 (one share); from 2023 also split with the same `k`. Compared
with the unchanged model (`old`). Every model is fitted as the season check fits pit loss
(circuit estimates, no recency weighting) on all seasons from 2018 before the predicted season.

**Loss:** for each race with at least one neutralised stop, the mean absolute error of its
neutralised stops. Races without one are not counted. The first race of a season counts and
equals `old`.

**Design on 2019–2022** (one share only; these seasons have no kind of neutralisation):
a variant passes if its mean loss over the counted races is at least 0.5 % below `old` and it
is better in more than half of them. Of the passing variants the one with the lowest mean loss
is chosen.

**Confirmation on 2023–2024:** the chosen `k` must not be worse than `old` in mean loss. The
split variant with that `k` replaces it only if, on 2023–2024, it passes the design rule against
the one-share variant.

**Final score, run once:** 2025 (prior from 2018–2024) and 2026 races 12–23 (prior from
2018–2025), both already seen in Milestones 21 and 22. Pit-loss errors per stop, and the planner
with the chosen variant against the planner without it, with everything else kept
(`--keep-planner`).

**Registered** only if every target holds. Otherwise nothing changes.

**Targets:** on 2025 and 2026, mean error of neutralised stops below the current model's (2026:
13.4 s) and green stops no worse; advice under SC or VSC on 2026 races 12–23 no worse than the
usual plan; advice overall at most 0.05 points lower than without the update, on both seasons.

## 3. Result

`apex season share`, races with a neutralised stop, mean error of their neutralised stops (s):

| Seasons | Races | `old` | `k` = 10 | `k` = 30 | `k` = 100 |
|---|---|---|---|---|---|
| 2019–2022 (design) | 45 | 14.916 | 15.255 (+2.27 %) | 14.994 (+0.52 %) | 14.856 (−0.40 %) |
| Better / tied / worse | | | 16 / 8 / 21 | 18 / 8 / 19 | 19 / 8 / 18 |
| 2023–2024, one share (information only) | 18 | 38.395 | +0.51 % | +0.33 % | +0.19 % |
| 2023–2024, split (information only) | 18 | 37.952 | +1.84 % | +1.12 % | +0.50 % |

| Rule or target | Result |
|---|---|
| A variant 0.5 % better and better in more than half of the design races | **Missed**: none; the best, `k` = 100, is 0.40 % better and better in 19 of 45 races |

**Nothing is chosen, so under the frozen rules there is no final score and nothing is
registered.** The pit-loss model and the planner stay as they are. On the design seasons a
season's first neutralised stops say little about its later ones: the update helps in about as
many races as it hurts. 2023–2024 were run after the choice, for information; they agree.

**Found on the way.** Some neutralised stops have losses no normal stop has: Pérez, Suzuka
2023, lap 14: 2,509 s (it makes the 2023–2024 errors near 38 s), and 42 others above 60 s or
below −20 s since 2018. They add the same error to every variant, so the counts of better and
worse races do not depend on them, but they inflate every mean error of neutralised stops,
including the 13.4 s of Milestone 22. Their cause is examined in section 4.

Corrected 2026-12-18: the 2,509 s stop was first reported here as Singapore; it is Suzuka.

## 4. Cause of the implausible losses (2026-12-18)

**The lap times look plausible; the comparison is the main fault.** `stop_losses` compares a stop's two laps
with the field's median for the *same lap numbers*. Under a safety car, cars far apart drive the
same lap number at different moments: at Monaco 2026 (lap 58) the three stopping cars were
213–265 s behind the leader and drove both laps slowly while much of the field was still racing.

Checked by comparing each stop with cars that did not pit and started their lap within 20 s of
the stopping car, whatever their lap number (at least two; pace differences taken out; laps from
the summed lap times). Of the 43 stops:

| Group | Stops |
|---|---|
| Loss becomes plausible (−20 to 60 s) against cars at the same moment | 10 |
| Still outside: long delays (Pérez at Suzuka, 42 minutes; Hamilton, Imola 2021; Latifi, Hungary 2020), six stops at Sochi 2021 lap 50–51, and 8 more not explained one by one | 17 |
| Fewer than two such cars, so the loss cannot be checked | 16 |

Neutralised stops are recognised from lap times before 2023. Sochi 2021 was slowed by late rain,
from general knowledge and not from our data, so those six are probably not safety-car stops.

Same stops, both measurements, all seasons:

| | Stops | Middle 50 % | Middle 90 % | Outside −20 to 60 s |
|---|---|---|---|---|
| Neutralised, same lap number (now) | 688 | 12.1 s wide | −6.3 to 44.4 s | 27 |
| Neutralised, same moment | 688 | 10.9 s wide | −2.8 to 35.4 s | 22 |
| Green, same lap number (now) | 4,045 | 4.5 s wide | 18.5 to 33.8 s | 31 |
| Green, same moment | 4,045 | 4.7 s wide | 18.0 to 33.1 s | 26 |

Neutralised stops of 2026, model fitted on 2018–2025:

| Measurement | Stops | Mean error | Bias |
|---|---|---|---|
| Same lap number, all stops (now) | 164 | 13.45 s | +7.6 s |
| Same lap number, stops that can be checked | 122 | 10.06 s | +5.1 s |
| Same lap number, stops that cannot | 42 | 23.30 s | +14.6 s |
| Same moment, stops that can be checked | 122 | 7.02 s | +3.3 s |

**This weakens the diagnosis of Milestone 22.** The high cost of a 2026 safety-car stop comes
largely from stops that cannot be checked. Over the same season's green loss at the circuit it is
0.84 for all 61 stops, but 0.71 by either measurement for the 36 that can be checked (90 % range
0.61–0.85 over 7 races), close to the 0.73 the planner assumes. (The 0.95 of Milestone 22 was
taken over the older model's green estimate, and green stops were slower in 2026.) Whether the
25 others really cost more is unknown.

**Added after Milestone 24:** on generated races with a known loss the same-moment method was not
better than the present one ([`stop-measurement.md`](stop-measurement.md)). The lower 2026 error
in the table is therefore no proof of a better measurement, and neither share is reliable to
better than a few seconds per stop.

**Limits.** Windows of 10, 20 and 30 s were tried; 20 s is reported. The check leaves out 137 of
825 neutralised stops, mostly cars far from others, so it is not a random sample. 2025 and 2026
had been seen. On 2025 it changes little (8.88 to 8.46 s on the same 45 stops). No code, model or
registered result was changed.
