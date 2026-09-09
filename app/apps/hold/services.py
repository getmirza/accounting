"""Hold services for wallet holds management."""

from decimal import Decimal

from fastapi_mongo_base.errors import PaymentRequiredError

from apps.wallet.models import Wallet
from core.enums import StatusEnum

from . import repository
from .models import WalletHold
from .schemas import WalletHoldCreateSchema


async def create_hold(
    data: WalletHoldCreateSchema,
    tenant_id: str,
    wallet_id: str,
    workspace_id: str,
    wallet: Wallet,
) -> WalletHold:
    """Create a new wallet hold."""
    balance = await wallet.get_balance(data.currency)
    held_amount = await wallet.get_held_amount(data.currency)
    if balance.get(data.currency, 0) - held_amount < data.amount:
        raise PaymentRequiredError(
            error_code="insufficient_balance",
            detail=(
                f"Wallet {wallet_id} has insufficient balance. "
                f"Needed {data.amount} {data.currency}. "
                f"Available {balance.get(data.currency, 0)} {data.currency}."
            ),
            message={
                "en": (
                    f"Wallet {wallet_id} has insufficient balance. "
                    f"Needed {data.amount} {data.currency}. "
                    f"Available {balance.get(data.currency, 0)} {data.currency}"
                ),
                "fa": "موجودی کیف پول کافی نیست.",
            },
        )

    return await WalletHold.create_item(
        {
            **data.model_dump(),
            "tenant_id": tenant_id,
            "wallet_id": wallet_id,
            "workspace_id": workspace_id,
        },
    )


async def get_holds(
    *,
    wallet: Wallet,
    currency: str | None = None,
    status: StatusEnum | None = StatusEnum.ACTIVE,
) -> list[WalletHold]:
    """Get holds for a wallet."""
    return await WalletHold.list_items(
        workspace_id=wallet.workspace_id,
        tenant_id=wallet.tenant_id,
        wallet_id=wallet.uid,
        currency=currency,
        status=status,
    )


async def get_held_amount(
    wallet_id: str,
    currency: str | None = None,
    status: StatusEnum = StatusEnum.ACTIVE,
    exclude_hold_id: str | None = None,
) -> Decimal:
    """Get the held amount for a wallet."""
    result = await repository.aggregate_held_amount(
        wallet_id, currency, status, exclude_hold_id
    )
    expirable_holds = result["expirable"]
    nonexpirable_holds = result["nonexpirable"]

    expirable_amount = (
        Decimal(str(expirable_holds[0]["total_amount"] or 0))
        if expirable_holds and len(expirable_holds) > 0
        else Decimal(0)
    )
    nonexpirable_amount = (
        Decimal(str(nonexpirable_holds[0]["total_amount"] or 0))
        if nonexpirable_holds and len(nonexpirable_holds) > 0
        else Decimal(0)
    )

    return expirable_amount + nonexpirable_amount


async def get_held_amounts(
    wallet_id: str,
    status: StatusEnum = StatusEnum.ACTIVE,
    exclude_hold_id: str | None = None,
) -> dict[str, Decimal]:
    """Get held amounts by currency for a wallet."""
    result = await repository.aggregate_held_amounts(wallet_id, status, exclude_hold_id)
    expirable_holds = result["expirable"]
    nonexpirable_holds = result["nonexpirable"]

    # Combine results by currency
    result = {}

    # Process expirable holds
    for hold in expirable_holds:
        currency = hold["_id"]
        amount = Decimal(str(hold["total_amount"] or 0))
        result[currency] = result.get(currency, Decimal(0)) + amount

    # Process non-expirable holds
    for hold in nonexpirable_holds:
        currency = hold["_id"]
        amount = Decimal(str(hold["total_amount"] or 0))
        result[currency] = result.get(currency, Decimal(0)) + amount

    return result


async def get_multiple_wallets_held_amounts(
    wallet_ids: list[str],
    status: StatusEnum = StatusEnum.ACTIVE,
    exclude_hold_id: str | None = None,
) -> dict[str, dict[str, Decimal]]:
    """
    Get held amounts for multiple currencies across a list of wallets.

    Uses a single optimized query.

    Args:
        wallet_ids: A list of wallet IDs.
        status: The status of the holds to retrieve (default: ACTIVE).
        exclude_hold_id: Optional; a specific hold ID to exclude from the calculation.

    Returns:
        A dictionary where keys are wallet UIDs and values are dictionaries of
        currency held amounts for that wallet
        (e.g., {wallet_uid_1: {currency_a: held_amount_a, ...}, ...}).
    """
    if not wallet_ids:
        return {}

    result = await repository.aggregate_held_amounts_for_wallets(
        wallet_ids, status, exclude_hold_id
    )
    expirable_holds_result = result["expirable"]
    nonexpirable_holds_result = result["nonexpirable"]

    # Initialize the result dictionary for all wallets
    held_amounts_by_wallet = {uid: {} for uid in wallet_ids}

    # Process expirable holds results
    for hold_data in expirable_holds_result:
        wallet_id = hold_data["_id"]["wallet_id"]
        currency = hold_data["_id"]["currency"]
        amount = Decimal(str(hold_data["total_amount"] or 0))

        held_amounts_by_wallet[wallet_id][currency] = (
            held_amounts_by_wallet[wallet_id].get(currency, Decimal(0)) + amount
        )

    # Process non-expirable holds results
    for hold_data in nonexpirable_holds_result:
        wallet_id = hold_data["_id"]["wallet_id"]
        currency = hold_data["_id"]["currency"]
        amount = Decimal(str(hold_data["total_amount"] or 0))

        held_amounts_by_wallet[wallet_id][currency] = (
            held_amounts_by_wallet[wallet_id].get(currency, Decimal(0)) + amount
        )

    return held_amounts_by_wallet
