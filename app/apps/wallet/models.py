"""Wallet models module."""

from datetime import datetime
from decimal import Decimal

from fastapi_mongo_base.models import TenantWorkspaceEntity

from apps.hold import schemas as hold_schemas
from core.enums import Currency, StatusEnum

from . import schemas


class Wallet(schemas.WalletSchema, TenantWorkspaceEntity):
    """Wallet model for managing user financial accounts."""

    async def get_holds(
        self,
        currency: str | None = None,
        status: StatusEnum | None = StatusEnum.ACTIVE,
    ) -> list:
        """Get holds for this wallet with optional currency and status filters."""
        from apps.hold.services import get_holds

        return await get_holds(
            wallet=self,
            currency=currency,
            status=status,
        )

    async def get_transactions(
        self,
        create_at_from: datetime | None = None,
        create_at_to: datetime | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> list:
        """
        Get transactions for this wallet with optional date and pagination filters.

        Returns transactions with optional filtering by date range and pagination.
        """
        from apps.transaction.models import Transaction

        return await Transaction.list_items(
            wallet_id=self.uid,
            create_at_from=create_at_from,
            create_at_to=create_at_to,
            offset=offset,
            limit=limit,
        )

    async def get_currencies(self) -> list[Currency]:
        """Get all currencies supported by this wallet."""
        from apps.transaction.services import get_currencies

        return await get_currencies(wallet=self)

    async def get_balance(self, currency: str | None = None) -> dict[str, Decimal]:
        """Get the balance for this wallet, optionally filtered by currency."""
        from apps.transaction.services import get_balance

        return await get_balance(wallet_id=self.uid, currency=currency)

    @classmethod
    async def get_multiple_wallets_balances(
        cls,
        wallet_ids: list[str],
    ) -> dict[str, dict[str, Decimal]]:
        """Get balances for multiple wallets at once."""
        from apps.transaction.services import get_multiple_wallets_balances

        return await get_multiple_wallets_balances(wallet_ids)

    async def get_held_amount(
        self,
        currency: str | None = None,
        status: StatusEnum = StatusEnum.ACTIVE,
        exclude_hold_id: str | None = None,
        **kwargs: object,
    ) -> Decimal:
        """Held amount of one currency, from the newest ledger row."""
        held = await self.get_held_amounts()
        return (
            held.get(str(currency), Decimal(0))
            if currency
            else sum(held.values(), Decimal(0))
        )

    async def get_held_amounts(
        self,
        status: StatusEnum = StatusEnum.ACTIVE,
        exclude_hold_id: str | None = None,
        **kwargs: object,
    ) -> dict[str, Decimal]:
        """Held amount per currency, from the newest ledger rows (not summed holds)."""
        from apps.transaction.repository import get_latest_states_for_wallets

        states = await get_latest_states_for_wallets([self.uid])
        return {cur: held for cur, (_balance, held) in states.get(self.uid, {}).items()}

    @classmethod
    async def get_multiple_wallets_held_amounts(
        cls,
        wallet_ids: list[str],
    ) -> dict[str, dict[str, Decimal]]:
        """Get held amounts for multiple wallets at once."""
        from apps.hold.services import get_multiple_wallets_held_amounts

        return await get_multiple_wallets_held_amounts(wallet_ids)

    @classmethod
    async def get_wallet_detail(
        cls,
        uid: str,
        *,
        tenant_id: str,
        workspace_id: str | None = None,
        exclude_hold_id: str | None = None,
    ) -> schemas.WalletDetailSchema:
        """
        Get wallet details with hold amounts summed by currency in a single query.

        Args:
            uid: Wallet UID
            tenant_id: Tenant ID
            workspace_id: Optional workspace ID filter
            exclude_hold_id: Optional hold ID to exclude from calculations

        Returns:
            Dictionary containing wallet details and hold amounts by currency
        """
        from .services import get_wallet_detail

        return await get_wallet_detail(
            uid,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            exclude_hold_id=exclude_hold_id,
        )

    @classmethod
    async def get_multiple_wallets_detail(
        cls,
        wallet_ids: list[str],
        *,
        tenant_id: str,
        exclude_hold_ids: dict[str, str] | None = None,
    ) -> tuple[list[schemas.WalletDetailSchema], int]:
        """
        Get wallet details with balance including latest transaction amount.

        Get held amounts for each currency for multiple wallets in a single query.

        Args:
            wallet_ids: List of wallet IDs
            tenant_id: Tenant ID
            exclude_hold_ids: Optional dict of hold IDs to exclude from calculations

        Returns:
            Dictionary containing wallet details and hold amounts by currency
        """
        from .services import get_multiple_wallets_detail

        return await get_multiple_wallets_detail(
            uid_in=wallet_ids,
            tenant_id=tenant_id,
            exclude_hold_ids=exclude_hold_ids,
            limit=max(len(wallet_ids), 1),
        )

    @classmethod
    async def get_multiple_wallets_detail_with_holds(
        cls,
        wallet_ids: list[str],
        *,
        tenant_id: str,
        exclude_hold_ids: dict[str, str] | None = None,
    ) -> tuple[list[schemas.WalletDetailSchema], list[hold_schemas.WalletHoldSchema]]:
        """
        Get wallet details with balance including latest transaction amount.

        Get held amounts for each currency for multiple wallets in a single query.

        Args:
            wallet_ids: List of wallet IDs
            tenant_id: Tenant ID
            exclude_hold_ids: Optional dict of hold IDs to exclude from calculations

        Returns:
            Dictionary containing wallet details and hold amounts by currency
        """
        from .services import get_multiple_wallets_detail_with_holds

        return await get_multiple_wallets_detail_with_holds(
            uid_in=wallet_ids,
            tenant_id=tenant_id,
            exclude_hold_ids=exclude_hold_ids,
            limit=max(len(wallet_ids), 1),
        )
