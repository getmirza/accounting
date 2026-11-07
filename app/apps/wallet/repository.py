"""Database access for wallet aggregations."""

import asyncio
from datetime import datetime

from fastapi_mongo_base.utils import timezone

from apps.hold.schemas import HoldStatus

from .models import Wallet


def _hold_lookup_pipeline(
    current_time: datetime,
    exclude_hold_ids: dict[str, str] | None,
) -> list[dict]:
    pipeline = [
        {
            "$match": {
                "$expr": {"$eq": ["$wallet_id", "$$wallet_id"]},
                "status": HoldStatus.ACTIVE,
                "$or": [
                    {"expires_at": {"$gt": current_time}},
                    {"expires_at": None},
                ],
            },
        },
    ]
    if exclude_hold_ids:
        exclude_conditions = [
            {"wallet_id": wallet_id, "uid": hold_id}
            for wallet_id, hold_id in exclude_hold_ids.items()
        ]
        if exclude_conditions:
            pipeline.append({"$match": {"$nor": exclude_conditions}})
    pipeline.append({
        "$group": {"_id": "$currency", "total_amount": {"$sum": "$amount"}}
    })
    return pipeline


def _hold_amounts_lookup(pipeline: list[dict]) -> dict:
    return {
        "$lookup": {
            "from": "WalletHold",
            "let": {"wallet_id": "$uid"},
            "pipeline": pipeline,
            "as": "hold_amounts",
        }
    }


def _hold_amounts_field() -> dict:
    return {
        "$addFields": {
            "hold_amounts_by_currency": {
                "$arrayToObject": {
                    "$map": {
                        "input": "$hold_amounts",
                        "as": "hold",
                        "in": {"k": "$$hold._id", "v": "$$hold.total_amount"},
                    }
                }
            }
        }
    }


async def get_wallet_with_holds(
    uid: str,
    tenant_id: str,
    workspace_id: str | None,
    exclude_hold_id: str | None,
) -> dict | None:
    """Return one wallet enriched with active hold totals."""
    base_query = Wallet.get_queryset(
        workspace_id=workspace_id,
        tenant_id=tenant_id,
        uid=uid,
    )
    current_time = datetime.now(timezone.tz)
    hold_pipeline = _hold_lookup_pipeline(current_time, None)
    if exclude_hold_id:
        # A single-wallet lookup only needs to filter by hold id.
        hold_pipeline.insert(1, {"$match": {"uid": {"$ne": exclude_hold_id}}})
    pipeline = [
        {"$match": base_query},
        _hold_amounts_lookup(hold_pipeline),
        _hold_amounts_field(),
    ]
    result = await Wallet.aggregate(pipeline).to_list()
    return result[0] if result else None


async def list_wallets_with_holds(
    tenant_id: str,
    exclude_hold_ids: dict[str, str] | None,
    offset: int,
    limit: int,
    **filters: object,
) -> tuple[list[dict], int]:
    """Return paginated wallets enriched with active hold totals and total count."""
    base_query = Wallet.get_queryset(tenant_id=tenant_id, **filters)
    hold_pipeline = _hold_lookup_pipeline(datetime.now(timezone.tz), exclude_hold_ids)
    pipeline = [
        {"$match": base_query},
        {"$skip": offset},
        {"$limit": limit},
        _hold_amounts_lookup(hold_pipeline),
        _hold_amounts_field(),
    ]
    wallets, total_count = await asyncio.gather(
        Wallet.aggregate(pipeline).to_list(),
        Wallet.find(base_query).count(),
    )
    return wallets, total_count


async def list_wallets_with_holds_raw(
    tenant_id: str,
    exclude_hold_ids: dict[str, str] | None,
    offset: int,
    limit: int,
    **filters: object,
) -> list[dict]:
    """Return wallets enriched with hold totals and selected raw holds."""
    base_query = Wallet.get_queryset(tenant_id=tenant_id, **filters)
    current_time = datetime.now(timezone.tz)
    active_holds_match = {
        "$match": {
            "$expr": {"$eq": ["$wallet_id", "$$wallet_id"]},
            "status": HoldStatus.ACTIVE,
            "$or": [
                {"expires_at": {"$gt": current_time}},
                {"expires_at": None},
            ],
        }
    }
    raw_filter = (
        {
            "$match": {
                "$or": [
                    {"wallet_id": wallet_id, "uid": hold_id}
                    for wallet_id, hold_id in exclude_hold_ids.items()
                ]
            }
        }
        if exclude_hold_ids
        else {"$match": {"_id": None}}
    )
    raw_holds_lookup = {
        "$lookup": {
            "from": "WalletHold",
            "let": {"wallet_id": "$uid"},
            "pipeline": [active_holds_match, raw_filter],
            "as": "holds_raw",
        }
    }
    pipeline = [
        {"$match": base_query},
        {"$skip": offset},
        {"$limit": limit},
        raw_holds_lookup,
        _hold_amounts_lookup(_hold_lookup_pipeline(current_time, exclude_hold_ids)),
        _hold_amounts_field(),
    ]
    return await Wallet.aggregate(pipeline).to_list()


async def get_wallet_doc(
    uid: str, tenant_id: str, workspace_id: str | None
) -> dict | None:
    """Return one raw wallet document (held amounts now come from the ledger)."""
    base_query = Wallet.get_queryset(
        workspace_id=workspace_id, tenant_id=tenant_id, uid=uid
    )
    result = await Wallet.find(base_query).limit(1).to_list()
    return result[0].model_dump() if result else None


async def list_wallet_docs(
    tenant_id: str, offset: int, limit: int, **filters: object
) -> tuple[list[dict], int]:
    """Return a page of raw wallet documents and the total count."""
    base_query = Wallet.get_queryset(tenant_id=tenant_id, **filters)
    wallets, total = await asyncio.gather(
        Wallet.find(base_query).skip(offset).limit(limit).to_list(),
        Wallet.find(base_query).count(),
    )
    return [w.model_dump() for w in wallets], total
