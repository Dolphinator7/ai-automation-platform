# Deployment Guide

## Local development

Compose requires `APP_ENV` to be explicitly configured. The example environment selects `development`, which enables the legacy development identity-header path and must be used only for local development. The API host port is bound to loopback (`127.0.0.1:8000`) so it is not directly reachable from other machines.

Use Docker Compose to start PostgreSQL, the API, a separate database-backed worker, and the web app. The API container applies Alembic migrations before serving; the worker waits for API health before polling jobs.

```bash
docker compose up --build
```

For direct Python development, run commands from the repository root:

```bash
source .venv/bin/activate  # Windows PowerShell: .\.venv\Scripts\Activate.ps1
cd apps/api
alembic upgrade head
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000 --no-proxy-headers
```

The direct-run commands are alternatives to the Compose quickstart above, not additional services to run alongside the Compose API/worker/web stack. Supply the same process-scoped `DATABASE_URL` and other required settings to the API and worker. The direct API command reads configuration from its process environment; it does not automatically load `.env` files. The root `.env` is used by Docker Compose for interpolation, but `npm run dev:api` and direct `uvicorn` invocations do not source it. Do not add dotenv auto-loading to the application just to inject local secrets. Prefer the approved secret manager to populate the API process environment. For an interactive local Windows session when no secret-manager launcher is available, prompt for the two Redis values as secure input and keep them only in the current PowerShell process and its API child process:

The hidden Redis prompts below supply only `RATE_LIMIT_REDIS_URL` and `RATE_LIMIT_KEY_SECRET`; they do not replace staging/production prerequisites such as a configured PostgreSQL URL with verified TLS, readable database CA, HTTPS CORS origins, and a credential-encryption key ring.

```powershell
function Read-SecretText([string]$Prompt) {
    $secureValue = Read-Host $Prompt -AsSecureString
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureValue)
    try {
        [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    }
    finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
        $secureValue.Dispose()
    }
}

$names = @("RATE_LIMIT_REDIS_URL", "RATE_LIMIT_KEY_SECRET", "APP_ENV", "AUTH_MODE")
$previous = @{}
foreach ($name in $names) {
    $previous[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
}
try {
    $env:RATE_LIMIT_REDIS_URL = Read-SecretText "Staging TLS Redis URL"
    $env:RATE_LIMIT_KEY_SECRET = Read-SecretText "Rate-limit HMAC key"
    $env:APP_ENV = "staging"
    $env:AUTH_MODE = "staging"
    Set-Location apps/api
    uvicorn app.main:app --reload --host 127.0.0.1 --port 8000 --no-proxy-headers
}
finally {
    foreach ($name in $names) {
        if ($null -eq $previous[$name]) {
            Remove-Item "Env:$name" -ErrorAction SilentlyContinue
        }
        else {
            [Environment]::SetEnvironmentVariable($name, $previous[$name], "Process")
        }
    }
}
```

Enter secrets only at the hidden prompts; do not paste them into the script, command line, `.env.example`, source control, or diagnostic output. This makes the values available to the API process without persisting them as user/machine environment variables, but process environments can be inspected by sufficiently privileged local processes. Use only on a trusted machine and only with an authorized disposable staging service/database. Staging configuration must use `rediss://` and a key of at least 32 bytes; the application enforces TLS certificate-chain and hostname verification and rejects URL options that disable either. Stop if startup validation fails.

When running the API and worker directly, in a second terminal with the same environment and Python virtual environment, run:

```bash
python -m app.worker
```

Run the scheduler only when schedule triggers are required, in a separate terminal with the same database environment and `python -m app.triggers.scheduler`. It only discovers due schedules and enqueues work; it does not run workflow steps. Configure its polling interval with `ATLASOPS_SCHEDULER_POLL_SECONDS`. Run one scheduler replica unless leader election or a distributed scheduling lock is added; database idempotency prevents duplicate occurrences, but multiple pollers add load.

Run the web app with `npm run dev:web`; configure `NEXT_PUBLIC_API_BASE_URL` to the API URL and use `NEXT_PUBLIC_TENANT_ID` only as a development selector. Worker controls are `ATLASOPS_WORKER_ID`, `ATLASOPS_WORKER_POLL_SECONDS`, `ATLASOPS_WORKER_LEASE_SECONDS`, `ATLASOPS_WORKER_MAX_ATTEMPTS`, `ATLASOPS_WORKER_RETRY_BASE_SECONDS`, and `ATLASOPS_WORKER_RETRY_MAX_SECONDS`.

Phase 6.1 authentication uses the local account/password provider and database-backed opaque sessions. `APP_ENV=staging` forces at least `AUTH_MODE=staging` even if a weaker `AUTH_MODE` is supplied; `APP_ENV=production` forces `AUTH_MODE=production`. Both secure modes force `AUTH_COOKIE_SECURE=true` and require PostgreSQL with `sslmode=verify-full`, a readable provider CA certificate, approved HTTPS `CORS_ORIGINS`, a valid Fernet key ring, and TLS Redis with a shared key. Development identity headers are not staging/production authentication. Keep `AUTH_REGISTRATION_ENABLED=false` for managed production deployments unless public self-registration is an intentional product decision. Session cookies are `HttpOnly`, `SameSite=Lax`; staging and production must be served over HTTPS. Browser mutations require the CSRF cookie/header pair.

The current durable queue stores jobs in PostgreSQL and requires no broker. It is the local implementation, not a substitute for a managed production broker at high throughput. `JobQueue` is the replacement boundary for a future Redis, SQS, RabbitMQ, Kafka, Celery, Dramatiq, or Arq adapter.

## Shared API rate limiting

Sensitive API operations use atomic fixed-window counters in a shared Redis-compatible backend. Every API replica must use the same `RATE_LIMIT_REDIS_URL` and `RATE_LIMIT_KEY_SECRET`; counters therefore survive API process restarts and are shared across replicas. Staging and production startup require a `rediss://` URL and a high-entropy HMAC key secret of at least 32 bytes. Redis TLS certificate-chain and hostname verification are enabled, and URL query options that disable either check are rejected. The Redis URL and HMAC secret belong in the API's secret manager/environment only, not in source control, browser variables, worker/scheduler configuration, or logs. The base Compose file intentionally has no Redis service: production should use an appropriately secured, private, monitored managed Redis deployment rather than treating a single local container as highly available.

The configurable defaults in `.env.example` and Compose are:

| Category | Default | Key scope |
|---|---:|---|
| Registration | 5 / hour | Trusted client IP |
| Login | 10 / minute | Trusted client IP |
| `/auth/me` | 60 / minute | Authenticated tenant and user |
| Logout | 60 / minute | Trusted client IP, so logout remains available for invalid/expired sessions |
| Webhook intake | 60 / minute | Both client-wide and client-plus-workflow |
| Workflow execution, manual trigger, and execution retry | 30 / minute | Authenticated tenant and user |
| AI workflow execution/trigger/retry | 5 / minute | Additional aggregate budget per authenticated tenant and user |
| AI webhook intake | 5 / minute | Additional aggregate budget per trusted client IP |
| Evaluation dataset writes and evaluation runs | 3 / hour | Authenticated tenant and user |

The values can be changed through the corresponding `RATE_LIMIT_<CATEGORY>_LIMIT` and `RATE_LIMIT_<CATEGORY>_WINDOW_SECONDS` variables. Webhook attempts are counted before workflow/signature handling, including invalid signatures and unknown workflow IDs; rate limiting is independent of webhook idempotency. Redis keys contain only a category and an HMAC of identity/resource material, not raw IP addresses, tenant/user IDs, emails, session tokens, or webhook secrets.

The API returns `429` with `Retry-After` and `RateLimit-Limit`, `RateLimit-Remaining`, and `RateLimit-Reset` metadata when a policy is exceeded. If Redis cannot be reached, a protected request fails closed with a generic `503` and `Retry-After`; production never falls back to a per-process limiter. `/health` remains a liveness check, while readiness is degraded until the shared limiter and other critical components are healthy. Monitor limiter health and 503/429 rates without recording keys, Redis URLs, credentials, or request bodies. Use a private TLS endpoint, least-privilege Redis ACL, capacity/availability monitoring, and an eviction/persistence/failover policy appropriate to short-lived counters; Redis loss/failover can reset counters, so confirm the managed service's guarantees rather than assuming application-level persistence.

`FORWARDED_ALLOW_IPS` is an explicit comma-separated list of trusted proxy IPs/CIDRs used by the limiter. The API container disables Uvicorn's automatic proxy-header rewriting and resolves `X-Forwarded-For` itself only when the direct TCP peer is in that allowlist, peeling configured proxy hops from right to left. Leave the value empty if no forwarded client IP should be trusted. Configure ingress to overwrite client-supplied forwarding headers and list only the actual proxy addresses; staging/production reject `*` and universal `0.0.0.0/0` or `::/0` ranges. Direct/untrusted requests use their TCP peer address.

Set `ATLASOPS_LOG_FORMAT=json` for structured JSON logs (`human` enables readable local output). `ATLASOPS_WORKER_HEARTBEAT_SECONDS` defaults to 30 seconds and `ATLASOPS_WORKER_STALE_SECONDS` to 120 seconds. Heartbeats use one row per worker and are refreshed periodically or while a leased job is active. `ATLASOPS_ERROR_RETENTION_DAYS` defaults to 90; run `python scripts/prune_observability.py` from `apps/api` for deliberate error-event cleanup. This command does not delete workflow execution, step, or audit history. Configure production retention/backup policy for those domain records separately.

## Environment variables

Maintain configuration in `.env` based on `.env.example` and store secrets outside the repository. A non-production API without `DATABASE_URL` falls back to a local SQLite file; Docker Compose requires explicit `POSTGRES_PASSWORD` and `DATABASE_URL` values and has no built-in database password fallback. For local Compose development, `DATABASE_URL` may address the `postgres` service with credentials matching `POSTGRES_USER`/`POSTGRES_PASSWORD`; URL-encode reserved characters in the URL password. Production does not permit plaintext or opportunistic PostgreSQL transport: set `sslmode=verify-full` in the PostgreSQL URL and configure `DATABASE_SSL_ROOT_CERT` to an absolute, readable CA file. The CA must be mounted read-only at that path in the API, worker, and scheduler containers; the base Compose file forwards the path but deliberately does not invent or bundle a provider certificate. Alternatively, specify `sslrootcert` in the URL, but not both locations. Choose the CA from the selected managed PostgreSQL provider and keep it out of source control. Startup fails if TLS verification or the CA file is missing or invalid. Production API startup also requires valid HTTPS CORS origins and the credential key ring.

The base Compose file is intended for local development and isolated validation, not as a complete production deployment: its PostgreSQL service is not configured with server-side TLS and it does not include a public TLS reverse proxy. Use managed PostgreSQL with the provider CA and a separately configured ingress in staging and production. For parallel local checks, use a unique Compose project name; container names and volumes are project-scoped, and `POSTGRES_HOST_PORT`, `API_HOST_PORT`, and `WEB_HOST_PORT` can override loopback host ports. API, worker, and scheduler receive the same `CORS_ORIGINS`, database URL, and CA-path settings. API startup applies migrations before opening its listener; worker and scheduler wait for the API container's `/health` liveness check, while `/ready` separately checks database, queue, worker, and the required staging/production rate-limit backend. The scheduler has no dedicated health endpoint; monitor its process and logs.

Run the configuration-only staging preflight from the repository root after approved environment injection:

```powershell
python .\scripts\staging_preflight.py
```

It validates staging mode, PostgreSQL full TLS/CA configuration, HTTPS CORS, credential encryption, and shared TLS Redis configuration without printing validation output or secret values. It does not open database/Redis connections or prove service reachability; use [the staging acceptance checklist](STAGING_ACCEPTANCE.md) for deployment verification.

Run schema changes as a controlled release step against the intended database before rolling out API/worker code. The API image also runs `alembic upgrade head` at startup; this is convenient for a single deployment but does not replace a coordinated migration/backup procedure when multiple API replicas start together. Take and verify provider-managed backups before production migrations. Never use downgrade/reset commands on a production database as a recovery shortcut; restore from a verified backup or apply a reviewed forward migration.

Set `CREDENTIAL_ENCRYPTION_KEYS` before creating credentials. It is a comma-separated Fernet key ring; the first key encrypts new material. Generate a key locally with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` and keep the value in a local secret manager or ignored `.env`, never in source control or a `NEXT_PUBLIC_*` variable. Keep old decryption keys configured during a rotation, rewrap stored credentials per tenant with `CredentialService.rewrap_tenant_credentials`, then remove old keys only after backups and ciphertext have been rotated.

AI actions require server-side `AI_PROVIDER`, `AI_MODEL`, `OPENAI_API_KEY`, and optionally `AI_BASE_URL`, `ATLASOPS_AI_TIMEOUT_SECONDS` (maximum 60), and `ATLASOPS_AI_RETRY_COUNT` (maximum 3). Configure the key only for API/worker services through a secret manager or protected environment. The OpenAI-compatible adapter requires an HTTPS endpoint. An absent key causes AI actions to fail safely; non-AI actions continue normally.

## Production guidance

Set `APP_ENV=production` explicitly in the deployment environment; do not use the development value from `.env.example`. Keep the API port private: the default Compose binding is loopback-only, suitable for a same-host reverse proxy. If a proxy reaches the API over the Compose network, omit the host port mapping. The browser-facing `API_URL` must still resolve to an endpoint reachable by the browser, typically the reverse proxy.

### TLS and reverse-proxy boundary

```text
Internet
   |
TLS termination / reverse proxy
   |
Web application
   |
API
   |
PostgreSQL
```

- Terminate TLS at the reverse proxy and redirect HTTP to HTTPS there. The API sets `Secure` session cookies in production, so browsers must use HTTPS.
- The Compose web, API, and PostgreSQL host ports bind to loopback by default. Publish them only behind an intentionally configured proxy; PostgreSQL is isolated to the backend service network and its host binding can be omitted.
- The browser-facing `API_URL` must be an HTTPS URL reachable by browsers in production. Compose passes public `NEXT_PUBLIC_*` configuration as build arguments because Next.js embeds those values into browser bundles at build time; the web image rejects a production build with a non-HTTPS API URL.
- Set `CORS_ORIGINS` to the exact HTTPS browser origin(s). Wildcard origins are not accepted by the production configuration.
- `FORWARDED_ALLOW_IPS` controls which direct proxy peers the application trusts when deriving a client IP for rate limiting; the API container runs Uvicorn with proxy-header rewriting disabled. Set it only to actual proxy IPs/CIDRs; never use `*`. Configure the proxy to overwrite forwarded headers rather than append untrusted client input. AtlasOps tenant and actor identity is derived from sessions and memberships, never from forwarded headers. Direct or untrusted peers cannot select a rate-limit identity with `X-Forwarded-For`.

- Use managed PostgreSQL.
- Enable TLS and secure secret storage.
- Set `APP_ENV=production`, configure trusted `CORS_ORIGINS`, and use HTTPS so session cookies marked `Secure` can be sent.
- Keep `AUTH_REGISTRATION_ENABLED=false` for managed deployments unless public registration is deliberately enabled.
- Restrict CORS to trusted origins.
- Run the API behind a reverse proxy or ingress.
- Use separate environment configuration for staging and production.
- Run database migrations before deploying application code that relies on schema changes.
- Run at least one worker process independently from the API; scale worker replicas according to queue depth and action concurrency limits.
- Run the scheduler independently from API and worker processes. Alert on scheduler liveness and queued-job age; schedule occurrences outside the bounded grace window are skipped.
- Use PostgreSQL 15 or newer for the intended deployment and run the additive Alembic migrations before API, worker, and scheduler rollout. Production configuration requires `sslmode=verify-full` and an explicit, readable CA file supplied by the selected provider; the same CA configuration is passed to API, worker, scheduler, and Alembic. The full migration chain and queue locking/lease/retry/cancellation behavior were validated against an isolated temporary PostgreSQL 17 cluster, but a TLS PostgreSQL handshake has not been tested here. SQLite remains in use for the regular test suite. Docker Compose and live TLS/reverse-proxy deployment have not been validated in this workspace.
- Keep worker leases longer than normal actions and monitor stale-job/retry events. Remote side effects have at-least-once semantics if a worker is interrupted after the remote action but before its result commits.
- Apply database backups, network egress controls, and an explicit job retention policy before production use.
- The existing worker also processes queued AI evaluations when no workflow job is ready. Evaluation concurrency is bounded by worker replica count and each run is sequential, with at most 20 cases; scale replicas with provider rate limits in mind. Monitor queued-run age and evaluation failure/latency metadata.
- `AI_PROVIDER=DEMO` is an opt-in development/test-only evaluation provider. It is explicitly rejected when `APP_ENV` is not development, dev, or test. Keep production configuration on a real configured provider; never use demonstration scores as model-release evidence.
- Apply migration `20261008_ai_evaluations` before API and worker deployment. Dataset inputs and expected outputs are tenant data; use synthetic or approved samples, common-secret scanning is pattern-based, and retention/erasure policy must be set operationally.
- Source the credential encryption key ring from a managed KMS/secret manager and restrict access to API/worker identities. The application currently provides authenticated encryption and a rewrap service, but not automatic KMS integration, key custody, or a fleet-wide rotation orchestrator.
- The API now enforces the shared Redis-backed policies above for authentication, public webhooks, workflow execution/trigger/retry, AI workflows, and evaluation writes/runs. The old unused `slowapi` dependency was removed. Non-production without Redis uses a process-local backend only; that mode is not distributed and must not be used for production or multi-replica protection. Production requires shared TLS Redis and fails closed on backend errors. Complete the live shared-Redis and ingress acceptance checks before public exposure.
- `X-Tenant-ID` and `X-Actor-ID` are compatibility selectors only when both `APP_ENV` and `AUTH_MODE` are `development` or `test`. Staging and production resolve tenant context from authenticated sessions and active memberships; `APP_ENV=production` forces production auth even if `AUTH_MODE=development` is supplied.

### Phase 6.2 validation status — 2026-10-10

The historical local checks passed the complete API suite (186 tests after adding a Compose environment regression test), frontend lint/typecheck/production build, and `git diff --check`. An isolated PostgreSQL 17 cluster passed fresh-database `upgrade head`, `downgrade base`, and `upgrade head`. API smoke checks passed for health, database connectivity, registration/session, login, logout/revocation, unauthenticated access denial, CSRF denial, and cross-tenant denial. A queued transform workflow was consumed by a newly instantiated worker and completed; readiness was degraded before a worker heartbeat and ready after it. That transform behavior predates the current validation contract and is not valid evidence for supported workflow execution: legacy generic steps are now rejected. This did not test a container or process restart.

Docker/Compose, a configured managed PostgreSQL provider/CA, and local HTTPS reverse-proxy/certificate tooling were unavailable. Therefore image builds, service networking/health, deployed queue recovery, a provider TLS handshake, and HTTPS cookie/forwarded-header behavior remain untested. The Redis-backed API limiter is implemented, but its live shared-store and ingress acceptance checks remain outstanding. Phase 6.2 remains in progress until these external deployment checks pass.

### Phase 6.3 validation status — 2026-10-10

The Redis-backed limiter, endpoint dependencies, configuration validation, safe proxy resolution, generic failure behavior, and deployment settings are implemented. The complete backend suite passed (**198 passed**, one existing Starlette/AnyIO deprecation warning); frontend lint, typecheck, and production build passed; `git diff --check` passed. Deterministic tests cover route enforcement, 429 metadata, shared counters across limiter instances using fake shared stores, policy isolation, forwarded-header spoofing, HMAC key/log redaction, and fail-closed backend errors/readiness.

No Redis server/client, Docker CLI/runtime, or Compose executable is available here. The Redis client/TLS options and route behavior were tested with fakes; no real Redis server, Lua execution, cross-process sharing, or Redis TLS handshake was exercised. PostgreSQL 17 binaries were used to start an isolated disposable cluster; a fresh-database `upgrade head`, `downgrade base`, `upgrade head` cycle passed and the cluster was stopped afterward. This did not exercise production PostgreSQL TLS. No managed PostgreSQL endpoint/CA or HTTPS ingress/certificate tooling is configured, so provider TLS and live HTTPS/reverse-proxy behavior remain untested. Phase 6.2 and Phase 6.3 remain IN PROGRESS.

### Phase 6.4 infrastructure acceptance status — 2026-10-10

The backend suite passed (**198 passed**, one existing Starlette/AnyIO deprecation warning); frontend lint, typecheck, and production build passed. Compose YAML was parsed and statically checked: the expected API/web/PostgreSQL/worker/scheduler services are present, there is no bundled Redis service, Redis settings are passed only to the API, and API/web/PostgreSQL host port mappings bind to loopback. These checks do not verify image builds, container health, service DNS/networking, migrations inside containers, process restarts, or deployment secret injection.

No Docker-compatible runtime, Compose executable, Redis service/client, managed PostgreSQL TLS endpoint/CA, or HTTPS ingress tooling was available. No real Redis TLS/Lua/concurrent/cross-process/restart/outage integration or deployed/staging end-to-end test ran. The isolated PostgreSQL 17 migration cycle is real local database integration, but used no TLS. Phase 6.2, 6.3, and 6.4 remain IN PROGRESS; see the earlier Phase 6.3 policy and configuration details above.

### Phase 6.4A live Redis acceptance — 2026-10-10

No authorized staging Redis configuration or endpoint was supplied or present in the process environment; no endpoint or credential was attempted. This workspace has no Redis executable/service or Docker-compatible runtime. Accordingly, this phase did not establish a TLS connection, test certificate/hostname rejection against a server, execute the Lua limiter against Redis, or test concurrent/cross-process sharing, API restart persistence, or live backend outage/recovery. Existing fake-backend tests are automated unit/API tests, not live Redis integration evidence.

For this check, `pytest apps/api/tests -q` passed (**198 passed**, one existing Starlette/AnyIO deprecation warning); `npm run lint`, `npm run typecheck`, `npm run build`, and `git diff --check` passed. The first typecheck overlapped the production build and briefly encountered missing generated `.next/types`; rerunning it after the build completed passed. Phase 6.4 remains IN PROGRESS pending authorized live Redis TLS integration.

### Subsequent local isolated Redis acceptance — reported result

The later disposable harness report records a TLS-only Redis instance on port `16379`, isolated from the existing service on port `6379`. The Windows API Python environment connected with a temporary trusted test CA and hostname verification enabled; deliberately untrusted-CA and mismatched-hostname attempts were rejected. Two independent API processes shared one rate-limit budget (8 admitted, 1 denied), a concurrent boundary run admitted 8 of 16 requests, and the shared bucket persisted across an API-process restart. Interrupting only the disposable Redis instance produced fail-closed protected-request behavior and degraded readiness; readiness and rate limiting recovered after Redis was restored. The report also states that the port `6379` service was preserved and harness-owned temporary files were removed.

This is reported local isolated acceptance evidence and was not independently re-run during the current audit. It supersedes the 2026-10-10 statement only for the specific local disposable-Redis checks above; that dated entry is retained as the historical result at that time. It does not establish managed staging/production Redis ACLs, availability, capacity, persistence/failover, or operational alerting, nor managed PostgreSQL TLS, HTTPS ingress, container deployment, or deployed end-to-end acceptance. Phases 6.2, 6.3, and 6.4 remain IN PROGRESS until those deployment checks pass. pending authorized live Redis TLS integration.

On a Docker-capable Windows host, the following creates an isolated development-only Compose project with disposable credentials and project-scoped data. Choose unused loopback ports before running; do not substitute production credentials or reuse an existing project name.

```powershell
$ErrorActionPreference = "Stop"
$project = "atlasops-phase62-" + [guid]::NewGuid().ToString("N").Substring(0, 8)
$envFile = Join-Path $env:TEMP "$project.env"
$dbPassword = [guid]::NewGuid().ToString("N")
$ports = @(55439, 18000, 13000)
foreach ($port in $ports) {
    if (Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) {
        throw "Choose another unused port instead of $port."
    }
}
@"
APP_ENV=development
AUTH_REGISTRATION_ENABLED=true
POSTGRES_PASSWORD=$dbPassword
DATABASE_URL=postgresql+psycopg://postgres:$dbPassword@postgres:5432/atlasops
CORS_ORIGINS=http://127.0.0.1:13000
API_URL=http://127.0.0.1:18000
POSTGRES_HOST_PORT=55439
API_HOST_PORT=18000
WEB_HOST_PORT=13000
"@ | Set-Content -LiteralPath $envFile -Encoding ascii

docker compose --project-name $project --env-file $envFile up --detach --build
docker compose --project-name $project --env-file $envFile ps
Invoke-RestMethod http://127.0.0.1:18000/health
Invoke-WebRequest http://127.0.0.1:13000/ -UseBasicParsing
docker compose --project-name $project --env-file $envFile exec -T api alembic current

$ready = $null
for ($attempt = 0; $attempt -lt 45; $attempt++) {
    try { $ready = Invoke-RestMethod http://127.0.0.1:18000/ready } catch { $ready = $null }
    if ($ready -and $ready.status -eq "ready") { break }
    Start-Sleep -Seconds 2
}
if (-not $ready -or $ready.status -ne "ready") { throw "Compose services did not become ready." }
```

Use the UI or authenticated API to register a disposable user, create and publish a workflow with a registered action configured against an authorized staging endpoint, stop only this project's worker, submit a run and confirm it remains queued, then start the worker and confirm the action's expected result. Also verify CSRF rejection, cross-tenant denial, logout/revocation, and health/readiness. Inspect this project's logs locally for errors and secret leakage without copying credentials into shared logs. After capturing results, remove only the isolated project and its test volume:

```powershell
docker compose --project-name $project --env-file $envFile down --volumes --remove-orphans
Remove-Item -LiteralPath $envFile
```
