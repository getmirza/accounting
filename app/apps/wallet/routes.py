"""routes module."""

import asyncio
from datetime import datetime
from decimal import Decimal

from fastapi import Query, Request
from fastapi_mongo_base.errors import BadRequestError, NotFoundError
from fastapi_mongo_base.schemas import PaginatedResponse
from fastapi_mongo_base.utils.usso_routes import AbstractWorkspaceUSSORouter
from usso.user import UserData

from server.config import Settings
from utils.access import require_scope

from . import services
from .models import Wallet
from .schemas import (
    BalanceSchema,
    WalletBalanceType,
    WalletCreateSchema,
    WalletDetailSchema,
    WalletPurpose,
    WalletTransferSchema,
    WalletUpdateSchema,
)


class WalletRouter(AbstractWorkspaceUSSORouter):
    """Router for wallet-related endpoints."""

    model = Wallet
    schema = WalletDetailSchema

    create_mine_if_not_found: bool = True

    def config_schemas(self, schema: type, **kwargs: object) -> None:
        """Configure schemas for wallet endpoints."""
        super().config_schemas(schema)
        self.retrieve_response_schema = WalletDetailSchema
        self.create_request_schema = WalletCreateSchema
        self.update_request_schema = WalletUpdateSchema

    def config_routes(self, **kwargs: object) -> None:
        """Configure routes for wallet endpoints."""

        super().config_routes(mine_route=True, **kwargs)
        self.router.add_api_route(
            "/{uid}/deposit",
            self.deposit,
            methods=["POST"],
            response_model=self.retrieve_response_schema,
            status_code=200,
        )
        self.router.add_api_route(
            "/{uid}/withdraw",
            self.withdraw,
            methods=["POST"],
            response_model=self.retrieve_response_schema,
            status_code=200,
        )

    async def get_balance_details(self, item: Wallet) -> dict[str, BalanceSchema]:
        """Get balance details for a wallet including amounts and holds."""
        amounts, helds = await asyncio.gather(
            item.get_balance(),
            item.get_held_amounts(),
        )
        return {
            currency: BalanceSchema(
                currency=currency,
                total=amounts.get(currency, Decimal(0)),
                held=helds.get(currency, Decimal(0)),
            )
            for currency in amounts
        }

    async def _list_items(
        self,
        request: Request,
        offset: int = 0,
        limit: int = 10,
        **kwargs: object,
    ) -> PaginatedResponse[WalletDetailSchema]:
        """List wallets with pagination and optional filters."""

        user = await self.get_user(request)
        limit = max(1, min(limit, Settings.page_max_limit))
        filters = self.get_list_filter_queries(user=user)
        if filters.get("__deny__"):
            return PaginatedResponse(
                items=[],
                total=0,
                offset=offset,
                limit=limit,
            )

        query = kwargs | filters
        items, total = await services.get_multiple_wallets_detail(
            offset=offset,
            limit=limit,
            tenant_id=user.tenant_id,
            **query,
        )
        return PaginatedResponse(
            items=items,
            offset=offset,
            limit=limit,
            total=total,
        )

    async def list_items(
        self,
        request: Request,
        offset: int = Query(0, ge=0),
        limit: int = Query(10, ge=1, le=Settings.page_max_limit),
        created_at_from: datetime | None = None,
        created_at_to: datetime | None = None,
        workspace_id: str | None = None,
    ) -> PaginatedResponse[WalletDetailSchema]:
        """List wallets with pagination and optional filters."""
        return await self._list_items(
            request=request,
            offset=offset,
            limit=limit,
            created_at_from=created_at_from,
            created_at_to=created_at_to,
            workspace_id=workspace_id,
        )

    async def retrieve_item(self, request: Request, uid: str) -> WalletDetailSchema:
        """Retrieve a specific wallet by UID."""
        user = await self.get_user(request)
        item: WalletDetailSchema | None = await services.get_wallet_detail(
            uid,
            tenant_id=user.tenant_id,
        )
        if not item:
            raise NotFoundError(
                error_code="wallet_not_found",
                detail=f"Wallet {uid} not found",
                message={
                    "en": f"Wallet {uid} not found",
                    "fa": f"کیف پول {uid} یافت نشد",
                },
            )
        await self.authorize(action="read", user=user, filter_data=item.model_dump())
        return item

    async def create_item(
        self,
        request: Request,
        data: WalletCreateSchema,
    ) -> WalletDetailSchema:
        """Create a new wallet."""
        user = await self.get_user(request)
        data.workspace_id = data.workspace_id or self._resolve_owner_id(user)

        await self.authorize(
            action="create",
            user=user,
            filter_data={
                "workspace_id": data.workspace_id,
                **data.model_dump(exclude_none=True, exclude={"workspace_id"}),
            },
        )
        # A treasury or a wallet allowed to go negative can hand out money
        # without limit, so owning the workspace is not enough to create one.
        if (
            data.wallet_purpose == WalletPurpose.treasury
            or data.balance_type == WalletBalanceType.negative
        ):
            require_scope(
                user,
                resource_path=self.resource_path,
                action="manage",
                filter_data={"workspace_id": data.workspace_id},
            )

        wallets: list[Wallet] = await Wallet.list_items(
            workspace_id=data.workspace_id,
            tenant_id=user.tenant_id,
            is_default=True,
        )
        if not wallets:
            data.is_default = True
        elif data.is_default:
            for wallet in wallets:
                wallet.is_default = False
                await wallet.save()

        item: Wallet = await Wallet.create_item({
            **data.model_dump(),
            "tenant_id": user.tenant_id,
        })
        balance = await self.get_balance_details(item)
        return self.create_response_schema(**item.model_dump(), balance=balance)

    async def update_item(
        self,
        request: Request,
        uid: str,
        data: WalletUpdateSchema,
    ) -> WalletDetailSchema:
        """Update a wallet."""
        return await super().update_item(request, uid, data)

    async def delete_item(self, request: Request, uid: str) -> WalletDetailSchema:
        """Delete a wallet (only if empty)."""
        user = await self.get_user(request)
        item: WalletDetailSchema = await services.get_wallet_detail(
            uid,
            tenant_id=user.tenant_id,
        )
        await self.authorize(action="delete", user=user, filter_data=item.model_dump())
        for currency, balance_schema in item.balance.items():
            if balance_schema.total != Decimal(0):
                raise BadRequestError(
                    error_code="wallet_not_empty",
                    detail=f"Wallet is not empty {currency}: {balance_schema}",
                    message={
                        "en": "Wallet must be empty before deletion.",
                        "fa": "برای حذف کیف پول، موجودی آن باید صفر باشد.",
                    },
                )

        return await super().delete_item(request, uid)

    async def _get_wallet_for_direct_transfer(
        self, user: UserData, uid: str
    ) -> Wallet:
        """
        Load a wallet for deposit/withdraw, allowed only by an explicit scope.

        Owning the wallet is deliberately not enough: these endpoints move
        money between the wallet and the treasury, so only services and
        admins that were granted the scope may call them.
        """
        item: Wallet = await self.get_item(
            uid,
            workspace_id=None,
            tenant_id=user.tenant_id,
            ignore_workspace_id=True,
        )
        require_scope(
            user,
            resource_path=self.resource_path,
            action="manage",
            filter_data=item.model_dump(),
        )
        return item

    async def deposit(
        self,
        request: Request,
        uid: str,
        data: WalletTransferSchema,
    ) -> WalletDetailSchema:
        """Deposit funds into a wallet (moves money out of the treasury)."""
        user = await self.get_user(request)
        item = await self._get_wallet_for_direct_transfer(user, uid)
        await services.transfer_wallet(
            item,
            data,
            user_id=user.uid,
            tenant_id=user.tenant_id,
        )
        balance = await self.get_balance_details(item)
        return self.retrieve_response_schema(**item.model_dump(), balance=balance)

    async def withdraw(
        self,
        request: Request,
        uid: str,
        data: WalletTransferSchema,
    ) -> WalletDetailSchema:
        """Withdraw funds from a wallet (moves money back to the treasury)."""
        user = await self.get_user(request)
        item = await self._get_wallet_for_direct_transfer(user, uid)
        data.amount = -data.amount
        await services.transfer_wallet(
            item,
            data,
            user_id=user.uid,
            tenant_id=user.tenant_id,
        )
        balance = await self.get_balance_details(item)
        return self.retrieve_response_schema(**item.model_dump(), balance=balance)


router = WalletRouter().router
