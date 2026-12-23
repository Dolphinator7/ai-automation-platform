"""Create a tiny synthetic classification dataset for a local evaluation demo.

Run from the repository root with an existing tenant id:
  python scripts/seed_evaluation_demo.py --tenant-id demo-tenant

Start the API worker with APP_ENV=development and AI_PROVIDER=DEMO to use the
deterministic synthetic provider. The provider is rejected outside dev/test.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "api"))

from app.database import SessionLocal  # noqa: E402
from app.models import EvaluationDataset, Tenant  # noqa: E402
from app.services.evaluation_service import EvaluationService  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tenant-id", required=True)
    args = parser.parse_args()
    with SessionLocal() as db:
        tenant = db.query(Tenant).filter_by(id=args.tenant_id).one_or_none()
        if tenant is None:
            raise SystemExit("Tenant does not exist; create a tenant before seeding the demo dataset.")
        existing = db.query(EvaluationDataset).filter_by(tenant_id=tenant.id, name="Synthetic support triage").one_or_none()
        if existing:
            print(existing.id)
            return
        cases = [
            {"case_key": "urgent-outage", "input": {"text": "Urgent production outage reported", "labels": ["HIGH_PRIORITY", "NORMAL"]}, "expected_output": {"label": "HIGH_PRIORITY"}, "metadata": {"kind": "synthetic"}},
            {"case_key": "routine-question", "input": {"text": "How can I update my profile?", "labels": ["HIGH_PRIORITY", "NORMAL"]}, "expected_output": {"label": "NORMAL"}, "metadata": {"kind": "synthetic"}},
            {"case_key": "critical-failure", "input": {"text": "Critical service outage affecting customers", "labels": ["HIGH_PRIORITY", "NORMAL"]}, "expected_output": {"label": "HIGH_PRIORITY"}, "metadata": {"kind": "synthetic"}},
        ]
        from app.evaluation_schemas import EvaluationCaseDefinition

        dataset = EvaluationService(db).create_dataset(tenant_id=tenant.id, name="Synthetic support triage",
            description="Three synthetic support messages for a no-credential local demonstration.",
            task_type="CLASSIFICATION", cases=[EvaluationCaseDefinition.model_validate(case) for case in cases])
        print(dataset.id)


if __name__ == "__main__":
    main()
