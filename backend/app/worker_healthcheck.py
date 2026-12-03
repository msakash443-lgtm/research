"""Docker health probe for the database-backed worker."""

from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError


def worker_process_alive() -> bool:
    """Return whether PID 1 is still running this container's worker command."""
    try:
        arguments = Path("/proc/1/cmdline").read_bytes().split(b"\0")
    except OSError:
        return False
    return b"app.worker" in arguments


def database_available() -> bool:
    """Return whether the configured database accepts a simple query."""
    from app.database import engine

    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        return False
    return True


def main() -> int:
    return 0 if worker_process_alive() and database_available() else 1


if __name__ == "__main__":
    raise SystemExit(main())
