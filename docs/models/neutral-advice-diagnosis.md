# Why the 2026 advice loses points around safety cars

Diagnosis of 2026-12-18. **Exploratory**: it uses races 12–23 of 2026 and all of 2025, which were
already scored, so nothing here is a test result. No model, limit or planner was changed.

**Question.** In 2026 the 76 decisions on the first lap of a safety car or VSC lose 0.87 points
each to the usual plan; in 2025 the 72 such decisions gain 1.45.

**Answer.** Mostly the stint limit of the optimiser (`MAX_STINT`: soft 20, medium 42, hard 55 laps,
decision X3). It forbids the better plan, usually staying out on softs.

**Added after Milestone 25:** looser limits lose 0.3 to 0.4 points per decision in 2024, when softs wore
faster than the planner expected. The limit is how the 2026 loss arises; the cause behind it is the
planner's wrong estimate of soft wear ([`stint-limits.md`](stint-limits.md), section 3). Updating that
estimate during the season did not help on 2023–2024 ([`season-wear.md`](season-wear.md)).

## Evidence

1. **The planner never considered the better plan.** In 35 of the 76 decisions the usual plan
   breaks the limit. These lose 83 points in total; the other 41 gain 17. In the 23 decisions taken
   with the track already green again, the advised plan is 0.87 points worse than the usual one
   even in the planner's own simulation, which can only happen if that plan was not a candidate.
2. **Teams do drive such plans.** 30 of the 76 real strategies break the limit. Soft stints longer
   than 20 laps: 30 % (2023), 21 % (2024), 42 % (2025), 41 % (2026). The limit was chosen on
   2023–2024, and 2026 has about three times as many soft stints as 2024 (317 against 107).
3. **Looser limits remove most of the loss** (points per decision against the usual plan, judged in
   the same world; 90 % interval by race):

   | Limits (soft/medium/hard) | 2026, SC/VSC (76) | 2026, all (217) | 2025, all (406) |
   |---|---|---|---|
   | 20/42/55 (present) | −0.87 (−1.66 to +0.15) | −0.04 | +1.56 |
   | 30/42/55 | −0.26 (−0.80 to +0.61) | +0.33 | +1.62 |
   | 35/55/70 | −0.09 (−0.61 to +0.71) | +0.43 | +1.64 |

   The change from 20/42/55 to 35/55/70 is +0.78 (+0.34 to +1.22) on the 76 decisions, +0.47
   (+0.25 to +0.71) on all of 2026 and +0.08 (0.00 to +0.16) on 2025.

## Is the judging world too kind to old tyres?

Partly. Against their own laps at tyre age 6–15, real cars on softs older than 15 laps in 2026 were
0.1 to 0.4 s per lap slower than the judging world's curve says. The planner's curve does not have
this fault up to 40 laps. With 0.4 s per lap added to every soft lap beyond 15, the harshest value,
looser limits still help: +0.45 (+0.20 to +0.71) on the 76 decisions. The present loss is then
−0.25, not −0.87, so **part of the measured loss comes from the judging world**. Cars that stay out
long are those whose tyres last, so real wear for the others may be worse than measured.

## What it is not

- **Rivals fixed in the judging world:** letting them follow the stop policy changes −0.87 to −0.64.
- **Wrong number of rival stops expected:** giving the planner the rivals' real stops changes its
  expected gain from 0.26 to 0.29.
- **Pit loss** (Milestones 22–24): −0.87 to −0.76.
- **Wrong tyres after red flags:** in the races checked, type and age of the advised cars were right.

Tyre wear is the largest single difference between the planner's and the judging world (−0.87 to
−0.05 when the planner's is used for judging). The planner, trained on 2023–2025, expects 2026 softs
to wear about twice as fast as the judging world does (1.1 against 0.5 s at 20 laps, one circuit).

## Other findings

- The loss itself is uncertain: 9 races, and 2026-19 alone holds 36 of the 66 points.
- 23 of the 76 decisions were taken when the planner saw a green track, mostly the lap after a red
  flag restart. They hold 55 of the 66 points. "SC/VSC advice" is a misleading name for this group.

## Limits

The looser limits were tried after the cause was seen, on seen races. The 2023–2024 comparison of X3
found 30 laps no better than 20 (+0.58 against +0.72), so a change must be chosen on earlier seasons
by a rule fixed beforehand, and confirmed on races not yet scored. Scripts: `data/reports/`
(`swap.py`, `caps.py`, `harsh.py`; not in Git).
