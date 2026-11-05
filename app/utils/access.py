"""
Access checks that do not rely on owning the object.

The shared router library treats "this wallet belongs to your workspace" as
owner-level access, which outranks every action. That is right for reading a
wallet, but wrong for actions that create or move money out of thin air: a
user must never be able to top up their own wallet from the treasury.

These helpers only look at the caller's granted scopes, so they keep working
the same way whatever the library's ownership rules become.
"""

from fastapi_mongo_base.errors import ForbiddenError
from usso import authorization
from usso.user import UserData


def has_scope(
    user: UserData,
    *,
    resource_path: str,
    action: str,
    filter_data: dict | None = None,
) -> bool:
    """
    Return True when one of the caller's scopes grants this action.

    With ``filter_data=None`` only an unrestricted scope matches (e.g.
    ``manage:finance/*/*`` or ``*:*``); a scope limited by a filter such as
    ``?workspace_id=...`` does not. With ``filter_data``, usso checks each
    field on its own and grants access if any single field satisfies all of
    a scope's filters, so pass only the fields a scope may be limited by.
    """
    return authorization.check_access(
        user_scopes=list(user.scopes or []),
        resource_path=resource_path,
        action=action,
        filters=filter_data,
    )


def require_scope(
    user: UserData,
    *,
    resource_path: str,
    action: str,
    filter_data: dict | None = None,
) -> None:
    """Raise 403 unless one of the caller's scopes grants this action."""
    if not has_scope(
        user,
        resource_path=resource_path,
        action=action,
        filter_data=filter_data,
    ):
        raise ForbiddenError(
            detail=f"User {user.uid} is not allowed to {action} {resource_path}",
        )


def require_creator_or_scope(
    user: UserData,
    *,
    created_by: set[str | None],
    resource_path: str,
    action: str,
    filter_data: dict | None = None,
) -> None:
    """Allow the user who created the object, or a caller holding the scope."""
    if user.uid in created_by - {None}:
        return
    require_scope(
        user,
        resource_path=resource_path,
        action=action,
        filter_data=filter_data,
    )
