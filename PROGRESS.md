# APEX progress

Last updated: 2026-12-15.

## Status

| Milestone | Status |
|---|---|
| 0–13 | Done, committed and pushed (last: `2cb2289`, calibration step) |
| 14 M05 context-aware optimiser | Done, committed and pushed, awaiting review |

## Milestone 14

Built: the stop policy (`stop_policy` v1), cars that react to safety cars in the engine, the
pit-decision optimiser with sensitivity analysis, `strategy.strategy_evaluation`
(migration 0012), `apex models stop-policy`, `apex strategy optimise` and
`apex strategy evaluate`.

2025, models fitted on 2023–2024, design frozen first, run once:

- Every declared target met; the 80 % forecast (0.048 places worse than the running
  order, limit 0.05) and speed (4.5 s, limit 5 s) only narrowly.
- Optimiser against the circuit's usual plan: +1.56 simulated points per decision
  (90 % interval 0.96 to 2.16).
- Against the teams' real stops: +1.33, but that comes from three races where the replay
  is unrealistic. Without them: −0.10 (−0.38 to 0.18). **No advantage over the teams shown.**

Details: `docs/models/strategy_optimiser.md`; decisions X1–X7 in the architecture.

Data fixes made on the way changed the inputs of Milestones 12 and 13. Both were evaluated
again and their model cards corrected; `window_calibration` v2 replaces v1.

## Open points

- **The feature store holds "no stop" for the first six races of 2023** (OpenF1 has no pit
  records). Fixing it means a rebuild and possibly retraining the tyre and pace models.
- **The replay world is unrealistic when the whole field stops under a late safety car**:
  rivals' stops stay fixed.
- The stop policy predicts too many stops in 2025 (4.1 % of car-laps against 2.8 %), and
  too few on the first lap of a safety car.
- The tyre curve flatters long soft stints; a stint limit guards against it.
- Pre-race intervals are still too narrow at 50 % (44.4 %).
- Overcuts are not backtested; undercut windows add little to the gap alone.
- `start` v1, `response` v1, `window_calibration` v1 and v2, and `stop_policy` v1 were
  registered from uncommitted code (`-dirty` code version).

## Resuming

```powershell
docker compose up -d --wait
.\.venv\Scripts\alembic current
.\.venv\Scripts\pytest -q
```

`alembic current` should show `0012 (head)`.
