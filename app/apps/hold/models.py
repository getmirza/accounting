"""Hold models for wallet holds."""

from datetime import datetime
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

    def can_be_captured_by(
        self, wallet_id: str, currency: object, *, now: datetime | None = None
    ) -> bool:
        """
        Whether a transfer participant on this wallet and currency may use it.

        Only an active, unexpired hold on the participant's own wallet and in
        the transfer's currency frees its amount; anything else is ignored,
        so naming another wallet's hold can never unlock that wallet's money.
        """
        return (
            self.status == schemas.HoldStatus.ACTIVE
            and not self.is_expired(now)
            and self.wallet_id == wallet_id
            and str(self.currency) == str(currency)
        )
