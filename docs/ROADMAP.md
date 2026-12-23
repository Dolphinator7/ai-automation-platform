# AtlasOps roadmap

| Phase | Name | Status |
|---|---|---|
| Phase 1 | Foundation | COMPLETE |
| Phase 2 | Workflow Engine | COMPLETE |
| Phase 3A | Webhook Trigger | COMPLETE |
| Phase 3B | Action Engine | COMPLETE |
| Phase 3C.1 | Durable Execution | COMPLETE |
| Phase 3C.2 | Credentials + Publishing | COMPLETE |
| Phase 3D | Integration Platform | COMPLETE |
| Phase 4.1 | AI Provider Abstraction | COMPLETE |
| Phase 4.2 | Structured AI Actions | COMPLETE |
| Phase 4.3 | Human Approval Gates | COMPLETE |
| Phase 4.4 | AI Evaluation | COMPLETE |
| Phase 5 | Production Observability | COMPLETE |
| Phase 6.1 | Authentication and Authorisation | COMPLETE |
| Phase 6.2 | Production data-store/container validation | IN PROGRESS |
| Phase 6.3 | Production-grade shared rate limiting | IN PROGRESS |
| Phase 6.4 | Shared infrastructure and production acceptance | IN PROGRESS |
| Phase 6 | Enterprise Platform | IN PROGRESS |

## Phase 3D scope

Phase 3D adds a provider-neutral integration registry and tenant-owned connections that reference the existing encrypted credential records. Slack is the first executable integration. Google Sheets, HubSpot, Gmail, and Salesforce are catalog entries only until their provider implementations are built.

Webhook, manual, and schedule triggers submit published workflow versions to the existing durable execution queue. A separately run scheduler process discovers due published schedules and enqueues work; it never runs workflow steps itself. Integration and trigger audit events reuse the existing audit and execution event tables.

Most application tests use SQLite and mocked HTTP transports. The full Alembic chain has also been validated against an isolated temporary PostgreSQL 17 cluster; Docker deployment validation remains outstanding.

Phase 4.1 and 4.2 add an AI provider interface/registry and structured classify/extract actions. OpenAI-compatible chat completions are the initial adapter; Gemini, Anthropic, and local providers are extension options, not currently implemented. No AI-specific database migration was required because existing step JSON columns store validated results and safe metadata.

Phase 4.3 adds deterministic, version-pinned approval gates to the existing worker engine. Phase 4.4 adds immutable evaluation datasets, classification/extraction metrics, quality gates, and tenant-scoped evaluation APIs/UI. The evaluation worker shares the existing worker process and does not create a second workflow engine or thread pool.
# Phase 4.3 — Human approval gates

Implemented: deterministic per-step approval policy, durable queue pause/resume, tenant-scoped approval records and API, expiry/rejection/cancellation handling, and review UI.

## Phase 6.1 — Authentication and authorisation

Implemented: local password-based authentication, opaque revocable sessions, active tenant memberships, a central role/permission map, CSRF protection for browser session mutations, organisation/member management, and production rejection of legacy identity headers. `APP_ENV=production` forces production authentication mode and secure session cookies. Development/test identity headers are compatibility selectors only.

The regular test suite uses SQLite. The full PostgreSQL 17 migration cycle, existing-user membership backfill, selected queue/approval/integration/evaluation tests, and production-mode API/readiness/auth smoke checks passed against disposable local clusters. Production configuration now fails closed unless the PostgreSQL URL selects `sslmode=verify-full` and a readable provider CA certificate is configured; a real TLS database handshake remains untested. Docker/Compose and live TLS/reverse-proxy validation remain outstanding because the local environment has no Docker daemon or TLS proxy tooling.

## Phase 6.2 validation update — 2026-10-10

The complete API suite passed (**186 passed**, one existing Starlette/AnyIO deprecation warning); frontend lint, typecheck, and production build passed; and `git diff --check` passed. An isolated PostgreSQL 17 instance passed a fresh-database Alembic cycle (`upgrade head`, `downgrade base`, `upgrade head`) and API smoke checks for authentication/session revocation, CSRF rejection, tenant isolation, and a queued transform workflow completed by a newly instantiated worker. Readiness reported degraded before the worker heartbeat and ready afterward. This does not establish container health or a real process-restart test. The transform workflow predates the current validation contract: generic non-action step types are now rejected, so this historical workflow result is not evidence that such a workflow is currently supported.

Static Compose review found that production `Settings.from_env()` requires `CORS_ORIGINS` in every process, while the worker and scheduler did not receive it. Compose now passes the same required setting to API, worker, and scheduler, with a regression test. Docker/Compose, a provider-specific PostgreSQL TLS endpoint/CA, and local HTTPS proxy/certificate tooling are unavailable here. Container builds/runtime, deployed queue-recovery, real PostgreSQL TLS, HTTPS ingress, and live shared-rate-limit acceptance remain outstanding; Phase 6.2 stays IN PROGRESS.

## Phase 6.3 — Shared rate limiting

Implemented: atomic fixed-window counters through shared Redis, HMAC-obfuscated rate-limit keys, explicit trusted-proxy IP resolution, configurable policies for authentication, webhooks, workflow execution/AI, and evaluation operations, standard 429 metadata, and fail-closed 503/readiness behavior when the shared backend is unavailable. Production startup requires TLS Redis (`rediss://`) and a shared HMAC key; process-local memory is limited to non-production. The unused `slowapi` dependency was removed. Compose passes limiter settings only to the API and does not run or expose a Redis service; production must supply a private managed shared service.

Validation: the full backend suite passed (**198 passed**, one existing deprecation warning); frontend lint, typecheck, and production build passed. A fresh PostgreSQL 17 database passed `upgrade head`, `downgrade base`, then `upgrade head`; the isolated server was stopped after validation. `git diff --check` passed before the final documentation/status edits and is rerun for the final tree. Tests use fake Redis stores and do not prove live Redis/Lua behavior, cross-process sharing, or an actual Redis TLS handshake. Docker/Compose, Redis, a configured managed PostgreSQL TLS endpoint, and HTTPS ingress are unavailable in this workspace. Phase 6.3 remains IN PROGRESS until shared Redis and ingress acceptance checks pass; Phase 6.2 remains IN PROGRESS as well.

## Phase 6.4 — Shared infrastructure and production acceptance

Current acceptance check (2026-10-10): no authorized staging Redis configuration/endpoint was supplied or present in the process environment; no Redis executable/service or Docker-compatible runtime is available. No live Redis TLS, invalid certificate/hostname, Lua, concurrency, cross-process sharing, restart persistence, or outage/recovery test ran. Fake Redis tests are unit/API-level evidence only. The backend suite passed (**198 passed**, one existing deprecation warning); frontend lint, typecheck, and production build passed; `git diff --check` passed. Compose was only parsed/static-checked, and the isolated PostgreSQL 17 migration cycle used no TLS. Managed PostgreSQL TLS and HTTPS ingress also remain untested. Phases 6.2, 6.3, and 6.4 remain IN PROGRESS until authorized staging acceptance is complete.

Subsequent local isolated Redis acceptance (reported from the earlier harness run, not independently re-run in this audit) passed trusted test-CA/hostname verification and rejected invalid-CA/hostname-mismatch connections. Two independent API processes shared the budget (8 admitted, 1 denied); a concurrent run admitted 8 of 16 requests; rate-limit state persisted through an API restart; and isolated Redis outage/readiness degradation and recovery passed. The report states that the disposable Redis instance used port 16379, preserved the existing port 6379 service, and removed its temporary files. This local evidence does not establish managed Redis deployment properties, PostgreSQL TLS, HTTPS ingress, containers, or deployed end-to-end behavior; Phases 6.2, 6.3, and 6.4 remain IN PROGRESS.

## Recommended next phase

Finish Phases 6.2–6.4 in an authorized staging environment on a Docker-capable host: validate the Compose deployment and worker recovery, connect all API replicas to one TLS-verified Redis test service and exercise shared limits/failure behavior, verify managed PostgreSQL `sslmode=verify-full` with its provider CA, and test HTTPS ingress, secure cookies, trusted forwarding, and CORS. Alert delivery, account recovery/provisioning, and key-rotation operations remain later operational hardening. Do not begin Phase 7 or expose development identity selectors in production.
