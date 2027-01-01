"""WhatsApp message formatting, manual click-to-chat fallback, and official Cloud API delivery."""
from __future__ import annotations

import hmac
import hashlib
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote

import requests

from secrets_store import get_keyring_status, get_secret

DEFAULT_API_VERSION = "v21.0"
WHATSAPP_STATUSES = (
    "Not configured",
    "Ready",
    "Uploading",
    "Sending",
    "Accepted by WhatsApp",
    "Awaiting delivery confirmation",
    "Delivered",
    "Read",
    "Failed",
)


def normalize_indian_mobile(raw_phone: str) -> tuple[str | None, str | None]:
    """
    Validate and normalize an Indian mobile number.

    Returns (display_e164, wa_digits), e.g. ('+919888888888', '919888888888'),
    or (None, None) if missing or invalid.
    """
    value = str(raw_phone or "").strip()
    if not value:
        return None, None
    compact = re.sub(r"[\s()-]", "", value)
    if compact.startswith("+91"):
        compact = compact[3:]
    elif compact.startswith("91") and len(compact) == 12:
        compact = compact[2:]
    if not re.fullmatch(r"[6-9][0-9]{9}", compact):
        return None, None
    return f"+91{compact}", f"91{compact}"


def format_display_date(raw_date: Any) -> str:
    """Format YYYY-MM-DD as '23 December 2026'."""
    text = str(raw_date or "").strip()
    if not text:
        return ""
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y"):
        try:
            dt = datetime.strptime(text, fmt)
            return f"{dt.day} {dt.strftime('%B %Y')}"
        except ValueError:
            continue
    return text


def format_rupees(value: Any) -> str:
    """Format a number as ₹1,700.00 using Indian digit grouping."""
    try:
        amount = float(value or 0)
    except (TypeError, ValueError):
        amount = 0.0
    neg = amount < 0
    abs_val = abs(amount)
    whole_str, frac_str = f"{abs_val:.2f}".split(".")
    if len(whole_str) > 3:
        last_three = whole_str[-3:]
        rest = whole_str[:-3]
        groups = []
        while len(rest) > 2:
            groups.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.insert(0, rest)
        whole_str = ",".join(groups) + "," + last_three
    prefix = "-₹" if neg else "₹"
    return f"{prefix}{whole_str}.{frac_str}"


def format_customer_name(raw_name: Any) -> str:
    name = str(raw_name or "").strip()
    if not name:
        return "Customer"
    if name == name.lower():
        return name.title()
    return name


def sanitize_message_text(text: str) -> str:
    """Normalize line endings to real newlines and remove accidental escaped newlines."""
    cleaned = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    cleaned = cleaned.replace("\\n", "\n")
    return cleaned.strip()


def build_whatsapp_message(
    kind: str,
    bill: Mapping[str, Any],
    shop_name: str,
    include_balance_due: bool = False,
) -> str:
    """Format the prepared WhatsApp message using real newline characters."""
    customer_name = format_customer_name(bill["customer_name"])
    bill_type = "service" if kind == "service" else "sales"
    invoice_no = str(bill["invoice_no"] or "").strip()
    raw_date = bill["service_date"] if kind == "service" else bill["sale_date"]
    display_date = format_display_date(raw_date)
    total = float(bill["total"] or 0)
    advance = float(bill["advance"] or 0)
    balance_due = max(total - advance, 0.0)
    clean_shop = str(shop_name or "SWARNA GOWRI AUTO WORLD").strip()

    lines = [
        f"Hello {customer_name},",
        "",
        f"Thank you for choosing {clean_shop}!",
        "",
        f"Your {bill_type} invoice is ready.",
        "",
        f"Invoice Number: {invoice_no}",
        f"Date: {display_date}",
    ]
    if kind == "service" and bill["vehicle_no"]:
        lines.append(f"Vehicle Number: {str(bill['vehicle_no']).strip()}")
    lines.append(f"Invoice Total: {format_rupees(total)}")
    if include_balance_due:
        lines.append(f"Balance Due: {format_rupees(balance_due)}")
    try:
        qr_holder = str(bill["qr_account_holder_snapshot"] or "").strip()
    except (KeyError, IndexError, TypeError):
        qr_holder = ""
    if qr_holder:
        lines.append(f"Payment Account: {qr_holder}")
    lines.extend([
        "",
        "Thank you for choosing us.",
        "",
        clean_shop,
    ])
    return "\n".join(lines)


def build_wa_me_url(wa_digits: str, message: str) -> str:
    """Build a properly URL-encoded WhatsApp click-to-chat URL."""
    return f"https://wa.me/{wa_digits}?text={quote(sanitize_message_text(message), safe='')}"


def build_whatsapp_share_payload(
    kind: str,
    bill: Mapping[str, Any],
    shop: Mapping[str, Any],
    include_balance_due: bool = False,
) -> dict[str, Any]:
    """Return normalized phone, prepared message (no/with balance due), and click-to-chat URL."""
    shop_name = str(shop.get("shop_name") or "SWARNA GOWRI AUTO WORLD")
    e164, wa_digits = normalize_indian_mobile(str(bill["customer_phone"] or ""))
    message = build_whatsapp_message(kind, bill, shop_name, include_balance_due=include_balance_due)
    message_with_balance = build_whatsapp_message(kind, bill, shop_name, include_balance_due=True)
    message_without_balance = build_whatsapp_message(kind, bill, shop_name, include_balance_due=False)
    if not wa_digits:
        return {
            "valid": False,
            "phone_e164": None,
            "wa_digits": None,
            "message": message,
            "message_with_balance": message_with_balance,
            "message_without_balance": message_without_balance,
            "include_balance_due": include_balance_due,
            "url": "",
            "error": "Add a valid 10-digit Indian mobile number to share this bill on WhatsApp.",
        }
    return {
        "valid": True,
        "phone_e164": e164,
        "wa_digits": wa_digits,
        "message": message,
        "message_with_balance": message_with_balance,
        "message_without_balance": message_without_balance,
        "include_balance_due": include_balance_due,
        "url": build_wa_me_url(wa_digits, message),
        "error": "",
    }


def _safe_error_detail(response: requests.Response) -> str:
    """Extract a readable API error without leaking tokens or secrets."""
    try:
        payload = response.json()
        err = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(err, dict):
            msg = str(err.get("message") or "").strip()
            code = err.get("code")
            low = msg.lower()
            if code == 190 or "invalid oauth access token" in low or "error validating access token" in low:
                return f"WhatsApp Access Token is invalid or expired (code {code or 190}). Update it in Settings → WhatsApp Automation."
            if code in (131047, 131026) or "re-engagement" in low or "24 hour" in low or "outside the allowed window" in low:
                return f"Customer is outside the 24-hour free-form messaging window (code {code}). Enable 'Use approved message template' to send this invoice PDF."
            if code in (132000, 132001, 132005, 132007, 132012, 132015) or "template" in low and ("not exist" in low or "not approved" in low or "paused" in low):
                return f"WhatsApp template is not approved or unavailable (code {code}): {msg}"
            if msg:
                return f"{msg} (code {code})" if code is not None else msg
    except Exception:
        pass
    return f"WhatsApp API returned HTTP {response.status_code}."


class WhatsAppCloudClient:
    """
    Official WhatsApp Business Cloud API client for PDF media upload and document messaging.
    Reads all credentials strictly from environment variables at runtime.
    Never stores, logs, or exposes access tokens or secrets.
    """

    def __init__(self, timeout: int = 20) -> None:
        self.access_token = get_secret("WHATSAPP_ACCESS_TOKEN")
        self.phone_number_id = get_secret("WHATSAPP_PHONE_NUMBER_ID")
        self.business_account_id = get_secret("WHATSAPP_BUSINESS_ACCOUNT_ID")
        self.api_version = (get_secret("WHATSAPP_API_VERSION", DEFAULT_API_VERSION) or DEFAULT_API_VERSION).lstrip("/")
        self.webhook_verify_token = get_secret("WHATSAPP_WEBHOOK_VERIFY_TOKEN")
        self.app_secret = get_secret("WHATSAPP_APP_SECRET")
        self.timeout = timeout

    def is_configured(self) -> bool:
        return bool(self.access_token and self.phone_number_id)

    def get_config_status(self) -> dict[str, Any]:
        """Return non-secret configuration status flags for the Settings UI."""
        kr_status = get_keyring_status()
        return {
            "configured": self.is_configured(),
            "status_label": "Connected (credentials configured)" if self.is_configured() else "Not configured",
            "api_version": self.api_version,
            "keyring": kr_status,
            "env_vars": [
                {"name": "WHATSAPP_ACCESS_TOKEN", "is_set": bool(self.access_token), "required": True},
                {"name": "WHATSAPP_PHONE_NUMBER_ID", "is_set": bool(self.phone_number_id), "required": True},
                {"name": "WHATSAPP_BUSINESS_ACCOUNT_ID", "is_set": bool(self.business_account_id), "required": False},
                {"name": "WHATSAPP_API_VERSION", "is_set": bool(get_secret("WHATSAPP_API_VERSION")), "required": False},
                {"name": "WHATSAPP_WEBHOOK_VERIFY_TOKEN", "is_set": bool(self.webhook_verify_token), "required": False},
                {"name": "WHATSAPP_APP_SECRET", "is_set": bool(self.app_secret), "required": False},
            ],
            "webhook_configured": bool(self.webhook_verify_token),
            "signature_verification_enabled": bool(self.app_secret),
        }

    def test_connection(self) -> dict[str, Any]:
        """Verify Phone Number ID & Access Token against Meta Graph API without sending a message."""
        if not self.is_configured():
            return {"ok": False, "error": "WhatsApp Access Token and Phone Number ID are required."}
        url = f"https://graph.facebook.com/{self.api_version}/{self.phone_number_id}"
        try:
            resp = requests.get(
                url,
                headers=self._auth_headers(),
                params={"fields": "id,display_phone_number,verified_name"},
                timeout=self.timeout,
            )
            if not resp.ok:
                return {"ok": False, "error": _safe_error_detail(resp)}
            data = resp.json()
            return {
                "ok": True,
                "display_phone_number": data.get("display_phone_number", ""),
                "verified_name": data.get("verified_name", ""),
            }
        except requests.RequestException as exc:
            return {"ok": False, "error": str(exc)}

    def _base_url(self) -> str:
        return f"https://graph.facebook.com/{self.api_version}/{self.phone_number_id}"

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token}"}

    def verify_webhook_token(self, token: str) -> bool:
        if not self.webhook_verify_token or not token:
            return False
        return hmac.compare_digest(self.webhook_verify_token, token)

    def verify_webhook_signature(self, raw_body: bytes, signature_header: str) -> bool:
        if not self.app_secret:
            return True
        if not signature_header or not signature_header.startswith("sha256="):
            return False
        expected = "sha256=" + hmac.new(
            self.app_secret.encode("utf-8"), raw_body, hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected, signature_header.strip())

    def upload_media(self, pdf_path: Path, filename: str) -> str:
        """Upload a PDF file to WhatsApp Cloud API media endpoint and return its media ID."""
        if not self.is_configured():
            raise RuntimeError("WhatsApp Business Cloud API is not configured.")
        if not pdf_path.is_file() or pdf_path.stat().st_size == 0:
            raise RuntimeError("Invoice PDF file is missing or empty and cannot be uploaded.")
        url = f"{self._base_url()}/media"
        with pdf_path.open("rb") as fh:
            resp = requests.post(
                url,
                headers=self._auth_headers(),
                data={"messaging_product": "whatsapp", "type": "application/pdf"},
                files={"file": (filename, fh, "application/pdf")},
                timeout=self.timeout,
            )
        if not resp.ok:
            raise RuntimeError(_safe_error_detail(resp))
        data = resp.json()
        media_id = str(data.get("id") or "").strip()
        if not media_id:
            raise RuntimeError("WhatsApp media upload did not return a media ID.")
        return media_id

    def send_document_message(
        self,
        to_digits: str,
        media_id: str,
        filename: str,
        caption: str,
    ) -> str:
        """Send a WhatsApp document message referencing an uploaded media ID."""
        url = f"{self._base_url()}/messages"
        safe_caption = sanitize_message_text(caption)[:1024]
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to_digits,
            "type": "document",
            "document": {
                "id": media_id,
                "filename": filename,
                "caption": safe_caption,
            },
        }
        resp = requests.post(
            url,
            headers={**self._auth_headers(), "Content-Type": "application/json"},
            json=payload,
            timeout=self.timeout,
        )
        if not resp.ok:
            raise RuntimeError(_safe_error_detail(resp))
        data = resp.json()
        messages = data.get("messages") or []
        msg_id = str(messages[0].get("id") or "").strip() if messages else ""
        if not msg_id:
            raise RuntimeError("WhatsApp message API did not return a message ID.")
        return msg_id

    def send_template_document_message(
        self,
        to_digits: str,
        media_id: str,
        filename: str,
        template_name: str,
        language_code: str = "en",
        body_params: list[str] | None = None,
    ) -> str:
        """Send an approved WhatsApp message template with a PDF document header."""
        url = f"{self._base_url()}/messages"
        components: list[dict[str, Any]] = [
            {
                "type": "header",
                "parameters": [
                    {
                        "type": "document",
                        "document": {"id": media_id, "filename": filename},
                    }
                ],
            }
        ]
        if body_params:
            components.append({
                "type": "body",
                "parameters": [{"type": "text", "text": str(p)} for p in body_params],
            })
        payload = {
            "messaging_product": "whatsapp",
            "to": to_digits,
            "type": "template",
            "template": {
                "name": template_name,
                "language": {"code": language_code or "en"},
                "components": components,
            },
        }
        resp = requests.post(
            url,
            headers={**self._auth_headers(), "Content-Type": "application/json"},
            json=payload,
            timeout=self.timeout,
        )
        if not resp.ok:
            raise RuntimeError(_safe_error_detail(resp))
        data = resp.json()
        messages = data.get("messages") or []
        msg_id = str(messages[0].get("id") or "").strip() if messages else ""
        if not msg_id:
            raise RuntimeError("WhatsApp template API did not return a message ID.")
        return msg_id

    def send_invoice_pdf(
        self,
        *,
        to_phone: str,
        pdf_path: Path,
        filename: str,
        caption: str,
        use_template: bool = False,
        template_name: str = "",
        language_code: str = "en",
        template_body_params: list[str] | None = None,
    ) -> dict[str, Any]:
        """Upload PDF and send via WhatsApp Cloud API. Never raises for API/network errors."""
        if not self.access_token:
            return {
                "ok": False,
                "status": "Not configured",
                "media_id": "",
                "wa_message_id": "",
                "error": "WhatsApp Access Token is missing. Configure it in Settings → WhatsApp Automation.",
            }
        if not self.phone_number_id:
            return {
                "ok": False,
                "status": "Not configured",
                "media_id": "",
                "wa_message_id": "",
                "error": "WhatsApp Phone Number ID is missing. Configure it in Settings → WhatsApp Automation.",
            }
        if use_template and not template_name.strip():
            return {
                "ok": False,
                "status": "Failed",
                "media_id": "",
                "wa_message_id": "",
                "error": "Approved WhatsApp template name is required when sending outside the 24-hour customer window.",
            }
        _, wa_digits = normalize_indian_mobile(to_phone)
        if not wa_digits:
            return {
                "ok": False,
                "status": "Failed",
                "media_id": "",
                "wa_message_id": "",
                "error": "Customer mobile number is missing or invalid.",
            }
        media_id = ""
        try:
            media_id = self.upload_media(pdf_path, filename)
            if use_template:
                msg_id = self.send_template_document_message(
                    to_digits=wa_digits,
                    media_id=media_id,
                    filename=filename,
                    template_name=template_name.strip(),
                    language_code=language_code or "en",
                    body_params=template_body_params,
                )
            else:
                msg_id = self.send_document_message(
                    to_digits=wa_digits,
                    media_id=media_id,
                    filename=filename,
                    caption=caption,
                )
            return {
                "ok": True,
                "status": "Accepted by WhatsApp",
                "media_id": media_id,
                "wa_message_id": msg_id,
                "error": "",
            }
        except (RuntimeError, requests.RequestException, OSError) as exc:
            return {
                "ok": False,
                "status": "Failed",
                "media_id": media_id,
                "wa_message_id": "",
                "error": str(exc),
            }

    def upload_image_media(self, image_path: Path, filename: str, mime_type: str = "image/png") -> str:
        """Upload a PNG/JPEG image to WhatsApp Cloud API media endpoint and return its media ID."""
        if not self.is_configured():
            raise RuntimeError("WhatsApp Business Cloud API is not configured.")
        if not image_path.is_file() or image_path.stat().st_size == 0:
            raise RuntimeError("UPI QR image file is missing or empty and cannot be uploaded.")
        url = f"{self._base_url()}/media"
        with image_path.open("rb") as fh:
            resp = requests.post(
                url,
                headers=self._auth_headers(),
                data={"messaging_product": "whatsapp", "type": mime_type},
                files={"file": (filename, fh, mime_type)},
                timeout=self.timeout,
            )
        if not resp.ok:
            raise RuntimeError(_safe_error_detail(resp))
        data = resp.json()
        media_id = str(data.get("id") or "").strip()
        if not media_id:
            raise RuntimeError("WhatsApp image upload did not return a media ID.")
        return media_id

    def send_image_message(self, to_digits: str, media_id: str, caption: str) -> str:
        """Send a WhatsApp image message referencing an uploaded media ID."""
        url = f"{self._base_url()}/messages"
        safe_caption = sanitize_message_text(caption)[:1024]
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to_digits,
            "type": "image",
            "image": {
                "id": media_id,
                "caption": safe_caption,
            },
        }
        resp = requests.post(
            url,
            headers={**self._auth_headers(), "Content-Type": "application/json"},
            json=payload,
            timeout=self.timeout,
        )
        if not resp.ok:
            raise RuntimeError(_safe_error_detail(resp))
        data = resp.json()
        messages = data.get("messages") or []
        msg_id = str(messages[0].get("id") or "").strip() if messages else ""
        if not msg_id:
            raise RuntimeError("WhatsApp image message API did not return a message ID.")
        return msg_id

    def send_template_image_message(
        self,
        to_digits: str,
        media_id: str,
        template_name: str,
        language_code: str = "en",
        body_params: list[str] | None = None,
    ) -> str:
        """Send an approved WhatsApp message template with an image header."""
        url = f"{self._base_url()}/messages"
        components: list[dict[str, Any]] = [
            {
                "type": "header",
                "parameters": [{"type": "image", "image": {"id": media_id}}],
            }
        ]
        if body_params:
            components.append({
                "type": "body",
                "parameters": [{"type": "text", "text": str(p)} for p in body_params],
            })
        payload = {
            "messaging_product": "whatsapp",
            "to": to_digits,
            "type": "template",
            "template": {
                "name": template_name,
                "language": {"code": language_code or "en"},
                "components": components,
            },
        }
        resp = requests.post(
            url,
            headers={**self._auth_headers(), "Content-Type": "application/json"},
            json=payload,
            timeout=self.timeout,
        )
        if not resp.ok:
            raise RuntimeError(_safe_error_detail(resp))
        data = resp.json()
        messages = data.get("messages") or []
        msg_id = str(messages[0].get("id") or "").strip() if messages else ""
        if not msg_id:
            raise RuntimeError("WhatsApp image template API did not return a message ID.")
        return msg_id

    def send_upi_qr_image(
        self,
        *,
        to_phone: str,
        image_path: Path,
        filename: str,
        mime_type: str,
        caption: str,
        use_template: bool = False,
        template_name: str = "",
        language_code: str = "en",
        template_body_params: list[str] | None = None,
    ) -> dict[str, Any]:
        """Upload UPI QR image and send via WhatsApp Cloud API. Never raises for API/network errors."""
        if not self.is_configured():
            return {
                "ok": False,
                "status": "Not configured",
                "media_id": "",
                "wa_message_id": "",
                "error": "WhatsApp Business Cloud API credentials are not configured.",
            }
        _, wa_digits = normalize_indian_mobile(to_phone)
        if not wa_digits:
            return {
                "ok": False,
                "status": "Failed",
                "media_id": "",
                "wa_message_id": "",
                "error": "Customer mobile number is missing or invalid.",
            }
        media_id = ""
        try:
            media_id = self.upload_image_media(image_path, filename, mime_type=mime_type)
            if use_template and template_name.strip():
                msg_id = self.send_template_image_message(
                    to_digits=wa_digits,
                    media_id=media_id,
                    template_name=template_name.strip(),
                    language_code=language_code or "en",
                    body_params=template_body_params,
                )
            else:
                msg_id = self.send_image_message(
                    to_digits=wa_digits,
                    media_id=media_id,
                    caption=caption,
                )
            return {
                "ok": True,
                "status": "Accepted by WhatsApp",
                "media_id": media_id,
                "wa_message_id": msg_id,
                "error": "",
            }
        except (RuntimeError, requests.RequestException, OSError) as exc:
            return {
                "ok": False,
                "status": "Failed",
                "media_id": media_id,
                "wa_message_id": "",
                "error": str(exc),
            }
