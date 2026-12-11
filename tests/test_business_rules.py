import os
from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_myconnect.db")
os.environ.setdefault("STORAGE_LOCAL_DIR", "./test_storage")

from app.main import app  # noqa: E402


def login_as(client: TestClient, email: str) -> str:
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": "Password@123"})
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["accessToken"]


def test_all_business_rules_and_workflows():
    with TestClient(app) as client:
        # 1. Health & SPA Frontend Check
        assert client.get("/health").status_code == 200
        spa = client.get("/")
        assert spa.status_code == 200
        assert "MY CONNECT" in spa.text

        super_token = login_as(client, "superadmin@myconnect.in")
        mum_admin_token = login_as(client, "mumbai.admin@myconnect.in")
        mum_tl_token = login_as(client, "rohan.tl@myconnect.in")
        mum_emp_token = login_as(client, "ananya@myconnect.in")
        del_admin_token = login_as(client, "delhi.admin@myconnect.in")

        branches = client.get("/api/v1/branches", headers={"Authorization": f"Bearer {super_token}"}).json()["data"]
        mum_id = next(b["id"] for b in branches if b["code"] == "MUM")
        del_id = next(b["id"] for b in branches if b["code"] == "DEL")

        del_calls = client.get("/api/v1/calls", headers={"Authorization": f"Bearer {del_admin_token}"}).json()["data"]["items"]
        del_recorded_id = next(c["id"] for c in del_calls if c["hasRecording"])

        # Rules #1 & #2: Only Super Admin configures central telephony with 2 distinct numbers
        r_forbidden = client.put(
            "/api/v1/telephony/config",
            headers={"Authorization": f"Bearer {mum_admin_token}"},
            json={"provider": "EXOTEL", "incomingNumber": "+918045681000", "outgoingNumber": "+918045682000"},
        )
        assert r_forbidden.status_code == 403

        r_same = client.put(
            "/api/v1/telephony/config",
            headers={"Authorization": f"Bearer {super_token}"},
            json={"provider": "SIMULATOR", "incomingNumber": "+918045681000", "outgoingNumber": "+918045681000"},
        )
        assert r_same.status_code == 400

        # Rule #3: Branches cannot hold separate telephony credentials or virtual numbers
        r_branch_tel = client.post(
            "/api/v1/branches",
            headers={"Authorization": f"Bearer {super_token}"},
            json={"name": "Pune Hub", "code": "PUN", "city": "Pune", "extensionPrefix": 4000, "incomingNumber": "+912011223344"},
        )
        assert r_branch_tel.status_code == 400
        assert r_branch_tel.json()["error"]["code"] == "BRANCH_TELEPHONY_FORBIDDEN"

        # Rule #4: Branch Admin creates employee -> auto-generates unique extension
        r_user = client.post(
            "/api/v1/users",
            headers={"Authorization": f"Bearer {mum_admin_token}"},
            json={"name": "Pooja Nair", "email": f"pooja.{int(datetime.now().timestamp())}@myconnect.in", "role": "EMPLOYEE"},
        )
        assert r_user.status_code == 201
        assert r_user.json()["data"]["branchId"] == mum_id
        assert r_user.json()["data"]["extension"].startswith("100")

        # Rules #5, #8, #9: Outbound call, auto-recording, blocked dial until disposition, atomic CRM sync
        leads = client.get("/api/v1/leads", headers={"Authorization": f"Bearer {mum_emp_token}"}).json()["data"]["items"]
        lead_id = leads[0]["id"]

        dial = client.post(
            "/api/v1/telephony/calls/outbound",
            headers={"Authorization": f"Bearer {mum_emp_token}"},
            json={"leadId": lead_id},
        )
        assert dial.status_code == 201
        call_id = dial.json()["data"]["call"]["id"]
        assert dial.json()["data"]["call"]["virtualNumber"] == "+918045682000"

        assert client.post(f"/api/v1/telephony/calls/{call_id}/answer", headers={"Authorization": f"Bearer {mum_emp_token}"}).status_code == 200
        end = client.post(
            f"/api/v1/telephony/calls/{call_id}/end",
            headers={"Authorization": f"Bearer {mum_emp_token}"},
            json={"outcomeStatus": "COMPLETED", "simulatedDurationSeconds": 25},
        )
        assert end.status_code == 200
        assert end.json()["data"]["requiresDisposition"] is True

        blocked = client.post(
            "/api/v1/telephony/calls/outbound",
            headers={"Authorization": f"Bearer {mum_emp_token}"},
            json={"leadId": lead_id},
        )
        assert blocked.status_code == 409
        assert blocked.json()["error"]["code"] == "DISPOSITION_REQUIRED"

        followup_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        disp = client.post(
            f"/api/v1/calls/{call_id}/disposition",
            headers={"Authorization": f"Bearer {mum_emp_token}"},
            json={
                "callOutcome": "CONNECTED",
                "leadDisposition": "CALLBACK_SCHEDULED",
                "notes": "Verified Python FastAPI disposition flow.",
                "nextFollowUpAt": followup_iso,
            },
        )
        assert disp.status_code == 201
        assert disp.json()["data"]["followUp"] is not None

        # Rules #6 & #7: Recording isolation
        assert client.get("/api/v1/recordings", headers={"Authorization": f"Bearer {mum_emp_token}"}).status_code == 403
        assert client.get(f"/api/v1/recordings/{call_id}/stream", headers={"Authorization": f"Bearer {mum_emp_token}"}).status_code == 403
        assert client.get(f"/api/v1/recordings/{call_id}/stream", headers={"Authorization": f"Bearer {mum_tl_token}"}).status_code == 403
        assert client.get(f"/api/v1/recordings/{del_recorded_id}/stream", headers={"Authorization": f"Bearer {mum_admin_token}"}).status_code == 403

        own_rec = client.get(f"/api/v1/recordings/{call_id}/stream", headers={"Authorization": f"Bearer {mum_admin_token}"})
        assert own_rec.status_code == 200
        assert own_rec.content.startswith(b"RIFF")

        super_rec = client.get(f"/api/v1/recordings/{del_recorded_id}/stream", headers={"Authorization": f"Bearer {super_token}"})
        assert super_rec.status_code == 200

        # Rule #10: Branch isolation
        assert client.get(f"/api/v1/leads?branchId={del_id}", headers={"Authorization": f"Bearer {mum_admin_token}"}).status_code == 403

        # CSV Import + Reports + Exports (CSV, XLSX, PDF)
        csv_data = "Full Name,Phone,Company,City\nTest Buyer,9820771122,Test Co,Mumbai\n"
        imp = client.post(
            "/api/v1/leads/import/execute",
            headers={"Authorization": f"Bearer {mum_admin_token}"},
            data={"distributionMode": "ROUND_ROBIN"},
            files={"file": ("leads.csv", csv_data.encode("utf-8"), "text/csv")},
        )
        assert imp.status_code == 201
        assert imp.json()["data"]["batch"]["importedCount"] == 1

        assert client.get("/api/v1/reports/overview", headers={"Authorization": f"Bearer {super_token}"}).status_code == 200
        assert client.get("/api/v1/reports/export?format=csv", headers={"Authorization": f"Bearer {mum_admin_token}"}).status_code == 200
        assert client.get("/api/v1/reports/export?format=xlsx", headers={"Authorization": f"Bearer {mum_admin_token}"}).status_code == 200
        assert client.get("/api/v1/reports/export?format=pdf", headers={"Authorization": f"Bearer {mum_admin_token}"}).status_code == 200

        # Inbound simulation + same-branch transfer + cross-branch transfer rejection
        sim = client.post(
            "/api/v1/telephony/simulate/inbound",
            headers={"Authorization": f"Bearer {mum_admin_token}"},
            json={"customerPhone": "+919823445566", "targetExtension": "1003"},
        )
        assert sim.status_code == 201
        in_id = sim.json()["data"]["call"]["id"]
        assert client.post(f"/api/v1/telephony/calls/{in_id}/answer", headers={"Authorization": f"Bearer {mum_emp_token}"}).status_code == 200
        assert client.post(f"/api/v1/telephony/calls/{in_id}/transfer", headers={"Authorization": f"Bearer {mum_emp_token}"}, json={"targetExtension": "2003"}).status_code == 403
        xfer = client.post(f"/api/v1/telephony/calls/{in_id}/transfer", headers={"Authorization": f"Bearer {mum_emp_token}"}, json={"targetExtension": "1004", "transferNote": "Pricing check"})
        assert xfer.status_code == 200
        assert xfer.json()["data"]["transferredCall"]["employeeExtension"] == "1004"

        # Exotel 0-prefixed webhook + Diagnostics
        assert client.get("/api/v1/telephony/diagnostics", headers={"Authorization": f"Bearer {mum_admin_token}"}).status_code == 403
        diag = client.get("/api/v1/telephony/diagnostics", headers={"Authorization": f"Bearer {super_token}"})
        assert diag.status_code == 200
        exo = client.post(
            "/api/v1/telephony/webhooks/exotel",
            headers={"x-webhook-secret": "myconnect_webhook_secret_token"},
            json={"CallSid": f"EXO-{int(datetime.now().timestamp())}", "From": "09821112233", "Status": "completed", "DialCallDuration": "19"},
        )
        assert exo.status_code == 200
        assert exo.json()["data"]["isRecorded"] is True
