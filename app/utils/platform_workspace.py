"""Resolve tenant platform workspace for system wallets."""

from __future__ import annotations

import os

from fastapi_mongo_base.errors import BaseHTTPException

from server.config import Settings


def resolve_platform_workspace_id(tenant_id: str) -> str:
    """
    Return the workspace id used for tenant system wallets.

    Uses ``PLATFORM_WORKSPACE_ID_<TENANT>``, then service settings, then
    ``PLATFORM_WORKSPACE_ID``. Set one of these in deployment; USSO tenant
    config ``workspace.platform_workspace_id`` should match the same value.
    """
    env_tenant_key = f"PLATFORM_WORKSPACE_ID_{tenant_id.upper().replace('-', '_')}"
    for candidate in (
        os.getenv(env_tenant_key),
        Settings.platform_workspace_id,
        os.getenv("PLATFORM_WORKSPACE_ID"),
    ):
        if candidate:
            return candidate

    raise BaseHTTPException(
        error_code="platform_workspace_unconfigured",
        detail=f"No platform workspace for tenant {tenant_id}",
        message={
            "en": "Platform workspace is not configured for this tenant.",
            "fa": "فضای کاری پلتفرم برای این سامانه تنظیم نشده است.",
        },
    )
