"""Fill a local database with demo workflows, runs, approvals and an AI evaluation.

Run from apps/api:
    AI_PROVIDER=DEMO DATABASE_URL=sqlite:///./demo.db python ../../scripts/seed_demo.py

Everything goes through the real API and worker. AI answers come from the built-in
DEMO provider, which follows fixed rules and never calls a real model.
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))

from fastapi.testclient import TestClient  # noqa: E402

from app.actions.defaults import create_default_action_registry  # noqa: E402
from app.ai.providers.evaluation_demo import EvaluationDemoProvider  # noqa: E402
from app.ai.registry import AIProviderRegistry  # noqa: E402
from app.ai.service import AIService  # noqa: E402
from app.config import settings  # noqa: E402
from app.database import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Membership, Tenant, User  # noqa: E402
from app.worker import ExecutionWorker  # noqa: E402

TENANT, USER, REVIEWER = "demo-tenant", "demo-user", "demo-reviewer"
LABELS = ["BILLING", "DELIVERY", "TECHNICAL"]


def classify(step_id="classify"):
    return {"id": step_id, "type": "AI_CLASSIFY", "config": {"text": "{{trigger.message}}", "labels": LABELS}}


def extract(step_id, fields, approval=None):
    step = {
        "id": step_id,
        "type": "AI_EXTRACT",
        "config": {
            "text": "{{trigger.message}}",
            "schema": {
                "type": "object",
                "properties": {name: {"type": "string"} for name in fields},
                "required": fields,
                "additionalProperties": False,
            },
        },
    }
    return step | ({"approval": approval} if approval else {})


WORKFLOWS = [
    (
        "Support triage",
        "Sorts each support message into billing, delivery or technical.",
        [classify()],
        [
            {"message": "My delivery is three days late"},
            {"message": "There is a technical error when I log in"},
            {"message": "I was charged twice, billing problem"},
        ],
    ),
    (
        "Order details",
        "Pulls the order number and customer name out of a message.",
        [extract("read-order", ["order", "customer"])],
        [{"message": "order=A-1042; customer=Ada Obi"}, {"message": "order=A-1077; customer=Sam Lee"}],
    ),
    (
        "Refund request",
        "Sorts the request, then waits for a person before preparing the refund.",
        [
            classify(),
            extract(
                "prepare-refund",
                ["order", "amount"],
                {"requires_approval": True, "risk_level": "HIGH", "reason": "Refunds must be checked by a person."},
            ),
        ],
        [
            {"message": "billing refund; order=A-1042; amount=25.00"},
            {"message": "billing refund; order=A-1090; amount=310.00"},
        ],
    ),
]
CASES = [
    ("late-parcel", "The delivery has not arrived", "DELIVERY"),
    ("double-charge", "Billing charged me twice", "BILLING"),
    ("app-crash", "Technical fault, the app closes", "TECHNICAL"),
    ("wrong-invoice", "The billing total is wrong", "BILLING"),
    ("missing-item", "One item was missing from my parcel", "DELIVERY"),
]


def main():
    if settings.app_env != "development" or settings.ai_provider.upper() != "DEMO":
        sys.exit("Set AI_PROVIDER=DEMO and keep APP_ENV=development to load demo data.")
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        if db.get(Tenant, TENANT):
            sys.exit("Demo data is already loaded.")
        db.add(Tenant(id=TENANT, name="Demo company", slug="demo-company"))
        db.flush()
        for user_id, email, name in (
            (USER, "demo@example.com", "Demo owner"),
            (REVIEWER, "reviewer@example.com", "Demo reviewer"),
        ):
            db.add(User(id=user_id, tenant_id=TENANT, email=email, display_name=name, role="OWNER"))
            db.flush()
            db.add(Membership(id=f"{user_id}-membership", user_id=user_id, tenant_id=TENANT, role="OWNER", status="ACTIVE"))
        db.commit()

    api = TestClient(app, headers={"X-Tenant-ID": TENANT, "X-Actor-ID": USER})
    demo_ai = AIService(AIProviderRegistry([EvaluationDemoProvider()]), provider_name="DEMO", model="synthetic-v1")
    worker = ExecutionWorker(action_registry_factory=lambda db: create_default_action_registry(ai_service=demo_ai))

    def call(method, path, body=None, actor=USER):
        response = api.request(method, f"/api/v1{path}", json=body, headers={"X-Actor-ID": actor})
        if response.status_code >= 400:
            sys.exit(f"{method} {path} failed: {response.text}")
        return response.json()

    def work():
        while worker.run_once():
            pass

    for name, description, steps, messages in WORKFLOWS:
        definition = {"trigger": {"type": "manual"}, "steps": steps}
        workflow = call("POST", "/workflows", {"name": name, "description": description, "definition": definition})
        call("POST", f"/workflows/{workflow['id']}/publish")
        for payload in messages:
            call("POST", f"/workflows/{workflow['id']}/trigger", {"payload": payload})
        work()

    first = call("GET", "/approvals?status=PENDING")["items"][-1]
    # The person who started a run can't approve it, so a second user does.
    call("POST", f"/approvals/{first['id']}/approve", actor=REVIEWER)
    work()

    cases = [
        {"case_key": key, "input": {"text": text, "labels": LABELS}, "expected_output": {"label": label}}
        for key, text, label in CASES
    ]
    dataset = call(
        "POST",
        "/evaluations/datasets",
        {"name": "Support messages", "description": "Made-up messages", "task_type": "CLASSIFICATION", "cases": cases},
    )
    version = call("GET", f"/evaluations/datasets/{dataset['id']}")
    version_id = (version.get("current_version") or version["versions"][0])["id"]
    call("POST", "/evaluations/runs", {"dataset_version_id": version_id})
    work()

    for path in ("workflows", "executions", "approvals", "evaluations/runs"):
        items = call("GET", f"/{path}")["items"]
        print(path, [(i.get("name") or i.get("workflow_name") or "", i.get("status"), i.get("score")) for i in items])


if __name__ == "__main__":
    os.environ.setdefault("LOG_LEVEL", "WARNING")
    main()
