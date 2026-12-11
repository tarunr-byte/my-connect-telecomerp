import csv
import io
from datetime import datetime, timedelta, timezone
from typing import Optional
import openpyxl
from fastapi import APIRouter, Depends, Query, Response
from openpyxl.styles import Font
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload
from app.database import get_db
from app.errors import BadRequestError
from app.models import AuditLog, Branch, Call, FollowUp, Lead, User
from app.security import get_current_actor, require_roles, resolve_branch_filter
from app.serializers import iso_dt, serialize_audit_log

router = APIRouter(prefix="/api/v1/reports", tags=["reports"])


@router.get("/overview")
def overview(
    branchId: Optional[str] = Query(default=None),
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    resolved = resolve_branch_filter(actor, branchId)
    call_q = db.query(Call).options(joinedload(Call.disposition))
    lead_q = db.query(Lead)
    fu_q = db.query(FollowUp)
    emp_q = db.query(User).options(joinedload(User.branch)).filter(User.role.in_(["EMPLOYEE", "TEAM_LEADER"]))

    if resolved:
        call_q = call_q.filter(Call.branch_id == resolved)
        lead_q = lead_q.filter(Lead.branch_id == resolved)
        fu_q = fu_q.filter(FollowUp.branch_id == resolved)
        emp_q = emp_q.filter(User.branch_id == resolved)

    if actor.role == "EMPLOYEE":
        call_q = call_q.filter(Call.employee_id == actor.id)
        lead_q = lead_q.filter(Lead.assigned_to_id == actor.id)
        fu_q = fu_q.filter(FollowUp.employee_id == actor.id)
        emp_q = emp_q.filter(User.id == actor.id)
    elif actor.role == "TEAM_LEADER":
        team_ids = [u.id for u in db.query(User.id).filter(User.team_leader_id == actor.id).all()]
        member_ids = [actor.id] + team_ids
        call_q = call_q.filter(Call.employee_id.in_(member_ids))
        lead_q = lead_q.filter(or_(Lead.team_leader_id == actor.id, Lead.assigned_to_id.in_(member_ids)))
        fu_q = fu_q.filter(FollowUp.employee_id.in_(member_ids))
        emp_q = emp_q.filter(User.id.in_(member_ids))

    calls = call_q.all()
    leads = lead_q.all()
    follow_ups = fu_q.all()
    branches = db.query(Branch).filter(Branch.id == resolved).all() if resolved else db.query(Branch).all()
    employees = emp_q.all()

    total_calls = len(calls)
    inbound = sum(1 for c in calls if c.direction == "INBOUND")
    outbound = sum(1 for c in calls if c.direction == "OUTBOUND")
    answered = sum(1 for c in calls if c.status in ("COMPLETED", "IN_PROGRESS"))
    missed = sum(1 for c in calls if c.status in ("MISSED", "NO_ANSWER"))
    failed = sum(1 for c in calls if c.status in ("FAILED", "BUSY"))
    total_talk = sum(c.duration_seconds or 0 for c in calls)
    avg_dur = round(total_talk / answered) if answered > 0 else 0

    total_leads = len(leads)
    converted = sum(1 for l in leads if l.status == "CONVERTED")
    conv_rate = round((converted / total_leads) * 100, 1) if total_leads > 0 else 0.0

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    pending_fu = sum(1 for f in follow_ups if f.status == "PENDING")
    overdue_fu = sum(1 for f in follow_ups if f.status == "PENDING" and f.scheduled_at < now)

    branch_breakdown = []
    for b in branches:
        b_calls = [c for c in calls if c.branch_id == b.id]
        b_leads = [l for l in leads if l.branch_id == b.id]
        b_ans = sum(1 for c in b_calls if c.status == "COMPLETED")
        b_conv = sum(1 for l in b_leads if l.status == "CONVERTED")
        branch_breakdown.append(
            {
                "branchId": b.id,
                "name": b.name,
                "code": b.code,
                "city": b.city,
                "isActive": b.is_active,
                "totalCalls": len(b_calls),
                "answeredCalls": b_ans,
                "missedCalls": sum(1 for c in b_calls if c.status in ("MISSED", "NO_ANSWER")),
                "totalTalkTimeSeconds": sum(c.duration_seconds or 0 for c in b_calls),
                "totalLeads": len(b_leads),
                "convertedLeads": b_conv,
                "conversionRate": round((b_conv / len(b_leads)) * 100, 1) if b_leads else 0.0,
            }
        )

    leaderboard = []
    for emp in employees:
        e_calls = [c for c in calls if c.employee_id == emp.id]
        e_ans = sum(1 for c in e_calls if c.status == "COMPLETED")
        e_talk = sum(c.duration_seconds or 0 for c in e_calls)
        e_leads = [l for l in leads if l.assigned_to_id == emp.id]
        e_conv = sum(1 for l in e_leads if l.status == "CONVERTED")
        leaderboard.append(
            {
                "userId": emp.id,
                "name": emp.name,
                "extension": emp.extension,
                "role": emp.role,
                "branchCode": emp.branch.code if emp.branch else None,
                "presence": emp.presence,
                "dailyCallTarget": emp.daily_call_target,
                "totalCalls": len(e_calls),
                "answeredCalls": e_ans,
                "missedCalls": sum(1 for c in e_calls if c.status in ("MISSED", "NO_ANSWER")),
                "totalTalkTimeSeconds": e_talk,
                "avgDurationSeconds": round(e_talk / e_ans) if e_ans > 0 else 0,
                "assignedLeads": len(e_leads),
                "convertedLeads": e_conv,
            }
        )

    disp_counts: dict[str, int] = {}
    for c in calls:
        if c.disposition:
            key = c.disposition.lead_disposition
            disp_counts[key] = disp_counts.get(key, 0) + 1

    daily_map = {}
    for i in range(6, -1, -1):
        day = (now - timedelta(days=i)).strftime("%Y-%m-%d")
        daily_map[day] = {"date": day, "inbound": 0, "outbound": 0, "answered": 0}
    for c in calls:
        day = c.started_at.strftime("%Y-%m-%d")
        if day in daily_map:
            if c.direction == "INBOUND":
                daily_map[day]["inbound"] += 1
            else:
                daily_map[day]["outbound"] += 1
            if c.status == "COMPLETED":
                daily_map[day]["answered"] += 1

    return {
        "success": True,
        "data": {
            "summary": {
                "totalCalls": total_calls,
                "inboundCalls": inbound,
                "outboundCalls": outbound,
                "answeredCalls": answered,
                "missedCalls": missed,
                "failedCalls": failed,
                "totalTalkTimeSeconds": total_talk,
                "avgDurationSeconds": avg_dur,
                "totalLeads": total_leads,
                "convertedLeads": converted,
                "conversionRate": conv_rate,
                "pendingFollowUps": pending_fu,
                "overdueFollowUps": overdue_fu,
            },
            "branchBreakdown": branch_breakdown,
            "employeeLeaderboard": leaderboard,
            "dispositionBreakdown": [{"disposition": k, "count": v} for k, v in disp_counts.items()],
            "dailyTrend": list(daily_map.values()),
        },
    }


@router.get("/export")
def export_report(
    format: str = Query(default="csv"),
    branchId: Optional[str] = Query(default=None),
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    require_roles(actor, ["SUPER_ADMIN", "BRANCH_ADMIN", "TEAM_LEADER"])
    fmt = format.lower()
    if fmt not in ("csv", "xlsx", "pdf"):
        raise BadRequestError("Unsupported export format. Use csv, xlsx, or pdf")

    resolved = resolve_branch_filter(actor, branchId)
    q = db.query(Call).options(
        joinedload(Call.branch), joinedload(Call.employee), joinedload(Call.lead), joinedload(Call.disposition)
    )
    if resolved:
        q = q.filter(Call.branch_id == resolved)
    if actor.role == "TEAM_LEADER":
        team_ids = [u.id for u in db.query(User.id).filter(User.team_leader_id == actor.id).all()]
        q = q.filter(Call.employee_id.in_([actor.id] + team_ids))

    calls = q.order_by(Call.started_at.desc()).limit(500).all()
    headers = [
        "CallSID",
        "Branch",
        "Direction",
        "VirtualNumber",
        "Customer",
        "CustomerPhone",
        "Agent",
        "Status",
        "DurationSec",
        "Outcome",
        "Disposition",
        "Notes",
        "StartedAt",
    ]
    rows = [
        [
            c.call_sid,
            c.branch.code if c.branch else "",
            c.direction,
            c.virtual_number,
            c.lead.full_name if c.lead else c.customer_phone,
            c.customer_phone,
            f"{c.employee.name} ({c.employee_extension})" if c.employee else c.employee_extension,
            c.status,
            c.duration_seconds,
            c.disposition.call_outcome if c.disposition else "PENDING",
            c.disposition.lead_disposition if c.disposition else "PENDING",
            c.disposition.notes if c.disposition else "",
            iso_dt(c.started_at) or "",
        ]
        for c in calls
    ]

    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(headers)
        writer.writerows(rows)
        return Response(
            content=buf.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="myconnect-call-report.csv"'},
        )

    if fmt == "xlsx":
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "MY CONNECT Call Report"
        ws.append(headers)
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for r in rows:
            ws.append(r)
        out = io.BytesIO()
        wb.save(out)
        return Response(
            content=out.getvalue(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="myconnect-call-report.xlsx"'},
        )

    pdf_buf = io.BytesIO()
    pdf = canvas.Canvas(pdf_buf, pagesize=A4)
    width, height = A4
    y = height - 48
    pdf.setFont("Helvetica-Bold", 14)
    pdf.drawString(40, y, "MY CONNECT: Call and Performance Report")
    y -= 18
    pdf.setFont("Helvetica", 9)
    pdf.drawString(40, y, f"Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} | Records: {len(rows)}")
    y -= 22

    for idx, r in enumerate(rows[:40], start=1):
        if y < 60:
            pdf.showPage()
            y = height - 48
        pdf.setFont("Helvetica-Bold", 9)
        line = f"{idx}. [{r[1]}] {r[2]} | {r[4]} ({r[5]}) | {r[6]} | {r[7]} ({r[8]}s) | {r[10]}"
        pdf.drawString(40, y, line[:105])
        y -= 13
        if r[11]:
            pdf.setFont("Helvetica", 8)
            pdf.drawString(52, y, f"Notes: {str(r[11])[:100]}")
            y -= 12

    pdf.save()
    return Response(
        content=pdf_buf.getvalue(),
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="myconnect-call-report.pdf"'},
    )


@router.get("/audit-logs")
def audit_logs(
    branchId: Optional[str] = Query(default=None),
    actor: User = Depends(get_current_actor),
    db: Session = Depends(get_db),
):
    require_roles(actor, ["SUPER_ADMIN", "BRANCH_ADMIN"])
    resolved = resolve_branch_filter(actor, branchId)
    q = db.query(AuditLog).options(joinedload(AuditLog.actor), joinedload(AuditLog.branch))
    if resolved:
        q = q.filter(AuditLog.branch_id == resolved)
    logs = q.order_by(AuditLog.created_at.desc()).limit(80).all()
    return {"success": True, "data": [serialize_audit_log(l) for l in logs]}
