"""Delete expired error-event records only; execution and audit history is untouched."""
from datetime import datetime, timedelta, timezone
from app.config import settings
from app.database import SessionLocal
from app.models import ErrorEvent, WorkerHeartbeat


def main() -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.error_event_retention_days)
    with SessionLocal() as db:
        deleted = db.query(ErrorEvent).filter(ErrorEvent.occurred_at < cutoff).delete(synchronize_session=False)
        stale_workers = db.query(WorkerHeartbeat).filter(WorkerHeartbeat.last_heartbeat_at < cutoff).delete(synchronize_session=False)
        db.commit()
    print(f"Removed {deleted} expired error events and {stale_workers} old worker heartbeat rows; execution and audit records were not modified.")


if __name__ == "__main__":
    main()
