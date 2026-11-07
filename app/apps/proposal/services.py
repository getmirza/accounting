"""services module."""

import logging
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from apps.transaction import repository as transaction_repository
from apps.transaction.models import Transaction, TransactionNote
from apps.transaction.schemas import TransactionData, TransactionSchema
from core.exceptions import ProposalParticipantsEmptyError
from server.db import async_session
from utils.lock import lock_keys

from .account_lock import account_lock_keys, collect_proposal_accounts
from .execution import (
    CLAIMABLE_STATUSES,
    check_hold_captures,
    claim_for_processing,
    held_change,
    mark_completed,
    may_mark_failed,
    release_holds_after_commit,
    reload_status,
    run_after_commit,
)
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


async def write_ledger_rows(
    tenant_id: str,
    proposal: Proposal,
    participants_wallets: list[ParticipantWallet],
    session: AsyncSession,
) -> None:
    """Write one ledger row per participant in a single SQL transaction."""
    async with session.begin():
        meta_data = proposal.meta_data or {}
        balances: dict[str, Decimal] = {}
        helds: dict[str, Decimal] = {}

        latest_transaction = await Transaction.get_latest_transaction(
            proposal.tenant_id,
        )
        previous_chain_hash = latest_transaction.chain_sig if latest_transaction else ""

        for participant in participants_wallets:
            uid = participant.wallet.uid
            # A default, not `or`: a running balance of exactly 0 is real.
            current = balances.get(uid, participant.total)
            new_balance = (current + participant.amount).normalize()
            change = held_change(participant)
            new_held = (helds.get(uid, participant.held) + change).normalize()

            transaction_data = TransactionData(
                tenant_id=tenant_id,
                workspace_id=participant.wallet.workspace_id,
                meta_data=meta_data,
                proposal_id=proposal.uid,
                wallet_id=uid,
                amount=participant.amount,
                currency=proposal.currency,
                balance=new_balance,
                label=participant.label,
                description=proposal.description,
                hold_id=participant.hold.uid if participant.hold else None,
                held_change=change,
                held=new_held,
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
            balances[uid] = new_balance
            helds[uid] = new_held
            transaction_repository.add(session, transaction)


async def attach_notes(tenant_id: str, proposal: Proposal) -> None:
    """Attach the proposal note to each of its ledger rows."""
    for transaction in await proposal.get_transactions():
        note = TransactionNote(
            tenant_id=tenant_id,
            workspace_id=transaction.workspace_id,
            transaction_id=transaction.uid,
            note=proposal.note,
        )
        await note.save()


async def finish_proposal(
    proposal: Proposal, participants_wallets: list[ParticipantWallet]
) -> None:
    """Post-commit steps. The money has moved; nothing here can undo it."""
    await release_holds_after_commit(proposal.uid, participants_wallets)
    if proposal.note:
        await run_after_commit(
            "notes",
            proposal.uid,
            lambda: attach_notes(proposal.tenant_id, proposal),
        )
    await mark_completed(proposal, "Proposal processed successfully")


def validate_proposal(proposal: Proposal) -> None:
    """Validate that a proposal has something to process."""
    if not proposal.participants:
        raise ProposalParticipantsEmptyError()


async def process_proposal(proposal: Proposal) -> None:
    """
    Run a proposal once: claim, check, write the ledger, then finish.

    See `apps/proposal/execution.py` for why the steps are in this order.
    """
    logging.info("Processing proposal %s", proposal.uid)
    if proposal.status not in CLAIMABLE_STATUSES:
        # Already processing or finished: starting it again changes nothing.
        return
    claimed = committed = False
    async with async_session() as session:
        try:
            validate_proposal(proposal)
            keys = account_lock_keys(collect_proposal_accounts(proposal))
            async with lock_keys(keys):
                if not await claim_for_processing(proposal):
                    await reload_status(proposal)
                    return
                claimed = True

                participants_wallets = await get_participant_wallets(
                    proposal.participants,
                    proposal.tenant_id,
                    proposal.currency,
                )
                validate_wallets(proposal.tenant_id, participants_wallets)
                validate_leg_amounts(proposal.amount, participants_wallets)
                check_balances(participants=participants_wallets)
                validate_participants(participants_wallets, proposal.tenant_id)
                check_hold_captures(participants_wallets)

                await write_ledger_rows(
                    proposal.tenant_id,
                    proposal,
                    participants_wallets,
                    session,
                )
                committed = True
                await finish_proposal(proposal, participants_wallets)

        except Exception as e:
            if committed:
                # finish_proposal never raises; this is a last safety net so a
                # committed transfer is never labelled an error.
                logging.exception("after-commit step raised for %s", proposal.uid)
                return
            import traceback

            traceback_str = "".join(traceback.format_tb(e.__traceback__))

            await session.rollback()
            report = f"{traceback_str}\n{type(e)}: {e}"
            if await may_mark_failed(proposal, claimed=claimed, report=report):
                await fail_proposal(proposal, report)
