"""Routes for compound proposal endpoints."""

from fastapi import Request, Response
from fastapi_mongo_base.errors import BadRequestError
from fastapi_mongo_base.utils.usso_routes import AbstractTenantUSSORouter
from pymongo.errors import DuplicateKeyError
from usso.user import UserData

from apps.proposal.execution import transfer_lock_key
from utils.access import require_creator_or_scope
from utils.lock import lock_keys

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
        response: Response,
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
        created = True
        if data.idempotency_key:
            item, created = await self._get_or_create_idempotent_item(
                item,
                data,
                user.tenant_id,
            )
            item = await self._process_idempotent_item(
                item,
                tenant_id=user.tenant_id,
                idempotency_key=data.idempotency_key,
            )
        else:
            await item.save()
        if not data.idempotency_key and item.status == CompoundProposalStatus.init:
            await item.start_processing()

        if not created:
            response.status_code = 200
        return self.create_response_schema(**item.model_dump())

    async def _get_or_create_idempotent_item(
        self,
        item: CompoundProposal,
        data: CompoundProposalCreateSchema,
        tenant_id: str,
    ) -> tuple[CompoundProposal, bool]:
        """Persist one proposal per tenant and idempotency key."""
        existing = await self.model.find_one({
            "tenant_id": tenant_id,
            "idempotency_key": data.idempotency_key,
        })
        if existing:
            self._validate_idempotent_replay(existing, data)
            return existing, False

        try:
            await item.save()
        except DuplicateKeyError:
            existing = await self.model.find_one({
                "tenant_id": tenant_id,
                "idempotency_key": data.idempotency_key,
            })
            if existing is None:
                raise
            self._validate_idempotent_replay(existing, data)
            return existing, False
        else:
            return item, True

    async def _process_idempotent_item(
        self,
        item: CompoundProposal,
        *,
        tenant_id: str,
        idempotency_key: str,
    ) -> CompoundProposal:
        """Serialize retries and recover commits whose final status was lost."""
        async with lock_keys([
            f"compound-proposal-idempotency:{tenant_id}:{idempotency_key}",
        ]):
            item = await self.model.find_one({
                "tenant_id": tenant_id,
                "idempotency_key": idempotency_key,
            })
            if item is None:
                raise RuntimeError("Saved idempotent compound proposal disappeared")

            if item.status == CompoundProposalStatus.processing:
                # A concurrent caller may observe an active SQL transaction
                # before its final Mongo status write. Never reset that state
                # to init merely because the ledger rows are not committed yet.
                if await item.get_transactions():
                    item.status = CompoundProposalStatus.completed
                    await item.save()
                return item

            if item.status == CompoundProposalStatus.error:
                item.status = (
                    CompoundProposalStatus.completed
                    if await item.get_transactions()
                    else CompoundProposalStatus.init
                )
                await item.save()

            if item.status == CompoundProposalStatus.init:
                await item.start_processing()
        return item

    @staticmethod
    def _validate_idempotent_replay(
        existing: CompoundProposal,
        data: CompoundProposalCreateSchema,
    ) -> None:
        """Reject reuse of a key for a different transfer request."""
        if (
            existing.description != data.description
            or existing.note != data.note
            or existing.legs != data.legs
            or existing.meta_data != data.meta_data
        ):
            raise BadRequestError(
                status_code=409,
                error_code="idempotency_key_conflict",
                detail="Idempotency key was already used for a different proposal",
                message={
                    "en": "Idempotency key was already used for another proposal.",
                    "fa": "این کلید قبلاً برای درخواست حسابداری دیگری استفاده شده است.",
                },
            )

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
        # Read and save under the transfer lock, so a stale draft can never be
        # written back over a transfer another request has just claimed.
        async with lock_keys([transfer_lock_key(uid)]):
            item: CompoundProposal = await self.get_item(
                uid, tenant_id=user.tenant_id
            )
            self._require_creator_or_scope(user, item)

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
                            "وضعیت درخواست تجمیعی فقط می‌تواند به حالت شروع "
                            "پردازش تغییر کند."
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
        """
        Manually trigger processing of a compound proposal.

        Only its creator, or a caller holding the scope, may start it. One
        that already left draft/init is returned as it is, so a repeated
        start never re-runs it or marks a completed transfer as an error.
        """
        user = await self.get_user(request)
        item: CompoundProposal = await self.get_item(uid, tenant_id=user.tenant_id)
        self._require_creator_or_scope(user, item)
        if item.status not in (
            CompoundProposalStatus.draft,
            CompoundProposalStatus.init,
        ):
            return CompoundProposalSchema(**item.model_dump())
        if item.status == CompoundProposalStatus.draft:
            item.status = CompoundProposalStatus.init
        await item.start_processing()
        return CompoundProposalSchema(**item.model_dump())

    def _require_creator_or_scope(self, user: UserData, item: CompoundProposal) -> None:
        """
        Allow the proposal's creator, or a caller with the update scope.

        Checked here, not left to the shared library: its item lookup does
        not filter by owner, so without this any user in the tenant could
        edit or start someone else's proposal.
        """
        require_creator_or_scope(
            user,
            created_by={item.user_id, item.issuer_id},
            resource_path=self.resource_path,
            action="update",
            # Only the fields a scope may legitimately be limited by; any
            # other field could otherwise match a filter by coincidence.
            filter_data={"tenant_id": item.tenant_id, "user_id": item.user_id},
        )


router = CompoundProposalRouter().router
