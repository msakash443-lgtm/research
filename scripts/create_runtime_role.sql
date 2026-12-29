-- Creates the restricted database role the web and worker sign in as, or sets its password again (X.301.1).
-- It grants nothing: `alembic upgrade head` does that when DATABASE_RUNTIME_ROLE names this role.
-- Run as the migration role (or an administrator) with psql 15 or newer:
--   RUNTIME_ROLE=research_ai_app RUNTIME_PASSWORD=... psql -X -d <database> -f scripts/create_runtime_role.sql
\set ON_ERROR_STOP on
\getenv runtime_role RUNTIME_ROLE
\getenv runtime_password RUNTIME_PASSWORD

SELECT :'runtime_role' = current_user AS is_current_role \gset
\if :is_current_role
DO $$ BEGIN RAISE EXCEPTION 'RUNTIME_ROLE must differ from the role that runs migrations'; END $$;
\endif

SELECT format('CREATE ROLE %I', :'runtime_role')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'runtime_role') \gexec
ALTER ROLE :"runtime_role" LOGIN PASSWORD :'runtime_password';
