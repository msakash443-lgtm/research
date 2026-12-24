from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit
from app.database import get_db
from app.dependencies import MANAGE_ROLES, READ_ROLES, current_user, project_access
from app.models import Project, ProjectInvite, ProjectMember, ProjectRole, User, utcnow
from app.schemas import MemberInvite, MemberRead

router = APIRouter(prefix="/projects/{project_id}/members", tags=["members"])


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
    """Create a pending invitation without revealing whether the address has an account."""
    email = str(payload.email).lower()
    invite = ProjectInvite(project_id=project.id, email=email, role=payload.role, invited_by=actor.id)
    db.add(invite)
    audit.record(
        db, actor=audit.user_actor(actor), action="member.invitation_created", project_id=project.id,
        payload={"role": payload.role.value},
    )
    db.commit()
    return {"invitation_id": invite.id, "status": "pending"}


@router.post("/invitations/{invitation_id}/accept", response_model=MemberRead, status_code=status.HTTP_201_CREATED)
def accept_invitation(
    invitation_id: uuid.UUID,
    project_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    project = db.get(Project, project_id)
    if project is None or project.archived_at is not None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invitation not found")
    invite = db.scalar(select(ProjectInvite).where(
        ProjectInvite.id == invitation_id, ProjectInvite.project_id == project.id,
        ProjectInvite.accepted_at.is_(None),
    ).with_for_update())
    if invite is None or invite.email != user.email.lower():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invitation not found")
    existing = db.scalar(select(ProjectMember).where(
        ProjectMember.project_id == project.id, ProjectMember.user_id == user.id,
    ))
    if existing is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Already a project member")
    member = ProjectMember(project_id=project.id, user_id=user.id, role=invite.role)
    db.add(member)
    invite.accepted_at = utcnow()
    invite.accepted_by = user.id
    audit.record(db, actor=audit.user_actor(user), action="member.invitation_accepted", project_id=project.id,
                 payload={"invitation_id": str(invite.id), "role": invite.role.value})
    db.commit()
    db.refresh(member)
    return _member_read(member, user)


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_member(
    user_id: uuid.UUID,
    project: Project = Depends(project_access(MANAGE_ROLES)),
    actor: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    db.refresh(project, with_for_update=True)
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
