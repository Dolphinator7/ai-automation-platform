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
Workflow Engine
  ↓
PostgreSQL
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

1. Multi-tenant by design, with tenant identity derived from the authenticated session.
2. Deterministic automation for business rules, AI only for advisory use cases.
3. Safe automation requiring explicit review for consequential outcomes.
4. Rich execution metadata so every action is traceable from request to outcome.
5. Shared domain contracts in packages shared across web and API.

## Suggested runtime components

### Web application

The Next.js app hosts the SaaS dashboard, workflow management screens, approvals, integrations, and landing page.

### API layer

The FastAPI API exposes versioned endpoints under `/api/v1`, enforces authentication and session-bound tenant resolution, and coordinates domain services.

### Data layer

PostgreSQL stores tenants, workflows, execution records, approvals, AI decisions, integrations, and audit trails, with UUIDs and indexes for common access paths.

### Workflow engine

The workflow engine runs deterministic actions and AI-assisted steps, tracks execution states, and handles retries and failures.

### AI layer

AI provider adapters are in a dedicated boundary. Business logic consumes a provider abstraction rather than provider-specific APIs.

### Integration layer

Webhook, HTTP, CRM, email, and notification adapters remain isolated behind a provider contract and configuration model.

## Data domains

- Tenant
- User
- Role
- Workflow
- WorkflowVersion
- WorkflowExecution
- WorkflowStepExecution
- Approval
- AIExecution
- Integration
- AuditLog

## Security model

- No tenant IDs accepted from the browser without server-side validation.
- Secrets are stored via environment variables or a secret store abstraction.
- Audit logs are append-only and not modifiable by ordinary users.
- AI outputs are validated before they can affect consequential actions.

## Observability model

Each request includes a request ID. Each workflow execution includes an execution ID. The logging system traces request → workflow → execution → step → AI operation → approval → final action.

## Deployment model

The project is prepared for containerised deployment with Docker Compose for local development and Dockerfiles for each service. Production deployment can be layered on top of cloud-managed PostgreSQL, the web app, and the API service.
