from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import or_
from sqlalchemy.orm import Session
from pydantic import ValidationError

from app.actions.ai import AIClassifyAction, AIClassifyInput, AIExtractAction, AIExtractInput
from app.actions.base import ActionContext
from app.ai.factory import create_default_ai_service
from app.ai.providers.evaluation_demo import EvaluationDemoProvider
from app.ai.registry import AIProviderRegistry
from app.ai.service import AIService
from app.config import settings
from app.evaluation_schemas import EvaluationCaseDefinition
from app.models import (
    AuditEvent,
    EvaluationCase,
    EvaluationCaseResult,
    EvaluationDataset,
    EvaluationDatasetVersion,
    EvaluationQualityGate,
    EvaluationRun,
)

MAX_SERIALIZED_CASE_BYTES = 20_000
MAX_DEMO_CASES = 20
SECRET_KEY = re.compile(r"(?i)(authorization|cookie|api[-_ ]?key|access[-_ ]?token|refresh[-_ ]?token|client[-_ ]?secret|password|credential|private[-_ ]?key)")
SECRET_VALUE = re.compile(r"(?i)(bearer\s+[A-Za-z0-9._~+/=-]{8,}|\bsk-[A-Za-z0-9_-]{16,}\b|\bAKIA[0-9A-Z]{16}\b|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|(?:api[_ -]?key|client[_ -]?secret|password)\s*[:=]\s*\S+)")


def create_evaluation_ai_service() -> AIService:
    if settings.ai_provider.strip().upper() == "DEMO":
        if settings.app_env.strip().lower() not in {"development", "dev", "test"}:
            raise ValueError("AI_DEMO_PROVIDER_NOT_ALLOWED")
        return AIService(AIProviderRegistry([EvaluationDemoProvider()]), provider_name="DEMO", model="synthetic-v1", timeout_seconds=5, max_retries=0)
    configured = create_default_ai_service()
    # Evaluations have a hard worst-case request budget so one run cannot hold
    # the shared worker lease indefinitely.
    return AIService(configured.registry, provider_name=configured.provider_name, model=configured.model,
                     timeout_seconds=min(configured.timeout_seconds, 30.0),
                     max_retries=min(configured.max_retries, 1))


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def validate_safe_json(value: Any, *, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{field.upper()}_INVALID")
    try:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field.upper()}_INVALID") from exc
    if len(encoded.encode("utf-8")) > MAX_SERIALIZED_CASE_BYTES:
        raise ValueError("EVALUATION_CASE_TOO_LARGE")
    if _contains_secret(value) or SECRET_VALUE.search(encoded):
        raise ValueError("EVALUATION_SECRET_REJECTED")
    return value


def _contains_secret(value: Any) -> bool:
    if isinstance(value, dict):
        return any(SECRET_KEY.search(str(key)) or _contains_secret(item) for key, item in value.items())
    if isinstance(value, list):
        return any(_contains_secret(item) for item in value)
    return False


def classification_metrics(expected: list[str], predicted: list[str | None]) -> dict[str, float | int]:
    if not expected or len(expected) != len(predicted):
        raise ValueError("EVALUATION_LABELS_INVALID")
    labels = sorted(set(expected))
    correct = sum(left == right for left, right in zip(expected, predicted))
    precisions: list[float] = []
    recalls: list[float] = []
    f1s: list[float] = []
    for label in labels:
        tp = sum(left == label and right == label for left, right in zip(expected, predicted))
        fp = sum(left != label and right == label for left, right in zip(expected, predicted))
        fn = sum(left == label and right != label for left, right in zip(expected, predicted))
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        precisions.append(precision)
        recalls.append(recall)
        f1s.append(f1)
    count = len(expected)
    return {
        "accuracy": correct / count,
        "correct_cases": correct,
        "incorrect_cases": count - correct,
        "precision": sum(precisions) / len(precisions),
        "recall": sum(recalls) / len(recalls),
        "f1": sum(f1s) / len(f1s),
    }


def extraction_case_score(expected: dict[str, Any], actual: dict[str, Any]) -> dict[str, Any]:
    fields = list(expected)
    matches = sum(field in actual and actual[field] == expected[field] for field in fields)
    total = len(fields)
    return {"exact_field_matches": matches, "total_expected_fields": total, "field_accuracy": matches / total if total else 0.0}


class EvaluationService:
    def __init__(self, db: Session, *, ai_service: AIService | None = None, stale_seconds: int = 3600, max_attempts: int = 3):
        self.db = db
        self.ai_service = ai_service
        self.stale_seconds = max(60, stale_seconds)
        self.max_attempts = max(1, max_attempts)

    def _ai(self) -> AIService:
        return self.ai_service or create_evaluation_ai_service()

    def create_dataset(self, *, tenant_id: str, name: str, description: str | None, task_type: str, cases: list[EvaluationCaseDefinition]) -> EvaluationDataset:
        name = name.strip()
        if not name:
            raise ValueError("EVALUATION_DATASET_NAME_INVALID")
        validate_safe_json({"name": name, "description": description}, field="dataset_metadata")
        if task_type not in {"CLASSIFICATION", "EXTRACTION"}:
            raise ValueError("EVALUATION_TASK_TYPE_INVALID")
        self._validate_cases(task_type, cases)
        now = datetime.now(timezone.utc)
        dataset = EvaluationDataset(id=str(uuid4()), tenant_id=tenant_id, name=name.strip(), description=description, task_type=task_type, version=1, status="ACTIVE", created_at=now, updated_at=now)
        self.db.add(dataset)
        self.db.flush()
        version = EvaluationDatasetVersion(id=str(uuid4()), tenant_id=tenant_id, dataset_id=dataset.id, version=1, task_type=task_type, created_at=now)
        self.db.add(version)
        self.db.flush()
        self._add_cases(tenant_id, version.id, cases)
        self._audit(tenant_id, "evaluation_dataset_created", "evaluation_dataset", dataset.id, {"dataset_version_id": version.id, "task_type": task_type, "case_count": len(cases)})
        self.db.commit()
        self.db.refresh(dataset)
        return dataset

    def create_version(self, *, tenant_id: str, dataset_id: str, cases: list[EvaluationCaseDefinition]) -> EvaluationDatasetVersion:
        dataset = self._get_dataset(tenant_id, dataset_id, lock=True)
        if dataset.status != "ACTIVE":
            raise ValueError("EVALUATION_DATASET_INACTIVE")
        self._validate_cases(dataset.task_type, cases)
        version_number = dataset.version + 1
        now = datetime.now(timezone.utc)
        version = EvaluationDatasetVersion(id=str(uuid4()), tenant_id=tenant_id, dataset_id=dataset.id, version=version_number, task_type=dataset.task_type, created_at=now)
        self.db.add(version)
        self.db.flush()
        self._add_cases(tenant_id, version.id, cases)
        dataset.version = version_number
        dataset.updated_at = now
        self._audit(tenant_id, "evaluation_dataset_version_created", "evaluation_dataset", dataset.id, {"dataset_version_id": version.id, "version": version_number, "task_type": dataset.task_type, "case_count": len(cases)})
        self.db.commit()
        self.db.refresh(version)
        return version

    def _validate_cases(self, task_type: str, cases: list[EvaluationCaseDefinition]) -> None:
        if not 1 <= len(cases) <= MAX_DEMO_CASES:
            raise ValueError("EVALUATION_CASE_COUNT_INVALID")
        keys: set[str] = set()
        for case in cases:
            if case.case_key in keys:
                raise ValueError("EVALUATION_CASE_KEY_DUPLICATE")
            keys.add(case.case_key)
            validate_safe_json(case.input, field="input")
            validate_safe_json(case.expected_output, field="expected_output")
            validate_safe_json(case.metadata, field="metadata")
            if task_type == "CLASSIFICATION":
                parsed = AIClassifyInput.model_validate(case.input)
                if not isinstance(case.expected_output.get("label"), str) or case.expected_output["label"] not in parsed.labels:
                    raise ValueError("EVALUATION_EXPECTED_OUTPUT_INVALID")
            else:
                parsed = AIExtractInput.model_validate(case.input)
                expected = case.expected_output.get("data", case.expected_output)
                if not isinstance(expected, dict) or not expected:
                    raise ValueError("EVALUATION_EXPECTED_OUTPUT_INVALID")
                parsed.extraction_schema.output_schema().model_validate(expected)

    def _add_cases(self, tenant_id: str, version_id: str, cases: list[EvaluationCaseDefinition]) -> None:
        for case in cases:
            self.db.add(EvaluationCase(id=str(uuid4()), tenant_id=tenant_id, dataset_version_id=version_id,
                                       case_key=case.case_key, input=case.input, expected_output=case.expected_output,
                                       case_metadata=case.metadata))

    def _get_dataset(self, tenant_id: str, dataset_id: str, *, lock: bool = False) -> EvaluationDataset:
        query = self.db.query(EvaluationDataset).filter_by(id=dataset_id).with_for_update() if lock else self.db.query(EvaluationDataset).filter_by(id=dataset_id)
        dataset = query.one_or_none()
        if dataset is None:
            raise LookupError("EVALUATION_DATASET_NOT_FOUND")
        if dataset.tenant_id != tenant_id:
            raise PermissionError("TENANT_SCOPE_VIOLATION")
        return dataset

    def get_dataset(self, *, tenant_id: str, dataset_id: str) -> tuple[EvaluationDataset, list[EvaluationDatasetVersion]]:
        dataset = self._get_dataset(tenant_id, dataset_id)
        versions = self.db.query(EvaluationDatasetVersion).filter_by(dataset_id=dataset.id, tenant_id=tenant_id).order_by(EvaluationDatasetVersion.version.desc()).all()
        return dataset, versions

    def create_run(self, *, tenant_id: str, dataset_version_id: str, correlation_id: str | None = None) -> EvaluationRun:
        version = self.db.query(EvaluationDatasetVersion).filter_by(id=dataset_version_id).one_or_none()
        if version is None:
            raise LookupError("EVALUATION_DATASET_VERSION_NOT_FOUND")
        if version.tenant_id != tenant_id:
            raise PermissionError("TENANT_SCOPE_VIOLATION")
        cases = self.db.query(EvaluationCase).filter_by(dataset_version_id=version.id, tenant_id=tenant_id).count()
        if not cases:
            raise ValueError("EVALUATION_DATASET_EMPTY")
        ai = self._ai()
        version.used_at = version.used_at or datetime.now(timezone.utc)
        run = EvaluationRun(id=str(uuid4()), tenant_id=tenant_id, dataset_version_id=version.id,
                            provider=ai.provider_name[:64], model=ai.model[:120], status="QUEUED",
                            correlation_id=correlation_id or str(uuid4()),
                            total_cases=cases, metrics={}, invocation_metadata={}, attempts=0,
                            created_at=datetime.now(timezone.utc))
        self.db.add(run)
        self._audit(tenant_id, "evaluation_run_queued", "evaluation_run", run.id,
                    {"dataset_version_id": version.id, "provider": run.provider, "model": run.model, "case_count": cases, "correlation_id": run.correlation_id})
        self.db.commit()
        self.db.refresh(run)
        return run

    def cancel(self, *, tenant_id: str, run_id: str) -> EvaluationRun:
        run = self.get_run(tenant_id=tenant_id, run_id=run_id, lock=True)
        if run.status == "QUEUED":
            run.status = "CANCELLED"
            run.completed_at = datetime.now(timezone.utc)
        elif run.status == "RUNNING":
            run.cancel_requested_at = datetime.now(timezone.utc)
        else:
            raise ValueError("EVALUATION_RUN_NOT_CANCELLABLE")
        self._audit(tenant_id, "evaluation_run_cancel_requested", "evaluation_run", run.id, {"status": run.status})
        self.db.commit()
        self.db.refresh(run)
        return run

    def get_run(self, *, tenant_id: str, run_id: str, lock: bool = False) -> EvaluationRun:
        query = self.db.query(EvaluationRun).filter_by(id=run_id).with_for_update() if lock else self.db.query(EvaluationRun).filter_by(id=run_id)
        run = query.one_or_none()
        if run is None:
            raise LookupError("EVALUATION_RUN_NOT_FOUND")
        if run.tenant_id != tenant_id:
            raise PermissionError("TENANT_SCOPE_VIOLATION")
        return run

    def run_next(self, *, worker_id: str) -> bool:
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(seconds=self.stale_seconds)
        stale = self.db.query(EvaluationRun).filter(EvaluationRun.status == "RUNNING", EvaluationRun.locked_at < cutoff).with_for_update(skip_locked=True).all()
        for item in stale:
            item.locked_at = None
            item.locked_by = None
            if item.attempts >= self.max_attempts:
                item.status = "FAILED"
                item.error_code = "EVALUATION_WORKER_RETRIES_EXHAUSTED"
                item.completed_at = now
                self._audit(item.tenant_id, "evaluation_run_failed", "evaluation_run", item.id, {"reason_code": item.error_code})
            else:
                item.status = "QUEUED"
                self._audit(item.tenant_id, "evaluation_run_requeued", "evaluation_run", item.id, {"status": "QUEUED"})
        self.db.commit()
        candidate = self.db.query(EvaluationRun).filter_by(status="QUEUED").order_by(EvaluationRun.created_at.asc()).with_for_update(skip_locked=True).first()
        if candidate is None:
            self.db.rollback()
            return bool(stale)
        claimed = self.db.query(EvaluationRun).filter_by(id=candidate.id, status="QUEUED").update({
            EvaluationRun.status: "RUNNING", EvaluationRun.started_at: candidate.started_at or now,
            EvaluationRun.locked_at: now, EvaluationRun.locked_by: worker_id,
            EvaluationRun.attempts: EvaluationRun.attempts + 1,
        }, synchronize_session=False)
        if claimed != 1:
            self.db.rollback()
            return False
        self.db.commit()
        run = self.db.query(EvaluationRun).filter_by(id=candidate.id).populate_existing().one()
        self._audit(run.tenant_id, "evaluation_run_started", "evaluation_run", run.id,
                    {"dataset_version_id": run.dataset_version_id, "provider": run.provider,
                     "model": run.model, "case_count": run.total_cases, "status": "RUNNING"})
        self.db.commit()
        try:
            self.process_claimed(run_id=run.id, worker_id=worker_id)
        except Exception:
            self.db.rollback()
            failed_run = self.db.query(EvaluationRun).filter_by(id=run.id, status="RUNNING", locked_by=worker_id).with_for_update().one_or_none()
            if failed_run is not None:
                self._fail_run(failed_run, "EVALUATION_WORKER_FAILED")
        return True

    def process_claimed(self, *, run_id: str, worker_id: str) -> None:
        run = self.db.query(EvaluationRun).filter_by(id=run_id, status="RUNNING", locked_by=worker_id).with_for_update().one_or_none()
        if run is None:
            return
        version = self.db.query(EvaluationDatasetVersion).filter_by(id=run.dataset_version_id, tenant_id=run.tenant_id).one_or_none()
        if version is None:
            self._fail_run(run, "EVALUATION_DATASET_VERSION_MISSING")
            return
        cases = self.db.query(EvaluationCase).filter_by(dataset_version_id=version.id, tenant_id=run.tenant_id).order_by(EvaluationCase.case_key.asc()).all()
        run.total_cases = len(cases)
        try:
            ai = self._ai()
        except Exception:
            self._fail_run(run, "AI_PROVIDER_CONFIGURATION_INVALID")
            return
        if ai.provider_name != run.provider or ai.model != run.model:
            self._fail_run(run, "EVALUATION_AI_CONFIGURATION_CHANGED")
            return
        classifier = AIClassifyAction(ai)
        extractor = AIExtractAction(ai)
        prior_results = self.db.query(EvaluationCaseResult).filter_by(evaluation_run_id=run.id, tenant_id=run.tenant_id).all()
        existing = {row.case_id for row in prior_results}
        invocation = {"provider": run.provider, "model": run.model, "provider_version": None, "case_count": len(cases),
                      "attempts": sum(int((row.metrics or {}).get("attempts", 0)) for row in prior_results),
                      "latency_ms": sum(row.latency_ms or 0 for row in prior_results),
                      "schema_validation_failures": sum(row.status == "SCHEMA_FAILED" for row in prior_results),
                      "provider_failures": sum(row.status == "PROVIDER_FAILED" for row in prior_results)}
        expected_labels: list[str] = [str(row.expected_output.get("label", "")) for row in prior_results if version.task_type == "CLASSIFICATION"]
        predicted_labels: list[str | None] = [(row.validated_output or {}).get("label") for row in prior_results if version.task_type == "CLASSIFICATION"]
        matched_fields = 0
        expected_fields = 0
        started = run.started_at or datetime.now(timezone.utc)
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        for case in cases:
            self.db.refresh(run)
            if run.cancel_requested_at is not None:
                run.status = "CANCELLED"
                run.completed_at = datetime.now(timezone.utc)
                run.locked_at = None
                run.locked_by = None
                self._aggregate_run(run, version.task_type, invocation, expected_labels, predicted_labels, matched_fields, expected_fields)
                invocation["duration_ms"] = max(0, int((datetime.now(timezone.utc) - started).total_seconds() * 1000))
                run.invocation_metadata = dict(invocation)
                self._audit(run.tenant_id, "evaluation_run_cancelled", "evaluation_run", run.id, {"case_count": len(existing)})
                self.db.commit()
                return
            if case.id in existing:
                continue
            try:
                if version.task_type == "CLASSIFICATION":
                    action_input = AIClassifyInput.model_validate(case.input)
                    result = classifier.execute(self._action_context(run, case), action_input)
                    expected = {"label": case.expected_output["label"]}
                    expected_labels.append(expected["label"])
                    output = {"label": result.output["label"]} if result.success and result.output else None
                    case_metrics = {"correct": output is not None and output["label"] == expected["label"]}
                    score = 1.0 if case_metrics["correct"] else 0.0
                    predicted_labels.append(output["label"] if output is not None else None)
                else:
                    action_input = AIExtractInput.model_validate(case.input)
                    result = extractor.execute(self._action_context(run, case), action_input)
                    expected = case.expected_output.get("data", case.expected_output)
                    output = result.output.get("data") if result.success and result.output else None
                    case_metrics = extraction_case_score(expected, output or {}) if output is not None else {"exact_field_matches": 0, "total_expected_fields": len(expected), "field_accuracy": 0.0}
                    score = float(case_metrics["field_accuracy"])
                    matched_fields += int(case_metrics["exact_field_matches"])
                    expected_fields += int(case_metrics["total_expected_fields"])
                error_code = None if result.success else (result.error.code if result.error else "AI_ACTION_FAILED")
                status = "PASSED" if result.success and score == 1.0 else "FAILED"
                if error_code == "AI_OUTPUT_INVALID":
                    status = "SCHEMA_FAILED"
                    invocation["schema_validation_failures"] += 1
                elif error_code:
                    status = "PROVIDER_FAILED"
                    invocation["provider_failures"] += 1
                metadata = result.metadata or {}
                latency = result.duration_ms
                invocation["attempts"] += int(metadata.get("attempts", 0) or 0)
                invocation["latency_ms"] += int(latency or metadata.get("latency_ms", 0) or 0)
                if metadata.get("provider"):
                    invocation["provider"] = str(metadata["provider"])[:64]
                if metadata.get("model"):
                    invocation["model"] = str(metadata["model"])[:120]
                if metadata.get("provider_version"):
                    invocation["provider_version"] = str(metadata["provider_version"])[:64]
                case_metrics["attempts"] = int(metadata.get("attempts", 0) or 0)
                self.db.add(EvaluationCaseResult(id=str(uuid4()), tenant_id=run.tenant_id, evaluation_run_id=run.id,
                    case_id=case.id, status=status, expected_output=expected, validated_output=output,
                    score=score, metrics=case_metrics, latency_ms=latency, error_code=error_code))
                self.db.flush()
                self._update_progress(run, version.task_type, invocation, expected_labels, predicted_labels,
                                      matched_fields, expected_fields, started)
                self.db.commit()
                existing.add(case.id)
            except Exception as exc:
                self.db.rollback()
                # Inputs were validated at dataset creation; exception content is never stored.
                is_schema_failure = isinstance(exc, ValidationError)
                self.db.add(EvaluationCaseResult(id=str(uuid4()), tenant_id=run.tenant_id, evaluation_run_id=run.id,
                    case_id=case.id, status="SCHEMA_FAILED" if is_schema_failure else "PROVIDER_FAILED", expected_output=case.expected_output,
                    validated_output=None, score=0.0, metrics={"evaluation_error": True}, latency_ms=None,
                    error_code="EVALUATION_CASE_SCHEMA_INVALID" if is_schema_failure else self._safe_exception_code(exc)))
                if is_schema_failure:
                    invocation["schema_validation_failures"] += 1
                else:
                    invocation["provider_failures"] += 1
                self.db.flush()
                self._update_progress(run, version.task_type, invocation, expected_labels, predicted_labels,
                                      matched_fields, expected_fields, started)
                self.db.commit()
        run = self.db.query(EvaluationRun).filter_by(id=run_id, status="RUNNING", locked_by=worker_id).with_for_update().one_or_none()
        if run is None:
            return
        cancelled = run.cancel_requested_at is not None
        run.status = "CANCELLED" if cancelled else "SUCCEEDED"
        run.completed_at = datetime.now(timezone.utc)
        run.locked_at = None
        run.locked_by = None
        self._aggregate_run(run, version.task_type, invocation, expected_labels, predicted_labels, matched_fields, expected_fields)
        invocation["duration_ms"] = max(0, int((run.completed_at - started).total_seconds() * 1000))
        run.invocation_metadata = invocation
        event_type = "evaluation_run_cancelled" if cancelled else "evaluation_run_completed"
        self._audit(run.tenant_id, event_type, "evaluation_run", run.id,
                    {"dataset_version_id": version.id, "provider": run.provider, "model": run.model,
                     "case_count": run.total_cases, "score": run.score, "duration_ms": invocation["duration_ms"]})
        self.db.commit()

    @staticmethod
    def _action_context(run: EvaluationRun, case: EvaluationCase) -> ActionContext:
        return ActionContext(tenant_id=run.tenant_id, execution_id=run.id, workflow_id="ai-evaluation",
                             workflow_version_id=run.dataset_version_id, node_id=case.case_key,
                             correlation_id=run.correlation_id or run.id, trigger={}, step_outputs={}, workflow={"id": "ai-evaluation", "name": "AI evaluation", "version": 1})

    def _aggregate_run(self, run: EvaluationRun, task_type: str, invocation: dict[str, Any],
                       expected_labels: list[str], predicted_labels: list[str | None], matched_fields: int, expected_fields: int) -> None:
        results = self.db.query(EvaluationCaseResult).filter_by(evaluation_run_id=run.id, tenant_id=run.tenant_id).all()
        run.passed_cases = sum(item.status == "PASSED" for item in results)
        run.failed_cases = sum(item.status != "PASSED" for item in results)
        if task_type == "CLASSIFICATION":
            metrics: dict[str, Any] = classification_metrics(expected_labels, predicted_labels) if expected_labels else {
                "accuracy": 0.0, "correct_cases": 0, "incorrect_cases": 0, "precision": 0.0, "recall": 0.0, "f1": 0.0,
            }
            run.score = float(metrics["accuracy"])
        else:
            field_total = sum(int((item.metrics or {}).get("total_expected_fields", 0)) for item in results)
            field_matches = sum(int((item.metrics or {}).get("exact_field_matches", 0)) for item in results)
            metrics = {"exact_field_matches": field_matches, "total_expected_fields": field_total,
                       "field_accuracy": field_matches / field_total if field_total else 0.0}
            run.score = float(metrics["field_accuracy"])
        metrics["schema_validation_failures"] = int(invocation["schema_validation_failures"])
        metrics["provider_failures"] = int(invocation["provider_failures"])
        run.metrics = metrics

    def _update_progress(self, run: EvaluationRun, task_type: str, invocation: dict[str, Any],
                         expected_labels: list[str], predicted_labels: list[str | None],
                         matched_fields: int, expected_fields: int, started: datetime) -> None:
        self._aggregate_run(run, task_type, invocation, expected_labels, predicted_labels, matched_fields, expected_fields)
        results = self.db.query(EvaluationCaseResult).filter_by(evaluation_run_id=run.id, tenant_id=run.tenant_id).all()
        run.passed_cases = sum(item.status == "PASSED" for item in results)
        run.failed_cases = sum(item.status != "PASSED" for item in results)
        invocation["duration_ms"] = max(0, int((datetime.now(timezone.utc) - started).total_seconds() * 1000))
        run.invocation_metadata = dict(invocation)

    def _fail_run(self, run: EvaluationRun, code: str) -> None:
        run.status = "FAILED"
        run.error_code = code
        run.completed_at = datetime.now(timezone.utc)
        run.locked_at = None
        run.locked_by = None
        self._audit(run.tenant_id, "evaluation_run_failed", "evaluation_run", run.id, {"reason_code": code})
        self.db.commit()

    @staticmethod
    def _safe_exception_code(error: Exception) -> str:
        code = getattr(error, "code", None)
        return code[:64] if isinstance(code, str) and re.fullmatch(r"(?:AI|EVALUATION)_[A-Z0-9_]{1,55}", code) else "EVALUATION_CASE_FAILED"

    def create_quality_gate(self, *, tenant_id: str, run_id: str, minimum_score: float) -> EvaluationQualityGate:
        if not math.isfinite(minimum_score) or not 0 <= minimum_score <= 1:
            raise ValueError("QUALITY_GATE_THRESHOLD_INVALID")
        run = self.get_run(tenant_id=tenant_id, run_id=run_id)
        if run.status != "SUCCEEDED":
            raise ValueError("EVALUATION_RUN_NOT_COMPLETE")
        actual = run.score
        passed = actual is not None and actual >= minimum_score
        gate = EvaluationQualityGate(id=str(uuid4()), tenant_id=tenant_id, evaluation_run_id=run.id,
                                     minimum_score=minimum_score, actual_score=actual,
                                     status="PASSED" if passed else "FAILED",
                                     reason_code="MINIMUM_SCORE_MET" if passed else ("SCORE_UNAVAILABLE" if actual is None else "MINIMUM_SCORE_NOT_MET"),
                                     created_at=datetime.now(timezone.utc))
        self.db.add(gate)
        self._audit(tenant_id, "evaluation_quality_gate_evaluated", "evaluation_quality_gate", gate.id,
                    {"evaluation_run_id": run.id, "status": gate.status, "minimum_score": minimum_score, "actual_score": actual})
        self.db.commit()
        self.db.refresh(gate)
        return gate

    def _audit(self, tenant_id: str, event_type: str, entity_type: str, entity_id: str, metadata: dict[str, Any]) -> None:
        # Audit payloads are an explicit bounded allowlist; case text and provider response content never enter here.
        allowed = {"dataset_version_id", "task_type", "case_count", "version", "provider", "model", "score", "duration_ms", "status", "reason_code", "evaluation_run_id", "minimum_score", "actual_score"}
        safe = {key: value for key, value in metadata.items() if key in allowed and (value is None or isinstance(value, (str, int, float, bool)))}
        self.db.add(AuditEvent(id=str(uuid4()), tenant_id=tenant_id, actor_id=None, event_type=event_type,
                               entity_type=entity_type, entity_id=entity_id, event_metadata=safe))
