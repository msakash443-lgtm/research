"""Comments on and approvals of figure versions (plan M8.19). Who may do what is in `test_role_matrix.py`."""

import uuid

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.database import SessionLocal
from app.models import AuditEvent, ProjectMember, ProjectRole
from tests.api_helpers import create_project, insert_analysis_run, owner_id, sign_in, sign_in_user
from tests.test_figure_export import SPEC, _export_figure, _export_project
from tests.test_statistical_charts import BAR, OUTPUT, _create_chart


@pytest.fixture(autouse=True)
def _reviews_with_scratch_store(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "object_storage_root", str(tmp_path / "objects"))
    monkeypatch.setattr(get_settings(), "research_figures_enabled", True)


def _reviewed_figure(email):
    client, pid, upload_id = _export_project(email)
    return client, pid, f"/api/projects/{pid}/figures/{_export_figure(pid, upload_id, SPEC)}"


def _joined(pid, email, role):
    client, user_id = sign_in_user(email)
    with SessionLocal() as db:
        db.add(ProjectMember(project_id=uuid.UUID(pid), user_id=uuid.UUID(user_id), role=role))
        db.commit()
    return client, user_id


def _comment(client, url, number=1, **fields):
    return client.post(f"{url}/versions/{number}/comments", json={"element_id": "trust", "severity": "major", "body": "Which kind?", **fields})


def _events(pid, action):
    with SessionLocal() as db:
        return [
            (row.actor, row.payload_json)
            for row in db.scalars(select(AuditEvent).where(AuditEvent.project_id == uuid.UUID(pid), AuditEvent.action == action))
        ]


def test_a_comment_stays_with_its_version_when_a_new_one_is_saved():
    client, pid, url = _reviewed_figure("review-versions@example.com")
    reviewer, reviewer_id = _joined(pid, "review-versions-2@example.com", ProjectRole.reviewer)
    first = _comment(reviewer, url)
    assert first.status_code == 201, first.text
    changed = {"nodes": SPEC["nodes"][:1], "edges": []}
    assert client.post(f"{url}/versions", json={"spec": changed}).status_code == 201
    assert _comment(client, url, number=2, element_id=None, severity="info").status_code == 201

    listed = client.get(f"{url}/comments").json()

    assert [(row["version_number"], row["element_id"], row["status"], row["created_by"]) for row in listed] == [
        (1, "trust", "open", reviewer_id), (2, None, "open", owner_id(pid)),
    ]
    [(actor, payload), _] = _events(pid, "figure.comment_created")
    assert actor == reviewer_id and payload["comment_id"] == first.json()["id"] and "body" not in payload


@pytest.mark.parametrize(
    "fields, accepted",
    [({"element_id": "edge:0"}, True), ({"element_id": "edge:1"}, False), ({"element_id": "nobody"}, False), ({"element_id": ""}, False),
     ({"severity": "fatal"}, False), ({"body": "   "}, False)],
    ids=["a-link", "no-such-link", "no-such-node", "empty-element", "unknown-severity", "blank-text"],
)
def test_a_comment_must_name_an_element_of_that_version_a_severity_and_a_text(fields, accepted):
    client, pid, url = _reviewed_figure("review-fields@example.com")

    response = _comment(client, url, **fields)

    assert response.status_code == (201 if accepted else 422), response.text
    assert len(client.get(f"{url}/comments").json()) == int(accepted)
    if fields.get("element_id"):
        assert accepted or response.json()["detail"]["code"] == "unknown_element"


def test_an_element_of_another_version_is_unknown():
    client, pid, url = _reviewed_figure("review-other-version@example.com")
    client.post(f"{url}/versions", json={"spec": {"nodes": SPEC["nodes"][:1], "edges": []}})
    assert _comment(client, url, number=2, element_id="collab").json()["detail"]["code"] == "unknown_element"
    assert _comment(client, url, number=3).status_code == 404


def test_a_changed_status_is_audited_once_and_an_unknown_one_is_refused():
    client, pid, url = _reviewed_figure("review-status@example.com")
    comment = _comment(client, url).json()

    for _ in range(2):  # repeating the same answer adds no second record
        updated = client.patch(f"{url}/comments/{comment['id']}", json={"status": "resolved"})
        assert updated.status_code == 200 and updated.json()["status"] == "resolved"
    assert client.patch(f"{url}/comments/{comment['id']}", json={"status": "done"}).status_code == 422

    [(_, payload)] = _events(pid, "figure.comment_status_changed")
    assert (payload["from"], payload["to"]) == ("open", "resolved")


def test_a_comment_is_only_reached_through_its_own_figure():
    client, pid, url = _reviewed_figure("review-scope@example.com")
    comment = _comment(client, url).json()
    _, _, other = _reviewed_figure("review-scope@example.com")
    assert client.patch(f"{other}/comments/{comment['id']}", json={"status": "resolved"}).status_code == 404
    assert client.get(f"{other}/comments").json() == []


def test_an_approval_is_listed_with_who_when_and_which_version_and_given_once():
    client, pid, url = _reviewed_figure("review-approve@example.com")
    supervisor, supervisor_id = _joined(pid, "review-approve-2@example.com", ProjectRole.supervisor)

    approved = supervisor.post(f"{url}/versions/1/approvals", json={"note": " Clear and complete. "})
    again = supervisor.post(f"{url}/versions/1/approvals", json={})
    client.post(f"{url}/versions", json={"spec": {"nodes": SPEC["nodes"][:1], "edges": []}})
    second = supervisor.post(f"{url}/versions/2/approvals", json={})

    assert (approved.status_code, second.status_code) == (201, 201), approved.text
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "already_approved")
    listed = client.get(f"{url}/approvals").json()
    assert [(row["version_number"], row["approved_by"], row["note"]) for row in listed] == [
        (1, supervisor_id, "Clear and complete."), (2, supervisor_id, None),
    ]
    assert all(row["created_at"] for row in listed)
    assert [actor for actor, _ in _events(pid, "figure.version_approved")] == [supervisor_id] * 2


def test_an_archived_project_takes_no_comments_but_still_shows_them():
    client, pid, url = _reviewed_figure("review-archived@example.com")
    _comment(client, url)
    assert client.post(f"/api/projects/{pid}/archive").status_code == 200
    assert _comment(client, url).status_code == 409
    assert len(client.get(f"{url}/comments").json()) == 1


def test_a_statistical_chart_takes_comments_on_the_whole_figure():
    client = sign_in("review-chart@example.com")
    pid = create_project(client, "Review chart")
    chart = _create_chart(client, pid, insert_analysis_run(pid, OUTPUT), BAR).json()
    url = f"/api/projects/{pid}/figures/{chart['figure_id']}"
    assert _comment(client, url, element_id=None).status_code == 201
    assert _comment(client, url, element_id="edge:0").json()["detail"]["code"] == "unknown_element"


def test_reviews_are_hidden_while_figures_are_switched_off(monkeypatch):
    client, _, url = _reviewed_figure("review-off@example.com")
    monkeypatch.setattr(get_settings(), "research_figures_enabled", False)
    responses = [
        client.get(f"{url}/comments"), _comment(client, url), client.get(f"{url}/approvals"),
        client.post(f"{url}/versions/1/approvals", json={}), client.patch(f"{url}/comments/{uuid.uuid4()}", json={"status": "open"}),
    ]
    assert [response.status_code for response in responses] == [404] * 5
