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
- `/api/v1/workflows/{id}/drafts`
- `/api/v1/workflows/{id}/draft`
- `/api/v1/workflows/{id}/validate`
- `/api/v1/workflows/{id}/publish`
- `/api/v1/workflows/{id}/trigger` (manual trigger)
- `/api/v1/workflows/{id}/archive`
- `/api/v1/workflows/{id}/versions`
- `/api/v1/webhooks/{workflow_id}`
- `/api/v1/workflows/{id}/execute`
- `/api/v1/executions`
- `/api/v1/executions/{id}`
- `/api/v1/executions/{id}/cancel`
- `/api/v1/executions/{id}/retry`
- `/api/v1/credentials`
- `/api/v1/credentials/{id}`
- `/api/v1/credentials/{id}/rotate`
- `/api/v1/credentials/{id}/revoke`
- `/api/v1/credentials/{id}/usage`
- `/api/v1/integrations` (provider catalog and tenant connections)
- `/api/v1/integrations/{id}`
- `/api/v1/integrations/{id}/test`
- `/api/v1/integrations/{id}/enable`
- `/api/v1/integrations/{id}/disable`
- `/api/v1/integrations/{id}` (`PATCH`, `DELETE`)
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

- `/api/v1/auth/register` creates a local account and initial organisation when registration is enabled; `/login`, `/logout`, and `/me` manage/read the browser session. Login and registration issue `atlas_session` (`HttpOnly`) and `atlas_csrf` cookies; session tokens are opaque and only their hashes are persisted.
- Authenticated browser requests select an organisation through `X-Organisation-ID` or an organisation-scoped route, and the API verifies active membership. Protected operations are authorized by the server-side role/permission map.
- State-changing requests carrying a session cookie require `X-CSRF-Token` to match the `atlas_csrf` cookie. `SameSite=Lax` is used; `Secure` is forced when `APP_ENV=production`.
- `X-Tenant-ID` and `X-Actor-ID` are accepted only as explicit non-production development/test compatibility selectors. They are rejected in production. `APP_ENV=production` overrides any development `AUTH_MODE`.
- Production requires PostgreSQL, TLS, explicitly configured HTTPS CORS origins, a valid credential-encryption key ring, managed server-side secrets, and secure cookies. The full Alembic chain and queue lease/concurrency behavior were validated against an isolated PostgreSQL 17 cluster; Docker and TLS/reverse-proxy production validation remain outstanding.
- Log only non-sensitive metadata.

## Webhook trigger contract

- `POST /api/v1/webhooks/{workflow_id}` accepts a JSON body and optional `X-Correlation-ID` header and returns HTTP `202 Accepted` after enqueueing.
- `Idempotency-Key` is supported to ensure a workflow replays the same event only once within the workflow scope.
- Responses return the execution id, pinned workflow version, `QUEUED` status, creation timestamp, correlation id, and idempotency key. No worker/job internals are returned.
- Invalid JSON, invalid correlation IDs, and non-published workflows return structured errors with a stable `code` field.

Example request:

```http
POST /api/v1/webhooks/abc123
X-Correlation-ID: lead-evt-002
Idempotency-Key: lead-evt-002

{
  "lead_id": "ld_123",
  "source": "crm"
}
```

Production webhooks derive tenant scope from the workflow and require configured HMAC verification; they do not use browser session identity or `X-Tenant-ID`.

## Action execution

Actions are executed only as steps in an existing workflow execution. There is no public endpoint for invoking an arbitrary action. A webhook or existing workflow execution route resolves the published version and delegates action nodes through the Action Registry.

The execution detail response includes action type, status, start/completion timestamps, duration, retry count, HTTP status, bounded output, safe error code/message, and structured metadata for each step. It does not return credential values or request header values.

`HTTP_REQUEST` accepts GET, POST, PUT, PATCH, and DELETE with URL, headers, query parameters, optional JSON body, timeout (up to 30 seconds), retry count (up to 3), and optional credential reference. Network/HTTP errors are represented by stable safe error codes; raw exceptions and response headers are not exposed.

`AI_CLASSIFY` and `AI_EXTRACT` are workflow actions, not standalone API endpoints. They accept bounded text and optional bounded context. Classification requires at least two allowed labels. Extraction accepts a restricted JSON object schema with scalar properties; nested objects, arrays, executable constructs, and open-ended additional properties are rejected. Both return validated structured data with confidence and explanation. Provider, model, prompt version, correlation ID, latency, attempt count, and available token usage are exposed as safe execution metadata. Prompts and raw provider responses are not included in step input or audit logs.

## Asynchronous manual execution

`POST /api/v1/workflows/{workflow_id}/execute` validates tenant ownership and the active workflow version, creates one execution and one database-backed job, and returns HTTP `202` with `execution_id`, `workflow_id`, workflow version, `QUEUED` status, and `created_at`. The request never runs workflow steps.

`POST /api/v1/executions/{execution_id}/cancel` is tenant-scoped. Queued work is cancelled immediately. Running work sets a persisted cancellation request that is honored at the next step boundary; it does not kill a process. `POST /api/v1/executions/{execution_id}/retry` creates a new linked execution/job for an operator-requested retry. Automatic worker/job retries reuse the existing execution and job.

The execution detail response includes lifecycle events and step status, timestamps, duration, retry counts, and safe errors. Poll active executions for updates. Event responses omit worker and job identifiers.

## Credentials

Credential routes are tenant-scoped under `/api/v1/credentials`:

- `GET /api/v1/credentials` lists metadata.
- `POST /api/v1/credentials` accepts name, provider, optional description, and secret material.
- `GET /api/v1/credentials/{id}` returns metadata only.
- `PATCH /api/v1/credentials/{id}` updates metadata only.
- `POST /api/v1/credentials/{id}/rotate` replaces secret material and increments its version.
- `POST /api/v1/credentials/{id}/revoke` blocks future action resolution.
- `DELETE /api/v1/credentials/{id}` deletes the credential while retaining safe audit and usage history.
- `GET /api/v1/credentials/{id}/usage` returns execution/action/timestamp metadata.

Create and rotate requests use a `secret` object, for example `{"Authorization":"Bearer …"}`. Secret values are encrypted before persistence and are never returned, including in create/rotate responses. Error responses omit submitted inputs. Missing/revoked/cross-tenant credential references resolve to the same safe unavailable behavior.

`CREDENTIAL_ENCRYPTION_KEYS` is a comma-separated Fernet key ring. The first key encrypts new credentials; earlier keys may remain configured to decrypt old ciphertext during controlled rotation. Credential endpoints return `503 CREDENTIAL_ENCRYPTION_UNAVAILABLE` if encryption is not configured.

For key rotation, deploy the new Fernet key first in the list and retain old keys for decryption. Run the controlled tenant rewrap operation, verify ciphertext decrypts with the new key, then remove retired keys only after backups and old ciphertext have aged out. Key rewrapping is an operations task, not a public API endpoint.

## Workflow draft and publishing API

- `POST /api/v1/workflows/{id}/drafts` creates a draft from the published version, or returns the existing draft.
- `PUT /api/v1/workflows/{id}/draft` saves name, description, trigger, ordered steps, and action configuration to the draft only.
- `POST /api/v1/workflows/{id}/validate` returns `{valid, errors, version}` with structured issue codes/paths and no secret inputs.
- `POST /api/v1/workflows/{id}/publish` validates and publishes the current draft; repeating publish on the already-published version is idempotent.
- `POST /api/v1/workflows/{id}/archive` archives the workflow and prevents new triggers.
- `GET /api/v1/workflows/{id}/versions` and `GET /api/v1/workflows/{id}/versions/{version_id}` expose immutable version history.

Publishing returns `422 WORKFLOW_VALIDATION_FAILED` with safe validation issues when the draft is invalid. Webhook/manual executions continue to pin the published version while a newer draft is being edited.
The configuration-first builder edits trigger type, ordered steps, HTTP request parameters, and stored credential references. It has separate Save Draft, Validate, and Publish actions; frontend checks supplement but do not replace backend validation.

## Integration connections

`GET /api/v1/integrations` returns the provider catalog and connections for the selected tenant. `POST` creates a connection using `provider`, `name`, an existing same-tenant `credential_id`, and non-secret configuration. `GET`, `PATCH`, and `DELETE /api/v1/integrations/{id}` are tenant-scoped; PATCH can update the name, credential reference, or safe provider configuration. Test, enable, and disable operations are explicit POST actions. Responses include connection state and safe health metadata only. Unknown providers, missing connections, and cross-tenant resources return safe errors. Slack is implemented; other catalog entries are planned.

## Trigger contracts

`POST /api/v1/workflows/{id}/trigger` queues a manual execution only for a published workflow whose trigger is `manual`. It accepts the optional idempotency key and returns the standard queued execution response. Schedule configuration supports interval, hourly, daily, and weekly schedules with an IANA timezone. The scheduler polls in a separate process and submits through the same durable execution service. Schedule execution is at-least-once across worker failures; deterministic occurrence idempotency keys prevent duplicate queue submissions.
# Approvals

## Observability

- `GET /health` is an API liveness check. `GET /ready` and `GET /api/v1/observability/health` check API/database/queue/worker state; readiness returns HTTP 503 if required components are unavailable or no fresh worker heartbeat exists.
- `GET /api/v1/observability/health` returns component health without connection strings or secrets.
- `GET /api/v1/observability/summary` returns a bounded tenant metrics snapshot and alert conditions.
- `GET /api/v1/observability/executions?limit=50&offset=0&status=FAILED` provides tenant-scoped pagination (maximum 200/page).
- `GET /api/v1/observability/errors?limit=50&offset=0&category=WORKFLOW` provides tenant-scoped safe error events (maximum 200/page).
- `GET /api/v1/observability/workers` and `/queue` return platform worker and queue snapshots.

Every API response includes `X-Correlation-ID`. A valid incoming value is propagated; otherwise a generated value is returned. `X-Tenant-ID` and `X-Actor-ID` are development/test selectors only and are rejected in production.

- `GET /api/v1/approvals?status=PENDING&limit=50` lists tenant approvals.
- `GET /api/v1/approvals/{approval_id}` returns safe workflow, action, risk, timing, and bounded action-summary fields.
- `POST /api/v1/approvals/{approval_id}/approve` resolves a pending request; requires an authenticated session and the `approvals.decide` permission.
- `POST /api/v1/approvals/{approval_id}/reject` requires the same permission and `{ "reason": "..." }`.

Protected approval routes use the authenticated active tenant membership. Repeated/stale resolutions return conflict; expired approvals cannot resume execution. Browser mutations require CSRF validation.

## AI evaluations

- `GET /api/v1/evaluations/datasets?limit=50` lists the selected tenant's datasets and version summaries.
- `POST /api/v1/evaluations/datasets` creates a dataset with `name`, optional `description`, `task_type` (`CLASSIFICATION` or `EXTRACTION`), and 1–20 `cases` (`case_key`, `input`, `expected_output`, optional `metadata`).
- `GET /api/v1/evaluations/datasets/{dataset_id}` returns dataset versions and cases for the current version.
- `POST /api/v1/evaluations/datasets/{dataset_id}/versions` creates a new immutable version from a new `cases` list.
- `POST /api/v1/evaluations/runs` accepts `{ "dataset_version_id": "..." }` and returns `202` with a `QUEUED` run. The existing worker executes it asynchronously.
- `GET /api/v1/evaluations/runs?limit=50` lists runs for the tenant.
- `GET /api/v1/evaluations/runs/{run_id}` returns status, score, aggregate metrics, safe invocation metadata, and quality gates.
- `GET /api/v1/evaluations/runs/{run_id}/results` returns case-level validated outputs, expected outputs, score, latency, and safe error codes.
- `POST /api/v1/evaluations/runs/{run_id}/cancel` cancels a queued run or requests cancellation at the next case boundary for a running run.
- `POST /api/v1/evaluations/quality-gates` accepts `{ "evaluation_run_id": "...", "minimum_score": 0.9 }` and returns a persisted `PASSED` or `FAILED` result. Scores range from 0 to 1; equality passes.

Dataset versions are append-only through the API and are pinned by every run. Case count is capped at 20 per version. Evaluation APIs use the authenticated active tenant membership in production. Validation failures return safe error codes, not raw case values or provider responses.
