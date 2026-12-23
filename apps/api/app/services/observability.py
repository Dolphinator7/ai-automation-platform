from __future__ import annotations

from datetime import datetime, timedelta, timezone
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (Approval, EvaluationQualityGate, EvaluationRun, ExecutionJob, WorkerHeartbeat,
                        WorkflowExecution, WorkflowStepExecution)


class OperationalMetrics:
    """Provider-neutral snapshot facade; counters are derived from durable domain records."""

    def __init__(self, db: Session):
        self.db = db

    def worker_snapshot(self) -> dict:
        now = datetime.now(timezone.utc)
        threshold = now - timedelta(seconds=settings.worker_stale_seconds)
        rows = self.db.query(WorkerHeartbeat).all()
        healthy = [row for row in rows if _aware(row.last_heartbeat_at) >= threshold and row.status == "HEALTHY"]
        return {"items": [{"worker_id": w.worker_id, "status": "HEALTHY" if w in healthy else "STALE", "started_at": w.started_at.isoformat() if w.started_at else None, "last_heartbeat_at": w.last_heartbeat_at.isoformat(), "current_job_count": w.current_job_count, "current_job_id": w.current_job_id, "last_successful_job_at": w.last_successful_job_at.isoformat() if w.last_successful_job_at else None, "last_failure_at": w.last_failure_at.isoformat() if w.last_failure_at else None} for w in rows], "healthy": len(healthy), "stale": len(rows) - len(healthy), "active_jobs": sum(w.current_job_count for w in rows)}

    def queue_snapshot(self, tenant_id: str | None = None) -> dict:
        now = datetime.now(timezone.utc)
        all_jobs = self.db.query(ExecutionJob)
        if tenant_id:
            all_jobs = all_jobs.filter(ExecutionJob.tenant_id == tenant_id)
        queued = all_jobs.filter(ExecutionJob.status == "QUEUED")
        depth = queued.count()
        ready_query = queued.filter(ExecutionJob.available_at <= now)
        ready_depth = ready_query.count()
        oldest_row = ready_query.order_by(ExecutionJob.created_at.asc()).first()
        oldest = _aware(oldest_row.created_at) if oldest_row else None
        completed = all_jobs.filter(ExecutionJob.status == "SUCCEEDED").count()
        failed = all_jobs.filter(ExecutionJob.status == "FAILED").count()
        claimed = all_jobs.with_entities(func.sum(ExecutionJob.attempts)).scalar() or 0
        retried = all_jobs.filter(ExecutionJob.attempts > 1).count()
        return {"depth": depth, "ready_depth": ready_depth, "oldest_age_seconds": max(0, int((now - oldest).total_seconds())) if oldest else 0, "jobs_claimed": claimed, "jobs_completed": completed, "jobs_failed": failed, "jobs_retried": retried, "claim_failures": None}

    def summary(self, tenant_id: str) -> dict:
        query = self.db.query(WorkflowExecution).filter_by(tenant_id=tenant_id)
        counts = {status: query.filter(WorkflowExecution.status == status).count() for status in ("SUCCEEDED", "COMPLETED", "FAILED", "CANCELLED")}
        total = query.count()
        succeeded = counts["SUCCEEDED"] + counts["COMPLETED"]
        failed = counts["FAILED"]
        steps = self.db.query(WorkflowStepExecution).join(WorkflowExecution, WorkflowStepExecution.execution_id == WorkflowExecution.id).filter(WorkflowExecution.tenant_id == tenant_id)
        execution_times = self.db.query(WorkflowExecution.started_at, WorkflowExecution.completed_at).filter(WorkflowExecution.tenant_id == tenant_id, WorkflowExecution.started_at.isnot(None), WorkflowExecution.completed_at.isnot(None)).order_by(WorkflowExecution.created_at.desc()).limit(500).all()
        now = datetime.now(timezone.utc)
        durations = [max(0, int((_aware(completed or now) - _aware(started)).total_seconds() * 1000)) for started, completed in execution_times]
        queue = self.queue_snapshot(tenant_id)
        workers = self.worker_snapshot()
        approvals = self.db.query(Approval).filter_by(tenant_id=tenant_id)
        ai_steps = steps.filter(WorkflowStepExecution.action_type.in_(["AI_CLASSIFY", "AI_EXTRACT"])).limit(500).all()
        ai_latencies = [(s.action_metadata or {}).get("latency_ms") for s in ai_steps]
        ai_latencies = [v for v in ai_latencies if isinstance(v, int)]
        ai_failed = sum(s.status == "FAILED" for s in ai_steps)
        ai_provider_failed = sum(bool(s.error_code and s.error_code.startswith("AI_PROVIDER")) for s in ai_steps)
        integrations = [s for s in steps.filter(WorkflowStepExecution.action_type.like("SLACK_%")).limit(500).all()]
        evaluation = self.db.query(EvaluationRun).filter_by(tenant_id=tenant_id).order_by(EvaluationRun.created_at.desc()).first()
        latest_gate = self.db.query(EvaluationQualityGate).filter_by(tenant_id=tenant_id).order_by(EvaluationQualityGate.created_at.desc()).first()
        failure_rate = failed / max(1, total)
        trigger_counts = {trigger: {"total": count, "failed": failures or 0} for trigger, count, failures in self.db.query(WorkflowExecution.trigger_type, func.count(WorkflowExecution.id), func.sum(case((WorkflowExecution.status == "FAILED", 1), else_=0))).filter(WorkflowExecution.tenant_id == tenant_id).group_by(WorkflowExecution.trigger_type).all()}
        alerts = []
        if failure_rate >= 0.1 and total >= 5: alerts.append({"code": "HIGH_EXECUTION_FAILURE_RATE", "severity": "WARNING"})
        if workers["stale"]: alerts.append({"code": "STALE_WORKER", "severity": "ERROR"})
        if queue["depth"] >= 10: alerts.append({"code": "QUEUE_GROWING", "severity": "WARNING"})
        if queue["oldest_age_seconds"] >= 300: alerts.append({"code": "OLD_QUEUED_JOB", "severity": "WARNING"})
        if ai_steps and ai_provider_failed / len(ai_steps) >= 0.2: alerts.append({"code": "AI_PROVIDER_FAILURE_SPIKE", "severity": "WARNING"})
        if integrations and sum(s.status == "FAILED" for s in integrations) / len(integrations) >= 0.2: alerts.append({"code": "INTEGRATION_FAILURE_SPIKE", "severity": "WARNING"})
        if latest_gate and latest_gate.status == "FAILED": alerts.append({"code": "EVALUATION_SCORE_BELOW_THRESHOLD", "severity": "WARNING"})
        resolved = approvals.filter(Approval.resolved_at.isnot(None)).limit(500).all()
        approval_waits = [max(0, int((_aware(a.resolved_at) - _aware(a.requested_at)).total_seconds() * 1000)) for a in resolved]
        return {
            "executions": {"total": total, "active": query.filter(WorkflowExecution.status.in_(["QUEUED", "RUNNING", "WAITING_FOR_APPROVAL"])).count(), "succeeded": succeeded, "failed": failed, "cancelled": counts["CANCELLED"], "success_rate": round(succeeded / max(1, total), 4), "failure_rate": round(failure_rate, 4), "average_duration_ms": round(sum(durations) / len(durations)) if durations else 0, "queue_wait_ms": _average_queue_wait(self.db, tenant_id)},
            "queue": queue, "workers": {k: workers[k] for k in ("healthy", "stale", "active_jobs")}, "triggers": trigger_counts,
            "ai": {"invocations": len(ai_steps), "success_rate": round((len(ai_steps) - ai_failed) / max(1, len(ai_steps)), 4), "failures": ai_failed, "average_latency_ms": round(sum(ai_latencies) / len(ai_latencies)) if ai_latencies else 0, "provider_failures": ai_provider_failed, "schema_failures": sum(s.error_code == "AI_OUTPUT_INVALID" for s in ai_steps), "latest_evaluation_score": evaluation.score if evaluation else None},
            "integrations": {"calls": len(integrations), "failures": sum(s.status == "FAILED" for s in integrations), "average_latency_ms": round(sum(s.duration_ms or 0 for s in integrations) / len(integrations)) if integrations else 0},
            "approvals": {"pending": approvals.filter_by(status="PENDING").count(), "approved": approvals.filter_by(status="APPROVED").count(), "rejected": approvals.filter_by(status="REJECTED").count(), "expired": approvals.filter_by(status="EXPIRED").count(), "average_wait_ms": round(sum(approval_waits) / len(approval_waits)) if approval_waits else 0},
            "evaluations": {"runs": self.db.query(EvaluationRun).filter_by(tenant_id=tenant_id).count(), "failed": self.db.query(EvaluationRun).filter_by(tenant_id=tenant_id, status="FAILED").count()},
            "alerts": alerts,
        }


def _average_queue_wait(db: Session, tenant_id: str) -> int:
    rows = db.query(WorkflowExecution.created_at, WorkflowExecution.started_at).filter(WorkflowExecution.tenant_id == tenant_id, WorkflowExecution.started_at.isnot(None), WorkflowExecution.completed_at.isnot(None)).order_by(WorkflowExecution.created_at.desc()).limit(500).all()
    values = [max(0, int((_aware(started) - _aware(created)).total_seconds() * 1000)) for created, started in rows]
    return round(sum(values) / len(values)) if values else 0


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
