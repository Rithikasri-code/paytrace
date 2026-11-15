"""The bank boundary is architectural, so it gets a structural test.

The bank may not import ledger, payment, or app model code. The app may use the
bank gateway, but it may not import the bank's ORM models or name its tables.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from app import models as _models  # noqa: F401  # registers the app-side tables
from app.bank.models import BankBase
from app.db import Base

BACKEND_DIR = Path(__file__).resolve().parents[1]
APP_DIR = BACKEND_DIR / "app"
BANK_DIR = APP_DIR / "bank"

BANK_ALLOWED_APP_PREFIXES = ("app.bank", "app.simulation.scenarios", "app.config")
APP_SIDE_FORBIDDEN_PREFIXES = ("app.bank.models",)


def _imported_modules(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules.append(node.module)
    return modules


def _module_matches(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(prefix + ".")


def test_bank_imports_no_ledger_payment_or_app_model_code():
    offenders: list[tuple[str, str]] = []
    for path in BANK_DIR.rglob("*.py"):
        for module in _imported_modules(path):
            if not module.startswith("app."):
                continue
            if not any(_module_matches(module, allowed) for allowed in BANK_ALLOWED_APP_PREFIXES):
                offenders.append((str(path.relative_to(BACKEND_DIR)), module))

    assert offenders == []


def test_app_side_never_imports_the_bank_orm_models():
    offenders: list[tuple[str, str]] = []
    for path in APP_DIR.rglob("*.py"):
        if BANK_DIR in path.parents:
            continue
        for module in _imported_modules(path):
            if any(_module_matches(module, prefix) for prefix in APP_SIDE_FORBIDDEN_PREFIXES):
                offenders.append((str(path.relative_to(BACKEND_DIR)), module))

    assert offenders == []


def test_app_side_never_names_a_bank_table():
    pattern = re.compile(
        r"\bbank\.(bank_accounts|bank_transfers|bank_statement_lines)\b"
    )
    offenders: list[str] = []
    for path in APP_DIR.rglob("*.py"):
        if BANK_DIR in path.parents:
            continue
        if pattern.search(path.read_text(encoding="utf-8")):
            offenders.append(str(path.relative_to(BACKEND_DIR)))

    assert offenders == []


def test_the_two_metadatas_share_nothing():
    bank_tables = set(BankBase.metadata.tables)
    app_tables = set(Base.metadata.tables)

    assert BankBase.metadata.schema == "bank"
    assert bank_tables == {
        "bank.bank_accounts",
        "bank.bank_transfers",
        "bank.bank_statement_lines",
    }
    assert bank_tables.isdisjoint(app_tables)
    assert all(not table.startswith("bank.") for table in app_tables)
    assert {"payments", "refunds", "accounts", "ledger_transactions", "ledger_entries"} <= app_tables
