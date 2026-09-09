"""Routes for compound proposal endpoints."""

from fastapi import Request
from fastapi_mongo_base.errors import BadRequestError
from fastapi_mongo_base.utils.usso_routes import AbstractTenantUSSORouter

from .models import CompoundProposal
from .schemas import (
    CompoundProposalCreateSchema,
    CompoundProposalSchema,
    CompoundProposalStatus,
    CompoundProposalUpdateSchema,
)


class CompoundProposalRouter(AbstractTenantUSSORouter):
    """Router for /compound-proposals endpoints."""

    model = CompoundProposal
    schema = CompoundProposalSchema

    def __init__(self, **kwargs: object) -> None:
        """Initialize the router."""
        super().__init__(prefix="/compound-proposals", **kwargs)

    def config_routes(self, **kwargs: object) -> None:
        """Configure routes: no delete; add manual start."""
        super().config_routes(delete_route=False)
        self.router.add_api_route(
            "/{uid}/start",
            self.start_item,
            methods=["POST"],
            response_model=self.retrieve_response_schema,
            status_code=200,
        )

    async def create_item(
        self,
        request: Request,
        data: CompoundProposalCreateSchema,
    ) -> CompoundProposalSchema:
        """Create a compound proposal and start processing if status is init."""
        if data.status and data.status not in [
            CompoundProposalStatus.draft,
            CompoundProposalStatus.init,
        ]:
            raise BadRequestError(
                error_code="invalid_compound_proposal_status",
                detail="Compound proposal status must be draft or init",
                message={
                    "en": "Compound proposal status is invalid.",
                    "fa": "وضعیت درخواست تجمیعی نامعتبر است.",
                },
            )

        user = await self.get_user(request)
        await self.authorize(
            action="create",
            user=user,
            filter_data=data.model_dump(exclude_none=True),
        )

        data_dict = data.model_dump() | {
            "tenant_id": user.tenant_id,
            "issuer_id": user.uid,
            "user_id": user.uid,
        }

        item = CompoundProposal(**data_dict)
        await item.save()

        if item.status == CompoundProposalStatus.init:
            await item.start_processing()

        return self.create_response_schema(**item.model_dump())

    async def update_item(
        self,
        request: Request,
        uid: str,
        data: CompoundProposalUpdateSchema,
    ) -> CompoundProposalSchema:
        """
        Update a draft compound proposal; transitioning to init triggers processing.

        Args:
            request: The request object.
            uid: The compound proposal ID.
            data: The compound proposal update data.
        """
        user = await self.get_user(request)
        item: CompoundProposal = await self.get_item(
            uid,
            tenant_id=user.tenant_id,
            user_id=user.uid,
        )

        if item.status != CompoundProposalStatus.draft:
            raise BadRequestError(
                error_code="compound_proposal_not_editable",
                detail="Only draft compound proposals can be updated",
                message={
                    "en": "Only draft compound proposals can be updated.",
                    "fa": "فقط درخواست‌های تجمیعی پیش‌نویس قابل ویرایش هستند.",
                },
            )

        if data.status and data.status != CompoundProposalStatus.init:
            raise BadRequestError(
                error_code="invalid_compound_proposal_status_transition",
                detail="Compound proposal status can only be changed to init",
                message={
                    "en": "Compound proposal status can only be changed to init.",
                    "fa": (
                        "وضعیت درخواست تجمیعی فقط می‌تواند به حالت شروع پردازش "
                        "تغییر کند."
                    ),
                },
            )

        updated_item: CompoundProposal = await self.model.update_item(
            item,
            data.model_dump(exclude_none=True),
        )

        if updated_item.status == CompoundProposalStatus.init:
            return await self.start_item(request, item.uid)

        return self.update_response_schema(**updated_item.model_dump())

    async def start_item(self, request: Request, uid: str) -> CompoundProposalSchema:
        """Manually trigger processing of a compound proposal."""
        user = await self.get_user(request)
        item: CompoundProposal = await self.get_item(
            uid,
            tenant_id=user.tenant_id,
        )
        if item.status == CompoundProposalStatus.draft:
            item.status = CompoundProposalStatus.init
        await item.start_processing()
        return CompoundProposalSchema(**item.model_dump())


router = CompoundProposalRouter().router
