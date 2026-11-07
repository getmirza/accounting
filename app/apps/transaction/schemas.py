"""schemas module."""

import hashlib
from datetime import datetime
from decimal import Decimal
from typing import Self

from fastapi_mongo_base.schemas import TenantWorkspaceEntitySchema
from pydantic import BaseModel, ConfigDict

from core.enums import TransactionDirection


class TransactionData(TenantWorkspaceEntitySchema):
    """Transaction data schema."""

    proposal_id: str
    wallet_id: str
    amount: Decimal
    currency: str
    balance: Decimal
    label: str | None = None
    description: str | None = None
    note: str | None = None
    kind: str = "transfer"
    hold_id: str | None = None
    held_change: Decimal = Decimal(0)
    held: Decimal | None = None

    def get_tx_sig(self) -> str:
        """Get transaction signature."""
        return hashlib.sha256(
            self.model_dump_json(exclude={"tx_sig", "chain_sig"}).encode(),
        ).hexdigest()

    def get_chain_sig(self, previous_sig: str) -> str:
        """Get chain signature."""
        return hashlib.sha256(f"{previous_sig}{self.get_tx_sig()}".encode()).hexdigest()


class TransactionSchema(TransactionData):
    """Transaction schema."""

    tx_sig: str
    chain_sig: str

    model_config = ConfigDict(from_attributes=True)


class TransactionNoteUpdateSchema(BaseModel):
    """Schema for updating transaction note."""

    note: str


class TransactionExportRow(BaseModel):
    """Flattened transaction row for Excel export."""

    uid: str
    created_at: datetime
    direction: str
    amount: Decimal
    currency: str
    balance: Decimal
    wallet_id: str
    label: str = ""
    description: str = ""
    note: str = ""
    proposal_id: str

    @classmethod
    def from_transaction(
        cls,
        transaction: TransactionSchema,
        *,
        note: str | None = None,
    ) -> Self:
        """Build an export row from a transaction entity."""
        amount = transaction.amount
        if amount > 0:
            direction = TransactionDirection.DEPOSIT.value
        elif amount < 0:
            direction = TransactionDirection.WITHDRAW.value
        else:
            direction = "neutral"
        return cls(
            uid=transaction.uid,
            created_at=transaction.created_at,
            direction=direction,
            amount=amount,
            currency=transaction.currency,
            balance=transaction.balance,
            wallet_id=transaction.wallet_id,
            label=transaction.label or "",
            description=transaction.description or "",
            note=note or "",
            proposal_id=transaction.proposal_id,
        )
