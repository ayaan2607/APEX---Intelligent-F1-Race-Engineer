# Measuring a stop's loss at the same moment (Milestone 24)

Decisions N9–N10. [`neutral-share.md`](neutral-share.md) section 4 found that the loss of a stop
under a safety car or VSC is compared with the field's median on the same *lap number*, which for
cars far apart is another moment of the race.

## 1. The measurement

For a neutralised stop on lap L, the two laps L and L+1 of the stopping car are compared with the
two laps of every car that started a lap within `w` seconds of it, whatever its lap number, and
that did not stop on the lap before, on or after it. The loss is the median difference. Lap starts are the
recorded ones where the race has them (2023 on), otherwise summed lap times. With fewer than two
such cars the stop is left out and counted. Green stops keep the present method. Which stops are
neutralised is decided as before (field median on the lap number), a known weakness.

Variants: `w` = 10, 20, 30 s, each with and without correcting for the cars' difference in green
pace (cars drive to a set time under a neutralisation, so the correction may be wrong there).

## 2. Frozen rules

Written 2026-12-18, before any variant was run on simulated stops and before any was used to
choose or score a model. Already seen: the 20 s variant with pace correction on 2018–2026
(section 4 of `neutral-share.md`).

**Simulated stops.** A lower error on real stops proves nothing, as the measurement also sets the
truth. APEX's race simulator cannot judge this: it neutralises a lap number for all cars at once
and closes the field up, which removes the loss. A small generator on clock time is used instead
(`apex.models.stop_truth`), its settings fixed here:

- 20 cars, 50 laps, green lap 75–100 s, each place 0.12 % slower than the one ahead, 0.4 s noise,
  tyres 0.03 s slower per lap of age; cars do not hold each other up under green;
- one neutralisation per race from 15–75 % of the distance, safety car (240–600 s) or VSC
  (60–180 s) with equal chance. VSC: all cars at 1.35 times the lap time. Safety car: the leader at
  1.6, the others at 1.35 until they reach the car ahead on track;
- every car stops once under green on a random lap; under a neutralisation 40 % also stop at their
  next pit entry. The pits replace 5–15 % of a lap; the green loss is 18–26 s by race, with 1 s of
  noise per stop and 5–30 s more in 5 % of stops;
- the true loss is the time in the pits minus the time the car would have taken on track at its
  speed when entering. Stops during which the track status changes have no clear truth and are
  left out.

200 races (seed 1) choose: a variant is eligible if its mean absolute error and its absolute bias
are both lower than the present method's on the stops every variant can measure. Of the eligible
ones the lowest mean error wins; then the widest window with the same pace setting within 5 % of
it is taken, since it measures more stops. 200 other races (seed 2) must confirm both
improvements. Otherwise the milestone stops here.

**Model.** One share or a share each for safety car and VSC, fitted on the new losses. The kind is
known from 2023, so only 2024 can tell them apart (fitted on 2018–2023): split only if at least
0.5 % better in mean error per race with a neutralised stop, and better in more than half of them.

**Final score, once:** 2025 (models from earlier seasons) and 2026 races 12–23 (models from
2018–2025), both already seen. The planner with the new pit-loss model against the planner with
the present one, all else equal. Both are judged in one simulated world whose pit losses come from
the new measurement, so advice scores are not comparable with Milestones 21 and 22.

| Target | Passes if |
|---|---|
| T1 Simulated stops | confirmed on seed 2 |
| T2 Pit loss on both seasons | all stops the new method measures: lower mean absolute error than the present model, and 80 % ranges holding 75–85 % |
| T3 Advice overall, both seasons | at most 0.05 points per decision lower |
| T4 Advice under SC or VSC, 2026 | no worse than the usual plan (reported either way) |

**Registered** only if T1, T2 and T3 hold. T2 is at risk for a reason this milestone does not
touch: in the earlier look the ranges held only about 70 % of the *green* stops of 2026.

## 3. Result

`apex season stop-check`, neutralised stops that every variant measures (s):

| Method | Seed 1 (1,272 stops): error | Bias | Seed 2 (1,128 stops): error | Bias |
|---|---|---|---|---|
| Present (same lap number) | 6.04 | −2.44 | 5.83 | −2.55 |
| 10 s | 6.07 | −4.63 | 5.67 | −4.13 |
| 10 s, pace | 5.95 | −4.50 | 5.53 | −3.99 |
| 20 s | 5.93 | −4.29 | 5.65 | −3.87 |
| 20 s, pace | 5.74 | −4.12 | 5.48 | −3.75 |
| 30 s | 5.78 | −3.83 | 5.77 | −3.59 |
| 30 s, pace | 5.57 | −3.59 | 5.56 | −3.46 |

| Target | Result |
|---|---|
| T1 Same-moment measurement better on races with a known loss | **Missed**: every variant has a larger bias than the present method |

**No variant is eligible, so the milestone stops here as the rules say.** No model was chosen,
2025 and 2026 were not scored (T2 to T4 not run), nothing is registered, and the present
measurement stays.

**What it shows.** The fault of `neutral-share.md` section 4 is real, but repairing it alone
gains little: at best 8 % less error, with more bias. Both methods miss the known loss by about
6 s. Looked at after the result, so exploratory: by kind the error is 6–7 s under a safety car
and about 4.4 s under a VSC for both. A likely reason is that two laps are too long a window: a
car that stops behind a safety car catches the queue on its out-lap, and a VSC often ends within
the two laps, so part of the loss is gone when it is read. This was not tested.

**Limits.** The generator is simple and its true loss is the time lost in the pits at that
moment, not the time still missing once the track is green again; with the second definition the
biases would differ. It was fixed before the result and is not changed after it. The rules also
said recorded lap starts would be used for real races; as no variant passed, that part was not
built.
