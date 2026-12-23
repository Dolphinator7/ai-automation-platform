from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import get_tenant_id
from app.database import get_db
from app.schemas import IntegrationCreateRequest, IntegrationUpdateRequest
from app.services.integration_service import (
    IntegrationConfigurationInvalid,
    IntegrationConnectionUnavailable,
    IntegrationService,
)

router = APIRouter(prefix="/integrations", tags=["integrations"])


def integration_error(exc: Exception) -> HTTPException:
    if isinstance(exc, IntegrationConfigurationInvalid):
        return HTTPException(400, detail={"code": str(exc), "message": "Integration configuration is invalid or contains protected fields."})
    if isinstance(exc, IntegrationConnectionUnavailable):
        code = str(exc)
        return HTTPException(400 if code in {"INTEGRATION_NOT_AVAILABLE", "INTEGRATION_PROVIDER_UNKNOWN"} else 404,
                             detail={"code": code, "message": "The integration provider or connection is unavailable."})
    return HTTPException(409, detail={"code": "INTEGRATION_UPDATE_CONFLICT", "message": "The integration could not be updated."})


@router.get("")
def list_integrations(db: Session = Depends(get_db), tenant_id: str = Depends(get_tenant_id)) -> dict:
    service = IntegrationService(db)
    return {
        "providers": service.catalog(),
        "connections": [service.metadata(item) for item in service.list_connections(tenant_id=tenant_id)],
    }


@router.post("", status_code=201)
def create_integration(
    payload: IntegrationCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict:
    try:
        connection = IntegrationService(db).create(
            tenant_id=tenant_id, provider=payload.provider, name=payload.name,
            credential_id=payload.credential_id, configuration=payload.configuration,
            correlation_id=request.state.correlation_id,
        )
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, detail={"code": "INTEGRATION_NAME_CONFLICT", "message": "An integration with this name already exists."}) from None
    except (IntegrationConfigurationInvalid, IntegrationConnectionUnavailable) as exc:
        db.rollback()
        raise integration_error(exc) from None
    return IntegrationService.metadata(connection)


@router.get("/{connection_id}")
def get_integration(connection_id: str, db: Session = Depends(get_db), tenant_id: str = Depends(get_tenant_id)) -> dict:
    service = IntegrationService(db)
    try:
        return service.metadata(service.get(tenant_id=tenant_id, connection_id=connection_id))
    except IntegrationConnectionUnavailable as exc:
        raise integration_error(exc) from None


@router.patch("/{connection_id}")
def update_integration(
    connection_id: str,
    payload: IntegrationUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict:
    if not payload.model_fields_set:
        raise HTTPException(400, detail={"code": "INTEGRATION_UPDATE_EMPTY", "message": "At least one integration field is required."})
    service = IntegrationService(db)
    try:
        connection = service.update(
            tenant_id=tenant_id, connection_id=connection_id, name=payload.name,
            credential_id=payload.credential_id, configuration=payload.configuration,
            update_configuration="configuration" in payload.model_fields_set,
            correlation_id=request.headers.get("X-Correlation-ID") or request.state.correlation_id,
        )
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, detail={"code": "INTEGRATION_NAME_CONFLICT", "message": "An integration with this name already exists."}) from None
    except (IntegrationConfigurationInvalid, IntegrationConnectionUnavailable) as exc:
        db.rollback()
        raise integration_error(exc) from None
    return service.metadata(connection)


@router.delete("/{connection_id}", status_code=204)
def delete_integration(connection_id: str, request: Request, db: Session = Depends(get_db), tenant_id: str = Depends(get_tenant_id)) -> Response:
    try:
        IntegrationService(db).delete(tenant_id=tenant_id, connection_id=connection_id, correlation_id=request.headers.get("X-Correlation-ID") or request.state.correlation_id)
    except IntegrationConnectionUnavailable as exc:
        raise integration_error(exc) from None
    return Response(status_code=204)


@router.post("/{connection_id}/test")
def test_integration(connection_id: str, request: Request, db: Session = Depends(get_db), tenant_id: str = Depends(get_tenant_id)) -> dict:
    try:
        connection = IntegrationService(db).test(tenant_id=tenant_id, connection_id=connection_id, correlation_id=request.headers.get("X-Correlation-ID") or request.state.correlation_id)
    except IntegrationConnectionUnavailable as exc:
        raise integration_error(exc) from None
    return IntegrationService.metadata(connection)


@router.post("/{connection_id}/enable")
def enable_integration(connection_id: str, request: Request, db: Session = Depends(get_db), tenant_id: str = Depends(get_tenant_id)) -> dict:
    try:
        connection = IntegrationService(db).enable(tenant_id=tenant_id, connection_id=connection_id, correlation_id=request.headers.get("X-Correlation-ID") or request.state.correlation_id)
    except IntegrationConnectionUnavailable as exc:
        raise integration_error(exc) from None
    return IntegrationService.metadata(connection)


@router.post("/{connection_id}/disable")
def disable_integration(connection_id: str, request: Request, db: Session = Depends(get_db), tenant_id: str = Depends(get_tenant_id)) -> dict:
    try:
        connection = IntegrationService(db).disable(tenant_id=tenant_id, connection_id=connection_id, correlation_id=request.headers.get("X-Correlation-ID") or request.state.correlation_id)
    except IntegrationConnectionUnavailable as exc:
        raise integration_error(exc) from None
    return IntegrationService.metadata(connection)
