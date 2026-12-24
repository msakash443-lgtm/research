import uuid
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database import SessionLocal
from app.main import app
from app.models import AuditEvent, N8nNotificationToken, Task, TaskStatus, utcnow
from tests.api_helpers import create_project, sign_in_user


def _issue(client: TestClient, project_id: str) -> dict:
    response = client.post(
        f"/api/projects/{project_id}/n8n/tokens", json={"name": "Research task notifications"}
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_n8n_token_is_project_scoped_hash_only_and_revocable():
    client, _ = sign_in_user("n8n-owner@example.org")
    project_id = create_project(client, "n8n project")
    other_project_id = create_project(client, "other n8n project")
    created = _issue(client, project_id)
    token = created["token"]
    path = f"/api/projects/{project_id}/n8n/task-events"

    assert token
    with SessionLocal() as db:
        row = db.get(N8nNotificationToken, uuid.UUID(created["id"]))
        assert row is not None and row.token_hash != token
        assert db.scalar(select(AuditEvent).where(AuditEvent.action == "n8n.token_created")).payload_json == {
            "token_id": created["id"], "name": "Research task notifications",
        }

    assert client.get(path, headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert client.get(
        f"/api/projects/{other_project_id}/n8n/task-events", headers={"Authorization": f"Bearer {token}"}
    ).status_code == 404
    assert client.get(path, headers={"Authorization": "Bearer invalid"}).status_code == 401

    listed = client.get(f"/api/projects/{project_id}/n8n/tokens")
    assert listed.status_code == 200
    assert "token" not in listed.text and token not in listed.text
    revoked = client.delete(f"/api/projects/{project_id}/n8n/tokens/{created['id']}")
    assert revoked.status_code == 204
    assert client.delete(f"/api/projects/{project_id}/n8n/tokens/{created['id']}").status_code == 204
    assert client.get(path, headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_n8n_task_events_are_project_scoped_terminal_only_and_repeatable_by_cursor():
    client, _ = sign_in_user("n8n-events@example.org")
    project_id = create_project(client, "n8n events")
    other_project_id = create_project(client, "n8n events other")
    created = _issue(client, project_id)
    finished_at = (utcnow() + timedelta(seconds=2)).replace(microsecond=0)
    task_ids = (uuid.UUID(int=11), uuid.UUID(int=12))
    with SessionLocal() as db:
        db.add_all([
            Task(id=task_ids[0], project_id=uuid.UUID(project_id), type="search", status=TaskStatus.completed,
                 finished_at=finished_at, payload={"private": "not returned"}),
            Task(id=task_ids[1], project_id=uuid.UUID(project_id), type="extraction", status=TaskStatus.failed,
                 finished_at=finished_at, error="private error", payload={"private": "not returned"}),
            Task(project_id=uuid.UUID(project_id), type="queued", status=TaskStatus.queued),
            Task(project_id=uuid.UUID(other_project_id), type="other-project", status=TaskStatus.completed,
                 finished_at=finished_at),
        ])
        db.commit()

    path = f"/api/projects/{project_id}/n8n/task-events"
    auth = {"Authorization": f"Bearer {created['token']}"}
    first = client.get(path, headers=auth, params={"limit": 1})
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert len(first_body["events"]) == 1
    assert set(first_body["events"][0]) == {"event_id", "task_id", "task_type", "status", "finished_at"}
    assert first_body["cursor_finished_at"]
    assert first_body["cursor_task_id"]

    cursor = {
        "after_finished_at": first_body["cursor_finished_at"],
        "after_task_id": first_body["cursor_task_id"],
        "limit": 1,
    }
    second = client.get(path, headers=auth, params=cursor)
    repeated = client.get(path, headers=auth, params=cursor)
    assert second.status_code == 200 and repeated.status_code == 200
    assert second.json() == repeated.json()
    assert len(second.json()["events"]) == 1
    assert second.json()["events"][0]["task_id"] != first_body["events"][0]["task_id"]
    assert second.json()["cursor_task_id"] == second.json()["events"][0]["task_id"]
    assert "private" not in second.text and "error" not in second.text


def test_n8n_task_events_reject_partial_cursors_and_require_authentication():
    client, _ = sign_in_user("n8n-auth@example.org")
    project_id = create_project(client, "n8n auth")
    path = f"/api/projects/{project_id}/n8n/task-events"
    assert client.get(path, params={"after_task_id": str(uuid.uuid4())}).status_code == 422
    assert TestClient(app).get(path).status_code == 401
