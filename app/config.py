import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

PORT = int(os.getenv("PORT", "8000"))
NODE_ENV = os.getenv("NODE_ENV", "development")
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{(BASE_DIR / 'myconnect.db').as_posix()}")

if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

JWT_ACCESS_SECRET = os.getenv(
    "JWT_ACCESS_SECRET", "myconnect_dev_access_secret_change_in_prod_32chars"
)
JWT_REFRESH_SECRET = os.getenv(
    "JWT_REFRESH_SECRET", "myconnect_dev_refresh_secret_change_in_prod_32chars"
)
JWT_ACCESS_EXPIRES_MINUTES = int(os.getenv("JWT_ACCESS_EXPIRES_MINUTES", "15"))
JWT_REFRESH_EXPIRES_DAYS = int(os.getenv("JWT_REFRESH_EXPIRES_DAYS", "7"))
CORS_ORIGIN = os.getenv("CORS_ORIGIN", "*")
STORAGE_LOCAL_DIR = Path(os.getenv("STORAGE_LOCAL_DIR", str(BASE_DIR / "storage")))
if not STORAGE_LOCAL_DIR.is_absolute():
    STORAGE_LOCAL_DIR = (BASE_DIR / STORAGE_LOCAL_DIR).resolve()

WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "myconnect_webhook_secret_token")
ENABLE_DEMO_QUICK_SWITCH = os.getenv("ENABLE_DEMO_QUICK_SWITCH", "true").lower() in (
    "1",
    "true",
    "yes",
)
