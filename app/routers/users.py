from typing import Optional
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload
from app.database import get_db
from app.errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.models import Branch, User
from app.phone_utils import normalize_phone
from app.realtime import emit_presence_update
from app.security import (
    assert_branch_access,
    get_current_actor,
    hash_password,
    record_audit_log,
    require_roles,
    resolve_branch_filter,
)
from app.serializers import serialize_user

router = APIRouter(prefix="/api/v1/users", tags=["users"])

VALID_ROLES = {"SUPER_ADMIN", "BRANCH_ADMIN", "TEAM_LEADER", "EMPLOYEE"}
VALID_PRESENCE = {"ONLINE", "ON_CALL", "WRAP_UP", "BREAK", "OFFLINE"}


class CreateUserBody(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    email: EmailStr
    phone: Optional[str] = None
    password: str = Field(default="Password@123", min_length=8)
    role: str
    branchId: Optional[str] = None
    teamLeaderId: Optional[str] = None
    dailyCallTarget: int = Field(default=40, ge=0, le=500)


class UpdateUserBody(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=100)
    phone: Optional[str] = None
    role: Optional[str] = None
    teamLeaderId: Optional[str] = None
    dailyCallTarget: Optional[int] = Field(default=None, ge=0, le=500)
    isActive: Optional[bool] = None


class PresenceBody(BaseModel):
    presence: str


@router.get("")
def list_users(
    branchId: Optional[str] = Query(default=None),
    role: Optional[str] = Query(default=None),
    scope: Optional[str] = Query(default=None),
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    resolved_branch = resolve_branch_filter(actor, branchId)
    q = db.query(User).options(joinedload(User.branch), joinedload(User.team_leader))
    if resolved_branch:
        q = q.filter(User.branch_id == resolved_branch)
    if role and role in VALID_ROLES:
        q = q.filter(User.role == role)
    if actor.role == "TEAM_LEADER" and scope != "transfer":
        q = q.filter(or_(User.id == actor.id, User.team_leader_id == actor.id))

    users = q.order_by(User.extension.asc()).all()
    include_sensitive = actor.role != "EMPLOYEE"
    return {"success": True, "data": [serialize_user(u, include_sensitive=include_sensitive) for u in users]}


@router.post("", status_code=201)
def create_user(
    payload: CreateUserBody,
    request: Request,
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    require_roles(actor, ["SUPER_ADMIN", "BRANCH_ADMIN"])
    if payload.role not in VALID_ROLES:
        raise BadRequestError("Invalid user role")

    if actor.role == "BRANCH_ADMIN":
        if payload.role in ("SUPER_ADMIN", "BRANCH_ADMIN"):
            raise ForbiddenError("Branch Admins can only create Team Leaders and Employees")
        if payload.branchId and payload.branchId != actor.branch_id:
            raise ForbiddenError("Branch Admins cannot create users in another branch")

    target_branch_id = (
        None
        if payload.role == "SUPER_ADMIN"
        else actor.branch_id if actor.role == "BRANCH_ADMIN" else payload.branchId
    )

    if payload.role != "SUPER_ADMIN" and not target_branch_id:
        raise BadRequestError("branchId is required for non-Super-Admin roles")

    email = payload.email.strip().lower()
    if db.query(User).filter(User.email == email).first():
        raise ConflictError("A user with this email already exists", "UNIQUE_CONSTRAINT")

    if payload.teamLeaderId:
        tl = db.query(User).filter(User.id == payload.teamLeaderId).first()
        if not tl or tl.role != "TEAM_LEADER" or tl.branch_id != target_branch_id:
            raise BadRequestError("teamLeaderId must belong to a Team Leader in the same branch")

    extension = ""
    if target_branch_id:
        branch = db.query(Branch).filter(Branch.id == target_branch_id).first()
        if not branch or not branch.is_active:
            raise NotFoundError("Target branch not found or inactive")
        seq = branch.next_extension_seq
        while True:
            candidate = str(branch.extension_prefix + seq)
            seq += 1
            if not db.query(User.id).filter(User.extension == candidate).first():
                extension = candidate
                break
        branch.next_extension_seq = seq
    else:
        count = db.query(User).filter(User.role == "SUPER_ADMIN").count()
        extension = str(count + 1).zfill(4)

    new_user = User(
        name=payload.name.strip(),
        email=email,
        phone=normalize_phone(payload.phone) if payload.phone else None,
        password_hash=hash_password(payload.password),
        role=payload.role,
        branch_id=target_branch_id,
        team_leader_id=payload.teamLeaderId or None,
        extension=extension,
        daily_call_target=payload.dailyCallTarget,
    )
    db.add(new_user)
    db.commit()

    created = (
        db.query(User)
        .options(joinedload(User.branch), joinedload(User.team_leader))
        .filter(User.id == new_user.id)
        .first()
    )
    record_audit_log(
        db,
        "USER_CREATED",
        "User",
        actor_id=actor.id,
        branch_id=created.branch_id,
        entity_id=created.id,
        details={"role": created.role, "extension": created.extension},
        request=request,
    )
    return {"success": True, "data": serialize_user(created)}


@router.patch("/me/presence")
async def update_presence(payload: PresenceBody, actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    if payload.presence not in VALID_PRESENCE:
        raise BadRequestError("Invalid presence value")
    actor.presence = payload.presence
    db.commit()
    await emit_presence_update(
        actor.branch_id,
        actor.team_leader_id,
        {"userId": actor.id, "name": actor.name, "extension": actor.extension, "presence": actor.presence},
    )
    return {
        "success": True,
        "data": {
            "id": actor.id,
            "name": actor.name,
            "branchId": actor.branch_id,
            "teamLeaderId": actor.team_leader_id,
            "extension": actor.extension,
            "presence": actor.presence,
        },
    }


@router.patch("/{user_id}")
def update_user(
    user_id: str,
    payload: UpdateUserBody,
    request: Request,
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    require_roles(actor, ["SUPER_ADMIN", "BRANCH_ADMIN"])
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise NotFoundError("User not found")

    assert_branch_access(actor, target.branch_id)
    if actor.role == "BRANCH_ADMIN" and target.role == "SUPER_ADMIN":
        raise ForbiddenError("Cannot modify a Super Admin")
    if actor.role == "BRANCH_ADMIN" and payload.role in ("SUPER_ADMIN", "BRANCH_ADMIN"):
        raise ForbiddenError("Branch Admins cannot promote users to Admin roles")

    if payload.name is not None:
        target.name = payload.name.strip()
    if payload.phone is not None:
        target.phone = normalize_phone(payload.phone) if payload.phone else None
    if payload.role is not None and payload.role in VALID_ROLES:
        target.role = payload.role
    if payload.teamLeaderId is not None:
        if payload.teamLeaderId:
            tl = db.query(User).filter(User.id == payload.teamLeaderId).first()
            if not tl or tl.role != "TEAM_LEADER" or tl.branch_id != target.branch_id:
                raise BadRequestError("Invalid team leader for this branch")
        target.team_leader_id = payload.teamLeaderId or None
    if payload.dailyCallTarget is not None:
        target.daily_call_target = payload.dailyCallTarget
    if payload.isActive is not None:
        target.is_active = payload.isActive

    db.commit()
    db.refresh(target)
    record_audit_log(db, "USER_UPDATED", "User", actor_id=actor.id, branch_id=target.branch_id, entity_id=target.id, request=request)
    return {"success": True, "data": serialize_user(target)}
