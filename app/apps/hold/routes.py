"""Hold routes for the accounting API."""

from datetime import datetime

import fastapi
from fastapi import Query, Request
from fastapi_mongo_base.errors import BadRequestError
from fastapi_mongo_base.schemas import PaginatedResponse
from fastapi_mongo_base.utils.usso_routes import AbstractWorkspaceUSSORouter

from apps.wallet.models import Wallet
from apps.wallet.routes import WalletRouter
from server.config import Settings

from . import ledger, models, schemas


class WalletHoldRouter(AbstractWorkspaceUSSORouter):
    """Router for wallet hold operations."""

    model = models.WalletHold
    schema = schemas.WalletHoldSchema
    resource = "hold"

    def __init__(self) -> None:
        """Initialize the wallet hold router."""
        super().__init__(
            prefix="/wallets/{wallet_id:str}/holds",
            tags=["Hold"],
        )

    def config_routes(self, **kwargs: object) -> None:
        """Configure the routes for wallet holds."""
        super().config_routes(delete_route=False)

        self.router.add_api_route(
            "/{currency}",
            self.list_items,
            methods=["GET"],
            response_model=self.list_response_schema,
            status_code=200,
        )

    async def list_items(
        self,
        request: Request,
        wallet_id: str | None = None,
        currency: str | None = None,
        offset: int = Query(0, ge=0),
        limit: int = Query(10, ge=1, le=Settings.page_max_limit),
        created_at_from: datetime | None = None,
        created_at_to: datetime | None = None,
    ) -> PaginatedResponse:
        """List wallet holds with pagination."""
        return await self._list_items(
            request=request,
            offset=offset,
            limit=limit,
            created_at_from=created_at_from,
            created_at_to=created_at_to,
            wallet_id=wallet_id,
            currency=currency,
        )

    async def retrieve_item(
        self,
        request: Request,
        uid: str,
        wallet_id: str | None = None,
    ) -> schemas.WalletHoldSchema:
        """Retrieve a specific wallet hold by ID."""
        user = await self.get_user(request)
        item = await self.get_item(
            uid=uid,
            workspace_id=None,
            tenant_id=user.tenant_id,
            wallet_id=wallet_id,
        )
        await self.authorize(
            action="read",
            user=user,
            filter_data=item.model_dump(),
        )
        return item

    async def create_item(
        self,
        request: Request,
        wallet_id: str,
        data: schemas.WalletHoldCreateSchema,
    ) -> schemas.WalletHoldSchema:
        """Create a new wallet hold."""
        user = await self.get_user(request)

        wallet: Wallet = await WalletRouter().get_item(
            wallet_id,
            tenant_id=user.tenant_id,
        )

        await self.authorize(
            action="create",
            user=user,
            filter_data=data.model_dump(exclude_none=True),
        )

        item = await ledger.place_hold(
            models.WalletHold(
                **data.model_dump(),
                tenant_id=user.tenant_id,
                wallet_id=wallet_id,
                workspace_id=wallet.workspace_id,
            )
        )
        return self.create_response_schema(**item.model_dump())

    async def update_item(
        self,
        request: Request,
        wallet_id: str,
        uid: str,
        data: schemas.WalletHoldUpdateSchema,
    ) -> schemas.WalletHoldSchema:
        """Update an existing wallet hold."""
        user = await self.get_user(request)

        item = await self.model.get_item(
            uid=uid,
            tenant_id=user.tenant_id,
            workspace_id=None,
            wallet_id=wallet_id,
            ignore_workspace_id=True,
        )

        await self.authorize(
            action="update",
            user=user,
            filter_data=data.model_dump(exclude_none=True),
        )

        changes = data.model_dump(exclude_none=True)
        new_status = changes.pop("status", None)
        if new_status is not None and new_status != item.status:
            if new_status == schemas.HoldStatus.ACTIVE:
                # Re-activating would reserve money again without a balance
                # check; place a new hold instead.
                raise BadRequestError(
                    error_code="hold_not_reactivatable",
                    detail="A closed hold cannot be made active again",
                    message={
                        "en": "A closed hold cannot be made active again.",
                        "fa": "بلوکه‌ی بسته‌شده دوباره فعال نمی‌شود.",
                    },
                )
            if item.status != schemas.HoldStatus.ACTIVE:
                raise BadRequestError(
                    error_code="hold_already_closed",
                    detail=f"Hold is already {item.status}",
                    message={
                        "en": "This hold is already closed.",
                        "fa": "این بلوکه قبلاً بسته شده است.",
                    },
                )
            item = await ledger.close_hold(item, schemas.HoldStatus(new_status))
        if changes:
            item = await self.model.update_item(item, changes)
        return self.create_response_schema(**item.model_dump())


class WalletHoldHRouter(WalletHoldRouter):
    """Router for wallet holds without wallet context."""

    def __init__(self) -> None:
        """Initialize the wallet hold router without wallet context."""
        super(WalletHoldRouter, self).__init__(
            prefix="/holds",
            tags=["Hold"],
        )

    def config_routes(self, **kwargs: object) -> None:
        """Configure routes for wallet holds without wallet context."""
        super(WalletHoldRouter, self).config_routes(
            create_route=False,
            update_route=False,
            delete_route=False,
            **kwargs,
        )


router = fastapi.APIRouter()
router.include_router(WalletHoldRouter().router)
router.include_router(WalletHoldHRouter().router)
