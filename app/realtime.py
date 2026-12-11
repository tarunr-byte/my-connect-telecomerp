import jwt
import socketio
from app.config import CORS_ORIGIN, JWT_ACCESS_SECRET
from app.database import SessionLocal
from app.models import User

cors_origins = "*" if CORS_ORIGIN == "*" else [s.strip() for s in CORS_ORIGIN.split(",") if s.strip()]
sio = socketio.AsyncServer(async_mode="asgi", cors_allowed_origins=cors_origins)


@sio.event
async def connect(sid, environ, auth):
    token = None
    if isinstance(auth, dict):
        token = auth.get("token")
    if not token:
        auth_header = environ.get("HTTP_AUTHORIZATION", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
    if not token:
        return False

    try:
        decoded = jwt.decode(token, JWT_ACCESS_SECRET, algorithms=["HS256"])
        if decoded.get("type") != "access":
            return False
    except jwt.PyJWTError:
        return False

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == decoded.get("sub")).first()
        if not user or not user.is_active:
            return False
        user.presence = "ONLINE"
        db.commit()
        user_info = {
            "id": user.id,
            "name": user.name,
            "role": user.role,
            "branchId": user.branch_id,
            "teamLeaderId": user.team_leader_id,
            "extension": user.extension,
        }
    finally:
        db.close()

    await sio.save_session(sid, user_info)
    await sio.enter_room(sid, f"user:{user_info['id']}")
    if user_info["role"] == "SUPER_ADMIN":
        await sio.enter_room(sid, "global:super_admin")
    if user_info["branchId"]:
        await sio.enter_room(sid, f"branch:{user_info['branchId']}")
    if user_info["role"] == "TEAM_LEADER":
        await sio.enter_room(sid, f"team:{user_info['id']}")
    elif user_info["teamLeaderId"]:
        await sio.enter_room(sid, f"team:{user_info['teamLeaderId']}")

    await emit_presence_update(
        user_info["branchId"],
        user_info["teamLeaderId"],
        {
            "userId": user_info["id"],
            "name": user_info["name"],
            "extension": user_info["extension"],
            "presence": "ONLINE",
        },
    )
    return True


@sio.event
async def disconnect(sid):
    try:
        user_info = await sio.get_session(sid)
    except KeyError:
        return
    if not user_info:
        return

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == user_info["id"]).first()
        if user:
            user.presence = "OFFLINE"
            db.commit()
    finally:
        db.close()

    await emit_presence_update(
        user_info["branchId"],
        user_info["teamLeaderId"],
        {
            "userId": user_info["id"],
            "name": user_info["name"],
            "extension": user_info["extension"],
            "presence": "OFFLINE",
        },
    )


async def emit_to_user(user_id: str, event: str, payload: dict):
    await sio.emit(event, payload, room=f"user:{user_id}")


async def emit_call_event(
    branch_id: str,
    team_leader_id: str | None,
    employee_id: str,
    event: str,
    payload: dict,
):
    await sio.emit(event, payload, room=f"user:{employee_id}")
    await sio.emit(event, payload, room=f"branch:{branch_id}")
    await sio.emit(event, payload, room="global:super_admin")
    if team_leader_id:
        await sio.emit(event, payload, room=f"team:{team_leader_id}")


async def emit_presence_update(
    branch_id: str | None,
    team_leader_id: str | None,
    payload: dict,
):
    if branch_id:
        await sio.emit("presence:changed", payload, room=f"branch:{branch_id}")
    if team_leader_id:
        await sio.emit("presence:changed", payload, room=f"team:{team_leader_id}")
    await sio.emit("presence:changed", payload, room="global:super_admin")
