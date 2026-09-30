# API Guide

## Base URL

- Local development: `http://localhost:8000`
- API docs: `http://localhost:8000/docs`

## Versioning

Versioned endpoints live under `/api/v1`.

## Core endpoints

- `GET /health`
- `GET /ready`
- `GET /api/v1`
- `GET /api/v1/health`
- `/api/v1/auth`
- `/api/v1/tenants`
- `/api/v1/workflows`
- `/api/v1/workflows/{id}`
- `/api/v1/webhooks/{workflow_id}`
- `/api/v1/workflows/{id}/execute`
- `/api/v1/executions`
- `/api/v1/executions/{id}`
- `/api/v1/approvals`
- `/api/v1/integrations`
- `/api/v1/audit`
- `/api/v1/ai`

## Error format

```json
{
  "error": {
    "code": "WORKFLOW_EXECUTION_FAILED",
    "message": "Workflow execution failed.",
    "request_id": "abc123",
    "details": {}
  }
}
```

## Security expectations

- Enforce authentication and tenant checks on protected routes.
- Never accept browser-provided tenant IDs without validation.
- Log only non-sensitive metadata.

## Webhook trigger contract

- `POST /api/v1/webhooks/{workflow_id}` accepts a JSON body and optional `X-Correlation-ID` header.
- `Idempotency-Key` is supported to ensure a workflow replays the same event only once within the workflow scope.
- Responses return the execution id, current workflow version, status, correlation id, and idempotency key.
- Invalid JSON, invalid correlation IDs, and non-published workflows return structured errors with a stable `code` field.

Example request:

```http
POST /api/v1/webhooks/abc123
X-Tenant-ID: tenant-123
X-Correlation-ID: lead-evt-002
Idempotency-Key: lead-evt-002

{
  "lead_id": "ld_123",
  "source": "crm"
}
```
