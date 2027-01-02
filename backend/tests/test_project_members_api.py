import threading
import time
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select, text

from app.database import SessionLocal
from app.models import AuditEvent, Project, ProjectInvite, ProjectMember, ProjectRole, utcnow
from app.routers.members import INVITATION_LIFETIME
from tests.api_helpers import create_project, sign_in_user


def _setup():
    owner, owner_id = sign_in_user("mem-owner@example.com")
    project_id = create_project(owner, "Team")
    return owner, owner_id, project_id


def test_owner_invites_lists_and_removes_a_member():
    owner, owner_id, project_id = _setup()
    colleague, colleague_id = sign_in_user("mem-colleague@example.com")
    url = f"/api/projects/{project_id}/members"

    invited = owner.post(url, json={"email": "Mem-Colleague@Example.com", "role": "co_author"})
    assert invited.status_code == 202
    invitation_id = invited.json()["invitation_id"]
    assert invited.json()["status"] == "pending"
    assert colleague.post(f"/api/projects/{project_id}/members/invitations/{invitation_id}/accept").status_code == 201
    assert {m["role"] for m in owner.get(url).json()} == {"owner", "co_author"}
    assert colleague.get(url).status_code == 200  # members can see the team
    assert project_id in [p["id"] for p in colleague.get("/api/projects").json()]

    assert owner.delete(f"{url}/{colleague_id}").status_code == 204
    assert colleague.get(f"/api/projects/{project_id}").status_code == 404


def test_only_owners_manage_members():
    owner, _, project_id = _setup()
    url = f"/api/projects/{project_id}/members"
    sup, _ = sign_in_user("mem-sup@example.com")
    co, co_id = sign_in_user("mem-co@example.com")
    sign_in_user("mem-target@example.com")
    owner.post(url, json={"email": "mem-sup@example.com", "role": "supervisor"})
    owner.post(url, json={"email": "mem-co@example.com", "role": "co_author"})

    for client in (sup, co):
        assert client.post(url, json={"email": "mem-target@example.com", "role": "reviewer"}).status_code == 404
        assert client.delete(f"{url}/{co_id}").status_code == 404
    stranger, _ = sign_in_user("mem-stranger@example.com")
    assert stranger.get(url).status_code == 404


def test_invite_edge_cases():
    owner, _, project_id = _setup()
    url = f"/api/projects/{project_id}/members"
    sign_in_user("mem-known@example.com")

    assert owner.post(url, json={"email": "nobody@example.com", "role": "reviewer"}).status_code == 202
    assert owner.post(url, json={"email": "mem-known@example.com", "role": "boss"}).status_code == 422
    first = owner.post(url, json={"email": "mem-known@example.com", "role": "reviewer"})
    assert first.status_code == 202
    assert owner.post(url, json={"email": "mem-known@example.com", "role": "supervisor"}).status_code == 202
    assert owner.delete(f"{url}/00000000-0000-0000-0000-000000000000").status_code == 404


def test_invitation_acceptance_requires_matching_identity_and_is_one_time():
    owner, _, project_id = _setup()
    invitee, _ = sign_in_user("invitee@example.com")
    stranger, _ = sign_in_user("not-invitee@example.com")
    url = f"/api/projects/{project_id}/members"
    invitation = owner.post(url, json={"email": "invitee@example.com", "role": "reviewer"}).json()["invitation_id"]
    assert stranger.post(f"{url}/invitations/{invitation}/accept").status_code == 404
    assert invitee.post(f"{url}/invitations/{invitation}/accept").status_code == 201
    assert invitee.post(f"{url}/invitations/{invitation}/accept").status_code == 404


def test_an_invited_person_finds_the_invitation_and_the_owner_sees_it_pending_until_it_is_accepted():
    owner, _, project_id = _setup()
    url = f"/api/projects/{project_id}/members"
    owner.post(url, json={"email": "Finds-It@Example.com", "role": "reviewer"})
    invitee, _ = sign_in_user("finds-it@example.com")
    stranger, _ = sign_in_user("finds-nothing@example.com")

    [mine] = invitee.get("/api/invitations").json()
    assert (mine["project_id"], mine["project_title"], mine["role"]) == (project_id, "Team", "reviewer")
    assert mine["invited_by"]
    assert stranger.get("/api/invitations").json() == []
    [pending] = owner.get(f"{url}/invitations").json()
    assert (pending["email"], pending["role"]) == ("finds-it@example.com", "reviewer")

    assert invitee.post(f"{url}/invitations/{mine['id']}/accept").status_code == 201
    assert invitee.get("/api/invitations").json() == []
    assert owner.get(f"{url}/invitations").json() == []
    assert owner.post(url, json={"email": "finds-it@example.com", "role": "owner"}).status_code == 409


def test_inviting_an_address_again_corrects_the_unanswered_invitation():
    owner, _, project_id = _setup()
    url = f"/api/projects/{project_id}/members"
    invitee, _ = sign_in_user("corrected@example.com")
    first = owner.post(url, json={"email": "corrected@example.com", "role": "owner"}).json()["invitation_id"]
    owner.post(url, json={"email": "corrected@example.com", "role": "reviewer"})

    assert [(i["id"], i["role"]) for i in invitee.get("/api/invitations").json()] == [(first, "reviewer")]
    assert invitee.post(f"{url}/invitations/{first}/accept").json()["role"] == "reviewer"


def test_an_archived_projects_invitation_is_not_offered_but_its_owner_can_still_see_it():
    owner, _, project_id = _setup()
    url = f"/api/projects/{project_id}/members"
    invitee, _ = sign_in_user("archived-invitee@example.com")
    owner.post(url, json={"email": "archived-invitee@example.com", "role": "reviewer"})
    assert owner.post(f"/api/projects/{project_id}/archive").status_code == 200

    assert invitee.get("/api/invitations").json() == []
    assert len(owner.get(f"{url}/invitations").json()) == 1


def test_a_removed_member_cannot_return_through_an_older_unanswered_invitation():
    owner, owner_id, project_id = _setup()
    url = f"/api/projects/{project_id}/members"
    member, member_id = sign_in_user("returning@example.com")
    invitation = owner.post(url, json={"email": "returning@example.com", "role": "co_author"}).json()["invitation_id"]
    with SessionLocal() as db:  # a second invitation from before re-inviting corrected the first
        older = ProjectInvite(project_id=uuid.UUID(project_id), email="returning@example.com",
                              role=ProjectRole.owner, invited_by=uuid.UUID(owner_id))
        db.add(older)
        db.commit()
        older_id = older.id
    assert member.post(f"{url}/invitations/{invitation}/accept").status_code == 201
    assert member.get("/api/invitations").json() == []
    assert owner.get(f"{url}/invitations").json() == []

    assert owner.delete(f"{url}/{member_id}").status_code == 204
    assert member.get("/api/invitations").json() == []
    assert member.post(f"{url}/invitations/{older_id}/accept").status_code == 404
    with SessionLocal() as db:
        assert db.scalar(select(ProjectInvite.accepted_at).where(ProjectInvite.id == uuid.UUID(invitation))) is not None


def _invite(owner, project_id, email, role="reviewer"):
    response = owner.post(f"/api/projects/{project_id}/members", json={"email": email, "role": role})
    assert response.status_code == 202, response.text
    return response.json()["invitation_id"]


def test_an_expired_invitation_cannot_be_accepted_until_the_owner_renews_it():
    owner, _, project_id = _setup()
    url = f"/api/projects/{project_id}/members/invitations"
    invitee, _ = sign_in_user("late@example.com")
    invitation = _invite(owner, project_id, "late@example.com")
    with SessionLocal() as db:
        db.get(ProjectInvite, uuid.UUID(invitation)).updated_at = utcnow() - INVITATION_LIFETIME - timedelta(minutes=1)
        db.commit()

    assert invitee.get("/api/invitations").json() == []
    assert invitee.post(f"{url}/{invitation}/accept").status_code == 404
    [listed] = owner.get(url).json()  # still shown, so the owner can renew or withdraw it
    assert listed["id"] == invitation and datetime.fromisoformat(listed["expires_at"]) < utcnow()

    assert _invite(owner, project_id, "late@example.com") == invitation  # the same role again renews it
    assert invitee.post(f"{url}/{invitation}/accept").status_code == 201


def test_only_an_owner_withdraws_an_invitation_and_only_while_it_is_unanswered():
    owner, _, project_id = _setup()
    url = f"/api/projects/{project_id}/members/invitations"
    invitee, _ = sign_in_user("withdrawn@example.com")
    member, _ = sign_in_user("withdraw-co@example.com")
    other_owner, _ = sign_in_user("withdraw-other@example.com")
    other_project = create_project(other_owner, "Other")
    joined = _invite(owner, project_id, "withdraw-co@example.com", "co_author")
    assert member.post(f"{url}/{joined}/accept").status_code == 201
    invitation = _invite(owner, project_id, "withdrawn@example.com")

    assert member.delete(f"{url}/{invitation}").status_code == 403
    assert invitee.delete(f"{url}/{invitation}").status_code == 404
    assert other_owner.delete(f"/api/projects/{other_project}/members/invitations/{invitation}").status_code == 404
    assert owner.delete(f"{url}/{joined}").status_code == 404
    assert owner.delete(f"{url}/{invitation}").status_code == 204

    assert owner.get(url).json() == []
    assert invitee.post(f"{url}/{invitation}/accept").status_code == 404


def test_only_the_invited_person_declines_and_can_be_invited_again():
    owner, _, project_id = _setup()
    url = f"/api/projects/{project_id}/members/invitations"
    invitee, _ = sign_in_user("declines@example.com")
    invitation = _invite(owner, project_id, "declines@example.com")

    assert owner.post(f"{url}/{invitation}/decline").status_code == 404
    assert invitee.post(f"{url}/{invitation}/decline").status_code == 204

    assert owner.get(url).json() == invitee.get("/api/invitations").json() == []
    assert invitee.post(f"{url}/{invitation}/accept").status_code == 404
    again = _invite(owner, project_id, "declines@example.com")
    assert invitee.post(f"{url}/{again}/accept").status_code == 201


def test_the_audit_log_names_invitations_by_id_and_never_by_address():
    owner, owner_id, project_id = _setup()
    url = f"/api/projects/{project_id}/members/invitations"
    invitee, invitee_id = sign_in_user("audited-invitee@example.com")
    declined, withdrawn = _invite(owner, project_id, "audited-invitee@example.com"), _invite(owner, project_id, "typo@example.com")
    invitee.post(f"{url}/{declined}/decline")
    owner.delete(f"{url}/{withdrawn}")

    with SessionLocal() as db:
        events = db.scalars(select(AuditEvent).where(
            AuditEvent.project_id == uuid.UUID(project_id), AuditEvent.action.startswith("member.invitation_"),
        )).all()
    assert {(e.action, e.actor, e.payload_json["invitation_id"]) for e in events} == {
        ("member.invitation_created", owner_id, declined), ("member.invitation_created", owner_id, withdrawn),
        ("member.invitation_declined", invitee_id, declined), ("member.invitation_withdrawn", owner_id, withdrawn),
    }
    assert all("@" not in str(e.payload_json) for e in events)


def _start(request):
    """Send `request` from a thread and return once PostgreSQL has it waiting for a lock."""
    answers = []
    thread = threading.Thread(target=lambda: answers.append(request()), daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with SessionLocal() as probe:
            if probe.scalar(text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )):
                return thread, answers
        time.sleep(0.02)
    raise AssertionError("the request never waited for a lock")


@pytest.mark.real_db
@pytest.mark.parametrize("act", ["invite", "withdraw", "remove"])
def test_an_owner_removed_while_their_request_waits_can_no_longer_manage_members(act):
    owner, owner_id, project_id = _setup()
    url = f"/api/projects/{project_id}/members"
    leaving, leaving_id = sign_in_user("leaving-owner@example.com")
    accepted = _invite(owner, project_id, "leaving-owner@example.com", "owner")
    assert leaving.post(f"{url}/invitations/{accepted}/accept").status_code == 201
    pending = _invite(owner, project_id, "still-pending@example.com")
    requests = {
        "invite": lambda: leaving.post(url, json={"email": "way-back-in@example.com", "role": "owner"}),
        "withdraw": lambda: leaving.delete(f"{url}/invitations/{pending}"),
        "remove": lambda: leaving.delete(f"{url}/{owner_id}"),
    }

    with SessionLocal() as db:  # the removal of `leaving`, not yet committed
        db.get(Project, uuid.UUID(project_id), with_for_update=True)
        db.delete(db.scalar(select(ProjectMember).where(
            ProjectMember.project_id == uuid.UUID(project_id), ProjectMember.user_id == uuid.UUID(leaving_id),
        )))
        db.flush()
        thread, answers = _start(requests[act])
        db.commit()
    thread.join(timeout=30)

    assert [answer.status_code for answer in answers] == [404]
    assert [i["id"] for i in owner.get(f"{url}/invitations").json()] == [pending]
    assert [m["user_id"] for m in owner.get(url).json()] == [owner_id]


@pytest.mark.real_db
def test_accepting_while_an_owner_corrects_the_invitation_waits_and_gives_the_corrected_role():
    owner, _, project_id = _setup()
    url = f"/api/projects/{project_id}/members/invitations"
    invitee, _ = sign_in_user("raced@example.com")
    invitation = _invite(owner, project_id, "raced@example.com", "owner")

    with SessionLocal() as db:  # the correction: project first, then the invitation
        db.get(Project, uuid.UUID(project_id), with_for_update=True)
        thread, answers = _start(lambda: invitee.post(f"{url}/{invitation}/accept"))
        db.get(ProjectInvite, uuid.UUID(invitation), with_for_update=True).role = ProjectRole.reviewer
        db.commit()
    thread.join(timeout=30)

    assert [(answer.status_code, answer.json()["role"]) for answer in answers] == [(201, "reviewer")]


def test_last_owner_cannot_be_removed_but_a_second_owner_can_take_over():
    owner, owner_id, project_id = _setup()
    url = f"/api/projects/{project_id}/members"
    second, second_id = sign_in_user("mem-second@example.com")

    assert owner.delete(f"{url}/{owner_id}").status_code == 409
    invitation = owner.post(url, json={"email": "mem-second@example.com", "role": "owner"}).json()["invitation_id"]
    assert second.post(f"{url}/invitations/{invitation}/accept").status_code == 201

    assert owner.delete(f"{url}/{owner_id}").status_code == 204
    # The creator is fully out: owner_id was reassigned, so the fallback doesn't keep them in.
    assert owner.get(f"/api/projects/{project_id}").status_code == 404
    assert second.get(f"/api/projects/{project_id}").status_code == 200
    assert second.post(f"/api/projects/{project_id}/sources", json={"title": "S"}).status_code == 201
