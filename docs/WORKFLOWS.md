# Workflow Engineering

## Workflow model

A workflow encapsulates a trigger, steps, intent, and execution history. It is tenant-owned and versioned.

## Supported triggers

- webhook
- schedule
- manual
- event

## Supported actions

- send notification
- transform data
- HTTP request
- AI classification
- AI extraction
- AI summarisation
- conditional branch
- human approval
- create record
- update record
- webhook
- email placeholder
- logging

## Safe execution model

- No arbitrary code execution from workflow definitions.
- Structured step results and retries.
- Explicit failure and timeout handling.
- AI results must be validated before business actions are triggered.

## Webhook execution boundary

- The webhook endpoint resolves the workflow by tenant and workflow id.
- Only active workflows with a published version can be triggered.
- Webhook activity is recorded with a correlation id and JSON payload for observability.
- Repeated requests that reuse the same workflow id and `Idempotency-Key` return the existing execution instead of creating a duplicate.
- The same idempotency key may be reused across different workflows without collision because the unique constraint is scoped to the tenant and workflow.
