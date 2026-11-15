from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class BankTransferStatus(StrEnum):
    PENDING = "pending"
    SETTLED = "settled"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class BankTransferView:
    reference: str
    status: BankTransferStatus
    actual_status: BankTransferStatus
    amount_paise: int
    failure_reason: str | None

    @property
    def settled(self) -> bool:
        return self.status is BankTransferStatus.SETTLED
