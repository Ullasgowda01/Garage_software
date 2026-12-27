"""Local UPI payment configuration, URI builder, and dynamic QR PNG generator."""
from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote

import segno

UPI_ID_RE = re.compile(r"^[A-Za-z0-9.\-_]{2,256}@[A-Za-z][A-Za-z0-9]{1,64}$")


def validate_upi_id(raw_vpa: str, required: bool = False) -> str:
    vpa = str(raw_vpa or "").strip()
    if not vpa:
        if required:
            raise ValueError("UPI ID / VPA is required when UPI QR is enabled.")
        return ""
    if not UPI_ID_RE.fullmatch(vpa):
        raise ValueError("Enter a valid UPI ID (e.g. swarnagowri@okaxis or 9876543210@ybl).")
    return vpa


def build_upi_payment_uri(
    *,
    upi_id: str,
    payee_name: str,
    amount: float,
    invoice_no: str,
    note: str = "",
) -> str:
    """Build a standard NPCI UPI payment URI for the outstanding invoice balance."""
    clean_vpa = validate_upi_id(upi_id, required=True)
    clean_amount = round(float(amount), 2)
    if clean_amount <= 0:
        raise ValueError("UPI QR amount must be greater than ₹0.00.")
    clean_pn = str(payee_name or "SWARNA GOWRI AUTO WORLD").strip()[:80]
    clean_tr = re.sub(r"[^A-Za-z0-9\-_]", "", str(invoice_no or "").strip())[:35] or "INVOICE"
    clean_tn = str(note or f"Invoice {invoice_no}").strip()[:80]
    return (
        f"upi://pay?pa={quote(clean_vpa)}"
        f"&pn={quote(clean_pn)}"
        f"&tr={quote(clean_tr)}"
        f"&tn={quote(clean_tn)}"
        f"&am={clean_amount:.2f}"
        f"&cu=INR"
    )


def compute_outstanding_amount(bill: Mapping[str, Any]) -> float:
    total = float(bill["total"] or 0)
    advance = float(bill["advance"] or 0)
    return round(max(total - advance, 0.0), 2)


def generate_upi_qr_for_invoice(
    *,
    kind: str,
    bill: Mapping[str, Any],
    upi_cfg: Mapping[str, Any],
    out_dir: Path,
    static_qr_path: Path | None = None,
    revision_count: int = 0,
) -> dict[str, Any]:
    """
    Generate a local PNG UPI QR for an invoice when payment_mode == 'UPI'.
    Never generates a payment QR when outstanding balance <= 0.
    """
    payment_mode = str(bill["payment_mode"] or "").strip().upper()
    if payment_mode != "UPI":
        return {"generated": False, "reason": "not_upi", "amount": 0.0, "path": None, "uri": "", "mode": ""}

    if not upi_cfg.get("enabled"):
        return {"generated": False, "reason": "disabled", "amount": 0.0, "path": None, "uri": "", "mode": ""}

    outstanding = compute_outstanding_amount(bill)
    if outstanding <= 0:
        return {
            "generated": False,
            "reason": "zero_balance",
            "amount": 0.0,
            "path": None,
            "uri": "",
            "mode": "",
            "note": "Balance due is ₹0.00. No UPI payment QR is needed.",
        }

    out_dir.mkdir(parents=True, exist_ok=True)
    safe_no = "".join(ch for ch in str(bill["invoice_no"]) if ch.isalnum() or ch in ("-", "_"))
    rev_suffix = f"_rev{revision_count}" if revision_count > 0 else ""

    upi_id = str(upi_cfg.get("upi_id") or "").strip()
    if upi_id:
        clean_vpa = validate_upi_id(upi_id, required=True)
        payee_name = str(upi_cfg.get("business_display_name") or upi_cfg.get("payee_name") or "SWARNA GOWRI AUTO WORLD").strip()
        uri = build_upi_payment_uri(
            upi_id=clean_vpa,
            payee_name=payee_name,
            amount=outstanding,
            invoice_no=str(bill["invoice_no"]),
            note=f"Payment for {bill['invoice_no']}",
        )
        out_path = out_dir / f"UPI_QR_{safe_no}{rev_suffix}.png"
        qr = segno.make(uri, error="m")
        qr.save(str(out_path), scale=8, border=3)
        if not out_path.is_file() or out_path.stat().st_size == 0:
            raise RuntimeError("Generated UPI QR image could not be verified on disk.")
        return {
            "generated": True,
            "reason": "ok",
            "mode": "dynamic",
            "amount": outstanding,
            "uri": uri,
            "path": out_path,
            "filename": out_path.name,
            "mime_type": "image/png",
            "note": f"Dynamic UPI QR generated for ₹{outstanding:,.2f}.",
        }

    if static_qr_path and static_qr_path.is_file() and static_qr_path.stat().st_size > 0:
        ext = static_qr_path.suffix.lower() or ".png"
        out_path = out_dir / f"UPI_QR_{safe_no}{rev_suffix}{ext}"
        shutil.copy2(static_qr_path, out_path)
        mime = "image/jpeg" if ext in (".jpg", ".jpeg") else ("image/webp" if ext == ".webp" else "image/png")
        return {
            "generated": True,
            "reason": "ok",
            "mode": "static",
            "amount": outstanding,
            "uri": "",
            "path": out_path,
            "filename": out_path.name,
            "mime_type": mime,
            "note": f"Static UPI QR attached. Customer must verify or enter the payment amount (₹{outstanding:,.2f}).",
        }

    return {
        "generated": False,
        "reason": "not_configured",
        "amount": outstanding,
        "path": None,
        "uri": "",
        "mode": "",
        "note": "Configure your UPI ID or upload a static QR in Settings → UPI Payment Settings.",
    }
