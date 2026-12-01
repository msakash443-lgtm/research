# Testing

This is the canonical guide for Python, browser-logic, and PostgreSQL-backed tests. Run commands from the repository root. GitHub Actions (`.github/workflows/ci.yml`) is the required merge gate and runs Python tests and migration validation against PostgreSQL; the Node tests are a separate local check.

## Python test suite

The application and test suite require PostgreSQL. SQLite is not supported. `pytest.ini` configures `-n auto --dist loadfile` by default.

```powershell
# Start an isolated, disposable PostgreSQL test server using Docker:
docker run -d --name research-pg-test -e POSTGRES_USER=research_test -e POSTGRES_PASSWORD=<choose-a-local-password> `
  -p 127.0.0.1:55432:5432 --tmpfs /var/lib/postgresql/data pgvector/pgvector:pg16 `
  postgres -c fsync=off -c synchronous_commit=off -c full_page_writes=off -c max_connections=200
$env:TEST_DATABASE_URL = "postgresql+psycopg://research_test:<choose-a-local-password>@127.0.0.1:55432/research_ai_test"
pytest -q
```

The test harness creates per-process template and working databases from the `_test` prefix. Use a dedicated throwaway PostgreSQL server; never point `TEST_DATABASE_URL` at a development, shared, or production database. `conftest.py` disables `.env` loading and does not use `DATABASE_URL`.

Workers use `TEST_DATABASE_URL` as a prefix and create database names ending in `_test` for each process. The server role must be allowed to create databases; use a unique prefix/port for concurrent test runs. For parallel runs with eight or more workers, the server should allow at least 200 connections. Test connections use a ten-second lock timeout.

The test harness fixes `public.now()` to the transaction start timestamp for consistent rollback-mode tests. Sequences are not rolled back. Connector and LLM tests use mocked HTTP transports (`httpx.MockTransport`); they do not need external API credentials.

On Windows, pytest-xdist has previously failed with `INTERNALERROR`/`WinError`. If that occurs, rerun serially:

```powershell
pytest -q -n0 -o addopts=""
```

While iterating, a focused test file is usually fastest. Slow tests may be excluded during iteration with `-m "not slow"`; run the full suite for the required gate. Do not report a partial run as a full-suite pass.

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

`pytest -q` does not run these tests. Browser interaction and DOM wiring still require an actual browser smoke check when the change affects the rendered UI. GitHub Actions does not currently run this Node command.

## Migration validation and CI

For migration changes, run the focused migration test against scratch PostgreSQL where practical. GitHub Actions remains the required gate and validates:

1. A single Alembic head.
2. The Python suite against PostgreSQL.
3. `alembic upgrade head`, `alembic check`, `alembic downgrade base`, and `alembic upgrade head` against PostgreSQL.
4. Docker image build after the test job passes.

Do not alter an applied migration. Every new migration needs `upgrade()` and `downgrade()`; destructive changes need a safety check. Production deployment and rollback steps are in [`DEPLOYMENT.md`](DEPLOYMENT.md).

## Related guidance

- Local application PostgreSQL setup: [`LOCAL_POSTGRES_MIGRATION.md`](LOCAL_POSTGRES_MIGRATION.md)
- CI definition: [`.github/workflows/ci.yml`](../.github/workflows/ci.yml)
- Test harness: [`backend/tests/conftest.py`](../backend/tests/conftest.py)
