# AtlasOps

A platform for automating routine work with AI while keeping people in charge. It runs workflows step by step, pauses risky steps until someone else approves them, and scores AI answers against known results.

![AtlasOps home page](docs/screenshots/home.png)

## What it does

### Build and publish workflows

Workflows combine AI classification, AI data extraction, web requests and Slack messages. Edits stay in a draft until you publish them, and earlier versions are kept.

![Three published demo workflows with their status, version and last run](docs/screenshots/workflows.png)

### Pause for approval

Any step can require approval. The person who started the run can't approve it themselves, so a second person always checks.

![A high-risk refund step waiting for approval](docs/screenshots/approval.png)

### Follow every run

Each run records its steps, timing, retries and events.

![A finished run with its status and step timeline](docs/screenshots/run.png)

### Test the AI before trusting it

Run a set of examples with known answers and get accuracy, precision, recall and F1. A quality gate checks the score against the minimum you set.

![An evaluation that scored 80%: four examples right and one wrong](docs/screenshots/evaluation.png)

## How it works

```text
Next.js web app
      |
FastAPI  ->  database (workflows, runs, approvals, job queue)
                 |
              Worker  ->  AI provider, web requests, Slack
```

The API saves each run as a job and replies straight away. A worker picks up the job, holds a timed claim on it and retries temporary failures. If a worker stops, another can take over when the claim expires.

## Safety

- **Secrets:** saved credentials are encrypted and never shown again
- **Web requests:** private and internal network addresses are blocked
- **Webhooks:** requests can be signed, so fakes are rejected
- **AI answers:** checked against a fixed structure before a workflow uses them
- **Access:** each organisation sees only its own data, with roles and permissions
- **Limits:** sign-in, webhooks, runs and AI use are rate limited

## Run the demo

You need Python 3.11+ and Node.js 20+. No AI key is needed.

**1. Start the API with demo data**

```bash
pip install -r apps/api/requirements.txt
cd apps/api
export AI_PROVIDER=DEMO DATABASE_URL=sqlite:///./demo.db
python ../../scripts/seed_demo.py
uvicorn app.main:app --port 8000
```

**2. Start the website** in a second terminal, from the project folder:

```bash
npm install
npm run dev:web
```

Open http://localhost:3000. The API docs are at http://localhost:8000/docs.

The demo AI follows fixed rules and never calls a real model, so its score only shows how evaluation works. New runs you start also need the worker (`python -m app.worker` in `apps/api`) and, for AI steps, a real provider: set `AI_PROVIDER=openai` and `OPENAI_API_KEY`.

## Tests

```bash
cd apps/api
python -m pytest
```

225 API tests cover workflows, the job queue, approvals, credentials, webhooks, scheduling, evaluations, sign-in and rate limits. GitHub runs them on every change, along with the website's checks and build.

## Built with

| Area | Tools |
| --- | --- |
| Website | Next.js, React, TypeScript |
| API and worker | Python, FastAPI, SQLAlchemy, Alembic |
| Database | PostgreSQL, or SQLite for the demo |
| Rate limits | Redis, optional |
| Tests | pytest, GitHub Actions |

## Project structure

```text
apps/api/app/actions/        AI and web request steps
apps/api/app/services/       Workflows, queue, approvals and evaluations
apps/api/app/triggers/       Manual, scheduled and webhook starts
apps/api/app/worker.py       Runs queued jobs
apps/web/                    Website
scripts/seed_demo.py         Demo data
docs/                        More detail
```

## More detail

[Architecture](ARCHITECTURE.md) · [Workflows](docs/WORKFLOWS.md) · [AI and evaluation](docs/AI.md) · [API](docs/API.md) · [Deployment](docs/DEPLOYMENT.md) · [Security](SECURITY.md) · [Roadmap](docs/ROADMAP.md)

## Current limits

- Slack is the only ready-made integration. Other services use the web request step
- It hasn't been used in production

## License

MIT
