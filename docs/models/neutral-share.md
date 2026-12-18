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

**Found on the way.** Some neutralised stops have losses no normal stop has: Pérez, Singapore
2023, lap 14: 2,509 s (it makes the 2023–2024 errors near 38 s), and 42 others above 60 s or
below −20 s since 2018. They add the same error to every variant, so the counts of better and
worse races do not depend on them, but they inflate every mean error of neutralised stops,
including the 13.4 s of Milestone 22. Their cause was not examined.
