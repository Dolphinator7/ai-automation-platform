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
