# Testing

This is the canonical guide for Python, browser-logic, and PostgreSQL-backed tests. Run commands from the repository root. GitHub Actions (`.github/workflows/ci.yml`) requires the Python/PostgreSQL and Node jobs; migration validation runs in the PostgreSQL job, and the Docker build waits for both test jobs.

## Python test suite

The application and test suite require PostgreSQL. SQLite is not supported. `pytest.ini` configures `-n auto --maxprocesses=4 --dist loadfile`: parallelism is capped at four workers to avoid unbounded PostgreSQL/process pressure while preserving module-level test grouping.

```powershell
# Start an isolated, disposable PostgreSQL test server using Docker:
docker run -d --name research-pg-test -e POSTGRES_USER=research_test -e POSTGRES_PASSWORD=<choose-a-local-password> `
  -p 127.0.0.1:55432:5432 --tmpfs /var/lib/postgresql/data pgvector/pgvector:pg16 `
  postgres -c fsync=off -c synchronous_commit=off -c full_page_writes=off -c max_connections=200
$env:TEST_DATABASE_URL = "postgresql+psycopg://research_test:<choose-a-local-password>@127.0.0.1:55432/research_ai_test"
pytest -q
```

The harness creates per-run template and working databases from the `_test` prefix. Use a dedicated throwaway PostgreSQL server; never point `TEST_DATABASE_URL` at a development, shared, or production database. `conftest.py` disables `.env` loading and does not use `DATABASE_URL`.

Each worker gets a unique working database, and each migration-cache database includes the pytest run ID and worker ID, so concurrent pytest runs cannot overwrite one another's databases. On normal test completion, workers drop their working and migration-cache databases and the controller drops the shared template. A forcibly terminated run can leave resources behind; use the disposable test server so stale resources can be discarded with that server, never by dropping names on a shared server.

The test harness fixes `public.now()` to the transaction start timestamp for consistent rollback-mode tests. Sequences are not rolled back. Connector and LLM tests use mocked HTTP transports (`httpx.MockTransport`); they do not need external API credentials.

On Windows, pytest-xdist has previously failed with `INTERNALERROR`/`WinError`. Diagnose serially with:

```powershell
pytest -q -n0 -o addopts=""
```

`test_database_roles.py` creates a second database role, so the `TEST_DATABASE_URL` role must be a superuser or have `CREATEROLE`; otherwise those tests are skipped. Both servers described here, and CI, meet this.

`test_restore_check.py` makes and restores a real backup, so it needs `pg_dump` and `pg_restore` of the same major version as the test server. Older ones refuse to make the backup, and `pg_restore` 17 or newer fails on a PostgreSQL 16 server (`unrecognized configuration parameter "transaction_timeout"`). They are found on `PATH` or in the standard Windows install folder. Without them the test is skipped locally and fails in CI.

Tests marked `requires_graphviz` draw figures with the real Graphviz `dot`, found on `PATH` or at `GRAPHVIZ_DOT_PATH`. Without it they are skipped locally and fail in CI, which installs it.

## Test tiers

Focused feedback (requires the disposable PostgreSQL server):

```powershell
pytest -q backend/tests/test_task_queue_postgres.py
```

Fast broad feedback (still PostgreSQL-backed; excludes only explicitly marked slow tests):

```powershell
pytest -q -m "not slow"
```

Required full Python/PostgreSQL gate, including slow tests:

```powershell
pytest -q
```

The full Python suite remains the CI merge gate. Do not substitute the `not slow` tier for it or report a partial run as a full-suite pass.

### Test isolation

- Default tests run inside a transaction that is rolled back. `SessionLocal` joins through savepoints.
- Use `@pytest.mark.real_db` or `race_db` for real commits, another connection, threads, lock contention, DDL, or application lifespan tests. These tests use a fresh cloned database.
- Use `migrator` / `scratch_database_url` for Alembic tests. `test_migration_chain.py` checks the full PostgreSQL migration path.
- `RESEARCH_TEST_ISOLATION=clone` forces clone isolation for all tests. Generated sequence IDs are not rolled back; do not assert literal IDs.
- The harness sets a ten-second PostgreSQL lock timeout. A test that opens an independent connection without the real-database marker fails to protect isolation.
- Reuse `backend/tests/api_helpers.py`. `test_test_hygiene.py` checks duplicate test-function names and forbidden duplicate setup helpers.

### Local PostgreSQL helper

If PostgreSQL is installed locally, `scripts/start_test_postgres.ps1` starts a loopback-only throwaway instance and prints its `TEST_DATABASE_URL`. Run it from PowerShell, then set that URL in the same shell. It defaults to PostgreSQL 18 binaries; override `-Bin`, `-Data`, or `-Port` for a different installation. The test database and data directory are separate from application databases.

## Browser-logic tests

The static UI's DOM-free JavaScript tests use Node.js 22 or newer and do not require network access:

```powershell
node --test backend/app/web/js/test/*.test.mjs
```

`pytest -q` does not run these tests. CI runs the Node suite as a separate required job in parallel with Python/PostgreSQL tests; browser interaction and DOM wiring still require an actual browser smoke check when the change affects the rendered UI.

## Browser smoke checks

`smoke/journeys.test.mjs` signs in, creates a project, writes and restores a section, opens the writing assistant, invites a reviewer who joins on screen, and approves a gate in Chromium against a running stack. It also checks that a stranger can't open the project and that a reviewer can't approve. CI's `smoke` job starts the Docker Compose stack with throwaway settings, checks its restricted database role, and runs these journeys.

The journeys create accounts and a project through the development sign-in, so use a disposable stack with `ENVIRONMENT=development`, never one that people use:

```powershell
npm ci
npx playwright install chromium
$env:SMOKE_BASE_URL = "http://127.0.0.1:8000"
node --test smoke/journeys.test.mjs
```

## Migration validation and CI

For migration changes, run the focused migration test against scratch PostgreSQL where practical. GitHub Actions remains the required gate and validates:

1. A single Alembic head.
2. The Python suite against PostgreSQL.
3. `alembic upgrade head`, `alembic check`, `alembic downgrade base`, and `alembic upgrade head` against PostgreSQL.
4. The browser smoke checks against the migrated Compose stack, after both test jobs pass.
5. Docker image build after both test jobs pass.

Do not alter an applied migration. Every new migration needs `upgrade()` and `downgrade()`; destructive changes need a safety check. Production deployment and rollback steps are in [`DEPLOYMENT.md`](DEPLOYMENT.md).

## Related guidance

- Local application PostgreSQL setup: [`LOCAL_POSTGRES_MIGRATION.md`](LOCAL_POSTGRES_MIGRATION.md)
- CI definition: [`.github/workflows/ci.yml`](../.github/workflows/ci.yml)
- Work Log check: CI fails when a change removes or edits a Work Log row that `main` has. It also fails when an archived row is copied back into `plan.md`. Moving rows with `scripts/plan_archive.py` is allowed; correct a row by adding a new one. After committing, check locally with `python scripts/check_work_log.py origin/main`.
- Traceability check: CI fails when `docs/traceability.md` names a task that is in neither `plan.md` nor `docs/plan-archive/tasks-done.md`, or a test file that does not exist. Name test files by file name or by their path from the repository root; `*` patterns work. Run `python scripts/traceability_check.py` locally. Orphan requirement IDs and an outdated snapshot line only warn (X.253).
- Test harness: [`backend/tests/conftest.py`](../backend/tests/conftest.py)
