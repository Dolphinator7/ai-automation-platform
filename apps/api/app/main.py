from __future__ import annotations

from typing import Any
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routes.executions import router as executions_router
from app.api.routes.webhooks import router as webhooks_router
from app.api.routes.workflows import router as workflows_router
from app.config import settings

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
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(workflows_router, prefix="/api/v1")
app.include_router(executions_router, prefix="/api/v1")
app.include_router(webhooks_router, prefix="/api/v1")


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail if isinstance(exc.detail, dict) else {"code": "HTTP_ERROR", "message": str(exc.detail)}
    body = {
        "error": {
            "code": detail.get("code", "HTTP_ERROR"),
            "message": detail.get("message", "Request failed."),
            "request_id": request.headers.get("X-Request-ID", str(uuid4())),
            "details": detail.get("details", {}),
        }
    }
    return JSONResponse(status_code=exc.status_code, content=body)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": settings.app_name}


@app.get("/ready")
def readiness() -> dict[str, str]:
    return {"status": "ready", "service": settings.app_name}


@app.get("/api/v1")
def api_root() -> dict[str, str]:
    return {"message": "AtlasOps API v1 is online."}


@app.get("/api/v1/health")
def api_health() -> dict[str, str]:
    return {"status": "ok", "service": settings.app_name}
