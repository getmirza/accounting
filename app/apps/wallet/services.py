"""services module."""

import asyncio
from decimal import Decimal

from fastapi_mongo_base.errors import BaseHTTPException, NotFoundError
from fastapi_mongo_base.utils import bsontools

from apps.hold.models import WalletHold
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


async def get_wallet_detail(
    uid: str,
    *,
    tenant_id: str,
    workspace_id: str | None = None,
    exclude_hold_id: str | None = None,
) -> WalletDetailSchema | None:
    """Get detailed wallet information including balance and holds."""
    from apps.transaction.services import get_balance

    wallet_data, transaction_balances = await asyncio.gather(
        repository.get_wallet_with_holds(
            uid,
            tenant_id,
            workspace_id,
            exclude_hold_id,
        ),
        get_balance(wallet_id=uid),
    )

    if wallet_data is None:
        return None

    return WalletDetailSchema(
        **wallet_data,
        balance={
            currency: BalanceSchema(
                currency=currency,
                total=transaction_balances.get(currency, Decimal(0)),
                held=bsontools.decimal_amount(
                    wallet_data.get("hold_amounts_by_currency", {}).get(
                        currency,
                        Decimal(0),
                    ),
                ),
            )
            for currency in transaction_balances
        },
    )


async def get_multiple_wallets_detail(
    *,
    tenant_id: str,
    exclude_hold_ids: dict[str, str] | None = None,
    offset: int = 0,
    limit: int = 10,
    **kwargs: object,
) -> tuple[list[WalletDetailSchema], int]:
    """
    Get wallet details with balance.

    Get latest transaction amount and held amounts for each currency for multiple
    wallets in a single query.

    Args:
        tenant_id: Tenant ID
        exclude_hold_ids: Dictionary mapping wallet_id to exclude_hold_id
        offset: The offset of the query
        limit: The limit of the query
        kwargs: The query parameters from the request

    Returns:
        List of WalletDetailSchema objects
    """
    wallets_with_holds, total_count = await repository.list_wallets_with_holds(
        tenant_id,
        exclude_hold_ids,
        offset,
        limit,
        **kwargs,
    )

    if not wallets_with_holds:
        return [], 0

    # Extract wallet IDs for balance lookup
    wallet_ids = [wallet["uid"] for wallet in wallets_with_holds]

    # Get balances for all wallets
    transaction_balances = await Wallet.get_multiple_wallets_balances(wallet_ids)

    # Create WalletDetailSchema objects
    wallet_details = []
    for wallet_data in wallets_with_holds:
        wallet_balances = transaction_balances.get(wallet_data["uid"], {})
        hold_amounts_by_currency = wallet_data.get("hold_amounts_by_currency", {})

        # Create balance schema for each currency
        balance_schemas = {}
        for currency in wallet_balances:
            balance_schemas[currency] = BalanceSchema(
                currency=currency,
                total=wallet_balances.get(currency, Decimal(0)),
                held=bsontools.decimal_amount(
                    hold_amounts_by_currency.get(currency, Decimal(0)),
                ),
            )

        # Create WalletDetailSchema
        wallet_detail = WalletDetailSchema(
            **wallet_data,
            balance=balance_schemas,
        )
        wallet_details.append(wallet_detail)

    return wallet_details, total_count


async def get_multiple_wallets_detail_with_holds(
    *,
    tenant_id: str,
    exclude_hold_ids: dict[str, str] | None = None,
    offset: int = 0,
    limit: int = 10,
    **kwargs: object,
) -> tuple[list[WalletDetailSchema], list[WalletHold]]:
    """
    Get wallet details with balance.

    Get latest transaction amount and held amounts for each currency for multiple
    wallets in a single query.

    Args:
        tenant_id: Tenant ID
        exclude_hold_ids: Dictionary mapping wallet_id to exclude_hold_id
        offset: The offset of the query
        limit: The limit of the query
        kwargs: The query parameters from the request

    Returns:
        List of WalletDetailSchema objects
    """
    wallets_with_holds = await repository.list_wallets_with_holds_raw(
        tenant_id,
        exclude_hold_ids,
        offset,
        limit,
        **kwargs,
    )
    holds = [
        WalletHold(**hold)
        for wallet in wallets_with_holds
        for hold in wallet.get("holds_raw", [])
    ]

    if not wallets_with_holds:
        return [], holds

    # Extract wallet IDs for balance lookup
    wallet_ids = [wallet["uid"] for wallet in wallets_with_holds]

    # Get balances for all wallets
    transaction_balances = await Wallet.get_multiple_wallets_balances(wallet_ids)

    # Create WalletDetailSchema objects
    wallet_details = []
    for wallet_data in wallets_with_holds:
        wallet_balances = transaction_balances.get(wallet_data["uid"], {})
        hold_amounts_by_currency = wallet_data.get("hold_amounts_by_currency", {})

        # Create balance schema for each currency
        balance_schemas = {}
        for currency in wallet_balances:
            balance_schemas[currency] = BalanceSchema(
                currency=currency,
                total=wallet_balances.get(currency, Decimal(0)),
                held=bsontools.decimal_amount(
                    hold_amounts_by_currency.get(currency, Decimal(0)),
                ),
            )

        # Create WalletDetailSchema
        wallet_detail = WalletDetailSchema(
            **wallet_data,
            balance=balance_schemas,
        )
        wallet_details.append(wallet_detail)

    return wallet_details, holds
