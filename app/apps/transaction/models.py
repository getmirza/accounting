"""models module."""

import logging
from decimal import Decimal
from typing import Optional

from fastapi_mongo_base.models import TenantWorkspaceEntity
from fastapi_mongo_base.sql import ImmutableMixin
from fastapi_mongo_base.sql import TenantWorkspaceEntity as TenantWorkspaceEntitySQL
from sqlalchemy import func
from sqlalchemy.orm import Mapped, mapped_column

from core.enums import TransactionDirection

TRANSFER_KIND = "transfer"
HOLD_KIND = "hold"


class Transaction(TenantWorkspaceEntitySQL, ImmutableMixin):
    """Transaction model."""

    proposal_id: Mapped[str] = mapped_column(index=True)
    wallet_id: Mapped[str] = mapped_column(index=True)
    amount: Mapped[Decimal] = mapped_column(onupdate=None)
    currency: Mapped[str] = mapped_column(index=True)
    balance: Mapped[Decimal]
    label: Mapped[str | None]
    description: Mapped[str | None]
    # Held amounts live in the ledger (docs/finance/HELD_LEDGER_2026-11.md):
    # "hold" rows move only `held`; transfer rows may capture a hold.
    kind: Mapped[str] = mapped_column(
        default=TRANSFER_KIND, server_default=TRANSFER_KIND, index=True
    )
    hold_id: Mapped[str | None] = mapped_column(default=None, index=True)
    held_change: Mapped[Decimal] = mapped_column(default=Decimal(0), server_default="0")
    held: Mapped[Decimal | None] = mapped_column(default=None)

    tx_sig: Mapped[str] = mapped_column(index=True)
    chain_sig: Mapped[str] = mapped_column(index=True)

    @classmethod
    def _build_extra_filters(cls, **kwargs: object) -> list:
        direction = kwargs.pop("direction", None)
        include_holds = bool(kwargs.pop("include_holds", False))
        amount_from = kwargs.pop("amount_from", None)
        amount_to = kwargs.pop("amount_to", None)

        extra_filters: list = []
        if not include_holds:
            extra_filters.append(cls.kind != HOLD_KIND)
        if direction == TransactionDirection.DEPOSIT:
            extra_filters.append(cls.amount > 0)
        elif direction == TransactionDirection.WITHDRAW:
            extra_filters.append(cls.amount < 0)

        use_absolute_amount = direction is None and (
            amount_from is not None or amount_to is not None
        )
        if use_absolute_amount:
            if amount_from is not None:
                extra_filters.append(func.abs(cls.amount) >= amount_from)
            if amount_to is not None:
                extra_filters.append(func.abs(cls.amount) <= amount_to)
        else:
            if amount_from is not None:
                extra_filters.append(cls.amount >= amount_from)
            if amount_to is not None:
                extra_filters.append(cls.amount <= amount_to)

        extra_filters.extend(super()._build_extra_filters(**kwargs))
        return extra_filters

    async def get_note(self) -> str | None:
        """Get transaction note."""
        try:
            note: list[TransactionNote] = await TransactionNote.list_items(
                transaction_id=self.uid,
                workspace_id=self.workspace_id,
                tenant_id=self.tenant_id,
            )

            if note:
                return note[0].note
        except Exception:
            # Handle or log the exception
            logging.exception("An error occurred")
            return None

        return None

    @classmethod
    async def get_latest_transaction(cls, tenant_id: str) -> Optional["Transaction"]:
        """Get the latest transaction for a tenant."""
        from sqlalchemy import desc, select

        from server.db import async_session

        async with async_session() as session:
            stmt = (
                select(cls)
                .where(cls.tenant_id == tenant_id)
                .order_by(desc(cls.created_at))
                .limit(1)
            )
            result = await session.execute(stmt)
            transaction = result.scalar_one_or_none()
            return transaction


class TransactionNote(TenantWorkspaceEntity):
    """Transaction note model."""

    transaction_id: str
    note: str
