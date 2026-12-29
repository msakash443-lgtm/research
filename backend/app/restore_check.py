"""Prove that a restored copy holds the same database and stored files as the original (X.301.3).

    python -m app.restore_check capture --output manifest.json
    python -m app.restore_check verify --manifest manifest.json --operator ID --backup REFERENCE --output report.json

Run `capture` with the original's environment while the web and worker are stopped, at the moment the backup is taken.
Run `verify` with the environment of the disposable restored copy. Both only read, and neither makes or restores a
backup. The files hold counts, hashes, schema names and storage keys, never row contents. See docs/DEPLOYMENT.md.

Exit status: 0 captured, or the copy matches; 1 something is missing or different; 2 it could not be completed.
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, text
from sqlalchemy.exc import SQLAlchemyError

from app.config import Settings, get_settings
from app.database import SessionLocal
from app.object_storage import InvalidObjectKey, ObjectNotFound, ObjectStorageError, ObjectStore, get_object_store
from app.storage_check import references

FORMAT = 1
NOTE = "Automated comparison of one restored copy. It does not replace a person's acceptance of the restore."

# Row text depends on these settings, which may differ between the two servers.
_TEXT_FORMAT = (
    "SET LOCAL TimeZone = 'UTC'", "SET LOCAL DateStyle = 'ISO, YMD'", "SET LOCAL IntervalStyle = 'postgres'",
    "SET LOCAL extra_float_digits = 1", "SET LOCAL bytea_output = 'hex'",
)

_TABLES = text("SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'")

# Independent of the order in which rows are stored.
_ROWS = """
    SELECT count(*) AS rows,
           encode(sha256(coalesce(string_agg(hash, ''::bytea ORDER BY hash), ''::bytea)), 'hex') AS sha256
    FROM (SELECT sha256(convert_to(restored_row::text, 'UTF8')) AS hash FROM public.{table} AS restored_row) AS hashes
"""

# Names and flags rather than definitions: PostgreSQL may word a CHECK or default differently after a dump and restore.
# NOT NULL constraints (contype n) exist only from PostgreSQL 18 on; the column flag covers them everywhere.
_SCHEMA = text("""
    SELECT 'column ' || c.relname || '.' || a.attname || ' ' || format_type(a.atttypid, a.atttypmod)
           || CASE WHEN a.attnotnull THEN ' not null' ELSE '' END || CASE WHEN a.atthasdef THEN ' default' ELSE '' END
    FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
    WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped
    UNION ALL
    SELECT 'constraint ' || c.relname || '.' || n.conname || ' ' || n.contype::text
           || CASE WHEN n.convalidated THEN '' ELSE ' not validated' END
    FROM pg_constraint n JOIN pg_class c ON c.oid = n.conrelid
    WHERE c.relnamespace = 'public'::regnamespace AND n.contype <> 'n'
    UNION ALL
    SELECT 'index ' || c.relname || '.' || i.relname || CASE WHEN x.indisunique THEN ' unique' ELSE '' END
           || CASE WHEN x.indisvalid THEN '' ELSE ' invalid' END
    FROM pg_index x JOIN pg_class i ON i.oid = x.indexrelid JOIN pg_class c ON c.oid = x.indrelid
    WHERE c.relnamespace = 'public'::regnamespace
    UNION ALL
    SELECT 'trigger ' || c.relname || '.' || t.tgname || ' type ' || t.tgtype || ' enabled ' || t.tgenabled::text
           || ' calls ' || p.proname
    FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_proc p ON p.oid = t.tgfoid
    WHERE c.relnamespace = 'public'::regnamespace AND NOT t.tgisinternal
    UNION ALL
    SELECT 'function ' || p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ') '
           || encode(sha256(convert_to(p.prosrc, 'UTF8')), 'hex')
    FROM pg_proc p
    WHERE p.pronamespace = 'public'::regnamespace
      AND NOT EXISTS (SELECT 1 FROM pg_depend d
                      WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e')
    UNION ALL
    SELECT 'enum ' || t.typname || ' ' || string_agg(e.enumlabel, ',' ORDER BY e.enumsortorder)
    FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid
    WHERE t.typnamespace = 'public'::regnamespace GROUP BY t.typname
""")

# `last_value` is also NULL when the role may not read the sequence, which must not pass as "never used".
_SEQUENCES = text("""
    SELECT sequencename AS name, last_value,
           has_sequence_privilege(format('%I.%I', schemaname, sequencename), 'USAGE, SELECT') AS readable
    FROM pg_sequences WHERE schemaname = 'public'
""")

_IDENTITY = text("""
    SELECT oid::bigint, datname, inet_server_addr()::text AS address, inet_server_port() AS port
    FROM pg_database WHERE datname = current_database()
""")


class RestoreCheckError(RuntimeError):
    """The check cannot give an answer, so it must not look like one."""


def _digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps([str(part) for part in parts]).encode()).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _database_identity(connection: Connection) -> str:
    row = connection.execute(_IDENTITY).one()
    address = row.address
    if address and ipaddress.ip_interface(address).ip.is_loopback:
        address = "loopback"  # `localhost` and `127.0.0.1` may arrive over different addresses
    return _digest(row.oid, row.datname, address, row.port)


def _store_identity(settings: Settings) -> str:
    if settings.object_storage_backend == "local":
        root = Path(settings.object_storage_root).resolve()
        stat = root.stat()
        return _digest(root, stat.st_dev, stat.st_ino)
    return _digest(settings.object_storage_s3_endpoint_url, settings.object_storage_s3_bucket)


def read_database() -> dict[str, Any]:
    """Everything that must survive a restore, read in one snapshot."""
    with SessionLocal() as db:
        connection = db.connection(
            execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
        )
        for statement in _TEXT_FORMAT:
            connection.exec_driver_sql(statement)
        quote = connection.dialect.identifier_preparer.quote_identifier
        tables = {}
        for name in sorted(connection.scalars(_TABLES)):
            row = connection.exec_driver_sql(_ROWS.format(table=quote(name))).one()
            tables[name] = {"rows": row.rows, "sha256": row.sha256}
        sequences = {}
        for row in connection.execute(_SEQUENCES):
            if not row.readable:
                raise RestoreCheckError(f"the database role may not read sequence {row.name}")
            sequences[row.name] = row.last_value
        revisions = (
            sorted(connection.scalars(text("SELECT version_num FROM public.alembic_version")))
            if "alembic_version" in tables else []
        )
        return {
            "identity": _database_identity(connection),
            "server_version": connection.scalar(text("SHOW server_version")),
            "revisions": revisions,
            "tables": tables,
            "sequences": sequences,
            "schema": sorted(connection.scalars(_SCHEMA)),
        }


def _stat(store: ObjectStore, key: str) -> dict[str, Any] | None:
    try:
        stored = store.stat(key)
    except (ObjectNotFound, InvalidObjectKey):
        return None
    return {"size": stored.size, "sha256": stored.sha256}


def capture(settings: Settings) -> tuple[dict[str, Any], list[str]]:
    """The manifest of the running installation, and why it can't serve as the original of a restore test."""
    store = get_object_store(settings)
    database = read_database()
    objects = {key: _stat(store, key) for key in sorted({reference.key for reference in references()})}
    problems = [f"MISSING FILE {key}: repair it first (python -m app.storage_check)" for key, found in objects.items() if found is None]
    if not objects:
        problems.append("NO STORED FILES: nothing refers to a stored file, so a restore test would not cover them")
    if not database["revisions"]:
        problems.append("NO MIGRATION HISTORY: the database was not created by Alembic")
    manifest = {
        "format": FORMAT, "kind": "restore-manifest", "captured_at": _now(),
        "database": database, "store": {"identity": _store_identity(settings), "objects": objects},
    }
    return manifest, problems


def database_problems(original: dict[str, Any], restored: dict[str, Any]) -> list[str]:
    problems = []
    for name in sorted({*original["tables"], *restored["tables"]}):
        before, after = original["tables"].get(name), restored["tables"].get(name)
        if after is None:
            problems.append(f"TABLE {name}: missing")
        elif before is None:
            problems.append(f"TABLE {name}: not in the original")
        elif before["rows"] != after["rows"]:
            problems.append(f"TABLE {name}: {after['rows']} row(s), the original has {before['rows']}")
        elif before != after:
            problems.append(f"TABLE {name}: same number of rows, different contents")
    for name, value in sorted(original["sequences"].items()):
        # A physical restore may skip some numbers. Going back is the fault: it would give out used numbers again.
        if name not in restored["sequences"]:
            problems.append(f"SEQUENCE {name}: missing")
        elif value is not None and (restored["sequences"][name] is None or restored["sequences"][name] < value):
            problems.append(f"SEQUENCE {name}: at {restored['sequences'][name]}, behind the original's {value}")
    before, after = set(original["schema"]), set(restored["schema"])
    problems += [f"SCHEMA missing: {item}" for item in sorted(before - after)]
    problems += [f"SCHEMA not in the original: {item}" for item in sorted(after - before)]
    return problems


def object_problems(original: dict[str, Any], store: ObjectStore) -> list[str]:
    problems = []
    for key, expected in original.items():
        found = _stat(store, key)
        if found is None:
            problems.append(f"FILE {key}: missing")
        elif found != expected:
            problems.append(f"FILE {key}: different contents")
    return problems


def verify(settings: Settings, manifest: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Compare the configured (restored) installation with the manifest. Returns a summary and what differs."""
    store = get_object_store(settings)
    if _store_identity(settings) == manifest["store"]["identity"]:
        raise RestoreCheckError("OBJECT_STORAGE_* names the original's storage, not a restored copy")
    with SessionLocal() as db:
        if _database_identity(db.connection()) == manifest["database"]["identity"]:
            raise RestoreCheckError(
                "DATABASE_URL names the original database, not a restored copy (or a copy that can't be told apart: "
                "restore it under another database name)"
            )
    restored = read_database()
    objects = manifest["store"]["objects"]
    problems = database_problems(manifest["database"], restored) + object_problems(objects, store)
    summary = {
        "revisions": restored["revisions"],
        "server_versions": {"original": manifest["database"]["server_version"], "restored": restored["server_version"]},
        "tables": len(manifest["database"]["tables"]),
        "rows": sum(table["rows"] for table in manifest["database"]["tables"].values()),
        "files": len(objects),
        "file_bytes": sum(item["size"] for item in objects.values()),
    }
    return summary, problems


def _load_manifest(data: bytes) -> dict[str, Any]:
    try:
        manifest = json.loads(data)
    except ValueError as exc:
        raise RestoreCheckError("the manifest is not valid JSON") from exc
    if not isinstance(manifest, dict) or (manifest.get("kind"), manifest.get("format")) != ("restore-manifest", FORMAT):
        raise RestoreCheckError("the manifest was not written by this version of `capture`")
    return manifest


def _write_new(path: Path, content: dict[str, Any]) -> None:
    with path.open("x", encoding="utf-8") as handle:  # evidence is never overwritten
        handle.write(json.dumps(content, indent=2) + "\n")


def _name(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("must not be empty")
    return value.strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    capturing = commands.add_parser("capture", help="fingerprint the original while the web and worker are stopped")
    verifying = commands.add_parser("verify", help="compare the restored copy with a manifest")
    verifying.add_argument("--manifest", type=Path, required=True)
    verifying.add_argument("--operator", type=_name, required=True, help="who ran the restore")
    verifying.add_argument("--backup", type=_name, required=True, help="which backup was restored, e.g. its ID")
    for command in (capturing, verifying):
        command.add_argument("--output", type=Path, required=True, help="a new file; an existing one is not replaced")
    args = parser.parse_args(argv)
    try:
        if args.output.exists():
            raise RestoreCheckError(f"{args.output} already exists")
        settings = get_settings()
        if args.command == "capture":
            manifest, problems = capture(settings)
            if not problems:
                _write_new(args.output, manifest)
                print(f"Captured {len(manifest['database']['tables'])} table(s) and {len(manifest['store']['objects'])} file(s)")
        else:
            data = args.manifest.read_bytes()
            manifest = _load_manifest(data)
            summary, problems = verify(settings, manifest)
            _write_new(args.output, {
                "format": FORMAT, "kind": "restore-report", "status": "failed" if problems else "passed", "note": NOTE,
                "operator": args.operator, "backup": args.backup, "captured_at": manifest["captured_at"],
                "verified_at": _now(), "manifest_sha256": hashlib.sha256(data).hexdigest(), **summary, "problems": problems,
            })
            print(f"{'FAILED' if problems else 'PASSED'}: {summary['tables']} table(s), {summary['rows']} row(s), "
                  f"{summary['files']} file(s), {len(problems)} problem(s)")
    except RestoreCheckError as exc:
        parser.exit(2, f"Not checked: {exc}\n")
    except SQLAlchemyError:
        parser.exit(2, "Database operation failed. Check DATABASE_URL and that its role may read every table.\n")
    except (ObjectStorageError, OSError) as exc:
        parser.exit(2, f"A file or the object storage could not be used: {exc}\n")
    for problem in problems:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
