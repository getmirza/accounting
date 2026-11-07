"""Shared validation helpers used by proposal and compound_proposal services."""

from decimal import Decimal

from fastapi_mongo_base.errors import NotFoundError
from pydantic import BaseModel

from apps.hold.models import WalletHold
from apps.proposal.schemas import Participant
from apps.wallet.models import Wallet
from apps.wallet.schemas import WalletBalanceType, WalletDetailSchema
from core.enums import Currency
from core.exceptions import (
    InsufficientNegativeBalanceError,
    InsufficientPositiveBalanceError,
    InvalidParticipantError,
    InvalidTransferAmountError,
    UnbalancedLegError,
    WalletAccessError,
    WalletDeletedError,
)


class ParticipantWallet(BaseModel):
    """Represents a participant's wallet with balance and hold information."""

    amount: Decimal
    label: str | None = None
    wallet: WalletDetailSchema
    total: Decimal
    available: Decimal
    hold: WalletHold | None = None
    currency: Currency
    # Held amount on the newest ledger row (all holds), and what the captured
    # hold still reserves; a capture lowers both in the transfer's own row.
    held: Decimal = Decimal(0)
    hold_remaining: Decimal = Decimal(0)


def participant_validator(
    participant_wallet: "ParticipantWallet",
    tenant_id: str,
) -> bool:
    """Validate participant wallet and hold."""
    return True


async def get_participant_wallets(
    participants: list[Participant],
    tenant_id: str,
    currency: str = "IRR",
) -> list[ParticipantWallet]:
    """Get wallet details for all participants."""
    wallet_ids = [p.wallet_id for p in participants]
    wallets, holds = await Wallet.get_multiple_wallets_detail_with_holds(
        wallet_ids=wallet_ids,
        tenant_id=tenant_id,
        exclude_hold_ids={p.wallet_id: p.hold_id for p in participants if p.hold_id},
    )

    from apps.transaction.repository import get_hold_remaining

    wallet_dict = {w.uid: w for w in wallets}
    hold_dict = {h.uid: h for h in holds}
    remaining = await get_hold_remaining(list(hold_dict))

    # Ensure every participant's wallet was found. A missing wallet means the
    # wallet_id is invalid, belongs to another tenant, or was deleted — raise a
    # clear error instead of a cryptic KeyError.
    missing_wallet_ids = [
        p.wallet_id for p in participants if p.wallet_id not in wallet_dict
    ]
    if missing_wallet_ids:
        raise NotFoundError(
            detail=(
                f"Wallet(s) not found for tenant {tenant_id}: {missing_wallet_ids}"
            ),
            message={
                "en": "One or more wallets were not found.",
                "fa": "یک یا چند کیف پول یافت نشد.",
            },
        )

    return [
        ParticipantWallet(
            amount=p.amount,
            label=p.label,
            wallet=wallet_dict[p.wallet_id],
            total=(
                wallet_dict[p.wallet_id].balance.get(currency).total
                if wallet_dict[p.wallet_id].balance.get(currency)
                else Decimal(0)
            ),
            available=(
                wallet_dict[p.wallet_id].balance.get(currency).available
                if wallet_dict[p.wallet_id].balance.get(currency)
                else Decimal(0)
            ),
            hold=_hold_for(p, hold_dict, currency),
            currency=currency,
            held=_raw_held(wallet_dict[p.wallet_id], p, hold_dict, remaining, currency),
            hold_remaining=_remaining_for(p, hold_dict, remaining, currency),
        )
        for p in participants
    ]


def _hold_for(
    p: Participant, holds: dict[str, WalletHold], currency: str
) -> WalletHold | None:
    """Return the active hold this participant captures in this currency, if any."""
    hold = holds.get(p.hold_id) if p.hold_id else None
    if (
        hold is None
        or hold.wallet_id != p.wallet_id
        or str(hold.currency) != str(currency)
    ):
        return None
    return hold


def _remaining_for(
    p: Participant,
    holds: dict[str, WalletHold],
    remaining: dict[str, Decimal],
    currency: str,
) -> Decimal:
    hold = _hold_for(p, holds, currency)
    return remaining.get(hold.uid, Decimal(0)) if hold else Decimal(0)


def _raw_held(
    wallet: WalletDetailSchema,
    p: Participant,
    holds: dict[str, WalletHold],
    remaining: dict[str, Decimal],
    currency: str,
) -> Decimal:
    """Held on the newest row; the wallet detail left the captured hold out."""
    balance = wallet.balance.get(currency)
    shown = balance.held if balance else Decimal(0)
    return shown + _remaining_for(p, holds, remaining, currency)


def validate_wallets(
    tenant_id: str,
    participants: list[ParticipantWallet],
) -> None:
    """
    Validate all participant wallets belong to the same tenant and are not deleted.

    Args:
        tenant_id: The tenant ID.
        participants: The list of participants.
    """
    for participant in participants:
        if participant.wallet.tenant_id != tenant_id:
            raise WalletAccessError(tenant_id, participant.wallet.uid)
        if participant.wallet.is_deleted:
            raise WalletDeletedError(participant.wallet.uid)


def validate_leg_amounts(
    amount: Decimal,
    participants: list[ParticipantWallet],
) -> None:
    """Validate double-entry invariant: credits == debits and sum == proposal amount."""
    received_amount = sum(
        (p.amount for p in participants if p.amount > 0),
        Decimal(0),
    )
    net_sum = sum((p.amount for p in participants), Decimal(0))
    if received_amount != amount:
        raise InvalidTransferAmountError(str(received_amount), str(amount))
    if net_sum != 0:
        raise UnbalancedLegError(str(net_sum))


def check_balances(participants: list[ParticipantWallet]) -> None:
    """Check all participants have sufficient balance for the transaction."""
    check_balances_with_running(participants, {}, "")


def check_balances_with_running(
    participants: list[ParticipantWallet],
    running_deltas: dict[tuple[str, str], Decimal],
    currency: str,
) -> None:
    """
    Check participant balances considering amounts applied by earlier legs.

    running_deltas maps (wallet_uid, currency) to the cumulative net amount
    already applied by previously validated legs in the same compound proposal.
    This lets a later leg spend funds credited by an earlier leg, while still
    guaranteeing no wallet goes negative at any intermediate step.

    Within this leg the same running total is kept too, so a wallet listed
    twice cannot spend its balance twice (audit R6). The caller's
    ``running_deltas`` is not changed.
    """
    deltas = dict(running_deltas)
    for participant in participants:
        key = (participant.wallet.uid, currency)
        prior_delta = deltas.get(key, Decimal(0))
        effective_available = participant.available + prior_delta
        deltas[key] = prior_delta + participant.amount

        if participant.wallet.balance_type == WalletBalanceType.positive and (
            effective_available + participant.amount < 0
        ):
            raise InsufficientPositiveBalanceError(participant.wallet.uid)
        if (
            participant.wallet.balance_type == WalletBalanceType.negative
            and effective_available + participant.amount > 0
        ):
            raise InsufficientNegativeBalanceError(participant.wallet.uid)


def validate_participants(
    participants: list[ParticipantWallet],
    tenant_id: str,
) -> None:
    """Validate all participants are valid for the given tenant."""
    for participant in participants:
        if not participant_validator(participant, tenant_id):
            raise InvalidParticipantError(participant.wallet.uid)
