"""Core enumerations for the accounting application."""

from enum import StrEnum
from typing import Self


class Currency(StrEnum):
    """Currency enumeration with properties."""

    IRR = "IRR"

    USD = "USD"
    EUR = "EUR"

    @classmethod
    def main_currency(cls) -> Self:
        """Return the main currency."""
        return cls.IRR

    @property
    def properties(self) -> dict[str, dict[str, str | int | bool]]:
        """Currency properties."""
        return {
            Currency.IRR: {
                "name": {
                    "fa": "ریال",
                    "en": "Iranian Rial",
                },
                "symbol": "IRR",
                "precision": 0,
                "icon": "https://flagcdn.com/w40/ir.png",
                "is_crypto": False,
                "color": "#1976d2",
                "unit_value_irr": 1,
            },
            Currency.USD: {
                "name": {
                    "fa": "دلار",
                    "en": "Dollar",
                },
                "symbol": "USD",
                "precision": 2,
                "icon": "https://flagcdn.com/w40/us.png",
                "is_crypto": False,
                "color": "#f7931a",
                "unit_value_irr": 900000,
            },
            Currency.EUR: {
                "name": {
                    "fa": "یورو",
                    "en": "Euro",
                },
                "symbol": "EUR",
                "precision": 2,
                "icon": "https://flagcdn.com/w40/eu.png",
                "is_crypto": False,
                "color": "#26a17b",
                "unit_value_irr": 1000000,
            },
        }.get(self, {})

    @property
    def currency(self) -> Self:
        """Currency instance."""
        return self

    @property
    def name(self) -> dict:
        """Currency name in multiple languages."""
        return self.properties.get("name")

    @property
    def symbol(self) -> str:
        """Currency symbol."""
        return self.properties.get("symbol")

    @property
    def precision(self) -> int:
        """Currency decimal precision."""
        return self.properties.get("precision")

    @property
    def icon(self) -> str:
        """Currency icon URL."""
        return self.properties.get("icon")

    @property
    def is_crypto(self) -> bool:
        """Check if currency is a cryptocurrency."""
        return self.properties.get("is_crypto")

    @property
    def color(self) -> str:
        """Currency color code."""
        return self.properties.get("color")

    @property
    def unit_value_irr(self) -> int:
        """Unit value in IRR."""
        return self.properties.get("unit_value_irr")


class StatusEnum(StrEnum):
    """Status enumeration for entities."""

    ACTIVE = "active"
    INACTIVE = "inactive"
    SUSPENDED = "suspended"


class TransactionDirection(StrEnum):
    """Transaction flow direction based on signed amount."""

    DEPOSIT = "deposit"
    WITHDRAW = "withdraw"
