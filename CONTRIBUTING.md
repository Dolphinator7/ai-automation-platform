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
- Do not commit secrets or local environment files.
- Prefer readable domain boundaries and clear naming.

## Validation

- Backend: run unit and API tests
- Frontend: run lint and typecheck
- Security: validate tenant isolation and approval boundaries
- Documentation: update docs when behaviour changes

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
