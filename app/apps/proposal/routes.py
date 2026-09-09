"""Proposal routes."""

from fastapi import Request
from fastapi_mongo_base.errors import BadRequestError
from fastapi_mongo_base.utils.usso_routes import AbstractTenantUSSORouter

from .models import Proposal
from .schemas import ProposalCreateSchema, ProposalSchema, ProposalUpdateSchema


class ProposalRouter(AbstractTenantUSSORouter):
    """Router for proposal endpoints."""

    model = Proposal
    schema = ProposalSchema

    def config_routes(self, **kwargs: object) -> None:
        """Configure proposal routes."""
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
        data: ProposalCreateSchema,
    ) -> ProposalSchema:
        """Create a new proposal."""
        if data.status and data.status not in ["draft", "init"]:
            raise BadRequestError(
                error_code="invalid_proposal_status",
                detail="Proposal status must be draft or init",
                message={
                    "en": "Proposal status is invalid.",
                    "fa": "وضعیت درخواست نامعتبر است.",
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

        item = Proposal(**data_dict)
        await item.save()

        if item.status == "init":
            await item.start_processing()

        return self.create_response_schema(**item.model_dump())

    async def update_item(
        self,
        request: Request,
        uid: str,
        data: ProposalUpdateSchema,
    ) -> ProposalSchema:
        """Update an existing proposal."""
        user = await self.get_user(request)
        item = await self.get_item(
            uid,
            tenant_id=user.tenant_id,
            user_id=user.uid,
        )

        if item.status != "draft":
            raise BadRequestError(
                error_code="proposal_not_editable",
                detail="Only draft proposals can be updated",
                message={
                    "en": "Only draft proposals can be updated.",
                    "fa": "فقط درخواست‌های پیش‌نویس قابل ویرایش هستند.",
                },
            )

        if data.status and data.status != "init":
            raise BadRequestError(
                error_code="invalid_proposal_status_transition",
                detail="Proposal status can only be changed to init",
                message={
                    "en": "Proposal status can only be changed to init.",
                    "fa": "وضعیت درخواست فقط می‌تواند به حالت شروع پردازش تغییر کند.",
                },
            )

        updated_item: Proposal = await self.model.update_item(
            item,
            data.model_dump(exclude_none=True),
        )

        if updated_item.status == "init":
            return await self.start_item(request, item.uid)

        return self.update_response_schema(**updated_item.model_dump())

    async def start_item(self, request: Request, uid: str) -> ProposalSchema:
        """Start processing a proposal."""
        user = await self.get_user(request)
        # TODO check who can start processing of the proposal
        item: Proposal = await self.get_item(
            uid,
            tenant_id=user.tenant_id,
        )
        if item.status == "draft":
            item.status = "init"
        await item.start_processing()
        return ProposalSchema(**item.model_dump())


router = ProposalRouter().router
