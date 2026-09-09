"""Compound proposal models."""

from fastapi_mongo_base.models import TenantUserEntity
from sqlalchemy import select

from apps.transaction.models import Transaction

from .schemas import CompoundProposalSchema


class CompoundProposal(CompoundProposalSchema, TenantUserEntity):
    """CompoundProposal model."""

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
