from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
import socketio
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from app.config import BASE_DIR, CORS_ORIGIN
from app.database import Base, SessionLocal, engine
from app.errors import AppError
from app.realtime import sio
from app.routers import (
    auth,
    branches,
    calls,
    followups,
    leads,
    notifications,
    recordings,
    reports,
    telephony,
    users,
)
from app.seed import seed_database

STATIC_DIR = BASE_DIR / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        seed_database(db)
    finally:
        db.close()
    yield


app = FastAPI(
    title="MY CONNECT Enterprise Tele-calling ERP & CRM",
    version="1.0.0",
    lifespan=lifespan,
)

origins = ["*"] if CORS_ORIGIN == "*" else [s.strip() for s in CORS_ORIGIN.split(",") if s.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(AppError)
async def app_error_handler(_request: Request, exc: AppError):
    err_body = {"code": exc.code, "message": exc.message}
    if exc.details is not None:
        err_body["details"] = exc.details
    return JSONResponse(status_code=exc.status_code, content={"success": False, "error": err_body})


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=400,
        content={
            "success": False,
            "error": {"code": "VALIDATION_ERROR", "message": "Invalid request payload", "details": exc.errors()},
        },
    )


@app.get("/health")
def health():
    return {
        "success": True,
        "service": "my-connect-python",
        "status": "healthy",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


app.include_router(auth.router)
app.include_router(branches.router)
app.include_router(users.router)
app.include_router(leads.router)
app.include_router(telephony.router)
app.include_router(calls.router)
app.include_router(recordings.router)
app.include_router(followups.router)
app.include_router(reports.router)
app.include_router(notifications.router)

assets_dir = STATIC_DIR / "assets"
if assets_dir.is_dir():
    app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")


@app.get("/{full_path:path}")
def spa_fallback(full_path: str):
    if full_path.startswith("api/") or full_path.startswith("socket.io"):
        return JSONResponse(
            status_code=404,
            content={"success": False, "error": {"code": "ROUTE_NOT_FOUND", "message": "API endpoint not found"}},
        )
    candidate = (STATIC_DIR / full_path).resolve()
    if full_path and candidate.is_file() and str(candidate).startswith(str(STATIC_DIR.resolve())):
        return FileResponse(candidate)
    index_file = STATIC_DIR / "index.html"
    if index_file.is_file():
        return FileResponse(index_file)
    return {"service": "my-connect-python", "status": "api_online"}


asgi_app = socketio.ASGIApp(sio, other_asgi_app=app)
