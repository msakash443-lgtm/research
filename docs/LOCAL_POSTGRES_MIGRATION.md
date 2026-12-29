# Local PostgreSQL migration

The application uses PostgreSQL as its only runtime database:

- Docker Compose runs `pgvector/pgvector:pg16`. Its `migrate` service applies the migrations as `POSTGRES_USER`; web and worker sign in as the restricted `POSTGRES_RUNTIME_USER`.
- Host-installed runs must set `DATABASE_URL` to a PostgreSQL URL.
- Alembic reads `DATABASE_URL` from settings (`backend/migrations/env.py`).
- The test suite also runs on PostgreSQL; use the canonical [testing guide](TESTING.md). SQLite is not supported anywhere.
## New local PostgreSQL installation

1. Create a database and role in PostgreSQL. Keep the password out of the repository.
2. Copy `.env.example` to `.env` and set `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD` to the values created above.
3. For a host-installed PostgreSQL server, set this in `.env`:

   ```dotenv
   DATABASE_URL=postgresql+psycopg://<user>:<password>@127.0.0.1:5432/<database>
   AUTO_CREATE_SCHEMA=false
   ENVIRONMENT=development
   ```

   URL-encode reserved characters in the password. `DATABASE_URL` takes precedence over the Compose service URL when running the API directly on the host.
4. Apply the schema:

   ```powershell
   .venv\Scripts\python.exe -m alembic -c alembic.ini upgrade head
   .venv\Scripts\python.exe -m alembic -c alembic.ini check
   ```

5. Start the API and worker with the same `.env` so both processes use PostgreSQL.

These steps use one role for migrations and the app, which is fine for local development. To try the production separation, follow "Database roles" in [the deployment runbook](DEPLOYMENT.md).

## Verification

After applying the schema, start the API and worker with the same PostgreSQL configuration and verify:

1. `/health` and `/ready` return success.
2. Development login and project creation work.
3. Source/excerpt persistence and audit reads work.
4. One worker task completes against PostgreSQL.

The owner decided on 2026-11-10 that historical SQLite data and its migration are not required (X.148). Set up a new PostgreSQL database as above; the application has no SQLite runtime fallback or automatic data copier. Do not delete an existing database or backup as part of this setup.
