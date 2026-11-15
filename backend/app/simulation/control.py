from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass, field

from app.simulation.scenarios import (
    REFUND_SCENARIOS,
    Scenario,
    parse_scenario,
    select_scenario,
)


@dataclass
class SimulationSnapshot:
    armed: list[str]
    seed: int | None

    def as_dict(self) -> dict[str, object]:
        return {"armed": list(self.armed), "seed": self.seed}


@dataclass
class _Control:
    lock: threading.Lock = field(default_factory=threading.Lock)
    # Payment faults and refund faults are separate queues. A refund drill must
    # never be consumed by the next payment, and vice versa.
    armed: deque[Scenario] = field(default_factory=deque)
    refund_armed: deque[Scenario] = field(default_factory=deque)
    seed: int | None = None

    def arm(self, scenario: Scenario, times: int = 1) -> None:
        if times < 1:
            raise ValueError("times must be at least 1")
        with self.lock:
            target = self.refund_armed if scenario in REFUND_SCENARIOS else self.armed
            target.extend([scenario] * times)

    def randomize(self, seed: int) -> None:
        with self.lock:
            self.seed = seed

    def reset(self) -> None:
        with self.lock:
            self.armed.clear()
            self.refund_armed.clear()
            self.seed = None

    def decide(self, reference: str) -> Scenario:
        with self.lock:
            if self.armed:
                return self.armed.popleft()
            if self.seed is not None:
                return select_scenario(self.seed, reference)
            return Scenario.NONE

    def decide_refund(self) -> Scenario:
        with self.lock:
            if self.refund_armed:
                return self.refund_armed.popleft()
            return Scenario.NONE

    def snapshot(self) -> SimulationSnapshot:
        with self.lock:
            return SimulationSnapshot(
                armed=[
                    scenario.value
                    for scenario in (*self.armed, *self.refund_armed)
                ],
                seed=self.seed,
            )


_CONTROL = _Control()


def arm_scenario(value: object, times: int = 1) -> Scenario:
    scenario = parse_scenario(value)
    if scenario is Scenario.NONE:
        raise ValueError("arming 'none' is meaningless; reset to disable faults")
    _CONTROL.arm(scenario, times)
    return scenario


def randomize(seed: int) -> None:
    _CONTROL.randomize(seed)


def reset_simulation() -> None:
    _CONTROL.reset()


def decide_scenario(reference: str) -> Scenario:
    return _CONTROL.decide(reference)


def decide_refund_scenario() -> Scenario:
    """The next armed refund fault, if any. Seeds never choose refund faults."""
    return _CONTROL.decide_refund()


def simulation_snapshot() -> dict[str, object]:
    return _CONTROL.snapshot().as_dict()
