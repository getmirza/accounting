"""Hold schemas for wallet holds."""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from fastapi_mongo_base.schemas import TenantWorkspaceEntitySchema
from fastapi_mongo_base.utils import bsontools, timezone
from pydantic import BaseModel, field_validator

from core.enums import Currency


class HoldStatus(StrEnum):
    """Status enumeration for wallet holds."""

    ACTIVE = "active"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    RELEASED = "released"
    FAILED = "failed"


class WalletHoldCreateSchema(BaseModel):
    """Schema for creating a wallet hold."""

    currency: Currency
    amount: Decimal
    expires_at: datetime | None = None
    status: HoldStatus = HoldStatus.ACTIVE
    meta_data: dict | None = None
    description: str | None = None

    @field_validator("amount", mode="before")
    @classmethod
    def normalize_decimal(cls, v: Decimal) -> Decimal:
        """Normalize decimal amount for storage."""
        return bsontools.decimal_amount(v)


class WalletHoldSchema(WalletHoldCreateSchema, TenantWorkspaceEntitySchema):
    """Schema for wallet hold information."""

    wallet_id: str

    @field_validator("amount", mode="before")
    @classmethod
    def validate_amount(cls, value: Decimal) -> Decimal:
        """Validate and normalize amount."""
        return bsontools.decimal_amount(value)

    def is_expired(self, now: datetime | None = None) -> bool:
        """Check if the hold has expired (at `now`, default the current time)."""

        def ensure_aware(dt: datetime) -> datetime:
            """Ensure datetime is timezone-aware."""
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.tz)
            return dt

        return (
            ensure_aware(self.expires_at) < (now or datetime.now(timezone.tz))
            if self.expires_at
            else False
        )


class WalletHoldUpdateSchema(BaseModel):
    """Schema for updating a wallet hold."""

    expires_at: datetime | None = None
    status: HoldStatus | None = None
    meta_data: dict | None = None
    description: str | None = None
