"""routes module."""

from datetime import datetime
from decimal import Decimal

import fastapi
from fastapi import Query, Request
from fastapi.responses import StreamingResponse
from fastapi_mongo_base.errors import ForbiddenError
from fastapi_mongo_base.schemas import PaginatedResponse
from fastapi_mongo_base.utils.usso_routes import AbstractWorkspaceUSSORouter

from core.enums import Currency, TransactionDirection
from server import config

from . import services
from .models import Transaction
from .schemas import TransactionSchema


class TransactionRouter(AbstractWorkspaceUSSORouter):
    """Router for transaction endpoints."""

    model = Transaction
    schema = TransactionSchema

    def config_routes(self, **kwargs: object) -> None:
        """Configure transaction routes."""
        super().config_routes(
            create_route=False,
            delete_route=False,
            mine_route=True,
            retrieve_route=False,
            **kwargs,
        )
        self.router.add_api_route(
            "/exports",
            self.create_export,
            methods=["POST"],
            response_class=StreamingResponse,
            status_code=200,
        )
        self.router.add_api_route(
            "/{uid:str}",
            self.retrieve_item,
            methods=["GET"],
            response_model=self.retrieve_response_schema,
            status_code=200,
        )

    async def get_in_schema(self, item: Transaction) -> TransactionSchema:
        """Convert transaction to schema."""
        return self.schema.model_validate(item, note=await item.get_note())

    def _list_filter_kwargs(
        self,
        *,
        currency: Currency | None = None,
        created_at_from: datetime | None = None,
        created_at_to: datetime | None = None,
        direction: TransactionDirection | None = None,
        amount_from: Decimal | None = None,
        amount_to: Decimal | None = None,
        wallet_id: str | None = None,
    ) -> dict[str, object]:
        return services.build_transaction_filter_kwargs(
            currency=currency,
            created_at_from=created_at_from,
            created_at_to=created_at_to,
            direction=direction,
            amount_from=amount_from,
            amount_to=amount_to,
            wallet_id=wallet_id,
        )

    async def list_items(
        self,
        request: Request,
        offset: int = 0,
        limit: int = 10,
        currency: Currency | None = None,
        created_at_from: datetime | None = None,
        created_at_to: datetime | None = None,
        direction: TransactionDirection | None = None,
        amount_from: Decimal | None = None,
        amount_to: Decimal | None = None,
        include_holds: bool = False,
    ) -> PaginatedResponse[TransactionSchema]:
        """List transactions; hold rows (amount 0) only when asked for."""
        return await self._list_items(
            request=request,
            offset=offset,
            limit=limit,
            include_holds=include_holds,
            **self._list_filter_kwargs(
                currency=currency,
                created_at_from=created_at_from,
                created_at_to=created_at_to,
                direction=direction,
                amount_from=amount_from,
                amount_to=amount_to,
            ),
        )

    async def create_export(
        self,
        request: Request,
        currency: Currency | None = None,
        created_at_from: datetime | None = None,
        created_at_to: datetime | None = None,
        direction: TransactionDirection | None = None,
        amount_from: Decimal | None = None,
        amount_to: Decimal | None = None,
    ) -> StreamingResponse:
        """Export filtered transactions to Excel."""
        user = await self.get_user(request)
        filters = self.get_list_filter_queries(user=user)
        if filters.get("__deny__"):
            raise ForbiddenError(
                detail="You do not have access to export transactions",
                message={
                    "en": "You do not have access to export transactions.",
                    "fa": "به خروجی گرفتن از تراکنش‌ها دسترسی ندارید.",  # ruff:ignore[ambiguous-unicode-character-string]
                },
            )

        excel_file, filename = await services.export_transactions(
            tenant_id=user.tenant_id,
            filters=self._list_filter_kwargs(
                currency=currency,
                created_at_from=created_at_from,
                created_at_to=created_at_to,
                direction=direction,
                amount_from=amount_from,
                amount_to=amount_to,
            )
            | filters,
        )
        return StreamingResponse(
            excel_file,
            media_type=(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ),
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    async def _list_items(
        self,
        request: Request,
        offset: int = 0,
        limit: int = 10,
        **kwargs: object,
    ) -> PaginatedResponse[TransactionSchema]:
        """List transactions with pagination."""
        user = await self.get_user(request)
        limit = max(1, min(limit, config.Settings.page_max_limit))

        filters = self.get_list_filter_queries(user=user)
        if filters.get("__deny__"):
            return PaginatedResponse(
                items=[],
                total=0,
                offset=offset,
                limit=limit,
            )

        items, total = await self.model.list_total_combined(
            offset=offset,
            limit=limit,
            tenant_id=user.tenant_id,
            **(kwargs | filters),
        )
        items_in_schema = [TransactionSchema.model_validate(item) for item in items]
        for item_in_schema, item in zip(items_in_schema, items, strict=True):
            item_in_schema.note = await item.get_note()

        return PaginatedResponse(
            items=items_in_schema,
            total=total,
            offset=offset,
            limit=limit,
        )

    async def retrieve_item(self, request: Request, uid: str) -> TransactionSchema:
        """Retrieve a single transaction."""
        user = await self.get_user(request)
        item: Transaction = await self.get_item(
            uid=uid,
            workspace_id=None,
            tenant_id=user.tenant_id,
            ignore_workspace_id=True,
        )
        item_in_schema = TransactionSchema.model_validate(item)
        item_in_schema.note = await item.get_note()
        await self.authorize(
            action="read",
            user=user,
            filter_data=item_in_schema.model_dump(),
        )
        return item_in_schema

    async def mine_items(
        self,
        request: Request,
        offset: int = Query(0, ge=0),
        limit: int = Query(10, ge=1, le=config.Settings.page_max_limit),
        currency: Currency | None = None,
        created_at_from: datetime | None = None,
        created_at_to: datetime | None = None,
        direction: TransactionDirection | None = None,
        amount_from: Decimal | None = None,
        amount_to: Decimal | None = None,
    ) -> PaginatedResponse[TransactionSchema]:
        """List transactions for the current user."""
        user = await self.get_user(request)
        workspace_id = self._resolve_owner_id(user)
        return await self._list_items(
            request=request,
            offset=offset,
            limit=limit,
            **{self.owner_attr: workspace_id},
            **self._list_filter_kwargs(
                currency=currency,
                created_at_from=created_at_from,
                created_at_to=created_at_to,
                direction=direction,
                amount_from=amount_from,
                amount_to=amount_to,
            ),
        )


class TransactionWRouter(TransactionRouter):
    """Router for wallet-specific transaction endpoints."""

    def __init__(self) -> None:
        """Initialize wallet transaction router."""
        super(TransactionRouter, self).__init__(
            prefix="/wallets/{wallet_id:str}/transactions",
        )

    async def list_items(
        self,
        request: Request,
        wallet_id: str,
        offset: int = Query(0, ge=0),
        limit: int = Query(10, ge=1, le=config.Settings.page_max_limit),
        currency: Currency | None = None,
        created_at_from: datetime | None = None,
        created_at_to: datetime | None = None,
        direction: TransactionDirection | None = None,
        amount_from: Decimal | None = None,
        amount_to: Decimal | None = None,
        include_holds: bool = False,
    ) -> PaginatedResponse:
        """List a wallet's transactions; hold rows only when asked for."""
        return await self._list_items(
            request,
            offset=offset,
            limit=limit,
            include_holds=include_holds,
            **self._list_filter_kwargs(
                currency=currency,
                created_at_from=created_at_from,
                created_at_to=created_at_to,
                direction=direction,
                amount_from=amount_from,
                amount_to=amount_to,
                wallet_id=wallet_id,
            ),
        )

    async def create_export(
        self,
        request: Request,
        wallet_id: str,
        currency: Currency | None = None,
        created_at_from: datetime | None = None,
        created_at_to: datetime | None = None,
        direction: TransactionDirection | None = None,
        amount_from: Decimal | None = None,
        amount_to: Decimal | None = None,
    ) -> StreamingResponse:
        """Export wallet transactions to Excel."""
        user = await self.get_user(request)
        filters = self.get_list_filter_queries(user=user)
        if filters.get("__deny__"):
            raise ForbiddenError(
                detail="You do not have access to export wallet transactions",
                message={
                    "en": "You do not have access to export wallet transactions.",
                    "fa": "به خروجی گرفتن از تراکنش‌های کیف پول دسترسی ندارید.",
                },
            )

        excel_file, filename = await services.export_transactions(
            tenant_id=user.tenant_id,
            filters=self._list_filter_kwargs(
                currency=currency,
                created_at_from=created_at_from,
                created_at_to=created_at_to,
                direction=direction,
                amount_from=amount_from,
                amount_to=amount_to,
                wallet_id=wallet_id,
            )
            | filters,
        )
        return StreamingResponse(
            excel_file,
            media_type=(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ),
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )


router = fastapi.APIRouter()
router.include_router(TransactionRouter().router)
router.include_router(TransactionWRouter().router)
