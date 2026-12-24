"""Docker health probe for the database-backed worker."""

from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from app.config import get_settings


def worker_process_alive() -> bool:
    """Return whether PID 1 is still running this container's worker command."""
    try:
        arguments = Path("/proc/1/cmdline").read_bytes().split(b"\0")
    except OSError:
        return False
    return b"app.worker" in arguments


def database_ready() -> bool:
    """Return whether the configured database has a compatible schema."""
    from app.database import engine
    from app.migration_status import database_migration_status

    try:
        return database_migration_status(engine, allow_unversioned=get_settings().auto_create_schema) is None
    except SQLAlchemyError:
        return False


def main() -> int:
    return 0 if worker_process_alive() and database_ready() else 1


if __name__ == "__main__":
    raise SystemExit(main())
