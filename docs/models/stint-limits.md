# Learned stint limits (Milestone 25)

The optimiser may not plan stints longer than 20 laps on softs, 42 on mediums and 55 on hards
(decision X3). `neutral-advice-diagnosis.md` found that this hides the better plan in many 2026
decisions. This milestone tests limits learned from the stints teams really drive.

## 1. Rules, fixed on 2026-12-18 before any run

**Stints.** Every stint of at least 5 laps in a dry race (the project's definition,
`practice_data.wet_sessions`) without a special stint rule. Its length is the tyre's age at the end of the stint, laps before the race
included, because that is what the limit applies to.

**Learned limit.** Per tyre type, the 90 %, 95 % or 99 % quantile of the stints in the 24 most recent
such races before the race being advised, rounded to a whole lap. With fewer than 30 stints of a type,
the present limit of that type stays.

**Candidates.** Present (20/42/55); fixed soft 30 (30/42/55); learned 90 %, 95 %, 99 %.

**Judging world.** As in Milestones 21–23 (models fitted on the judged season, real rivals' stops,
retirements and neutralisations), with one correction for all candidates alike. For tyre ages 16–20,
21–25, 26–30 and 31+, each stint's median clean lap is compared with what the world's tyre curve says,
after removing the field's median on the same lap and the stint's own median at ages 6–15 (at least
four laps). The median over stints is added to the curve when it is positive. A group with fewer than
20 stints takes the value of the group before it. Results in the uncorrected world are reported too,
but decide nothing.

**Choosing, on 2023 and 2024 only.** Each season is judged with models fitted on the other, as for X3.
For 2024 the limits come from races before each race. For 2023 there are no earlier seasons with tyre
data, so they come from 2024. Measure: points per decision of the advised plan minus those of the
present limits' plan, same decisions. Eligible: at least +0.05 over both seasons together, and not
below −0.05 in either. The highest gain wins. **If none is eligible, the milestone stops.**

**Final score, once.** 2025 (models of 2023–2024) and 2026 races 12–23 (models of 2023–2025), the
chosen limits against the present ones, all else equal.

| Target | Needed |
|---|---|
| T1 All advice | at most 0.05 points per decision below the present limits, in 2025 and in 2026 |
| T2 2026 advice on the first lap of a safety car or VSC | at least 0.3 points per decision above the present limits |
| T3 Against the teams' real stops | not below the present limits, in 2025 and in 2026 |
| T4 Time of one full decision | at most 20 % longer |

T1 and T3 differ only in strictness, because both compare the same two plans: T3 decides. The new
limits become the default only if all four hold.

**Known weaknesses.** 2025 and 2026 were already scored, and looser limits are known to help there,
so a pass is support, not proof. Real stint lengths are not tyre life: teams stop for other reasons,
and cars that stay out long are those whose tyres last.

## 2. Result

`apex season limits` and `apex season limits-verdict`. Points per decision against the present limits,
corrected judging world, 90 % interval by race:

| Limits | 2023 (346 decisions) | 2024 (407) | Both (753) |
|---|---|---|---|
| Soft 30 | +0.04 (+0.01 to +0.09) | −0.41 (−0.68 to −0.19) | −0.20 |
| Learned 90 % | −0.03 (−0.09 to +0.03) | −0.35 (−0.54 to −0.17) | −0.20 |
| Learned 95 % | +0.03 (−0.02 to +0.09) | −0.33 (−0.54 to −0.15) | −0.16 |
| Learned 99 % | +0.04 (+0.01 to +0.09) | −0.39 (−0.66 to −0.17) | −0.19 |

| Target | Result |
|---|---|
| Choice: at least +0.05 over 2023 and 2024, neither season below −0.05 | **Missed**: every candidate loses 0.16 to 0.20 points per decision |

**No candidate is eligible, so the milestone stops here as the rules say.** 2025 and 2026 were not
scored again (T1 to T4 not run) and 20/42/55 stays the default. In the uncorrected world the
differences are at most 0.03 from those above.

## 3. Why looser limits help in 2026 and hurt in 2024

**Added after Milestone 26:** updating the wear estimate during the season was tested and does not
predict the next race better on 2023–2024 ([`season-wear.md`](season-wear.md)). Soft wear differs more
between races than between seasons, so the season averages below are only part of the explanation.

Looked at after the result, so exploratory. Extra time per lap of a 20-lap-old soft over a 5-lap-old
one, mean over the season's circuits:

| Season | Planner expects (trained on) | The season's own laps |
|---|---|---|
| 2023 | 1.35 s (2024) | 1.05 s |
| 2024 | 1.05 s (2023) | 1.35 s |
| 2025 | 1.16 s (2023–2024) | 1.04 s |
| 2026 | 1.12 s (2023–2025) | 0.51 s |

In 2024 softs wore about 30 % faster than the planner expected. It planned a soft stop in 33 % of the
decisions, 46 % with the 30-lap limit, and the 160 plans that changed lost 1.03 points each. In 2026
softs wore half as fast as expected, and the limit kept good plans away. So the soft limit is mainly a
guard against a wrong estimate of soft wear, not a statement of tyre life. A stint length alone, fixed
or learned, cannot be right in both cases. The likely remedy is to update the wear estimate during the
season and to let the limit follow how well it is known. That was not tested.

This also corrects `neutral-advice-diagnosis.md`: the limit is how the 2026 loss arises, but the cause
behind it is the planner's outdated soft wear.

**Kept in the code:** the limits are now a setting of the optimiser (`OptimiserConfig.stint_limits`,
unchanged default), used by the one-car and two-car planners in replay and live mode.
