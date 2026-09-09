"""Database access for wallet holds."""

from datetime import datetime

from fastapi_mongo_base.utils import timezone

from core.enums import StatusEnum

from .models import WalletHold


async def aggregate_held_amount(
    wallet_id: str,
    currency: str | None,
    status: StatusEnum,
    exclude_hold_id: str | None,
) -> dict:
    """Aggregate expirable and non-expirable holds for one currency."""
    base_match = {"wallet_id": wallet_id, "status": status, "currency": currency}
    if exclude_hold_id:
        base_match["uid"] = {"$ne": exclude_hold_id}
    group = {"_id": None, "total_amount": {"$sum": "$amount"}}
    return await _aggregate_facets(base_match, group)


async def aggregate_held_amounts(
    wallet_id: str,
    status: StatusEnum,
    exclude_hold_id: str | None,
) -> dict:
    """Aggregate holds by currency for one wallet."""
    base_match = {"wallet_id": wallet_id, "status": status}
    if exclude_hold_id:
        base_match["uid"] = {"$ne": exclude_hold_id}
    group = {"_id": "$currency", "total_amount": {"$sum": "$amount"}}
    return await _aggregate_facets(base_match, group)


async def aggregate_held_amounts_for_wallets(
    wallet_ids: list[str],
    status: StatusEnum,
    exclude_hold_id: str | None,
) -> dict:
    """Aggregate holds by wallet and currency."""
    base_match = {"wallet_id": {"$in": wallet_ids}, "status": status}
    if exclude_hold_id:
        base_match["uid"] = {"$ne": exclude_hold_id}
    group = {
        "_id": {"wallet_id": "$wallet_id", "currency": "$currency"},
        "total_amount": {"$sum": "$amount"},
    }
    return await _aggregate_facets(base_match, group)


async def _aggregate_facets(base_match: dict, group: dict) -> dict:
    current_time = datetime.now(timezone.tz)
    pipeline = [
        {"$match": base_match},
        {
            "$facet": {
                "expirable": [
                    {"$match": {"expires_at": {"$gt": current_time}}},
                    {"$group": group},
                ],
                "nonexpirable": [
                    {"$match": {"expires_at": None}},
                    {"$group": group},
                ],
            },
        },
    ]
    result = await WalletHold.aggregate(pipeline).to_list()
    return result[0]
