from datetime import datetime, timezone
from typing import Optional
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload
from app.database import get_db
from app.errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.models import Call, CustomerInteraction, Disposition, FollowUp, Lead, User
from app.realtime import emit_call_event, emit_presence_update
from app.security import (
    assert_branch_access,
    can_access_recordings,
    get_current_actor,
    record_audit_log,
    resolve_branch_filter,
)
from app.serializers import serialize_call, serialize_disposition, serialize_followup

router = APIRouter(prefix="/api/v1/calls", tags=["calls"])

VALID_OUTCOMES = {"CONNECTED", "NO_ANSWER", "BUSY", "SWITCHED_OFF", "WRONG_NUMBER", "VOICEMAIL"}
VALID_DISPOSITIONS = {
    "INTERESTED",
    "CALLBACK_SCHEDULED",
    "NOT_INTERESTED",
    "CONVERTED",
    "DO_NOT_CALL",
    "INFORMATION_SHARED",
    "NO_CONTACT",
}


class DispositionBody(BaseModel):
    callOutcome: str
    leadDisposition: str
    notes: str = Field(min_length=2, max_length=2000)
    nextFollowUpAt: Optional[str] = None
    leadNameForManualCall: Optional[str] = None
    companyForManualCall: Optional[str] = None
    cityForManualCall: Optional[str] = None


def map_disposition_to_lead_status(disp: str) -> str:
    return {
        "CONVERTED": "CONVERTED",
        "CALLBACK_SCHEDULED": "FOLLOW_UP",
        "INTERESTED": "QUALIFIED",
        "NOT_INTERESTED": "LOST",
        "DO_NOT_CALL": "DND",
    }.get(disp, "CONTACTED")


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@router.get("/active")
def list_active_calls(
    branchId: Optional[str] = Query(default=None),
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    resolved = resolve_branch_filter(actor, branchId)
    q = (
        db.query(Call)
        .options(joinedload(Call.branch), joinedload(Call.employee), joinedload(Call.lead), joinedload(Call.disposition))
        .filter(Call.status.in_(["INITIATED", "RINGING", "IN_PROGRESS", "ON_HOLD"]))
    )
    if resolved:
        q = q.filter(Call.branch_id == resolved)
    if actor.role == "EMPLOYEE":
        q = q.filter(Call.employee_id == actor.id)
    elif actor.role == "TEAM_LEADER":
        team_ids = [u.id for u in db.query(User.id).filter(User.team_leader_id == actor.id).all()]
        q = q.filter(or_(Call.employee_id == actor.id, Call.employee_id.in_(team_ids)))

    calls = q.order_by(Call.started_at.desc()).all()
    return {"success": True, "data": [serialize_call(c, allow_audio=False) for c in calls]}


@router.get("")
def list_calls(
    branchId: Optional[str] = Query(default=None),
    employeeId: Optional[str] = Query(default=None),
    direction: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=100),
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    resolved = resolve_branch_filter(actor, branchId)
    q = db.query(Call).options(
        joinedload(Call.branch), joinedload(Call.employee), joinedload(Call.lead), joinedload(Call.disposition)
    )
    if resolved:
        q = q.filter(Call.branch_id == resolved)

    if actor.role == "EMPLOYEE":
        q = q.filter(Call.employee_id == actor.id)
    elif actor.role == "TEAM_LEADER":
        team_ids = [u.id for u in db.query(User.id).filter(User.team_leader_id == actor.id).all()]
        q = q.filter(or_(Call.employee_id == actor.id, Call.employee_id.in_(team_ids)))
    elif employeeId:
        q = q.filter(Call.employee_id == employeeId)

    if direction in ("INBOUND", "OUTBOUND"):
        q = q.filter(Call.direction == direction)
    if status:
        q = q.filter(Call.status == status)

    total = q.count()
    items = q.order_by(Call.started_at.desc()).offset((page - 1) * limit).limit(limit).all()
    allow_audio = can_access_recordings(actor.role)

    return {
        "success": True,
        "data": {
            "items": [serialize_call(c, allow_audio=allow_audio) for c in items],
            "pagination": {"page": page, "limit": limit, "total": total, "pages": max(1, (total + limit - 1) // limit)},
        },
    }


@router.post("/{call_id}/disposition", status_code=201)
async def submit_disposition(
    call_id: str,
    payload: DispositionBody,
    request: Request,
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    if payload.callOutcome not in VALID_OUTCOMES:
        raise BadRequestError("Invalid callOutcome")
    if payload.leadDisposition not in VALID_DISPOSITIONS:
        raise BadRequestError("Invalid leadDisposition")
    if payload.leadDisposition == "CALLBACK_SCHEDULED" and not payload.nextFollowUpAt:
        raise BadRequestError("nextFollowUpAt is required when scheduling a callback")

    call = db.query(Call).options(joinedload(Call.employee)).filter(Call.id == call_id).first()
    if not call:
        raise NotFoundError("Call not found")
    assert_branch_access(actor, call.branch_id)
    if actor.role == "EMPLOYEE" and call.employee_id != actor.id:
        raise ForbiddenError("Cannot submit disposition for another employee call")
    if call.disposition_submitted:
        raise ConflictError("Disposition has already been submitted for this call")
    if call.status in ("INITIATED", "RINGING", "IN_PROGRESS", "ON_HOLD"):
        raise ConflictError("End the active call before submitting its disposition")

    next_fu_dt = None
    if payload.nextFollowUpAt:
        try:
            dt = datetime.fromisoformat(payload.nextFollowUpAt.replace("Z", "+00:00"))
            next_fu_dt = dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt
        except ValueError:
            raise BadRequestError("Invalid nextFollowUpAt datetime")

    target_status = map_disposition_to_lead_status(payload.leadDisposition)
    lead = db.query(Lead).filter(Lead.id == call.lead_id).first() if call.lead_id else None
    if not lead:
        lead = db.query(Lead).filter(Lead.branch_id == call.branch_id, Lead.phone == call.customer_phone).first()
        if not lead:
            lead = Lead(
                branch_id=call.branch_id,
                full_name=payload.leadNameForManualCall.strip()
                if payload.leadNameForManualCall
                else f"Caller {call.customer_phone}",
                phone=call.customer_phone,
                company=payload.companyForManualCall.strip() if payload.companyForManualCall else None,
                city=payload.cityForManualCall.strip() if payload.cityForManualCall else None,
                source="INBOUND_CALL" if call.direction == "INBOUND" else "MANUAL_CALL",
                status=target_status,
                assigned_to_id=call.employee_id,
                team_leader_id=call.employee.team_leader_id if call.employee else None,
                last_contacted_at=utc_now(),
            )
            db.add(lead)
            db.flush()

    lead.status = target_status
    lead.last_contacted_at = utc_now()
    lead.notes = payload.notes.strip()

    disposition = Disposition(
        call_id=call.id,
        lead_id=lead.id,
        branch_id=call.branch_id,
        employee_id=call.employee_id,
        call_outcome=payload.callOutcome,
        lead_disposition=payload.leadDisposition,
        notes=payload.notes.strip(),
        next_follow_up_at=next_fu_dt,
    )
    db.add(disposition)
    db.flush()

    follow_up = None
    if next_fu_dt:
        follow_up = FollowUp(
            branch_id=call.branch_id,
            lead_id=lead.id,
            employee_id=call.employee_id,
            disposition_id=disposition.id,
            scheduled_at=next_fu_dt,
            notes=payload.notes.strip(),
        )
        db.add(follow_up)

    interaction_type = (
        "CALL_MISSED"
        if call.status == "MISSED"
        else "CALL_INBOUND" if call.direction == "INBOUND" else "CALL_OUTBOUND"
    )
    db.add(
        CustomerInteraction(
            branch_id=call.branch_id,
            lead_id=lead.id,
            actor_id=actor.id,
            type=interaction_type,
            summary=(
                f"{call.direction} call ({call.duration_seconds}s) - "
                f"{payload.callOutcome} / {payload.leadDisposition}: {payload.notes.strip()}"
            ),
        )
    )
    if follow_up:
        db.add(
            CustomerInteraction(
                branch_id=call.branch_id,
                lead_id=lead.id,
                actor_id=actor.id,
                type="FOLLOW_UP_SCHEDULED",
                summary=f"Next follow-up scheduled for {next_fu_dt.isoformat()}Z.",
            )
        )

    call.lead_id = lead.id
    call.disposition_submitted = True
    if call.employee:
        call.employee.presence = "ONLINE"
    db.commit()

    if call.employee:
        await emit_presence_update(
            call.branch_id,
            call.employee.team_leader_id,
            {
                "userId": call.employee.id,
                "name": call.employee.name,
                "extension": call.employee.extension,
                "presence": "ONLINE",
            },
        )
    await emit_call_event(
        call.branch_id,
        call.employee.team_leader_id if call.employee else None,
        call.employee_id,
        "call:disposition_submitted",
        {"callId": call.id, "disposition": serialize_disposition(disposition)},
    )
    record_audit_log(
        db,
        "DISPOSITION_SUBMITTED",
        "Disposition",
        actor_id=actor.id,
        branch_id=call.branch_id,
        entity_id=disposition.id,
        details={"callId": call.id, "outcome": payload.callOutcome, "leadDisposition": payload.leadDisposition},
        request=request,
    )

    loaded_fu = None
    if follow_up:
        loaded_fu = (
            db.query(FollowUp)
            .options(joinedload(FollowUp.branch), joinedload(FollowUp.lead), joinedload(FollowUp.employee))
            .filter(FollowUp.id == follow_up.id)
            .first()
        )
    return {
        "success": True,
        "data": {
            "disposition": serialize_disposition(disposition),
            "followUp": serialize_followup(loaded_fu) if loaded_fu else None,
        },
    }
