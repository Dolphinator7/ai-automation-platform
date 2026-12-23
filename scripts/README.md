# Scripts

This directory contains automation for setup, validation, migration helpers, and operational tasks.

Planned scripts:

- local environment setup
- migration runners
- database bootstrap helpers
- validation checks

## Observability retention

Run `python scripts/prune_observability.py` from `apps/api` to delete error events older than `ATLASOPS_ERROR_RETENTION_DAYS` (default 90). The command is explicit and affects only normalized error events; it never deletes workflow executions, step records, approvals, or audit history.

## Synthetic evaluation example

With the API database migrated and a tenant already present, run `python scripts/seed_evaluation_demo.py --tenant-id <tenant-id>`. Start the existing worker in development with `AI_PROVIDER=DEMO` and open `/evaluations`. The seed uses three synthetic support messages and makes no external provider calls. The deterministic demonstration provider is disabled outside development/test and must not be used for model-quality claims.
