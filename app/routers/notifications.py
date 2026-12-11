from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from app.database import get_db
from app.models import Notification, User
from app.realtime import emit_to_user
from app.security import get_current_actor
from app.serializers import serialize_notification

router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])


async def dispatch_notification(
    db: Session,
    user_id: str,
    branch_id: str | None,
    title: str,
    body: str,
    notif_type: str,
    reference_id: str | None = None,
) -> None:
    notif = Notification(
        user_id=user_id,
        branch_id=branch_id,
        title=title,
        body=body,
        type=notif_type,
        reference_id=reference_id,
    )
    db.add(notif)
    db.commit()
    db.refresh(notif)
    await emit_to_user(user_id, "notification:new", serialize_notification(notif))


@router.get("")
def list_notifications(actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    items = (
        db.query(Notification)
        .filter(Notification.user_id == actor.id)
        .order_by(Notification.created_at.desc())
        .limit(40)
        .all()
    )
    unread = (
        db.query(Notification)
        .filter(Notification.user_id == actor.id, Notification.is_read.is_(False))
        .count()
    )
    return {"success": True, "data": {"items": [serialize_notification(n) for n in items], "unreadCount": unread}}


@router.patch("/{notif_id}/read")
def mark_read(notif_id: str, actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    db.query(Notification).filter(Notification.id == notif_id, Notification.user_id == actor.id).update(
        {"is_read": True}
    )
    db.commit()
    return {"success": True, "data": {"read": True}}


@router.post("/read-all")
def mark_all_read(actor: User = Depends(get_current_actor), db: Session = Depends(get_db)):
    db.query(Notification).filter(Notification.user_id == actor.id, Notification.is_read.is_(False)).update(
        {"is_read": True}
    )
    db.commit()
    return {"success": True, "data": {"readAll": True}}
