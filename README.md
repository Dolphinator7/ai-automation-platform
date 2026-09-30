# AtlasOps

AtlasOps is a production-oriented AI automation control centre for operational teams that need deterministic workflow automation, AI-assisted decisions, human approval, and full observability.

## Product positioning

AtlasOps is designed for teams that want to automate repetitive operational work without surrendering control. It combines workflow orchestration, AI decision support, approval gates, integrations, and audit trails in a single SaaS-ready foundation.

## Core value

- AI-assisted triage, classification, summarisation, and recommendation
- Deterministic automation for standard business rules
- Human approval for consequential actions
- Multi-tenant architecture with secure isolation
- Workflow execution history, retries, and failure management
- Auditability for operational decisions and system actions

## Repository structure

```text
/
├── apps/
│   ├── web/
│   └── api/
├── packages/
│   ├── shared/
│   ├── config/
│   └── ui/
├── workflows/
├── docs/
├── infra/
├── scripts/
├── tests/
├── .github/
│   └── workflows/
├── .env.example
├── .gitignore
├── ARCHITECTURE.md
├── SECURITY.md
├── CONTRIBUTING.md
├── README.md
├── docker-compose.yml
├── LICENSE
└── package.json
```

## Architecture summary

AtlasOps follows a modular monolith architecture. The frontend uses Next.js for a polished B2B dashboard. The backend uses FastAPI with PostgreSQL, SQLAlchemy, and Pydantic. Workflow orchestration, AI processing, approvals, integrations, and audit logging remain logically separated while sharing a common tenant-aware domain model.

## Local setup

### Prerequisites

- Node.js 20+
- Python 3.11+
- PostgreSQL 15+
- Docker and Docker Compose

### Install dependencies

```bash
npm install
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r apps/api/requirements.txt
```

### Configure environment

```bash
cp .env.example .env
```

Then adjust values for your local environment.

### Start the stack

```bash
docker compose up -d postgres
npm run dev:web
npm run dev:api
```

## Demo mode

The product includes demo data for a client-facing walkthrough. Synthetic tenant, workflow, execution, approval, and AI decision records are intentionally labeled as demo data and must never be mistaken for real customer data.

## Security and compliance

This project includes a secure-by-default design with tenant isolation, identity-bound requests, audit logging, and explicit approval gates. See [SECURITY.md](SECURITY.md) for details.

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md)
- [docs/API.md](docs/API.md)
- [docs/WORKFLOWS.md](docs/WORKFLOWS.md)
- [docs/AI.md](docs/AI.md)
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)

## Roadmap

Phase 1 establishes the repository foundation, documentation, configuration, and realistic project structure. Later phases add workflow execution, AI provider abstraction, approvals, integrations, and demo workflow packs.

## License

This project is licensed under the MIT License.
