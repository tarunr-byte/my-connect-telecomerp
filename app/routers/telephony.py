import json
import secrets
from datetime import datetime, timezone
from typing import Optional
from fastapi import APIRouter, Body, Depends, File, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, joinedload
from app.config import STORAGE_LOCAL_DIR, WEBHOOK_SECRET
from app.database import get_db
from app.errors import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
)
from app.models import Branch, Call, CustomerInteraction, Lead, TelephonyConfig, User
from app.phone_utils import is_valid_phone, normalize_phone
from app.realtime import emit_call_event, emit_presence_update, sio
from app.routers.notifications import dispatch_notification
from app.security import (
    assert_branch_access,
    get_current_actor,
    record_audit_log,
    require_roles,
    resolve_branch_filter,
)
from app.serializers import serialize_call, serialize_telephony_config
from app.storage import generate_synthetic_wav_recording, save_recording
from app.telephony_provider import (
    dispatch_provider_outbound_call,
    download_provider_recording,
    test_telephony_provider_connection,
)

router = APIRouter(prefix="/api/v1/telephony", tags=["telephony"])

VALID_PROVIDERS = {"SIMULATOR", "EXOTEL", "PLIVO"}
VALID_ROUTING = {"CRM_OWNER_FIRST", "EXTENSION_DIRECT", "ROUND_ROBIN_FALLBACK"}


class UpdateTelephonyBody(BaseModel):
    provider: str
    accountSid: Optional[str] = None
    apiKey: Optional[str] = None
    apiSecret: Optional[str] = None
    subdomain: Optional[str] = None
    incomingNumber: str = Field(min_length=7, max_length=20)
    outgoingNumber: str = Field(min_length=7, max_length=20)
    ivrGreetingText: Optional[str] = None
    routingMode: Optional[str] = None
    autoRecordAll: Optional[bool] = None
    webhookSecret: Optional[str] = None
    isActive: Optional[bool] = None


class OutboundBody(BaseModel):
    leadId: Optional[str] = None
    customerPhone: Optional[str] = None


class SimulateInboundBody(BaseModel):
    customerPhone: str = Field(min_length=7, max_length=20)
    targetExtension: Optional[str] = None
    branchCode: Optional[str] = None


class EndCallBody(BaseModel):
    outcomeStatus: str = "COMPLETED"
    simulatedDurationSeconds: Optional[int] = Field(default=None, ge=0, le=14400)


class TransferBody(BaseModel):
    targetExtension: str = Field(min_length=2, max_length=10)
    transferNote: Optional[str] = Field(default=None, max_length=400)


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def get_central_config(db: Session) -> TelephonyConfig:
    cfg = db.query(TelephonyConfig).filter(TelephonyConfig.id == "CENTRAL_TELEPHONY").first()
    if not cfg:
        raise NotFoundError("Central telephony configuration is not initialized")
    return cfg


async def extract_webhook_payload(request: Request) -> dict:
    ct = (request.headers.get("content-type") or "").lower()
    if "application/json" in ct:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    form = await request.form()
    return dict(form)


def verify_webhook_secret(request: Request, cfg: TelephonyConfig) -> None:
    secret = request.headers.get("x-webhook-secret") or request.query_params.get("secret")
    if cfg.webhook_secret and secret not in (cfg.webhook_secret, WEBHOOK_SECRET):
        raise UnauthorizedError("Invalid webhook secret")


@router.post("/webhooks/exotel")
async def exotel_webhook(request: Request, db: Session = Depends(get_db)):
    cfg = get_central_config(db)
    verify_webhook_secret(request, cfg)
    data = await extract_webhook_payload(request)

    call_sid = str(data.get("CallSid") or "")
    status_raw = str(data.get("Status") or data.get("CallStatus") or "").upper()
    duration = int(float(data.get("DialCallDuration") or data.get("Duration") or 0))
    recording_url = str(data.get("RecordingUrl") or "").strip()
    if not call_sid:
        raise BadRequestError("CallSid is required")

    call = db.query(Call).options(joinedload(Call.employee)).filter(Call.call_sid == call_sid).first()
    if not call and data.get("From"):
        caller_phone = normalize_phone(str(data.get("From")))
        matched_lead = db.query(Lead).filter(Lead.phone == caller_phone).first()
        agent = (
            db.query(User).filter(User.id == matched_lead.assigned_to_id).first()
            if (matched_lead and matched_lead.assigned_to_id)
            else db.query(User).filter(User.is_active.is_(True), User.branch_id.isnot(None)).order_by(User.extension.asc()).first()
        )
        if agent and agent.branch_id:
            call = Call(
                call_sid=call_sid,
                branch_id=agent.branch_id,
                lead_id=matched_lead.id if matched_lead else None,
                employee_id=agent.id,
                direction="INBOUND",
                virtual_number=cfg.incoming_number,
                customer_phone=caller_phone,
                employee_extension=agent.extension,
                status="RINGING",
                is_recorded=cfg.auto_record_all,
                provider="EXOTEL",
            )
            db.add(call)
            db.commit()
            call = (
                db.query(Call)
                .options(joinedload(Call.employee), joinedload(Call.lead), joinedload(Call.branch), joinedload(Call.disposition))
                .filter(Call.id == call.id)
                .first()
            )
            await emit_call_event(
                call.branch_id,
                agent.team_leader_id,
                call.employee_id,
                "call:incoming",
                {"call": serialize_call(call), "centralIncomingNumber": cfg.incoming_number},
            )

    if not call:
        return {"success": True, "data": {"ignored": True}}

    status_map = {
        "RINGING": "RINGING",
        "IN-PROGRESS": "IN_PROGRESS",
        "COMPLETED": "COMPLETED",
        "FAILED": "FAILED",
        "BUSY": "BUSY",
        "NO-ANSWER": "NO_ANSWER",
    }
    mapped_status = status_map.get(status_raw, "COMPLETED")
    is_terminal = mapped_status in ("COMPLETED", "FAILED", "BUSY", "NO_ANSWER", "MISSED")

    if recording_url and not call.recording_key:
        downloaded = await download_provider_recording(cfg, recording_url)
        if downloaded:
            buf, ext, mime = downloaded
            call.recording_key = save_recording(call.id, buf, ext)
            call.recording_mime_type = mime
            call.is_recorded = True
    elif is_terminal and mapped_status == "COMPLETED" and cfg.auto_record_all and not call.recording_key:
        call.recording_key = generate_synthetic_wav_recording(call.id, 3)
        call.recording_mime_type = "audio/wav"
        call.is_recorded = True

    call.status = mapped_status
    call.duration_seconds = duration
    if is_terminal:
        call.ended_at = utc_now()
    call.provider_payload = json.dumps(data)
    db.commit()

    if is_terminal:
        await emit_call_event(
            call.branch_id,
            call.employee.team_leader_id if call.employee else None,
            call.employee_id,
            "call:ended",
            {"call": serialize_call(call), "requiresDisposition": not call.disposition_submitted},
        )
    return {"success": True, "data": {"callId": call.id, "status": call.status, "isRecorded": call.is_recorded}}


@router.post("/webhooks/plivo")
async def plivo_webhook(request: Request, db: Session = Depends(get_db)):
    cfg = get_central_config(db)
    verify_webhook_secret(request, cfg)
    data = await extract_webhook_payload(request)

    call_sid = str(data.get("CallUUID") or data.get("RequestUUID") or "")
    event_raw = str(data.get("CallStatus") or data.get("Event") or "").upper()
    duration = int(float(data.get("Duration") or 0))
    if not call_sid:
        raise BadRequestError("CallUUID is required")

    call = db.query(Call).options(joinedload(Call.employee)).filter(Call.call_sid == call_sid).first()
    if not call:
        return {"success": True, "data": {"ignored": True}}

    status_map = {
        "RINGING": "RINGING",
        "ANSWER": "IN_PROGRESS",
        "COMPLETED": "COMPLETED",
        "BUSY": "BUSY",
        "NO_ANSWER": "NO_ANSWER",
        "FAILED": "FAILED",
    }
    mapped_status = status_map.get(event_raw, "COMPLETED")
    is_terminal = mapped_status in ("COMPLETED", "FAILED", "BUSY", "NO_ANSWER", "MISSED")

    call.status = mapped_status
    call.duration_seconds = duration
    if is_terminal:
        call.ended_at = utc_now()
    call.provider_payload = json.dumps(data)
    db.commit()

    if is_terminal:
        await emit_call_event(
            call.branch_id,
            call.employee.team_leader_id if call.employee else None,
            call.employee_id,
            "call:ended",
            {"call": serialize_call(call), "requiresDisposition": not call.disposition_submitted},
        )
    return {"success": True, "data": {"callId": call.id, "status": call.status}}


@router.get("/config")
def read_config(actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    cfg = get_central_config(db)
    return {"success": True, "data": serialize_telephony_config(cfg, is_super_admin=(actor.role == "SUPER_ADMIN"))}


@router.put("/config")
def update_config(
    payload: UpdateTelephonyBody,
    request: Request,
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    require_roles(actor, ["SUPER_ADMIN"])
    if payload.provider not in VALID_PROVIDERS:
        raise BadRequestError("Invalid telephony provider")
    if not is_valid_phone(payload.incomingNumber) or not is_valid_phone(payload.outgoingNumber):
        raise BadRequestError("Both incoming and outgoing virtual numbers must be valid phone numbers")

    inc_num = normalize_phone(payload.incomingNumber)
    out_num = normalize_phone(payload.outgoingNumber)
    if inc_num == out_num:
        raise BadRequestError("Incoming and outgoing central virtual numbers must be two distinct numbers (Business Rule #2)")

    cfg = get_central_config(db)
    cfg.provider = payload.provider
    if payload.accountSid is not None:
        cfg.account_sid = payload.accountSid
    if payload.apiKey:
        cfg.api_key = payload.apiKey
    if payload.apiSecret:
        cfg.api_secret = payload.apiSecret
    if payload.subdomain is not None:
        cfg.subdomain = payload.subdomain
    cfg.incoming_number = inc_num
    cfg.outgoing_number = out_num
    if payload.ivrGreetingText is not None:
        cfg.ivr_greeting_text = payload.ivrGreetingText
    if payload.routingMode and payload.routingMode in VALID_ROUTING:
        cfg.routing_mode = payload.routingMode
    if payload.autoRecordAll is not None:
        cfg.auto_record_all = payload.autoRecordAll
    if payload.webhookSecret:
        cfg.webhook_secret = payload.webhookSecret
    if payload.isActive is not None:
        cfg.is_active = payload.isActive
    cfg.updated_by_id = actor.id
    db.commit()
    db.refresh(cfg)

    record_audit_log(
        db,
        "CENTRAL_TELEPHONY_UPDATED",
        "TelephonyConfig",
        actor_id=actor.id,
        entity_id=cfg.id,
        details={"provider": cfg.provider, "incomingNumber": inc_num, "outgoingNumber": out_num},
        request=request,
    )
    return {"success": True, "data": serialize_telephony_config(cfg, is_super_admin=True)}


@router.get("/diagnostics")
def telephony_diagnostics(request: Request, actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    require_roles(actor, ["SUPER_ADMIN"])
    cfg = get_central_config(db)
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or "localhost:8000"
    base_url = f"{proto}://{host}"

    active_calls = db.query(Call).filter(Call.status.in_(["INITIATED", "RINGING", "IN_PROGRESS", "ON_HOLD"])).count()
    recorded_calls = db.query(Call).filter(Call.is_recorded.is_(True), Call.recording_key.isnot(None)).count()
    clients = len(sio.manager.rooms.get("/", {}).get("", [])) if hasattr(sio.manager, "rooms") else 0

    return {
        "success": True,
        "data": {
            "provider": cfg.provider,
            "centralIncomingNumber": cfg.incoming_number,
            "centralOutgoingNumber": cfg.outgoing_number,
            "realtimeSocketClients": clients,
            "activeCallsCount": active_calls,
            "recordedCallsCount": recorded_calls,
            "storageDriver": f"local ({STORAGE_LOCAL_DIR.name})",
            "webhooks": {
                "exotelStatusUrl": f"{base_url}/api/v1/telephony/webhooks/exotel",
                "plivoVoiceUrl": f"{base_url}/api/v1/telephony/webhooks/plivo",
            },
        },
    }


@router.post("/diagnostics/test")
async def test_diagnostics(actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    require_roles(actor, ["SUPER_ADMIN"])
    cfg = get_central_config(db)
    res = await test_telephony_provider_connection(cfg)
    return {"success": True, "data": res}


@router.get("/extensions")
def list_extensions(
    branchId: Optional[str] = Query(default=None),
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    resolved = resolve_branch_filter(actor, branchId)
    q = db.query(User).options(joinedload(User.branch)).filter(User.is_active.is_(True))
    if resolved:
        q = q.filter(User.branch_id == resolved)
    else:
        q = q.filter(User.role != "SUPER_ADMIN")
    users = q.order_by(User.extension.asc()).all()
    return {
        "success": True,
        "data": [
            {
                "id": u.id,
                "name": u.name,
                "extension": u.extension,
                "role": u.role,
                "presence": u.presence,
                "branchId": u.branch_id,
                "branch": {"id": u.branch.id, "name": u.branch.name, "code": u.branch.code} if u.branch else None,
            }
            for u in users
        ],
    }


@router.post("/calls/outbound", status_code=201)
async def initiate_outbound(
    payload: OutboundBody,
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    if not payload.leadId and not payload.customerPhone:
        raise BadRequestError("Provide either leadId or customerPhone")

    cfg = get_central_config(db)
    if not cfg.is_active:
        raise ConflictError("Central telephony service is currently disabled")

    pending = (
        db.query(Call)
        .filter(
            Call.employee_id == actor.id,
            Call.disposition_submitted.is_(False),
            Call.status.in_(["COMPLETED", "MISSED", "NO_ANSWER", "BUSY", "FAILED"]),
        )
        .first()
    )
    if pending:
        raise ConflictError(
            "Submit the mandatory call disposition for your previous call before dialing again",
            "DISPOSITION_REQUIRED",
            {"pendingCallId": pending.id},
        )

    target_branch_id = actor.branch_id
    resolved_lead = None
    if payload.leadId:
        resolved_lead = db.query(Lead).filter(Lead.id == payload.leadId).first()
        if not resolved_lead:
            raise NotFoundError("Lead not found")
        assert_branch_access(actor, resolved_lead.branch_id)
        target_branch_id = resolved_lead.branch_id

    raw_phone = payload.customerPhone or (resolved_lead.phone if resolved_lead else "")
    if not is_valid_phone(raw_phone):
        raise BadRequestError("Valid customer phone number is required")
    customer_phone = normalize_phone(raw_phone)

    if not target_branch_id:
        raise BadRequestError("Outbound calls require a branch-scoped user or lead")
    if not resolved_lead:
        resolved_lead = db.query(Lead).filter(Lead.branch_id == target_branch_id, Lead.phone == customer_phone).first()

    call_sid = f"MC-OUT-{secrets.token_hex(4).upper()}"
    dispatch_res = await dispatch_provider_outbound_call(cfg, customer_phone, actor.extension, call_sid)

    actor.presence = "ON_CALL"
    call = Call(
        call_sid=dispatch_res.get("providerCallSid") or call_sid,
        branch_id=target_branch_id,
        lead_id=resolved_lead.id if resolved_lead else None,
        employee_id=actor.id,
        direction="OUTBOUND",
        virtual_number=cfg.outgoing_number,
        customer_phone=customer_phone,
        employee_extension=actor.extension,
        status="RINGING",
        is_recorded=cfg.auto_record_all,
        provider=cfg.provider,
        provider_payload=json.dumps({"fallbackNote": dispatch_res["error"]}) if dispatch_res.get("error") else None,
    )
    db.add(call)
    db.commit()

    loaded = (
        db.query(Call)
        .options(joinedload(Call.branch), joinedload(Call.employee), joinedload(Call.lead), joinedload(Call.disposition))
        .filter(Call.id == call.id)
        .first()
    )
    call_json = serialize_call(loaded)
    await emit_presence_update(
        target_branch_id,
        actor.team_leader_id,
        {"userId": actor.id, "name": actor.name, "extension": actor.extension, "presence": "ON_CALL"},
    )
    await emit_call_event(
        target_branch_id,
        actor.team_leader_id,
        actor.id,
        "call:outbound",
        {"call": call_json, "maskedCallerId": cfg.outgoing_number},
    )

    return {
        "success": True,
        "data": {
            "call": call_json,
            "centralOutgoingNumber": cfg.outgoing_number,
            "providerDispatch": dispatch_res,
        },
    }


@router.post("/simulate/inbound", status_code=201)
async def simulate_inbound(
    payload: SimulateInboundBody,
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    if not is_valid_phone(payload.customerPhone):
        raise BadRequestError("Valid customer phone number is required")
    customer_phone = normalize_phone(payload.customerPhone)
    cfg = get_central_config(db)

    target_emp = None
    if payload.targetExtension:
        ext_user = db.query(User).filter(User.extension == payload.targetExtension.strip()).first()
        if not ext_user or not ext_user.is_active or not ext_user.branch_id:
            raise NotFoundError(f"Extension {payload.targetExtension} not found or inactive")
        assert_branch_access(actor, ext_user.branch_id)
        target_emp = ext_user

    lead_q = db.query(Lead).filter(Lead.phone == customer_phone)
    if actor.role != "SUPER_ADMIN":
        lead_q = lead_q.filter(Lead.branch_id == (actor.branch_id or "__none__"))
    elif payload.branchCode:
        br = db.query(Branch).filter(Branch.code == payload.branchCode.upper()).first()
        if br:
            lead_q = lead_q.filter(Lead.branch_id == br.id)
    matched_lead = lead_q.first()

    if not target_emp and matched_lead and matched_lead.assigned_to_id:
        owner = db.query(User).filter(User.id == matched_lead.assigned_to_id).first()
        if owner and owner.is_active and owner.branch_id:
            target_emp = owner

    if not target_emp:
        fallback_branch = matched_lead.branch_id if matched_lead else actor.branch_id
        emp_q = db.query(User).filter(User.is_active.is_(True), User.role.in_(["EMPLOYEE", "TEAM_LEADER"]))
        if fallback_branch:
            emp_q = emp_q.filter(User.branch_id == fallback_branch)
        else:
            emp_q = emp_q.filter(User.branch_id.isnot(None))
        target_emp = emp_q.order_by(User.extension.asc()).first()

    if not target_emp or not target_emp.branch_id:
        raise NotFoundError("No active branch agent available to receive inbound call")

    call = Call(
        call_sid=f"MC-IN-{secrets.token_hex(4).upper()}",
        branch_id=target_emp.branch_id,
        lead_id=matched_lead.id if matched_lead else None,
        employee_id=target_emp.id,
        direction="INBOUND",
        virtual_number=cfg.incoming_number,
        customer_phone=customer_phone,
        employee_extension=target_emp.extension,
        status="RINGING",
        is_recorded=cfg.auto_record_all,
        provider=cfg.provider,
    )
    db.add(call)
    db.commit()

    loaded = (
        db.query(Call)
        .options(joinedload(Call.branch), joinedload(Call.employee), joinedload(Call.lead), joinedload(Call.disposition))
        .filter(Call.id == call.id)
        .first()
    )
    call_json = serialize_call(loaded)

    await emit_call_event(
        target_emp.branch_id,
        target_emp.team_leader_id,
        target_emp.id,
        "call:incoming",
        {
            "call": call_json,
            "centralIncomingNumber": cfg.incoming_number,
            "ivrGreetingText": cfg.ivr_greeting_text,
        },
    )
    await dispatch_notification(
        db,
        target_emp.id,
        target_emp.branch_id,
        f"Incoming Call via {cfg.incoming_number}",
        f"{matched_lead.full_name if matched_lead else customer_phone} routed to Ext {target_emp.extension}.",
        "INCOMING_CALL",
        call.id,
    )
    return {
        "success": True,
        "data": {
            "call": call_json,
            "routedTo": {"employeeId": target_emp.id, "name": target_emp.name, "extension": target_emp.extension},
        },
    }


@router.post("/calls/{call_id}/answer")
async def answer_call(call_id: str, actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    call = db.query(Call).options(joinedload(Call.employee)).filter(Call.id == call_id).first()
    if not call:
        raise NotFoundError("Call not found")
    assert_branch_access(actor, call.branch_id)
    if actor.role == "EMPLOYEE" and call.employee_id != actor.id:
        raise ForbiddenError("Cannot answer another employee call")
    if call.status not in ("RINGING", "INITIATED"):
        raise ConflictError(f"Call cannot be answered from status {call.status}")

    cfg = get_central_config(db)
    call.status = "IN_PROGRESS"
    call.answered_at = utc_now()
    call.is_recorded = cfg.auto_record_all
    if call.employee:
        call.employee.presence = "ON_CALL"
    db.commit()

    loaded = (
        db.query(Call)
        .options(joinedload(Call.branch), joinedload(Call.employee), joinedload(Call.lead), joinedload(Call.disposition))
        .filter(Call.id == call.id)
        .first()
    )
    call_json = serialize_call(loaded)
    if call.employee:
        await emit_presence_update(
            call.branch_id,
            call.employee.team_leader_id,
            {"userId": call.employee.id, "name": call.employee.name, "extension": call.employee.extension, "presence": "ON_CALL"},
        )
    await emit_call_event(
        call.branch_id,
        call.employee.team_leader_id if call.employee else None,
        call.employee_id,
        "call:answered",
        {"call": call_json},
    )
    return {"success": True, "data": call_json}


@router.post("/calls/{call_id}/hold")
async def hold_call(call_id: str, actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    call = db.query(Call).options(joinedload(Call.employee)).filter(Call.id == call_id).first()
    if not call:
        raise NotFoundError("Call not found")
    assert_branch_access(actor, call.branch_id)
    if actor.role == "EMPLOYEE" and call.employee_id != actor.id:
        raise ForbiddenError("Cannot modify another employee call")
    if call.status not in ("IN_PROGRESS", "ON_HOLD"):
        raise ConflictError("Only active calls can be placed on hold or resumed")

    call.status = "IN_PROGRESS" if call.status == "ON_HOLD" else "ON_HOLD"
    db.commit()
    loaded = (
        db.query(Call)
        .options(joinedload(Call.branch), joinedload(Call.employee), joinedload(Call.lead), joinedload(Call.disposition))
        .filter(Call.id == call.id)
        .first()
    )
    call_json = serialize_call(loaded)
    await emit_call_event(
        call.branch_id,
        call.employee.team_leader_id if call.employee else None,
        call.employee_id,
        "call:updated",
        {"call": call_json},
    )
    return {"success": True, "data": call_json}


@router.post("/calls/{call_id}/transfer")
async def transfer_call(
    call_id: str,
    payload: TransferBody,
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    call = (
        db.query(Call)
        .options(joinedload(Call.employee), joinedload(Call.lead))
        .filter(Call.id == call_id)
        .first()
    )
    if not call:
        raise NotFoundError("Call not found")
    assert_branch_access(actor, call.branch_id)
    if actor.role == "EMPLOYEE" and call.employee_id != actor.id:
        raise ForbiddenError("Cannot transfer another employee call")
    if call.status not in ("IN_PROGRESS", "ON_HOLD", "RINGING"):
        raise ConflictError("Only active or ringing calls can be transferred")

    target_agent = db.query(User).filter(User.extension == payload.targetExtension.strip()).first()
    if not target_agent or not target_agent.is_active:
        raise NotFoundError(f"Extension {payload.targetExtension} not found or inactive")
    if target_agent.branch_id != call.branch_id:
        raise ForbiddenError("Call transfers are isolated to extensions within the same branch", "BRANCH_ISOLATION_VIOLATION")
    if target_agent.id == call.employee_id:
        raise BadRequestError("Cannot transfer a call to yourself")

    ended_at = utc_now()
    dur = max(1, round((ended_at - call.answered_at).total_seconds())) if call.answered_at else 0

    call.status = "TRANSFERRED"
    call.ended_at = ended_at
    call.duration_seconds = dur
    call.transferred_to_ext = target_agent.extension
    call.disposition_submitted = True
    if call.employee:
        call.employee.presence = "ONLINE"

    new_call = Call(
        call_sid=f"MC-XFER-{secrets.token_hex(4).upper()}",
        branch_id=call.branch_id,
        lead_id=call.lead_id,
        employee_id=target_agent.id,
        direction=call.direction,
        virtual_number=call.virtual_number,
        customer_phone=call.customer_phone,
        employee_extension=target_agent.extension,
        status="RINGING",
        is_recorded=call.is_recorded,
        transferred_from_id=call.id,
        provider=call.provider,
    )
    db.add(new_call)
    note_txt = payload.transferNote.strip() if payload.transferNote else ""
    if call.lead_id and call.employee:
        db.add(
            CustomerInteraction(
                branch_id=call.branch_id,
                lead_id=call.lead_id,
                actor_id=actor.id,
                type="NOTE",
                summary=(
                    f"Call transferred from Ext {call.employee.extension} ({call.employee.name}) "
                    f"to Ext {target_agent.extension} ({target_agent.name})"
                    + (f": {note_txt}" if note_txt else ".")
                ),
            )
        )
    db.commit()

    orig_loaded = (
        db.query(Call)
        .options(joinedload(Call.branch), joinedload(Call.employee), joinedload(Call.lead), joinedload(Call.disposition))
        .filter(Call.id == call.id)
        .first()
    )
    new_loaded = (
        db.query(Call)
        .options(joinedload(Call.branch), joinedload(Call.employee), joinedload(Call.lead), joinedload(Call.disposition))
        .filter(Call.id == new_call.id)
        .first()
    )
    orig_json = serialize_call(orig_loaded)
    new_json = serialize_call(new_loaded)

    if call.employee:
        await emit_presence_update(
            call.branch_id,
            call.employee.team_leader_id,
            {"userId": call.employee.id, "name": call.employee.name, "extension": call.employee.extension, "presence": "ONLINE"},
        )
    await emit_call_event(
        call.branch_id,
        call.employee.team_leader_id if call.employee else None,
        call.employee_id,
        "call:transferred",
        {"call": orig_json, "transferredTo": target_agent.extension},
    )
    await emit_call_event(
        call.branch_id,
        target_agent.team_leader_id,
        target_agent.id,
        "call:incoming",
        {
            "call": new_json,
            "transferredFrom": {
                "name": call.employee.name if call.employee else "Agent",
                "extension": call.employee.extension if call.employee else call.employee_extension,
                "note": note_txt or None,
            },
        },
    )
    await dispatch_notification(
        db,
        target_agent.id,
        call.branch_id,
        f"Transferred Call from Ext {call.employee_extension}",
        f"{call.lead.full_name if call.lead else call.customer_phone} is waiting on Ext {target_agent.extension}.",
        "CALL_TRANSFER",
        new_call.id,
    )
    return {"success": True, "data": {"originalCall": orig_json, "transferredCall": new_json}}


@router.post("/calls/{call_id}/end")
async def end_call(
    call_id: str,
    payload: Optional[EndCallBody] = Body(default=None),
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    body = payload or EndCallBody()
    if body.outcomeStatus not in ("COMPLETED", "MISSED", "NO_ANSWER", "BUSY", "FAILED"):
        raise BadRequestError("Invalid outcomeStatus")

    call = db.query(Call).options(joinedload(Call.employee)).filter(Call.id == call_id).first()
    if not call:
        raise NotFoundError("Call not found")
    assert_branch_access(actor, call.branch_id)
    if actor.role == "EMPLOYEE" and call.employee_id != actor.id:
        raise ForbiddenError("Cannot end another employee call")
    if call.status in ("COMPLETED", "MISSED", "NO_ANSWER", "BUSY", "FAILED", "TRANSFERRED"):
        raise ConflictError("Call has already ended")

    cfg = get_central_config(db)
    ended_at = utc_now()
    was_answered = bool(call.answered_at) or body.outcomeStatus == "COMPLETED"
    computed_dur = max(1, round((ended_at - call.answered_at).total_seconds())) if call.answered_at else (body.simulatedDurationSeconds or 0)
    dur = max(body.simulatedDurationSeconds or 0, computed_dur) if body.outcomeStatus == "COMPLETED" else 0

    if was_answered and cfg.auto_record_all and not call.recording_key and body.outcomeStatus == "COMPLETED":
        call.recording_key = generate_synthetic_wav_recording(call.id, min(dur or 4, 6))
        call.recording_mime_type = "audio/wav"
        call.is_recorded = True
    elif body.outcomeStatus != "COMPLETED":
        call.is_recorded = False

    call.status = body.outcomeStatus
    call.answered_at = call.answered_at or (call.started_at if body.outcomeStatus == "COMPLETED" else None)
    call.ended_at = ended_at
    call.duration_seconds = dur
    call.recording_duration = dur if call.is_recorded else None
    if call.employee:
        call.employee.presence = "WRAP_UP"
    db.commit()

    loaded = (
        db.query(Call)
        .options(joinedload(Call.branch), joinedload(Call.employee), joinedload(Call.lead), joinedload(Call.disposition))
        .filter(Call.id == call.id)
        .first()
    )
    safe_call = serialize_call(loaded, allow_audio=False)

    if call.employee:
        await emit_presence_update(
            call.branch_id,
            call.employee.team_leader_id,
            {"userId": call.employee.id, "name": call.employee.name, "extension": call.employee.extension, "presence": "WRAP_UP"},
        )
    await emit_call_event(
        call.branch_id,
        call.employee.team_leader_id if call.employee else None,
        call.employee_id,
        "call:ended",
        {"call": safe_call, "requiresDisposition": not call.disposition_submitted},
    )
    return {"success": True, "data": {"call": safe_call, "requiresDisposition": not call.disposition_submitted}}


@router.post("/calls/{call_id}/audio")
async def upload_call_audio(
    call_id: str,
    audio: UploadFile = File(...),
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    call = db.query(Call).filter(Call.id == call_id).first()
    if not call:
        raise NotFoundError("Call not found")
    assert_branch_access(actor, call.branch_id)
    if actor.role == "EMPLOYEE" and call.employee_id != actor.id:
        raise ForbiddenError("Cannot attach recording to another employee call")

    raw = await audio.read()
    if not raw:
        raise BadRequestError("Audio file is empty")
    ext = (audio.filename or "webm").split(".")[-1]
    call.recording_key = save_recording(call.id, raw, ext)
    call.recording_mime_type = audio.content_type or "audio/webm"
    call.is_recorded = True
    db.commit()
    return {"success": True, "data": {"recorded": True}}
