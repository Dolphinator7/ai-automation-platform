from __future__ import annotations

import logging
import signal
import threading
from datetime import datetime, timezone
from typing import Callable

from sqlalchemy.orm import Session, sessionmaker

from app.database import SessionLocal
from app.models import Tenant, Workflow, WorkflowVersion
from app.services.execution_submission import ExecutionSubmissionService
from app.triggers.base import TriggerRegistry
from app.triggers.schedule import ScheduleConfig, current_occurrence

logger = logging.getLogger("atlasops.scheduler")


class ScheduleDispatcher:
    def __init__(self, session_factory: sessionmaker[Session] = SessionLocal, *, max_lateness_seconds: int = 180):
        self.session_factory = session_factory
        self.max_lateness_seconds = max(30, max_lateness_seconds)
        self.trigger_registry = TriggerRegistry()

    def run_once(self, now: datetime | None = None, *, limit: int = 500) -> int:
        current_time = now or datetime.now(timezone.utc)
        if current_time.tzinfo is None:
            current_time = current_time.replace(tzinfo=timezone.utc)
        if limit <= 0:
            return 0
        enqueued = 0
        with self.session_factory() as db:
            offset = 0
            while True:
                rows = (
                    db.query(Workflow, WorkflowVersion)
                    .join(WorkflowVersion, WorkflowVersion.id == Workflow.published_version_id)
                    .join(Tenant, Tenant.id == Workflow.tenant_id)
                    .filter(Workflow.status == "PUBLISHED", WorkflowVersion.status == "PUBLISHED", Tenant.status == "ACTIVE")
                    .order_by(Workflow.updated_at.asc(), Workflow.id.asc())
                    .offset(offset)
                    .limit(limit)
                    .all()
                )
                if not rows:
                    break
                offset += len(rows)
                for workflow, version in rows:
                    trigger = (version.definition or {}).get("trigger", {})
                    if trigger.get("type") != "schedule":
                        continue
                    try:
                        schedule = ScheduleConfig.model_validate({key: value for key, value in trigger.items() if key != "type"})
                        occurrence = current_occurrence(schedule, current_time)
                    except (ValueError, TypeError):
                        logger.warning("schedule_configuration_skipped", extra={"workflow_id": workflow.id, "tenant_id": workflow.tenant_id, "error_code": "SCHEDULE_CONFIGURATION_INVALID"})
                        continue
                    if occurrence is None or (current_time - occurrence).total_seconds() > self.max_lateness_seconds:
                        continue
                    key = f"schedule:{version.id}:{int(occurrence.timestamp())}"
                    try:
                        event = self.trigger_registry.normalize("schedule", {"scheduled_at": occurrence.isoformat()}, f"schedule-{version.id[:12]}-{int(occurrence.timestamp())}")
                        submitted = ExecutionSubmissionService(db).submit(
                            tenant_id=workflow.tenant_id,
                            workflow_id=workflow.id,
                            workflow_version_id=version.id,
                            trigger_type=event.trigger_type,
                            idempotency_key=key,
                            correlation_id=event.correlation_id,
                            payload=event.payload,
                            allow_idempotent_replay=True,
                        )
                        enqueued += int(submitted.created)
                    except Exception:
                        db.rollback()
                        logger.warning("schedule_enqueue_failed", extra={"workflow_id": workflow.id, "tenant_id": workflow.tenant_id, "error_code": "SCHEDULE_ENQUEUE_FAILED"})
        return enqueued


def run_scheduler(
    dispatcher: ScheduleDispatcher | None = None,
    *,
    polling_interval_seconds: float = 30,
    stop_event: threading.Event | None = None,
    now_provider: Callable[[], datetime] | None = None,
) -> None:
    dispatcher = dispatcher or ScheduleDispatcher()
    stop = stop_event or threading.Event()
    def request_shutdown(_signum: int, _frame: object) -> None:
        stop.set()
    previous: dict[int, object] = {}
    for signum in (signal.SIGINT, signal.SIGTERM):
        previous[signum] = signal.signal(signum, request_shutdown)
    logger.info("scheduler_started")
    try:
        while not stop.is_set():
            dispatcher.run_once(now_provider() if now_provider else None)
            stop.wait(max(1.0, polling_interval_seconds))
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
        logger.info("scheduler_stopped")


def main() -> None:
    import os
    from app.config import settings
    logging.basicConfig(level=settings.log_level)
    run_scheduler(polling_interval_seconds=settings.scheduler_poll_interval_seconds)


if __name__ == "__main__":
    main()
