import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional
import bcrypt
import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session
from app.config import (
    JWT_ACCESS_EXPIRES_MINUTES,
    JWT_ACCESS_SECRET,
    JWT_REFRESH_EXPIRES_DAYS,
    JWT_REFRESH_SECRET,
)
from app.database import get_db
from app.errors import ForbiddenError, UnauthorizedError
from app.models import AuditLog, Branch, User

bearer_scheme = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=10)).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def sign_access_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user.id,
        "role": user.role,
        "branchId": user.branch_id,
        "extension": user.extension,
        "type": "access",
        "iat": now,
        "exp": now + timedelta(minutes=JWT_ACCESS_EXPIRES_MINUTES),
    }
    return jwt.encode(payload, JWT_ACCESS_SECRET, algorithm="HS256")


def sign_refresh_token(user_id: str, jti: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user_id,
        "type": "refresh",
        "jti": jti,
        "iat": now,
        "exp": now + timedelta(days=JWT_REFRESH_EXPIRES_DAYS),
    }
    return jwt.encode(payload, JWT_REFRESH_SECRET, algorithm="HS256")


def get_current_actor(
    creds: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    if not creds or not creds.credentials:
        raise UnauthorizedError("Missing bearer token")

    try:
        decoded = jwt.decode(creds.credentials, JWT_ACCESS_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise UnauthorizedError("Invalid or expired access token")

    if decoded.get("type") != "access":
        raise UnauthorizedError("Invalid token type")

    user = db.query(User).filter(User.id == decoded.get("sub")).first()
    if not user or not user.is_active:
        raise UnauthorizedError("User account is inactive or missing")

    if user.role != "SUPER_ADMIN" and user.branch_id:
        branch = db.query(Branch).filter(Branch.id == user.branch_id).first()
        if branch and not branch.is_active:
            raise ForbiddenError("Assigned branch is currently deactivated", "BRANCH_INACTIVE")

    return user


def require_roles(actor: User, allowed: Iterable[str]) -> None:
    if actor.role not in set(allowed):
        raise ForbiddenError(f"Role {actor.role} is not permitted to perform this action")


def assert_branch_access(actor: User, target_branch_id: Optional[str]) -> None:
    if actor.role == "SUPER_ADMIN":
        return
    if not actor.branch_id or not target_branch_id or actor.branch_id != target_branch_id:
        raise ForbiddenError("Cross-branch data access is prohibited", "BRANCH_ISOLATION_VIOLATION")


def resolve_branch_filter(actor: User, requested_branch_id: Optional[str] = None) -> Optional[str]:
    if actor.role == "SUPER_ADMIN":
        return requested_branch_id or None
    if not actor.branch_id:
        raise ForbiddenError("User is not bound to a branch", "BRANCH_MISSING")
    if requested_branch_id and requested_branch_id != actor.branch_id:
        raise ForbiddenError("Cannot query data outside your assigned branch", "BRANCH_ISOLATION_VIOLATION")
    return actor.branch_id


def can_access_recordings(role: str) -> bool:
    return role in ("SUPER_ADMIN", "BRANCH_ADMIN")


def record_audit_log(
    db: Session,
    action: str,
    entity_type: str,
    actor_id: Optional[str] = None,
    branch_id: Optional[str] = None,
    entity_id: Optional[str] = None,
    details: Optional[dict] = None,
    request: Optional[Request] = None,
) -> None:
    try:
        ip = request.client.host if request and request.client else None
        db.add(
            AuditLog(
                actor_id=actor_id,
                branch_id=branch_id,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                details=json.dumps(details) if details else None,
                ip_address=ip,
            )
        )
        db.commit()
    except Exception:
        db.rollback()
