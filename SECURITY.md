# Security Model

## Scope

AtlasOps is designed for operational SaaS use and assumes a production environment with authenticated users, tenant boundaries, and potentially sensitive business data.

## Core controls

- Authentication is enforced on all protected endpoints.
- Tenant identity is resolved server-side from the authenticated session.
- All tenant-owned resources are filtered by tenant before data is returned or mutated.
- Role-based permissions are checked on the backend before business actions.
- AI outputs are validated before becoming business actions.
- Human approval gates are mandatory for consequential operations.
- Audit logs are append-only and cannot be altered by ordinary users.

## Required safeguards

- Never log API keys, passwords, tokens, or secret values.
- Use environment variables or a secret manager abstraction for credentials.
- Enable secure headers and explicit CORS configuration in production.
- Rate-limit high-risk endpoints and apply request-id tracing.
- Keep stack traces and raw errors out of user-facing responses.

## Security review checklist

Before deployment, verify:

- unauthenticated users are blocked
- cross-tenant access is rejected
- viewer permissions cannot modify workflows
- approval workflows enforce separation of duties
- AI schema validation fails closed
- failed executions remain visible and do not appear successful

## Reporting vulnerabilities

Please report suspected vulnerabilities privately to the maintainers. Do not disclose issues publicly until the project has had a chance to address them.
