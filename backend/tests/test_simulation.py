"""Deterministic fault selection and the simulation control endpoints.

The same seed and the same bank reference always produce the same fault, so a
run can be replayed exactly. Arming a fault consumes it once, like a one-shot
injection point.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.bank.service import SimulatedBank
from app.simulation.scenarios import PAYMENT_SCENARIOS, Scenario, select_scenario
from tests.helpers import assert_money_conserved, seed_wallet

# Seed 2 over these twelve references happens to include every scenario. The
# test computes the expectations rather than hard-coding the outcomes, so it
# also proves the run follows the seed.
SEED = 2
KEYS = [f"seed-{index}" for index in range(12)]

_RESULT_STATUS = {
    Scenario.NONE: "succeeded",
    Scenario.DUPLICATE_REQUEST: "succeeded",
    Scenario.STATEMENT_DELAY: "succeeded",
    Scenario.TIMEOUT_AFTER_DEBIT: "pending",
    Scenario.LATE_CONFIRMATION: "failed",
}


def _submit(client: TestClient, wallet, key: str, amount_paise: int = 1_000):
    return client.post(
        "/api/payments",
        json={
            "request_key": key,
            "payer_account_id": str(wallet.customer.id),
            "payee_account_id": str(wallet.merchant.id),
            "amount_paise": amount_paise,
        },
    )


def test_seeded_choice_is_replayable_and_independent_of_order():
    ordered = [select_scenario(SEED, f"pay:{key}") for key in KEYS]

    assert ordered == [select_scenario(SEED, f"pay:{key}") for key in KEYS]
    # Reversing the order of the calls does not change any answer.
    assert list(reversed(ordered)) == [
        select_scenario(SEED, f"pay:{key}") for key in reversed(KEYS)
    ]
    assert set(ordered) == set(PAYMENT_SCENARIOS) | {Scenario.NONE}


def test_arming_a_fault_consumes_it_once(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)

    armed = client.post(
        "/api/simulation/faults", json={"scenario": "timeout_after_debit"}
    )
    assert armed.status_code == 200
    assert armed.json()["armed"] == ["timeout_after_debit"]

    first = _submit(client, wallet, "armed-1")
    second = _submit(client, wallet, "armed-2")

    assert first.json()["status"] == "pending"
    assert second.json()["status"] == "succeeded"
    state = client.get("/api/simulation/state").json()
    assert state["armed"] == []
    assert state["seed"] is None
    assert state["bank_total_paise"] == 100_000


def test_randomized_mode_replays_every_scenario_end_to_end(
    client: TestClient, session: Session, bank: SimulatedBank, clean_db: Engine
):
    wallet = seed_wallet(session, bank=bank)
    randomized = client.post("/api/simulation/randomize", json={"seed": SEED})
    assert randomized.status_code == 200
    assert randomized.json()["seed"] == SEED

    expected = {key: select_scenario(SEED, f"pay:{key}") for key in KEYS}
    assert set(expected.values()) == set(PAYMENT_SCENARIOS) | {Scenario.NONE}

    payment_ids: dict[str, str] = {}
    for key in KEYS:
        scenario = expected[key]
        response = _submit(client, wallet, key)

        if scenario is Scenario.APP_CRASH_MIDWAY:
            assert response.status_code == 503, response.text
            with clean_db.connect() as connection:
                payment_ids[key] = str(
                    connection.scalar(
                        text("SELECT id FROM payments WHERE request_key = :key"),
                        {"key": key},
                    )
                )
            continue

        assert response.status_code == 201, response.text
        assert response.json()["status"] == _RESULT_STATUS[scenario], (
            key,
            scenario,
            response.json(),
        )
        payment_ids[key] = response.json()["id"]

    for key in KEYS:
        if expected[key] is Scenario.NONE or expected[key] in {
            Scenario.DUPLICATE_REQUEST,
            Scenario.STATEMENT_DELAY,
        }:
            continue
        resolved = client.post(f"/api/payments/{payment_ids[key]}/resolve")
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["status"] == "succeeded"

    # One opening journal plus one settling journal per payment.
    with clean_db.connect() as connection:
        assert (
            connection.scalar(text("SELECT count(*) FROM ledger_transactions")) == 13
        )
        assert (
            connection.scalar(text("SELECT count(*) FROM payments")) == 12
        )
        assert connection.scalar(text("SELECT count(*) FROM refunds")) == 0
    assert bank.summary()["total_balance_paise"] == 100_000  # type: ignore[index]
    assert_money_conserved(client, bank, expected_bank_total=100_000)


def test_reset_clears_the_armed_queue_and_the_seed(client: TestClient):
    client.post(
        "/api/simulation/faults",
        json={"scenario": "late_confirmation", "times": 3},
    )
    client.post("/api/simulation/randomize", json={"seed": 11})
    assert client.get("/api/simulation/state").json()["armed"] == [
        "late_confirmation"
    ] * 3

    reset = client.post("/api/simulation/reset")

    assert reset.status_code == 200
    assert reset.json()["armed"] == []
    assert reset.json()["seed"] is None


def test_scenario_catalog_lists_every_injectable_fault(client: TestClient):
    expected = {
        "timeout_after_debit": "bank",
        "duplicate_request": "app",
        "app_crash_midway": "app",
        "late_confirmation": "bank",
        "statement_out_of_order": "bank",
        "partial_refund": "app",
        "refund_timeout_after_settle": "bank",
        "refund_crash_after_settle": "app",
    }

    response = client.get("/api/simulation/scenarios")

    assert response.status_code == 200
    catalog = {entry["name"]: entry for entry in response.json()}
    assert set(catalog) == set(expected)
    for name, side in expected.items():
        assert catalog[name]["side"] == side
        assert catalog[name]["injectable"] is (name != "partial_refund")
        assert catalog[name]["description"]
        assert catalog[name]["trigger"]


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/api/simulation/faults", {"scenario": "none"}),
        ("/api/simulation/faults", {"scenario": "not_a_scenario"}),
        ("/api/simulation/faults", {"scenario": "timeout_after_debit", "times": 0}),
        ("/api/simulation/faults", {"scenario": "timeout_after_debit", "times": 101}),
        ("/api/simulation/faults", {"scenario": "timeout_after_debit", "extra": 1}),
        ("/api/simulation/randomize", {}),
        ("/api/simulation/randomize", {"seed": "not-a-number"}),
    ],
)
def test_invalid_control_requests_are_rejected(
    client: TestClient, path: str, payload: dict[str, object]
):
    response = client.post(path, json=payload)

    assert response.status_code == 422, response.text


def test_bank_endpoint_shows_suspense_while_a_payment_is_in_flight(
    client: TestClient, session: Session, bank: SimulatedBank
):
    wallet = seed_wallet(session, bank=bank)
    client.post(
        "/api/simulation/faults", json={"scenario": "timeout_after_debit"}
    )
    assert _submit(client, wallet, "in-flight", 4_000).json()["status"] == "pending"

    snapshot = client.get("/api/simulation/bank").json()

    assert snapshot["total_balance_paise"] == 100_000
    balances = {account["code"]: account["balance_paise"] for account in snapshot["accounts"]}
    assert balances["wallet:asha"] == 96_000
    assert balances["wallet:chai-point"] == 0
    assert balances["__bank_suspense__"] == 4_000
