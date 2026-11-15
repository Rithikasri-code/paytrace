from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, HTTPException, Response

from app.bank.runtime import get_bank
from app.schemas import FaultArmRequest, RandomizeRequest, SimulationStateResponse
from app.simulation.control import (
    arm_scenario,
    randomize,
    reset_simulation,
    simulation_snapshot,
)
from app.simulation.scenarios import (
    APP_SCENARIOS,
    BANK_SCENARIOS,
    SCENARIO_DESCRIPTIONS,
    Scenario,
)

router = APIRouter(prefix="/api/simulation", tags=["simulation"])

_REFUND_RESOLVE = (
    "POST /api/payments/{payment_id}/refunds/{refund_id}/resolve"
)

_TRIGGERS = {
    Scenario.TIMEOUT_AFTER_DEBIT: "arm, then POST /api/payments",
    Scenario.DUPLICATE_REQUEST: "arm, then POST /api/payments (the app retries the bank call once)",
    Scenario.APP_CRASH_MIDWAY: "arm, then POST /api/payments, then POST /api/payments/{id}/resolve",
    Scenario.LATE_CONFIRMATION: "arm, then POST /api/payments, then POST /api/payments/{id}/resolve",
    Scenario.STATEMENT_DELAY: "arm, then POST /api/payments, then GET /api/simulation/statement",
    Scenario.REFUND_TIMEOUT_AFTER_SETTLE: (
        "settle a payment, arm, then POST /api/payments/{id}/refunds, then "
        + _REFUND_RESOLVE
    ),
    Scenario.REFUND_CRASH_AFTER_SETTLE: (
        "settle a payment, arm, then POST /api/payments/{id}/refunds, then "
        + _REFUND_RESOLVE
    ),
}


def _state() -> SimulationStateResponse:
    snapshot = simulation_snapshot()
    return SimulationStateResponse(
        armed=snapshot["armed"],  # type: ignore[arg-type]
        seed=snapshot["seed"],  # type: ignore[arg-type]
        bank_total_paise=get_bank().total_balance(),
    )


@router.get("/scenarios")
def list_scenarios() -> list[dict[str, object]]:
    """Every failure scenario in the phase, including the refund drill."""
    scenarios: list[dict[str, object]] = []
    for scenario in Scenario:
        if scenario is Scenario.NONE:
            continue
        scenarios.append(
            {
                "name": scenario.value,
                "description": SCENARIO_DESCRIPTIONS[scenario],
                "side": "bank" if scenario in BANK_SCENARIOS else "app",
                "injectable": True,
                "trigger": _TRIGGERS[scenario],
            }
        )
    scenarios.append(
        {
            "name": "partial_refund",
            "description": (
                "Refund part of a settled payment, then try a second refund that "
                "would exceed the original amount."
            ),
            "side": "app",
            "injectable": False,
            "trigger": "POST /api/payments/{id}/refunds twice",
        }
    )
    return scenarios


@router.get("/state", response_model=SimulationStateResponse)
def get_state() -> SimulationStateResponse:
    return _state()


@router.post("/faults", response_model=SimulationStateResponse)
def arm_fault(payload: FaultArmRequest) -> SimulationStateResponse:
    try:
        arm_scenario(payload.scenario, payload.times)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _state()


@router.post("/randomize", response_model=SimulationStateResponse)
def enable_random_faults(payload: RandomizeRequest) -> SimulationStateResponse:
    randomize(payload.seed)
    return _state()


@router.post("/reset", response_model=SimulationStateResponse)
def reset() -> SimulationStateResponse:
    reset_simulation()
    return _state()


@router.get("/bank")
def get_bank_state() -> dict[str, object]:
    """The bank's own books, for inspection. The app never reads these tables."""
    return get_bank().summary()


@router.get("/statement")
def get_statement(as_of: datetime | None = None) -> Response:
    """The bank's CSV statement, ordered by arrival as the feed delivered it."""
    body = get_bank().export_statement_csv(as_of=as_of)
    return Response(
        content=body,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="bank-statement.csv"'},
    )
