# Workflow Engineering

## Workflow model

A workflow encapsulates a trigger, ordered steps, intent, and execution history. It is tenant-owned and versioned. The workflow row tracks its current editable version separately from its published version.

## Draft and published lifecycle

- New workflows start as `DRAFT` with a version-1 draft snapshot.
- Editing a published workflow creates a new version in `DRAFT`; published name, description, trigger, nodes, and configuration are not modified.
- Saving updates the draft only. Validation and publication are separate explicit actions.
- Publishing runs backend schema, action type/version, credential tenant/status, and variable-reference validation. Invalid drafts remain drafts with structured error codes and paths.
- Successful publish marks the new version `PUBLISHED`, archives the previous published version, and updates the published pointer. Repeating publish for that version is idempotent.
- The configuration-first builder edits ordered steps, trigger type, HTTP method/URL/query/headers/body, timeout/retries, and stored credential references. It has separate Save Draft, Validate, and Publish actions; browser checks supplement backend validation.
- Webhook/manual submissions pin the published version ID. Existing executions keep their version even after later edits or publication.
- Workflow archival blocks future edits, publish, and trigger submissions; historical versions and executions remain available.

Legacy `ACTIVE` rows are accepted as published during compatibility transition; the migration maps existing active workflows to `PUBLISHED` and snapshots their current version.

## Supported triggers

- webhook
- schedule
- manual

Provider event ingestion (including Slack Events API intake) is not implemented yet; workflows cannot be configured with an `event` trigger.

### Manual and schedule triggers

Manual workflows can be run from the workflow detail page or `POST /api/v1/workflows/{id}/trigger`. Only published manual workflows are accepted; archived, draft, or mismatched trigger types fail closed. Optional idempotency keys reuse the existing execution submission behavior.

Schedule workflows store a typed schedule in the published trigger definition. Supported forms are interval (minimum 5 minutes), hourly, daily at a local time, and weekly on a weekday at a local time, each with an IANA timezone. The separate scheduler process polls at `ATLASOPS_SCHEDULER_POLL_SECONDS`, selects active tenants and published workflow versions only, and enqueues due occurrences using deterministic idempotency keys. It never executes workflow steps. Late occurrences outside its bounded grace window are skipped; monitor scheduler availability and queue health in deployment.

## Implemented workflow actions

- HTTP request
- Slack message
- AI classification
- AI extraction
- Step-level human approval policies for the implemented actions above

Legacy generic step types (`transform`, `condition`, `notification`, `webhook`, `ai`, and `approval`) are rejected during validation and fail closed at execution for previously published definitions. Their requested semantics are not defined well enough to implement compatibly. Replace them with registered actions; for approval gates, use an action's `approval` policy.

For approval-gated actions, `requested_by` currently records the workflow creator (`workflow.created_by`), not the user or external event that initiated a particular execution. The resolver is the authenticated, active tenant member whose role grants `approvals.decide` (`OWNER`, `ADMIN`, or `OPERATOR`). The workflow creator cannot approve or reject their own gated action. Capturing the execution initiator separately is not implemented.

## Safe execution model

- No arbitrary code execution from workflow definitions.
- Structured step results and retries.
- Explicit failure and timeout handling.
- AI results must be validated before business actions are triggered.

## Durable asynchronous execution

The trigger path is `validate → create execution + job → return QUEUED`. A worker claims the persisted job and invokes the existing `WorkflowExecutionService`; API routes never execute workflow steps. `JobQueue` is the broker-neutral interface, with `DatabaseJobQueue` as the initial PostgreSQL-backed implementation. PostgreSQL uses row locks with `SKIP LOCKED` and a conditional update; the SQLite fallback is intended for deterministic development tests.

Valid execution states are `QUEUED → RUNNING → SUCCEEDED | FAILED | CANCELLED`, with `QUEUED → CANCELLED` and pre-start `QUEUED → FAILED` also supported. Terminal states cannot return to active states. Jobs track attempts, availability, lease owner/time, completion, and a safe error code. The default worker maximum is three attempts with exponential backoff capped at 30 seconds; only transient infrastructure failures and explicitly retryable action outcomes are retried. HTTP action retries remain a separate bounded policy.

Workers heartbeat their lease. Expired leases are requeued up to the attempt limit, then failed. A worker retry resumes already-completed steps and repeats the incomplete step. This is at-least-once behavior: a remote side effect may repeat if the worker loses its lease after the remote system acts but before the step result is committed, so external actions should use provider idempotency where available.

Cancellation is durable. Queued executions are cancelled before claim; running executions observe the request between steps and stop without unsafe process termination. Execution events capture queued/claimed/started/step/terminal/retry lifecycle with allow-listed metadata; secrets, headers, payloads, and raw exceptions are excluded.

The current database queue is for local development and a small single-database deployment. The `JobQueue` boundary can later be implemented with Redis, SQS, RabbitMQ, Kafka, Celery, Dramatiq, or Arq without changing workflow-domain execution.

## Webhook execution boundary

- The webhook endpoint resolves the workflow by tenant and workflow id.
- Only `PUBLISHED` workflows with a published version can be triggered. Legacy `ACTIVE` rows are accepted for compatibility during migration.
- Webhook activity is recorded with a correlation id and JSON payload for observability.
- Repeated requests that reuse the same workflow id and `Idempotency-Key` return the existing execution instead of creating a duplicate.
- The same idempotency key may be reused across different workflows without collision because the unique constraint is scoped to the tenant and workflow.

## Action Registry and HTTP Request

Action implementations declare a type, version, Pydantic input and output schemas, and `execute(context, input) -> ActionResult` contract. `ActionRegistry` resolves a type to its implementation. Workflow nodes can use `type: "HTTP_REQUEST"`, `type: "AI_CLASSIFY"`, `type: "AI_EXTRACT"`, or `type: "action"` with a registered `action_type`; an unknown action fails safely and stops the workflow. No generic non-action steps are executed. New drafts start with an HTTP Request action template, which must be configured for an actual endpoint before publication.

The HTTP Request action supports GET, POST, PUT, PATCH, and DELETE. Inputs include URL, headers, query parameters, JSON body, timeout, retry count, and optional credential reference. Connection/read operations and total elapsed time are bounded; request bodies are limited to 1 MB and response bodies to 64 KiB by default. Redirects and environment proxy inheritance are disabled. Retries are bounded to three and apply only to timeouts, network errors, 408, 425, 429, and 5xx responses with short deterministic exponential backoff.

URLs must use HTTP or HTTPS. Localhost, single-label/internal hostnames, non-global literal IPs, and DNS results containing private, loopback, link-local, or other non-global addresses are rejected. The connection is pinned to the validated public addresses while the original hostname is retained for HTTP Host and TLS certificate verification, preventing a second DNS lookup from rebinding the target. Deployments should still add network-level egress filtering as defense in depth.

Credential IDs are stored in workflow configuration; credential values are supplied by a tenant-scoped provider at execution time and never written to action input/output metadata. Sensitive header names are rejected in workflow inputs. Restricted variables support `{{trigger.email}}`, `{{steps.http_request.body.id}}`, and `{{workflow.id}}`; unsupported or unresolved expressions fail without evaluating code.

## Integration connections and Slack

An `IntegrationConnection` is tenant-owned and references a same-tenant encrypted `Credential`. It stores provider, display name, non-secret configuration, enabled/error state, health check time, and a safe error code. It stores no access token. Provider implementations are registered through `IntegrationRegistry` and may contribute actions to the existing action registry. Slack is the first implementation; Google Sheets, HubSpot, Gmail, and Salesforce are catalog placeholders. The Slack action accepts a channel and message, resolves its connection credential at execution time, and returns message ID and status. Connection setup and health checks never return provider authentication payloads.

## AI actions

`AI_CLASSIFY` accepts `text`, `labels`, optional `system_instruction`, and optional `context`; `AI_EXTRACT` accepts `text`, a restricted scalar-property object `schema`, optional instruction, and optional context. Both use the existing `ActionRegistry` and return Pydantic-validated structured output. Invocation metadata records provider, model, provider version, prompt version, correlation ID, latency, attempts, and token usage when available. Workflow authors may route based on returned fields with the normal variable syntax, while only explicitly configured deterministic workflow steps choose what executes next. AI output cannot invoke actions or integrations.

Provider configuration is server-level: `AI_PROVIDER`, `AI_MODEL`, `OPENAI_API_KEY`, `AI_BASE_URL`, `ATLASOPS_AI_TIMEOUT_SECONDS`, and `ATLASOPS_AI_RETRY_COUNT`. Tenant integration credentials are not accessible to AI providers. Raw prompts and provider responses are not logged or persisted in the step input; the validated structured result is persisted as step output so later workflow steps and execution history can use it. See `docs/AI.md` for bounds and limitations.

## Credential references

Create credentials through the tenant-scoped credential API and select them by ID in `HTTP_REQUEST` steps. The builder loads metadata only. Secret values are encrypted with Fernet/MultiFernet under `CREDENTIAL_ENCRYPTION_KEYS`, cannot be read back, and are resolved by the worker only at action execution. Rotation replaces secret material behind the same ID, so workflow definitions do not change. Revocation blocks use immediately. Usage and audit events retain only credential ID, action type, execution ID, operation, and timestamp.

Example workflow:

```json
{
	"trigger": { "type": "webhook" },
	"steps": [
		{
			"id": "crm_lookup",
			"type": "HTTP_REQUEST",
			"config": {
				"method": "GET",
				"url": "https://crm.example.com/v1/leads",
				"query_params": { "email": "{{trigger.email}}" },
				"credential_id": "crm-production",
				"timeout_seconds": 10,
				"retry_count": 2
			}
		},
		{
			"id": "crm_update",
			"type": "HTTP_REQUEST",
			"config": {
				"method": "PATCH",
				"url": "https://crm.example.com/v1/leads/{{steps.crm_lookup.body.id}}",
				"credential_id": "crm-production",
				"json_body": { "source": "webhook" }
			}
		}
	]
}
```

Each action run is recorded on its workflow step execution with node/action identity, status, timestamps, duration, retry count, HTTP status, safe output metadata, and structured errors. Response bodies are size-bounded and may be passed to later action steps.
# Approval policy

Set policy at the step level, separate from action input, in a draft workflow version:

```json
{"id":"notify","type":"action","action_type":"SLACK_SEND_MESSAGE","config":{"connection_id":"...","channel":"#ops","message":"..."},"approval":{"requires_approval":true,"risk_level":"HIGH","reason":"Review the external message."}}
```

Risk is LOW, MEDIUM, HIGH, or CRITICAL. Policy is server-validated and pinned with the execution's workflow version. The engine pauses before calling the action. Approval resumes the same durable execution; rejection or expiry ends it safely.

## AI evaluation

AI evaluation datasets and runs are separate tenant-owned resources and do not modify workflow versions. A run references one immutable dataset version and uses the configured AI provider/model through the existing AI service. A passing quality gate is a recorded score comparison only; deployment or workflow publication remains an explicit, separate operation.
# Execution observability

Execution detail includes correlation ID, queue wait, execution duration, retries, step duration, bounded AI/integration metadata, and approval wait. The observability API and dashboard aggregate existing execution/step/job lifecycle state and expose normalized error codes. Queue wait and durations derive from persisted timestamps; retries and approval status reuse the existing job and approval models.
