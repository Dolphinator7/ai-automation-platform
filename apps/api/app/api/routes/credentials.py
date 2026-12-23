from __future__ import annotations

from typing import TypeVar

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import get_tenant_id
from app.database import get_db
from app.schemas import CredentialCreateRequest, CredentialRotateRequest, CredentialUpdateRequest
from app.services.credential_service import CredentialEncryptionKeyUnavailable, CredentialInUse, CredentialService, CredentialUnavailable

router = APIRouter(prefix="/credentials", tags=["credentials"])
RequestModel = TypeVar("RequestModel", bound=BaseModel)


async def parse_credential_request(request: Request, schema: type[RequestModel]) -> RequestModel:
    try:
        body = await request.json()
        return schema.model_validate(body)
    except (ValueError, ValidationError):
        raise HTTPException(
            status_code=400,
            detail={"code": "CREDENTIAL_REQUEST_INVALID", "message": "Credential request is invalid."},
        ) from None


def credential_error(exc: Exception) -> HTTPException:
    if isinstance(exc, CredentialEncryptionKeyUnavailable):
        return HTTPException(
            status_code=503,
            detail={"code": "CREDENTIAL_ENCRYPTION_UNAVAILABLE", "message": "Credential encryption is not configured."},
        )
    if isinstance(exc, CredentialUnavailable):
        return HTTPException(
            status_code=404,
            detail={"code": "CREDENTIAL_NOT_FOUND", "message": "Credential was not found or is unavailable."},
        )
    if isinstance(exc, CredentialInUse):
        return HTTPException(status_code=409, detail={"code": "CREDENTIAL_IN_USE", "message": "Delete dependent integration connections before deleting this credential."})
    return HTTPException(
        status_code=409,
        detail={"code": "CREDENTIAL_UPDATE_CONFLICT", "message": "Credential could not be updated."},
    )


@router.get("")
def list_credentials(
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict:
    credentials = CredentialService(db).list_metadata(tenant_id=tenant_id)
    return {"items": [CredentialService.metadata(item) for item in credentials], "total": len(credentials)}


@router.post("", status_code=201)
async def create_credential(
    request: Request,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict:
    payload = await parse_credential_request(request, CredentialCreateRequest)
    try:
        credential = CredentialService(db).create(
            tenant_id=tenant_id,
            name=payload.name,
            provider=payload.provider,
            description=payload.description,
            secret_material=payload.secret,
        )
    except CredentialEncryptionKeyUnavailable as exc:
        db.rollback()
        raise credential_error(exc) from None
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": "CREDENTIAL_NAME_CONFLICT", "message": "A credential with this name already exists."},
        ) from None
    return CredentialService.metadata(credential)


@router.get("/{credential_id}")
def get_credential(
    credential_id: str,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict:
    service = CredentialService(db)
    try:
        credential = service.get_metadata(tenant_id=tenant_id, credential_id=credential_id)
    except CredentialUnavailable as exc:
        raise credential_error(exc) from None
    return service.metadata(credential)


@router.patch("/{credential_id}")
async def update_credential(
    credential_id: str,
    request: Request,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict:
    payload = await parse_credential_request(request, CredentialUpdateRequest)
    if not payload.model_fields_set:
        raise HTTPException(status_code=400, detail={"code": "CREDENTIAL_UPDATE_EMPTY", "message": "At least one metadata field is required."})
    service = CredentialService(db)
    try:
        credential = service.update_metadata(
            tenant_id=tenant_id,
            credential_id=credential_id,
            name=payload.name,
            provider=payload.provider,
            description=payload.description,
            update_description="description" in payload.model_fields_set,
        )
    except CredentialUnavailable as exc:
        raise credential_error(exc) from None
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail={"code": "CREDENTIAL_NAME_CONFLICT", "message": "A credential with this name already exists."}) from None
    return service.metadata(credential)


@router.post("/{credential_id}/rotate")
async def rotate_credential(
    credential_id: str,
    request: Request,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict:
    payload = await parse_credential_request(request, CredentialRotateRequest)
    service = CredentialService(db)
    try:
        credential = service.rotate(
            tenant_id=tenant_id,
            credential_id=credential_id,
            secret_material=payload.secret,
        )
    except (CredentialUnavailable, CredentialEncryptionKeyUnavailable) as exc:
        db.rollback()
        raise credential_error(exc) from None
    return service.metadata(credential)


@router.post("/{credential_id}/revoke")
def revoke_credential(
    credential_id: str,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict:
    service = CredentialService(db)
    try:
        credential = service.revoke(tenant_id=tenant_id, credential_id=credential_id)
    except CredentialUnavailable as exc:
        raise credential_error(exc) from None
    return service.metadata(credential)


@router.delete("/{credential_id}", status_code=204)
def delete_credential(
    credential_id: str,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> Response:
    try:
        CredentialService(db).delete(tenant_id=tenant_id, credential_id=credential_id)
    except CredentialInUse as exc:
        raise credential_error(exc) from None
    except CredentialUnavailable as exc:
        raise credential_error(exc) from None
    return Response(status_code=204)


@router.get("/{credential_id}/usage")
def list_credential_usage(
    credential_id: str,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict:
    service = CredentialService(db)
    try:
        items = service.list_usage(tenant_id=tenant_id, credential_id=credential_id)
    except CredentialUnavailable as exc:
        raise credential_error(exc) from None
    return {
        "items": [
            {
                "execution_id": item.execution_id,
                "action_type": item.action_type,
                "used_at": item.used_at.isoformat(),
            }
            for item in items
        ],
        "total": len(items),
    }
