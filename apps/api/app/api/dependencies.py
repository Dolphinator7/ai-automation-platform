from __future__ import annotations

from fastapi import Header, HTTPException


def get_tenant_id(x_tenant_id: str | None = Header(default=None, alias="X-Tenant-ID")) -> str:
    if not x_tenant_id:
        raise HTTPException(status_code=401, detail={"code": "TENANT_CONTEXT_MISSING", "message": "Tenant context is required."})
    return x_tenant_id
