from typing import Optional
from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session, joinedload
from app.database import get_db
from app.errors import ForbiddenError, NotFoundError
from app.models import Call, User
from app.security import (
    assert_branch_access,
    can_access_recordings,
    get_current_actor,
    record_audit_log,
    resolve_branch_filter,
)
from app.serializers import iso_dt
from app.storage import read_recording, recording_exists

router = APIRouter(prefix="/api/v1/recordings", tags=["recordings"])


@router.get("")
def list_recordings(
    branchId: Optional[str] = Query(default=None),
    request: Request = None,
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    if not can_access_recordings(actor.role):
        record_audit_log(
            db,
            "UNAUTHORIZED_RECORDING_LIST_ATTEMPT",
            "Recording",
            actor_id=actor.id,
            branch_id=actor.branch_id,
            request=request,
        )
        raise ForbiddenError(
            "Employees and Team Leaders are not permitted to access call recordings",
            "RECORDING_ACCESS_DENIED",
        )

    resolved = resolve_branch_filter(actor, branchId)
    q = (
        db.query(Call)
        .options(joinedload(Call.branch), joinedload(Call.employee), joinedload(Call.lead), joinedload(Call.disposition))
        .filter(Call.is_recorded.is_(True), Call.recording_key.isnot(None))
    )
    if resolved:
        q = q.filter(Call.branch_id == resolved)

    calls = q.order_by(Call.started_at.desc()).limit(100).all()
    return {
        "success": True,
        "data": [
            {
                "id": c.id,
                "callSid": c.call_sid,
                "branchId": c.branch_id,
                "direction": c.direction,
                "virtualNumber": c.virtual_number,
                "customerPhone": c.customer_phone,
                "employeeExtension": c.employee_extension,
                "durationSeconds": c.duration_seconds,
                "recordingMimeType": c.recording_mime_type,
                "startedAt": iso_dt(c.started_at),
                "streamPath": f"/api/v1/recordings/{c.id}/stream",
                "branch": {"id": c.branch.id, "name": c.branch.name, "code": c.branch.code} if c.branch else None,
                "employee": {"id": c.employee.id, "name": c.employee.name, "extension": c.employee.extension}
                if c.employee
                else None,
                "lead": {"id": c.lead.id, "fullName": c.lead.full_name, "company": c.lead.company} if c.lead else None,
            }
            for c in calls
        ],
    }


@router.get("/{call_id}/stream")
def stream_recording(
    call_id: str,
    request: Request,
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    if not can_access_recordings(actor.role):
        record_audit_log(
            db,
            "UNAUTHORIZED_RECORDING_ACCESS_ATTEMPT",
            "Call",
            actor_id=actor.id,
            branch_id=actor.branch_id,
            entity_id=call_id,
            request=request,
        )
        raise ForbiddenError(
            "Recording playback is restricted exclusively to authorized administrators",
            "RECORDING_ACCESS_DENIED",
        )

    call = db.query(Call).filter(Call.id == call_id).first()
    if not call or not call.is_recorded or not call.recording_key:
        raise NotFoundError("Recording not found for this call")

    assert_branch_access(actor, call.branch_id)
    if not recording_exists(call.recording_key):
        raise NotFoundError("Recording audio file is missing from private storage")

    audio_bytes = read_recording(call.recording_key)
    record_audit_log(
        db,
        "RECORDING_ACCESSED",
        "Call",
        actor_id=actor.id,
        branch_id=call.branch_id,
        entity_id=call.id,
        request=request,
    )
    return Response(
        content=audio_bytes,
        media_type=call.recording_mime_type or "audio/wav",
        headers={"Cache-Control": "private, no-store"},
    )
