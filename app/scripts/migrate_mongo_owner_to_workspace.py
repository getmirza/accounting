"""Rename legacy ownership fields to workspace_id on Mongo collections.

Wallet / WalletHold / TransactionNote use TenantWorkspaceEntity and require
``workspace_id``. Older documents may still have ``owner_id`` or ``user_id``.

Idempotent: documents that already have ``workspace_id`` are skipped unless
``owner_id`` remains and should be unset.
"""

from __future__ import annotations

import asyncio
import logging
import os

from pymongo import AsyncMongoClient

logger = logging.getLogger("migrate_workspace")


def _resolve_workspace_id(doc: dict) -> str | None:
    if doc.get("workspace_id"):
        return str(doc["workspace_id"])
    if doc.get("owner_id"):
        return str(doc["owner_id"])
    if doc.get("user_id"):
        return str(doc["user_id"])
    return None


async def migrate_collection(db: object, name: str) -> dict[str, int]:
    """Migrate one collection; return counters."""
    col = db[name]
    stats = {"scanned": 0, "updated": 0, "skipped": 0, "errors": 0}
    async for doc in col.find({}):
        stats["scanned"] += 1
        workspace_id = _resolve_workspace_id(doc)
        if not workspace_id:
            stats["errors"] += 1
            logger.error("%s uid=%s has no owner_id/user_id/workspace_id", name, doc.get("uid"))
            continue

        needs_set = doc.get("workspace_id") != workspace_id
        needs_unset_owner = "owner_id" in doc
        # Drop legacy user_id on workspace-owned docs to avoid dual ownership fields.
        needs_unset_user = name in {"Wallet", "WalletHold", "TransactionNote"} and "user_id" in doc

        if not (needs_set or needs_unset_owner or needs_unset_user):
            stats["skipped"] += 1
            continue

        update: dict = {"$set": {"workspace_id": workspace_id}}
        unset_fields: dict[str, str] = {}
        if needs_unset_owner:
            unset_fields["owner_id"] = ""
        if needs_unset_user:
            unset_fields["user_id"] = ""
        if unset_fields:
            update["$unset"] = unset_fields

        await col.update_one({"_id": doc["_id"]}, update)
        stats["updated"] += 1

    return stats


async def migrate() -> None:
    """Run ownership field migration for hybrid mongo collections."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    mongo_url = os.getenv("MONGO_URI") or os.getenv("MONGODB_URL") or "mongodb://mongo:27017/"
    db_name = os.getenv("PROJECT_NAME") or os.getenv("MONGODB_DB") or "accounting"
    client = AsyncMongoClient(mongo_url)
    db = client[db_name]
    try:
        for collection in ("Wallet", "WalletHold", "TransactionNote"):
            stats = await migrate_collection(db, collection)
            logger.info(
                "%s: scanned=%s updated=%s skipped=%s errors=%s",
                collection,
                stats["scanned"],
                stats["updated"],
                stats["skipped"],
                stats["errors"],
            )
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(migrate())
