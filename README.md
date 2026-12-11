# MY CONNECT: Multi-Branch Tele-Calling ERP and CRM

MY CONNECT is a centralized cloud telephony, multi-branch operations, and customer relationship management (CRM) platform built for organizations running calling teams across multiple cities.

This package provides a self-contained Python (FastAPI + SQLAlchemy + python-socketio) runtime that serves both the REST/WebSocket API and the compiled React web application from a single service, ready for GitHub hosting and Render.com deployment.

## Architecture Summary

- **Single Central Switchboard:** All branches operate through one organization-level telephony configuration (`TelephonyConfig`) with strictly two virtual numbers: one central incoming number and one central outgoing number. Branches do not maintain separate telephony accounts or phone numbers.
- **Role-Based Operations:** Four distinct roles (`SUPER_ADMIN`, `BRANCH_ADMIN`, `TEAM_LEADER`, `EMPLOYEE`) share one backend with strict server-side branch isolation (`branch_id` scoping on queries and mutations).
- **Automated Extension Allocation:** Onboarding a branch user atomically allocates a globally unique numeric extension from the branch's assigned block (`1000` series, `2000` series, `3000` series).
- **Mandatory Post-Call Disposition:** Disconnecting a call locks subsequent outbound dialing (`409 DISPOSITION_REQUIRED`) until the agent logs the call outcome, lead disposition, notes, and any scheduled follow-up.
- **Private Recording Vault:** Connected calls are recorded automatically (`SIMULATOR` browser capture or synthetic WAV fallback, and server-side Exotel/Plivo download). Recording listing and audio streaming (`GET /api/v1/recordings/{call_id}/stream`) are restricted to `SUPER_ADMIN` and same-branch `BRANCH_ADMIN` users.

## Enforced Business Rules

1. Only `SUPER_ADMIN` can view credentials or update the central telephony provider configuration.
2. The organization maintains strictly two distinct virtual numbers (incoming DID and outgoing DID).
3. Branches cannot store separate provider accounts or telephone numbers.
4. Every user has an individual login and a globally unique extension.
5. Eligible connected calls are recorded automatically when central auto-recording is enabled.
6. Employees and Team Leaders cannot play, list, or download call recordings (`403 RECORDING_ACCESS_DENIED`).
7. Recording playback is restricted to authorized administrators and isolated by branch.
8. Call disposition opens automatically upon call disconnection and blocks new outbound calls until submitted.
9. Dispositions, notes, and follow-up schedules commit atomically to the CRM timeline.
10. Branch admins, team leaders, and employees cannot query or mutate records outside their assigned branch.

## Project Structure

```text
.
├── app/
│   ├── main.py                # FastAPI application, SPA static handler, and Socket.IO ASGI entrypoint
│   ├── config.py              # Environment variable configuration
│   ├── database.py            # SQLAlchemy engine (SQLite WAL mode or PostgreSQL)
│   ├── models.py              # Relational database schema
│   ├── security.py            # Bcrypt password hashing, JWT tokens, RBAC, and branch guards
│   ├── phone_utils.py         # E.164 and 0-prefixed carrier phone normalization
│   ├── storage.py             # Private non-public recording storage and WAV fallback generator
│   ├── telephony_provider.py  # Exotel and Plivo REST dispatch, health check, and recording proxy
│   ├── realtime.py            # python-socketio server with JWT handshake and scoped rooms
│   ├── seed.py                # Idempotent demo seed data initialization
│   └── routers/               # Auth, branches, users, leads, telephony, calls, recordings, followups, reports
├── static/                    # Compiled production web UI bundle
├── tests/
│   └── test_business_rules.py # Automated integration suite covering all 10 business rules
├── requirements.txt           # Python package dependencies
├── render.yaml                # Render.com Blueprint configuration
├── .env.example               # Template environment configuration (no real credentials)
└── LICENSE                    # MIT License
```

## Local Development Setup

Requirements: Python 3.11 or newer.

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:asgi_app --host 0.0.0.0 --port 8000 --reload
```

Open `http://localhost:8000` in a browser. On first boot, the application creates the SQLite database tables (`WAL` mode enabled) and seeds sample branches, users, leads, calls, and follow-ups if the database is empty.

Run the automated test suite:

```bash
pytest -v
```

## Deploying to Render.com via GitHub

1. Push the contents of this folder to a GitHub repository.
2. In the Render dashboard, choose **New > Blueprint** (using `render.yaml`) or **New > Web Service** connected to your repository.
3. Verify the service settings match `render.yaml`:
   - **Runtime:** Python 3 (`PYTHON_VERSION=3.11.11` via `.python-version` or env var)
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `uvicorn app.main:asgi_app --host 0.0.0.0 --port $PORT`
   - **Health Check Path:** `/health`
4. Set strong secret values for `JWT_ACCESS_SECRET`, `JWT_REFRESH_SECRET`, and `WEBHOOK_SECRET` (auto-generated when deploying via `render.yaml`).
5. **Production Persistence Note:** Render's free instance filesystem is ephemeral across restarts. For persistent production storage, attach a Render PostgreSQL database via `DATABASE_URL` and configure persistent storage for call recordings.

## Environment Variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `PORT` | `8000` | HTTP server port (set automatically by Render) |
| `DATABASE_URL` | `sqlite:///./myconnect.db` | SQLAlchemy connection URI (SQLite or PostgreSQL) |
| `JWT_ACCESS_SECRET` | Dev placeholder | Signing key for short-lived access tokens |
| `JWT_REFRESH_SECRET` | Dev placeholder | Signing key for refresh tokens |
| `WEBHOOK_SECRET` | Dev placeholder | Shared secret validated on Exotel/Plivo webhook requests |
| `STORAGE_LOCAL_DIR` | `./storage` | Private directory for archived call recordings |
| `CORS_ORIGIN` | `*` | Allowed browser origins (comma-separated in production) |
| `ENABLE_DEMO_QUICK_SWITCH` | `true` | Set to `false` in production to hide quick-login demo buttons |

## Demo Accounts (Synthetic Seed Fixtures)

The seed script creates synthetic test accounts for evaluation only (password for all seeded accounts: `Password@123`). Disable `ENABLE_DEMO_QUICK_SWITCH` and remove or rotate these accounts before production use.

| Role | Email | Branch | Extension |
| --- | --- | --- | --- |
| Super Admin | `superadmin@myconnect.in` | Headquarters | `0001` |
| Branch Admin | `mumbai.admin@myconnect.in` | Mumbai (`MUM`) | `1001` |
| Team Leader | `rohan.tl@myconnect.in` | Mumbai (`MUM`) | `1002` |
| Telecaller | `ananya@myconnect.in` | Mumbai (`MUM`) | `1003` |
| Branch Admin | `delhi.admin@myconnect.in` | Delhi (`DEL`) | `2001` |
| Branch Admin | `blr.admin@myconnect.in` | Bengaluru (`BLR`) | `3001` |

## Legal, Privacy, and Telecom Compliance Notice

- **Credentials and Sample Data:** This repository contains no live carrier credentials, real customer records, or active phone numbers. All seeded telephone numbers and account identifiers are synthetic placeholders.
- **Call Recording Consent:** Automatic call recording is enabled by default in configuration. Operators deploying this software with live PSTN providers (Exotel, Plivo, or other carriers) are solely responsible for obtaining caller consent, displaying required notices, and complying with applicable telecommunications regulations (such as TRAI DLT registration in India or local wiretapping laws).
- **Access Control:** Call recording endpoints enforce role and branch checks at the application layer. Deploy behind HTTPS/TLS in production so bearer tokens and audio streams remain encrypted in transit.
- **License:** Distributed under the terms of the [MIT License](LICENSE).
