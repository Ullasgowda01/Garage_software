"""Human-readable invoice revision formatting for SWARNA GOWRI AUTO WORLD."""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Mapping

from whatsapp_service import format_customer_name, format_display_date, format_rupees

FIELD_LABELS: dict[str, str] = {
    "customer_name": "Customer Name",
    "customer_phone": "Mobile Number",
    "customer_address": "Customer Address",
    "supplier_name": "Supplier Name",
    "supplier_phone": "Supplier Mobile",
    "supplier_invoice_no": "Supplier Invoice No.",
    "sale_date": "Invoice Date",
    "service_date": "Service Date",
    "purchase_date": "Purchase Date",
    "vehicle_no": "Vehicle Number",
    "vehicle_model": "Vehicle Model",
    "last_km": "Last KM Reading",
    "payment_mode": "Payment Mode",
    "discount": "Discount",
    "advance": "Advance Received",
    "notes": "Notes",
    "parts": "Spare Parts",
    "items": "Spare Parts",
    "services": "Service Charges",
    "total": "Invoice Total",
    "subtotal": "Purchase Total",
}

MONEY_FIELDS = {"discount", "advance", "total", "subtotal"}
DATE_FIELDS = {"sale_date", "service_date", "purchase_date"}
LIST_FIELDS = {"parts", "items", "services"}


def _format_qty(val: Any) -> str:
    try:
        num = float(val or 0)
        return str(int(num)) if num.is_integer() else f"{num:g}"
    except (TypeError, ValueError):
        return "0"


def _parse_legacy_items(raw: Any, is_service: bool = False) -> list[dict[str, Any]] | None:
    """
    Parse either structured list dicts or legacy strings like:
    'engine x1@1000.0, engine x1@1000.0' or 'oil change@500.0'
    without inventing missing historical data.
    """
    if raw is None:
        return None
    if isinstance(raw, list):
        items = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            name = format_customer_name(entry.get("name") or "")
            if is_service:
                items.append({
                    "name": name or "Service",
                    "amount": float(entry.get("amount") or entry.get("rate") or 0),
                })
            else:
                qty = float(entry.get("qty") or 0)
                rate = float(entry.get("rate") or 0)
                items.append({
                    "name": name or "Part",
                    "qty": qty,
                    "rate": rate,
                    "amount": float(entry.get("amount") if entry.get("amount") is not None else qty * rate),
                })
        return items

    text = str(raw).strip()
    if not text:
        return []

    parsed: list[dict[str, Any]] = []
    # Split on comma-space; handle legacy tokens
    for token in [t.strip() for t in text.split(",") if t.strip()]:
        if is_service:
            m = re.match(r"^(.*)@([0-9]+(?:\.[0-9]+)?)$", token)
            if not m:
                return None
            parsed.append({
                "name": format_customer_name(m.group(1).strip()),
                "amount": float(m.group(2)),
            })
        else:
            m = re.match(r"^(.*)\s+x([0-9]+(?:\.[0-9]+)?)@([0-9]+(?:\.[0-9]+)?)$", token)
            if not m:
                return None
            qty = float(m.group(2))
            rate = float(m.group(3))
            parsed.append({
                "name": format_customer_name(m.group(1).strip()),
                "qty": qty,
                "rate": rate,
                "amount": round(qty * rate, 2),
            })

    # Combine identical (name, rate) lines in legacy part strings so display reads cleanly
    if not is_service and parsed:
        merged: dict[tuple[str, float], dict[str, Any]] = {}
        for item in parsed:
            key = (item["name"].lower(), round(item["rate"], 2))
            if key in merged:
                merged[key]["qty"] += item["qty"]
                merged[key]["amount"] = round(merged[key]["qty"] * merged[key]["rate"], 2)
            else:
                merged[key] = dict(item)
        return list(merged.values())
    return parsed


def _canonical_parts(items: list[dict[str, Any]]) -> list[tuple[str, float, float]]:
    merged: dict[tuple[str, float], float] = {}
    for item in items:
        key = (str(item.get("name") or "").strip().lower(), round(float(item.get("rate") or 0), 2))
        merged[key] = merged.get(key, 0.0) + float(item.get("qty") or 0)
    return sorted((k[0], round(v, 3), k[1]) for k, v in merged.items())


def _canonical_services(items: list[dict[str, Any]]) -> list[tuple[str, float]]:
    return sorted(
        (str(item.get("name") or "").strip().lower(), round(float(item.get("amount") or 0), 2))
        for item in items
    )


def _format_datetime_parts(raw_ts: str) -> tuple[str, str]:
    text = str(raw_ts or "").strip()
    try:
        dt = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        return f"{dt.day} {dt.strftime('%B %Y')}", dt.strftime("%I:%M %p")
    except ValueError:
        return text, ""


def _format_scalar(field: str, value: Any) -> str:
    if value is None or str(value).strip() == "":
        return "None"
    if field in MONEY_FIELDS:
        return format_rupees(value)
    if field in DATE_FIELDS:
        return format_display_date(value)
    if field == "last_km":
        return f"{value} km"
    return str(value)


def values_equal(field: str, old_val: Any, new_val: Any) -> bool:
    """Compare two invoice field snapshots logically (ignoring cosmetic representation differences)."""
    if field in ("parts", "items"):
        old_items = _parse_legacy_items(old_val, is_service=False) or []
        new_items = _parse_legacy_items(new_val, is_service=False) or []
        return _canonical_parts(old_items) == _canonical_parts(new_items)
    if field == "services":
        old_items = _parse_legacy_items(old_val, is_service=True) or []
        new_items = _parse_legacy_items(new_val, is_service=True) or []
        return _canonical_services(old_items) == _canonical_services(new_items)
    if field in MONEY_FIELDS:
        try:
            return round(float(old_val or 0), 2) == round(float(new_val or 0), 2)
        except (TypeError, ValueError):
            return str(old_val or "") == str(new_val or "")
    return str(old_val or "").strip() == str(new_val or "").strip()


def format_revision_for_display(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """
    Convert a database invoice_revisions row into a clean, readable dict.
    Returns None for meaningless empty legacy revisions (e.g. 'items_or_amounts' with no real change)
    so they are hidden in the UI without deleting historical DB rows.
    """
    try:
        changed_fields = json.loads(row["changed_fields"] or "[]")
        prev_values = json.loads(row["previous_values"] or "{}")
        new_values = json.loads(row["new_values"] or "{}")
    except (TypeError, ValueError):
        changed_fields = []
        prev_values = {}
        new_values = {}

    if not isinstance(changed_fields, list):
        changed_fields = []

    prev_total = float(row["previous_total"] or 0)
    updated_total = float(row["updated_total"] or 0)

    # Skip empty/meaningless legacy records without modifying the database
    if changed_fields == ["items_or_amounts"] and round(prev_total, 2) == round(updated_total, 2):
        return None
    if not changed_fields and round(prev_total, 2) == round(updated_total, 2):
        return None

    changes: list[dict[str, Any]] = []
    seen_fields: set[str] = set()
    # Keep total last for natural reading flow
    ordered_fields = [f for f in changed_fields if f not in ("total", "subtotal")] + [
        f for f in changed_fields if f in ("total", "subtotal")
    ]

    for field in ordered_fields:
        if field in seen_fields:
            continue
        seen_fields.add(field)
        if field == "items_or_amounts":
            if round(prev_total, 2) == round(updated_total, 2):
                continue
            changes.append({
                "field": "total",
                "label": "Invoice Total",
                "kind": "scalar",
                "previous": format_rupees(prev_total),
                "updated": format_rupees(updated_total),
            })
            continue

        old_raw = prev_values.get(field)
        new_raw = new_values.get(field)
        label = FIELD_LABELS.get(field, field.replace("_", " ").title())

        if field in LIST_FIELDS:
            is_service = field == "services"
            old_items = _parse_legacy_items(old_raw, is_service=is_service)
            new_items = _parse_legacy_items(new_raw, is_service=is_service)
            if old_items is not None and new_items is not None:
                if is_service and _canonical_services(old_items) == _canonical_services(new_items):
                    continue
                if not is_service and _canonical_parts(old_items) == _canonical_parts(new_items):
                    continue
            changes.append({
                "field": field,
                "label": label,
                "kind": "services" if is_service else "parts",
                "previous_items": old_items,
                "updated_items": new_items,
                "unavailable_message": "Previous item details unavailable" if old_items is None else "",
                "updated_unavailable_message": "Updated item details unavailable" if new_items is None else "",
            })
        else:
            if values_equal(field, old_raw, new_raw):
                continue
            changes.append({
                "field": field,
                "label": label,
                "kind": "scalar",
                "previous": _format_scalar(field, old_raw),
                "updated": _format_scalar(field, new_raw),
            })

    if not changes:
        return None

    date_str, time_str = _format_datetime_parts(str(row["edited_at"] or ""))
    return {
        "revision_no": int(row["revision_no"]),
        "invoice_no": str(row["invoice_no"]),
        "date_label": date_str,
        "time_label": time_str,
        "edited_at": str(row["edited_at"]),
        "previous_total": format_rupees(prev_total),
        "updated_total": format_rupees(updated_total),
        "changes": changes,
    }
