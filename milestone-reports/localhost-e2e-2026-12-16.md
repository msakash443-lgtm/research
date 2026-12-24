# Localhost E2E diagnostic — 2026-12-16

## Runtime

- Disposable PostgreSQL `browser_test` on loopback port 53970, migrated to Alembic head `20261125_0112`.
- Host uvicorn on `127.0.0.1:18848`; `/health` returned HTTP 200 `{"status":"ok","version":"0.2.0"}`.
- `/ready` returned HTTP 200 `{"status":"ready","database":"available"}`.

## Browser/API workflow

- Development login and project creation succeeded (HTTP 201).
- `POST /context` persisted an idea; Overview reload retained it.
- Approvals rendered with 11 pending gates; no gate was approved.
- The check stopped before model calls, extraction and approval.

## Boundary

This is runtime and persistence evidence only. It does not prove AI extraction, model availability, research acceptance, or human approval.
