import logging
import time
from typing import Any

from authlib.integrations.base_client import OAuthError
from authlib.integrations.starlette_client import OAuth
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import audit
from app.config import get_settings
from app.database import get_db
from app.dependencies import session_user
from app.erasure import ErasureBlocked, erase_account
from app.stored_files import delete_queued
from app.models import ExternalIdentity, User
from app.personal_data_export import export_personal_data

security_logger = logging.getLogger("app.security")

router = APIRouter(prefix="/auth", tags=["authentication"])


def google_client() -> Any:
    settings = get_settings()
    if not settings.google_client_id or not settings.google_client_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Google login is not configured. Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET.",
        )
    oauth = OAuth()
    oauth.register(
        name="google",
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret.get_secret_value(),
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile", "code_challenge_method": "S256"},
    )
    return oauth.google


def _google_user(db: Session, subject: str) -> User | None:
    return db.scalar(
        select(User)
        .join(ExternalIdentity)
        .where(ExternalIdentity.provider == "google", ExternalIdentity.subject == subject)
    )


def _refuse_email_collision() -> None:
    security_logger.warning("security_event=auth_failure reason=identity_link_required provider=google")
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="This Google account is not linked. Sign in with your original Google account or contact support.",
    )


def user_from_google_claims(claims: dict[str, Any], db: Session) -> User:
    subject = claims.get("sub")
    email = claims.get("email")
    if not subject or not email or claims.get("email_verified") is not True:
        security_logger.warning("security_event=auth_failure reason=unverified_identity provider=google")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Google did not provide a verified identity")
    allowed = {domain.strip().lower() for domain in get_settings().allowed_sign_in_domains if domain.strip()}
    if allowed and email.lower().rsplit("@", 1)[-1] not in allowed:
        security_logger.warning("security_event=auth_failure reason=domain_not_allowed provider=google")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This Google account is not allowed to sign in here.")

    user = _google_user(db, subject)
    if user is not None:
        return user

    email = email.lower()
    if db.scalar(select(User.id).where(User.email == email)) is not None:
        _refuse_email_collision()

    # The unique constraints decide concurrent signups; roll back both inserts if either loses.
    try:
        with db.begin_nested():
            user = User(email=email, display_name=claims.get("name"))
            user.external_identities.append(ExternalIdentity(provider="google", subject=subject))
            db.add(user)
    except IntegrityError:
        user = _google_user(db, subject)
        if user is not None:
            return user
        if db.scalar(select(User.id).where(User.email == email)) is not None:
            _refuse_email_collision()
        raise
    return user


def profile(user: User) -> dict[str, str | None]:
    return {"id": str(user.id), "email": user.email, "display_name": user.display_name}


class DevelopmentLogin(BaseModel):
    email: EmailStr
    display_name: str = Field(default="Researcher", min_length=1, max_length=200)


@router.get("/methods")
def methods() -> dict[str, bool]:
    settings = get_settings()
    return {
        "google_configured": bool(settings.google_client_id and settings.google_client_secret),
        "development_login": settings.environment == "development",
    }


@router.get("/login")
async def login(request: Request):
    return await google_client().authorize_redirect(request, get_settings().google_redirect_uri)


@router.get("/callback")
async def callback(request: Request, db: Session = Depends(get_db)):
    client = google_client()
    try:
        token = await client.authorize_access_token(request)
    except OAuthError as exc:
        security_logger.warning("security_event=auth_failure reason=oauth_callback_error provider=google")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Google sign-in failed. Start the sign-in again.") from exc
    claims = token.get("userinfo")
    if claims is None:
        security_logger.warning("security_event=auth_failure reason=missing_userinfo provider=google")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Google did not provide a verified identity")
    user = user_from_google_claims(claims, db)
    user_id, session_epoch = str(user.id), user.session_epoch
    audit.record(db, actor=user_id, action="user.signed_in", payload={"provider": "google"})
    db.commit()
    request.session["user_id"] = user_id
    request.session["session_epoch"] = session_epoch
    request.session["issued_at"] = int(time.time())
    return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/me")
def me(request: Request, db: Session = Depends(get_db)):
    user = session_user(request, db)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not signed in")
    return profile(user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request):
    request.session.clear()


@router.post("/logout-everywhere", status_code=status.HTTP_204_NO_CONTENT)
def logout_everywhere(request: Request, db: Session = Depends(get_db)):
    """Ends every browser session for this user, including this one (X.4.3)."""
    user = session_user(request, db)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not signed in")
    user.session_epoch += 1
    audit.record(db, actor=audit.user_actor(user), action="user.signed_out_everywhere")
    db.commit()
    request.session.clear()


@router.get("/export-my-data")
def export_my_data(request: Request, db: Session = Depends(get_db)):
    """Download the signed-in user's own personal data as JSON (X.4.8); each export is audited."""
    user = session_user(request, db)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not signed in")
    data = export_personal_data(db, user)
    db.commit()
    return JSONResponse(data, headers={"Content-Disposition": 'attachment; filename="my-personal-data.json"'})


class EraseAccount(BaseModel):
    confirm_email: str


@router.post("/erase-account", status_code=status.HTTP_204_NO_CONTENT)
def erase_own_account(payload: EraseAccount, request: Request, db: Session = Depends(get_db)):
    """Pseudonymise the signed-in user's account (X.4.7.1). The person must type their own email to confirm."""
    user = session_user(request, db)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not signed in")
    if payload.confirm_email.strip().lower() != user.email:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Type your account email to confirm erasure")
    try:
        file_deletions = erase_account(db, user)
    except ErasureBlocked as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    db.commit()
    request.session.clear()
    delete_queued(db, file_deletions)


@router.post("/development/login")
def development_login(payload: DevelopmentLogin, request: Request, db: Session = Depends(get_db)):
    if get_settings().environment != "development":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    user = db.scalar(select(User).where(User.email == str(payload.email).lower()))
    if user is None:
        user = User(email=str(payload.email).lower(), display_name=payload.display_name)
        db.add(user)
        db.commit()
        db.refresh(user)
    request.session["user_id"] = str(user.id)
    request.session["session_epoch"] = user.session_epoch
    request.session["issued_at"] = int(time.time())
    return profile(user)
