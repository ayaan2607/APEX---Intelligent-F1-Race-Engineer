# APEX progress

Last updated: 2026-12-15.

## Status

| Milestone | Status |
|---|---|
| 0–11 | Done, committed and pushed |
| 12 Race simulation | Done, committed (`6d2609f`), pushed. Its published results were corrected in Milestone 13 after an engine bug fix |
| **13 M04 dynamic pit windows** | **Implemented, awaiting review. Not committed or pushed** |
| 14 M05 context-aware optimiser | Not started |

## Milestone 13

Built: mid-race simulation, race snapshots, the rival-response model (`response`
v1), the pit-window evaluator, `strategy.pit_window` (migration 0011),
`apex models response`, `apex strategy windows` and `apex strategy backtest`.

2025 backtest (137 undercuts, models fitted on 2023–2024):

- Real later stops known: Brier 0.195, against 0.198 for a gap-only logistic and
  0.250 for the historical rate. Every target met except ECE (0.076, target 0.05;
  chance alone gives about 0.085).
- Response and plans predicted: Brier 0.247, log loss 0.756. Misses its targets:
  overconfident, and worse than the historical rate on log loss.

Details: `docs/models/pit_windows.md`; decisions W1–W7 in the architecture.

## Open points

- **Predicted windows are not calibrated.** Candidates: recalibrate on 2023–2024
  attempts, car-specific plans instead of the circuit's usual plan, and bounding
  probabilities that come out as exactly 0 or 1.
- **Pre-race intervals are too narrow** since the engine fix (50 % intervals cover
  43 % with known strategies and 37 % before the race). The spread needs recalibrating.
- **Overcuts are not backtested.**
- `response` v1 was registered from uncommitted code (`-dirty` code version), as
  `start` v1 was.

## Resuming

```powershell
docker compose up -d --wait
.\.venv\Scripts\alembic current
.\.venv\Scripts\pytest -q
```

`alembic current` should show `0011 (head)`.
