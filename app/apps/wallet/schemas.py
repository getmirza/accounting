"""schemas module."""

from decimal import Decimal
from enum import StrEnum
from typing import Self

from fastapi_mongo_base.schemas import (
    TenantWorkspaceEntitySchema,
    WorkspaceOverrideCreateMixin,
)
from pydantic import BaseModel, Field, computed_field, model_validator

from core.enums import Currency
from core.exceptions import BalanceFieldsMismatchError, BalanceFieldsRequiredError


class WalletOwnerType(StrEnum):
    """Enumeration of possible wallet owner types."""

    user = "user"
    tenant = "tenant"
    app = "app"
    system = "system"


class WalletPurpose(StrEnum):
    """Enumeration of possible wallet purposes."""

    regular = "regular"
    treasury = "treasury"
    test = "test"


class WalletBalanceType(StrEnum):
    """Enumeration of possible wallet balance types."""

    positive = "positive"
    negative = "negative"


class WalletStatus(StrEnum):
    """Enumeration of possible wallet statuses."""

    active = "active"
    inactive = "inactive"
    pending = "pending"
    blocked = "blocked"
    deleted = "deleted"


class WalletSchema(TenantWorkspaceEntitySchema):
    """Schema for wallet data."""

    wallet_purpose: WalletPurpose = WalletPurpose.regular
    owner_type: WalletOwnerType = WalletOwnerType.user
    balance_type: WalletBalanceType = WalletBalanceType.positive
    status: WalletStatus = WalletStatus.active

    main_currency: Currency = Currency.main_currency()
    is_default: bool = True


class BalanceSchema(BaseModel):
    """Schema for wallet balance information."""

    currency: Currency
    total: Decimal
    held: Decimal
    available: Decimal
    stats: dict[Currency, Decimal] = Field(default_factory=dict)
    meta_data: dict | None = None

    def __str__(self) -> str:
        """Return string representation of balance information."""
        return f"{self.currency.value}:{self.total}({self.held}+{self.available})"

    @model_validator(mode="before")
    @classmethod
    def validate_balance(cls, values: dict[str, object]) -> dict[str, object]:
        """
        Validate that at least two of total, held, and available are provided.

        Calculate the missing one when two are provided.
        """
        total = values.get("total")
        held = values.get("held")
        available = values.get("available")
        set_fields = [x is not None for x in (total, held, available)]
        num_set = sum(set_fields)

        if num_set < 2:
            raise BalanceFieldsRequiredError()

        if num_set == 2:
            if total is None:
                values["total"] = Decimal(held) + Decimal(available)
            elif held is None:
                values["held"] = Decimal(total) - Decimal(available)
            elif available is None:
                values["available"] = Decimal(total) - Decimal(held)
        elif num_set == 3 and (Decimal(total) != Decimal(held) + Decimal(available)):
            raise BalanceFieldsMismatchError(total, held, available)
        return values

    @model_validator(mode="after")
    def validate_meta_data(self) -> Self:
        """Initialize stats and meta_data if not provided."""
        if not self.stats:
            self.stats = {
                Currency.IRR: (self.total * self.currency.unit_value_irr),
                Currency.USD: (
                    self.total
                    * self.currency.unit_value_irr
                    / Currency.USD.unit_value_irr
                ),
                Currency.EUR: (
                    self.total
                    * self.currency.unit_value_irr
                    / Currency.EUR.unit_value_irr
                ),
            }
        if not self.meta_data:
            self.meta_data = self.currency.properties
        return self

    @computed_field
    @property
    def value_stats(self) -> dict[Currency, Decimal]:
        """Calculate value statistics across different currencies."""
        return {
            Currency.IRR: (self.total * self.currency.unit_value_irr),
            Currency.USD: (
                self.total * self.currency.unit_value_irr / Currency.USD.unit_value_irr
            ),
            Currency.EUR: (
                self.total * self.currency.unit_value_irr / Currency.EUR.unit_value_irr
            ),
        }

    @computed_field
    @property
    def properties(self) -> dict[Currency, Decimal]:
        """Currency-specific properties for this balance."""
        return self.currency.properties.get(self.currency)


class WalletDetailSchema(WalletSchema):
    """Detailed wallet schema including balance information."""

    balance: dict[str, BalanceSchema] = Field(default_factory=dict)


class WalletCreateSchema(WorkspaceOverrideCreateMixin):
    """Schema for creating a new wallet."""

    meta_data: dict | None = None

    wallet_purpose: WalletPurpose = WalletPurpose.regular
    owner_type: WalletOwnerType = WalletOwnerType.user
    balance_type: WalletBalanceType = WalletBalanceType.positive
    status: WalletStatus = WalletStatus.active

    main_currency: Currency = Currency.main_currency()
    is_default: bool = False


class WalletUpdateSchema(BaseModel):
    """Schema for updating an existing wallet."""

    meta_data: dict | None = None
    is_default: bool | None = None


class WalletTransferSchema(BaseModel):
    """Schema for wallet transfer operations."""

    # Always positive: deposit adds it, withdraw subtracts it. A negative
    # deposit would silently turn into a withdrawal and vice versa.
    amount: Decimal = Field(gt=0)
    currency: Currency = Currency.main_currency()
    treasury_wallet_id: str | None = None
    meta_data: dict | None = None
