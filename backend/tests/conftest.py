from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.bank.runtime import (
    configure_bank_session_factory,
    get_bank,
    reset_bank,
)
from app.bank.service import SimulatedBank
from app.config import get_settings
from app.simulation.control import reset_simulation

BACKEND_DIR = Path(__file__).resolve().parents[1]
TEST_DATABASE_URL = get_settings().test_database_url

# Order matters only for readability; one TRUNCATE covers every table.
TABLES = ("refunds", "payments", "ledger_entries", "ledger_transactions", "accounts")
BANK_TABLES = (
    "bank.bank_statement_lines",
    "bank.bank_transfers",
    "bank.bank_accounts",
)


def _ensure_database_exists(database_url: str) -> None:
    """Create the test database when an existing volume predates init.sql.

    init.sql only runs when PostgreSQL initializes a new data volume. Connecting
    to the maintenance database and checking the catalog makes the suite work on
    both fresh and pre-existing volumes. The role needs CREATEDB only when the
    database is missing.
    """
    url = make_url(database_url)
    database = url.database
    if not database:
        raise RuntimeError("TEST_DATABASE_URL must include a database name")

    admin_engine = create_engine(
        url.set(database="postgres"), isolation_level="AUTOCOMMIT"
    )
    find_database = text("SELECT 1 FROM pg_database WHERE datname = :name")
    # Identifier quoting is needed because CREATE DATABASE cannot bind identifiers.
    quoted_database = '"' + database.replace('"', '""') + '"'

    try:
        with admin_engine.connect() as connection:
            exists = connection.scalar(find_database, {"name": database})
            if not exists:
                try:
                    connection.execute(text(f"CREATE DATABASE {quoted_database}"))
                except DBAPIError:
                    # A parallel test session may have won the race.
                    with admin_engine.connect() as check:
                        if not check.scalar(find_database, {"name": database}):
                            raise
    finally:
        admin_engine.dispose()


@pytest.fixture(scope="session")
def db_engine() -> Iterator[Engine]:
    _ensure_database_exists(TEST_DATABASE_URL)

    admin_engine = create_engine(TEST_DATABASE_URL, isolation_level="AUTOCOMMIT")
    try:
        with admin_engine.connect() as connection:
            connection.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            connection.execute(text("CREATE SCHEMA public"))
            # The bank schema is created by 0003 and must be reset too, or the
            # migration would collide with tables left by a previous session.
            connection.execute(text("DROP SCHEMA IF EXISTS bank CASCADE"))
    finally:
        admin_engine.dispose()

    alembic_config = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    alembic_config.set_main_option(
        "sqlalchemy.url", TEST_DATABASE_URL.replace("%", "%%")
    )
    command.upgrade(alembic_config, "head")

    engine = create_engine(TEST_DATABASE_URL)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def clean_db(db_engine: Engine) -> Iterator[Engine]:
    # The production role cannot delete ledger, payment, or refund rows. Test
    # cleanup runs against a dedicated test database and briefly disables
    # triggers to reset it.
    with db_engine.begin() as connection:
        for table in TABLES:
            connection.execute(text(f'ALTER TABLE "{table}" DISABLE TRIGGER USER'))
        connection.execute(
            text(
                "TRUNCATE "
                + ", ".join((*TABLES, *BANK_TABLES))
                + " RESTART IDENTITY"
            )
        )
        for table in TABLES:
            connection.execute(text(f'ALTER TABLE "{table}" ENABLE TRIGGER USER'))
    yield db_engine


@pytest.fixture()
def bank(clean_db: Engine) -> Iterator[SimulatedBank]:
    """A bank gateway bound to the isolated test database.

    Its tables are in the separate `bank` schema. The app reaches it only
    through this gateway, never through its tables.
    """
    testing_session = sessionmaker(
        bind=clean_db, expire_on_commit=False, autoflush=False
    )
    configure_bank_session_factory(testing_session)
    reset_simulation()
    try:
        yield get_bank()
    finally:
        reset_bank()
        reset_simulation()


@pytest.fixture()
def session(clean_db: Engine) -> Iterator[Session]:
    testing_session = sessionmaker(
        bind=clean_db, expire_on_commit=False, autoflush=False
    )
    with testing_session() as db_session:
        yield db_session
        db_session.rollback()


@pytest.fixture()
def client(clean_db: Engine, bank: SimulatedBank) -> Iterator[TestClient]:
    from app.db import get_session
    from app.main import app

    testing_session = sessionmaker(
        bind=clean_db, expire_on_commit=False, autoflush=False
    )

    def override_get_session() -> Iterator[Session]:
        with testing_session() as db_session:
            yield db_session

    app.dependency_overrides[get_session] = override_get_session
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
