import uuid
from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship
from app.database import Base


def gen_id() -> str:
    return uuid.uuid4().hex[:24]


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TelephonyConfig(Base):
    __tablename__ = "telephony_configs"

    id = Column(String(64), primary_key=True, default="CENTRAL_TELEPHONY")
    provider = Column(String(32), nullable=False, default="SIMULATOR")
    account_sid = Column(String(120), nullable=True)
    api_key = Column(String(120), nullable=True)
    api_secret = Column(String(120), nullable=True)
    subdomain = Column(String(120), nullable=True)
    incoming_number = Column(String(32), nullable=False)
    outgoing_number = Column(String(32), nullable=False)
    ivr_greeting_text = Column(
        Text,
        nullable=False,
        default="Welcome to MY CONNECT. Please enter your executive extension or stay on the line.",
    )
    routing_mode = Column(String(40), nullable=False, default="CRM_OWNER_FIRST")
    auto_record_all = Column(Boolean, nullable=False, default=True)
    webhook_secret = Column(String(120), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    updated_by_id = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class Branch(Base):
    __tablename__ = "branches"

    id = Column(String(64), primary_key=True, default=gen_id)
    name = Column(String(120), nullable=False)
    code = Column(String(16), unique=True, nullable=False)
    city = Column(String(80), nullable=False)
    state = Column(String(80), nullable=True)
    address = Column(String(250), nullable=True)
    extension_prefix = Column(Integer, unique=True, nullable=False)
    next_extension_seq = Column(Integer, nullable=False, default=1)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    users = relationship("User", back_populates="branch")
    leads = relationship("Lead", back_populates="branch")
    calls = relationship("Call", back_populates="branch")


class User(Base):
    __tablename__ = "users"

    id = Column(String(64), primary_key=True, default=gen_id)
    name = Column(String(120), nullable=False)
    email = Column(String(160), unique=True, nullable=False)
    phone = Column(String(32), nullable=True)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(32), nullable=False)
    branch_id = Column(String(64), ForeignKey("branches.id"), nullable=True)
    team_leader_id = Column(String(64), ForeignKey("users.id"), nullable=True)
    extension = Column(String(16), unique=True, nullable=False)
    presence = Column(String(24), nullable=False, default="OFFLINE")
    daily_call_target = Column(Integer, nullable=False, default=40)
    fcm_token = Column(String(255), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    last_login_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    branch = relationship("Branch", back_populates="users")
    team_leader = relationship("User", remote_side=[id], foreign_keys=[team_leader_id])

    __table_args__ = (
        Index("ix_users_branch_role", "branch_id", "role"),
        Index("ix_users_tl", "team_leader_id"),
    )


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"

    id = Column(String(64), primary_key=True, default=gen_id)
    token_hash = Column(String(128), unique=True, nullable=False)
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    revoked_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class LeadImportBatch(Base):
    __tablename__ = "lead_import_batches"

    id = Column(String(64), primary_key=True, default=gen_id)
    branch_id = Column(String(64), ForeignKey("branches.id"), nullable=False)
    uploaded_by_id = Column(String(64), ForeignKey("users.id"), nullable=False)
    file_name = Column(String(200), nullable=False)
    total_rows = Column(Integer, nullable=False)
    imported_count = Column(Integer, nullable=False)
    duplicate_count = Column(Integer, nullable=False)
    failed_count = Column(Integer, nullable=False)
    distribution_mode = Column(String(40), nullable=False)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    branch = relationship("Branch")
    uploaded_by = relationship("User")


class Lead(Base):
    __tablename__ = "leads"

    id = Column(String(64), primary_key=True, default=gen_id)
    branch_id = Column(String(64), ForeignKey("branches.id"), nullable=False)
    full_name = Column(String(160), nullable=False)
    phone = Column(String(32), nullable=False)
    alternate_phone = Column(String(32), nullable=True)
    email = Column(String(160), nullable=True)
    company = Column(String(160), nullable=True)
    city = Column(String(80), nullable=True)
    source = Column(String(50), nullable=False, default="MANUAL")
    status = Column(String(32), nullable=False, default="NEW")
    priority = Column(String(24), nullable=False, default="MEDIUM")
    estimated_value = Column(Float, nullable=True)
    notes = Column(Text, nullable=True)
    assigned_to_id = Column(String(64), ForeignKey("users.id"), nullable=True)
    team_leader_id = Column(String(64), ForeignKey("users.id"), nullable=True)
    import_batch_id = Column(String(64), ForeignKey("lead_import_batches.id"), nullable=True)
    last_contacted_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    branch = relationship("Branch", back_populates="leads")
    assigned_to = relationship("User", foreign_keys=[assigned_to_id])
    team_leader = relationship("User", foreign_keys=[team_leader_id])

    __table_args__ = (
        UniqueConstraint("branch_id", "phone", name="uq_lead_branch_phone"),
        Index("ix_leads_branch_status", "branch_id", "status"),
    )


class Call(Base):
    __tablename__ = "calls"

    id = Column(String(64), primary_key=True, default=gen_id)
    call_sid = Column(String(80), unique=True, nullable=False)
    branch_id = Column(String(64), ForeignKey("branches.id"), nullable=False)
    lead_id = Column(String(64), ForeignKey("leads.id"), nullable=True)
    employee_id = Column(String(64), ForeignKey("users.id"), nullable=False)
    direction = Column(String(16), nullable=False)
    virtual_number = Column(String(32), nullable=False)
    customer_phone = Column(String(32), nullable=False)
    employee_extension = Column(String(16), nullable=False)
    status = Column(String(24), nullable=False, default="INITIATED")
    started_at = Column(DateTime, nullable=False, default=utcnow)
    answered_at = Column(DateTime, nullable=True)
    ended_at = Column(DateTime, nullable=True)
    duration_seconds = Column(Integer, nullable=False, default=0)
    is_recorded = Column(Boolean, nullable=False, default=False)
    recording_key = Column(String(255), nullable=True)
    recording_mime_type = Column(String(64), nullable=True)
    recording_duration = Column(Integer, nullable=True)
    disposition_submitted = Column(Boolean, nullable=False, default=False)
    transferred_from_id = Column(String(64), nullable=True)
    transferred_to_ext = Column(String(16), nullable=True)
    provider = Column(String(24), nullable=False, default="SIMULATOR")
    provider_payload = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    branch = relationship("Branch", back_populates="calls")
    lead = relationship("Lead")
    employee = relationship("User")
    disposition = relationship("Disposition", back_populates="call", uselist=False)


class Disposition(Base):
    __tablename__ = "dispositions"

    id = Column(String(64), primary_key=True, default=gen_id)
    call_id = Column(String(64), ForeignKey("calls.id", ondelete="CASCADE"), unique=True, nullable=False)
    lead_id = Column(String(64), ForeignKey("leads.id"), nullable=True)
    branch_id = Column(String(64), ForeignKey("branches.id"), nullable=False)
    employee_id = Column(String(64), ForeignKey("users.id"), nullable=False)
    call_outcome = Column(String(32), nullable=False)
    lead_disposition = Column(String(40), nullable=False)
    notes = Column(Text, nullable=False)
    next_follow_up_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    call = relationship("Call", back_populates="disposition")


class FollowUp(Base):
    __tablename__ = "follow_ups"

    id = Column(String(64), primary_key=True, default=gen_id)
    branch_id = Column(String(64), ForeignKey("branches.id"), nullable=False)
    lead_id = Column(String(64), ForeignKey("leads.id", ondelete="CASCADE"), nullable=False)
    employee_id = Column(String(64), ForeignKey("users.id"), nullable=False)
    disposition_id = Column(String(64), ForeignKey("dispositions.id"), nullable=True)
    scheduled_at = Column(DateTime, nullable=False)
    status = Column(String(24), nullable=False, default="PENDING")
    notes = Column(Text, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    branch = relationship("Branch")
    lead = relationship("Lead")
    employee = relationship("User")


class CustomerInteraction(Base):
    __tablename__ = "customer_interactions"

    id = Column(String(64), primary_key=True, default=gen_id)
    branch_id = Column(String(64), ForeignKey("branches.id"), nullable=False)
    lead_id = Column(String(64), ForeignKey("leads.id", ondelete="CASCADE"), nullable=False)
    actor_id = Column(String(64), ForeignKey("users.id"), nullable=True)
    type = Column(String(40), nullable=False)
    summary = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    actor = relationship("User")


class Notification(Base):
    __tablename__ = "notifications"

    id = Column(String(64), primary_key=True, default=gen_id)
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    branch_id = Column(String(64), ForeignKey("branches.id"), nullable=True)
    title = Column(String(160), nullable=False)
    body = Column(Text, nullable=False)
    type = Column(String(40), nullable=False)
    reference_id = Column(String(64), nullable=True)
    is_read = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(String(64), primary_key=True, default=gen_id)
    actor_id = Column(String(64), ForeignKey("users.id"), nullable=True)
    branch_id = Column(String(64), ForeignKey("branches.id"), nullable=True)
    action = Column(String(80), nullable=False)
    entity_type = Column(String(64), nullable=False)
    entity_id = Column(String(64), nullable=True)
    details = Column(Text, nullable=True)
    ip_address = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    actor = relationship("User")
    branch = relationship("Branch")
