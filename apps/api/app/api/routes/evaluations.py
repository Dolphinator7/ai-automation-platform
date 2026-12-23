from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import get_tenant_id
from app.database import get_db
from app.evaluation_schemas import EvaluationDatasetCreate, EvaluationDatasetVersionCreate, EvaluationQualityGateCreate, EvaluationRunCreate
from app.models import EvaluationCase, EvaluationCaseResult, EvaluationDataset, EvaluationDatasetVersion, EvaluationQualityGate, EvaluationRun
from app.rate_limiter import rate_limit_dependency
from app.services.evaluation_service import EvaluationService

router = APIRouter(prefix="/evaluations", tags=["evaluations"])


def _error(exc: Exception) -> None:
    code = str(exc)
    if isinstance(exc, (LookupError, PermissionError)):
        status, code = 404, "EVALUATION_RESOURCE_NOT_FOUND"
    elif code in {"EVALUATION_RUN_NOT_COMPLETE", "EVALUATION_RUN_NOT_CANCELLABLE", "EVALUATION_DATASET_INACTIVE"}:
        status = 409
    elif isinstance(exc, IntegrityError):
        status, code = 409, "EVALUATION_CONFLICT"
    else:
        status = 422
        if not code.startswith(("EVALUATION_", "QUALITY_GATE_")):
            code = "EVALUATION_REQUEST_INVALID"
    raise HTTPException(status_code=status, detail={"code": code, "message": "Evaluation request could not be completed."}) from exc


def _case_payload(case: EvaluationCase) -> dict[str, Any]:
    return {"id": case.id, "case_key": case.case_key, "input": case.input,
            "expected_output": case.expected_output, "metadata": case.case_metadata,
            "created_at": case.created_at.isoformat()}


def _version_payload(db: Session, version: EvaluationDatasetVersion, *, include_cases: bool = False) -> dict[str, Any]:
    count = db.query(EvaluationCase).filter_by(dataset_version_id=version.id, tenant_id=version.tenant_id).count()
    payload: dict[str, Any] = {"id": version.id, "dataset_id": version.dataset_id, "version": version.version,
                               "task_type": version.task_type, "case_count": count,
                               "created_at": version.created_at.isoformat(), "used_at": version.used_at.isoformat() if version.used_at else None}
    if include_cases:
        cases = db.query(EvaluationCase).filter_by(dataset_version_id=version.id, tenant_id=version.tenant_id).order_by(EvaluationCase.case_key.asc()).all()
        payload["cases"] = [_case_payload(case) for case in cases]
    return payload


def _dataset_payload(db: Session, dataset: EvaluationDataset, *, include_cases: bool = False) -> dict[str, Any]:
    versions = db.query(EvaluationDatasetVersion).filter_by(dataset_id=dataset.id, tenant_id=dataset.tenant_id).order_by(EvaluationDatasetVersion.version.desc()).all()
    return {"id": dataset.id, "tenant_id": dataset.tenant_id, "name": dataset.name,
            "description": dataset.description, "task_type": dataset.task_type, "version": dataset.version,
            "status": dataset.status, "created_at": dataset.created_at.isoformat(),
            "updated_at": dataset.updated_at.isoformat(),
            "versions": [_version_payload(db, version, include_cases=include_cases and version.version == dataset.version) for version in versions]}


def _run_payload(db: Session, run: EvaluationRun) -> dict[str, Any]:
    version = db.query(EvaluationDatasetVersion).filter_by(id=run.dataset_version_id, tenant_id=run.tenant_id).one_or_none()
    dataset = db.query(EvaluationDataset).filter_by(id=version.dataset_id, tenant_id=run.tenant_id).one_or_none() if version else None
    gates = db.query(EvaluationQualityGate).filter_by(evaluation_run_id=run.id, tenant_id=run.tenant_id).order_by(EvaluationQualityGate.created_at.desc()).all()
    return {"id": run.id, "tenant_id": run.tenant_id, "dataset_id": dataset.id if dataset else None,
            "dataset_name": dataset.name if dataset else None, "dataset_version_id": run.dataset_version_id,
            "dataset_version": version.version if version else None, "task_type": version.task_type if version else None,
            "provider": run.provider, "model": run.model, "status": run.status,
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "completed_at": run.completed_at.isoformat() if run.completed_at else None,
            "total_cases": run.total_cases, "passed_cases": run.passed_cases, "failed_cases": run.failed_cases,
            "score": run.score, "metrics": run.metrics, "invocation_metadata": run.invocation_metadata,
            "error_code": run.error_code,
            "duration_ms": max(0, int((run.completed_at - run.started_at).total_seconds() * 1000)) if run.completed_at and run.started_at else None,
            "quality_gates": [_gate_payload(gate) for gate in gates]}


def _result_payload(result: EvaluationCaseResult, case: EvaluationCase) -> dict[str, Any]:
    return {"id": result.id, "case_id": result.case_id, "case_key": case.case_key,
            "status": result.status, "input": case.input, "expected_output": result.expected_output,
            "validated_output": result.validated_output, "score": result.score, "metrics": result.metrics,
            "latency_ms": result.latency_ms, "error_code": result.error_code}


def _gate_payload(gate: EvaluationQualityGate) -> dict[str, Any]:
    return {"id": gate.id, "evaluation_run_id": gate.evaluation_run_id,
            "minimum_score": gate.minimum_score, "actual_score": gate.actual_score,
            "status": gate.status, "reason_code": gate.reason_code, "created_at": gate.created_at.isoformat()}


def _service_error(exc: Exception) -> None:
    try:
        _error(exc)
    except HTTPException:
        raise


@router.get("/datasets")
def list_datasets(db: Session = Depends(get_db), tenant_id: str = Depends(get_tenant_id), limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    datasets = db.query(EvaluationDataset).filter_by(tenant_id=tenant_id).order_by(EvaluationDataset.updated_at.desc()).limit(limit).all()
    return {"items": [_dataset_payload(db, dataset) for dataset in datasets]}


@router.post("/datasets", status_code=201)
def create_dataset(
    body: EvaluationDatasetCreate,
    _rate_limit: None = Depends(rate_limit_dependency("evaluation", authenticated=True)),
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict[str, Any]:
    try:
        dataset = EvaluationService(db).create_dataset(tenant_id=tenant_id, name=body.name,
            description=body.description, task_type=body.task_type, cases=body.cases)
        return _dataset_payload(db, dataset, include_cases=True)
    except (ValueError, LookupError, PermissionError, IntegrityError) as exc:
        db.rollback(); _service_error(exc)


@router.get("/datasets/{dataset_id}")
def get_dataset(dataset_id: str, db: Session = Depends(get_db), tenant_id: str = Depends(get_tenant_id)) -> dict[str, Any]:
    try:
        dataset, _ = EvaluationService(db).get_dataset(tenant_id=tenant_id, dataset_id=dataset_id)
        return _dataset_payload(db, dataset, include_cases=True)
    except (ValueError, LookupError, PermissionError) as exc:
        _service_error(exc)


@router.post("/datasets/{dataset_id}/versions", status_code=201)
def create_dataset_version(
    dataset_id: str,
    body: EvaluationDatasetVersionCreate,
    _rate_limit: None = Depends(rate_limit_dependency("evaluation", authenticated=True)),
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict[str, Any]:
    try:
        version = EvaluationService(db).create_version(tenant_id=tenant_id, dataset_id=dataset_id, cases=body.cases)
        return _version_payload(db, version, include_cases=True)
    except (ValueError, LookupError, PermissionError, IntegrityError) as exc:
        db.rollback(); _service_error(exc)


@router.post("/runs", status_code=202)
def create_run(
    body: EvaluationRunCreate,
    request: Request,
    _rate_limit: None = Depends(rate_limit_dependency("evaluation", authenticated=True)),
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict[str, Any]:
    try:
        run = EvaluationService(db).create_run(tenant_id=tenant_id, dataset_version_id=body.dataset_version_id, correlation_id=request.state.correlation_id)
        return _run_payload(db, run)
    except (ValueError, LookupError, PermissionError) as exc:
        db.rollback(); _service_error(exc)


@router.get("/runs")
def list_runs(db: Session = Depends(get_db), tenant_id: str = Depends(get_tenant_id), limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    runs = db.query(EvaluationRun).filter_by(tenant_id=tenant_id).order_by(EvaluationRun.created_at.desc()).limit(limit).all()
    return {"items": [_run_payload(db, run) for run in runs]}


@router.get("/runs/{run_id}")
def get_run(run_id: str, db: Session = Depends(get_db), tenant_id: str = Depends(get_tenant_id)) -> dict[str, Any]:
    try:
        run = EvaluationService(db).get_run(tenant_id=tenant_id, run_id=run_id)
        return _run_payload(db, run)
    except (LookupError, PermissionError) as exc:
        _service_error(exc)


@router.get("/runs/{run_id}/results")
def get_results(run_id: str, db: Session = Depends(get_db), tenant_id: str = Depends(get_tenant_id)) -> dict[str, Any]:
    try:
        run = EvaluationService(db).get_run(tenant_id=tenant_id, run_id=run_id)
    except (LookupError, PermissionError) as exc:
        _service_error(exc)
    rows = db.query(EvaluationCaseResult, EvaluationCase).join(EvaluationCase, EvaluationCase.id == EvaluationCaseResult.case_id).filter(
        EvaluationCaseResult.evaluation_run_id == run.id, EvaluationCaseResult.tenant_id == tenant_id,
        EvaluationCase.tenant_id == tenant_id).order_by(EvaluationCase.case_key.asc()).all()
    return {"items": [_result_payload(result, case) for result, case in rows]}


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: str, db: Session = Depends(get_db), tenant_id: str = Depends(get_tenant_id)) -> dict[str, Any]:
    try:
        return _run_payload(db, EvaluationService(db).cancel(tenant_id=tenant_id, run_id=run_id))
    except (ValueError, LookupError, PermissionError) as exc:
        db.rollback(); _service_error(exc)


@router.post("/quality-gates", status_code=201)
def create_quality_gate(body: EvaluationQualityGateCreate, db: Session = Depends(get_db), tenant_id: str = Depends(get_tenant_id)) -> dict[str, Any]:
    try:
        gate = EvaluationService(db).create_quality_gate(tenant_id=tenant_id,
            run_id=body.evaluation_run_id, minimum_score=body.minimum_score)
        return _gate_payload(gate)
    except (ValueError, LookupError, PermissionError) as exc:
        db.rollback(); _service_error(exc)
