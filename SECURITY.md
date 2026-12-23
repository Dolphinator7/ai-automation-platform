# Security Model

## Scope

AtlasOps is designed for operational SaaS use and assumes a production environment with authenticated users, tenant boundaries, and potentially sensitive business data.

## Implemented controls

- Credential secret values are encrypted at rest with Fernet/MultiFernet; encryption keys are supplied through `CREDENTIAL_ENCRYPTION_KEYS` and are never stored in workflow or credential rows.
- Credential API reads return metadata only. Create and rotate responses do not return submitted secrets.
- Credential lookup, mutation, and usage tracking are tenant-scoped. Revoked credentials fail closed.
- HTTP action logs, execution metadata, usage records, audit metadata, and captured response bodies redact credential header values if a remote endpoint echoes them.
- Published workflow versions are immutable through the application service; edits are saved to a draft version and publish performs backend validation.
- Execution and credential audit events are append-only through the application API and contain allow-listed metadata.
- Integration connections reference credentials through tenant-scoped queries; cross-tenant/missing references return the same unavailable response. Integration configuration rejects secret-like keys, and health/error metadata excludes provider response bodies and credentials.
- Webhooks enforce JSON content type, a streamed 1 MiB body limit, tenant ownership, published state, optional timestamped HMAC validation, and idempotency for signed requests. Manual and scheduled submissions use the same tenant-scoped published workflow and durable execution boundary.
- Outbound HTTP actions reject non-public DNS results and pin the connection to the validated addresses, preventing a second DNS lookup from rebinding the target between validation and connection. The original hostname remains in use for HTTP Host and TLS certificate/hostname verification; redirects remain disabled.
- Execution history masks sensitive key names and bearer-token strings from returned step metadata and values.
- AI provider authentication comes only from server configuration; tenant credentials and integration connections are never passed to the AI service. AI prompts are not logged or stored as raw step input; only input length/field summaries, provider/model/prompt version, correlation, latency, attempt and token metadata are stored.
- AI input size and extraction-schema structure are bounded. Known credential patterns and secret-like context keys are rejected, and all provider output is validated against action-specific Pydantic contracts before entering workflow state. Invalid results fail the execution and stop later actions.

## Development boundary and production requirements

- Phase 6.1 provides local application authentication using password hashes, opaque revocable sessions, active tenant memberships, and a central role-to-permission map.
- Session tokens are random opaque values. Only their SHA-256 hashes are stored. Sessions expire and revocation is checked on every authenticated request. Session cookies are `HttpOnly`, `SameSite=Lax`, and `Secure` is forced when `APP_ENV=production`.
- Cookie-authenticated state-changing requests require a matching `atlas_csrf` cookie and `X-CSRF-Token` header. Signed webhook requests without a browser session use their separate HMAC verification path.
- `X-Tenant-ID` and `X-Actor-ID` are compatibility selectors only when both `APP_ENV` and `AUTH_MODE` are `development` or `test`. They are rejected in staging and production environments, even if `AUTH_MODE=development` is supplied.
- The `OWNER`, `ADMIN`, `MEMBER`, `OPERATOR`, `DEVELOPER`, and `VIEWER` permission map is enforced server-side. Only owners may assign, demote, or remove owners; final-owner removal is blocked. Organization membership and resource access must match an active membership. Frontend permission checks are presentation only.
- Local registration is enabled by default outside production; managed deployments should disable public registration with `AUTH_REGISTRATION_ENABLED=false` after provisioning access through an approved process.
- Production PostgreSQL configuration requires `sslmode=verify-full` and an explicit absolute, readable CA certificate supplied by the selected provider. `DATABASE_SSL_ROOT_CERT` is passed to the API, worker, scheduler, and Alembic; mount the CA read-only in each container. Provider-specific CA selection and an actual TLS database handshake remain deployment responsibilities.
- The API applies configurable fixed-window policies to registration/login, auth-session access, webhook intake, workflow execution/trigger/retry, AI workflows, and evaluation writes/runs. Staging and production require a shared `rediss://` backend, verified TLS, and a high-entropy shared HMAC key secret of at least 32 bytes. URL parameters that disable certificate or hostname verification are rejected. Counter keys HMAC identity/resource data; raw IPs, tenant/user identifiers, emails, tokens, and webhook secrets are not used as Redis keys. Rate-limit backend errors fail closed with generic `503` responses; readiness degrades, and staging/production never silently fall back to process-local counters. Non-production may use the explicitly local in-memory backend, which is not distributed and is not suitable for production/multiple replicas.
- Forwarded client IPs are trusted only when the direct TCP peer matches an explicitly configured `FORWARDED_ALLOW_IPS` IP/CIDR. The API container disables Uvicorn proxy rewriting and parses the forwarding chain itself. An ingress must overwrite client-supplied forwarding headers; never trust arbitrary `X-Forwarded-For` or use a wildcard/universal-CIDR proxy allowlist. Rate limiting is not a substitute for network-level ingress controls.
- Deterministic tests passed for route wiring, Redis-client TLS verification options, same-store limiter instances, proxy spoofing, response metadata, redacted keys/logging, and fail-closed errors. At that validation point, no managed Redis service, Docker/Compose deployment, managed PostgreSQL TLS endpoint, or HTTPS ingress was available. The full Alembic chain, existing-user membership backfill, and selected durable queue/approval/integration/evaluation tests were previously validated against an isolated temporary PostgreSQL 17 cluster. See the subsequent local isolated Redis acceptance report below; managed deployment acceptance remains open. These controls do not constitute a compliance certification or claim of enterprise compliance.
- Phase 6.4A live Redis acceptance (2026-10-10): no authorized staging Redis endpoint/configuration was available, and this host has no Redis service or Docker-compatible runtime. No real Redis TLS connection, invalid CA/hostname test, Lua execution, concurrency, cross-process sharing, process-restart persistence, or outage/recovery test ran. Fake Redis unit/API tests are not live integration evidence. The backend suite passed 198 tests; frontend lint, typecheck, production build, and `git diff --check` passed. The separate isolated PostgreSQL 17 migration cycle used no TLS. Keep Phases 6.2–6.4 open until authorized live Redis and deployment acceptance checks pass.
- Subsequent local isolated Redis acceptance (reported from the earlier harness run; not independently re-run in this audit): a disposable TLS Redis instance on port 16379 passed trusted test-CA and hostname verification, while invalid-CA and hostname-mismatch connections were rejected. Two API processes shared a rate-limit budget (8 admitted, 1 denied); a concurrent boundary check admitted 8 of 16 requests; a bucket persisted through an API restart; and isolated outage/readiness degradation and recovery checks passed. The report states the existing service on port 6379 was preserved and harness temporary files were removed. This local result is not managed staging/production acceptance and does not validate managed Redis availability/ACLs/capacity, PostgreSQL TLS, HTTPS ingress, containers, or deployed end-to-end behavior. Keep Phases 6.2–6.4 IN PROGRESS.
- Supply `CREDENTIAL_ENCRYPTION_KEYS` through a managed secret/KMS integration. Do not place production keys in source control, browser configuration, workflow definitions, CI logs, or ordinary environment dumps.
- For encryption key rotation, configure the new Fernet key first and old keys afterward, then invoke the controlled `CredentialService.rewrap_tenant_credentials` operation for each tenant. Retain old keys until all ciphertext has been rewrapped and backups have expired.
- Configure verified PostgreSQL TLS, HTTPS at the reverse proxy, CORS, a shared highly available TLS Redis backend, trusted proxy addresses, backups, key access auditing, network egress controls, and a retention policy before production. Confirm managed Redis ACLs, capacity, eviction, persistence/failover, alerting, and recovery behavior; local isolated Redis acceptance does not establish those production properties.
- These controls do not constitute a compliance certification or claim of enterprise compliance.

## Tenant controls

- Authenticated workflow, credential, integration, approval, evaluation, execution, and observability API operations derive tenant scope from the resolved active membership. Caller-provided organisation selectors are checked against that membership.
- Application credential/workflow audit rows are append-only through the current API surface; database administrators still control the underlying database.
- Signed webhooks are a deliberate machine-to-machine exception: the workflow determines the tenant scope and production execution requires the configured signature check.

## Required safeguards

- Never log API keys, passwords, tokens, or secret values.
- Use environment variables or a secret manager abstraction for credentials.
- Store credential identifiers in workflow definitions; resolve secret values through a tenant-scoped provider only while executing an action.
- Reject inline authorization, cookie, token, API-key, password, and secret headers in HTTP Request action definitions. Do not log request headers or credential values.
- Restrict HTTP Request URLs to HTTP(S), reject local/internal names and non-global IP resolutions, disable redirects, and bound request/response sizes and timeouts.
- Apply network-level egress controls in production as defense in depth. The HTTP action pins its connection to the addresses that passed public-address validation; do not treat this as a replacement for network policy.
- Enable secure headers and explicit CORS configuration in production.
- Keep the API limiter enabled for high-risk endpoints and apply request-id tracing. Alert on limiter backend unavailability and 503/429 rates without logging rate-limit keys, secrets, or sensitive request bodies.
- Keep stack traces and raw errors out of user-facing responses.
- Send only data approved for the configured AI provider. Pattern checks catch common credential formats but cannot identify every secret or personal data value; data governance and provider retention terms remain deployment responsibilities.
- AI results are suggestions/data for subsequent deterministic steps. The model cannot select action types, resolve credentials, call integrations, or execute HTTP requests.

## Security review checklist

Before deployment, verify:

- unauthenticated users are blocked
- cross-tenant access is rejected
- viewer permissions cannot modify workflows
- approval workflows enforce separation of duties
- AI schema validation fails closed
- failed executions remain visible and do not appear successful
- credential endpoints never return secret material
- encryption keys are available only to API/worker processes that require them

## Reporting vulnerabilities

Please report suspected vulnerabilities privately to the maintainers. Do not disclose issues publicly until the project has had a chance to address them.
# Approval security boundary

Only a tenant-scoped active member whose role grants `approvals.decide` may resolve a pending approval. The server verifies the approval, pinned workflow version, waiting execution/step, and durable job state. The UI is not authoritative. Audit metadata excludes action content and secrets; approval summaries use action-specific bounded safe summaries.

Approval mutations require authenticated production sessions and the `approvals.decide` permission. Only when both `APP_ENV` and `AUTH_MODE` are explicitly `development` or `test` may legacy identity headers be used for compatibility; they must never be treated as authentication. Approval detail may include bounded user-authored action content intended for review; treat it according to tenant data policy.

# Observability security

`X-Correlation-ID` accepts bounded safe characters; absent or invalid values are replaced with a generated ID and returned in the response header. `X-Tenant-ID` and `X-Actor-ID` are development/test selectors only when both `APP_ENV` and `AUTH_MODE` are development or test; they are rejected in staging and production. Structured logs emit allow-listed scalar context and safe event names; messages outside the static safe format are replaced. Error events store normalized categories, bounded codes, and generic messages rather than exception strings. Observability execution and error queries filter by the authenticated tenant membership. Error event retention is configurable and pruned only through the explicit maintenance command; workflow executions, step history, and audit records are never removed by that command.

## AI evaluation data

Datasets, versions, cases, runs, results, and gates are tenant-scoped at every read and write. Dataset inputs, expected outputs, and metadata are bounded JSON and checked for common credential patterns and secret-like field names. This pattern detection is not a substitute for data classification, DLP, or human review and cannot recognize every secret or personal data value. Store synthetic or otherwise approved evaluation samples only. Provider prompts and unrestricted raw provider responses are not persisted; only action-validated classification labels or extraction data and safe error/usage metadata are stored. The optional deterministic `DEMO` evaluation provider is restricted to development/test configuration and must not be enabled in production.
