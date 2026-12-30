import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import google_identity_admin
from app.database import SessionLocal
from app.main import app
from app.models import AuditEvent, ExternalIdentity, User
from app.routers.auth import user_from_google_claims
from tests.api_helpers import sign_in_user


def test_google_identity_uses_subject_even_when_the_verified_email_changes():
    claims = {"sub": "google-123", "email": "Researcher@Example.com", "email_verified": True, "name": "Researcher"}
    with SessionLocal() as db:
        first = user_from_google_claims(claims, db)
        second = user_from_google_claims({**claims, "email": "new-address@example.com"}, db)

        assert first.id == second.id
        assert second.email == "researcher@example.com"
        assert db.query(User).count() == 1
        assert db.query(ExternalIdentity).count() == 1


def _fake_google(monkeypatch, *, token=None, error=None):
    import app.routers.auth as auth_module

    class Client:
        async def authorize_access_token(self, request):
            if error:
                raise error
            return token

    monkeypatch.setattr(auth_module, "google_client", lambda: Client())


@pytest.mark.parametrize("already_linked", [False, True])
def test_google_sign_in_requires_a_known_subject_for_an_existing_email(monkeypatch, caplog, already_linked):
    email = "binding@example.com"
    owner_claims = {"sub": "original-binding", "email": email, "email_verified": True}
    if already_linked:
        _fake_google(monkeypatch, token={"userinfo": owner_claims})
        owner_client = TestClient(app)
        assert owner_client.get("/api/auth/callback", follow_redirects=False).status_code == 303
        user_id = owner_client.get("/api/auth/me").json()["id"]
    else:
        owner_client, user_id = sign_in_user(email)

    _fake_google(monkeypatch, token={
        "userinfo": {**owner_claims, "sub": "unlinked-binding", "email": email.upper()},
    })
    client = TestClient(app)
    response = client.get("/api/auth/callback", follow_redirects=False)
    assert response.status_code == 409
    assert client.get("/api/auth/me").status_code == 401
    assert owner_client.get("/api/auth/me").json()["id"] == user_id
    assert "reason=identity_link_required" in caplog.text
    assert email not in caplog.text and "unlinked-binding" not in caplog.text
    with SessionLocal() as db:
        subjects = db.scalars(select(ExternalIdentity.subject)).all()
        assert subjects == (["original-binding"] if already_linked else [])
        sign_ins = db.scalars(select(AuditEvent).where(AuditEvent.action == "user.signed_in")).all()
        assert len(sign_ins) == int(already_linked)


def test_approved_google_recovery_links_and_audits_without_removing_the_original(monkeypatch, capsys):
    claims = {"sub": "original-recovery", "email": "recover@example.com", "email_verified": True}
    _fake_google(monkeypatch, token={"userinfo": claims})
    original = TestClient(app)
    assert original.get("/api/auth/callback", follow_redirects=False).status_code == 303
    user_id = original.get("/api/auth/me").json()["id"]

    monkeypatch.setattr(google_identity_admin, "getpass", lambda _: "approved-recovery")
    args = ["link", "--user-id", user_id, "--email", claims["email"], "--operator", "staff-17", "--case", "ID-42"]
    assert google_identity_admin.main(args) == 0

    _fake_google(monkeypatch, token={"userinfo": {**claims, "sub": "approved-recovery"}})
    recovered = TestClient(app)
    assert recovered.get("/api/auth/callback", follow_redirects=False).status_code == 303
    assert recovered.get("/api/auth/me").json()["id"] == user_id

    _fake_google(monkeypatch, token={"userinfo": claims})
    original = TestClient(app)
    assert original.get("/api/auth/callback", follow_redirects=False).status_code == 303
    assert original.get("/api/auth/me").json()["id"] == user_id

    assert google_identity_admin.main(["review"]) == 0
    stdout = capsys.readouterr().out
    assert f"{user_id} 2" in stdout
    assert claims["email"] not in stdout and "approved-recovery" not in stdout
    with SessionLocal() as db:
        identity = db.scalar(select(ExternalIdentity).where(ExternalIdentity.subject == "approved-recovery"))
        event = db.scalars(select(AuditEvent).where(AuditEvent.action == "user.identity_linked")).one()
        assert event.actor == "operator:staff-17"
        assert event.payload_json == {
            "provider": "google", "user_id": user_id, "identity_id": str(identity.id), "case": "ID-42",
        }


@pytest.mark.parametrize(
    ("email", "reason"),
    [
        ("wrong@example.com", "does not match"),
        ("selected@example.com", "already linked"),
    ],
)
def test_google_recovery_refuses_wrong_account_details_or_an_existing_subject(monkeypatch, capsys, email, reason):
    claims = {"sub": "linked-elsewhere", "email": "original@example.com", "email_verified": True}
    _fake_google(monkeypatch, token={"userinfo": claims})
    original = TestClient(app)
    assert original.get("/api/auth/callback", follow_redirects=False).status_code == 303
    original_user_id = original.get("/api/auth/me").json()["id"]
    _, user_id = sign_in_user("selected@example.com")

    monkeypatch.setattr(google_identity_admin, "getpass", lambda _: claims["sub"])
    with pytest.raises(SystemExit) as refused:
        google_identity_admin.main(["link", "--user-id", user_id, "--email", email, "--operator", "staff-17", "--case", "ID-43"])

    assert refused.value.code == 1
    assert reason in capsys.readouterr().err
    with SessionLocal() as db:
        identity = db.scalars(select(ExternalIdentity)).one()
        assert str(identity.user_id) == original_user_id
        assert db.scalar(select(AuditEvent).where(AuditEvent.action == "user.identity_linked")) is None


def test_unlinking_a_wrong_google_link_stops_it_ends_sessions_and_is_audited(monkeypatch, capsys):
    claims = {"sub": "right-owner", "email": "unlink@example.com", "email_verified": True}
    _fake_google(monkeypatch, token={"userinfo": claims})
    owner = TestClient(app)
    assert owner.get("/api/auth/callback", follow_redirects=False).status_code == 303
    user_id = owner.get("/api/auth/me").json()["id"]
    monkeypatch.setattr(google_identity_admin, "getpass", lambda _: "wrong-person")
    case = ["--operator", "staff-17", "--case", "ID-44"]
    assert google_identity_admin.main(["link", "--user-id", user_id, "--email", claims["email"], *case]) == 0
    _fake_google(monkeypatch, token={"userinfo": {**claims, "sub": "wrong-person"}})
    stranger = TestClient(app)
    assert stranger.get("/api/auth/callback", follow_redirects=False).status_code == 303
    bystander, _ = sign_in_user("bystander-unlink@example.com")

    capsys.readouterr()
    assert google_identity_admin.main(["review", "--user-id", user_id]) == 0
    listed = capsys.readouterr().out
    with SessionLocal() as db:
        wrong_id = str(db.scalar(select(ExternalIdentity.id).where(ExternalIdentity.subject == "wrong-person")))
    assert wrong_id in listed
    assert "wrong-person" not in listed and claims["email"] not in listed
    assert google_identity_admin.main(["unlink", "--user-id", user_id, "--identity-id", wrong_id, *case]) == 0

    assert stranger.get("/api/auth/me").status_code == 401
    assert owner.get("/api/auth/me").status_code == 401
    assert bystander.get("/api/auth/me").status_code == 200
    assert TestClient(app).get("/api/auth/callback", follow_redirects=False).status_code == 409  # the wrong account
    _fake_google(monkeypatch, token={"userinfo": claims})
    assert owner.get("/api/auth/callback", follow_redirects=False).status_code == 303
    assert owner.get("/api/auth/me").json()["id"] == user_id
    with SessionLocal() as db:
        event = db.scalars(select(AuditEvent).where(AuditEvent.action == "user.identity_unlinked")).one()
        assert event.actor == "operator:staff-17"
        assert event.payload_json == {"provider": "google", "user_id": user_id, "identity_id": wrong_id, "case": "ID-44"}


def test_unlinking_refuses_a_link_of_another_account_and_changes_nothing(monkeypatch, capsys):
    _fake_google(monkeypatch, token={"userinfo": {"sub": "kept-link", "email": "kept@example.com", "email_verified": True}})
    kept = TestClient(app)
    assert kept.get("/api/auth/callback", follow_redirects=False).status_code == 303
    other, other_id = sign_in_user("other-unlink@example.com")
    with SessionLocal() as db:
        identity_id = str(db.scalars(select(ExternalIdentity.id)).one())

    with pytest.raises(SystemExit) as refused:
        google_identity_admin.main(
            ["unlink", "--user-id", other_id, "--identity-id", identity_id, "--operator", "staff-17", "--case", "ID-45"]
        )

    assert refused.value.code == 1
    assert "no such Google link" in capsys.readouterr().err
    assert kept.get("/api/auth/me").status_code == 200
    assert other.get("/api/auth/me").status_code == 200
    with SessionLocal() as db:
        assert db.scalar(select(ExternalIdentity.id)) is not None
        assert db.scalar(select(AuditEvent).where(AuditEvent.action == "user.identity_unlinked")) is None


def test_an_oauth_error_on_callback_is_a_logged_401_not_a_500(monkeypatch, caplog):
    from authlib.integrations.base_client import OAuthError

    _fake_google(monkeypatch, error=OAuthError(error="access_denied"))

    with caplog.at_level("WARNING", logger="app.security"):
        response = TestClient(app).get("/api/auth/callback", follow_redirects=False)

    assert response.status_code == 401
    assert "security_event=auth_failure reason=oauth_callback_error provider=google" in caplog.text
    assert "access_denied" not in caplog.text


def test_a_callback_without_id_token_claims_is_refused(monkeypatch):
    _fake_google(monkeypatch, token={"access_token": "x"})
    client = TestClient(app)

    response = client.get("/api/auth/callback", follow_redirects=False)

    assert response.status_code == 401
    assert client.get("/api/auth/me").status_code == 401


def test_sign_in_is_refused_for_a_domain_outside_the_allow_list_even_for_an_existing_user(monkeypatch):
    from fastapi import HTTPException

    from app.config import get_settings

    db = SessionLocal()
    try:
        existing = {"sub": "g-dom-1", "email": "x@other.example", "email_verified": True, "name": "X"}
        user_from_google_claims(existing, db)  # signed up while the list was empty
        monkeypatch.setattr(get_settings(), "allowed_sign_in_domains", ["lab.example"])

        with pytest.raises(HTTPException) as refused:
            user_from_google_claims(existing, db)
        allowed = user_from_google_claims({"sub": "g-dom-2", "email": "x@LAB.example", "email_verified": True}, db)
    finally:
        db.close()

    assert refused.value.status_code == 403
    assert allowed.email == "x@lab.example"


def test_a_successful_callback_records_user_signed_in(monkeypatch):
    claims = {"sub": "g-cb-1", "email": "callback@example.com", "email_verified": True, "name": "Cb"}
    _fake_google(monkeypatch, token={"userinfo": claims})
    client = TestClient(app)

    response = client.get("/api/auth/callback", follow_redirects=False)

    assert response.status_code == 303
    assert client.get("/api/auth/me").json()["email"] == "callback@example.com"
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == "callback@example.com"))
        events = db.scalars(select(AuditEvent).where(AuditEvent.action == "user.signed_in", AuditEvent.actor == str(user.id))).all()
    assert len(events) == 1 and events[0].payload_json == {"provider": "google"}


def test_the_google_client_requests_pkce(monkeypatch):
    from pydantic import SecretStr

    from app.config import get_settings
    from app.routers.auth import google_client

    monkeypatch.setattr(get_settings(), "google_client_id", "client-id")
    monkeypatch.setattr(get_settings(), "google_client_secret", SecretStr("client-secret"))

    assert google_client().client_kwargs["code_challenge_method"] == "S256"
