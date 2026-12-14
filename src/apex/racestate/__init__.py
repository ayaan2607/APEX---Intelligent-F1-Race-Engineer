"""Deterministic race-state engine shared by research, replay and live modes."""

from apex.racestate.engine import (
    ENGINE_VERSION,
    Checkpoint,
    ConflictingDuplicate,
    DuplicateDropped,
    EngineConfig,
    EngineOutput,
    RaceStateEngine,
    StateRevised,
    StateUpdate,
    order_key,
)
from apex.racestate.gaps import RACE_EXPECTATIONS, CadenceMonitor, StreamExpectation
from apex.racestate.reducer import apply
from apex.racestate.state import CarState, RaceState, initial_state, state_hash

__all__ = [
    "ENGINE_VERSION",
    "RACE_EXPECTATIONS",
    "CadenceMonitor",
    "CarState",
    "Checkpoint",
    "ConflictingDuplicate",
    "DuplicateDropped",
    "EngineConfig",
    "EngineOutput",
    "RaceState",
    "RaceStateEngine",
    "StateRevised",
    "StateUpdate",
    "StreamExpectation",
    "apply",
    "initial_state",
    "order_key",
    "state_hash",
]
