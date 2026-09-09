"""services module."""

import logging
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from apps.transaction import repository as transaction_repository
from apps.transaction.models import Transaction, TransactionNote
from apps.transaction.schemas import TransactionData, TransactionSchema
from core.exceptions import (
    ProposalAlreadyProcessedError,
    ProposalParticipantsEmptyError,
)
from server.db import async_session
from utils.lock import lock_keys

from .account_lock import account_lock_keys, collect_proposal_accounts
from .models import Proposal
from .schemas import ProposalStatus
from .validators import (
    ParticipantWallet,
    check_balances,
    get_participant_wallets,
    validate_leg_amounts,
    validate_participants,
    validate_wallets,
)


async def fail_proposal(
    proposal: Proposal,
    message: str | None = None,
    **kwargs: object,
) -> None:
    """Mark a proposal as failed and log the error message."""
    message_str = (
        "\n".join([message] + [f"{k}: {v}" for k, v in kwargs.items()])
        if message
        else ""
    )
    logging.warning("Error processing proposal %s - %s", proposal.uid, message_str)
    proposal.status = ProposalStatus.error
    await proposal.save_report(message_str, emit=False)
    await proposal.save_and_emit()


async def success_proposal(
    tenant_id: str,
    proposal: Proposal,
    participants_wallets: list[ParticipantWallet],
    session: AsyncSession,
    **kwargs: object,
) -> None:
    """Process a successful proposal by creating transactions and updating balances."""
    async with session.begin():
        meta_data = proposal.meta_data or {}
        balances: dict[str, Decimal] = {}

        latest_transaction = await Transaction.get_latest_transaction(
            proposal.tenant_id,
        )
        previous_chain_hash = latest_transaction.chain_sig if latest_transaction else ""

        for participant in participants_wallets:
            new_balance = (
                (balances.get(participant.wallet.uid) or participant.total)
                + participant.amount
            ).normalize()

            transaction_data = TransactionData(
                tenant_id=tenant_id,
                workspace_id=participant.wallet.workspace_id,
                meta_data=meta_data,
                proposal_id=proposal.uid,
                wallet_id=participant.wallet.uid,
                amount=participant.amount,
                currency=proposal.currency,
                balance=new_balance,
                label=participant.label,
                description=proposal.description,
            )
            transaction_schema = TransactionSchema(
                **transaction_data.model_dump(),
                tx_sig=transaction_data.get_tx_sig(),
                chain_sig=transaction_data.get_chain_sig(previous_chain_hash),
            )
            previous_chain_hash = transaction_schema.chain_sig
            transaction = Transaction(
                **transaction_schema.model_dump(
                    exclude={
                        "note",
                        "created_at",
                        "updated_at",
                    },
                ),
            )
            balances[participant.wallet.uid] = new_balance
            transaction_repository.add(session, transaction)

            if participant.hold:
                logging.info("relaese hold amount: %s", participant.amount)
                await participant.hold.release(-participant.amount)

    if proposal.note:
        for transaction in await proposal.get_transactions():
            note = TransactionNote(
                tenant_id=tenant_id,
                workspace_id=transaction.workspace_id,
                transaction_id=transaction.uid,
                note=proposal.note,
            )
            await note.save()
    proposal.status = ProposalStatus.completed
    await proposal.save_report("Proposal processed successfully", emit=False)
    await proposal.save()


def validate_proposal(proposal: Proposal) -> None:
    """Validate that a proposal is in the correct state to be processed."""
    if proposal.status != "init":
        raise ProposalAlreadyProcessedError(proposal.uid)
    if not proposal.participants:
        raise ProposalParticipantsEmptyError()


async def process_proposal(proposal: Proposal) -> None:
    """Process a proposal by validating it and executing the transaction."""
    logging.info("Processing proposal %s", proposal.uid)
    async with async_session() as session:
        try:
            validate_proposal(proposal)
            keys = account_lock_keys(collect_proposal_accounts(proposal))
            async with lock_keys(keys):
                proposal.status = ProposalStatus.processing
                await proposal.save()

                participants_wallets = await get_participant_wallets(
                    proposal.participants,
                    proposal.tenant_id,
                    proposal.currency,
                )
                validate_wallets(proposal.tenant_id, participants_wallets)
                validate_leg_amounts(proposal.amount, participants_wallets)
                check_balances(participants=participants_wallets)
                validate_participants(participants_wallets, proposal.tenant_id)

                await success_proposal(
                    proposal.tenant_id,
                    proposal,
                    participants_wallets,
                    session,
                )

        except Exception as e:
            import traceback

            traceback_str = "".join(traceback.format_tb(e.__traceback__))

            await session.rollback()
            await fail_proposal(proposal, f"{traceback_str}\n{type(e)}: {e}")
