import csv
import io
import json
import re
from typing import List, Optional
import openpyxl
from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload
from app.database import get_db
from app.errors import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.models import Call, CustomerInteraction, FollowUp, Lead, LeadImportBatch, User
from app.phone_utils import is_valid_phone, normalize_phone
from app.routers.notifications import dispatch_notification
from app.security import (
    assert_branch_access,
    can_access_recordings,
    get_current_actor,
    record_audit_log,
    require_roles,
    resolve_branch_filter,
)
from app.serializers import (
    serialize_call,
    serialize_followup,
    serialize_import_batch,
    serialize_interaction,
    serialize_lead,
)

router = APIRouter(prefix="/api/v1/leads", tags=["leads"])

VALID_STATUSES = {"NEW", "CONTACTED", "FOLLOW_UP", "QUALIFIED", "CONVERTED", "LOST", "DND"}
VALID_PRIORITIES = {"LOW", "MEDIUM", "HIGH", "URGENT"}


class CreateLeadBody(BaseModel):
    branchId: Optional[str] = None
    fullName: str = Field(min_length=2, max_length=120)
    phone: str = Field(min_length=7, max_length=20)
    alternatePhone: Optional[str] = None
    email: Optional[str] = None
    company: Optional[str] = None
    city: Optional[str] = None
    source: str = "MANUAL"
    priority: str = "MEDIUM"
    estimatedValue: Optional[float] = None
    notes: Optional[str] = None
    assignedToId: Optional[str] = None


class UpdateLeadBody(BaseModel):
    fullName: Optional[str] = Field(default=None, min_length=2, max_length=120)
    email: Optional[str] = None
    company: Optional[str] = None
    city: Optional[str] = None
    status: Optional[str] = None
    priority: Optional[str] = None
    estimatedValue: Optional[float] = None
    notes: Optional[str] = None


class AssignLeadsBody(BaseModel):
    leadIds: List[str] = Field(min_length=1)
    assignedToId: str


class NoteBody(BaseModel):
    note: str = Field(min_length=1, max_length=1000)


def parse_spreadsheet(content: bytes, filename: str) -> List[dict]:
    lower = filename.lower()
    if lower.endswith(".csv"):
        text = content.decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(text))
        rows = []
        for row in reader:
            cleaned = {str(k).strip(): str(v or "").strip() for k, v in row.items() if k is not None}
            if any(cleaned.values()):
                rows.append(cleaned)
        return rows

    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    ws = wb.active
    if not ws:
        return []
    iter_rows = list(ws.iter_rows(values_only=True))
    if not iter_rows:
        return []
    headers = [str(h or "").strip() for h in iter_rows[0]]
    rows = []
    for raw_row in iter_rows[1:]:
        row_dict = {}
        for idx, header in enumerate(headers):
            if not header:
                continue
            val = raw_row[idx] if idx < len(raw_row) else ""
            row_dict[header] = str(val if val is not None else "").strip()
        if any(row_dict.values()):
            rows.append(row_dict)
    return rows


def find_col(row: dict, mapped: Optional[str], fallbacks: List[str]) -> str:
    if mapped and mapped in row:
        return str(row[mapped]).strip()
    lower_map = {re.sub(r"[^a-z0-9]", "", k.lower()): k for k in row.keys()}
    for cand in fallbacks:
        matched = lower_map.get(cand)
        if matched and row[matched]:
            return str(row[matched]).strip()
    return ""


@router.get("")
def list_leads(
    branchId: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    priority: Optional[str] = Query(default=None),
    assignedToId: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=100),
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    resolved_branch = resolve_branch_filter(actor, branchId)
    q = db.query(Lead).options(joinedload(Lead.branch), joinedload(Lead.assigned_to), joinedload(Lead.team_leader))
    if resolved_branch:
        q = q.filter(Lead.branch_id == resolved_branch)

    if actor.role == "EMPLOYEE":
        q = q.filter(Lead.assigned_to_id == actor.id)
    elif actor.role == "TEAM_LEADER":
        team_ids = [u.id for u in db.query(User.id).filter(User.team_leader_id == actor.id).all()]
        q = q.filter(
            or_(
                Lead.team_leader_id == actor.id,
                Lead.assigned_to_id == actor.id,
                Lead.assigned_to_id.in_(team_ids),
            )
        )

    if status and status in VALID_STATUSES:
        q = q.filter(Lead.status == status)
    if priority and priority in VALID_PRIORITIES:
        q = q.filter(Lead.priority == priority)
    if assignedToId and actor.role != "EMPLOYEE":
        if assignedToId == "UNASSIGNED":
            q = q.filter(Lead.assigned_to_id.is_(None))
        else:
            q = q.filter(Lead.assigned_to_id == assignedToId)
    if search and search.strip():
        pat = f"%{search.strip()}%"
        q = q.filter(
            or_(
                Lead.full_name.ilike(pat),
                Lead.phone.ilike(pat),
                Lead.company.ilike(pat),
                Lead.city.ilike(pat),
            )
        )

    total = q.count()
    items = q.order_by(Lead.updated_at.desc()).offset((page - 1) * limit).limit(limit).all()
    serialized = []
    for item in items:
        c_count = db.query(Call).filter(Call.lead_id == item.id).count()
        f_count = db.query(FollowUp).filter(FollowUp.lead_id == item.id).count()
        serialized.append(serialize_lead(item, c_count, f_count))

    return {
        "success": True,
        "data": {
            "items": serialized,
            "pagination": {"page": page, "limit": limit, "total": total, "pages": max(1, (total + limit - 1) // limit)},
        },
    }


@router.get("/import/batches")
def list_import_batches(
    branchId: Optional[str] = Query(default=None),
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    require_roles(actor, ["SUPER_ADMIN", "BRANCH_ADMIN"])
    resolved = resolve_branch_filter(actor, branchId)
    q = db.query(LeadImportBatch).options(joinedload(LeadImportBatch.branch), joinedload(LeadImportBatch.uploaded_by))
    if resolved:
        q = q.filter(LeadImportBatch.branch_id == resolved)
    batches = q.order_by(LeadImportBatch.created_at.desc()).limit(25).all()
    return {"success": True, "data": [serialize_import_batch(b) for b in batches]}


@router.post("/import/preview")
async def preview_import(
    file: UploadFile = File(...),
    actor: User = Depends(get_current_actor),
):
    require_roles(actor, ["SUPER_ADMIN", "BRANCH_ADMIN"])
    content = await file.read()
    rows = parse_spreadsheet(content, file.filename or "leads.csv")
    if not rows:
        raise BadRequestError("Uploaded spreadsheet contains no rows")
    headers = list(rows[0].keys())
    return {
        "success": True,
        "data": {
            "fileName": file.filename,
            "totalRows": len(rows),
            "headers": headers,
            "sampleRows": rows[:5],
        },
    }


@router.post("/import/execute", status_code=201)
async def execute_import(
    request: Request,
    file: UploadFile = File(...),
    branchId: Optional[str] = Form(default=None),
    distributionMode: str = Form(default="ROUND_ROBIN"),
    assignedToId: Optional[str] = Form(default=None),
    teamLeaderId: Optional[str] = Form(default=None),
    columnMap: Optional[str] = Form(default=None),
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    require_roles(actor, ["SUPER_ADMIN", "BRANCH_ADMIN"])
    target_branch_id = branchId if actor.role == "SUPER_ADMIN" else actor.branch_id
    if not target_branch_id:
        raise BadRequestError("branchId is required for lead import")
    assert_branch_access(actor, target_branch_id)

    col_map = {}
    if columnMap and columnMap.strip():
        try:
            col_map = json.loads(columnMap)
        except Exception:
            raise BadRequestError("Invalid columnMap JSON")

    content = await file.read()
    filename = file.filename or "leads.csv"
    rows = parse_spreadsheet(content, filename)
    if not rows:
        raise BadRequestError("No rows found in uploaded file")

    candidate_agents: List[User] = []
    if distributionMode == "ROUND_ROBIN":
        candidate_agents = (
            db.query(User)
            .filter(User.branch_id == target_branch_id, User.role == "EMPLOYEE", User.is_active.is_(True))
            .order_by(User.extension.asc())
            .all()
        )
    elif distributionMode == "TEAM_ROUND_ROBIN" and teamLeaderId:
        candidate_agents = (
            db.query(User)
            .filter(User.branch_id == target_branch_id, User.team_leader_id == teamLeaderId, User.is_active.is_(True))
            .order_by(User.extension.asc())
            .all()
        )
    elif distributionMode == "MANUAL" and assignedToId:
        agent = db.query(User).filter(User.id == assignedToId).first()
        if not agent or agent.branch_id != target_branch_id or not agent.is_active:
            raise BadRequestError("Assigned agent must be active and in the target branch")
        candidate_agents = [agent]

    existing_phones = {
        row[0] for row in db.query(Lead.phone).filter(Lead.branch_id == target_branch_id).all()
    }

    batch = LeadImportBatch(
        branch_id=target_branch_id,
        uploaded_by_id=actor.id,
        file_name=filename,
        total_rows=len(rows),
        imported_count=0,
        duplicate_count=0,
        failed_count=0,
        distribution_mode=distributionMode,
    )
    db.add(batch)
    db.flush()

    imported = 0
    duplicates = 0
    failed = 0
    errors = []
    assigned_counts: dict[str, int] = {}

    for idx, row in enumerate(rows):
        full_name = find_col(row, col_map.get("fullName"), ["fullname", "name", "customername", "leadname"])
        raw_phone = find_col(row, col_map.get("phone"), ["phone", "mobile", "phonenumber", "contact", "mobilenumber"])
        email = find_col(row, col_map.get("email"), ["email", "emailaddress", "mail"])
        company = find_col(row, col_map.get("company"), ["company", "organization", "business"])
        city = find_col(row, col_map.get("city"), ["city", "location", "region"])
        notes = find_col(row, col_map.get("notes"), ["notes", "remarks", "comment"])
        val_str = find_col(row, col_map.get("estimatedValue"), ["estimatedvalue", "value", "amount", "dealvalue"])

        if not full_name or not raw_phone or not is_valid_phone(raw_phone):
            failed += 1
            errors.append({"row": idx + 1, "reason": "Missing valid full name or phone number"})
            continue

        phone = normalize_phone(raw_phone)
        if phone in existing_phones:
            duplicates += 1
            continue
        existing_phones.add(phone)

        assignee = candidate_agents[imported % len(candidate_agents)] if candidate_agents else None
        num_clean = re.sub(r"[^0-9.]", "", val_str) if val_str else ""
        est_value = float(num_clean) if num_clean else None

        lead = Lead(
            branch_id=target_branch_id,
            full_name=full_name,
            phone=phone,
            email=email or None,
            company=company or None,
            city=city or None,
            notes=notes or None,
            estimated_value=est_value,
            source="CSV_IMPORT" if filename.lower().endswith(".csv") else "EXCEL_IMPORT",
            status="NEW",
            priority="MEDIUM",
            assigned_to_id=assignee.id if assignee else None,
            team_leader_id=(assignee.team_leader_id if assignee else teamLeaderId),
            import_batch_id=batch.id,
        )
        db.add(lead)
        db.flush()

        db.add(
            CustomerInteraction(
                branch_id=target_branch_id,
                lead_id=lead.id,
                actor_id=actor.id,
                type="LEAD_CREATED",
                summary=f"Imported from {filename}{' and assigned automatically' if assignee else ''}.",
            )
        )
        if assignee:
            assigned_counts[assignee.id] = assigned_counts.get(assignee.id, 0) + 1
        imported += 1

    batch.imported_count = imported
    batch.duplicate_count = duplicates
    batch.failed_count = failed
    db.commit()
    db.refresh(batch)

    for agent_id, cnt in assigned_counts.items():
        await dispatch_notification(
            db,
            agent_id,
            target_branch_id,
            "New Leads Assigned",
            f"{cnt} new lead(s) from {filename} have been assigned to your queue.",
            "LEAD_ASSIGNED",
            batch.id,
        )

    record_audit_log(
        db,
        "LEADS_IMPORTED",
        "LeadImportBatch",
        actor_id=actor.id,
        branch_id=target_branch_id,
        entity_id=batch.id,
        details={"importedCount": imported, "duplicateCount": duplicates, "failedCount": failed},
        request=request,
    )
    return {"success": True, "data": {"batch": serialize_import_batch(batch), "errors": errors[:20]}}


@router.post("", status_code=201)
def create_lead(payload: CreateLeadBody, actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    if not is_valid_phone(payload.phone):
        raise BadRequestError("Invalid customer phone number")

    branch_id = payload.branchId if actor.role == "SUPER_ADMIN" else actor.branch_id
    if not branch_id:
        raise BadRequestError("branchId is required")
    assert_branch_access(actor, branch_id)

    assigned_to_id = actor.id if actor.role == "EMPLOYEE" else payload.assignedToId
    team_leader_id = None
    if assigned_to_id:
        owner = db.query(User).filter(User.id == assigned_to_id).first()
        if not owner or owner.branch_id != branch_id or not owner.is_active:
            raise BadRequestError("Assignee must be active inside the same branch")
        team_leader_id = owner.team_leader_id

    phone = normalize_phone(payload.phone)
    if db.query(Lead).filter(Lead.branch_id == branch_id, Lead.phone == phone).first():
        raise ConflictError("A lead with this phone number already exists in this branch", "UNIQUE_CONSTRAINT")

    lead = Lead(
        branch_id=branch_id,
        full_name=payload.fullName.strip(),
        phone=phone,
        alternate_phone=normalize_phone(payload.alternatePhone) if payload.alternatePhone else None,
        email=payload.email.strip() if payload.email else None,
        company=payload.company.strip() if payload.company else None,
        city=payload.city.strip() if payload.city else None,
        source=payload.source,
        priority=payload.priority if payload.priority in VALID_PRIORITIES else "MEDIUM",
        estimated_value=payload.estimatedValue,
        notes=payload.notes.strip() if payload.notes else None,
        assigned_to_id=assigned_to_id,
        team_leader_id=team_leader_id,
    )
    db.add(lead)
    db.flush()
    db.add(
        CustomerInteraction(
            branch_id=branch_id,
            lead_id=lead.id,
            actor_id=actor.id,
            type="LEAD_CREATED",
            summary=f"Lead created manually by {actor.name}.",
        )
    )
    db.commit()

    created = db.query(Lead).options(joinedload(Lead.branch), joinedload(Lead.assigned_to), joinedload(Lead.team_leader)).filter(Lead.id == lead.id).first()
    return {"success": True, "data": serialize_lead(created)}


@router.post("/assign")
async def assign_leads(payload: AssignLeadsBody, actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    require_roles(actor, ["SUPER_ADMIN", "BRANCH_ADMIN", "TEAM_LEADER"])
    assignee = db.query(User).filter(User.id == payload.assignedToId).first()
    if not assignee or not assignee.is_active or not assignee.branch_id:
        raise NotFoundError("Target assignee not found or inactive")

    assert_branch_access(actor, assignee.branch_id)
    if actor.role == "TEAM_LEADER" and assignee.team_leader_id != actor.id and assignee.id != actor.id:
        raise ForbiddenError("Team Leaders can only assign leads to members of their own team")

    leads = db.query(Lead).filter(Lead.id.in_(payload.leadIds)).all()
    if len(leads) != len(payload.leadIds):
        raise NotFoundError("One or more leads were not found")

    tl_id = assignee.team_leader_id or (assignee.id if assignee.role == "TEAM_LEADER" else None)
    for lead in leads:
        assert_branch_access(actor, lead.branch_id)
        if lead.branch_id != assignee.branch_id:
            raise ForbiddenError("Cannot assign leads across different branches", "BRANCH_ISOLATION_VIOLATION")
        lead.assigned_to_id = assignee.id
        lead.team_leader_id = tl_id
        db.add(
            CustomerInteraction(
                branch_id=assignee.branch_id,
                lead_id=lead.id,
                actor_id=actor.id,
                type="LEAD_ASSIGNED",
                summary=f"Lead assigned to {assignee.name} (Ext {assignee.extension}) by {actor.name}.",
            )
        )

    db.commit()
    await dispatch_notification(
        db,
        assignee.id,
        assignee.branch_id,
        "Leads Assigned",
        f"{len(leads)} lead(s) assigned to you by {actor.name}.",
        "LEAD_ASSIGNED",
    )
    return {"success": True, "data": {"updatedCount": len(leads), "assignedToId": assignee.id}}


@router.get("/{lead_id}")
def get_lead_detail(lead_id: str, actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    lead = (
        db.query(Lead)
        .options(joinedload(Lead.branch), joinedload(Lead.assigned_to), joinedload(Lead.team_leader))
        .filter(Lead.id == lead_id)
        .first()
    )
    if not lead:
        raise NotFoundError("Lead not found")
    assert_branch_access(actor, lead.branch_id)
    if actor.role == "EMPLOYEE" and lead.assigned_to_id != actor.id:
        raise ForbiddenError("Employees can only access their own assigned leads")

    interactions = (
        db.query(CustomerInteraction)
        .options(joinedload(CustomerInteraction.actor))
        .filter(CustomerInteraction.lead_id == lead.id)
        .order_by(CustomerInteraction.created_at.desc())
        .all()
    )
    follow_ups = (
        db.query(FollowUp)
        .options(joinedload(FollowUp.employee), joinedload(FollowUp.lead), joinedload(FollowUp.branch))
        .filter(FollowUp.lead_id == lead.id)
        .order_by(FollowUp.scheduled_at.desc())
        .all()
    )
    calls = (
        db.query(Call)
        .options(joinedload(Call.employee), joinedload(Call.disposition), joinedload(Call.branch), joinedload(Call.lead))
        .filter(Call.lead_id == lead.id)
        .order_by(Call.started_at.desc())
        .all()
    )

    allow_audio = can_access_recordings(actor.role)
    payload = serialize_lead(lead, len(calls), len(follow_ups))
    payload["interactions"] = [serialize_interaction(i) for i in interactions]
    payload["followUps"] = [serialize_followup(f) for f in follow_ups]
    payload["calls"] = [serialize_call(c, allow_audio=allow_audio) for c in calls]
    return {"success": True, "data": payload}


@router.patch("/{lead_id}")
def update_lead(
    lead_id: str,
    payload: UpdateLeadBody,
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise NotFoundError("Lead not found")
    assert_branch_access(actor, lead.branch_id)
    if actor.role == "EMPLOYEE" and lead.assigned_to_id != actor.id:
        raise ForbiddenError("Employees can only modify their own assigned leads")

    old_status = lead.status
    if payload.fullName is not None:
        lead.full_name = payload.fullName.strip()
    if payload.email is not None:
        lead.email = payload.email.strip() or None
    if payload.company is not None:
        lead.company = payload.company.strip() or None
    if payload.city is not None:
        lead.city = payload.city.strip() or None
    if payload.status is not None and payload.status in VALID_STATUSES:
        lead.status = payload.status
    if payload.priority is not None and payload.priority in VALID_PRIORITIES:
        lead.priority = payload.priority
    if payload.estimatedValue is not None:
        lead.estimated_value = payload.estimatedValue
    if payload.notes is not None:
        lead.notes = payload.notes.strip() or None

    if payload.status and payload.status != old_status:
        db.add(
            CustomerInteraction(
                branch_id=lead.branch_id,
                lead_id=lead.id,
                actor_id=actor.id,
                type="STATUS_CHANGE",
                summary=f"Lead status updated from {old_status} to {payload.status}.",
            )
        )

    db.commit()
    db.refresh(lead)
    return {"success": True, "data": serialize_lead(lead)}


@router.post("/{lead_id}/notes", status_code=201)
def add_lead_note(lead_id: str, payload: NoteBody, actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise NotFoundError("Lead not found")
    assert_branch_access(actor, lead.branch_id)
    if actor.role == "EMPLOYEE" and lead.assigned_to_id != actor.id:
        raise ForbiddenError("Cannot add notes to another agent lead")

    interaction = CustomerInteraction(
        branch_id=lead.branch_id,
        lead_id=lead.id,
        actor_id=actor.id,
        type="NOTE",
        summary=payload.note.strip(),
    )
    db.add(interaction)
    db.commit()
    created = db.query(CustomerInteraction).options(joinedload(CustomerInteraction.actor)).filter(CustomerInteraction.id == interaction.id).first()
    return {"success": True, "data": serialize_interaction(created)}
