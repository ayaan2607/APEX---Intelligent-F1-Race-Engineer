# APEX progress

Last updated: 2026-12-15.

## Status

| Milestone | Status |
|---|---|
| 0–11 | Done, committed and pushed |
| 12 Race simulation | Done, committed (`6d2609f`), pushed. Its published results were corrected in Milestone 13 after an engine bug fix |
| 13 M04 dynamic pit windows | Done, committed (`8d30ecd`), pushed. Calibration step added afterwards (below) |
| 14 M05 context-aware optimiser | Not started |

## Milestone 13

Built: mid-race simulation, race snapshots, the rival-response model (`response`
v1), the pit-window evaluator, `strategy.pit_window` (migration 0011),
`apex models response`, `apex strategy windows` and `apex strategy backtest`.

2025 backtest (137 undercuts, models fitted on 2023–2024):

- Real later stops known: Brier 0.195, against 0.198 for a gap-only logistic and
  0.250 for the historical rate. Every target met except ECE (0.076, target 0.05;
  chance alone gives about 0.085).
- Response and plans predicted, uncorrected: Brier 0.247, log loss 0.756.
  Overconfident, and worse than the historical rate on log loss.

Details: `docs/models/pit_windows.md`; decisions W1–W8 in the architecture.

## Calibration step (after Milestone 13)

- **Windows:** `window_calibration` v1 (`apex strategy calibrate`) corrects undercut
  probabilities. On 2025: Brier 0.204, log loss 0.596, ECE 0.093 (chance level
  0.094). Beats the historical rate; misses the gap-only target (0.0059 worse Brier,
  limit 0.005).
- **Race ranges:** the car-pace spread factor is now 0.5, chosen on 2023–2024. On 2025
  the 50 % intervals cover 47.0 % with known strategies (target met) and 42.7 %
  before the race (missed; 45–55 % wanted).

## Open points

- **Windows add little to the gap alone** for an immediate undercut. Car-specific
  plans and a better response model are the candidates.
- **The correction is untested for later stop laps**, where it extrapolates.
- **Pre-race intervals are still too narrow** at 50 %.
- **Overcuts are not backtested.**
- `start` v1, `response` v1 and `window_calibration` v1 were registered from
  uncommitted code (`-dirty` code version).

## Resuming

```powershell
docker compose up -d --wait
.\.venv\Scripts\alembic current
.\.venv\Scripts\pytest -q
```

`alembic current` should show `0011 (head)`.
