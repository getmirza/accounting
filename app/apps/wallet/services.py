"""services module."""

import asyncio
from decimal import Decimal

from fastapi_mongo_base.errors import BaseHTTPException, NotFoundError
from fastapi_mongo_base.utils import bsontools

from apps.hold.models import WalletHold
from apps.hold.schemas import HoldStatus
from apps.proposal.models import Proposal
from apps.proposal.schemas import Participant, ProposalStatus

from . import repository
from .models import Wallet
from .schemas import (
    BalanceSchema,
    WalletBalanceType,
    WalletDetailSchema,
    WalletOwnerType,
    WalletPurpose,
    WalletTransferSchema,
)


async def get_treasury_wallet(
    *,
    tenant_id: str,
    treasury_wallet_id: str | None = None,
) -> Wallet:
    """Get or create a treasury wallet for the tenant platform workspace."""
    from utils.platform_workspace import resolve_platform_workspace_id

    platform_workspace_id = resolve_platform_workspace_id(tenant_id)
    if treasury_wallet_id:
        treasury_wallet: Wallet | None = await Wallet.get_item(
            uid=treasury_wallet_id,
            tenant_id=tenant_id,
            workspace_id=platform_workspace_id,
            wallet_purpose=WalletPurpose.treasury,
        )
        if not treasury_wallet:
            raise NotFoundError(
                detail="Treasury wallet not found",
                message={
                    "en": "Treasury wallet not found.",
                    "fa": "کیف پول خزانه پیدا نشد.",
                },
            )
        return treasury_wallet

    treasury_wallets: list[Wallet] = await Wallet.list_items(
        workspace_id=platform_workspace_id,
        tenant_id=tenant_id,
        wallet_purpose=WalletPurpose.treasury,
    )

    if treasury_wallets:
        return treasury_wallets[0]

    return await Wallet.create_item(
        {
            "workspace_id": platform_workspace_id,
            "tenant_id": tenant_id,
            "wallet_purpose": WalletPurpose.treasury,
            "owner_type": WalletOwnerType.system,
            "balance_type": WalletBalanceType.negative,
        },
    )


async def transfer_wallet(
    wallet: Wallet,
    transfer: WalletTransferSchema,
    user_id: str,
    tenant_id: str,
) -> None:
    """Transfer funds between wallets by creating a proposal."""
    treasury_wallet = await get_treasury_wallet(
        tenant_id=tenant_id,
        treasury_wallet_id=transfer.treasury_wallet_id,
    )

    participants = [
        Participant(wallet_id=wallet.uid, amount=transfer.amount),
        Participant(wallet_id=treasury_wallet.uid, amount=-transfer.amount),
    ]

    proposal: Proposal = await Proposal.create_item(
        {
            "issuer_id": user_id,
            "amount": abs(transfer.amount),
            "currency": transfer.currency,
            "participants": participants,
            "meta_data": transfer.meta_data,
            "user_id": user_id,
            "tenant_id": tenant_id,
        },
    )
    await proposal.start_processing()
    if proposal.status != ProposalStatus.completed:
        raise BaseHTTPException(
            status_code=400,
            error_code="wallet_transfer_failed",
            detail=proposal.task_report,
            message={
                "en": "Wallet transfer could not be completed.",
                "fa": "انتقال کیف پول انجام نشد.",
            },
        )


async def _balances(
    wallet_ids: list[str],
    exclude_hold_ids: dict[str, str] | None = None,
) -> dict[str, dict[str, BalanceSchema]]:
    """
    Balance schemas per wallet from the newest ledger rows.

    `held` is read from the ledger, not summed from holds. A hold listed in
    `exclude_hold_ids` (one a transfer is about to capture) is left out of
    `held`, so its amount counts as available to that transfer.
    """
    from apps.transaction import repository as ledger

    states, remaining = await asyncio.gather(
        ledger.get_latest_states_for_wallets(wallet_ids),
        ledger.get_hold_remaining(list((exclude_hold_ids or {}).values())),
    )
    # Keyed by the wallet that named the hold, and only used when the hold
    # belongs to that same wallet (see WalletHold.can_be_captured_by): naming
    # another wallet's hold must never unlock that wallet's money.
    excluded_holds: dict[str, WalletHold] = {}
    if exclude_hold_ids:
        holds = await WalletHold.find({
            "uid": {"$in": list(exclude_hold_ids.values())}
        }).to_list()
        by_uid = {h.uid: h for h in holds}
        excluded_holds = {
            wallet_id: by_uid[hold_id]
            for wallet_id, hold_id in exclude_hold_ids.items()
            if hold_id in by_uid
        }

    result: dict[str, dict[str, BalanceSchema]] = {}
    for wallet_id, by_currency in states.items():
        hold = excluded_holds.get(wallet_id)
        result[wallet_id] = {}
        for currency, (total, held) in by_currency.items():
            if hold is not None and hold.can_be_captured_by(wallet_id, currency):
                held -= remaining.get(hold.uid, Decimal(0))
            result[wallet_id][currency] = BalanceSchema(
                currency=currency,
                total=total,
                held=bsontools.decimal_amount(held),
            )
    return result


async def get_wallet_detail(
    uid: str,
    *,
    tenant_id: str,
    workspace_id: str | None = None,
    exclude_hold_id: str | None = None,
) -> WalletDetailSchema | None:
    """Get detailed wallet information including balance and held amounts."""
    wallet_data, balances = await asyncio.gather(
        repository.get_wallet_doc(uid, tenant_id, workspace_id),
        _balances([uid], {uid: exclude_hold_id} if exclude_hold_id else None),
    )
    if wallet_data is None:
        return None
    return WalletDetailSchema(**wallet_data, balance=balances.get(uid, {}))


async def get_multiple_wallets_detail(
    *,
    tenant_id: str,
    exclude_hold_ids: dict[str, str] | None = None,
    offset: int = 0,
    limit: int = 10,
    **kwargs: object,
) -> tuple[list[WalletDetailSchema], int]:
    """Get a page of wallets with balances and held amounts from the ledger."""
    wallets, total_count = await repository.list_wallet_docs(
        tenant_id, offset, limit, **kwargs
    )
    if not wallets:
        return [], 0
    balances = await _balances([w["uid"] for w in wallets], exclude_hold_ids)
    return [
        WalletDetailSchema(**w, balance=balances.get(w["uid"], {})) for w in wallets
    ], total_count


async def get_multiple_wallets_detail_with_holds(
    *,
    tenant_id: str,
    exclude_hold_ids: dict[str, str] | None = None,
    offset: int = 0,
    limit: int = 10,
    **kwargs: object,
) -> tuple[list[WalletDetailSchema], list[WalletHold]]:
    """
    Wallets with balances, plus the active holds named in `exclude_hold_ids`.

    Used by transfers: a participant that captures a hold sees that hold's
    remaining amount as available, and gets the hold document back.
    """
    wallets, _total = await repository.list_wallet_docs(
        tenant_id, offset, limit, **kwargs
    )
    hold_ids = list((exclude_hold_ids or {}).values())
    holds = (
        await WalletHold.find({
            "uid": {"$in": hold_ids},
            "status": HoldStatus.ACTIVE,
        }).to_list()
        if hold_ids
        else []
    )
    if not wallets:
        return [], holds
    balances = await _balances([w["uid"] for w in wallets], exclude_hold_ids)
    return [
        WalletDetailSchema(**w, balance=balances.get(w["uid"], {})) for w in wallets
    ], holds
