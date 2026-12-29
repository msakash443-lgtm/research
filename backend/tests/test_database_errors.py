"""A failed write keeps the research data it carried out of the error text, and so out of the logs (X.301.1)."""

import logging
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.database import SessionLocal, engine
from tests.api_helpers import create_project, insert_project, sign_in

SECRET = "participant-7731-said-this"


def _logged(caplog, error: Exception) -> str:
    """Everything `logger.exception` writes for `error`: message, traceback and chained driver error."""
    with caplog.at_level(logging.ERROR):
        logging.getLogger("app.test").error("Failed: %s", error, exc_info=error)
    return caplog.text


def test_a_failed_dataset_write_does_not_log_the_dataset(caplog):
    client = sign_in("dataset-log@example.com")
    project = create_project(client)
    with SessionLocal() as db:
        # PostgreSQL answers a broken check constraint with "Failing row contains (...)", the whole row.
        db.execute(text("ALTER TABLE dataset_versions ADD CONSTRAINT refuse_all CHECK (row_count < 0)"))
        db.commit()

    with pytest.raises(IntegrityError) as failed:
        client.post(f"/api/projects/{project}/datasets",
                    json={"name": f"{SECRET}.csv", "csv_text": f"id,answer\n1,{SECRET}\n"})

    assert SECRET in failed.value.orig.diag.message_detail  # the server did send it
    logged = _logged(caplog, failed.value)
    assert SECRET not in logged
    assert "refuse_all" in logged and "INSERT INTO dataset_versions" in logged  # still enough to find the cause


@pytest.mark.parametrize("statement", [
    "SELECT CAST(:value AS integer)",
    "SELECT CAST(:value AS timestamptz)",
    "SELECT CAST(:value AS json)",
])
def test_a_value_postgresql_cannot_convert_is_not_logged(caplog, statement):
    with SessionLocal() as db, pytest.raises(DBAPIError) as failed:
        db.execute(text(statement), {"value": f'{SECRET} "quoted" {SECRET}'})

    logged = _logged(caplog, failed.value)
    assert SECRET not in logged
    assert "invalid input syntax for type" in logged


def test_a_duplicate_value_is_not_logged(caplog):
    project_id = insert_project()
    statement = text(
        "INSERT INTO users (id, email, display_name, created_at, updated_at)"
        " SELECT gen_random_uuid(), email, display_name, now(), now() FROM users JOIN projects ON owner_id = users.id"
        " WHERE projects.id = :id RETURNING email"
    )
    with SessionLocal() as db, pytest.raises(IntegrityError) as failed:
        db.execute(statement, {"id": uuid.UUID(str(project_id))})

    assert "@example.test" in failed.value.orig.diag.message_detail
    assert "@example.test" not in _logged(caplog, failed.value)


def test_bound_values_are_hidden_when_statements_are_logged():
    assert engine.hide_parameters is True
