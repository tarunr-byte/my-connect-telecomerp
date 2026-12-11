import base64
from typing import Optional
import httpx
from app.models import TelephonyConfig
from app.phone_utils import to_exotel_phone, to_plivo_phone


async def dispatch_provider_outbound_call(
    config: TelephonyConfig,
    customer_phone: str,
    agent_ext: str,
    call_sid: str,
    status_callback_url: Optional[str] = None,
) -> dict:
    if config.provider == "SIMULATOR":
        return {"dispatched": True, "providerCallSid": call_sid, "mode": "SIMULATOR"}

    if config.provider == "EXOTEL":
        if not config.account_sid or not config.api_key or not config.api_secret:
            return {
                "dispatched": False,
                "mode": "EXOTEL",
                "error": "Exotel credentials incomplete; running in local fallback mode",
            }
        subdomain = config.subdomain or "api.exotel.com"
        url = f"https://{subdomain}/v1/Accounts/{config.account_sid}/Calls/connect.json"
        payload = {
            "From": to_exotel_phone(agent_ext),
            "To": to_exotel_phone(customer_phone),
            "CallerId": to_exotel_phone(config.outgoing_number),
            "CallType": "trans",
            "Record": "true" if config.auto_record_all else "false",
            "CustomField": call_sid,
        }
        if status_callback_url:
            payload["StatusCallback"] = status_callback_url
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(url, data=payload, auth=(config.api_key, config.api_secret))
            if resp.status_code >= 400:
                return {"dispatched": False, "mode": "EXOTEL", "error": f"Exotel HTTP {resp.status_code}"}
            data = resp.json()
            sid = data.get("Call", {}).get("Sid") or call_sid
            return {"dispatched": True, "providerCallSid": sid, "mode": "EXOTEL"}
        except Exception as exc:
            return {"dispatched": False, "mode": "EXOTEL", "error": str(exc)}

    if config.provider == "PLIVO":
        if not config.account_sid or not config.api_secret:
            return {
                "dispatched": False,
                "mode": "PLIVO",
                "error": "Plivo credentials missing; running in local fallback mode",
            }
        url = f"https://api.plivo.com/v1/Account/{config.account_sid}/Call/"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    url,
                    json={
                        "from": to_plivo_phone(config.outgoing_number),
                        "to": to_plivo_phone(customer_phone),
                        "answer_url": status_callback_url or "https://example.com/plivo-answer",
                        "hangup_url": status_callback_url,
                    },
                    auth=(config.account_sid, config.api_secret),
                )
            if resp.status_code >= 400:
                return {"dispatched": False, "mode": "PLIVO", "error": f"Plivo HTTP {resp.status_code}"}
            sid = resp.json().get("request_uuid") or call_sid
            return {"dispatched": True, "providerCallSid": sid, "mode": "PLIVO"}
        except Exception as exc:
            return {"dispatched": False, "mode": "PLIVO", "error": str(exc)}

    return {"dispatched": True, "providerCallSid": call_sid, "mode": config.provider}


async def download_provider_recording(config: TelephonyConfig, recording_url: str) -> Optional[tuple[bytes, str, str]]:
    headers = {}
    if config.provider == "EXOTEL" and config.api_key and config.api_secret:
        token = base64.b64encode(f"{config.api_key}:{config.api_secret}".encode()).decode()
        headers["Authorization"] = f"Basic {token}"
    elif config.provider == "PLIVO" and config.account_sid and config.api_secret:
        token = base64.b64encode(f"{config.account_sid}:{config.api_secret}".encode()).decode()
        headers["Authorization"] = f"Basic {token}"

    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.get(recording_url, headers=headers)
        if resp.status_code >= 400 or not resp.content:
            return None
        mime = resp.headers.get("content-type", "audio/mpeg")
        ext = "wav" if "wav" in mime else "webm" if "webm" in mime else "mp3"
        return (resp.content, ext, mime)
    except Exception:
        return None


async def test_telephony_provider_connection(config: TelephonyConfig) -> dict:
    if config.provider == "SIMULATOR":
        return {
            "ok": True,
            "provider": "SIMULATOR",
            "message": "Local Cloud PBX Simulator is active and ready for live calls and audio capture.",
        }
    if config.provider == "EXOTEL":
        if not config.account_sid or not config.api_key or not config.api_secret:
            return {"ok": False, "provider": "EXOTEL", "message": "Missing Exotel Account SID, API Key, or API Secret."}
        subdomain = config.subdomain or "api.exotel.com"
        url = f"https://{subdomain}/v1/Accounts/{config.account_sid}.json"
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.get(url, auth=(config.api_key, config.api_secret))
            return (
                {"ok": True, "provider": "EXOTEL", "message": f"Exotel account {config.account_sid} verified."}
                if resp.status_code < 400
                else {"ok": False, "provider": "EXOTEL", "message": f"Exotel returned HTTP {resp.status_code}."}
            )
        except Exception as exc:
            return {"ok": False, "provider": "EXOTEL", "message": str(exc)}

    if not config.account_sid or not config.api_secret:
        return {"ok": False, "provider": "PLIVO", "message": "Missing Plivo Auth ID or Auth Token."}
    url = f"https://api.plivo.com/v1/Account/{config.account_sid}/"
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(url, auth=(config.account_sid, config.api_secret))
        return (
            {"ok": True, "provider": "PLIVO", "message": f"Plivo account {config.account_sid} verified."}
            if resp.status_code < 400
            else {"ok": False, "provider": "PLIVO", "message": f"Plivo returned HTTP {resp.status_code}."}
        )
    except Exception as exc:
        return {"ok": False, "provider": "PLIVO", "message": str(exc)}
