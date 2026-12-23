from __future__ import annotations

from typing import Any
import re
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from app.api.routes.observability import router as observability_router
from app.api.routes.auth import router as auth_router
from app.api.routes.organisations import router as organisations_router

from app.api.routes.credentials import router as credentials_router
from app.api.routes.approvals import router as approvals_router
from app.api.routes.evaluations import router as evaluations_router
from app.api.routes.executions import router as executions_router
from app.api.routes.integrations import router as integrations_router
from app.api.routes.webhooks import router as webhooks_router
from app.api.routes.workflows import router as workflows_router
from app.config import settings
from app.database import SessionLocal
from app.identity import legacy_identity_headers_allowed
from app.observability.logging import correlation_context, tenant_context, configure_logging, safe_identifier
from app.rate_limiter import rate_limit_health_status

configure_logging(settings.log_level, format=settings.log_format)

app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="AtlasOps API for workflow orchestration, AI automation, approvals, and observability.",
    openapi_url="/openapi.json",
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Accept",
        "Content-Type",
        "X-CSRF-Token",
        "X-Organisation-ID",
        "X-Correlation-ID",
        "X-Request-ID",
        "Idempotency-Key",
        *(
            ["X-Tenant-ID", "X-Actor-ID"]
            if legacy_identity_headers_allowed()
            else []
        ),
    ],
    expose_headers=[
        "X-Correlation-ID",
        "Retry-After",
        "RateLimit-Limit",
        "RateLimit-Remaining",
        "RateLimit-Reset",
    ],
)

app.include_router(auth_router, prefix="/api/v1")
app.include_router(organisations_router, prefix="/api/v1")
app.include_router(workflows_router, prefix="/api/v1")
app.include_router(executions_router, prefix="/api/v1")
app.include_router(webhooks_router, prefix="/api/v1")
app.include_router(credentials_router, prefix="/api/v1")
app.include_router(integrations_router, prefix="/api/v1")
app.include_router(approvals_router, prefix="/api/v1")
app.include_router(evaluations_router, prefix="/api/v1")
app.include_router(observability_router, prefix="/api/v1")


@app.middleware("http")
async def correlation_middleware(request: Request, call_next):
    import re
    incoming = request.headers.get("X-Correlation-ID", "")
    correlation_id = incoming if re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", incoming) and safe_identifier(incoming) == incoming else str(uuid4())
    correlation_token = correlation_context.set(correlation_id)
    tenant_token = tenant_context.set(request.headers.get("X-Tenant-ID") if legacy_identity_headers_allowed() else None)
    request.state.correlation_id = correlation_id
    try:
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = correlation_id
        return response
    finally:
        correlation_context.reset(correlation_token)
        tenant_context.reset(tenant_token)


@app.middleware("http")
async def csrf_middleware(request: Request, call_next):
    if request.method not in {"GET", "HEAD", "OPTIONS", "TRACE"} and request.cookies.get("atlas_session"):
        if request.url.path not in {"/api/v1/auth/login", "/api/v1/auth/register"}:
            cookie_token = request.cookies.get("atlas_csrf", "")
            header_token = request.headers.get("X-CSRF-Token", "")
            import hmac
            if not cookie_token or not header_token or not hmac.compare_digest(cookie_token, header_token):
                return JSONResponse(status_code=403, content={"error": {"code": "CSRF_VALIDATION_FAILED", "message": "Request verification failed."}})
    return await call_next(request)


@app.exception_handler(RequestValidationError)
async def request_validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors: list[dict[str, Any]] = []
    for error in exc.errors():
        safe_location = []
        for part in error.get("loc", ()):
            if isinstance(part, int):
                safe_location.append(part)
            elif isinstance(part, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", part):
                safe_location.append(part)
            else:
                safe_location.append("field")
        errors.append(
            {
                "loc": safe_location,
                "message": str(error.get("msg", "Request is invalid."))[:255],
                "type": str(error.get("type", "validation_error"))[:64],
            }
        )
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "REQUEST_VALIDATION_FAILED",
                "message": "Request validation failed.",
                "request_id": request.headers.get("X-Request-ID", getattr(request.state, "correlation_id", str(uuid4()))),
                "details": {"errors": errors},
            }
        },
    )


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail if isinstance(exc.detail, dict) else {"code": "HTTP_ERROR", "message": str(exc.detail)}
    body = {
        "error": {
            "code": detail.get("code", "HTTP_ERROR"),
            "message": detail.get("message", "Request failed."),
            "request_id": request.headers.get("X-Request-ID", getattr(request.state, "correlation_id", str(uuid4()))),
            "details": detail.get("details", {}),
        }
    }
    return JSONResponse(status_code=exc.status_code, content=body, headers=exc.headers)


@app.get("/health")
def health() -> dict:
    return {"status": "healthy", "components": {"api": "healthy"}, "service": settings.app_name}


@app.get("/ready")
def readiness() -> JSONResponse:
    from app.api.routes.observability import health as detailed_health
    with SessionLocal() as db:
        result = detailed_health(tenant_id="readiness", db=db)
    result["components"]["rate_limit_backend"] = rate_limit_health_status()
    critical = all(result["components"].get(key) == "healthy" for key in ("api", "database", "queue", "worker"))
    if settings.auth_mode in {"staging", "production"}:
        critical = critical and result["components"]["rate_limit_backend"] == "healthy"
    return JSONResponse(status_code=200 if critical else 503, content={**result, "status": "ready" if critical else "not_ready"})


@app.get("/api/v1")
def api_root() -> dict[str, str]:
    return {"message": "AtlasOps API v1 is online."}


@app.get("/api/v1/health")
def api_health() -> dict[str, str]:
    return {"status": "ok", "service": settings.app_name}
