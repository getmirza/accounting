"""Hold models for wallet holds."""

from decimal import Decimal
from typing import ClassVar

from fastapi_mongo_base.models import TenantWorkspaceEntity
from pymongo import ASCENDING, IndexModel

from core.exceptions import HoldReleaseError

from . import schemas


class WalletHold(schemas.WalletHoldSchema, TenantWorkspaceEntity):
    """Wallet hold model."""

    class Settings:
        """Settings for WalletHold model."""

        indexes: ClassVar[list[IndexModel]] = [
            *TenantWorkspaceEntity.Settings.indexes,
            IndexModel([("wallet_id", ASCENDING)]),
            IndexModel([("expires_at", ASCENDING)]),
            IndexModel([("status", ASCENDING)]),
            IndexModel([("currency", ASCENDING)]),
        ]

    async def release(self, amount: Decimal) -> None:
        """Release a portion or all of the held amount."""
        if self.amount < amount:
            raise HoldReleaseError(str(self.amount), str(amount))
        if self.amount == amount:
            self.status = schemas.HoldStatus.RELEASED
            await self.save()
            return

        self.amount -= amount
        await self.save()
