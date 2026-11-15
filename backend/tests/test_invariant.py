from __future__ import annotations

import sys

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.ledger.integrity import check_integrity
from app.models import Account, AccountType, LedgerEntry
from tests.random_ledger import (
    DEFAULT_OPERATIONS,
    DEFAULT_SEED,
    random_config,
    run_random_scenario,
)

SEED, OPERATIONS = random_config()


def _replay_hint(seed: int, operations: int) -> str:
    return (
        "Randomized ledger check failed. Replay with "
        f"PAYTRACE_RANDOM_SEED={seed} "
        f"PAYTRACE_RANDOM_OPERATIONS={operations}"
    )


def test_random_configuration_reads_environment(monkeypatch):
    monkeypatch.delenv("PAYTRACE_RANDOM_SEED", raising=False)
    monkeypatch.delenv("PAYTRACE_RANDOM_OPERATIONS", raising=False)
    assert random_config() == (DEFAULT_SEED, DEFAULT_OPERATIONS)

    monkeypatch.setenv("PAYTRACE_RANDOM_SEED", "12345")
    monkeypatch.setenv("PAYTRACE_RANDOM_OPERATIONS", "77")
    assert random_config() == (12345, 77)


def run_random_invariant_check(
    session: Session,
    client: TestClient,
    *,
    seed: int,
    operations: int,
) -> None:
    try:
        run = run_random_scenario(
            session, seed=seed, operations=operations, prefix="main"
        )

        report = check_integrity(session)
        assert report.balanced is True
        assert report.difference_paise == 0
        assert report.debit_total_paise == report.credit_total_paise
        assert report.debit_total_paise > 0
        assert report.transaction_count == run.expected_transactions
        assert report.entry_count == run.expected_entries
        assert report.unbalanced_transaction_count == 0
        assert report.empty_transaction_count == 0

        per_transaction = session.execute(
            select(
                LedgerEntry.transaction_id,
                func.sum(
                    case(
                        (LedgerEntry.side == "debit", LedgerEntry.amount_paise),
                        else_=0,
                    )
                ),
                func.sum(
                    case(
                        (LedgerEntry.side == "credit", LedgerEntry.amount_paise),
                        else_=0,
                    )
                ),
            ).group_by(LedgerEntry.transaction_id)
        ).all()
        assert per_transaction
        for _, debit_total, credit_total in per_transaction:
            assert debit_total == credit_total
            assert debit_total > 0

        net_across_accounts = session.scalar(
            select(
                func.sum(
                    case(
                        (LedgerEntry.side == "debit", LedgerEntry.amount_paise),
                        else_=-LedgerEntry.amount_paise,
                    )
                )
            )
        )
        assert net_across_accounts == 0
        assert (
            session.scalar(
                select(func.count())
                .select_from(LedgerEntry)
                .where(LedgerEntry.amount_paise <= 0)
            )
            == 0
        )

        # Independently recompute each account from its entries, then compare
        # with what the HTTP API reports.
        net = func.coalesce(
            func.sum(
                case(
                    (LedgerEntry.side == "debit", LedgerEntry.amount_paise),
                    else_=-LedgerEntry.amount_paise,
                )
            ),
            0,
        )
        rows = session.execute(
            select(Account.id, Account.type, net)
            .outerjoin(LedgerEntry, LedgerEntry.account_id == Account.id)
            .group_by(Account.id, Account.type)
        ).all()
        credit_normal = {
            AccountType.LIABILITY.value,
            AccountType.INCOME.value,
            AccountType.EQUITY.value,
        }
        expected_balances: dict[str, int] = {}
        for account_id, account_type, net_paise in rows:
            value = int(net_paise)
            expected_balances[str(account_id)] = (
                -value if account_type in credit_normal else value
            )

        response = client.get("/api/ledger/accounts")
        assert response.status_code == 200
        api_balances = {
            str(account["id"]): account["balance_paise"] for account in response.json()
        }
        assert api_balances == expected_balances
        assert set(api_balances) == {str(account_id) for account_id in run.account_ids}
        assert len(api_balances) == len(run.account_ids)
    except Exception:
        print(f"\n{_replay_hint(seed, operations)}", file=sys.stderr)
        raise


def test_balance_invariant_survives_random_operations(
    session: Session, client: TestClient
):
    run_random_invariant_check(session, client, seed=SEED, operations=OPERATIONS)


def test_random_failure_prints_the_replay_hint(
    session: Session, client: TestClient, monkeypatch, capsys
):
    def explode(*args, **kwargs):
        raise AssertionError("forced failure")

    monkeypatch.setattr("tests.test_invariant.run_random_scenario", explode)

    with pytest.raises(AssertionError, match="forced failure"):
        run_random_invariant_check(session, client, seed=99, operations=7)

    stderr = capsys.readouterr().err
    assert "PAYTRACE_RANDOM_SEED=99" in stderr
    assert "PAYTRACE_RANDOM_OPERATIONS=7" in stderr


def test_random_scenario_replays_from_the_same_seed(session: Session):
    first = run_random_scenario(session, seed=20260214, operations=40, prefix="replay-a")
    second = run_random_scenario(
        session, seed=20260214, operations=40, prefix="replay-b"
    )

    assert first.fingerprint == second.fingerprint
    assert first.expected_transactions == second.expected_transactions
    assert first.expected_entries == second.expected_entries
    assert check_integrity(session).balanced is True
