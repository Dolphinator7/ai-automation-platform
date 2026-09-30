# Deployment Guide

## Local development

Use Docker Compose for the database and app services.

```bash
docker compose up --build
```

## Environment variables

Maintain configuration in `.env` based on `.env.example` and store secrets outside the repository.

## Production guidance

- Use managed PostgreSQL.
- Enable TLS and secure secret storage.
- Restrict CORS to trusted origins.
- Run the API behind a reverse proxy or ingress.
- Use separate environment configuration for staging and production.
- Run database migrations before deploying application code that relies on schema changes.
