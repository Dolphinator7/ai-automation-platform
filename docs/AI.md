# AI provider and action architecture

## Scope

Phase 4.1 and 4.2 introduce a provider-neutral structured invocation boundary and two workflow actions: `AI_CLASSIFY` and `AI_EXTRACT`. The AI layer remains a subordinate capability of the existing workflow engine. The model returns data; the configured workflow definition determines the next step.

```text
Trigger -> published workflow -> existing ActionRegistry -> AI action
        -> AIService -> AIProviderRegistry -> provider
        -> bounded JSON -> Pydantic validation -> step output
        -> next configured deterministic workflow step
```

No autonomous agents, arbitrary tool calls, AI-selected action types, direct HTTP requests, human approval gates, or evaluation framework are part of this phase.

## Provider contract

`AIProvider` accepts a typed `StructuredAIRequest` and returns typed `ProviderStructuredResponse`. `AIProviderRegistry` rejects duplicate providers and fails unknown names safely. `AIService` supplies the configured model, bounded timeout, bounded retry policy, request correlation ID, and response-size limit. It measures latency and normalizes provider failures. Providers can be added by implementing the contract and registering the adapter; workflow execution and the Action Registry do not change.

The first adapter is `OPENAI`, using a server-configured OpenAI-compatible Chat Completions endpoint and JSON-object response mode. The configured endpoint must use HTTPS. Its adapter version is stored with each successful invocation. `AI_PROVIDER`, `AI_MODEL`, `OPENAI_API_KEY`, `AI_BASE_URL`, `ATLASOPS_AI_TIMEOUT_SECONDS`, and `ATLASOPS_AI_RETRY_COUNT` configure the API and worker. The endpoint/API key are operator configuration, never workflow inputs. Gemini, Anthropic, and local-model adapters are not yet implemented.

## Actions

### `AI_CLASSIFY`

Inputs: `text` (1–20,000 characters), optional `system_instruction` (up to 4,000 characters), 2–30 unique allowed labels, and optional JSON context (up to 4,000 serialized characters). Output is `{label, confidence, explanation, signals}`. The label must be one of the supplied labels, confidence must be in `[0,1]`, and output fields are bounded.

### `AI_EXTRACT`

Inputs: bounded `text`, optional instruction and context, and an object schema with at most 30 scalar properties (`string`, `number`, `integer`, `boolean`), optional string enums, and explicit required fields. The schema forbids additional properties, nested executable structures, references, and arbitrary code. Output is `{data, confidence, explanation}` and `data` is dynamically validated with a strict Pydantic model built from the allowed schema subset.

Both action configurations are checked during workflow validation and again at execution. Every model response is parsed and validated before entering workflow state. Malformed JSON, missing fields, unapproved labels, invalid confidence, unexpected fields, and invalid extracted values fail with safe codes such as `AI_OUTPUT_INVALID`. The workflow stops at that failed step. Provider timeout/unavailable errors may retry within the configured limit; after that, the deterministic fallback is a structured action failure, never guessed business data.

## Data and security boundaries

- Provider calls receive only the configured instruction, workflow text/context, response schema, model, output budget, timeout, and correlation ID. Tenant IDs and tenant credential objects are not part of the provider request contract.
- AI actions never resolve `Credential` or `IntegrationConnection`, and cannot call another action. No model result can choose an action type or bypass later action credential checks.
- Known credential formats and secret-like context keys are rejected. These checks cannot identify every secret or personal data value; only send data approved for the configured provider.
- Text, context, schema, output, model, timeout, and retries are size or range limited. Provider redirects and ambient environment proxies are disabled in the initial HTTP adapter.
- Prompts and raw provider responses are not logged. Step `input` stores safe length/field summaries only. Successful bounded, Pydantic-validated structured results are stored in the existing step `output` JSON because subsequent configured steps and execution history need them. Existing `action_metadata` stores provider/model/version, prompt version, correlation ID, latency, attempts, token usage where available, and input character count. The AI action runtime needs no dedicated tables; Phase 4.4 adds dedicated evaluation persistence through migration `20261008_ai_evaluations`.
- Provider API keys are configured on API/worker processes using a secret manager or protected environment. Never place them in workflow definitions, tenant credentials, browser variables, or logs.

## Failure behaviour and limitations

Unconfigured or unknown provider, provider rejection, timeout, exhausted retries, invalid provider payload, overlarge response, and invalid action schema produce safe structured action failures without exposing raw provider responses. Retryable provider errors use bounded exponential delays. AI requests are synchronous inside a durable worker action; long provider latency consumes a worker lease and should be considered when tuning worker leases and concurrency.

The initial deployment includes one provider adapter and no user-facing provider/model selector. Provider retention, regional processing, data residency, rate limits, cost budgets, per-tenant model policy, prompt injection detection, full PII discovery/redaction, and calibrated confidence remain limitations. AI confidence and explanation are model-reported and must not be treated as calibrated assurance.

## Phase 4.4: evaluation

The evaluation subsystem supports `CLASSIFICATION` and `EXTRACTION` datasets. Dataset versions are immutable snapshots; changes create another version, and a run stores the version ID it evaluated. Each version contains 1–20 cases. Case input is validated with `AIClassifyInput` or `AIExtractInput`; predictions are generated through the configured `AIService` and existing AI actions, then validated again before scoring.

Classification scores exact label equality. Overall metrics include accuracy, correct/incorrect count, and macro-averaged precision, recall, and F1 over expected labels. Invalid/schema-failed cases count as incorrect. Extraction compares each expected field with exact value equality; missing or different values do not match, and field accuracy is exact matches divided by expected fields. No semantic or fuzzy matching is implied. A dataset with no expected extraction fields is rejected.

Runs are queued and processed by the existing worker when workflow jobs are not ready. Case results commit incrementally, cancellation is checked between cases, provider calls have bounded retries and a 30-second maximum evaluation timeout, and dataset sizes are capped. Provider failures are case failures; a completed run can still be `SUCCEEDED` as an evaluation process while its score is low. The quality-gate service applies a caller-selected 0–1 threshold to a completed score and records the result. It does not publish/promote/deploy model or workflow configuration.

For a local synthetic demo, set `APP_ENV=development` and `AI_PROVIDER=DEMO`, create a tenant, apply migrations, run `python scripts/seed_evaluation_demo.py --tenant-id <tenant-id>`, and start the existing worker. The DEMO provider is deterministic, only used by evaluations, and rejected outside development/test. Do not select it in production. Pattern-based secret checks reject common credential shapes but are not DLP and cannot identify every sensitive value.
# AI and approval gates

AI actions may classify or prepare data, but cannot set or remove step-level approval policy. The workflow engine reads that policy from the pinned published version after validating action input and before invoking the action. Model output and confidence never resolve approval requests.
# AI observability

AI provider/model, bounded latency, attempts, and token counts already flow through safe AI action metadata. The observability summary aggregates AI action outcomes and schema/provider failure counts from existing workflow step records. Raw prompts and unrestricted provider responses are excluded. Metrics remain provider-neutral; OpenTelemetry or a metrics backend can be added behind the current aggregation boundary.
