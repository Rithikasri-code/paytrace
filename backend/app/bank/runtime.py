from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.bank.service import SimulatedBank
from app.config import get_settings

_factory: sessionmaker[Session] | None = None
_bank: SimulatedBank | None = None


def configure_bank_session_factory(factory: sessionmaker[Session]) -> None:
    """Point the bank at a session factory. Tests use the isolated test database."""
    global _factory, _bank
    _factory = factory
    _bank = None


def bank_session_factory() -> sessionmaker[Session]:
    global _factory
    if _factory is None:
        engine = create_engine(get_settings().database_url, pool_pre_ping=True)
        _factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    return _factory


def reset_bank() -> None:
    global _factory, _bank
    _factory = None
    _bank = None


def get_bank() -> SimulatedBank:
    global _bank
    if _bank is None:
        _bank = SimulatedBank(bank_session_factory())
    return _bank
