# AI Architecture

## Design objectives

- Interchangeable AI providers
- Structured outputs with schema validation
- Provider abstraction for business logic
- Auditable AI decisions
- Safe fallbacks and explicit approvals for consequential operations

## Provider abstraction

Business logic should consume a provider interface rather than make direct API calls. A provider contract should define classification, extraction, summarisation, generation, and analysis operations.

## Safety rules

- Validate AI output before processing.
- Apply confidence thresholds when appropriate.
- Require human approval for consequential actions.
- Keep prompt versions traceable.
- Store only necessary metadata for observability.
