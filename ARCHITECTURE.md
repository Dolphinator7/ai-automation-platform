# Architecture

## Overview

AtlasOps is a modular monolith implemented as a multi-package repository. The design supports later scaling while keeping a clear domain boundary today.

```text
User
  ↓
Next.js Web App
  ↓
FastAPI API
  ↓
Authentication / Authorisation
  ↓
Execution Submission Service
  ↓
Durable Execution Job (PostgreSQL)
  ↓
Worker → Workflow Engine → Action Registry
  ↓
PostgreSQL (executions, jobs, steps, events)
  ↓
AI Provider / Integrations
  ↓
External systems
```

Additional architectural concerns:

- Audit logging is attached to critical actions and approvals.
- Observability collects structured request, workflow, and execution traces.
- Human approval gates pause consequential actions until a user acts.
- Background execution supports long-running automation and retries.

## Core architectural principles

1. Multi-tenant resource scoping derives tenant context from an authenticated session and an active membership in production.
2. Deterministic automation for business rules, AI only for advisory use cases.
3. Safe automation requiring explicit review for consequential outcomes.
4. Rich execution metadata so every action is traceable from request to outcome.
5. Shared domain contracts in packages shared across web and API.

## Suggested runtime components

### Web application

The Next.js app hosts the SaaS dashboard, workflow management screens, approvals, integrations, and landing page.

### API layer

The FastAPI API exposes versioned endpoints under `/api/v1` and coordinates domain services. A central identity dependency resolves the authenticated user, selected active tenant membership, role, and explicit permissions. Tenant IDs in request selectors are accepted only when a matching active membership exists. `X-Tenant-ID` and `X-Actor-ID` are development/test compatibility selectors only when both `APP_ENV` and `AUTH_MODE` are development or test; they are never production authentication.

Authentication uses opaque random session tokens in `HttpOnly`, `SameSite=Lax` cookies. Only SHA-256 token hashes are persisted; expiry and revocation are checked on each request. Cookie-authenticated state-changing requests require a matching CSRF cookie/header pair. Roles map centrally to permissions, and tenant-scoped APIs fail closed when an endpoint has no permission mapping. Organisation and member administration applies separate membership/owner safeguards.

### Data layer

PostgreSQL stores tenants, workflows, execution records, approvals, integration connections, and audit trails, with indexes for common access paths. Validated AI action outputs and safe invocation metadata use the existing workflow step JSON fields; there is no separate AI-decision table.

Credential records contain Fernet-authenticated ciphertext only. `CREDENTIAL_ENCRYPTION_KEYS` is an ordered key ring; the first key encrypts new material and all configured keys may decrypt existing material during rotation. Workflow and credential audit events persist safe identifiers/status metadata, never credential values.

### Workflow engine

The workflow engine resolves a pinned workflow version, runs ordered steps, tracks execution states, and handles failures. It runs in a worker, not in the trigger request lifecycle. Explicit action steps are dispatched through the provider-neutral Action Registry; the lifecycle remains in the existing workflow execution service.

### Asynchronous execution

Trigger routes validate and persist an execution plus a database-backed job in one transaction, then return `QUEUED`. `JobQueue` is the provider-neutral boundary; `DatabaseJobQueue` is the current local implementation. PostgreSQL workers claim jobs with `FOR UPDATE SKIP LOCKED` and conditional updates, use leases/heartbeats, recover stale jobs, and execute through the existing workflow service. Queue retries are bounded separately from HTTP action retries. A future Redis, SQS, RabbitMQ, Kafka, Celery, Dramatiq, or Arq adapter can replace the queue implementation without changing workflow domain logic.

Execution states are `QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED`, and `CANCELLED`. Cancellation of running work is cooperative at workflow step boundaries. Retries resume completed steps and retry the incomplete step; external side effects remain at-least-once if a worker loses its lease after a remote service acted but before the step result was committed.

### Action infrastructure

An action declares a stable type, version, Pydantic input schema, execution method, and structured result. The registry maps action types to implementations. The engine validates the action input, provides tenant/execution/workflow/node/correlation context, captures bounded output and metadata, and stops the workflow on an unrecoverable action failure. Adding an action implementation and registering it does not require a new execution engine.

The first registered action is `HTTP_REQUEST`, implemented with an HTTP client that disables redirects and environment proxy inheritance. It supports GET, POST, PUT, PATCH, and DELETE; JSON bodies; headers; query parameters; bounded timeouts, body sizes, and retries. URL policy is isolated behind a validation function that rejects non-HTTP schemes, local/internal hostnames, and private, loopback, link-local, or otherwise non-global IP addresses, including addresses returned by DNS resolution.

Credentials are referenced by identifier and resolved through the tenant-scoped credential-provider interface. The database-backed `CredentialService` encrypts secret material with Fernet/MultiFernet and injects values only into the HTTP client at execution time. Metadata endpoints are write-only with respect to secret material. Usage and audit rows contain credential/action/execution IDs and timestamps only; captured response bodies redact credential values if an external service echoes them. Workflow variable substitution accepts only exact, restricted paths under `trigger`, prior `steps`, or `workflow`; it does not evaluate expressions or code.

### Workflow authoring and publishing

`Workflow` points to the current editable version and separately to its published version. `WorkflowVersion` snapshots name, description, definition, version number, and `DRAFT`/`PUBLISHED`/`ARCHIVED` state. Draft updates never mutate a published snapshot. Publishing validates nodes, action versions, variables, and tenant-owned active credential references, then archives the previously published version in the same transaction. Webhooks and manual execution pin `published_version_id`, so running executions remain tied to their original immutable definition.

### AI layer

`AIService` resolves a provider through `AIProviderRegistry` and requests bounded structured output through the `AIProvider` contract. The initial OpenAI-compatible adapter uses server-level `OPENAI_API_KEY`, `AI_PROVIDER`, and `AI_MODEL` configuration; it does not read tenant credential records. Provider/model version, correlation ID, prompt version, latency, retry count, and token usage when supplied are recorded as existing workflow step metadata. Input summaries contain lengths and field names only. The structured result is validated by the AI action before becoming workflow state. No database migration is needed because the existing step input/output/metadata JSON fields hold the bounded result and invocation metadata.

`AI_CLASSIFY` and `AI_EXTRACT` are registered actions in the existing `ActionRegistry`. Their outputs contain no action requests or tool calls. The workflow engine validates them, persists the structured output, and then advances to the next deterministic step. Provider failures, invalid structured output, and unavailable configuration become stable action errors; the fallback is deterministic failure with later steps stopped. Providers can be added by implementing `AIProvider` and registering it without changes to workflow execution.

### Integration layer

`IntegrationRegistry` catalogs provider-neutral contracts and contributes provider actions to the existing `ActionRegistry`. `IntegrationConnection` is tenant-owned and references a `Credential`; it never stores tokens. Slack is implemented with a connection health check, normalized provider event boundary, and `SLACK_SEND_MESSAGE` action. Google Sheets, HubSpot, Gmail, and Salesforce are catalog-only placeholders. Provider-specific triggers can later normalize into the common `TriggerEvent` and execution submission pipeline.

The trigger registry covers webhook, manual, and schedule categories. Webhooks verify optional configured HMAC signatures through `WebhookSignatureVerifier`, enforce content type and body limits, and require idempotency for signed requests. Manual and schedule submissions pin the published version and use the same durable queue. The scheduler is a bounded polling process that selects due published schedules and enqueues jobs; workers alone execute workflow steps.

## Data domains

- Tenant
- User
- Role
- Workflow
- WorkflowVersion
- Credential (encrypted at rest)
- CredentialUsage
- AuditEvent
- WorkflowExecution
- ExecutionJob
- ExecutionEvent
- WorkflowStepExecution
- ActionRegistry (runtime boundary)
- CredentialProvider (runtime boundary)
- Approval
- AIExecution
- Integration
- AuditLog

## Security model

- Production tenant scope derives from an authenticated user and active membership. `X-Tenant-ID` and `X-Actor-ID` are compatibility selectors only when both `APP_ENV` and `AUTH_MODE` are development or test.
- Credential secret values are encrypted with Fernet/MultiFernet using environment-provided keys and excluded from metadata responses, workflow definitions, usage records, execution data, and audit metadata.
- Production must source encryption keys from a managed secret/KMS system and provide TLS, trusted CORS origins, secure session cookies, and managed secrets.
- Audit logs are append-only and not modifiable by ordinary users.
- AI outputs are validated before they can affect consequential actions.

## Observability model

Each request includes a request ID. Each workflow execution includes an execution ID and correlation ID. Worker logs include safe tenant, job, worker, workflow, and execution identifiers. Action logs include node, action type, status, duration, retry count, and HTTP status where available. A central allow-list logger redacts untrusted identifiers; request headers and credential values are never logged. Lifecycle events are persisted separately from bounded step metadata.

## Production observability

Phase 5 adds request correlation middleware, a JSON formatter with a field allowlist, durable worker heartbeats, and safe error events. Operational summaries derive counters from existing jobs, executions, steps, approvals, integrations, and evaluation records; there is no duplicate execution telemetry store. `OperationalMetrics` is provider-neutral and can later export to OpenTelemetry or Prometheus. Readiness checks the database-backed queue and considers a missing or stale worker not ready. Error event messages are normalized from bounded error codes; exception strings, request bodies, prompts, and credentials are not stored.

## Deployment model

The project is prepared for containerised deployment with Docker Compose for local development and Dockerfiles for each service. Production deployment can be layered on top of cloud-managed PostgreSQL, the web app, and the API service. PostgreSQL and Docker production validation have not yet been completed in this workspace.
# Human approval gates

Approval is enforced inside the existing workflow execution service after action input validation and before the registered action is invoked. A unique approval row per step execution is committed with the execution's `WAITING_FOR_APPROVAL` state and the existing durable job's non-claimable `WAITING_FOR_APPROVAL` state. Approval resumes that same job; rejection or expiry fails the execution. Policy is stored on the immutable workflow version, outside action configuration, so model output cannot alter it.

The queue transition and approval record are transactional. External providers do not generally offer a cross-system transaction, so a process/network failure at the provider boundary cannot guarantee exactly-once side effects. Provider idempotency and reconciliation remain required for that guarantee.

## AI evaluation

Evaluations use immutable, tenant-owned dataset versions and case rows. An API request creates a queued `EvaluationRun`; the existing worker checks this durable run table when no workflow job is ready and claims at most one evaluation at a time per worker. Case results commit individually so a stale worker retry can skip completed cases. Evaluation uses the existing provider registry/service and the same Pydantic action input/output validation as AI workflow actions. No workflow engine or second worker thread pool is introduced.

Only bounded validated predictions, expected synthetic outputs, safe provider/model metadata, latency, and error codes are stored. Scoring is deterministic: classification uses exact-label accuracy and macro precision/recall/F1 across expected labels; extraction uses exact field equality across expected fields. Quality gates compare a completed run score with an explicit threshold and record a pass/fail reason. A gate is informational and does not publish or deploy a model configuration.
