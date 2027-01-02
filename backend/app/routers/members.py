from __future__ import annotations

import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import delete, exists, func, select
from sqlalchemy.orm import Session, aliased

from app import audit
from app.database import get_db
from app.dependencies import MANAGE_ROLES, READ_ROLES, current_user, project_access, project_role, refuse_if_archived
from app.models import Project, ProjectInvite, ProjectMember, ProjectRole, User, utcnow
from app.schemas import MemberInvite, MemberRead, MyInvitationRead, PendingInvitationRead

router = APIRouter(prefix="/projects/{project_id}/members", tags=["members"])
my_invitations = APIRouter(prefix="/invitations", tags=["members"])

INVITATION_LIFETIME = timedelta(days=30)  # from the last time the owner sent or corrected it


def _lock_as_owner(db: Session, project: Project, actor: User) -> None:
    """Take the project lock that every membership change takes first, then check the caller's role again: they may
    have been removed while this request waited for it."""
    db.refresh(project, with_for_update=True)
    role = project_role(db, project, actor)
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    if role not in MANAGE_ROLES:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Your role cannot do this on this project")
    refuse_if_archived(project)


def _member_read(member: ProjectMember, user: User) -> MemberRead:
    return MemberRead(
        user_id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=member.role,
        created_at=member.created_at,
    )


@router.get("", response_model=list[MemberRead])
def list_members(project: Project = Depends(project_access(READ_ROLES)), db: Session = Depends(get_db)):
    rows = db.execute(
        select(ProjectMember, User)
        .join(User, User.id == ProjectMember.user_id)
        .where(ProjectMember.project_id == project.id)
        .order_by(ProjectMember.created_at.asc())
    ).all()
    return [_member_read(member, user) for member, user in rows]


@router.post("", response_model=None, status_code=status.HTTP_202_ACCEPTED)
def invite_member(
    payload: MemberInvite,
    project: Project = Depends(project_access(MANAGE_ROLES)),
    actor: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Create a pending invitation without revealing whether the address has an account. Inviting an address again
    corrects and renews its unanswered invitation, so a person never holds two roles to choose from."""
    email = str(payload.email).lower()
    _lock_as_owner(db, project, actor)
    member = db.scalar(select(ProjectMember.id).join(User, User.id == ProjectMember.user_id).where(
        ProjectMember.project_id == project.id, func.lower(User.email) == email,
    ))
    if member is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Already a project member")
    invite = db.scalar(select(ProjectInvite).where(
        ProjectInvite.project_id == project.id, ProjectInvite.email == email, ProjectInvite.accepted_at.is_(None),
    ).order_by(ProjectInvite.created_at.desc()).limit(1).with_for_update())
    if invite is None:
        invite = ProjectInvite(project_id=project.id, email=email)
        db.add(invite)
    invite.role = payload.role
    invite.invited_by = actor.id
    invite.updated_at = utcnow()  # renews it even when nothing else changed
    db.flush()
    # The id says which invitation; the address stays out of the log, which can't be erased and is exported.
    audit.record(
        db, actor=audit.user_actor(actor), action="member.invitation_created", project_id=project.id,
        payload={"invitation_id": str(invite.id), "role": payload.role.value},
    )
    db.commit()
    return {"invitation_id": invite.id, "status": "pending"}


def _is_member(is_the_person):
    """Whether the invitation's project already has the user that `is_the_person` matches: nothing is left to accept."""
    return exists().where(
        ProjectMember.project_id == ProjectInvite.project_id, ProjectMember.user_id == User.id, is_the_person,
    )


@router.get("/invitations", response_model=list[PendingInvitationRead])
def list_pending_invitations(
    project: Project = Depends(project_access(MANAGE_ROLES, allow_archived=True)), db: Session = Depends(get_db)
):
    invites = db.scalars(
        select(ProjectInvite)
        .where(
            ProjectInvite.project_id == project.id, ProjectInvite.accepted_at.is_(None),
            ~_is_member(func.lower(User.email) == ProjectInvite.email),
        )
        .order_by(ProjectInvite.created_at.asc())
    ).all()
    return [
        PendingInvitationRead(
            id=i.id, email=i.email, role=i.role, created_at=i.created_at, expires_at=i.updated_at + INVITATION_LIFETIME
        )
        for i in invites
    ]


@router.delete("/invitations/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT)
def withdraw_invitation(
    invitation_id: uuid.UUID,
    project: Project = Depends(project_access(MANAGE_ROLES)),
    actor: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Delete an unanswered invitation, expired or not, with the address it holds."""
    _lock_as_owner(db, project, actor)
    invite = db.scalar(select(ProjectInvite).where(
        ProjectInvite.id == invitation_id, ProjectInvite.project_id == project.id, ProjectInvite.accepted_at.is_(None),
    ).with_for_update())
    if invite is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invitation not found")
    audit.record(db, actor=audit.user_actor(actor), action="member.invitation_withdrawn", project_id=project.id,
                 payload={"invitation_id": str(invite.id), "role": invite.role.value})
    db.delete(invite)
    db.commit()


def _open():
    """Invitations that are unanswered and not expired."""
    return ProjectInvite.accepted_at.is_(None) & (ProjectInvite.updated_at > utcnow() - INVITATION_LIFETIME)


@my_invitations.get("", response_model=list[MyInvitationRead])
def list_my_invitations(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """The invitations the signed-in person can accept now: addressed to their email, for a project they are not in."""
    inviter = aliased(User)
    rows = db.execute(
        select(ProjectInvite, Project.title, inviter)
        .join(Project, Project.id == ProjectInvite.project_id)
        .join(inviter, inviter.id == ProjectInvite.invited_by)
        .where(
            ProjectInvite.email == user.email.lower(), _open(),
            Project.archived_at.is_(None), ~_is_member(User.id == user.id),
        )
        .order_by(ProjectInvite.created_at.asc())
    ).all()
    return [
        MyInvitationRead(
            id=invite.id, project_id=invite.project_id, project_title=title, role=invite.role,
            invited_by=None if by.erased_at else by.display_name or by.email, created_at=invite.created_at,
        )
        for invite, title, by in rows
    ]


def _lock_my_invitation(db: Session, project_id: uuid.UUID, invitation_id: uuid.UUID, user: User) -> ProjectInvite:
    """The open invitation addressed to `user`, locked after its project: owners take the locks in the same order, so
    answering while an owner corrects or withdraws the invitation waits instead of deadlocking."""
    project = db.get(Project, project_id, with_for_update=True)
    if project is None or project.archived_at is not None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invitation not found")
    invite = db.scalar(select(ProjectInvite).where(
        ProjectInvite.id == invitation_id, ProjectInvite.project_id == project.id, _open(),
    ).with_for_update())
    if invite is None or invite.email != user.email.lower():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invitation not found")
    return invite


@router.post("/invitations/{invitation_id}/accept", response_model=MemberRead, status_code=status.HTTP_201_CREATED)
def accept_invitation(
    invitation_id: uuid.UUID,
    project_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    invite = _lock_my_invitation(db, project_id, invitation_id, user)
    existing = db.scalar(select(ProjectMember).where(
        ProjectMember.project_id == project_id, ProjectMember.user_id == user.id,
    ))
    if existing is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Already a project member")
    member = ProjectMember(project_id=project_id, user_id=user.id, role=invite.role)
    db.add(member)
    invite.accepted_at = utcnow()
    invite.accepted_by = user.id
    audit.record(db, actor=audit.user_actor(user), action="member.invitation_accepted", project_id=project_id,
                 payload={"invitation_id": str(invite.id), "role": invite.role.value})
    db.commit()
    db.refresh(member)
    return _member_read(member, user)


@router.post("/invitations/{invitation_id}/decline", status_code=status.HTTP_204_NO_CONTENT)
def decline_invitation(
    invitation_id: uuid.UUID,
    project_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Delete an invitation addressed to the signed-in person. An owner may invite them again."""
    invite = _lock_my_invitation(db, project_id, invitation_id, user)
    audit.record(db, actor=audit.user_actor(user), action="member.invitation_declined", project_id=project_id,
                 payload={"invitation_id": str(invite.id), "role": invite.role.value})
    db.delete(invite)
    db.commit()


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_member(
    user_id: uuid.UUID,
    project: Project = Depends(project_access(MANAGE_ROLES)),
    actor: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    _lock_as_owner(db, project, actor)
    member = db.scalar(
        select(ProjectMember).where(ProjectMember.project_id == project.id, ProjectMember.user_id == user_id).with_for_update()
    )
    if member is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Member not found")
    if member.role == ProjectRole.owner:
        owners = db.scalar(
            select(func.count(ProjectMember.id)).where(
                ProjectMember.project_id == project.id, ProjectMember.role == ProjectRole.owner
            )
        )
        if owners <= 1:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A project must keep at least one owner")
    removed_role = member.role.value
    # An unanswered invitation left over from before they joined must not let them back in.
    db.execute(delete(ProjectInvite).where(
        ProjectInvite.project_id == project.id, ProjectInvite.accepted_at.is_(None),
        ProjectInvite.email == select(func.lower(User.email)).where(User.id == user_id).scalar_subquery(),
    ))
    db.delete(member)
    db.flush()
    audit.record(
        db, actor=audit.user_actor(actor), action="member.removed", project_id=project.id,
        payload={"user_id": str(user_id), "role": removed_role},
    )
    if project.owner_id == user_id:
        # owner_id still grants owner access (see project_access), so hand it to a remaining owner.
        successor = db.scalar(
            select(ProjectMember.user_id)
            .where(ProjectMember.project_id == project.id, ProjectMember.role == ProjectRole.owner)
            .order_by(ProjectMember.created_at.asc())
        )
        if successor is None:
            db.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A project must keep at least one owner")
        project.owner_id = successor
    db.commit()
