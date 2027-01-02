"""Shared server-side validation errors and form data preservation helpers."""
from __future__ import annotations

from typing import Any


class FormObj(dict):
    """Dict that also supports attribute access for seamless Jinja template rendering."""

    def __getattr__(self, key: str) -> Any:
        if key in self:
            return self[key]
        return None

    def __setattr__(self, key: str, value: Any) -> None:
        self[key] = value


class FormValidationError(ValueError):
    """Structured validation error carrying field-level and dynamic-row metadata."""

    def __init__(
        self,
        message: str,
        field: str = "",
        *,
        section: str = "",
        row_index: int | None = None,
        row_group: str = "",
        action_url: str = "",
        action_label: str = "",
        errors: list[dict[str, Any]] | None = None,
    ):
        if errors:
            self.errors = errors
            super().__init__(errors[0]["message"])
        else:
            self.errors = [{
                "field": field,
                "message": message,
                "section": section,
                "row_index": row_index,
                "row_group": row_group,
                "action_url": action_url,
                "action_label": action_label,
            }]
            super().__init__(message)


def coerce_validation_errors(exc: Exception, default_section: str = "") -> list[dict[str, Any]]:
    """Convert any FormValidationError or plain ValueError/IntegrityError into structured error list."""
    if isinstance(exc, FormValidationError):
        return exc.errors
    msg = str(exc) or "Please check the highlighted fields."
    low = msg.lower()
    field = ""
    section = default_section
    if "mobile" in low or "phone" in low:
        field = "customer_phone" if "customer" in low or "supplier" not in low else "supplier_phone"
    elif "part number" in low or "tyre product code" in low:
        field = "part_no"
    elif "part name" in low:
        field = "name"
    elif "supplier name" in low:
        field = "supplier_name"
    elif "customer name" in low:
        field = "customer_name"
    elif "vehicle" in low and "registration" in low:
        field = "vehicle_no"
    elif "vehicle model" in low:
        field = "vehicle_model"
    elif "kilometre" in low:
        field = "last_km"
    elif "gstin" in low:
        field = "gstin" if "shop" in low else ("supplier_gstin" if "supplier" in low else "customer_gstin")
    elif "document type" in low or "gst tax invoice" in low or "bill of supply" in low or "non-gst invoice" in low:
        field = "document_type"
    elif "discount" in low:
        field = "discount_value"
    elif "advance" in low:
        field = "advance"
    elif "gst" in low and "rate" in low:
        field = "gst_rate"
    elif "hsn" in low or "sac" in low:
        field = "hsn_code"
    return [{
        "field": field,
        "message": msg,
        "section": section,
        "row_index": None,
        "row_group": "",
        "action_url": "",
        "action_label": "",
    }]


def _fget(form: Any, key: str, default: str = "") -> str:
    val = form.get(key)
    return default if val is None else str(val)


def _to_float(val: Any, default: float = 0.0) -> float:
    try:
        s = str(val or "").strip()
        return float(s) if s != "" else default
    except (TypeError, ValueError):
        return default


def _to_qty(val: Any, default: int = 1) -> int | float:
    try:
        s = str(val or "").strip()
        if s == "":
            return default
        f = float(s)
        return int(f) if f.is_integer() else f
    except (TypeError, ValueError):
        return default


def restore_part_form(form: Any, existing: Any = None) -> FormObj:
    obj = FormObj(dict(existing) if existing else {})
    for k in (
        "part_no", "name", "brand", "category", "unit",
        "purchase_price", "sale_price", "tax_classification", "gst_rate",
        "hsn_code", "selling_price_basis", "tax_config_status", "qty", "min_qty",
        "storage_store", "storage_rack", "storage_shelf", "storage_row", "storage_col", "storage_bin",
    ):
        if k in form:
            obj[k] = _fget(form, k)
    return obj


def restore_tyre_form(form: Any, existing: Any = None) -> FormObj:
    obj = FormObj(dict(existing) if existing else {})
    for k in (
        "part_no", "brand", "manufacturer", "model", "name", "tyre_size",
        "vehicle_category", "width", "aspect_ratio", "rim_diameter",
        "tube_type", "position", "ply_rating", "load_index", "speed_rating",
        "batch_or_mfg_date", "serial_no", "unit", "purchase_price", "sale_price",
        "price_basis", "tax_classification", "gst_rate", "hsn_code", "tax_config_status",
        "qty", "min_qty", "supplier_name", "warranty_duration", "warranty_notes", "notes",
        "storage_store", "storage_rack", "storage_shelf", "storage_row", "storage_col", "storage_bin",
    ):
        if k in form:
            obj[k] = _fget(form, k)
    return obj


def restore_purchase_form(form: Any, existing: Any = None) -> tuple[FormObj, list[FormObj]]:
    pur = FormObj(dict(existing) if existing else {})
    for k in (
        "supplier_name", "supplier_phone", "supplier_invoice_no", "purchase_date",
        "supplier_gstin", "supplier_state", "notes",
        "storage_store", "storage_rack", "storage_shelf", "storage_row", "storage_col", "storage_bin",
    ):
        if k in form:
            pur[k] = _fget(form, k)

    part_ids = form.getlist("part_id")
    qtys = form.getlist("qty")
    rates = form.getlist("rate")
    pgsts = form.getlist("purchase_gst_rate")
    phsns = form.getlist("purchase_hsn")
    items: list[FormObj] = []
    n = max(len(part_ids), len(qtys), len(rates), 1)
    for i in range(n):
        raw_pid = part_ids[i] if i < len(part_ids) else ""
        pid = int(raw_pid) if str(raw_pid).isdigit() else 0
        q_raw = qtys[i] if i < len(qtys) else "1"
        r_raw = rates[i] if i < len(rates) else "0"
        g_raw = pgsts[i] if i < len(pgsts) else "0"
        h_raw = phsns[i] if i < len(phsns) else ""
        try:
            amt = round(float(q_raw or 0) * float(r_raw or 0), 2)
        except (TypeError, ValueError):
            amt = 0.0
        items.append(FormObj({
            "part_id": pid,
            "raw_part_id": raw_pid,
            "qty": _to_qty(q_raw, 1),
            "rate": _to_float(r_raw, 0.0),
            "purchase_gst_rate": _to_float(g_raw, 0.0),
            "purchase_hsn": h_raw,
            "amount": amt,
        }))
    return pur, items


def restore_sale_form(form: Any, existing: Any = None) -> tuple[FormObj, list[FormObj]]:
    bill = FormObj(dict(existing) if existing else {})
    for k in (
        "customer_name", "customer_phone", "customer_address", "sale_date",
        "payment_mode", "document_type", "customer_gstin", "customer_state",
        "place_of_supply", "gst_price_basis", "delivery_address",
        "discount_mode", "notes",
    ):
        if k in form:
            bill[k] = _fget(form, k)
    bill["discount_value"] = _to_float(form.get("discount_value"), float(bill.get("discount_value") or bill.get("discount") or 0.0))
    bill["discount"] = bill["discount_value"]
    bill["advance"] = _to_float(form.get("advance"), float(bill.get("advance") or 0.0))
    bill["reverse_charge"] = 1 if form.get("reverse_charge") == "1" else 0
    bill["is_gst_bill"] = 1 if bill.get("document_type") == "GST Tax Invoice" else 0
    qr_choice = _fget(form, "qr_profile_choice")
    if qr_choice.isdigit():
        bill["qr_profile_id"] = int(qr_choice)
    elif qr_choice == "none":
        bill["qr_profile_id"] = None

    part_ids = form.getlist("part_id")
    qtys = form.getlist("qty")
    rates = form.getlist("rate")
    treats = form.getlist("line_tax_treatment")
    reasons = form.getlist("line_tax_reason")
    items: list[FormObj] = []
    n = max(len(part_ids), len(qtys), len(rates), 1)
    for i in range(n):
        raw_pid = part_ids[i] if i < len(part_ids) else ""
        pid = int(raw_pid) if str(raw_pid).isdigit() else 0
        q_raw = qtys[i] if i < len(qtys) else "1"
        r_raw = rates[i] if i < len(rates) else "0"
        t_raw = treats[i] if i < len(treats) else ""
        rs_raw = reasons[i] if i < len(reasons) else ""
        try:
            amt = round(float(q_raw or 0) * float(r_raw or 0), 2)
        except (TypeError, ValueError):
            amt = 0.0
        items.append(FormObj({
            "part_id": pid,
            "raw_part_id": raw_pid,
            "qty": _to_qty(q_raw, 1),
            "rate": _to_float(r_raw, 0.0),
            "line_tax_treatment": t_raw,
            "line_tax_reason": rs_raw,
            "amount": amt,
        }))
    return bill, items


def restore_service_form(form: Any, existing: Any = None) -> tuple[FormObj, list[FormObj], list[FormObj], str]:
    bill = FormObj(dict(existing) if existing else {})
    for k in (
        "customer_name", "customer_phone", "vehicle_no", "vehicle_model",
        "last_km", "service_date", "payment_mode", "document_type",
        "customer_gstin", "customer_state", "place_of_supply",
        "gst_price_basis", "delivery_address", "discount_mode",
        "notes",
    ):
        if k in form:
            bill[k] = _fget(form, k)
    bill["discount_value"] = _to_float(form.get("discount_value"), float(bill.get("discount_value") or bill.get("discount") or 0.0))
    bill["discount"] = bill["discount_value"]
    bill["advance"] = _to_float(form.get("advance"), float(bill.get("advance") or 0.0))
    bill["reverse_charge"] = 1 if form.get("reverse_charge") == "1" else 0
    bill["is_gst_bill"] = 1 if bill.get("document_type") == "GST Tax Invoice" else 0
    qr_choice = _fget(form, "qr_profile_choice")
    if qr_choice.isdigit():
        bill["qr_profile_id"] = int(qr_choice)
    elif qr_choice == "none":
        bill["qr_profile_id"] = None

    p_ids = form.getlist("part_part_id")
    p_qtys = form.getlist("part_qty")
    p_rates = form.getlist("part_rate")
    p_treats = form.getlist("line_tax_treatment")
    p_reasons = form.getlist("line_tax_reason")
    part_items: list[FormObj] = []
    pn = max(len(p_ids), len(p_qtys), len(p_rates), 0)
    for i in range(pn):
        raw_pid = p_ids[i] if i < len(p_ids) else ""
        pid = int(raw_pid) if str(raw_pid).isdigit() else 0
        q_raw = p_qtys[i] if i < len(p_qtys) else "1"
        r_raw = p_rates[i] if i < len(p_rates) else "0"
        t_raw = p_treats[i] if i < len(p_treats) else ""
        rs_raw = p_reasons[i] if i < len(p_reasons) else ""
        if not raw_pid and (not q_raw or q_raw == "1") and (not r_raw or r_raw == "0"):
            continue
        try:
            amt = round(float(q_raw or 0) * float(r_raw or 0), 2)
        except (TypeError, ValueError):
            amt = 0.0
        part_items.append(FormObj({
            "part_id": pid,
            "qty": _to_qty(q_raw, 1),
            "rate": _to_float(r_raw, 0.0),
            "line_tax_treatment": t_raw,
            "line_tax_reason": rs_raw,
            "amount": amt,
        }))

    l_names = form.getlist("labour_name")
    l_amts = form.getlist("labour_amount")
    l_gsts = form.getlist("labour_gst_rate")
    labour_items: list[FormObj] = []
    ln = max(len(l_names), len(l_amts), len(l_gsts), 0)
    for i in range(ln):
        nm = l_names[i] if i < len(l_names) else ""
        am = l_amts[i] if i < len(l_amts) else "0"
        gs = l_gsts[i] if i < len(l_gsts) else "0"
        if not nm.strip() and (not am or am == "0"):
            continue
        labour_items.append(FormObj({"item_name": nm, "amount": _to_float(am, 0.0), "gst_rate": _to_float(gs, 0.0)}))

    cust_addr = _fget(form, "customer_address")
    return bill, part_items, labour_items, cust_addr


def restore_job_card_bundle(
    form: Any,
    standard_jobs_list: list[str],
    receipt_items: list[tuple[str, str]],
    damage_areas: list[str],
    existing_bundle: dict[str, Any] | None = None,
) -> FormObj:
    """Build a template-compatible Job Card bundle preserving all submitted fields and dynamic rows."""
    import re as _re

    jc = FormObj({k: _fget(form, k) for k in form})
    if existing_bundle and existing_bundle.get("jc"):
        orig_jc = existing_bundle["jc"]
        jc["id"] = orig_jc["id"]
        jc["job_card_number"] = orig_jc["job_card_number"]
    jc["good_life_holder"] = 1 if _fget(form, "good_life_holder") in {"1", "true", "on"} else 0
    jc["oil_change_required"] = 1 if _fget(form, "oil_change_required") in {"1", "true", "on"} else 0
    opid = _fget(form, "oil_part_id")
    jc["oil_part_id"] = int(opid) if opid.isdigit() else None

    std_jobs: list[FormObj] = []
    for idx, jname in enumerate(standard_jobs_list, start=1):
        req = 1 if _fget(form, f"std_req_{idx}") == "1" else 0
        comp = 1 if _fget(form, f"std_comp_{idx}") == "1" else 0
        na = 1 if _fget(form, f"std_na_{idx}") == "1" else 0
        std_jobs.append(FormObj({
            "job_order": idx,
            "job_name": jname,
            "requested": req,
            "completed": comp,
            "not_applicable": na,
        }))

    add_jobs: list[FormObj] = []
    for idx, desc in enumerate(form.getlist("additional_job_desc")):
        clean_desc = str(desc or "").strip()
        if clean_desc:
            add_jobs.append(FormObj({
                "description": clean_desc,
                "completed": 1 if _fget(form, f"additional_job_comp_{idx}") == "1" else 0,
            }))

    inspections: list[FormObj] = []
    for item_name, kind_type in receipt_items:
        key = _re.sub(r"[^a-z0-9]+", "_", item_name.lower()).strip("_")
        default_val = "Yes" if kind_type == "yesno" else "Good"
        val = _fget(form, f"insp_{key}", default_val) or default_val
        inspections.append(FormObj({"item_name": item_name, "item_value": val, "notes": ""}))

    damages: list[FormObj] = []
    for area in damage_areas:
        key = _re.sub(r"[^a-z0-9]+", "_", area.lower()).strip("_")
        if _fget(form, f"dmg_{key}") == "1" or _fget(form, f"dmg_notes_{key}"):
            damages.append(FormObj({
                "area_name": area,
                "has_dent": 1 if _fget(form, f"dmg_{key}") == "1" else 0,
                "notes": _fget(form, f"dmg_notes_{key}"),
            }))

    return FormObj({
        "jc": jc,
        "std_jobs": std_jobs,
        "add_jobs": add_jobs,
        "inspections": inspections,
        "damages": damages,
    })
