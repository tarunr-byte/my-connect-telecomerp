from typing import Optional
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session
from app.database import get_db
from app.errors import BadRequestError, ConflictError, NotFoundError
from app.models import Branch, Call, Lead, User
from app.security import assert_branch_access, get_current_actor, record_audit_log, require_roles
from app.serializers import iso_dt

router = APIRouter(prefix="/api/v1/branches", tags=["branches"])


class CreateBranchBody(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str = Field(min_length=2, max_length=100)
    code: str = Field(min_length=2, max_length=10)
    city: str = Field(min_length=2, max_length=80)
    state: Optional[str] = None
    address: Optional[str] = None
    extensionPrefix: int = Field(ge=1000, le=9000)


class UpdateBranchBody(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=100)
    city: Optional[str] = Field(default=None, min_length=2, max_length=80)
    state: Optional[str] = None
    address: Optional[str] = None
    isActive: Optional[bool] = None


def serialize_branch_row(b: Branch, db: Session) -> dict:
    return {
        "id": b.id,
        "name": b.name,
        "code": b.code,
        "city": b.city,
        "state": b.state,
        "address": b.address,
        "extensionPrefix": b.extension_prefix,
        "nextExtensionSeq": b.next_extension_seq,
        "isActive": b.is_active,
        "createdAt": iso_dt(b.created_at),
        "_count": {
            "users": db.query(User).filter(User.branch_id == b.id).count(),
            "leads": db.query(Lead).filter(Lead.branch_id == b.id).count(),
            "calls": db.query(Call).filter(Call.branch_id == b.id).count(),
        },
    }


@router.get("")
def list_branches(actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    q = db.query(Branch)
    if actor.role != "SUPER_ADMIN":
        q = q.filter(Branch.id == (actor.branch_id or "__none__"))
    branches = q.order_by(Branch.extension_prefix.asc()).all()
    return {"success": True, "data": [serialize_branch_row(b, db) for b in branches]}


@router.get("/{branch_id}")
def get_branch(branch_id: str, actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    assert_branch_access(actor, branch_id)
    branch = db.query(Branch).filter(Branch.id == branch_id).first()
    if not branch:
        raise NotFoundError("Branch not found")
    return {"success": True, "data": serialize_branch_row(branch, db)}


@router.post("", status_code=201)
def create_branch(
    payload: CreateBranchBody,
    request: Request,
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    require_roles(actor, ["SUPER_ADMIN"])
    extras = payload.model_extra or {}
    if any(k in extras for k in ("incomingNumber", "outgoingNumber", "telephonyProvider")):
        raise BadRequestError(
            "Branches cannot maintain separate telephony provider accounts or virtual numbers",
            "BRANCH_TELEPHONY_FORBIDDEN",
        )

    code = payload.code.strip().upper()
    if db.query(Branch).filter((Branch.code == code) | (Branch.extension_prefix == payload.extensionPrefix)).first():
        raise ConflictError("Branch code or extension prefix already exists", "UNIQUE_CONSTRAINT")

    branch = Branch(
        name=payload.name.strip(),
        code=code,
        city=payload.city.strip(),
        state=payload.state.strip() if payload.state else None,
        address=payload.address.strip() if payload.address else None,
        extension_prefix=payload.extensionPrefix,
        next_extension_seq=1,
        is_active=True,
    )
    db.add(branch)
    db.commit()
    db.refresh(branch)

    record_audit_log(
        db,
        "BRANCH_CREATED",
        "Branch",
        actor_id=actor.id,
        branch_id=branch.id,
        entity_id=branch.id,
        details={"code": branch.code, "extensionPrefix": branch.extension_prefix},
        request=request,
    )
    return {"success": True, "data": serialize_branch_row(branch, db)}


@router.patch("/{branch_id}")
def update_branch(
    branch_id: str,
    payload: UpdateBranchBody,
    request: Request,
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    require_roles(actor, ["SUPER_ADMIN"])
    branch = db.query(Branch).filter(Branch.id == branch_id).first()
    if not branch:
        raise NotFoundError("Branch not found")

    if payload.name is not None:
        branch.name = payload.name.strip()
    if payload.city is not None:
        branch.city = payload.city.strip()
    if payload.state is not None:
        branch.state = payload.state.strip() or None
    if payload.address is not None:
        branch.address = payload.address.strip() or None
    if payload.isActive is not None:
        branch.is_active = payload.isActive

    db.commit()
    db.refresh(branch)
    record_audit_log(db, "BRANCH_UPDATED", "Branch", actor_id=actor.id, branch_id=branch.id, entity_id=branch.id, request=request)
    return {"success": True, "data": serialize_branch_row(branch, db)}
