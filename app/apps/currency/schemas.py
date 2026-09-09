"""Currency schemas for the accounting API."""

from pydantic import BaseModel, ConfigDict

from core.enums import Currency


class CurrencySchema(BaseModel):
    """Schema for currency information."""

    currency: Currency | None = None
    name: dict[str, str] | None = None
    symbol: str | None = None
    precision: int | None = None
    icon: str | None = None
    is_crypto: bool | None = None
    color: str | None = None

    model_config = ConfigDict(from_attributes=True)
