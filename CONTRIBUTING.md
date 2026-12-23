# Contributing

## Local development

1. Fork the repository.
2. Create a feature branch.
3. Install dependencies.
4. Run the relevant validation commands for the area you changed.
5. Keep commits small and meaningful.

## Code standards

- Prefer explicit types and small, testable modules.
- Keep business logic in backend services rather than in client code.
- Do not bypass tenant checks or approval gates.
- Keep authentication, tenant resolution, and role permissions centralized in the identity dependencies. `X-Tenant-ID` and `X-Actor-ID` are development/test compatibility selectors only and must never establish production identity.
- Treat the backend as authoritative for every permission; client-side role checks are only presentation.
- Do not commit secrets or local environment files.
- Prefer readable domain boundaries and clear naming.

## Validation

- Backend: run unit and API tests
- Frontend: run lint and typecheck
- Security: validate tenant isolation and approval boundaries
- Documentation: update docs when behaviour changes
- For identity changes, test session expiry/revocation, cookie and CSRF behavior, production rejection of identity headers, tenant scoping, and safe auth responses.
- For schema changes, add an additive Alembic migration and validate upgrade/downgrade/re-upgrade; run against PostgreSQL when available rather than treating SQLite as proof of PostgreSQL behavior.

## Pull requests

Each pull request should explain:

- what changed
- why it changed
- any migration or config impacts
- validation performed

## Commit conventions

Suggested prefixes:

- feat:
- fix:
- test:
- docs:
- chore:
- refactor:
