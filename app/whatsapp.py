"""WhatsApp Business Cloud API (Meta) — send messages + parse incoming webhooks.

Docs: https://developers.facebook.com/docs/whatsapp/cloud-api
"""
import os
import logging

import httpx

logger = logging.getLogger("whatsapp")

WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN", "")
PHONE_NUMBER_ID = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
VERIFY_TOKEN = os.getenv("WHATSAPP_VERIFY_TOKEN", "change-me")
GRAPH_URL = f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages"


async def send_text(to: str, body: str) -> bool:
    """Send a plain text WhatsApp message. `to` is an international number, no '+'."""
    if not WHATSAPP_TOKEN or not PHONE_NUMBER_ID:
        # Dev mode: no credentials configured — log instead of sending.
        logger.info("[DEV — not sent] to=%s : %s", to, body)
        return True
    payload = {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "text",
        "text": {"body": body},
    }
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}"}
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(GRAPH_URL, json=payload, headers=headers)
        if r.status_code >= 300:
            logger.error("WhatsApp send failed %s: %s", r.status_code, r.text)
            return False
    return True


def parse_incoming(payload: dict) -> list[dict]:
    """Extract text messages from a webhook payload.

    Returns a list of {"from": phone, "text": body, "name": profile_name}.
    Ignores statuses (delivered/read receipts) and non-text messages.
    """
    out = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            contacts = {c["wa_id"]: c.get("profile", {}).get("name")
                        for c in value.get("contacts", [])}
            for msg in value.get("messages", []):
                if msg.get("type") != "text":
                    continue
                out.append({
                    "from": msg["from"],
                    "text": msg["text"]["body"],
                    "name": contacts.get(msg["from"]),
                })
    return out
