"""Business logic for compound proposal processing."""

import logging
import traceback
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from apps.proposal.account_lock import (
    account_lock_keys,
    collect_compound_proposal_accounts,
)
from apps.proposal.execution import (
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
from apps.proposal.validators import (
    ParticipantWallet,
    check_balances_with_running,
    get_participant_wallets,
    validate_leg_amounts,
    validate_participants,
    validate_wallets,
)
from apps.transaction import repository as transaction_repository
from apps.transaction.models import Transaction, TransactionNote
from apps.transaction.schemas import TransactionData, TransactionSchema
from core.exceptions import (
    CompoundProposalAlreadyProcessedError,
    CompoundProposalLegsEmptyError,
)
from server.db import async_session
from utils.lock import lock_keys

from .models import CompoundProposal
from .schemas import CompoundProposalLeg, CompoundProposalStatus


async def fail_compound_proposal(
    proposal: CompoundProposal,
    message: str | None = None,
) -> None:
    """Mark the compound proposal as error and persist the reason."""
    logging.warning("Error processing compound proposal %s - %s", proposal.uid, message)
    proposal.status = CompoundProposalStatus.error
    await proposal.save_report(message or "", emit=False)
    await proposal.save_and_emit()


def _validate_compound_proposal(proposal: CompoundProposal) -> None:
    """Check the proposal is in a processable state."""
    if proposal.status != CompoundProposalStatus.init:
        raise CompoundProposalAlreadyProcessedError(proposal.uid)
    if not proposal.legs:
        raise CompoundProposalLegsEmptyError()


async def _validate_all_legs(
    proposal: CompoundProposal,
) -> list[tuple[CompoundProposalLeg, list[ParticipantWallet]]]:
    """
    Validate every leg and return (leg, participant_wallets) pairs.

    Balance checks use running deltas so a later leg may spend funds that
    were credited by an earlier leg, while still guaranteeing no wallet
    goes negative at any intermediate step.
    """
    all_leg_wallets: list[tuple[CompoundProposalLeg, list[ParticipantWallet]]] = []
    running_deltas: dict[tuple[str, str], Decimal] = {}

    for leg in proposal.legs:
        participants_wallets = await get_participant_wallets(
            leg.participants,
            proposal.tenant_id,
            leg.currency,
        )
        validate_wallets(proposal.tenant_id, participants_wallets)
        validate_leg_amounts(leg.amount, participants_wallets)
        check_balances_with_running(
            participants_wallets, running_deltas, str(leg.currency)
        )
        validate_participants(participants_wallets, proposal.tenant_id)

        for pw in participants_wallets:
            key = (pw.wallet.uid, str(leg.currency))
            running_deltas[key] = running_deltas.get(key, Decimal(0)) + pw.amount

        all_leg_wallets.append((leg, participants_wallets))

    return all_leg_wallets


async def _write_all_legs(
    proposal: CompoundProposal,
    all_leg_wallets: list[tuple[CompoundProposalLeg, list[ParticipantWallet]]],
    session: AsyncSession,
) -> None:
    """Write all leg transactions in a single SQL transaction (nothing else)."""
    async with session.begin():
        meta_data = proposal.meta_data or {}
        latest_transaction = await Transaction.get_latest_transaction(
            proposal.tenant_id
        )
        previous_chain_hash = latest_transaction.chain_sig if latest_transaction else ""
        balances: dict[tuple[str, str], Decimal] = {}
        helds: dict[tuple[str, str], Decimal] = {}

        for leg, participants_wallets in all_leg_wallets:
            for participant in participants_wallets:
                balance_key = (participant.wallet.uid, leg.currency)
                current_balance = balances.get(balance_key, participant.total)
                new_balance = (current_balance + participant.amount).normalize()
                change = held_change(participant)
                new_held = (
                    helds.get(balance_key, participant.held) + change
                ).normalize()

                transaction_data = TransactionData(
                    tenant_id=proposal.tenant_id,
                    workspace_id=participant.wallet.workspace_id,
                    meta_data=meta_data,
                    proposal_id=proposal.uid,
                    wallet_id=participant.wallet.uid,
                    amount=participant.amount,
                    currency=leg.currency,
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
                transaction_repository.add(
                    session,
                    Transaction(
                        **transaction_schema.model_dump(
                            exclude={"note", "created_at", "updated_at"},
                        )
                    ),
                )
                balances[balance_key] = new_balance
                helds[balance_key] = new_held


async def _attach_notes(
    proposal: CompoundProposal,
    all_leg_wallets: list[tuple[CompoundProposalLeg, list[ParticipantWallet]]],
) -> None:
    """Attach proposal.note to every transaction (post-commit, optional)."""
    last_pw: ParticipantWallet | None = None
    for _leg, participants_wallets in all_leg_wallets:
        for pw in participants_wallets:
            last_pw = pw

    workspace_id = last_pw.wallet.workspace_id if last_pw else proposal.issuer_id
    for transaction in await proposal.get_transactions():
        await TransactionNote(
            tenant_id=proposal.tenant_id,
            workspace_id=workspace_id,
            transaction_id=transaction.uid,
            note=proposal.note,
        ).save()


async def _finish(
    proposal: CompoundProposal,
    all_leg_wallets: list[tuple[CompoundProposalLeg, list[ParticipantWallet]]],
) -> None:
    """Post-commit steps. The money has moved; nothing here can undo it."""
    await release_holds_after_commit(
        proposal.uid, (pw for _leg, wallets in all_leg_wallets for pw in wallets)
    )
    if proposal.note:
        await run_after_commit(
            "notes", proposal.uid, lambda: _attach_notes(proposal, all_leg_wallets)
        )
    await mark_completed(proposal, "CompoundProposal processed successfully")


async def process_compound_proposal(proposal: CompoundProposal) -> None:
    """
    Process a compound proposal atomically across all legs.

    All legs are validated first, then all SQL transactions are written inside a
    single session.begin() block. If anything fails the entire SQL transaction is
    rolled back so no leg is partially committed.
    """
    logging.info("Processing compound proposal %s", proposal.uid)
    if proposal.status not in CLAIMABLE_STATUSES:
        return  # already processing or finished: nothing to run again
    claimed = committed = False
    async with async_session() as session:
        try:
            _validate_compound_proposal(proposal)
            async with lock_keys(
                account_lock_keys(collect_compound_proposal_accounts(proposal))
            ):
                if not await claim_for_processing(proposal):
                    await reload_status(proposal)
                    return
                claimed = True

                all_leg_wallets = await _validate_all_legs(proposal)
                check_hold_captures(
                    pw for _leg, wallets in all_leg_wallets for pw in wallets
                )
                await _write_all_legs(proposal, all_leg_wallets, session)
                committed = True
                await _finish(proposal, all_leg_wallets)

        except Exception as e:
            if committed:
                # _finish never raises; last safety net so a committed
                # transfer is never labelled an error.
                logging.exception(
                    "after-commit step raised for compound %s", proposal.uid
                )
                return
            tb = "".join(traceback.format_tb(e.__traceback__))
            await session.rollback()
            report = f"{tb}\n{type(e)}: {e}"
            if await may_mark_failed(proposal, claimed=claimed, report=report):
                await fail_compound_proposal(proposal, report)
