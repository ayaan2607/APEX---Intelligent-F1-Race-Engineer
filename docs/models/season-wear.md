# Tyre wear updated during the season (Milestone 26)

The planner's tyre curve is fitted on earlier seasons only. `stint-limits.md` (section 3) found that
softs wore about 30 % faster than it expected in 2024 and half as fast in 2026. This milestone lets the
curve learn from the season's own races, and lets the soft stint limit rise only when they support it.

## 1. Rules, fixed on 2026-12-18 before any run

**Versions of the curve** for a race, from earlier seasons and this season's dry races before it:

| Version | Meaning |
|---|---|
| `old` | Earlier seasons only (the present planner) |
| `refit_1`, `refit_3`, `refit_10` | Fitted again with this season's races, each counting 1, 3 or 10 times |
| `rate` | The old curve with a corrected wear rate per compound. The season's laps minus the old curve are regressed on race lap, tyre age per compound and compound offsets, within each driver's race (Huber, as the curve). The wear and lap terms are added to the old curve times n/(n+2), with n races so far; the offsets are not used |

Only the curve changes. Pace window, pace spread and every other model stay those of `old`.

**Flexible soft limit.** 30 laps instead of 20 when this season's softs wear clearly less than the old
curve says: the soft wear term of the regression above, without shrinking, plus 1.645 jackknife standard
errors over races is below zero, with at least 4 races that have at least 50 clean soft laps each.
Medium and hard stay at 42 and 55.

**Wear test, 2023 and 2024.** Per stint with at least 4 clean laps at tyre age 6–15 and 3 at age 16 or
more: the lap time minus the curve, minus the field's median of that on the same lap; the error is the
absolute difference between the medians at old and at young age. Mean per race, each race counting the
same. A version replaces the one chosen so far, in the order of the table, if its mean error is at least
0.5 % lower and it is better in more than half of the races. **If `old` stays, the milestone stops.**
2024 starts from 2023. 2023 has no earlier season with tyre data and starts from 2024.

**Advice test, 2023 and 2024.** The chosen curve with the fixed and with the flexible limit, against the
present planner, on the same decisions in the corrected judging world of decision N12. Eligible: at
least +0.05 points per decision over both seasons together and not below −0.05 in either. The higher
gain wins. **If neither is eligible, the milestone stops.**

**Final score, once.** 2025 (from 2023–2024) and 2026 races 12–23 (from 2023–2025, all 2026 races before
each race used):

| Target | Needed |
|---|---|
| T1 Wear error | lower than `old` in 2025 and in 2026 |
| T2 All advice | not below the present planner in 2025 and in 2026 |
| T3 2026 advice on the first lap of a safety car or VSC | at least 0.3 points per decision above the present planner |
| T4 Position forecasts during the race (mean error, rivals by stop policy) | at most 1 % higher in 2025 and in 2026 |

It becomes the default, live mode included, only if all four hold. Races 1–6 of a season and later ones
are also reported apart, but decide nothing.

**Known weaknesses.** 2025 and 2026 were already scored, so a pass is support, not proof. Only two
seasons are left to choose on, and 2023 is started from a later season.

## 2. Result

`apex season wear`. Mean wear error per race, in s per lap (share of races better than `old`):

| Version | 2023 (20 races) | 2024 (21 races) | Both (41 races) |
|---|---|---|---|
| `old` | **0.291** | 0.313 | 0.302 |
| `refit_1` | 0.293 (30 %) | 0.310 (62 %) | 0.301 (46 %) |
| `refit_3` | 0.295 (35 %) | 0.311 (57 %) | 0.303 (46 %) |
| `refit_10` | 0.296 (30 %) | 0.313 (52 %) | 0.305 (41 %) |
| `rate` | 0.301 (40 %) | **0.308** (67 %) | 0.304 (54 %) |

| Target | Result |
|---|---|
| Wear test: error at least 0.5 % below `old` and better in more than half of the races | **Missed**: no version does both; the best is 0.3 % lower |

**`old` stays, so the milestone stops here as the rules say.** The advice test and the final score were
not run, 2025 and 2026 were not looked at, and the planner is unchanged. The flexible soft limit would
not have risen at any race of 2023 or 2024.

## 3. Why updating does not help

Looked at after the result, on the same two seasons, so exploratory. Wear error when the curve is
fitted on other races:

| Curve fitted on | 2023 | 2024 |
|---|---|---|
| Another season (`old`) | 0.291 | 0.313 |
| All other races of the same season, later ones included | 0.296 | 0.305 |
| The race itself (not a forecast) | 0.275 | 0.271 |

* Even knowing the whole rest of the season gains 3 % in 2024 and nothing in 2023. In-season updating
  cannot do better than that by much.
* Soft wear differs between races more than between seasons. In races with at least 50 clean soft laps
  (7 each season), the change against the old curve was −0.002 s per lap of age in 2023 and +0.028 in
  2024, with a spread between races of 0.047 and 0.039.
* Little data shows soft wear at all: 31 scored soft stints in 2024.

**This weakens `stint-limits.md`, section 3.** The season averages there differ as stated, but they
hide the larger race-to-race differences, and correcting the average does not predict the next race
better. So an outdated season average is not shown to be the cause of the 2024 losses with looser
limits; a wrong estimate for the single race fits better. Whether 2026, whose average was much further
off, is different was not tested, because the rules keep 2026 for the final score.

## 4. Follow-up check: information about the race itself (2026-12-20)

On 2023 and 2024 only, with the criteria of the wear test fixed before the run. The strength of each
correction (0 allowed) was fitted on the other season.

* **Practice long runs:** the wear per compound moved by the event's practice wear deviation
  (`WearPrior.deviation`).
* **First stints:** the curve corrected with the race's laps up to 40 % distance, scored only on stints
  that started later.

| Source | 2023 | 2024 | Both, 90 % interval | Better in | Passes |
|---|---|---|---|---|---|
| Practice long runs | 0.291 → 0.292 | 0.313 → 0.313 (strength 0) | +0.1 % (−0.7 to +0.7) | 33 % of 18 changed races | no |
| First stints | 0.324 → 0.332 | 0.313 → 0.305 | −0.1 % (−2.5 to +2.3) | 56 % of 36 races | no |

Neither predicts the race's wear better than the present curve. First stints helped in 2024 and hurt in
2023, so a larger set of seasons could still show an effect; these two cannot. The practice result does
not contradict `practice.md`, where practice improves on plain circuit history: here it is added to the
planner's curve and judged on the time lost on old tyres. Script: `data/reports/race_wear_check.py` (not
in Git). **Work on the wear estimate stops here.**
