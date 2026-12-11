import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional
import jwt
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, EmailStr
from sqlalchemy.orm import Session, joinedload
from app.config import ENABLE_DEMO_QUICK_SWITCH, JWT_REFRESH_EXPIRES_DAYS, JWT_REFRESH_SECRET
from app.database import get_db
from app.errors import BadRequestError, UnauthorizedError
from app.models import Call, RefreshToken, TelephonyConfig, User
from app.security import (
    get_current_actor,
    hash_token,
    record_audit_log,
    sign_access_token,
    sign_refresh_token,
    verify_password,
)
from app.serializers import iso_dt, serialize_user

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class RefreshRequest(BaseModel):
    refreshToken: str


class LogoutRequest(BaseModel):
    refreshToken: Optional[str] = None


class FcmRequest(BaseModel):
    fcmToken: str


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@router.post("/login")
def login(payload: LoginRequest, request: Request, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    user = (
        db.query(User)
        .options(joinedload(User.branch), joinedload(User.team_leader))
        .filter(User.email == email)
        .first()
    )
    if not user or not user.is_active:
        raise UnauthorizedError("Invalid email or password")

    if user.role != "SUPER_ADMIN" and user.branch and not user.branch.is_active:
        raise UnauthorizedError("Your branch is currently deactivated")

    if not verify_password(payload.password, user.password_hash):
        raise UnauthorizedError("Invalid email or password")

    access_token = sign_access_token(user)
    refresh_token = sign_refresh_token(user.id, uuid.uuid4().hex)

    db.add(
        RefreshToken(
            token_hash=hash_token(refresh_token),
            user_id=user.id,
            expires_at=utc_now() + timedelta(days=JWT_REFRESH_EXPIRES_DAYS),
        )
    )
    user.last_login_at = utc_now()
    user.presence = "ONLINE"
    db.commit()
    db.refresh(user)

    record_audit_log(db, "USER_LOGIN", "User", actor_id=user.id, branch_id=user.branch_id, entity_id=user.id, request=request)

    return {
        "success": True,
        "data": {
            "accessToken": access_token,
            "refreshToken": refresh_token,
            "user": serialize_user(user),
        },
    }


@router.post("/refresh")
def refresh_token(payload: RefreshRequest, db: Session = Depends(get_db)):
    try:
        decoded = jwt.decode(payload.refreshToken, JWT_REFRESH_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise UnauthorizedError("Invalid or expired refresh token")

    if decoded.get("type") != "refresh":
        raise UnauthorizedError("Invalid token type")

    stored = db.query(RefreshToken).filter(RefreshToken.token_hash == hash_token(payload.refreshToken)).first()
    if not stored or stored.revoked_at or stored.expires_at < utc_now():
        raise UnauthorizedError("Refresh token revoked or expired")

    user = db.query(User).filter(User.id == stored.user_id).first()
    if not user or not user.is_active:
        raise UnauthorizedError("User inactive or missing")

    new_access = sign_access_token(user)
    new_refresh = sign_refresh_token(user.id, uuid.uuid4().hex)
    stored.revoked_at = utc_now()
    db.add(
        RefreshToken(
            token_hash=hash_token(new_refresh),
            user_id=user.id,
            expires_at=utc_now() + timedelta(days=JWT_REFRESH_EXPIRES_DAYS),
        )
    )
    db.commit()

    return {"success": True, "data": {"accessToken": new_access, "refreshToken": new_refresh}}


@router.post("/logout")
def logout(payload: LogoutRequest, actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    if payload.refreshToken:
        token = (
            db.query(RefreshToken)
            .filter(RefreshToken.token_hash == hash_token(payload.refreshToken), RefreshToken.user_id == actor.id)
            .first()
        )
        if token:
            token.revoked_at = utc_now()
    actor.presence = "OFFLINE"
    db.commit()
    return {"success": True, "data": {"message": "Logged out"}}


@router.get("/me")
def me(actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    user = (
        db.query(User)
        .options(joinedload(User.branch), joinedload(User.team_leader))
        .filter(User.id == actor.id)
        .first()
    )
    tel = db.query(TelephonyConfig).filter(TelephonyConfig.id == "CENTRAL_TELEPHONY").first()
    pending_call = (
        db.query(Call)
        .options(joinedload(Call.lead))
        .filter(
            Call.employee_id == actor.id,
            Call.disposition_submitted.is_(False),
            Call.status.in_(["COMPLETED", "MISSED", "NO_ANSWER", "BUSY", "FAILED"]),
        )
        .order_by(Call.ended_at.desc())
        .first()
    )

    pending_payload = None
    if pending_call:
        pending_payload = {
            "id": pending_call.id,
            "callSid": pending_call.call_sid,
            "leadId": pending_call.lead_id,
            "customerPhone": pending_call.customer_phone,
            "direction": pending_call.direction,
            "durationSeconds": pending_call.duration_seconds,
            "status": pending_call.status,
            "endedAt": iso_dt(pending_call.ended_at),
            "lead": (
                {
                    "id": pending_call.lead.id,
                    "fullName": pending_call.lead.full_name,
                    "company": pending_call.lead.company,
                    "status": pending_call.lead.status,
                }
                if pending_call.lead
                else None
            ),
        }

    return {
        "success": True,
        "data": {
            "user": serialize_user(user),
            "centralNumbers": (
                {
                    "provider": tel.provider,
                    "incomingNumber": tel.incoming_number,
                    "outgoingNumber": tel.outgoing_number,
                    "autoRecordAll": tel.auto_record_all,
                    "isActive": tel.is_active,
                }
                if tel
                else None
            ),
            "pendingDispositionCall": pending_payload,
        },
    }


@router.post("/fcm-token")
def register_fcm(payload: FcmRequest, actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    if not payload.fcmToken.strip():
        raise BadRequestError("FCM token cannot be empty")
    actor.fcm_token = payload.fcmToken.strip()
    db.commit()
    return {"success": True, "data": {"registered": True}}


@router.get("/demo-accounts")
def demo_accounts(db: Session = Depends(get_db)):
    if not ENABLE_DEMO_QUICK_SWITCH:
        return {"success": True, "data": []}
    users = (
        db.query(User)
        .options(joinedload(User.branch))
        .filter(User.is_active.is_(True))
        .order_by(User.extension.asc())
        .all()
    )
    return {
        "success": True,
        "data": [
            {
                "id": u.id,
                "name": u.name,
                "email": u.email,
                "role": u.role,
                "extension": u.extension,
                "branch": {"id": u.branch.id, "name": u.branch.name, "code": u.branch.code} if u.branch else None,
            }
            for u in users
        ],
    }
