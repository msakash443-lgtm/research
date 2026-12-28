import threading
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app import task_events, task_queue
from app.database import SessionLocal
from app.main import app
from app.models import AuditEvent, N8nNotificationToken, Task, TaskStatus
from tests.api_helpers import create_project, sign_in_user


def _issue(client: TestClient, project_id: str) -> dict:
    response = client.post(
        f"/api/projects/{project_id}/n8n/tokens", json={"name": "Research task notifications"}
    )
    assert response.status_code == 201, response.text
    return response.json()


def _running(project_id: str, task_type: str = "search", max_attempts: int = 1) -> uuid.UUID:
    with SessionLocal() as db:
        task = Task(project_id=uuid.UUID(project_id), type=task_type, status=TaskStatus.running, attempts=1,
                    max_attempts=max_attempts, payload={"private": "not returned"})
        db.add(task)
        db.commit()
        return task.id


def _reported(response) -> list[str]:
    assert response.status_code == 200, response.text
    return [event["task_id"] for event in response.json()["events"]]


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
    assert task_queue.complete_task(_running(project_id, "before-the-token"), 1)
    created = _issue(client, project_id)
    completed, failed = _running(project_id), _running(project_id, "extraction")
    _running(project_id, "still-running")
    assert task_queue.complete_task(completed, 1)
    assert task_queue.fail_task(failed, 1, "private error") == TaskStatus.failed
    assert task_queue.fail_task(_running(project_id, "retried", max_attempts=2), 1, "private error") == TaskStatus.queued
    assert task_queue.complete_task(_running(other_project_id), 1)

    path = f"/api/projects/{project_id}/n8n/task-events"
    auth = {"Authorization": f"Bearer {created['token']}"}
    first = client.get(path, headers=auth, params={"limit": 1})
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert len(first_body["events"]) == 1
    assert set(first_body["events"][0]) == {"event_id", "task_id", "task_type", "status", "finished_at"}
    assert first_body["events"][0]["task_id"] == str(completed)

    cursor = {"after": first_body["cursor"], "limit": 1}
    second = client.get(path, headers=auth, params=cursor)
    repeated = client.get(path, headers=auth, params=cursor)
    assert second.status_code == 200 and repeated.status_code == 200
    assert second.json() == repeated.json()
    assert _reported(second) == [str(failed)] and second.json()["events"][0]["status"] == "failed"
    assert "private" not in second.text and "error" not in second.text
    end = client.get(path, headers=auth, params={"after": second.json()["cursor"]}).json()
    assert end == {"events": [], "cursor": second.json()["cursor"]}


@pytest.mark.real_db
def test_a_task_saved_late_is_not_skipped_by_the_cursor(monkeypatch):
    """The late task finishes first but commits last: a poll in between must not move past it."""
    monkeypatch.setattr(task_events, "READ_WAIT_SECONDS", 0.2)
    client, _ = sign_in_user("n8n-late@example.org")
    project_id = create_project(client, "n8n late commit")
    auth = {"Authorization": f"Bearer {_issue(client, project_id)['token']}"}
    path = f"/api/projects/{project_id}/n8n/task-events"
    late, prompt = _running(project_id), _running(project_id)
    with SessionLocal() as worker:
        assert task_queue.mark_completed(worker, late, 1)
        assert task_queue.complete_task(prompt, 1)  # a second worker does not wait for the first
        waiting = client.get(path, headers=auth)
        assert waiting.status_code == 503 and waiting.headers["Retry-After"]
        # A token made now could not tell whether the late task is before or after it.
        assert client.post(f"/api/projects/{project_id}/n8n/tokens", json={"name": "Second"}).status_code == 503
        worker.commit()
    first = client.get(path, headers=auth, params={"limit": 1})
    second = client.get(path, headers=auth, params={"after": first.json()["cursor"]})
    assert _reported(first) + _reported(second) == [str(late), str(prompt)]


@pytest.mark.real_db
def test_a_poll_waits_for_a_save_that_ends_in_time():
    client, _ = sign_in_user("n8n-wait@example.org")
    project_id = create_project(client, "n8n short wait")
    task_id = _running(project_id)
    with SessionLocal() as worker:
        assert task_queue.mark_completed(worker, task_id, 1)
        commit = threading.Timer(0.3, worker.commit)
        commit.start()
        try:
            assert _reported(client.get(f"/api/projects/{project_id}/n8n/task-events")) == [str(task_id)]
        finally:
            commit.join()


def test_an_archived_projects_tokens_can_be_listed_and_revoked_but_not_created():
    client, _ = sign_in_user("n8n-archived@example.org")
    project_id = create_project(client, "n8n archived")
    created = _issue(client, project_id)
    tokens = f"/api/projects/{project_id}/n8n/tokens"
    assert client.post(f"/api/projects/{project_id}/archive").status_code == 200
    assert client.post(tokens, json={"name": "New"}).status_code == 409
    assert [row["id"] for row in client.get(tokens).json()] == [created["id"]]
    assert client.delete(f"{tokens}/{uuid.uuid4()}").status_code == 404
    assert client.delete(f"{tokens}/{created['id']}").status_code == 204
    poll = client.get(f"/api/projects/{project_id}/n8n/task-events", headers={"Authorization": f"Bearer {created['token']}"})
    assert poll.status_code == 401
    assert client.get(f"/api/projects/{project_id}").json()["archived_at"]  # revoking did not unarchive it


@pytest.mark.real_db
def test_concurrent_revocations_change_the_token_once_and_audit_once():
    client, _ = sign_in_user("n8n-race@example.org")
    project_id = create_project(client, "n8n revoke race")
    token_id = _issue(client, project_id)["id"]
    codes = []
    threads = [
        threading.Thread(target=lambda: codes.append(client.delete(f"/api/projects/{project_id}/n8n/tokens/{token_id}").status_code))
        for _ in range(2)
    ]
    with SessionLocal() as holder:  # both requests reach the row while it is locked, so both have seen it unrevoked
        holder.scalar(select(N8nNotificationToken.id).where(N8nNotificationToken.id == uuid.UUID(token_id)).with_for_update())
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + 8
        while holder.scalar(text("SELECT count(*) FROM pg_locks WHERE NOT granted")) < 2:
            assert time.monotonic() < deadline, "the two requests did not both wait for the token row"
            time.sleep(0.02)
        holder.commit()
    for thread in threads:
        thread.join(timeout=30)
    assert codes == [204, 204]
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "n8n.token_revoked")) == 1


def test_n8n_task_events_reject_a_bad_cursor_and_require_authentication():
    client, _ = sign_in_user("n8n-auth@example.org")
    project_id = create_project(client, "n8n auth")
    path = f"/api/projects/{project_id}/n8n/task-events"
    assert client.get(path, params={"after": -1}).status_code == 422
    assert TestClient(app).get(path).status_code == 401
