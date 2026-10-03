"""Compound proposal models."""

from typing import ClassVar

from fastapi_mongo_base.models import TenantUserEntity
from pymongo import ASCENDING, IndexModel
from sqlalchemy import select

from apps.transaction.models import Transaction

from .schemas import CompoundProposalSchema


class CompoundProposal(CompoundProposalSchema, TenantUserEntity):
    """CompoundProposal model."""

    class Settings:
        """Indexes supporting tenant-scoped idempotent settlements."""

        indexes: ClassVar[list[IndexModel]] = [
            *TenantUserEntity.Settings.indexes,
            IndexModel(
                [("tenant_id", ASCENDING), ("idempotency_key", ASCENDING)],
                unique=True,
                partialFilterExpression={"idempotency_key": {"$type": "string"}},
            ),
        ]

    async def get_transactions(self) -> list[Transaction]:
        """Get all SQL transactions created for this compound proposal."""
        from server.db import async_session

        async with async_session() as session:
            query = select(Transaction).where(Transaction.proposal_id == self.uid)
            result = await session.execute(query)
            return result.scalars().all()

    async def start_processing(self) -> None:
        """Start processing the compound proposal."""
        from .services import process_compound_proposal

        await process_compound_proposal(self)
