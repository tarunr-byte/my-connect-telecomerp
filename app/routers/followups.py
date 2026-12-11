from datetime import datetime, timezone
from typing import Optional
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload
from app.database import get_db
from app.errors import BadRequestError, ForbiddenError, NotFoundError
from app.models import CustomerInteraction, FollowUp, Lead, User
from app.security import assert_branch_access, get_current_actor, resolve_branch_filter
from app.serializers import serialize_followup

router = APIRouter(prefix="/api/v1/followups", tags=["followups"])


class CreateFollowUpBody(BaseModel):
    leadId: str
    scheduledAt: str
    notes: Optional[str] = None


class UpdateFollowUpBody(BaseModel):
    status: Optional[str] = None
    scheduledAt: Optional[str] = None
    notes: Optional[str] = None


def parse_iso(raw: str) -> datetime:
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    except ValueError:
        raise BadRequestError("Invalid ISO datetime format")


@router.get("")
def list_followups(
    branchId: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    overdue: Optional[str] = Query(default=None),
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    resolved = resolve_branch_filter(actor, branchId)
    q = db.query(FollowUp).options(joinedload(FollowUp.branch), joinedload(FollowUp.lead), joinedload(FollowUp.employee))
    if resolved:
        q = q.filter(FollowUp.branch_id == resolved)

    if actor.role == "EMPLOYEE":
        q = q.filter(FollowUp.employee_id == actor.id)
    elif actor.role == "TEAM_LEADER":
        team_ids = [u.id for u in db.query(User.id).filter(User.team_leader_id == actor.id).all()]
        q = q.filter(or_(FollowUp.employee_id == actor.id, FollowUp.employee_id.in_(team_ids)))

    if status in ("PENDING", "COMPLETED", "MISSED", "CANCELLED"):
        q = q.filter(FollowUp.status == status)
    if overdue == "true":
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        q = q.filter(FollowUp.status == "PENDING", FollowUp.scheduled_at < now)

    items = q.order_by(FollowUp.scheduled_at.asc()).all()
    return {"success": True, "data": [serialize_followup(f) for f in items]}


@router.post("", status_code=201)
def create_followup(payload: CreateFollowUpBody, actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    lead = db.query(Lead).filter(Lead.id == payload.leadId).first()
    if not lead:
        raise NotFoundError("Lead not found")
    assert_branch_access(actor, lead.branch_id)
    if actor.role == "EMPLOYEE" and lead.assigned_to_id != actor.id:
        raise ForbiddenError("Cannot schedule follow-up for an unassigned lead")

    scheduled = parse_iso(payload.scheduledAt)
    fu = FollowUp(
        branch_id=lead.branch_id,
        lead_id=lead.id,
        employee_id=lead.assigned_to_id or actor.id,
        scheduled_at=scheduled,
        notes=payload.notes.strip() if payload.notes else None,
    )
    db.add(fu)
    db.add(
        CustomerInteraction(
            branch_id=lead.branch_id,
            lead_id=lead.id,
            actor_id=actor.id,
            type="FOLLOW_UP_SCHEDULED",
            summary=f"Follow-up scheduled for {scheduled.isoformat()}Z.",
        )
    )
    db.commit()
    created = (
        db.query(FollowUp)
        .options(joinedload(FollowUp.branch), joinedload(FollowUp.lead), joinedload(FollowUp.employee))
        .filter(FollowUp.id == fu.id)
        .first()
    )
    return {"success": True, "data": serialize_followup(created)}


@router.patch("/{followup_id}")
def update_followup(
    followup_id: str,
    payload: UpdateFollowUpBody,
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    fu = db.query(FollowUp).filter(FollowUp.id == followup_id).first()
    if not fu:
        raise NotFoundError("Follow-up not found")
    assert_branch_access(actor, fu.branch_id)
    if actor.role == "EMPLOYEE" and fu.employee_id != actor.id:
        raise ForbiddenError("Cannot update another employee follow-up")

    if payload.status in ("PENDING", "COMPLETED", "MISSED", "CANCELLED"):
        fu.status = payload.status
        if payload.status == "COMPLETED":
            fu.completed_at = datetime.now(timezone.utc).replace(tzinfo=None)
            db.add(
                CustomerInteraction(
                    branch_id=fu.branch_id,
                    lead_id=fu.lead_id,
                    actor_id=actor.id,
                    type="FOLLOW_UP_COMPLETED",
                    summary=f"Follow-up marked completed by {actor.name}.",
                )
            )
    if payload.scheduledAt is not None:
        fu.scheduled_at = parse_iso(payload.scheduledAt)
    if payload.notes is not None:
        fu.notes = payload.notes.strip() or None

    db.commit()
    updated = (
        db.query(FollowUp)
        .options(joinedload(FollowUp.branch), joinedload(FollowUp.lead), joinedload(FollowUp.employee))
        .filter(FollowUp.id == fu.id)
        .first()
    )
    return {"success": True, "data": serialize_followup(updated)}
