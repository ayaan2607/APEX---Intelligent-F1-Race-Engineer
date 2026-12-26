# One race screen, under your control (design, approved 2026-12-26)

## Why

The dashboard did not feel like a tool one controls. A replay began 55 to 60 minutes before the
start of the race, somebody else's run was shown as one's own and vanished with it, the lap box
jumped back by itself, and what belongs to one decision was spread over four pages. The user
wants to feel like the race engineer of one driver: simple, clear, more informative.

## What it does

* **Start:** season, race, driver, Start. Playback begins at lights out, at 1x. Everything else
  (simulated live feed, team, nobody, another first lap) is under "More options".
* **One race screen:** a bar with the race and the controls; below it the running order, the pit
  call and the cars around ours. Full reasons, all rivals and earlier calls open underneath.
* **Controls** act at once and never change by themselves: pause, one lap back or on, lap slider,
  speed. A jump or an end gives up a calculation going on; the others wait for it and say so.
* The lap shown is the one **being driven**, as on television. (The API counts completed laps.)
* After a jump APEX makes a call for that moment, also while paused.
* **End run** asks first; the last picture stays, with "Run it again" and "Choose another race".
* A run started elsewhere is announced, never shown as one's own. Past runs are under History.
* **Your call:** a stop now or later, on a tyre of choice, simulated next to APEX's plan.

## Not in it

Track map, car telemetry, any change to the advice, 2023 (on hold), new packages.

## Rules kept

The label of the data is drawn before any data. What is unknown is shown as unknown. The pit
window shows only laps that were compared, not a band between them. Tyres and flags are never
told apart by colour alone.

## Approaches

1. **Rework the Streamlit pages (chosen):** keeps the API, labels and tests; no new packages.
2. A page of its own in JavaScript: smoother, but a second language and toolchain to maintain.
3. Only repair the faults: fastest, but leaves four pages for one decision.

## How it is known to work

Lights out is found in all 93 stored races. Lap 1 ends 1 to 6 minutes later, except in Monaco 2024
(red flag on lap 1) and Miami 2025 (laps 1 to 24 are missing at the source). A test shows
that a jump gives up a calculation, one that a call follows a jump, one per control. The user's
own steps (British GP 2024, Norris, 1x, lap 1, then moving laps) are repeated in the browser.
