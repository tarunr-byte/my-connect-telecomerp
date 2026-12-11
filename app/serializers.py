from datetime import datetime, timezone
from typing import Optional
from app.models import (
    AuditLog,
    Branch,
    Call,
    CustomerInteraction,
    Disposition,
    FollowUp,
    Lead,
    LeadImportBatch,
    Notification,
    TelephonyConfig,
    User,
)


def iso_dt(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")
    return dt.isoformat()


def serialize_branch_brief(b: Optional[Branch]) -> Optional[dict]:
    if not b:
        return None
    return {"id": b.id, "name": b.name, "code": b.code, "city": b.city}


def serialize_user(u: User, include_sensitive: bool = True) -> dict:
    data = {
        "id": u.id,
        "name": u.name,
        "role": u.role,
        "branchId": u.branch_id,
        "teamLeaderId": u.team_leader_id,
        "extension": u.extension,
        "presence": u.presence,
        "dailyCallTarget": u.daily_call_target,
        "isActive": u.is_active,
        "lastLoginAt": iso_dt(u.last_login_at),
        "createdAt": iso_dt(u.created_at),
        "branch": serialize_branch_brief(u.branch),
        "teamLeader": (
            {"id": u.team_leader.id, "name": u.team_leader.name, "extension": u.team_leader.extension}
            if u.team_leader
            else None
        ),
    }
    if include_sensitive:
        data["email"] = u.email
        data["phone"] = u.phone
    return data


def serialize_lead(l: Lead, call_count: int = 0, followup_count: int = 0) -> dict:
    return {
        "id": l.id,
        "branchId": l.branch_id,
        "fullName": l.full_name,
        "phone": l.phone,
        "alternatePhone": l.alternate_phone,
        "email": l.email,
        "company": l.company,
        "city": l.city,
        "source": l.source,
        "status": l.status,
        "priority": l.priority,
        "estimatedValue": l.estimated_value,
        "notes": l.notes,
        "assignedToId": l.assigned_to_id,
        "teamLeaderId": l.team_leader_id,
        "lastContactedAt": iso_dt(l.last_contacted_at),
        "createdAt": iso_dt(l.created_at),
        "updatedAt": iso_dt(l.updated_at),
        "branch": {"id": l.branch.id, "name": l.branch.name, "code": l.branch.code} if l.branch else None,
        "assignedTo": (
            {
                "id": l.assigned_to.id,
                "name": l.assigned_to.name,
                "extension": l.assigned_to.extension,
                "role": l.assigned_to.role,
            }
            if l.assigned_to
            else None
        ),
        "teamLeader": (
            {
                "id": l.team_leader.id,
                "name": l.team_leader.name,
                "extension": l.team_leader.extension,
            }
            if l.team_leader
            else None
        ),
        "_count": {"calls": call_count, "followUps": followup_count},
    }


def serialize_disposition(d: Optional[Disposition]) -> Optional[dict]:
    if not d:
        return None
    return {
        "id": d.id,
        "callId": d.call_id,
        "leadId": d.lead_id,
        "branchId": d.branch_id,
        "employeeId": d.employee_id,
        "callOutcome": d.call_outcome,
        "leadDisposition": d.lead_disposition,
        "notes": d.notes,
        "nextFollowUpAt": iso_dt(d.next_follow_up_at),
        "createdAt": iso_dt(d.created_at),
    }


def serialize_call(c: Call, allow_audio: bool = False) -> dict:
    has_recording = bool(c.recording_key)
    return {
        "id": c.id,
        "callSid": c.call_sid,
        "branchId": c.branch_id,
        "leadId": c.lead_id,
        "employeeId": c.employee_id,
        "direction": c.direction,
        "virtualNumber": c.virtual_number,
        "customerPhone": c.customer_phone,
        "employeeExtension": c.employee_extension,
        "status": c.status,
        "startedAt": iso_dt(c.started_at),
        "answeredAt": iso_dt(c.answered_at),
        "endedAt": iso_dt(c.ended_at),
        "durationSeconds": c.duration_seconds,
        "isRecorded": c.is_recorded,
        "hasRecording": has_recording,
        "recordingStreamPath": f"/api/v1/recordings/{c.id}/stream" if (allow_audio and has_recording) else None,
        "dispositionSubmitted": c.disposition_submitted,
        "transferredToExt": c.transferred_to_ext,
        "provider": c.provider,
        "branch": {"id": c.branch.id, "name": c.branch.name, "code": c.branch.code} if c.branch else None,
        "employee": (
            {
                "id": c.employee.id,
                "name": c.employee.name,
                "extension": c.employee.extension,
                "role": c.employee.role,
                "teamLeaderId": c.employee.team_leader_id,
            }
            if c.employee
            else None
        ),
        "lead": (
            {
                "id": c.lead.id,
                "fullName": c.lead.full_name,
                "phone": c.lead.phone,
                "company": c.lead.company,
                "status": c.lead.status,
                "notes": c.lead.notes,
            }
            if c.lead
            else None
        ),
        "disposition": serialize_disposition(c.disposition),
    }


def serialize_followup(f: FollowUp) -> dict:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return {
        "id": f.id,
        "branchId": f.branch_id,
        "leadId": f.lead_id,
        "employeeId": f.employee_id,
        "dispositionId": f.disposition_id,
        "scheduledAt": iso_dt(f.scheduled_at),
        "status": f.status,
        "notes": f.notes,
        "completedAt": iso_dt(f.completed_at),
        "isOverdue": f.status == "PENDING" and f.scheduled_at < now,
        "branch": {"id": f.branch.id, "name": f.branch.name, "code": f.branch.code} if f.branch else None,
        "lead": (
            {
                "id": f.lead.id,
                "fullName": f.lead.full_name,
                "phone": f.lead.phone,
                "company": f.lead.company,
                "status": f.lead.status,
            }
            if f.lead
            else None
        ),
        "employee": (
            {"id": f.employee.id, "name": f.employee.name, "extension": f.employee.extension}
            if f.employee
            else None
        ),
    }


def mask_secret(secret: Optional[str]) -> Optional[str]:
    if not secret:
        return None
    if len(secret) <= 6:
        return "******"
    return f"{secret[:3]}••••{secret[-3:]}"


def serialize_telephony_config(cfg: TelephonyConfig, is_super_admin: bool = False) -> dict:
    base = {
        "id": cfg.id,
        "provider": cfg.provider,
        "incomingNumber": cfg.incoming_number,
        "outgoingNumber": cfg.outgoing_number,
        "ivrGreetingText": cfg.ivr_greeting_text,
        "routingMode": cfg.routing_mode,
        "autoRecordAll": cfg.auto_record_all,
        "isActive": cfg.is_active,
        "updatedAt": iso_dt(cfg.updated_at),
    }
    if is_super_admin:
        base.update(
            {
                "accountSid": cfg.account_sid,
                "subdomain": cfg.subdomain,
                "apiKeyMasked": mask_secret(cfg.api_key),
                "apiSecretMasked": mask_secret(cfg.api_secret),
                "webhookSecretMasked": mask_secret(cfg.webhook_secret),
            }
        )
    return base


def serialize_interaction(i: CustomerInteraction) -> dict:
    return {
        "id": i.id,
        "branchId": i.branch_id,
        "leadId": i.lead_id,
        "actorId": i.actor_id,
        "type": i.type,
        "summary": i.summary,
        "createdAt": iso_dt(i.created_at),
        "actor": (
            {"id": i.actor.id, "name": i.actor.name, "role": i.actor.role, "extension": i.actor.extension}
            if i.actor
            else None
        ),
    }


def serialize_import_batch(b: LeadImportBatch) -> dict:
    return {
        "id": b.id,
        "branchId": b.branch_id,
        "uploadedById": b.uploaded_by_id,
        "fileName": b.file_name,
        "totalRows": b.total_rows,
        "importedCount": b.imported_count,
        "duplicateCount": b.duplicate_count,
        "failedCount": b.failed_count,
        "distributionMode": b.distribution_mode,
        "createdAt": iso_dt(b.created_at),
        "branch": {"id": b.branch.id, "name": b.branch.name, "code": b.branch.code} if b.branch else None,
        "uploadedBy": {"id": b.uploaded_by.id, "name": b.uploaded_by.name} if b.uploaded_by else None,
    }


def serialize_notification(n: Notification) -> dict:
    return {
        "id": n.id,
        "userId": n.user_id,
        "branchId": n.branch_id,
        "title": n.title,
        "body": n.body,
        "type": n.type,
        "referenceId": n.reference_id,
        "isRead": n.is_read,
        "createdAt": iso_dt(n.created_at),
    }


def serialize_audit_log(a: AuditLog) -> dict:
    return {
        "id": a.id,
        "actorId": a.actor_id,
        "branchId": a.branch_id,
        "action": a.action,
        "entityType": a.entity_type,
        "entityId": a.entity_id,
        "details": a.details,
        "createdAt": iso_dt(a.created_at),
        "actor": (
            {"id": a.actor.id, "name": a.actor.name, "role": a.actor.role, "extension": a.actor.extension}
            if a.actor
            else None
        ),
        "branch": {"id": a.branch.id, "code": a.branch.code, "name": a.branch.name} if a.branch else None,
    }
