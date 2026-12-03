"""Helpers for unique, PostgreSQL-safe test database names."""


def database_name(base: str, *parts: str) -> str:
    suffix = "_".join(parts)
    prefix = base[: 63 - len(suffix) - 1]
    return f"{prefix}_{suffix}"


def migration_cache_database_name(base: str, run_uid: str, worker: str, revision: str) -> str:
    return database_name(base, "mig", run_uid, worker, revision)
