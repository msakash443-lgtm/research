"""Privileges of the database role the web and worker run as (X.301.1).

Migrations run as the role that owns the schema. The web and worker sign in as a second role that reads and
writes rows but owns nothing, so it cannot change tables or remove the triggers behind the audit log.
`migrations/env.py` grants the privileges in the migration's own transaction when DATABASE_RUNTIME_ROLE is set.

`python -m app.database_roles` checks the role in DATABASE_URL and changes nothing. Exit status: 0 the role is
restricted, 1 it can do more or less than it should, 2 the check could not be completed.
"""

from __future__ import annotations

import argparse

from sqlalchemy import Connection, bindparam, text
from sqlalchemy.exc import SQLAlchemyError

from app.models import Base

_ROLE = text("SELECT rolsuper, rolcreaterole FROM pg_roles WHERE rolname = :role")

# `MEMBER` also covers a role that could only become the owner through SET ROLE.
_OWNED = text("""
    SELECT object FROM (
        SELECT 'database ' || datname AS object, datdba AS owner FROM pg_database WHERE datname = current_database()
        UNION ALL
        SELECT 'schema ' || nspname, nspowner FROM pg_namespace WHERE nspname = 'public'
        UNION ALL
        SELECT 'relation ' || relname, relowner FROM pg_class WHERE relnamespace = 'public'::regnamespace
        UNION ALL
        SELECT 'function ' || proname, proowner FROM pg_proc WHERE pronamespace = 'public'::regnamespace
    ) AS owned
    WHERE pg_has_role(:role, owner, 'MEMBER')
    ORDER BY object
    LIMIT 3
""")

_CREATE = text("""
    SELECT has_schema_privilege(:role, 'public', 'CREATE') AS in_schema,
           has_database_privilege(:role, current_database(), 'CREATE') AS in_database,
           has_database_privilege(:role, current_database(), 'TEMPORARY') AS temporary
""")

# A table is append-only when its guard trigger is installed; the guards name their function `<table>_append_only`.
_APPEND_ONLY = """
    EXISTS (
        SELECT 1 FROM pg_trigger JOIN pg_proc ON pg_proc.oid = pg_trigger.tgfoid
        WHERE pg_trigger.tgrelid = pg_class.oid AND pg_proc.proname = pg_class.relname || '_append_only'
    )
"""

_OWN_TABLES = text(f"""
    SELECT relname, {_APPEND_ONLY} AS append_only FROM pg_class
    WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'p')
      AND pg_has_role(current_user, relowner, 'USAGE')
    ORDER BY relname
""")

_OWN_SEQUENCES = text("""
    SELECT relname FROM pg_class
    WHERE relnamespace = 'public'::regnamespace AND relkind = 'S' AND pg_has_role(current_user, relowner, 'USAGE')
    ORDER BY relname
""")

_TABLE_PRIVILEGES = text(f"""
    SELECT relname, {_APPEND_ONLY} AS append_only,
           has_table_privilege(:role, oid, 'SELECT') AND has_table_privilege(:role, oid, 'INSERT') AS usable,
           has_table_privilege(:role, oid, 'TRUNCATE, TRIGGER, REFERENCES') AS structural,
           has_any_column_privilege(:role, oid, 'UPDATE') OR has_table_privilege(:role, oid, 'DELETE') AS changes_rows,
           has_any_column_privilege(:role, oid, 'INSERT') AS adds_rows
    FROM pg_class
    WHERE relnamespace = 'public'::regnamespace AND relname IN :tables
    ORDER BY relname
""").bindparams(bindparam("tables", expanding=True))

_VERSION_TABLE = "alembic_version"


class RuntimeRoleError(RuntimeError):
    pass


def runtime_role_problems(connection: Connection, role: str) -> list[str]:
    """Why `role` is not a restricted runtime role; empty when it is."""
    flags = connection.execute(_ROLE, {"role": role}).one_or_none()
    if flags is None:
        return ["the role does not exist"]
    if flags.rolsuper:
        return ["it is a superuser"]
    problems = []
    if flags.rolcreaterole:
        problems.append("it has CREATEROLE")
    problems += [f"it owns, or can act as the owner of, {name}" for name in connection.scalars(_OWNED, {"role": role})]
    create = connection.execute(_CREATE, {"role": role}).one()
    if create.in_schema:
        problems.append("it can create objects in schema public")
    if create.in_database:
        problems.append("it can create schemas in the database")
    if create.temporary:
        # pg_temp is searched first, so a temporary table could stand in for one that a guard trigger reads.
        problems.append("it can create temporary tables")
    tables = [*Base.metadata.tables, _VERSION_TABLE]
    for row in connection.execute(_TABLE_PRIVILEGES, {"role": role, "tables": tables}):
        if row.structural:
            problems.append(f"it has TRUNCATE, TRIGGER or REFERENCES on {row.relname}")
        if row.relname == _VERSION_TABLE:
            if row.changes_rows or row.adds_rows:
                problems.append(f"it can change {row.relname}")
            continue
        if row.append_only and row.changes_rows:
            problems.append(f"it can update or delete rows of the append-only table {row.relname}")
        if not row.usable:
            problems.append(f"it cannot read and add rows in {row.relname}")
    return problems


def grant_runtime_privileges(connection: Connection, role: str) -> None:
    """Give `role` exactly the privileges the web and worker need on the objects the current role owns.

    Raises `RuntimeRoleError` when `role` can still do more, for example because it owns a table. Everything runs in
    the caller's transaction, so a refusal also undoes the grants.
    """
    if connection.execute(_ROLE, {"role": role}).one_or_none() is None:
        raise RuntimeRoleError(f"DATABASE_RUNTIME_ROLE {role!r} does not exist; create it first (docs/DEPLOYMENT.md)")
    quote = connection.dialect.identifier_preparer.quote_identifier

    def names(relations) -> str:
        return ", ".join(f"public.{quote(relation)}" for relation in relations)

    grantee, database = quote(role), quote(connection.scalar(text("SELECT current_database()")))
    tables = connection.execute(_OWN_TABLES).all()
    data = [row.relname for row in tables if row.relname != _VERSION_TABLE]
    append_only = [row.relname for row in tables if row.append_only]
    sequences = connection.scalars(_OWN_SEQUENCES).all()

    statements = [
        f"REVOKE CREATE, TEMPORARY ON DATABASE {database} FROM PUBLIC, {grantee}",
        f"GRANT CONNECT ON DATABASE {database} TO {grantee}",
        f"REVOKE CREATE ON SCHEMA public FROM PUBLIC, {grantee}",
        f"GRANT USAGE ON SCHEMA public TO {grantee}",
    ]
    if tables:
        every = names(row.relname for row in tables)
        statements += [f"REVOKE ALL ON {every} FROM {grantee}", f"GRANT SELECT ON {every} TO {grantee}"]
    if data:
        statements.append(f"GRANT INSERT, UPDATE, DELETE ON {names(data)} TO {grantee}")
    if append_only:
        statements.append(f"REVOKE UPDATE, DELETE ON {names(append_only)} FROM {grantee}")
    if sequences:
        statements += [
            f"REVOKE ALL ON SEQUENCE {names(sequences)} FROM {grantee}",
            f"GRANT USAGE ON SEQUENCE {names(sequences)} TO {grantee}",
        ]
    for statement in statements:
        connection.exec_driver_sql(statement)

    problems = runtime_role_problems(connection, role)
    if problems:
        raise RuntimeRoleError(f"DATABASE_RUNTIME_ROLE {role!r} is not a restricted role: " + "; ".join(problems))


def main(argv: list[str] | None = None) -> int:
    from app.database import engine

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.parse_args(argv)
    try:
        with engine.connect() as connection:
            role = connection.scalar(text("SELECT current_user"))
            problems = runtime_role_problems(connection, role)
    except SQLAlchemyError:
        parser.exit(2, "Database operation failed. Check DATABASE_URL and that the database is running.\n")
    for problem in problems:
        print(f"PROBLEM {role}: {problem}")
    print(f"{len(problems)} problem(s) with database role {role}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
