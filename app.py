from __future__ import annotations

import csv
from contextlib import contextmanager
import io
import json
import math
import os
import re
import shutil
import sqlite3
import unicodedata
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any

from flask import (
    Flask, Response, abort, flash, redirect, render_template, request,
    jsonify, send_file, session, url_for,
)

from desktop.paths import ensure_data_layout, get_resource_root
from form_validation import (
    FormObj,
    FormValidationError,
    coerce_validation_errors,
    restore_job_card_bundle,
    restore_part_form,
    restore_purchase_form,
    restore_sale_form,
    restore_service_form,
    restore_tyre_form,
)
from invoice_pdf import generate_invoice_pdf, invoice_pdf_filename
from job_card_pdf import generate_job_card_pdf
from owner_auth import generate_recovery_code, hash_pin, verify_pin, verify_recovery_code
from revision_formatter import format_revision_for_display, values_equal
from secrets_store import clear_all_whatsapp_secrets, get_keyring_status, get_secret, set_secret
from tax_engine import INDIAN_STATES_AND_UTS, INDIAN_STATE_CODES, UNION_TERRITORIES_UTGST, calculate_invoice_taxes
from upi_service import (
    UPI_QR_CATEGORIES,
    compute_outstanding_amount,
    generate_upi_qr_for_invoice,
    validate_and_save_qr_image,
    validate_upi_id,
)
from version import APP_VERSION, SCHEMA_VERSION
from whatsapp_service import (
    WhatsAppCloudClient,
    build_wa_me_url,
    build_whatsapp_share_payload,
    format_customer_name,
    format_display_date,
    format_rupees,
    normalize_indian_mobile,
    sanitize_message_text,
)

RESOURCE_DIR = get_resource_root()
DATA_LAYOUT = ensure_data_layout()
APP_DIR = RESOURCE_DIR
INSTANCE_DIR = DATA_LAYOUT["data_root"]
BACKUP_DIR = DATA_LAYOUT["backups_dir"]
PDF_DIR = DATA_LAYOUT["invoices_dir"]
EXPORTS_DIR = DATA_LAYOUT["exports_dir"]
LOGS_DIR = DATA_LAYOUT["logs_dir"]
UPI_QR_DIR = DATA_LAYOUT["upi_qr_dir"]
JOB_CARDS_DIR = DATA_LAYOUT["job_cards_dir"]
TYRE_IMAGES_DIR = DATA_LAYOUT["tyre_images_dir"]
DB_PATH = DATA_LAYOUT["db_path"]

app = Flask(
    __name__,
    template_folder=str(RESOURCE_DIR / "templates"),
    static_folder=str(RESOURCE_DIR / "static"),
)
app.secret_key = os.environ.get("GARAGE_SECRET_KEY") or os.urandom(24).hex()
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS parts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    part_no TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    brand TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    unit TEXT NOT NULL DEFAULT 'pcs',
    purchase_price REAL NOT NULL DEFAULT 0,
    sale_price REAL NOT NULL DEFAULT 0,
    qty REAL NOT NULL DEFAULT 0,
    min_qty REAL NOT NULL DEFAULT 0,
    item_kind TEXT NOT NULL DEFAULT 'spare_part',
    gst_rate REAL NOT NULL DEFAULT 0,
    hsn_code TEXT NOT NULL DEFAULT '',
    tax_classification TEXT NOT NULL DEFAULT 'Taxable',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_parts_name ON parts(name);
CREATE INDEX IF NOT EXISTS idx_parts_part_no ON parts(part_no);
CREATE TABLE IF NOT EXISTS tyre_profiles (
    part_id INTEGER PRIMARY KEY REFERENCES parts(id) ON DELETE CASCADE,
    manufacturer TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    tyre_size TEXT NOT NULL DEFAULT '',
    width TEXT NOT NULL DEFAULT '',
    aspect_ratio TEXT NOT NULL DEFAULT '',
    rim_diameter TEXT NOT NULL DEFAULT '',
    vehicle_category TEXT NOT NULL DEFAULT '',
    tube_type TEXT NOT NULL DEFAULT 'Tubeless',
    position TEXT NOT NULL DEFAULT 'Both',
    ply_rating TEXT NOT NULL DEFAULT '',
    load_index TEXT NOT NULL DEFAULT '',
    speed_rating TEXT NOT NULL DEFAULT '',
    batch_or_mfg_date TEXT NOT NULL DEFAULT '',
    serial_no TEXT NOT NULL DEFAULT '',
    price_basis TEXT NOT NULL DEFAULT 'inherit',
    warranty_duration TEXT NOT NULL DEFAULT '',
    warranty_notes TEXT NOT NULL DEFAULT '',
    image_path TEXT NOT NULL DEFAULT '',
    supplier_name TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_tyre_size ON tyre_profiles(tyre_size);
CREATE INDEX IF NOT EXISTS idx_tyre_model ON tyre_profiles(model);
CREATE TABLE IF NOT EXISTS tyre_fitments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER REFERENCES vehicles(id) ON DELETE SET NULL,
    vehicle_reg TEXT NOT NULL DEFAULT '',
    customer_id INTEGER REFERENCES customers(id) ON DELETE SET NULL,
    customer_name TEXT NOT NULL DEFAULT '',
    part_id INTEGER REFERENCES parts(id) ON DELETE SET NULL,
    tyre_brand TEXT NOT NULL DEFAULT '',
    tyre_model TEXT NOT NULL DEFAULT '',
    tyre_size TEXT NOT NULL DEFAULT '',
    position TEXT NOT NULL DEFAULT 'Rear',
    fitting_date TEXT NOT NULL DEFAULT '',
    serial_no TEXT NOT NULL DEFAULT '',
    warranty_duration TEXT NOT NULL DEFAULT '',
    warranty_notes TEXT NOT NULL DEFAULT '',
    service_id INTEGER REFERENCES services(id) ON DELETE SET NULL,
    sale_id INTEGER REFERENCES sales(id) ON DELETE SET NULL,
    job_card_id INTEGER REFERENCES job_cards(id) ON DELETE SET NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tyre_fitments_reg ON tyre_fitments(vehicle_reg);
CREATE INDEX IF NOT EXISTS idx_tyre_fitments_part ON tyre_fitments(part_id);
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_customers_phone ON customers(phone);
CREATE INDEX IF NOT EXISTS idx_customers_name ON customers(name);
CREATE TABLE IF NOT EXISTS purchases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    purchase_no TEXT NOT NULL UNIQUE,
    purchase_date TEXT NOT NULL,
    supplier_name TEXT NOT NULL DEFAULT '',
    supplier_phone TEXT NOT NULL DEFAULT '',
    supplier_invoice_no TEXT NOT NULL DEFAULT '',
    subtotal REAL NOT NULL DEFAULT 0,
    purchase_channel TEXT NOT NULL DEFAULT 'general',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS purchase_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    purchase_id INTEGER NOT NULL REFERENCES purchases(id),
    part_id INTEGER NOT NULL REFERENCES parts(id),
    part_no_snapshot TEXT NOT NULL,
    part_name_snapshot TEXT NOT NULL,
    qty REAL NOT NULL,
    rate REAL NOT NULL,
    amount REAL NOT NULL,
    gst_rate REAL NOT NULL DEFAULT 0,
    hsn_code TEXT NOT NULL DEFAULT '',
    tax_classification TEXT NOT NULL DEFAULT 'Taxable'
);
CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_no TEXT NOT NULL UNIQUE,
    sale_date TEXT NOT NULL,
    customer_id INTEGER REFERENCES customers(id),
    customer_name TEXT NOT NULL DEFAULT '',
    customer_phone TEXT NOT NULL DEFAULT '',
    customer_address TEXT NOT NULL DEFAULT '',
    subtotal REAL NOT NULL DEFAULT 0,
    discount REAL NOT NULL DEFAULT 0,
    advance REAL NOT NULL DEFAULT 0,
    total REAL NOT NULL DEFAULT 0,
    payment_mode TEXT NOT NULL DEFAULT 'Cash',
    sale_channel TEXT NOT NULL DEFAULT 'general',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sale_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sale_id INTEGER NOT NULL REFERENCES sales(id),
    part_id INTEGER NOT NULL REFERENCES parts(id),
    part_no_snapshot TEXT NOT NULL,
    part_name_snapshot TEXT NOT NULL,
    qty REAL NOT NULL,
    rate REAL NOT NULL,
    amount REAL NOT NULL,
    gst_rate REAL NOT NULL DEFAULT 0,
    hsn_code TEXT NOT NULL DEFAULT '',
    tax_classification TEXT NOT NULL DEFAULT 'Taxable'
);
CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_no TEXT NOT NULL UNIQUE,
    job_card_no TEXT NOT NULL UNIQUE,
    service_date TEXT NOT NULL,
    customer_id INTEGER REFERENCES customers(id),
    customer_name TEXT NOT NULL,
    customer_phone TEXT NOT NULL DEFAULT '',
    vehicle_no TEXT NOT NULL DEFAULT '',
    vehicle_model TEXT NOT NULL DEFAULT '',
    last_km TEXT NOT NULL DEFAULT '',
    parts_cost REAL NOT NULL DEFAULT 0,
    service_cost REAL NOT NULL DEFAULT 0,
    discount REAL NOT NULL DEFAULT 0,
    advance REAL NOT NULL DEFAULT 0,
    total REAL NOT NULL DEFAULT 0,
    payment_mode TEXT NOT NULL DEFAULT 'Cash',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS service_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    service_id INTEGER NOT NULL REFERENCES services(id),
    item_type TEXT NOT NULL CHECK(item_type IN ('part','labour')),
    part_id INTEGER REFERENCES parts(id),
    item_name TEXT NOT NULL,
    qty REAL NOT NULL DEFAULT 1,
    rate REAL NOT NULL DEFAULT 0,
    amount REAL NOT NULL DEFAULT 0,
    gst_rate REAL NOT NULL DEFAULT 0,
    hsn_code TEXT NOT NULL DEFAULT '',
    tax_classification TEXT NOT NULL DEFAULT 'Taxable'
);
CREATE TABLE IF NOT EXISTS stock_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    movement_date TEXT NOT NULL,
    part_id INTEGER NOT NULL REFERENCES parts(id),
    movement_type TEXT NOT NULL,
    reference_no TEXT NOT NULL DEFAULT '',
    qty_change REAL NOT NULL,
    qty_before REAL NOT NULL,
    qty_after REAL NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_movements_date ON stock_movements(movement_date);
CREATE TABLE IF NOT EXISTS invoice_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL CHECK(entity_type IN ('sales', 'service', 'purchase')),
    entity_id INTEGER NOT NULL,
    invoice_no TEXT NOT NULL,
    revision_no INTEGER NOT NULL DEFAULT 1,
    edited_at TEXT NOT NULL,
    changed_fields TEXT NOT NULL DEFAULT '[]',
    previous_values TEXT NOT NULL DEFAULT '{}',
    new_values TEXT NOT NULL DEFAULT '{}',
    previous_total REAL NOT NULL DEFAULT 0,
    updated_total REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_revisions_entity ON invoice_revisions(entity_type, entity_id);
CREATE TABLE IF NOT EXISTS whatsapp_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL CHECK(entity_type IN ('sales', 'service')),
    entity_id INTEGER NOT NULL,
    invoice_no TEXT NOT NULL,
    recipient_phone TEXT NOT NULL DEFAULT '',
    message_text TEXT NOT NULL DEFAULT '',
    include_balance_due INTEGER NOT NULL DEFAULT 0,
    use_template INTEGER NOT NULL DEFAULT 0,
    template_name TEXT NOT NULL DEFAULT '',
    media_id TEXT NOT NULL DEFAULT '',
    wa_message_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Ready to send',
    error_message TEXT NOT NULL DEFAULT '',
    pdf_revision_no INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wa_deliveries_entity ON whatsapp_deliveries(entity_type, entity_id);
CREATE INDEX IF NOT EXISTS idx_wa_deliveries_msg_id ON whatsapp_deliveries(wa_message_id);
CREATE TABLE IF NOT EXISTS upi_qr_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_code TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    account_holder_name TEXT NOT NULL,
    upi_id TEXT NOT NULL DEFAULT '',
    decoded_uri TEXT NOT NULL DEFAULT '',
    qr_image_filename TEXT NOT NULL,
    responsible_person TEXT NOT NULL DEFAULT '',
    categories TEXT NOT NULL DEFAULT '[]',
    is_active INTEGER NOT NULL DEFAULT 1,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_upi_qr_active ON upi_qr_profiles(is_active);
CREATE TABLE IF NOT EXISTS upi_qr_category_defaults (
    category TEXT PRIMARY KEY,
    qr_profile_id INTEGER NOT NULL REFERENCES upi_qr_profiles(id)
);
CREATE TABLE IF NOT EXISTS vehicles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER REFERENCES customers(id),
    registration_no TEXT NOT NULL UNIQUE,
    model TEXT NOT NULL DEFAULT '',
    colour TEXT NOT NULL DEFAULT '',
    key_no TEXT NOT NULL DEFAULT '',
    engine_no TEXT NOT NULL DEFAULT '',
    frame_no TEXT NOT NULL DEFAULT '',
    date_of_sale TEXT NOT NULL DEFAULT '',
    history_card_no TEXT NOT NULL DEFAULT '',
    last_km TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_vehicles_reg ON vehicles(registration_no);
CREATE TABLE IF NOT EXISTS job_card_sequence (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    last_number INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS job_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_card_number INTEGER NOT NULL UNIQUE,
    job_card_date TEXT NOT NULL,
    time_in TEXT NOT NULL DEFAULT '',
    warranty_type TEXT NOT NULL DEFAULT 'Post Warranty' CHECK(warranty_type IN ('Warranty','Post Warranty')),
    customer_id INTEGER REFERENCES customers(id),
    vehicle_id INTEGER REFERENCES vehicles(id),
    customer_name TEXT NOT NULL,
    good_life_holder INTEGER NOT NULL DEFAULT 0,
    customer_address TEXT NOT NULL DEFAULT '',
    office_phone TEXT NOT NULL DEFAULT '',
    residential_phone TEXT NOT NULL DEFAULT '',
    mobile_number TEXT NOT NULL DEFAULT '',
    email_address TEXT NOT NULL DEFAULT '',
    vehicle_model TEXT NOT NULL DEFAULT '',
    vehicle_colour TEXT NOT NULL DEFAULT '',
    key_number TEXT NOT NULL DEFAULT '',
    registration_no TEXT NOT NULL DEFAULT '',
    km_reading TEXT NOT NULL DEFAULT '',
    engine_no TEXT NOT NULL DEFAULT '',
    frame_no TEXT NOT NULL DEFAULT '',
    date_of_sale TEXT NOT NULL DEFAULT '',
    history_card_no TEXT NOT NULL DEFAULT '',
    oil_change_required INTEGER NOT NULL DEFAULT 0,
    oil_type TEXT NOT NULL DEFAULT '',
    oil_brand TEXT NOT NULL DEFAULT 'Hero Genuine Oil 4T Plus',
    oil_grade TEXT NOT NULL DEFAULT '',
    oil_qty TEXT NOT NULL DEFAULT '',
    oil_part_id INTEGER REFERENCES parts(id),
    oil_notes TEXT NOT NULL DEFAULT '',
    supervisor_comments TEXT NOT NULL DEFAULT '',
    fuel_level TEXT NOT NULL DEFAULT '1/2',
    dents_notes TEXT NOT NULL DEFAULT '',
    scratches_notes TEXT NOT NULL DEFAULT '',
    other_observations TEXT NOT NULL DEFAULT '',
    accessories_json TEXT NOT NULL DEFAULT '[]',
    expected_delivery_date TEXT NOT NULL DEFAULT '',
    expected_delivery_time TEXT NOT NULL DEFAULT '',
    mechanic_name TEXT NOT NULL DEFAULT '',
    supervisor_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Received',
    linked_service_id INTEGER REFERENCES services(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_job_cards_num ON job_cards(job_card_number);
CREATE INDEX IF NOT EXISTS idx_job_cards_status ON job_cards(status);
CREATE INDEX IF NOT EXISTS idx_job_cards_reg ON job_cards(registration_no);
CREATE INDEX IF NOT EXISTS idx_job_cards_date ON job_cards(job_card_date);
CREATE TABLE IF NOT EXISTS job_card_standard_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_card_id INTEGER NOT NULL REFERENCES job_cards(id) ON DELETE CASCADE,
    job_order INTEGER NOT NULL,
    job_name TEXT NOT NULL,
    requested INTEGER NOT NULL DEFAULT 0,
    completed INTEGER NOT NULL DEFAULT 0,
    not_applicable INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_jc_std_jc ON job_card_standard_jobs(job_card_id);
CREATE TABLE IF NOT EXISTS job_card_additional_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_card_id INTEGER NOT NULL REFERENCES job_cards(id) ON DELETE CASCADE,
    description TEXT NOT NULL,
    completed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_jc_add_jc ON job_card_additional_jobs(job_card_id);
CREATE TABLE IF NOT EXISTS job_card_vehicle_inspections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_card_id INTEGER NOT NULL REFERENCES job_cards(id) ON DELETE CASCADE,
    item_name TEXT NOT NULL,
    item_value TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_jc_insp_jc ON job_card_vehicle_inspections(job_card_id);
CREATE TABLE IF NOT EXISTS job_card_damages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_card_id INTEGER NOT NULL REFERENCES job_cards(id) ON DELETE CASCADE,
    area_name TEXT NOT NULL,
    has_dent INTEGER NOT NULL DEFAULT 0,
    has_scratch INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_jc_dmg_jc ON job_card_damages(job_card_id);
CREATE TABLE IF NOT EXISTS job_card_delivery (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_card_id INTEGER NOT NULL UNIQUE REFERENCES job_cards(id) ON DELETE CASCADE,
    actual_delivery_date TEXT NOT NULL DEFAULT '',
    actual_delivery_time TEXT NOT NULL DEFAULT '',
    delivery_feedback TEXT NOT NULL DEFAULT '',
    supervisor_name TEXT NOT NULL DEFAULT '',
    customer_acknowledged INTEGER NOT NULL DEFAULT 0,
    recorded_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS job_card_activity_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_card_id INTEGER NOT NULL REFERENCES job_cards(id) ON DELETE CASCADE,
    previous_status TEXT NOT NULL DEFAULT '',
    new_status TEXT NOT NULL,
    changed_at TEXT NOT NULL,
    operator_name TEXT NOT NULL DEFAULT '',
    remarks TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_jc_act_jc ON job_card_activity_history(job_card_id);
CREATE TABLE IF NOT EXISTS service_charges_master (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    service_name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    sac_code TEXT NOT NULL DEFAULT '',
    tax_classification TEXT NOT NULL DEFAULT 'Taxable',
    gst_rate REAL NOT NULL DEFAULT 0,
    default_amount REAL NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS job_card_document_sharing (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_card_id INTEGER NOT NULL REFERENCES job_cards(id) ON DELETE CASCADE,
    job_card_number INTEGER NOT NULL,
    channel TEXT NOT NULL DEFAULT 'cloud_api',
    recipient_phone TEXT NOT NULL DEFAULT '',
    message_text TEXT NOT NULL DEFAULT '',
    media_id TEXT NOT NULL DEFAULT '',
    wa_message_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Ready',
    error_message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jc_share_jc ON job_card_document_sharing(job_card_id);
"""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


@contextmanager
def db_conn():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def money(value: Any) -> float:
    try:
        result = float(value or 0)
        return round(result, 2) if math.isfinite(result) else 0.0
    except (TypeError, ValueError, OverflowError):
        return 0.0


def qty_value(value: Any) -> float:
    """Spare-part quantities are counted in whole units, never thousandths."""
    try:
        raw = float(value or 0)
        if not math.isfinite(raw) or raw < 0 or not raw.is_integer() or raw > 999999:
            return -1
        return int(raw)
    except (TypeError, ValueError, OverflowError):
        return -1


def amount_value(value: Any, label: str = "Amount") -> float:
    """Parse a rupee amount with two decimal places and sane upper bounds."""
    try:
        raw = float(value or 0)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{label} must be a valid number.")
    if not math.isfinite(raw) or raw < 0 or raw > 100_000_000:
        raise ValueError(f"{label} must be between ₹0 and ₹10,00,00,000.")
    if round(raw, 2) != raw and abs(raw - round(raw, 2)) > 1e-8:
        raise ValueError(f"{label} can have at most 2 decimal places.")
    return round(raw, 2)


def validate_person_name(value: str, label: str, required: bool = False) -> str:
    value = str(value or "").strip()
    if not value:
        if required:
            raise ValueError(f"{label} is required.")
        return ""
    if len(value) < 2 or len(value) > 80 or not any(ch.isalpha() for ch in value):
        raise ValueError(f"Enter a valid {label.lower()} (2–80 characters).")
    allowed_punctuation = set(" .'-")
    if any(not (ch.isalpha() or unicodedata.category(ch).startswith("M") or ch in allowed_punctuation) for ch in value):
        raise ValueError(f"{label} should contain letters, spaces, dots, apostrophes or hyphens only.")
    return value


def validate_label(value: str, label: str, required: bool = False, max_length: int = 100) -> str:
    value = str(value or "").strip()
    if not value:
        if required:
            raise ValueError(f"{label} is required.")
        return ""
    if len(value) > max_length or (required and len(value) < 2) or not any(ch.isalpha() for ch in value):
        raise ValueError(f"Enter a valid {label.lower()} (2–{max_length} characters).")
    allowed_punctuation = set(" 0123456789.&'()/+-_,-")
    if any(not (ch.isalpha() or unicodedata.category(ch).startswith("M") or ch in allowed_punctuation) for ch in value):
        raise ValueError(f"{label} contains unsupported characters.")
    return value


def validate_mobile(value: str, label: str = "Mobile number") -> str:
    value = str(value or "").strip()
    if not value:
        return ""
    compact = re.sub(r"[\s()-]", "", value)
    if compact.startswith("+91"):
        compact = compact[3:]
    elif compact.startswith("91") and len(compact) == 12:
        compact = compact[2:]
    if not re.fullmatch(r"[6-9][0-9]{9}", compact):
        raise ValueError(f"{label} must be a valid 10-digit Indian mobile number starting with 6, 7, 8 or 9.")
    return compact


def validate_vehicle_number(value: str, required: bool = False) -> str:
    value = str(value or "").strip().upper()
    normalized = re.sub(r"[\s-]", "", value)
    if not normalized:
        if required:
            raise ValueError("Vehicle registration number is required.")
        return ""
    standard = re.fullmatch(r"[A-Z]{2}[0-9]{1,2}[A-Z]{1,3}[0-9]{1,4}", normalized)
    bharat = re.fullmatch(r"[0-9]{2}BH[0-9]{4}[A-Z]{1,2}", normalized)
    if not (standard or bharat):
        raise ValueError("Enter a valid vehicle number, for example KA16EX4663.")
    return normalized


def validate_kilometres(value: str) -> str:
    value = str(value or "").strip()
    if not value:
        return ""
    if not value.isdigit() or int(value) > 999999:
        raise ValueError("Last KM reading must be a whole number between 0 and 999999.")
    return str(int(value))


ALLOWED_PAYMENT_MODES = ("Cash", "UPI", "Card", "Bank transfer", "Credit")


def validate_iso_date(value: str, label: str = "Date", default_today: bool = False) -> str:
    text = str(value or "").strip()
    if not text:
        if default_today:
            return date.today().isoformat()
        raise ValueError(f"{label} is required.")
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d").date()
        return parsed.isoformat()
    except ValueError:
        raise ValueError(f"Enter a valid {label.lower()} in YYYY-MM-DD format.")


def validate_payment_mode(value: str) -> str:
    mode = str(value or "Cash").strip() or "Cash"
    if mode not in ALLOWED_PAYMENT_MODES:
        raise ValueError("Select a valid payment mode.")
    return mode


def csv_safe(value: Any) -> Any:
    """Prevent CSV formula injection in spreadsheet apps without altering numbers."""
    if isinstance(value, str) and value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


SELECTABLE_TAX_CLASSIFICATION = "Taxable / Non-GST — Selectable at Billing"
ALLOWED_TAX_CLASSIFICATIONS = (
    "Taxable",
    "Nil-rated",
    "Exempt",
    "Non-GST / Non-taxable",
    SELECTABLE_TAX_CLASSIFICATION,
    "Not yet configured",
)
SELECTABLE_BILLING_TREATMENTS = ("Taxable", "Exempt", "Nil-rated", "Non-GST / Non-taxable")
ALLOWED_SELLING_PRICE_BASES = ("inherit", "exclusive", "inclusive")
ALLOWED_GST_REG_TYPES = ("Regular", "Composition", "Unregistered")
ALLOWED_TUBE_TYPES = ("Tubeless", "Tube", "Tube / Tubeless")
ALLOWED_TYRE_POSITIONS = ("Front", "Rear", "Both")


def _resolve_line_tax_treatment(
    master_class: str,
    form: Any,
    row_idx: int,
    *,
    row_group: str = "part",
    section: str = "Items",
) -> tuple[str, str, str]:
    """
    Resolve effective tax classification for an invoice line.
    Only items configured as SELECTABLE_TAX_CLASSIFICATION may choose treatment at billing.
    Non-taxable selections require an authorised reason.
    """
    if str(master_class or "").strip() != SELECTABLE_TAX_CLASSIFICATION:
        return (str(master_class or "Taxable").strip() or "Taxable"), "", ""
    treatments = form.getlist("line_tax_treatment")
    reasons = form.getlist("line_tax_reason")
    chosen = str(treatments[row_idx] if row_idx < len(treatments) else "Taxable").strip() or "Taxable"
    if chosen not in SELECTABLE_BILLING_TREATMENTS:
        raise FormValidationError(
            "Select a valid line tax treatment (Taxable, Exempt, Nil-rated, or Non-GST / Non-taxable).",
            field="line_tax_treatment",
            section=section,
            row_index=row_idx,
            row_group=row_group,
        )
    reason = str(reasons[row_idx] if row_idx < len(reasons) else "").strip()[:120]
    if chosen != "Taxable" and not reason:
        raise FormValidationError(
            f"Enter a valid reason for selecting {chosen} treatment on this line.",
            field="line_tax_reason",
            section=section,
            row_index=row_idx,
            row_group=row_group,
        )
    return chosen, chosen, reason


def validate_tax_classification(value: Any) -> str:
    text = str(value or "Taxable").strip() or "Taxable"
    if text == "Non-Taxable":
        text = "Non-GST / Non-taxable"
    if text not in ALLOWED_TAX_CLASSIFICATIONS:
        raise ValueError("Select a valid GST classification.")
    return text


def validate_selling_price_basis(value: Any) -> str:
    text = str(value or "inherit").strip().lower() or "inherit"
    if text not in ALLOWED_SELLING_PRICE_BASES:
        return "inherit"
    return text


def derive_tax_config_status(tax_classification: str, explicit_status: Any = None) -> str:
    if tax_classification == "Not yet configured":
        return "GST configuration required"
    if str(explicit_status or "").strip() == "GST configuration required":
        return "GST configuration required"
    return "Configured"


def validate_gst_rate(value: Any, tax_classification: str = "Taxable") -> float:
    raw_text = str(value if value is not None else "").strip()
    zero_only = ("Exempt", "Nil-rated", "Non-GST / Non-taxable", "Non-Taxable", "Not yet configured")
    if tax_classification in zero_only:
        if not raw_text:
            return 0.0
    if not raw_text:
        return 0.0
    try:
        rate = float(raw_text)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("GST percentage must be a valid number between 0 and 100.")
    if not math.isfinite(rate) or rate < 0 or rate > 100:
        raise ValueError("GST percentage must be between 0% and 100%.")
    if round(rate, 2) != rate and abs(rate - round(rate, 2)) > 1e-8:
        raise ValueError("GST percentage can have at most 2 decimal places.")
    if tax_classification in zero_only and rate != 0:
        raise ValueError(f"{tax_classification} items must have a 0% GST rate.")
    return round(rate, 2)


def validate_hsn_code(value: Any) -> str:
    text = re.sub(r"\s+", "", str(value or "").strip().upper())
    if not text:
        return ""
    if not re.fullmatch(r"[A-Z0-9]{2,12}", text):
        raise ValueError("HSN code must be 2–12 letters or digits.")
    return text


def validate_gstin(value: Any) -> str:
    text = re.sub(r"\s+", "", str(value or "").strip().upper())
    if not text:
        return ""
    if not re.fullmatch(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]", text):
        raise ValueError("Enter a valid 15-character Indian GSTIN (e.g. 29ABCDE1234F1Z5).")
    return text


def validate_indian_state(value: Any, label: str = "State", required: bool = False) -> str:
    text = str(value or "").strip()
    if not text:
        if required:
            raise ValueError(f"{label} is required.")
        return ""
    for st in INDIAN_STATES_AND_UTS:
        if st.lower() == text.lower():
            return st
    raise ValueError(f"Select a valid Indian state or union territory for {label.lower()}.")


ALLOWED_DOCUMENT_TYPES = (
    "GST Tax Invoice",
    "GST Tax Invoice Test Preview",
    "Bill of Supply",
    "Non-GST Invoice",
    "Non-GST Test Invoice",
)


def is_dev_testing_mode() -> bool:
    """
    Fail-closed central Development Testing Mode helper.
    Enabled ONLY in explicit Mac development/testing environments, never in frozen production builds
    or via ordinary production environment variables.
    """
    import sys as _sys
    if getattr(_sys, "frozen", False):
        return False
    return bool(app.testing or app.debug or os.environ.get("FLASK_ENV") == "development")


def validate_document_type_eligibility(
    doc_type: str,
    line_inputs: list[dict[str, Any]],
) -> tuple[str, bool]:
    """
    Enforce GST document-type eligibility based on business registration & item classifications.
    In Development Testing Mode, Non-GST Test Invoice is permitted regardless of item/business GST config.
    Returns (normalized_document_type, is_gst_bill).
    """
    reg_type = get_setting("gst_registration_type", "Regular").strip() or "Regular"
    gst_reg = get_setting("gst_registered", "0") == "1"
    shop_gstin = get_setting("gstin", "").strip()
    shop_state = get_setting("shop_state", "").strip()
    dev_test = is_dev_testing_mode()

    has_taxable = any(str(ln.get("tax_classification") or "Taxable") == "Taxable" for ln in line_inputs)
    unconfigured_items = [
        (idx, ln) for idx, ln in enumerate(line_inputs)
        if str(ln.get("tax_classification") or "") == "Not yet configured"
        or str(ln.get("tax_config_status") or "") == "GST configuration required"
    ]

    if doc_type in ("Non-GST Test Invoice", "Non-GST Invoice"):
        if doc_type == "Non-GST Test Invoice":
            if dev_test:
                return "Non-GST Test Invoice", False
            raise FormValidationError(
                "Non-GST Test Invoice is only available in Development Testing Mode.",
                field="document_type",
                section="Billing Details",
            )
        if gst_reg and reg_type == "Regular" and has_taxable:
            if dev_test:
                return "Non-GST Test Invoice", False
            raise FormValidationError(
                "A Regular GST-registered business cannot issue a Non-GST Invoice for taxable supplies. Select 'GST Tax Invoice'.",
                field="document_type",
                section="Billing Details",
            )
        return "Non-GST Invoice", False

    if doc_type == "GST Tax Invoice Test Preview":
        if dev_test:
            return "GST Tax Invoice Test Preview", True
        raise FormValidationError(
            "GST Tax Invoice Test Preview is only available in Development Testing Mode.",
            field="document_type",
            section="Billing Details",
        )

    if doc_type == "GST Tax Invoice":
        if not gst_reg:
            raise FormValidationError(
                "Business GST registration is not enabled. Enable GST Registration in Business GST Configuration to issue a GST Tax Invoice, or select 'Non-GST Invoice'.",
                field="document_type",
                section="Billing Details",
            )
        if reg_type == "Composition":
            raise FormValidationError("Composition-registered businesses cannot issue a GST Tax Invoice. Select 'Bill of Supply' instead.", field="document_type", section="Billing Details")
        if reg_type == "Unregistered":
            raise FormValidationError("Unregistered businesses cannot issue a GST Tax Invoice. Select 'Non-GST Invoice' instead.", field="document_type", section="Billing Details")
        if not shop_gstin or not shop_state:
            raise FormValidationError("Configure Shop GSTIN and State in Business GST Configuration before issuing a GST Tax Invoice.", field="document_type", section="Billing Details")
        if unconfigured_items:
            errs = []
            for _idx, ln in unconfigured_items:
                part_row = ln.get("part")
                item_name = (part_row["name"] if part_row else ln.get("item_name") or "Selected item")
                item_id = ln.get("part_id")
                is_tyre = bool(part_row and part_row["item_kind"] == "tyre")
                edit_url = (url_for("tyre_form", tyre_id=item_id) if is_tyre else url_for("part_form", part_id=item_id)) if item_id else ""
                row_idx = ln.get("row_index")
                errs.append({
                    "field": ln.get("row_field") or "part_id",
                    "message": f"{item_name} — GST configuration missing. Configure the GST rate for this item before issuing a GST Tax Invoice.",
                    "section": "Items",
                    "row_index": row_idx,
                    "row_group": "part",
                    "action_url": edit_url,
                    "action_label": "Edit Item GST Settings" if edit_url else "",
                })
            raise FormValidationError(errs[0]["message"], errors=errs)
        zero_taxable_items = [
            (idx, ln) for idx, ln in enumerate(line_inputs)
            if str(ln.get("tax_classification") or "Taxable") == "Taxable"
            and float(ln.get("gst_rate") or 0) <= 0
        ]
        if zero_taxable_items:
            errs = []
            for _idx, ln in zero_taxable_items:
                part_row = ln.get("part")
                item_name = (part_row["name"] if part_row else ln.get("item_name") or "Selected item")
                item_id = ln.get("part_id")
                is_tyre = bool(part_row and part_row["item_kind"] == "tyre")
                edit_url = (
                    (url_for("tyre_form", tyre_id=item_id) if is_tyre else url_for("part_form", part_id=item_id))
                    if item_id
                    else url_for("service_charges_master")
                )
                row_idx = ln.get("row_index")
                errs.append({
                    "field": ln.get("row_field") or "part_id",
                    "message": f"GST rate is not configured for {item_name}. Open the item settings and configure its applicable GST rate before billing.",
                    "section": "Items",
                    "row_index": row_idx,
                    "row_group": "part" if item_id else "labour",
                    "action_url": edit_url,
                    "action_label": "Edit Item GST Settings",
                })
            raise FormValidationError(errs[0]["message"], errors=errs)
        if not has_taxable:
            raise FormValidationError("All selected items are Exempt / Nil-rated / Non-GST. Use 'Bill of Supply' instead of 'GST Tax Invoice'.", field="document_type", section="Billing Details")
        return "GST Tax Invoice", True

    if doc_type == "Bill of Supply":
        if reg_type == "Unregistered" or not gst_reg:
            raise FormValidationError("An unregistered business should issue a Non-GST Invoice, not a GST Bill of Supply.", field="document_type", section="Billing Details")
        if reg_type == "Regular" and has_taxable:
            raise FormValidationError("A Regular GST-registered business cannot suppress GST on taxable supplies using a Bill of Supply. Select 'GST Tax Invoice'.", field="document_type", section="Billing Details")
        return "Bill of Supply", False

    raise ValueError("Select a valid document type (GST Tax Invoice, Bill of Supply, or Non-GST Invoice).")


def _extract_discount_and_gst_params(form: Any, default_is_gst: bool = False, default_basis: str | None = None, default_pos: str | None = None) -> dict[str, Any]:
    explicit_doc = (form.get("document_type") or "").strip()
    raw_gst = form.get("is_gst_bill")
    if explicit_doc:
        if explicit_doc not in ALLOWED_DOCUMENT_TYPES:
            raise ValueError("Select a valid document type.")
        is_gst_bill = explicit_doc == "GST Tax Invoice"
        document_type = explicit_doc
        strict_doc_check = True
    else:
        if raw_gst is None:
            is_gst_bill = default_is_gst
        else:
            is_gst_bill = str(raw_gst).strip().lower() in ("1", "true", "gst", "yes", "on")
        document_type = "GST Tax Invoice" if is_gst_bill else "Non-GST Invoice"
        strict_doc_check = False

    price_basis = (form.get("gst_price_basis") or default_basis or get_setting("gst_price_basis", "exclusive")).strip().lower()
    if price_basis not in ("exclusive", "inclusive"):
        price_basis = "exclusive"

    shop_state = get_setting("shop_state", "Karnataka").strip()
    customer_state = validate_indian_state(form.get("customer_state", ""), "Customer state") if str(form.get("customer_state", "") or "").strip() else ""
    pos_raw = (form.get("place_of_supply") or default_pos or customer_state or shop_state).strip()
    place_of_supply = validate_indian_state(pos_raw, "Place of supply", required=is_gst_bill) if pos_raw else ""
    customer_gstin = validate_gstin(form.get("customer_gstin", ""))
    delivery_address = str(form.get("delivery_address", "") or "").strip()[:300]
    supply_type = "B2B" if customer_gstin else (str(form.get("supply_type", "B2C") or "B2C").strip().upper())
    if supply_type not in ("B2B", "B2C"):
        supply_type = "B2C"
    reverse_charge = 1 if form.get("reverse_charge") == "1" else 0
    seller_gstin = get_setting("gstin", "").strip()

    if is_gst_bill:
        reg_type = get_setting("gst_registration_type", "Regular").strip() or "Regular"
        gst_reg = get_setting("gst_registered", "0") == "1"
        if not gst_reg:
            raise ValueError("Business GST registration is not enabled. Enable GST Registration in Business GST Configuration to issue a GST Tax Invoice, or select 'Non-GST Invoice'.")
        if reg_type == "Composition":
            raise ValueError("Composition-registered businesses cannot issue a GST Tax Invoice. Select 'Bill of Supply' instead.")
        if reg_type == "Unregistered":
            raise ValueError("Unregistered businesses cannot issue a GST Tax Invoice. Select 'Non-GST Invoice' instead.")
        if not shop_state:
            raise ValueError("Configure your Shop State in Business GST Configuration before creating a GST invoice.")
        if not place_of_supply:
            raise ValueError("Select a Place of Supply state before creating a GST invoice.")

    discount_mode = (form.get("discount_mode") or "amount").strip().lower()
    if discount_mode not in ("amount", "percent"):
        raise ValueError("Select a valid discount mode (Fixed Amount or Percentage).")
    raw_disc_val = form.get("discount_value")
    if raw_disc_val is None or str(raw_disc_val).strip() == "":
        raw_disc_val = form.get("discount", "0")
    discount_value = amount_value(raw_disc_val, "Discount")
    return {
        "is_gst_bill": is_gst_bill,
        "document_type": document_type,
        "strict_doc_check": strict_doc_check,
        "price_basis": price_basis,
        "shop_state": shop_state,
        "customer_state": customer_state,
        "place_of_supply": place_of_supply,
        "customer_gstin": customer_gstin,
        "delivery_address": delivery_address,
        "supply_type": supply_type,
        "reverse_charge": reverse_charge,
        "seller_gstin": seller_gstin,
        "discount_mode": discount_mode,
        "discount_value": discount_value,
    }


def get_configured_gst_rates() -> list[float]:
    raw = get_setting("gst_rates_list", "0, 5, 12, 18, 28")
    rates: set[float] = set()
    for token in re.split(r"[,;\s]+", raw):
        token = token.strip().rstrip("%")
        if not token:
            continue
        try:
            val = round(float(token), 2)
            if 0 <= val <= 100:
                rates.add(val)
        except ValueError:
            continue
    if not rates:
        rates = {0.0, 5.0, 12.0, 18.0, 28.0}
    return sorted(rates)


def format_item_type_label(item_kind: Any) -> str:
    return "Tyre" if str(item_kind or "") == "tyre" else "Spare Part"


def validate_part_number(value: str) -> str:
    value = str(value or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9._/-]{1,31}", value):
        raise ValueError("Part number must be 2–32 characters and use letters, numbers, hyphens, dots or slashes.")
    return value


def get_setting(key: str, default: str = "") -> str:
    with db_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


def init_db() -> None:
    with db_conn() as conn:
        conn.executescript(SCHEMA)
        for tbl in ("sales", "services", "purchases"):
            cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
            if "updated_at" not in cols:
                conn.execute(f"ALTER TABLE {tbl} ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")
        part_cols = {row["name"] for row in conn.execute("PRAGMA table_info(parts)").fetchall()}
        if "item_kind" not in part_cols:
            conn.execute("ALTER TABLE parts ADD COLUMN item_kind TEXT NOT NULL DEFAULT 'spare_part'")
        if "gst_rate" not in part_cols:
            conn.execute("ALTER TABLE parts ADD COLUMN gst_rate REAL NOT NULL DEFAULT 0")
        if "hsn_code" not in part_cols:
            conn.execute("ALTER TABLE parts ADD COLUMN hsn_code TEXT NOT NULL DEFAULT ''")
        if "tax_classification" not in part_cols:
            conn.execute("ALTER TABLE parts ADD COLUMN tax_classification TEXT NOT NULL DEFAULT 'Taxable'")
        if "selling_price_basis" not in part_cols:
            conn.execute("ALTER TABLE parts ADD COLUMN selling_price_basis TEXT NOT NULL DEFAULT 'inherit'")
        if "tax_config_status" not in part_cols:
            conn.execute("ALTER TABLE parts ADD COLUMN tax_config_status TEXT NOT NULL DEFAULT 'Configured'")
            # Existing unconfigured parts with 0% GST must be flagged rather than assumed 0%
            conn.execute(
                "UPDATE parts SET tax_config_status='GST configuration required', "
                "tax_classification=CASE WHEN gst_rate=0 AND tax_classification='Taxable' THEN 'Not yet configured' ELSE tax_classification END "
                "WHERE gst_rate=0"
            )
        for scol in ("storage_store", "storage_rack", "storage_shelf", "storage_row", "storage_col", "storage_bin"):
            if scol not in part_cols:
                conn.execute(f"ALTER TABLE parts ADD COLUMN {scol} TEXT NOT NULL DEFAULT ''")
        pur_cols = {row["name"] for row in conn.execute("PRAGMA table_info(purchases)").fetchall()}
        for scol in ("storage_store", "storage_rack", "storage_shelf", "storage_row", "storage_col", "storage_bin"):
            if scol not in pur_cols:
                conn.execute(f"ALTER TABLE purchases ADD COLUMN {scol} TEXT NOT NULL DEFAULT ''")
        cust_cols = {row["name"] for row in conn.execute("PRAGMA table_info(customers)").fetchall()}
        if "gstin" not in cust_cols:
            conn.execute("ALTER TABLE customers ADD COLUMN gstin TEXT NOT NULL DEFAULT ''")
        if "purchase_channel" not in pur_cols:
            conn.execute("ALTER TABLE purchases ADD COLUMN purchase_channel TEXT NOT NULL DEFAULT 'general'")
        if "supplier_gstin" not in pur_cols:
            conn.execute("ALTER TABLE purchases ADD COLUMN supplier_gstin TEXT NOT NULL DEFAULT ''")
        if "supplier_state" not in pur_cols:
            conn.execute("ALTER TABLE purchases ADD COLUMN supplier_state TEXT NOT NULL DEFAULT ''")
        if "taxable_total" not in pur_cols:
            conn.execute("ALTER TABLE purchases ADD COLUMN taxable_total REAL NOT NULL DEFAULT 0")
        if "cgst_total" not in pur_cols:
            conn.execute("ALTER TABLE purchases ADD COLUMN cgst_total REAL NOT NULL DEFAULT 0")
        if "sgst_total" not in pur_cols:
            conn.execute("ALTER TABLE purchases ADD COLUMN sgst_total REAL NOT NULL DEFAULT 0")
        if "igst_total" not in pur_cols:
            conn.execute("ALTER TABLE purchases ADD COLUMN igst_total REAL NOT NULL DEFAULT 0")
        if "tax_total" not in pur_cols:
            conn.execute("ALTER TABLE purchases ADD COLUMN tax_total REAL NOT NULL DEFAULT 0")
        if "grand_total" not in pur_cols:
            conn.execute("ALTER TABLE purchases ADD COLUMN grand_total REAL NOT NULL DEFAULT 0")
        pi_cols = {row["name"] for row in conn.execute("PRAGMA table_info(purchase_items)").fetchall()}
        if "purchase_gst_rate" not in pi_cols:
            conn.execute("ALTER TABLE purchase_items ADD COLUMN purchase_gst_rate REAL NOT NULL DEFAULT 0")
        if "purchase_hsn" not in pi_cols:
            conn.execute("ALTER TABLE purchase_items ADD COLUMN purchase_hsn TEXT NOT NULL DEFAULT ''")
        if "taxable_value" not in pi_cols:
            conn.execute("ALTER TABLE purchase_items ADD COLUMN taxable_value REAL NOT NULL DEFAULT 0")
        if "cgst_amount" not in pi_cols:
            conn.execute("ALTER TABLE purchase_items ADD COLUMN cgst_amount REAL NOT NULL DEFAULT 0")
        if "sgst_amount" not in pi_cols:
            conn.execute("ALTER TABLE purchase_items ADD COLUMN sgst_amount REAL NOT NULL DEFAULT 0")
        if "igst_amount" not in pi_cols:
            conn.execute("ALTER TABLE purchase_items ADD COLUMN igst_amount REAL NOT NULL DEFAULT 0")
        if "line_total" not in pi_cols:
            conn.execute("ALTER TABLE purchase_items ADD COLUMN line_total REAL NOT NULL DEFAULT 0")
        sale_cols = {row["name"] for row in conn.execute("PRAGMA table_info(sales)").fetchall()}
        if "sale_channel" not in sale_cols:
            conn.execute("ALTER TABLE sales ADD COLUMN sale_channel TEXT NOT NULL DEFAULT 'general'")
        for item_tbl in ("purchase_items", "sale_items", "service_items"):
            i_cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({item_tbl})").fetchall()}
            if "gst_rate" not in i_cols:
                conn.execute(f"ALTER TABLE {item_tbl} ADD COLUMN gst_rate REAL NOT NULL DEFAULT 0")
            if "hsn_code" not in i_cols:
                conn.execute(f"ALTER TABLE {item_tbl} ADD COLUMN hsn_code TEXT NOT NULL DEFAULT ''")
            if "tax_classification" not in i_cols:
                conn.execute(f"ALTER TABLE {item_tbl} ADD COLUMN tax_classification TEXT NOT NULL DEFAULT 'Taxable'")
            if "line_tax_treatment" not in i_cols:
                conn.execute(f"ALTER TABLE {item_tbl} ADD COLUMN line_tax_treatment TEXT NOT NULL DEFAULT ''")
            if "line_tax_reason" not in i_cols:
                conn.execute(f"ALTER TABLE {item_tbl} ADD COLUMN line_tax_reason TEXT NOT NULL DEFAULT ''")
        cust_cols = {row["name"] for row in conn.execute("PRAGMA table_info(customers)").fetchall()}
        if "whatsapp_consent" not in cust_cols:
            conn.execute("ALTER TABLE customers ADD COLUMN whatsapp_consent INTEGER NOT NULL DEFAULT 0")
        wa_cols = {row["name"] for row in conn.execute("PRAGMA table_info(whatsapp_deliveries)").fetchall()}
        if "attachment_type" not in wa_cols:
            conn.execute("ALTER TABLE whatsapp_deliveries ADD COLUMN attachment_type TEXT NOT NULL DEFAULT 'document'")
        for pay_tbl in ("sales", "services"):
            p_cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({pay_tbl})").fetchall()}
            if "payment_status" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN payment_status TEXT NOT NULL DEFAULT 'Unpaid'")
            if "payment_reference" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN payment_reference TEXT NOT NULL DEFAULT ''")
            if "payment_recorded_at" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN payment_recorded_at TEXT NOT NULL DEFAULT ''")
            if "is_gst_bill" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN is_gst_bill INTEGER NOT NULL DEFAULT 0")
            if "gst_price_basis" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN gst_price_basis TEXT NOT NULL DEFAULT 'exclusive'")
            if "shop_state" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN shop_state TEXT NOT NULL DEFAULT ''")
            if "place_of_supply" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN place_of_supply TEXT NOT NULL DEFAULT ''")
            if "discount_mode" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN discount_mode TEXT NOT NULL DEFAULT 'amount'")
            if "discount_value" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN discount_value REAL NOT NULL DEFAULT 0")
            if "taxable_total" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN taxable_total REAL NOT NULL DEFAULT 0")
            if "cgst_total" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN cgst_total REAL NOT NULL DEFAULT 0")
            if "sgst_total" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN sgst_total REAL NOT NULL DEFAULT 0")
            if "igst_total" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN igst_total REAL NOT NULL DEFAULT 0")
            if "tax_total" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN tax_total REAL NOT NULL DEFAULT 0")
            if "document_type" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN document_type TEXT NOT NULL DEFAULT 'Non-GST Invoice'")
            if "seller_gstin" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN seller_gstin TEXT NOT NULL DEFAULT ''")
            if "customer_gstin" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN customer_gstin TEXT NOT NULL DEFAULT ''")
            if "is_preview" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN is_preview INTEGER NOT NULL DEFAULT 0")
            conn.execute(
                f"UPDATE {pay_tbl} SET is_preview=1 WHERE is_preview=0 AND "
                "(invoice_no LIKE 'TEST-%' OR invoice_no LIKE 'PREVIEW-%' OR document_type IN ('Non-GST Test Invoice', 'GST Tax Invoice Test Preview'))"
            )
            if "customer_state" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN customer_state TEXT NOT NULL DEFAULT ''")
            if "delivery_address" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN delivery_address TEXT NOT NULL DEFAULT ''")
            if "supply_type" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN supply_type TEXT NOT NULL DEFAULT 'B2C'")
            if "reverse_charge" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN reverse_charge INTEGER NOT NULL DEFAULT 0")
            if "cess_total" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN cess_total REAL NOT NULL DEFAULT 0")
            if "qr_profile_id" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN qr_profile_id INTEGER REFERENCES upi_qr_profiles(id)")
            if "qr_display_name_snapshot" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN qr_display_name_snapshot TEXT NOT NULL DEFAULT ''")
            if "qr_account_holder_snapshot" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN qr_account_holder_snapshot TEXT NOT NULL DEFAULT ''")
            if "qr_upi_id_snapshot" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN qr_upi_id_snapshot TEXT NOT NULL DEFAULT ''")
            if "qr_category_snapshot" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN qr_category_snapshot TEXT NOT NULL DEFAULT ''")
            if "qr_image_filename_snapshot" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN qr_image_filename_snapshot TEXT NOT NULL DEFAULT ''")
            if "qr_selected_at" not in p_cols:
                conn.execute(f"ALTER TABLE {pay_tbl} ADD COLUMN qr_selected_at TEXT NOT NULL DEFAULT ''")
        svc_cols = {row["name"] for row in conn.execute("PRAGMA table_info(services)").fetchall()}
        if "job_card_id" not in svc_cols:
            conn.execute("ALTER TABLE services ADD COLUMN job_card_id INTEGER REFERENCES job_cards(id)")
        max_jc_num = int(conn.execute("SELECT COALESCE(MAX(job_card_number), 0) FROM job_cards").fetchone()[0])
        conn.execute("INSERT OR IGNORE INTO job_card_sequence(id, last_number) VALUES(1, ?)", (max_jc_num,))
        conn.execute("UPDATE job_card_sequence SET last_number = MAX(last_number, ?) WHERE id = 1", (max_jc_num,))
        for line_tbl in ("sale_items", "service_items"):
            l_cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({line_tbl})").fetchall()}
            if "discount_alloc" not in l_cols:
                conn.execute(f"ALTER TABLE {line_tbl} ADD COLUMN discount_alloc REAL NOT NULL DEFAULT 0")
            if "taxable_value" not in l_cols:
                conn.execute(f"ALTER TABLE {line_tbl} ADD COLUMN taxable_value REAL NOT NULL DEFAULT 0")
            if "cgst_amount" not in l_cols:
                conn.execute(f"ALTER TABLE {line_tbl} ADD COLUMN cgst_amount REAL NOT NULL DEFAULT 0")
            if "sgst_amount" not in l_cols:
                conn.execute(f"ALTER TABLE {line_tbl} ADD COLUMN sgst_amount REAL NOT NULL DEFAULT 0")
            if "igst_amount" not in l_cols:
                conn.execute(f"ALTER TABLE {line_tbl} ADD COLUMN igst_amount REAL NOT NULL DEFAULT 0")
            if "line_total" not in l_cols:
                conn.execute(f"ALTER TABLE {line_tbl} ADD COLUMN line_total REAL NOT NULL DEFAULT 0")
            if "price_basis" not in l_cols:
                conn.execute(f"ALTER TABLE {line_tbl} ADD COLUMN price_basis TEXT NOT NULL DEFAULT 'exclusive'")
            if "cess_amount" not in l_cols:
                conn.execute(f"ALTER TABLE {line_tbl} ADD COLUMN cess_amount REAL NOT NULL DEFAULT 0")
            if "override_reason" not in l_cols:
                conn.execute(f"ALTER TABLE {line_tbl} ADD COLUMN override_reason TEXT NOT NULL DEFAULT ''")
            if "unit_snapshot" not in l_cols:
                conn.execute(f"ALTER TABLE {line_tbl} ADD COLUMN unit_snapshot TEXT NOT NULL DEFAULT 'pcs'")

        jc_cols = {row["name"] for row in conn.execute("PRAGMA table_info(job_cards)").fetchall()}
        for col_name, col_def in (
            ("final_washing", "TEXT NOT NULL DEFAULT ''"),
            ("final_oil_change", "TEXT NOT NULL DEFAULT ''"),
            ("final_jobs_listed", "TEXT NOT NULL DEFAULT ''"),
            ("final_pending", "TEXT NOT NULL DEFAULT ''"),
            ("final_advice", "TEXT NOT NULL DEFAULT ''"),
            ("ok_for_delivery", "INTEGER NOT NULL DEFAULT 0"),
            ("outside_jobs_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("est_labour", "REAL"),
            ("est_parts", "REAL"),
            ("est_consumables", "REAL"),
            ("est_total", "REAL"),
        ):
            if col_name not in jc_cols:
                conn.execute(f"ALTER TABLE job_cards ADD COLUMN {col_name} {col_def}")

        tp_cols = {row["name"] for row in conn.execute("PRAGMA table_info(tyre_profiles)").fetchall()}
        for col_name, col_def in (
            ("ply_rating", "TEXT NOT NULL DEFAULT ''"),
            ("load_index", "TEXT NOT NULL DEFAULT ''"),
            ("speed_rating", "TEXT NOT NULL DEFAULT ''"),
            ("batch_or_mfg_date", "TEXT NOT NULL DEFAULT ''"),
            ("serial_no", "TEXT NOT NULL DEFAULT ''"),
            ("price_basis", "TEXT NOT NULL DEFAULT 'inherit'"),
            ("warranty_duration", "TEXT NOT NULL DEFAULT ''"),
            ("warranty_notes", "TEXT NOT NULL DEFAULT ''"),
            ("image_path", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col_name not in tp_cols:
                conn.execute(f"ALTER TABLE tyre_profiles ADD COLUMN {col_name} {col_def}")

        # Existing populated databases should not be blocked by first-time setup wizard
        has_existing_data = (
            conn.execute("SELECT COUNT(*) FROM parts").fetchone()[0] > 0
            or conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0] > 0
            or conn.execute("SELECT COUNT(*) FROM services").fetchone()[0] > 0
            or conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] > 0
        )
        defaults = {
            "shop_name": "SWARNA GOWRI AUTO WORLD",
            "owner_name": "SUPRITH MS",
            "shop_address": "No. 264/1, Hosadurga Main Road, Belagur, Chitradurga District - 577597",
            "shop_phone": "7676323591, 6363349479, 9035541635",
            "primary_phone": "9740705685",
            "business_type": "MULTI BRAND DEALER",
            "invoice_footer_note": "Computer-generated invoice · Keep this bill for your records",
            "cloud_backup_path": "",
            "last_auto_backup_date": "",
            "whatsapp_auto_send": "0",
            "whatsapp_include_balance_default": "0",
            "whatsapp_consent_default": "0",
            "whatsapp_template_name": "",
            "whatsapp_template_language": "en",
            "whatsapp_webhook_receiver_url": "",
            "whatsapp_webhook_sync_token": "",
            "whatsapp_qr_template_name": "",
            "upi_enabled": "0",
            "upi_id": "",
            "upi_payee_name": "",
            "upi_business_display_name": "",
            "upi_static_qr_filename": "",
            "gst_rates_list": "0, 5, 12, 18, 28",
            "legal_business_name": "SWARNA GOWRI AUTO WORLD",
            "gst_registered": "0",
            "gstin": "",
            "gst_registration_type": "Regular",
            "shop_state": "Karnataka",
            "gst_state_code": "29",
            "principal_place_of_business": "No. 264/1, Hosadurga Main Road, Belagur, Chitradurga District - 577597",
            "gst_price_basis": "exclusive",
            "jc_damage_declaration": "Swarna Gowri Auto World will not be responsible for any damage to the motorcycle during repair, testing and storage.",
            "jc_delivery_acknowledgment": "I have received the motorcycle duly serviced / repaired to my entire satisfaction and replaced parts if any, are returned to me.",
            "jc_operating_hours": "8:30 AM - 6:30 PM",
            "jc_lunch_timing": "1:30 PM - 2:30 PM",
            "jc_oil_brands": "Hero Genuine Oil 4T Plus, Castrol Power1, Motul 3000, Gulf Pride",
            "jc_mechanics_list": "Ravi, Kiran, Mahesh",
            "jc_supervisors_list": "Suprith MS",
            "setup_completed": "1" if has_existing_data else "0",
            "owner_pin_hash": "",
            "owner_recovery_hash": "",
            "app_version": APP_VERSION,
        }
        for key, value in defaults.items():
            conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (key, value))
        ts_now = now_text()
        for jname in STANDARD_JOB_CHECKLIST:
            conn.execute(
                "INSERT OR IGNORE INTO service_charges_master(service_name,description,sac_code,tax_classification,gst_rate,default_amount,is_active,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (jname, "Job Card standard checklist task", "", "Taxable", 0.0, 0.0, 1, ts_now, ts_now),
            )
        conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('app_version',?)", (APP_VERSION,))
        current_ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current_ver < SCHEMA_VERSION:
            conn.execute(f"PRAGMA user_version = {int(SCHEMA_VERSION)}")


def check_db_integrity() -> str:
    with db_conn() as conn:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        return str(row[0]) if row else "unknown"


def make_backup() -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    destination = BACKUP_DIR / f"garage_backup_{stamp}.sqlite3"
    counter = 1
    while destination.exists():
        destination = BACKUP_DIR / f"garage_backup_{stamp}_{counter}.sqlite3"
        counter += 1
    source_conn = connect()
    target_conn = sqlite3.connect(destination)
    try:
        source_conn.backup(target_conn)
        target_conn.commit()
    finally:
        target_conn.close()
        source_conn.close()

    cloud_folder = get_setting("cloud_backup_path", "").strip()
    if cloud_folder:
        try:
            folder = Path(os.path.expandvars(os.path.expanduser(cloud_folder)))
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copy2(destination, folder / destination.name)
            set_setting("last_cloud_backup_status", f"Copied {destination.name}")
        except Exception as exc:
            app.logger.warning("Cloud-synced backup copy failed; local backup is safe: %s", exc)
            set_setting("last_cloud_backup_status", f"Last copy failed: {exc}")
    else:
        set_setting("last_cloud_backup_status", "Cloud folder not configured")
    # Retain the latest 45 local snapshots to avoid unlimited local growth.
    old_files = sorted(BACKUP_DIR.glob("garage_backup_*.sqlite3"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in old_files[45:]:
        try:
            old.unlink()
        except OSError:
            pass
    return destination


def maybe_daily_backup() -> None:
    today = date.today().isoformat()
    if get_setting("last_auto_backup_date", "") == today:
        return
    try:
        make_backup()
        set_setting("last_auto_backup_date", today)
    except Exception as exc:  # Keep the shop usable even if a backup destination is unavailable.
        app.logger.warning("Automatic backup failed: %s", exc)


@app.after_request
def add_security_headers(response: Response) -> Response:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


@app.before_request
def daily_backup_check() -> None:
    if request.endpoint not in {"static", "health", "whatsapp_webhook_verify", "whatsapp_webhook_events"}:
        maybe_daily_backup()


@app.before_request
def setup_and_owner_gate():
    if app.config.get("TESTING"):
        return None
    exempt = {"static", "health", "setup_wizard", "owner_unlock", "owner_lock", "owner_recover",
              "whatsapp_webhook_verify", "whatsapp_webhook_events"}
    if request.endpoint in exempt:
        return None
    if get_setting("setup_completed", "0") != "1":
        return redirect(url_for("setup_wizard"))
    protected = {"settings", "whatsapp_automation_settings", "whatsapp_test_connection",
                 "whatsapp_send_test_pdf", "backup_restore", "upi_payment_settings",
                 "upi_qr_management", "upi_qr_create", "upi_qr_edit", "upi_qr_toggle",
                 "upi_qr_delete", "upi_qr_defaults", "business_gst_settings",
                 "service_charges_master"}
    if request.endpoint in protected and get_setting("owner_pin_hash", ""):
        if not session.get("owner_unlocked"):
            return redirect(url_for("owner_unlock", next=request.full_path.rstrip("?")))
    return None


@app.template_filter("inr")
def format_inr(value: Any) -> str:
    try:
        amount = float(value or 0)
    except (TypeError, ValueError):
        amount = 0.0
    neg = amount < 0
    whole_str, frac_str = f"{abs(amount):.2f}".split(".")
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
    return f"{'-' if neg else ''}₹{whole_str}.{frac_str}"


@app.template_filter("storage_location")
def format_storage_location(row: Any) -> str:
    if not row:
        return ""
    labels = (
        ("storage_store", "Store"),
        ("storage_rack", "Rack"),
        ("storage_shelf", "Shelf"),
        ("storage_row", "Row"),
        ("storage_col", "Column"),
        ("storage_bin", "Bin"),
    )
    parts_out = []
    for key, label in labels:
        try:
            val = str(row[key] or "").strip()
        except (KeyError, IndexError, TypeError):
            val = ""
        if val:
            parts_out.append(f"{label}: {val}")
    return " | ".join(parts_out)


def extract_storage_location(data: Any) -> dict[str, str]:
    return {
        "storage_store": str(data.get("storage_store", "") or "").strip()[:60],
        "storage_rack": str(data.get("storage_rack", "") or "").strip()[:40],
        "storage_shelf": str(data.get("storage_shelf", "") or "").strip()[:40],
        "storage_row": str(data.get("storage_row", "") or "").strip()[:40],
        "storage_col": str(data.get("storage_col", "") or "").strip()[:40],
        "storage_bin": str(data.get("storage_bin", "") or "").strip()[:40],
    }


def is_dev_preview_enabled() -> bool:
    """Alias for central fail-closed Development Testing Mode."""
    return is_dev_testing_mode()


@app.context_processor
def inject_shop_details():
    keys = ["shop_name", "owner_name", "shop_address", "shop_phone", "primary_phone", "business_type", "legal_business_name"]
    dev_test = is_dev_testing_mode()
    return {
        "shop": {key: get_setting(key, "") for key in keys},
        "today": date.today().isoformat(),
        "app_version": APP_VERSION,
        "owner_has_pin": bool(get_setting("owner_pin_hash", "")),
        "owner_unlocked": bool(session.get("owner_unlocked")),
        "gst_rates": get_configured_gst_rates(),
        "tax_classifications": ALLOWED_TAX_CLASSIFICATIONS,
        "indian_states": INDIAN_STATES_AND_UTS,
        "shop_state": get_setting("shop_state", "Karnataka"),
        "gst_price_basis": get_setting("gst_price_basis", "exclusive"),
        "gst_registered": get_setting("gst_registered", "0") == "1",
        "gst_registration_type": get_setting("gst_registration_type", "Regular"),
        "shop_gstin": get_setting("gstin", ""),
        "dev_preview_enabled": dev_test,
        "dev_testing_mode": dev_test,
    }


def get_shop_dict() -> dict[str, str]:
    keys = ["shop_name", "owner_name", "shop_address", "shop_phone", "primary_phone", "business_type", "legal_business_name", "gstin", "shop_state"]
    return {key: get_setting(key, "") for key in keys}


def record_revision(
    conn: sqlite3.Connection,
    entity_type: str,
    entity_id: int,
    invoice_no: str,
    old_values: dict[str, Any],
    new_values: dict[str, Any],
    previous_total: float,
    updated_total: float,
) -> int:
    changed_fields = [k for k in new_values if not values_equal(k, old_values.get(k), new_values.get(k))]
    current_rev = conn.execute(
        "SELECT COALESCE(MAX(revision_no), 0) FROM invoice_revisions WHERE entity_type=? AND entity_id=?",
        (entity_type, entity_id),
    ).fetchone()[0]
    # Do not create an empty revision record when nothing actually changed.
    if not changed_fields:
        return int(current_rev)
    prev_diff = {k: old_values.get(k) for k in changed_fields}
    new_diff = {k: new_values.get(k) for k in changed_fields}
    next_rev = int(current_rev) + 1
    conn.execute(
        "INSERT INTO invoice_revisions(entity_type,entity_id,invoice_no,revision_no,edited_at,changed_fields,previous_values,new_values,previous_total,updated_total) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            entity_type, entity_id, invoice_no, next_rev, now_text(),
            json.dumps(changed_fields), json.dumps(prev_diff), json.dumps(new_diff),
            round(float(previous_total), 2), round(float(updated_total), 2),
        ),
    )
    return next_rev


def get_revisions(conn: sqlite3.Connection, entity_type: str, entity_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM invoice_revisions WHERE entity_type=? AND entity_id=? ORDER BY revision_no DESC, id DESC",
        (entity_type, entity_id),
    ).fetchall()
    result = []
    for row in rows:
        formatted = format_revision_for_display(row)
        if formatted is not None:
            result.append(formatted)
    return result


def get_revision_count(conn: sqlite3.Connection, entity_type: str, entity_id: int) -> int:
    return int(conn.execute(
        "SELECT COALESCE(MAX(revision_no), 0) FROM invoice_revisions WHERE entity_type=? AND entity_id=?",
        (entity_type, entity_id),
    ).fetchone()[0])


def ensure_invoice_pdf(kind: str, bill: Any, items: Any, revision_count: int = 0) -> Path:
    qr_image_path = None
    try:
        qr_fn = str(bill["qr_image_filename_snapshot"] or "").strip() if "qr_image_filename_snapshot" in bill.keys() else ""
        if qr_fn:
            candidate = (UPI_QR_DIR / qr_fn).resolve()
            if candidate.parent == UPI_QR_DIR.resolve() and candidate.is_file() and candidate.stat().st_size > 0:
                qr_image_path = candidate
    except Exception:
        qr_image_path = None
    doc_type_val = str(bill["document_type"] or "") if "document_type" in bill.keys() else ""
    inv_no_val = str(bill["invoice_no"] or "")
    is_test_doc = doc_type_val in ("Non-GST Test Invoice", "GST Tax Invoice Test Preview") or inv_no_val.startswith(("PREVIEW-", "TEST-"))
    target_dir = (PDF_DIR.parent / "test_invoices") if is_test_doc else PDF_DIR
    return generate_invoice_pdf(
        kind, bill, items, get_shop_dict(), target_dir,
        revision_count=revision_count, qr_image_path=qr_image_path, is_test_preview=is_test_doc,
    )


def get_whatsapp_deliveries(conn: sqlite3.Connection, entity_type: str, entity_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM whatsapp_deliveries WHERE entity_type=? AND entity_id=? ORDER BY id DESC LIMIT 10",
        (entity_type, entity_id),
    ).fetchall()


def get_customer_consent(conn: sqlite3.Connection, customer_id: int | None) -> bool:
    if not customer_id:
        return False
    row = conn.execute("SELECT whatsapp_consent FROM customers WHERE id=?", (customer_id,)).fetchone()
    return bool(row and row["whatsapp_consent"])


def get_upi_config() -> dict[str, Any]:
    static_fn = get_setting("upi_static_qr_filename", "").strip()
    static_path = (INSTANCE_DIR / static_fn).resolve() if static_fn else None
    if static_path and (static_path.parent != INSTANCE_DIR.resolve() or not static_path.is_file()):
        static_path = None
    return {
        "enabled": get_setting("upi_enabled", "0") == "1",
        "upi_id": get_setting("upi_id", "").strip(),
        "payee_name": get_setting("upi_payee_name", "").strip() or get_setting("owner_name", "").strip(),
        "business_display_name": get_setting("upi_business_display_name", "").strip() or get_setting("shop_name", "SWARNA GOWRI AUTO WORLD").strip(),
        "static_qr_filename": static_fn if static_path else "",
        "static_qr_path": static_path,
    }


def prepare_invoice_attachments(
    kind: str,
    bill: Any,
    items: Any,
    rev_count: int,
    message_text: str | None = None,
) -> dict[str, Any]:
    """
    Always generate the latest saved PDF and (when a QR is selected or UPI dynamic/static QR applies)
    the latest UPI QR image into EXPORTS_DIR/Outgoing/<INVOICE_NO>/, verifying invoice_no and revision.
    """
    safe_no = "".join(ch for ch in str(bill["invoice_no"]) if ch.isalnum() or ch in ("-", "_")) or "INVOICE"
    outgoing_dir = EXPORTS_DIR / "Outgoing" / safe_no
    outgoing_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = ensure_invoice_pdf(kind, bill, items, revision_count=rev_count)
    if not pdf_path.is_file() or pdf_path.stat().st_size == 0:
        raise RuntimeError("Generated invoice PDF is missing or empty.")

    # Verify PDF actually contains the expected invoice number (prevents stale PDF sending)
    from pypdf import PdfReader
    reader = PdfReader(str(pdf_path))
    pdf_text = "\n".join(pg.extract_text() or "" for pg in reader.pages)
    if str(bill["invoice_no"]) not in pdf_text:
        raise RuntimeError("Generated PDF verification failed: invoice number mismatch.")
    if rev_count > 0 and f"Rev #{rev_count}" not in pdf_text and f"Revision #{rev_count}" not in pdf_text:
        raise RuntimeError("Generated PDF verification failed: stale revision detected.")

    dl_filename = invoice_pdf_filename(bill["invoice_no"], rev_count)
    export_pdf_path = outgoing_dir / dl_filename
    shutil.copy2(pdf_path, export_pdf_path)

    qr_info: dict[str, Any] = {"generated": False, "reason": "none", "amount": 0.0, "path": None, "filename": "", "note": ""}
    try:
        qr_snap_fn = str(bill["qr_image_filename_snapshot"] or "").strip()
    except (KeyError, IndexError, TypeError):
        qr_snap_fn = ""

    if qr_snap_fn:
        src_qr = (UPI_QR_DIR / qr_snap_fn).resolve()
        if src_qr.parent == UPI_QR_DIR.resolve() and src_qr.is_file() and src_qr.stat().st_size > 0:
            ext = src_qr.suffix.lower() or ".png"
            out_qr_name = f"UPI_Payment_QR{ext}"
            out_qr_path = outgoing_dir / out_qr_name
            shutil.copy2(src_qr, out_qr_path)
            mime_map = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
            amount_due = compute_outstanding_amount(bill)
            holder = str(bill["qr_account_holder_snapshot"] or "").strip()
            disp = str(bill["qr_display_name_snapshot"] or "").strip()
            qr_info = {
                "generated": True,
                "mode": "library",
                "amount": amount_due,
                "path": out_qr_path,
                "filename": out_qr_name,
                "mime_type": mime_map.get(ext, "image/png"),
                "payee_name": holder,
                "display_name": disp,
                "note": f"Payee: {holder or disp}. Verify or enter ₹{amount_due:.2f} in your UPI app.",
            }
    else:
        upi_cfg = get_upi_config()
        qr_info = generate_upi_qr_for_invoice(
            kind=kind,
            bill=bill,
            upi_cfg=upi_cfg,
            out_dir=outgoing_dir,
            static_qr_path=upi_cfg["static_qr_path"],
            revision_count=rev_count,
        )

    msg_path = outgoing_dir / "message.txt"
    if message_text is not None:
        msg_path.write_text(sanitize_message_text(message_text), encoding="utf-8")

    return {
        "outgoing_dir": outgoing_dir,
        "pdf_path": export_pdf_path,
        "pdf_filename": dl_filename,
        "message_path": msg_path,
        "qr": qr_info,
        "rev_count": rev_count,
    }


def get_invoice_whatsapp_context(conn: sqlite3.Connection, kind: str, bill: Any) -> dict[str, Any]:
    client = WhatsAppCloudClient()
    include_balance_default = get_setting("whatsapp_include_balance_default", "0") == "1"
    share = build_whatsapp_share_payload(kind, bill, get_shop_dict(), include_balance_due=include_balance_default)
    deliveries = get_whatsapp_deliveries(conn, kind, int(bill["id"]))
    consent = get_customer_consent(conn, bill["customer_id"])
    api_configured = client.is_configured()
    if deliveries:
        latest_status = deliveries[0]["status"]
    elif not api_configured:
        latest_status = "Not configured"
    else:
        latest_status = "Ready"

    rev_count = get_revision_count(conn, kind, int(bill["id"]))
    upi_cfg = get_upi_config()
    try:
        qr_snap_fn = str(bill["qr_image_filename_snapshot"] or "").strip()
    except (KeyError, IndexError, TypeError):
        qr_snap_fn = ""
    if qr_snap_fn and (UPI_QR_DIR / qr_snap_fn).is_file():
        holder = str(bill["qr_account_holder_snapshot"] or "").strip()
        disp = str(bill["qr_display_name_snapshot"] or "").strip()
        upi_qr = {
            "generated": True,
            "mode": "library",
            "amount": compute_outstanding_amount(bill),
            "filename": qr_snap_fn,
            "payee_name": holder,
            "display_name": disp,
            "note": f"Selected QR: {disp} ({holder}). Verify amount in UPI app.",
        }
    else:
        upi_qr = generate_upi_qr_for_invoice(
            kind=kind,
            bill=bill,
            upi_cfg=upi_cfg,
            out_dir=EXPORTS_DIR,
            static_qr_path=upi_cfg["static_qr_path"],
            revision_count=rev_count,
        )
    return {
        "whatsapp": share,
        "wa_deliveries": deliveries,
        "wa_status": latest_status,
        "wa_api_configured": api_configured,
        "wa_auto_send": get_setting("whatsapp_auto_send", "0") == "1",
        "wa_template_name": get_setting("whatsapp_template_name", ""),
        "wa_template_language": get_setting("whatsapp_template_language", "en"),
        "wa_customer_consent": consent,
        "wa_include_balance_default": include_balance_default,
        "wa_webhook_mode": bool(get_setting("whatsapp_webhook_receiver_url", "").strip()),
        "upi_qr": upi_qr,
        "upi_cfg": upi_cfg,
    }


def _template_body_params(kind: str, bill: Any, shop_name: str, include_balance_due: bool = False) -> list[str]:
    customer_name = format_customer_name(bill["customer_name"])
    raw_date = bill["service_date"] if kind == "service" else bill["sale_date"]
    total = float(bill["total"] or 0)
    params = [customer_name, str(bill["invoice_no"]), format_display_date(raw_date), format_rupees(total)]
    if kind == "service" and bill["vehicle_no"]:
        params.append(str(bill["vehicle_no"]))
    if include_balance_due:
        balance = max(total - float(bill["advance"] or 0), 0.0)
        params.append(format_rupees(balance))
    return params


def _recent_duplicate_delivery(
    conn: sqlite3.Connection,
    kind: str,
    bill_id: int,
    rev_count: int,
    recipient_phone: str,
    attachment_type: str,
) -> sqlite3.Row | None:
    recent = conn.execute(
        "SELECT id, status, created_at FROM whatsapp_deliveries WHERE entity_type=? AND entity_id=? AND pdf_revision_no=? AND recipient_phone=? AND attachment_type=? AND status IN ('Uploading','Sending','Accepted by WhatsApp','Awaiting delivery confirmation','Sent','Delivered','Read') ORDER BY id DESC LIMIT 1",
        (kind, bill_id, rev_count, recipient_phone, attachment_type),
    ).fetchone()
    if not recent:
        return None
    try:
        elapsed = (datetime.now() - datetime.strptime(recent["created_at"], "%Y-%m-%d %H:%M:%S")).total_seconds()
    except ValueError:
        elapsed = 999
    return recent if elapsed < 30 else None


def attempt_whatsapp_delivery(
    kind: str,
    bill_id: int,
    *,
    message_text: str | None = None,
    include_balance_due: bool = False,
    use_template: bool = False,
    template_name: str = "",
    send_document: bool = True,
    send_qr: bool = True,
) -> dict[str, Any]:
    """Generate latest PDF (+ UPI QR if applicable) and send via WhatsApp Cloud API independently."""
    table = "services" if kind == "service" else "sales"
    items_table = "service_items" if kind == "service" else "sale_items"
    fk_col = "service_id" if kind == "service" else "sale_id"
    with db_conn() as conn:
        bill = conn.execute(f"SELECT * FROM {table} WHERE id=?", (bill_id,)).fetchone()
        if not bill:
            return {"ok": False, "status": "Failed", "error": "Invoice not found."}
        if (bill["document_type"] or "") in ("Non-GST Test Invoice", "GST Tax Invoice Test Preview") or str(bill["invoice_no"] or "").startswith(("PREVIEW-", "TEST-")):
            return {"ok": False, "status": "Blocked", "error": "Development test invoices cannot be sent through production WhatsApp automation."}
        if kind == "service":
            items = conn.execute(
                "SELECT si.*, COALESCE(p.part_no, '') AS part_no, COALESCE(p.unit, 'pcs') AS unit FROM service_items si "
                "LEFT JOIN parts p ON p.id=si.part_id WHERE si.service_id=? ORDER BY si.id",
                (bill_id,),
            ).fetchall()
        else:
            items = conn.execute(
                "SELECT si.*, COALESCE(p.unit, 'pcs') AS unit FROM sale_items si "
                "LEFT JOIN parts p ON p.id=si.part_id WHERE si.sale_id=? ORDER BY si.id",
                (bill_id,),
            ).fetchall()
        rev_count = get_revision_count(conn, kind, bill_id)

    shop = get_shop_dict()
    try:
        att = prepare_invoice_attachments(kind, bill, items, rev_count)
    except Exception as exc:
        return {"ok": False, "status": "Failed", "error": str(exc)}

    pdf_path = att["pdf_path"]
    filename = att["pdf_filename"]
    qr_info = att["qr"]

    client = WhatsAppCloudClient()
    share = build_whatsapp_share_payload(kind, bill, shop, include_balance_due=include_balance_due)
    final_message = sanitize_message_text(message_text) if (message_text and message_text.strip()) else share["message"]
    e164, _ = normalize_indian_mobile(str(bill["customer_phone"] or ""))
    recipient = e164 or str(bill["customer_phone"] or "")
    resolved_template = (template_name or get_setting("whatsapp_template_name", "")).strip()
    qr_template = get_setting("whatsapp_qr_template_name", "").strip()
    template_lang = get_setting("whatsapp_template_language", "en").strip() or "en"
    ts = now_text()

    if not client.is_configured():
        with db_conn() as conn:
            conn.execute(
                "INSERT INTO whatsapp_deliveries(entity_type,entity_id,invoice_no,recipient_phone,message_text,include_balance_due,use_template,template_name,status,error_message,pdf_revision_no,attachment_type,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (kind, bill_id, bill["invoice_no"], recipient, final_message,
                 int(include_balance_due), int(use_template), resolved_template,
                 "Not configured", "WhatsApp Business Cloud API credentials are not configured.", rev_count, "document", ts, ts),
            )
        return {"ok": False, "status": "Not configured", "error": "WhatsApp Business Cloud API credentials are not configured."}

    doc_result: dict[str, Any] = {"ok": True, "skipped": True}
    if send_document:
        with db_conn() as conn:
            dup = _recent_duplicate_delivery(conn, kind, bill_id, rev_count, recipient, "document")
        if dup:
            return {
                "ok": False,
                "status": dup["status"],
                "error": "This invoice was already sent moments ago. Please wait before sending again to avoid duplicates.",
                "duplicate_blocked": True,
            }
        with db_conn() as conn:
            cur = conn.execute(
                "INSERT INTO whatsapp_deliveries(entity_type,entity_id,invoice_no,recipient_phone,message_text,include_balance_due,use_template,template_name,status,error_message,pdf_revision_no,attachment_type,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (kind, bill_id, bill["invoice_no"], recipient, final_message,
                 int(include_balance_due), int(use_template), resolved_template,
                 "Uploading", "", rev_count, "document", ts, ts),
            )
            doc_delivery_id = int(cur.lastrowid)

        doc_result = client.send_invoice_pdf(
            to_phone=str(bill["customer_phone"] or ""),
            pdf_path=pdf_path,
            filename=filename,
            caption=final_message,
            use_template=use_template,
            template_name=resolved_template,
            language_code=template_lang,
            template_body_params=_template_body_params(kind, bill, shop["shop_name"], include_balance_due) if use_template else None,
        )
        with db_conn() as conn:
            conn.execute(
                "UPDATE whatsapp_deliveries SET media_id=?, wa_message_id=?, status=?, error_message=?, updated_at=? WHERE id=?",
                (doc_result["media_id"], doc_result["wa_message_id"], doc_result["status"], doc_result["error"], now_text(), doc_delivery_id),
            )
        doc_result["delivery_id"] = doc_delivery_id

    qr_result: dict[str, Any] = {"ok": True, "skipped": True}
    if send_qr and qr_info.get("generated"):
        with db_conn() as conn:
            dup_qr = _recent_duplicate_delivery(conn, kind, bill_id, rev_count, recipient, "image")
        if not dup_qr:
            payee_label = qr_info.get("payee_name") or shop["shop_name"]
            qr_caption = (
                f"UPI Payment QR ({payee_label}) for {bill['invoice_no']} — Amount: {format_rupees(qr_info['amount'])}. "
                + (qr_info["note"] if qr_info.get("mode") in ("static", "library") else "Scan to pay via any UPI app.")
            )
            with db_conn() as conn:
                cur_qr = conn.execute(
                    "INSERT INTO whatsapp_deliveries(entity_type,entity_id,invoice_no,recipient_phone,message_text,include_balance_due,use_template,template_name,status,error_message,pdf_revision_no,attachment_type,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (kind, bill_id, bill["invoice_no"], recipient, qr_caption,
                     int(include_balance_due), int(bool(use_template and qr_template)), qr_template if use_template else "",
                     "Uploading", "", rev_count, "image", ts, ts),
                )
                qr_delivery_id = int(cur_qr.lastrowid)
            qr_result = client.send_upi_qr_image(
                to_phone=str(bill["customer_phone"] or ""),
                image_path=qr_info["path"],
                filename=qr_info["filename"],
                mime_type=qr_info["mime_type"],
                caption=qr_caption,
                use_template=bool(use_template and qr_template),
                template_name=qr_template,
                language_code=template_lang,
                template_body_params=[format_customer_name(bill["customer_name"]), str(bill["invoice_no"]), format_rupees(qr_info["amount"])] if (use_template and qr_template) else None,
            )
            with db_conn() as conn:
                conn.execute(
                    "UPDATE whatsapp_deliveries SET media_id=?, wa_message_id=?, status=?, error_message=?, updated_at=? WHERE id=?",
                    (qr_result["media_id"], qr_result["wa_message_id"], qr_result["status"], qr_result["error"], now_text(), qr_delivery_id),
                )
            qr_result["delivery_id"] = qr_delivery_id

    overall_ok = bool(doc_result.get("ok")) and bool(qr_result.get("ok"))
    partial_success = (
        send_document and send_qr and qr_info.get("generated")
        and (bool(doc_result.get("ok")) != bool(qr_result.get("ok")))
    )
    errors = [e for e in (doc_result.get("error"), qr_result.get("error")) if e]
    return {
        "ok": overall_ok,
        "partial_success": partial_success,
        "status": doc_result.get("status") if send_document else qr_result.get("status"),
        "error": "; ".join(errors),
        "media_id": doc_result.get("media_id", ""),
        "wa_message_id": doc_result.get("wa_message_id", ""),
        "doc_result": doc_result,
        "qr_result": qr_result,
        "delivery_id": doc_result.get("delivery_id") or qr_result.get("delivery_id"),
    }


def next_number(prefix: str, table: str, column: str) -> str:
    year = date.today().year
    with db_conn() as conn:
        rows = conn.execute(f"SELECT {column} FROM {table} WHERE {column} LIKE ?", (f"{prefix}-{year}-%",)).fetchall()
    highest = 0
    for row in rows:
        try:
            highest = max(highest, int(row[0].rsplit("-", 1)[1]))
        except (ValueError, IndexError):
            continue
    return f"{prefix}-{year}-{highest + 1:04d}"


def find_or_create_customer(
    name: str,
    phone: str,
    address: str = "",
    conn: sqlite3.Connection | None = None,
    whatsapp_consent: bool | None = None,
    gstin: str = "",
) -> int | None:
    name, phone, address, gstin = name.strip(), phone.strip(), address.strip(), gstin.strip().upper()
    if not name and not phone:
        return None
    if conn is None:
        with db_conn() as owned_conn:
            return find_or_create_customer(name, phone, address, owned_conn, whatsapp_consent=whatsapp_consent, gstin=gstin)
    row = None
    if phone:
        row = conn.execute("SELECT id,name,whatsapp_consent,gstin FROM customers WHERE phone=? ORDER BY id DESC LIMIT 1", (phone,)).fetchone()
    if row:
        customer_id = row["id"]
        consent_val = int(bool(whatsapp_consent)) if whatsapp_consent is not None else int(row["whatsapp_consent"] or 0)
        conn.execute(
            "UPDATE customers SET name=?, address=CASE WHEN ?='' THEN address ELSE ? END, "
            "gstin=CASE WHEN ?='' THEN gstin ELSE ? END, whatsapp_consent=?, updated_at=? WHERE id=?",
            (name or row["name"], address, address, gstin, gstin, consent_val, now_text(), customer_id),
        )
        return customer_id
    cur = conn.execute(
        "INSERT INTO customers(name,phone,address,gstin,whatsapp_consent,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
        (name or "Customer", phone, address, gstin, int(bool(whatsapp_consent)), now_text(), now_text()),
    )
    return int(cur.lastrowid)


def record_stock_movement(conn: sqlite3.Connection, part_id: int, movement_type: str,
                          reference: str, change: float, before: float, after: float, note: str = "",
                          movement_date: str | None = None) -> None:
    conn.execute(
        "INSERT INTO stock_movements(movement_date,part_id,movement_type,reference_no,qty_change,qty_before,qty_after,note) VALUES(?,?,?,?,?,?,?,?)",
        (movement_date or date.today().isoformat(), part_id, movement_type, reference, change, before, after, note),
    )


def parse_part_rows(form, prefix: str = "", row_group: str = "part") -> list[tuple[int, float, float]]:
    ids = form.getlist(prefix + "part_id")
    quantities = form.getlist(prefix + "qty")
    rates = form.getlist(prefix + "rate")
    result: list[tuple[int, float, float]] = []
    for idx, (part_id, qty, rate) in enumerate(zip(ids, quantities, rates)):
        if not part_id:
            continue
        try:
            q = qty_value(qty)
        except ValueError:
            raise FormValidationError("Enter a valid quantity for this item.", field=prefix + "qty", section="Items", row_index=idx, row_group=row_group)
        if q <= 0:
            raise FormValidationError("Enter a valid quantity for this item.", field=prefix + "qty", section="Items", row_index=idx, row_group=row_group)
        try:
            r = amount_value(rate, "Rate")
        except ValueError as exc:
            raise FormValidationError(str(exc), field=prefix + "rate", section="Items", row_index=idx, row_group=row_group)
        try:
            selected_part_id = int(part_id)
        except (TypeError, ValueError):
            raise FormValidationError("Select a valid spare part.", field=prefix + "part_id", section="Items", row_index=idx, row_group=row_group)
        if selected_part_id <= 0:
            raise FormValidationError("Select a valid spare part.", field=prefix + "part_id", section="Items", row_index=idx, row_group=row_group)
        result.append((selected_part_id, q, r))
    if not result:
        raise FormValidationError("Add at least one spare part before saving.", field=prefix + "part_id", section="Items", row_index=0, row_group=row_group)
    return result


def get_part(part_id: int):
    with db_conn() as conn:
        return conn.execute("SELECT * FROM parts WHERE id=?", (part_id,)).fetchone()


@app.get("/health")
def health():
    return {"status": "ok", "database": "local SQLite"}


@app.get("/")
def dashboard():
    today = date.today().isoformat()
    with db_conn() as conn:
        sales = conn.execute("SELECT COALESCE(SUM(total),0) v, COUNT(*) n FROM sales WHERE sale_date=? AND COALESCE(is_preview,0)=0", (today,)).fetchone()
        services = conn.execute("SELECT COALESCE(SUM(total),0) v, COUNT(*) n FROM services WHERE service_date=? AND COALESCE(is_preview,0)=0", (today,)).fetchone()
        purchases = conn.execute("SELECT COALESCE(SUM(subtotal),0) v, COUNT(*) n FROM purchases WHERE purchase_date=?", (today,)).fetchone()
        stock = conn.execute("SELECT COUNT(*) n, COALESCE(SUM(qty*purchase_price),0) v FROM parts").fetchone()
        low = conn.execute("SELECT * FROM parts WHERE qty<=min_qty ORDER BY qty ASC, name LIMIT 8").fetchall()
        low_count = conn.execute("SELECT COUNT(*) FROM parts WHERE qty<=min_qty").fetchone()[0]
        recent_sales = conn.execute("SELECT id,invoice_no,sale_date,customer_name,total FROM sales WHERE COALESCE(is_preview,0)=0 ORDER BY id DESC LIMIT 5").fetchall()
        recent_services = conn.execute("SELECT id,invoice_no,service_date,customer_name,vehicle_no,total FROM services WHERE COALESCE(is_preview,0)=0 ORDER BY id DESC LIMIT 5").fetchall()
    backup_files = sorted(BACKUP_DIR.glob("garage_backup_*.sqlite3"), key=lambda p: p.stat().st_mtime, reverse=True)
    return render_template("dashboard.html", sales=sales, services=services, purchases=purchases,
                           stock=stock, low=low, low_count=low_count, recent_sales=recent_sales,
                           recent_services=recent_services, backups=backup_files[:3])


@app.get("/stock-finder")
def stock_finder():
    q = request.args.get("q", "").strip()
    results = []
    if q:
        like_q = f"%{q}%"
        with db_conn() as conn:
            results = conn.execute(
                "SELECT p.*, tp.manufacturer, tp.model, tp.tyre_size, tp.tube_type, tp.position, "
                "CASE WHEN UPPER(p.part_no)=UPPER(?) THEN 0 ELSE 1 END AS exact_rank "
                "FROM parts p LEFT JOIN tyre_profiles tp ON tp.part_id=p.id "
                "WHERE p.part_no LIKE ? OR p.name LIKE ? OR p.brand LIKE ? OR p.category LIKE ? "
                "OR tp.model LIKE ? OR tp.tyre_size LIKE ? OR tp.manufacturer LIKE ? "
                "ORDER BY exact_rank ASC, p.qty DESC, p.name COLLATE NOCASE LIMIT 150",
                (q, like_q, like_q, like_q, like_q, like_q, like_q, like_q),
            ).fetchall()
    return render_template("stock_finder.html", q=q, results=results)


@app.get("/parts")
def parts_list():
    q = request.args.get("q", "").strip()
    low_only = request.args.get("low", "") == "1"
    sql = "SELECT * FROM parts WHERE item_kind='spare_part'"
    params: list[Any] = []
    if q:
        sql += " AND (part_no LIKE ? OR name LIKE ? OR brand LIKE ? OR category LIKE ? OR hsn_code LIKE ?)"
        params.extend([f"%{q}%"] * 5)
    if low_only:
        sql += " AND qty<=min_qty"
    sql += " ORDER BY name COLLATE NOCASE"
    with db_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return render_template("parts.html", parts=rows, q=q, low_only=low_only)


@app.route("/parts/new", methods=["GET", "POST"])
@app.route("/parts/<int:part_id>/edit", methods=["GET", "POST"])
def part_form(part_id: int | None = None):
    part = get_part(part_id) if part_id else None
    if part_id and (not part or part["item_kind"] == "tyre"):
        if part and part["item_kind"] == "tyre":
            return redirect(url_for("tyre_form", tyre_id=part_id))
        abort(404)
    if request.method == "POST":
        try:
            part_no = validate_part_number(request.form.get("part_no", ""))
            name = validate_label(request.form.get("name", ""), "Part name", required=True, max_length=80)
            brand = validate_label(request.form.get("brand", ""), "Brand", max_length=50)
            category = validate_label(request.form.get("category", ""), "Category", max_length=60)
            unit = request.form.get("unit", "pcs").strip() or "pcs"
            if unit not in {"pcs", "bottle", "set", "litre", "pair"}:
                raise ValueError("Choose a valid stock unit.")
            purchase_price = amount_value(request.form.get("purchase_price"), "Purchase price")
            sale_price = amount_value(request.form.get("sale_price"), "Selling price")
            tax_classification = validate_tax_classification(request.form.get("tax_classification", "Taxable"))
            gst_rate = validate_gst_rate(request.form.get("gst_rate", "0"), tax_classification)
            hsn_code = validate_hsn_code(request.form.get("hsn_code", ""))
            selling_price_basis = validate_selling_price_basis(request.form.get("selling_price_basis", "inherit"))
            tax_config_status = derive_tax_config_status(tax_classification, request.form.get("tax_config_status"))
            loc = extract_storage_location(request.form)
            qty, min_qty = qty_value(request.form.get("qty")), qty_value(request.form.get("min_qty"))
            if qty < 0 or min_qty < 0:
                raise ValueError("Stock and minimum stock must be whole numbers between 0 and 999999.")
        except ValueError as exc:
            errs = coerce_validation_errors(exc, "Spare Part Details")
            return render_template("part_form.html", part=restore_part_form(request.form, part), form_errors=errs), 422
        try:
            with db_conn() as conn:
                if part:
                    before = float(part["qty"])
                    conn.execute(
                        "UPDATE parts SET part_no=?,name=?,brand=?,category=?,unit=?,purchase_price=?,sale_price=?,qty=?,min_qty=?,gst_rate=?,hsn_code=?,tax_classification=?,selling_price_basis=?,tax_config_status=?,storage_store=?,storage_rack=?,storage_shelf=?,storage_row=?,storage_col=?,storage_bin=?,updated_at=? WHERE id=?",
                        (part_no, name, brand, category, unit, purchase_price, sale_price, qty, min_qty, gst_rate, hsn_code, tax_classification, selling_price_basis, tax_config_status, loc["storage_store"], loc["storage_rack"], loc["storage_shelf"], loc["storage_row"], loc["storage_col"], loc["storage_bin"], now_text(), part_id),
                    )
                    change = round(qty - before, 3)
                    if change:
                        record_stock_movement(conn, part_id, "ADJUSTMENT", "MANUAL", change, before, qty, "Manual stock correction")
                else:
                    cur = conn.execute(
                        "INSERT INTO parts(part_no,name,brand,category,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,selling_price_basis,tax_config_status,storage_store,storage_rack,storage_shelf,storage_row,storage_col,storage_bin,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (part_no, name, brand, category, unit, purchase_price, sale_price, qty, min_qty, "spare_part", gst_rate, hsn_code, tax_classification, selling_price_basis, tax_config_status, loc["storage_store"], loc["storage_rack"], loc["storage_shelf"], loc["storage_row"], loc["storage_col"], loc["storage_bin"], now_text(), now_text()),
                    )
                    new_id = int(cur.lastrowid)
                    if qty:
                        record_stock_movement(conn, new_id, "OPENING", "OPENING", qty, 0, qty, "Opening stock")
            flash("Spare part saved successfully.", "success")
            return redirect(url_for("parts_list"))
        except sqlite3.IntegrityError:
            errs = [{"field": "part_no", "message": "That part number already exists. Use a unique part number.", "section": "Spare Part Details", "row_index": None, "row_group": "", "action_url": "", "action_label": ""}]
            return render_template("part_form.html", part=restore_part_form(request.form, part), form_errors=errs), 422
    return render_template("part_form.html", part=part)


@app.post("/api/parts/quick-create")
def quick_create_part():
    """Create a catalogue item from the purchase form, then let the purchase add stock."""
    data = request.get_json(silent=True) or request.form
    try:
        part_no = validate_part_number(data.get("part_no", ""))
        name = validate_label(data.get("name", ""), "Part name", required=True, max_length=80)
        brand = validate_label(data.get("brand", ""), "Brand", max_length=50)
        category = validate_label(data.get("category", ""), "Category", max_length=60)
        unit = (data.get("unit", "pcs") or "pcs").strip()
        if unit not in {"pcs", "bottle", "set", "litre", "pair"}:
            raise ValueError("Choose a valid stock unit.")
        purchase_price = amount_value(data.get("purchase_price"), "Purchase price")
        sale_price = amount_value(data.get("sale_price"), "Selling price")
        tax_classification = validate_tax_classification(data.get("tax_classification", "Taxable"))
        gst_rate = validate_gst_rate(data.get("gst_rate", "0"), tax_classification)
        hsn_code = validate_hsn_code(data.get("hsn_code", ""))
        selling_price_basis = validate_selling_price_basis(data.get("selling_price_basis", "inherit"))
        tax_config_status = derive_tax_config_status(tax_classification, data.get("tax_config_status"))
        with db_conn() as conn:
            cur = conn.execute(
                "INSERT INTO parts(part_no,name,brand,category,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,selling_price_basis,tax_config_status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (part_no, name, brand, category, unit, purchase_price, sale_price, 0, 2, "spare_part", gst_rate, hsn_code, tax_classification, selling_price_basis, tax_config_status, now_text(), now_text()),
            )
            part_id = int(cur.lastrowid)
        return jsonify({
            "id": part_id, "part_no": part_no, "name": name, "brand": brand,
            "category": category, "unit": unit, "qty": 0,
            "item_kind": "spare_part",
            "purchase_price": purchase_price, "sale_price": sale_price,
            "gst_rate": gst_rate, "hsn_code": hsn_code, "tax_classification": tax_classification,
            "selling_price_basis": selling_price_basis, "tax_config_status": tax_config_status,
        }), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except sqlite3.IntegrityError:
        return jsonify({"error": "That part number already exists. Search for it in the list or use a different part number."}), 409


# ── Tyre Management Module ────────────────────────────────────────────────────

def _fetch_tyre(conn: sqlite3.Connection, tyre_id: int):
    return conn.execute(
        "SELECT p.*, tp.manufacturer, tp.model, tp.tyre_size, tp.width, tp.aspect_ratio, "
        "tp.rim_diameter, tp.vehicle_category, tp.tube_type, tp.position, "
        "tp.ply_rating, tp.load_index, tp.speed_rating, tp.batch_or_mfg_date, tp.serial_no, "
        "tp.price_basis, tp.warranty_duration, tp.warranty_notes, tp.image_path, "
        "tp.supplier_name, tp.notes "
        "FROM parts p LEFT JOIN tyre_profiles tp ON tp.part_id=p.id "
        "WHERE p.id=? AND p.item_kind='tyre'",
        (tyre_id,),
    ).fetchone()


def validate_and_save_tyre_image(file_storage, dest_dir: Path) -> str:
    """Validate and save an optional tyre product image to dest_dir; returns filename or ''."""
    if not file_storage or not getattr(file_storage, "filename", ""):
        return ""
    raw_name = str(file_storage.filename)
    ext = Path(raw_name).suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        raise ValueError("Tyre image must be PNG, JPG, JPEG, or WebP.")
    data = file_storage.read()
    if not data:
        return ""
    if len(data) > 5 * 1024 * 1024:
        raise ValueError("Tyre image file size must be 5 MB or less.")
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            im.verify()
    except Exception as exc:
        raise ValueError("Uploaded tyre image could not be decoded as a valid image.") from exc
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = f"tyre_{uuid.uuid4().hex[:12]}{ext}"
    (dest_dir / safe_name).write_bytes(data)
    return safe_name


def _validate_tyre_payload(data: Any, conn: sqlite3.Connection, tyre_id: int | None = None, require_qty: bool = True) -> dict[str, Any]:
    part_no = validate_part_number(data.get("part_no", ""))
    brand = validate_label(data.get("brand", ""), "Brand", max_length=50)
    manufacturer = validate_label(data.get("manufacturer", ""), "Manufacturer", max_length=60)
    model = str(data.get("model", "") or "").strip()[:60]
    tyre_size = str(data.get("tyre_size", "") or "").strip().upper()[:40]
    width = str(data.get("width", "") or "").strip()[:20]
    aspect_ratio = str(data.get("aspect_ratio", "") or "").strip()[:20]
    rim_diameter = str(data.get("rim_diameter", "") or "").strip()[:20]
    if tyre_size and not (width or aspect_ratio):
        m_size = re.match(r"^(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*[-R]?\s*(\d+)?", tyre_size)
        if m_size:
            width = m_size.group(1)
            aspect_ratio = m_size.group(2)
            if not rim_diameter and m_size.group(3):
                rim_diameter = m_size.group(3)
        else:
            m_imp = re.match(r"^(\d+(?:\.\d+)?)\s*[-x]\s*(\d+)$", tyre_size)
            if m_imp:
                width = m_imp.group(1)
                if not rim_diameter:
                    rim_diameter = m_imp.group(2)
    vehicle_category = str(data.get("vehicle_category", "") or "").strip()[:40]
    tube_type = str(data.get("tube_type", "Tubeless") or "Tubeless").strip()
    if tube_type not in ALLOWED_TUBE_TYPES:
        raise ValueError("Select a valid tube type (Tubeless, Tube, or Tube / Tubeless).")
    position = str(data.get("position", "Both") or "Both").strip()
    if position not in ALLOWED_TYRE_POSITIONS:
        raise ValueError("Select a valid position (Front, Rear, or Both).")
    if not any([brand, manufacturer, model, tyre_size]):
        raise ValueError("Enter at least a Brand, Model, Manufacturer, or Tyre Size.")
    raw_name = str(data.get("name", "") or "").strip()[:80]
    composed_name = raw_name or (" ".join(x for x in [brand, model, tyre_size] if x).strip() or manufacturer or part_no)
    composed_name = composed_name[:80]
    category = vehicle_category or "Tyre"
    unit = str(data.get("unit", "pcs") or "pcs").strip()[:16] or "pcs"
    ply_rating = str(data.get("ply_rating", "") or "").strip()[:24]
    load_index = str(data.get("load_index", "") or "").strip()[:24]
    speed_rating = str(data.get("speed_rating", "") or "").strip()[:24]
    batch_or_mfg_date = str(data.get("batch_or_mfg_date", "") or "").strip()[:40]
    serial_no = str(data.get("serial_no", "") or "").strip()[:60]
    price_basis = str(data.get("price_basis", "inherit") or "inherit").strip().lower()
    if price_basis not in ("inherit", "exclusive", "inclusive"):
        price_basis = "inherit"
    warranty_duration = str(data.get("warranty_duration", "") or "").strip()[:40]
    warranty_notes = str(data.get("warranty_notes", "") or "").strip()[:240]

    purchase_price = amount_value(data.get("purchase_price"), "Purchase price")
    sale_price = amount_value(data.get("sale_price"), "Selling price")
    tax_classification = validate_tax_classification(data.get("tax_classification", "Taxable"))
    gst_rate = validate_gst_rate(data.get("gst_rate", "0"), tax_classification)
    hsn_code = validate_hsn_code(data.get("hsn_code", ""))
    supplier_name = str(data.get("supplier_name", "") or "").strip()[:100]
    notes = str(data.get("notes", "") or "").strip()[:500]
    qty = qty_value(data.get("qty", "0")) if require_qty else 0
    min_qty = qty_value(data.get("min_qty", "2"))
    if qty < 0 or min_qty < 0:
        raise ValueError("Stock and minimum stock must be whole numbers between 0 and 999999.")

    # Duplicate tyre prevention: block identical product code or identical brand+model+size+tube_type
    existing_code = conn.execute(
        "SELECT id FROM parts WHERE UPPER(part_no)=UPPER(?) AND (? IS NULL OR id!=?)",
        (part_no, tyre_id, tyre_id),
    ).fetchone()
    if existing_code:
        raise ValueError("That tyre product code already exists. Use a unique code or edit the existing tyre.")
    if brand and model and tyre_size:
        dup = conn.execute(
            "SELECT p.part_no FROM parts p JOIN tyre_profiles tp ON tp.part_id=p.id "
            "WHERE p.item_kind='tyre' AND LOWER(p.brand)=LOWER(?) AND LOWER(tp.model)=LOWER(?) "
            "AND LOWER(tp.tyre_size)=LOWER(?) AND LOWER(tp.tube_type)=LOWER(?) AND (? IS NULL OR p.id!=?)",
            (brand, model, tyre_size, tube_type, tyre_id, tyre_id),
        ).fetchone()
        if dup:
            raise ValueError(
                f"A tyre with this brand, model, size, and tube type already exists (Code: {dup['part_no']}). Edit the existing tyre instead."
            )

    return {
        "part_no": part_no,
        "name": composed_name,
        "brand": brand,
        "category": category,
        "unit": unit,
        "purchase_price": purchase_price,
        "sale_price": sale_price,
        "qty": qty,
        "min_qty": min_qty,
        "gst_rate": gst_rate,
        "hsn_code": hsn_code,
        "tax_classification": tax_classification,
        "manufacturer": manufacturer,
        "model": model,
        "tyre_size": tyre_size,
        "width": width,
        "aspect_ratio": aspect_ratio,
        "rim_diameter": rim_diameter,
        "vehicle_category": vehicle_category,
        "tube_type": tube_type,
        "position": position,
        "ply_rating": ply_rating,
        "load_index": load_index,
        "speed_rating": speed_rating,
        "batch_or_mfg_date": batch_or_mfg_date,
        "serial_no": serial_no,
        "price_basis": price_basis,
        "warranty_duration": warranty_duration,
        "warranty_notes": warranty_notes,
        "supplier_name": supplier_name,
        "notes": notes,
    }


@app.get("/tyre-images/<path:filename>")
def serve_tyre_image(filename: str):
    if "/" in filename or "\\" in filename or ".." in filename:
        abort(400)
    target = (TYRE_IMAGES_DIR / filename).resolve()
    if target.parent != TYRE_IMAGES_DIR.resolve() or not target.is_file():
        abort(404)
    return send_file(target)


@app.get("/tyres/dashboard")
def tyre_dashboard():
    today_str = date.today().isoformat()
    with db_conn() as conn:
        stats = conn.execute(
            "SELECT COUNT(*) AS total_skus, COALESCE(SUM(qty),0) AS total_units, "
            "COALESCE(SUM(qty*purchase_price),0) AS stock_value, "
            "COALESCE(SUM(CASE WHEN qty<=min_qty THEN 1 ELSE 0 END),0) AS low_stock, "
            "COALESCE(SUM(CASE WHEN qty<=0 THEN 1 ELSE 0 END),0) AS out_of_stock "
            "FROM parts WHERE item_kind='tyre'"
        ).fetchone()
        today_tyre_sales = conn.execute(
            "SELECT COALESCE(SUM(si.amount),0) FROM sale_items si "
            "JOIN sales s ON s.id=si.sale_id JOIN parts p ON p.id=si.part_id "
            "WHERE p.item_kind='tyre' AND s.sale_date=?",
            (today_str,),
        ).fetchone()[0]
        today_tyre_purchases = conn.execute(
            "SELECT COALESCE(SUM(pi.amount),0) FROM purchase_items pi "
            "JOIN purchases pu ON pu.id=pi.purchase_id JOIN parts p ON p.id=pi.part_id "
            "WHERE p.item_kind='tyre' AND pu.purchase_date=?",
            (today_str,),
        ).fetchone()[0]
        low_tyres = conn.execute(
            "SELECT p.*, tp.model, tp.tyre_size, tp.tube_type FROM parts p "
            "LEFT JOIN tyre_profiles tp ON tp.part_id=p.id "
            "WHERE p.item_kind='tyre' AND p.qty<=p.min_qty ORDER BY p.qty ASC, p.name LIMIT 10"
        ).fetchall()
        recent_sales = conn.execute(
            "SELECT DISTINCT s.* FROM sales s "
            "LEFT JOIN sale_items si ON si.sale_id=s.id "
            "LEFT JOIN parts p ON p.id=si.part_id "
            "WHERE (s.sale_channel='tyre' OR p.item_kind='tyre') AND COALESCE(s.is_preview,0)=0 "
            "ORDER BY s.sale_date DESC, s.id DESC LIMIT 8"
        ).fetchall()
        recent_purchases = conn.execute(
            "SELECT DISTINCT pu.* FROM purchases pu "
            "LEFT JOIN purchase_items pi ON pi.purchase_id=pu.id "
            "LEFT JOIN parts p ON p.id=pi.part_id "
            "WHERE pu.purchase_channel='tyre' OR p.item_kind='tyre' "
            "ORDER BY pu.purchase_date DESC, pu.id DESC LIMIT 8"
        ).fetchall()
    return render_template(
        "tyre_dashboard.html",
        stats=stats,
        today_tyre_sales=today_tyre_sales,
        today_tyre_purchases=today_tyre_purchases,
        low_tyres=low_tyres,
        recent_sales=recent_sales,
        recent_purchases=recent_purchases,
    )


@app.get("/tyres")
def tyres_list():
    q = request.args.get("q", "").strip()
    brand_filter = request.args.get("brand", "").strip()
    size_filter = request.args.get("tyre_size", "").strip()
    category_filter = request.args.get("vehicle_category", "").strip()
    stock_status = request.args.get("stock_status", "").strip()
    low_only = request.args.get("low", "") == "1"
    if low_only and not stock_status:
        stock_status = "low"
    sql = (
        "SELECT p.*, tp.manufacturer, tp.model, tp.tyre_size, tp.width, tp.aspect_ratio, "
        "tp.rim_diameter, tp.vehicle_category, tp.tube_type, tp.position, tp.supplier_name, "
        "tp.ply_rating, tp.load_index, tp.speed_rating, tp.warranty_duration, tp.image_path "
        "FROM parts p LEFT JOIN tyre_profiles tp ON tp.part_id=p.id "
        "WHERE p.item_kind='tyre'"
    )
    params: list[Any] = []
    if q:
        sql += (
            " AND (p.part_no LIKE ? OR p.name LIKE ? OR p.brand LIKE ? OR p.hsn_code LIKE ? "
            "OR tp.manufacturer LIKE ? OR tp.model LIKE ? OR tp.tyre_size LIKE ? "
            "OR tp.rim_diameter LIKE ? OR tp.vehicle_category LIKE ? OR tp.tube_type LIKE ?)"
        )
        params.extend([f"%{q}%"] * 10)
    if brand_filter:
        sql += " AND LOWER(p.brand)=LOWER(?)"
        params.append(brand_filter)
    if size_filter:
        sql += " AND LOWER(tp.tyre_size)=LOWER(?)"
        params.append(size_filter)
    if category_filter:
        sql += " AND LOWER(tp.vehicle_category)=LOWER(?)"
        params.append(category_filter)
    if stock_status == "available":
        sql += " AND p.qty>0"
    elif stock_status == "low":
        sql += " AND p.qty<=p.min_qty"
    elif stock_status == "out":
        sql += " AND p.qty<=0"
    sql += " ORDER BY p.brand COLLATE NOCASE, p.name COLLATE NOCASE"
    with db_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
        brands = [r[0] for r in conn.execute("SELECT DISTINCT brand FROM parts WHERE item_kind='tyre' AND brand!='' ORDER BY brand").fetchall()]
        sizes = [r[0] for r in conn.execute("SELECT DISTINCT tp.tyre_size FROM tyre_profiles tp JOIN parts p ON p.id=tp.part_id WHERE p.item_kind='tyre' AND tp.tyre_size!='' ORDER BY tp.tyre_size").fetchall()]
        categories = [r[0] for r in conn.execute("SELECT DISTINCT tp.vehicle_category FROM tyre_profiles tp JOIN parts p ON p.id=tp.part_id WHERE p.item_kind='tyre' AND tp.vehicle_category!='' ORDER BY tp.vehicle_category").fetchall()]
    return render_template(
        "tyres.html",
        tyres=rows,
        q=q,
        low_only=(stock_status == "low"),
        brand_filter=brand_filter,
        size_filter=size_filter,
        category_filter=category_filter,
        stock_status=stock_status,
        brands=brands,
        sizes=sizes,
        categories=categories,
    )


@app.route("/tyres/add-receive", methods=["GET", "POST"])
def tyre_add_receive():
    mode = (request.args.get("mode") or request.form.get("entry_mode") or "receive").strip().lower()
    if mode not in ("new", "receive"):
        mode = "receive"
    if mode == "receive":
        if request.method == "POST":
            return _purchase_new_impl("tyre")
        with db_conn() as conn:
            parts = conn.execute(
                "SELECT p.*, tp.manufacturer, tp.model, tp.tyre_size, tp.tube_type, tp.position "
                "FROM parts p LEFT JOIN tyre_profiles tp ON tp.part_id=p.id "
                "WHERE p.item_kind='tyre' ORDER BY p.brand, p.name"
            ).fetchall()
        return render_template("tyre_add_receive.html", mode="receive", parts=parts)

    if request.method == "POST":
        try:
            with db_conn() as conn:
                cleaned = _validate_tyre_payload(request.form, conn, tyre_id=None, require_qty=True)
                loc = extract_storage_location(request.form)
                uploaded_img = validate_and_save_tyre_image(request.files.get("product_image"), TYRE_IMAGES_DIR)
                t_cfg_status = derive_tax_config_status(cleaned["tax_classification"], request.form.get("tax_config_status"))
                cur = conn.execute(
                    "INSERT INTO parts(part_no,name,brand,category,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,selling_price_basis,tax_config_status,storage_store,storage_rack,storage_shelf,storage_row,storage_col,storage_bin,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        cleaned["part_no"], cleaned["name"], cleaned["brand"], cleaned["category"],
                        cleaned["unit"], cleaned["purchase_price"], cleaned["sale_price"],
                        cleaned["qty"], cleaned["min_qty"], "tyre", cleaned["gst_rate"],
                        cleaned["hsn_code"], cleaned["tax_classification"], cleaned["price_basis"], t_cfg_status,
                        loc["storage_store"], loc["storage_rack"], loc["storage_shelf"], loc["storage_row"], loc["storage_col"], loc["storage_bin"],
                        now_text(), now_text(),
                    ),
                )
                new_id = int(cur.lastrowid)
                conn.execute(
                    "INSERT INTO tyre_profiles(part_id,manufacturer,model,tyre_size,width,aspect_ratio,rim_diameter,vehicle_category,tube_type,position,ply_rating,load_index,speed_rating,batch_or_mfg_date,serial_no,price_basis,warranty_duration,warranty_notes,image_path,supplier_name,notes) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        new_id, cleaned["manufacturer"], cleaned["model"], cleaned["tyre_size"],
                        cleaned["width"], cleaned["aspect_ratio"], cleaned["rim_diameter"],
                        cleaned["vehicle_category"], cleaned["tube_type"], cleaned["position"],
                        cleaned["ply_rating"], cleaned["load_index"], cleaned["speed_rating"],
                        cleaned["batch_or_mfg_date"], cleaned["serial_no"], cleaned["price_basis"],
                        cleaned["warranty_duration"], cleaned["warranty_notes"], uploaded_img,
                        cleaned["supplier_name"], cleaned["notes"],
                    ),
                )
                if cleaned["qty"] > 0:
                    sup_name = str(request.form.get("supplier_name", "") or "").strip()
                    if sup_name:
                        supplier = validate_label(sup_name, "Supplier name", required=True, max_length=100)
                        phone = validate_mobile(request.form.get("supplier_phone", ""), "Supplier mobile")
                        invoice_ref = request.form.get("supplier_invoice_no", "").strip()[:60]
                        purchase_date = validate_iso_date(request.form.get("purchase_date", ""), "Purchase date", default_today=True)
                        supplier_gstin = validate_gstin(request.form.get("supplier_gstin", ""))
                        supplier_state = validate_indian_state(request.form.get("supplier_state", ""), "Supplier state")
                        pgst = validate_gst_rate(request.form.get("purchase_gst_rate", "0"), "Taxable")
                        phsn = validate_hsn_code(request.form.get("purchase_hsn", ""))
                        shop_state = get_setting("shop_state", "Karnataka").strip() or "Karnataka"
                        eff_sup_state = supplier_state or shop_state
                        ptax = calculate_invoice_taxes(
                            [{"part_id": new_id, "qty": cleaned["qty"], "rate": cleaned["purchase_price"], "gst_rate": pgst, "hsn_code": phsn, "tax_classification": "Taxable"}],
                            is_gst_bill=(pgst > 0),
                            price_basis="exclusive",
                            shop_state=shop_state,
                            place_of_supply=eff_sup_state,
                            discount_mode="amount",
                            discount_value=0,
                            advance=0,
                        )
                        purchase_no = next_number("PUR", "purchases", "purchase_no")
                        p_cur = conn.execute(
                            "INSERT INTO purchases(purchase_no,purchase_date,supplier_name,supplier_phone,supplier_invoice_no,supplier_gstin,supplier_state,subtotal,taxable_total,cgst_total,sgst_total,igst_total,tax_total,grand_total,purchase_channel,notes,storage_store,storage_rack,storage_shelf,storage_row,storage_col,storage_bin,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (purchase_no, purchase_date, supplier, phone, invoice_ref, supplier_gstin, supplier_state, ptax["subtotal"], ptax["taxable_total"], ptax["cgst_total"], ptax["sgst_total"], ptax["igst_total"], ptax["tax_total"], ptax["total"], "tyre", cleaned["notes"], loc["storage_store"], loc["storage_rack"], loc["storage_shelf"], loc["storage_row"], loc["storage_col"], loc["storage_bin"], now_text()),
                        )
                        pid_row = int(p_cur.lastrowid)
                        ln = ptax["lines"][0]
                        conn.execute(
                            "INSERT INTO purchase_items(purchase_id,part_id,part_no_snapshot,part_name_snapshot,qty,rate,amount,gst_rate,hsn_code,tax_classification,purchase_gst_rate,purchase_hsn,taxable_value,cgst_amount,sgst_amount,igst_amount,line_total) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (pid_row, new_id, cleaned["part_no"], cleaned["name"], cleaned["qty"], cleaned["purchase_price"], ln["gross_amount"], cleaned["gst_rate"], cleaned["hsn_code"], cleaned["tax_classification"], pgst, phsn or cleaned["hsn_code"], ln["taxable_value"], ln["cgst_amount"], ln["sgst_amount"], ln["igst_amount"], ln["line_total"]),
                        )
                        record_stock_movement(conn, new_id, "PURCHASE", purchase_no, cleaned["qty"], 0, cleaned["qty"], "Initial tyre stock received", purchase_date)
                    else:
                        record_stock_movement(conn, new_id, "OPENING", "OPENING", cleaned["qty"], 0, cleaned["qty"], "Tyre opening stock")
            flash("Tyre model and stock saved successfully.", "success")
            return redirect(url_for("tyres_list"))
        except (ValueError, sqlite3.IntegrityError) as exc:
            errs = coerce_validation_errors(exc, "Tyre Model")
            return render_template("tyre_add_receive.html", mode="new", parts=[], tyre=restore_tyre_form(request.form), form_errors=errs), 422
    return render_template("tyre_add_receive.html", mode="new", parts=[], tyre=None)


@app.route("/tyres/new", methods=["GET", "POST"])
@app.route("/tyres/<int:tyre_id>/edit", methods=["GET", "POST"])
def tyre_form(tyre_id: int | None = None):
    if tyre_id is None and request.method == "GET":
        return redirect(url_for("tyre_add_receive", mode="new"))
    with db_conn() as conn:
        tyre = _fetch_tyre(conn, tyre_id) if tyre_id else None
    if tyre_id and not tyre:
        abort(404)
    if request.method == "POST":
        try:
            with db_conn() as conn:
                cleaned = _validate_tyre_payload(request.form, conn, tyre_id=tyre_id, require_qty=True)
                loc = extract_storage_location(request.form)
                uploaded_img = validate_and_save_tyre_image(request.files.get("product_image"), TYRE_IMAGES_DIR)
                image_path = uploaded_img or ((tyre["image_path"] or "") if tyre else "")
                if tyre:
                    before = float(tyre["qty"])
                    t_cfg_status = derive_tax_config_status(cleaned["tax_classification"], request.form.get("tax_config_status"))
                    conn.execute(
                        "UPDATE parts SET part_no=?,name=?,brand=?,category=?,unit=?,purchase_price=?,sale_price=?,qty=?,min_qty=?,gst_rate=?,hsn_code=?,tax_classification=?,selling_price_basis=?,tax_config_status=?,storage_store=?,storage_rack=?,storage_shelf=?,storage_row=?,storage_col=?,storage_bin=?,updated_at=? WHERE id=?",
                        (
                            cleaned["part_no"], cleaned["name"], cleaned["brand"], cleaned["category"],
                            cleaned["unit"], cleaned["purchase_price"], cleaned["sale_price"],
                            cleaned["qty"], cleaned["min_qty"], cleaned["gst_rate"],
                            cleaned["hsn_code"], cleaned["tax_classification"], cleaned["price_basis"], t_cfg_status,
                            loc["storage_store"], loc["storage_rack"], loc["storage_shelf"], loc["storage_row"], loc["storage_col"], loc["storage_bin"],
                            now_text(), tyre_id,
                        ),
                    )
                    conn.execute(
                        "INSERT INTO tyre_profiles(part_id,manufacturer,model,tyre_size,width,aspect_ratio,rim_diameter,vehicle_category,tube_type,position,ply_rating,load_index,speed_rating,batch_or_mfg_date,serial_no,price_basis,warranty_duration,warranty_notes,image_path,supplier_name,notes) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(part_id) DO UPDATE SET manufacturer=excluded.manufacturer,model=excluded.model,"
                        "tyre_size=excluded.tyre_size,width=excluded.width,aspect_ratio=excluded.aspect_ratio,"
                        "rim_diameter=excluded.rim_diameter,vehicle_category=excluded.vehicle_category,"
                        "tube_type=excluded.tube_type,position=excluded.position,ply_rating=excluded.ply_rating,"
                        "load_index=excluded.load_index,speed_rating=excluded.speed_rating,"
                        "batch_or_mfg_date=excluded.batch_or_mfg_date,serial_no=excluded.serial_no,"
                        "price_basis=excluded.price_basis,warranty_duration=excluded.warranty_duration,"
                        "warranty_notes=excluded.warranty_notes,image_path=excluded.image_path,"
                        "supplier_name=excluded.supplier_name,notes=excluded.notes",
                        (
                            tyre_id, cleaned["manufacturer"], cleaned["model"], cleaned["tyre_size"],
                            cleaned["width"], cleaned["aspect_ratio"], cleaned["rim_diameter"],
                            cleaned["vehicle_category"], cleaned["tube_type"], cleaned["position"],
                            cleaned["ply_rating"], cleaned["load_index"], cleaned["speed_rating"],
                            cleaned["batch_or_mfg_date"], cleaned["serial_no"], cleaned["price_basis"],
                            cleaned["warranty_duration"], cleaned["warranty_notes"], image_path,
                            cleaned["supplier_name"], cleaned["notes"],
                        ),
                    )
                    change = round(cleaned["qty"] - before, 3)
                    if change:
                        record_stock_movement(conn, tyre_id, "ADJUSTMENT", "MANUAL", change, before, cleaned["qty"], "Manual tyre stock correction")
                else:
                    t_cfg_status = derive_tax_config_status(cleaned["tax_classification"], request.form.get("tax_config_status"))
                    cur = conn.execute(
                        "INSERT INTO parts(part_no,name,brand,category,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,selling_price_basis,tax_config_status,storage_store,storage_rack,storage_shelf,storage_row,storage_col,storage_bin,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            cleaned["part_no"], cleaned["name"], cleaned["brand"], cleaned["category"],
                            cleaned["unit"], cleaned["purchase_price"], cleaned["sale_price"],
                            cleaned["qty"], cleaned["min_qty"], "tyre", cleaned["gst_rate"],
                            cleaned["hsn_code"], cleaned["tax_classification"], cleaned["price_basis"], t_cfg_status,
                            loc["storage_store"], loc["storage_rack"], loc["storage_shelf"], loc["storage_row"], loc["storage_col"], loc["storage_bin"],
                            now_text(), now_text(),
                        ),
                    )
                    new_id = int(cur.lastrowid)
                    conn.execute(
                        "INSERT INTO tyre_profiles(part_id,manufacturer,model,tyre_size,width,aspect_ratio,rim_diameter,vehicle_category,tube_type,position,ply_rating,load_index,speed_rating,batch_or_mfg_date,serial_no,price_basis,warranty_duration,warranty_notes,image_path,supplier_name,notes) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            new_id, cleaned["manufacturer"], cleaned["model"], cleaned["tyre_size"],
                            cleaned["width"], cleaned["aspect_ratio"], cleaned["rim_diameter"],
                            cleaned["vehicle_category"], cleaned["tube_type"], cleaned["position"],
                            cleaned["ply_rating"], cleaned["load_index"], cleaned["speed_rating"],
                            cleaned["batch_or_mfg_date"], cleaned["serial_no"], cleaned["price_basis"],
                            cleaned["warranty_duration"], cleaned["warranty_notes"], image_path,
                            cleaned["supplier_name"], cleaned["notes"],
                        ),
                    )
                    if cleaned["qty"]:
                        record_stock_movement(conn, new_id, "OPENING", "OPENING", cleaned["qty"], 0, cleaned["qty"], "Tyre opening stock")
            flash("Tyre saved successfully.", "success")
            return redirect(url_for("tyres_list"))
        except (ValueError, sqlite3.IntegrityError) as exc:
            errs = coerce_validation_errors(exc, "Tyre Details")
            return render_template("tyre_form.html", tyre=restore_tyre_form(request.form, tyre), form_errors=errs), 422
    return render_template("tyre_form.html", tyre=tyre)


@app.post("/api/tyres/quick-create")
def quick_create_tyre():
    data = request.get_json(silent=True) or request.form
    try:
        with db_conn() as conn:
            cleaned = _validate_tyre_payload(data, conn, tyre_id=None, require_qty=False)
            t_cfg_status = derive_tax_config_status(cleaned["tax_classification"], data.get("tax_config_status"))
            cur = conn.execute(
                "INSERT INTO parts(part_no,name,brand,category,unit,purchase_price,sale_price,qty,min_qty,item_kind,gst_rate,hsn_code,tax_classification,selling_price_basis,tax_config_status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    cleaned["part_no"], cleaned["name"], cleaned["brand"], cleaned["category"],
                    cleaned["unit"], cleaned["purchase_price"], cleaned["sale_price"],
                    0, cleaned["min_qty"], "tyre", cleaned["gst_rate"],
                    cleaned["hsn_code"], cleaned["tax_classification"], cleaned["price_basis"], t_cfg_status, now_text(), now_text(),
                ),
            )
            tyre_id = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO tyre_profiles(part_id,manufacturer,model,tyre_size,width,aspect_ratio,rim_diameter,vehicle_category,tube_type,position,ply_rating,load_index,speed_rating,batch_or_mfg_date,serial_no,price_basis,warranty_duration,warranty_notes,image_path,supplier_name,notes) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    tyre_id, cleaned["manufacturer"], cleaned["model"], cleaned["tyre_size"],
                    cleaned["width"], cleaned["aspect_ratio"], cleaned["rim_diameter"],
                    cleaned["vehicle_category"], cleaned["tube_type"], cleaned["position"],
                    cleaned["ply_rating"], cleaned["load_index"], cleaned["speed_rating"],
                    cleaned["batch_or_mfg_date"], cleaned["serial_no"], cleaned["price_basis"],
                    cleaned["warranty_duration"], cleaned["warranty_notes"], "",
                    cleaned["supplier_name"], cleaned["notes"],
                ),
            )
        return jsonify({
            "id": tyre_id,
            "part_no": cleaned["part_no"],
            "name": cleaned["name"],
            "brand": cleaned["brand"],
            "tyre_size": cleaned["tyre_size"],
            "tube_type": cleaned["tube_type"],
            "qty": 0,
            "item_kind": "tyre",
            "purchase_price": cleaned["purchase_price"],
            "sale_price": cleaned["sale_price"],
            "gst_rate": cleaned["gst_rate"],
        }), 201
    except (ValueError, sqlite3.IntegrityError) as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/tyres/fitments", methods=["GET", "POST"])
def tyre_fitments_list():
    if request.method == "POST":
        try:
            vehicle_reg = validate_vehicle_number(request.form.get("vehicle_reg", ""), required=True)
            customer_name = validate_label(request.form.get("customer_name", ""), "Customer name", max_length=80)
            part_id_raw = request.form.get("part_id", "").strip()
            part_id = int(part_id_raw) if part_id_raw else None
            tyre_brand = str(request.form.get("tyre_brand", "") or "").strip()[:50]
            tyre_model = str(request.form.get("tyre_model", "") or "").strip()[:60]
            tyre_size = str(request.form.get("tyre_size", "") or "").strip().upper()[:40]
            position = str(request.form.get("position", "Rear") or "Rear").strip()
            if position not in ALLOWED_TYRE_POSITIONS:
                raise ValueError("Select a valid tyre position (Front, Rear, or Both).")
            fitting_date = validate_iso_date(request.form.get("fitting_date", ""), "Fitting date", default_today=True)
            serial_no = str(request.form.get("serial_no", "") or "").strip()[:60]
            warranty_duration = str(request.form.get("warranty_duration", "") or "").strip()[:40]
            warranty_notes = str(request.form.get("warranty_notes", "") or "").strip()[:240]
            notes = str(request.form.get("notes", "") or "").strip()[:400]

            with db_conn() as conn:
                vehicle_id = None
                customer_id = None
                v_row = conn.execute(
                    "SELECT v.id, v.customer_id, c.name AS customer_name "
                    "FROM vehicles v LEFT JOIN customers c ON c.id=v.customer_id "
                    "WHERE UPPER(v.registration_no)=UPPER(?) LIMIT 1",
                    (vehicle_reg,),
                ).fetchone()
                if v_row:
                    vehicle_id = v_row["id"]
                    customer_id = v_row["customer_id"]
                    if not customer_name and v_row["customer_name"]:
                        customer_name = v_row["customer_name"]
                if part_id:
                    t_row = _fetch_tyre(conn, part_id)
                    if t_row:
                        tyre_brand = tyre_brand or (t_row["brand"] or "")
                        tyre_model = tyre_model or (t_row["model"] or t_row["name"] or "")
                        tyre_size = tyre_size or (t_row["tyre_size"] or "")
                        warranty_duration = warranty_duration or (t_row["warranty_duration"] or "")
                        warranty_notes = warranty_notes or (t_row["warranty_notes"] or "")
                conn.execute(
                    "INSERT INTO tyre_fitments(vehicle_id,vehicle_reg,customer_id,customer_name,part_id,tyre_brand,tyre_model,tyre_size,position,fitting_date,serial_no,warranty_duration,warranty_notes,notes,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (vehicle_id, vehicle_reg, customer_id, customer_name, part_id, tyre_brand, tyre_model, tyre_size, position, fitting_date, serial_no, warranty_duration, warranty_notes, notes, now_text()),
                )
            flash(f"Tyre fitment recorded for vehicle {vehicle_reg}.", "success")
            return redirect(url_for("tyre_fitments_list"))
        except (ValueError, sqlite3.Error) as exc:
            errs = coerce_validation_errors(exc, "Job Card")
            with db_conn() as conn:
                ctx = _job_card_form_context(conn, bundle)
            ctx["bundle"] = restore_job_card_bundle(
                request.form,
                STANDARD_JOB_CHECKLIST,
                RECEIPT_CONDITION_ITEMS,
                DAMAGE_AREAS,
                existing_bundle=bundle,
            )
            return render_template("job_card_form.html", **ctx, form_errors=errs), 422

    q = request.args.get("q", "").strip()
    with db_conn() as conn:
        sql = "SELECT * FROM tyre_fitments"
        params: list[Any] = []
        if q:
            sql += " WHERE vehicle_reg LIKE ? OR customer_name LIKE ? OR tyre_brand LIKE ? OR tyre_model LIKE ? OR tyre_size LIKE ? OR serial_no LIKE ?"
            params.extend([f"%{q}%"] * 6)
        sql += " ORDER BY fitting_date DESC, id DESC LIMIT 200"
        fitments = conn.execute(sql, params).fetchall()
        tyres = conn.execute(
            "SELECT p.id, p.part_no, p.brand, p.name, tp.model, tp.tyre_size, tp.warranty_duration "
            "FROM parts p LEFT JOIN tyre_profiles tp ON tp.part_id=p.id WHERE p.item_kind='tyre' ORDER BY p.brand, p.name"
        ).fetchall()
    return render_template("tyre_fitments.html", fitments=fitments, tyres=tyres, q=q)


@app.get("/tyres/purchases")
def tyre_purchases_list():
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT pu.* FROM purchases pu "
            "LEFT JOIN purchase_items pi ON pi.purchase_id=pu.id "
            "LEFT JOIN parts p ON p.id=pi.part_id "
            "WHERE pu.purchase_channel='tyre' OR p.item_kind='tyre' "
            "ORDER BY pu.purchase_date DESC, pu.id DESC LIMIT 100"
        ).fetchall()
    return render_template("tyre_purchases.html", purchases=rows)


@app.get("/tyres/sales")
def tyre_sales_list():
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT s.* FROM sales s "
            "LEFT JOIN sale_items si ON si.sale_id=s.id "
            "LEFT JOIN parts p ON p.id=si.part_id "
            "WHERE (s.sale_channel='tyre' OR p.item_kind='tyre') AND COALESCE(s.is_preview,0)=0 "
            "ORDER BY s.sale_date DESC, s.id DESC LIMIT 100"
        ).fetchall()
    return render_template("tyre_sales.html", sales=rows)


@app.get("/tyres/movements")
def tyre_stock_movements():
    q = request.args.get("q", "").strip()
    with db_conn() as conn:
        sql = (
            "SELECT m.*, p.part_no, p.name, p.unit, tp.tyre_size "
            "FROM stock_movements m JOIN parts p ON p.id=m.part_id "
            "LEFT JOIN tyre_profiles tp ON tp.part_id=p.id "
            "WHERE p.item_kind='tyre'"
        )
        params: list[Any] = []
        if q:
            sql += " AND (p.part_no LIKE ? OR p.name LIKE ? OR m.reference_no LIKE ? OR tp.tyre_size LIKE ?)"
            params.extend([f"%{q}%"] * 4)
        sql += " ORDER BY m.id DESC LIMIT 300"
        rows = conn.execute(sql, params).fetchall()
    return render_template("tyre_movements.html", movements=rows, q=q)


@app.get("/tyres/reports")
def tyre_reports():
    default_start = date.today().replace(day=1).isoformat()
    default_end = date.today().isoformat()
    try:
        start = validate_iso_date(request.args.get("from", default_start), "From date")
        end = validate_iso_date(request.args.get("to", default_end), "To date")
        if start > end:
            raise ValueError("From date cannot be later than To date.")
    except ValueError as exc:
        flash(str(exc), "error")
        start, end = default_start, default_end
    with db_conn() as conn:
        sales_total = conn.execute(
            "SELECT COALESCE(SUM(si.amount),0) FROM sale_items si "
            "JOIN sales s ON s.id=si.sale_id JOIN parts p ON p.id=si.part_id "
            "WHERE p.item_kind='tyre' AND COALESCE(s.is_preview,0)=0 AND s.sale_date BETWEEN ? AND ?",
            (start, end),
        ).fetchone()[0]
        service_tyre_total = conn.execute(
            "SELECT COALESCE(SUM(si.amount),0) FROM service_items si "
            "JOIN services sv ON sv.id=si.service_id JOIN parts p ON p.id=si.part_id "
            "WHERE p.item_kind='tyre' AND si.item_type='part' AND COALESCE(sv.is_preview,0)=0 AND sv.service_date BETWEEN ? AND ?",
            (start, end),
        ).fetchone()[0]
        purchase_total = conn.execute(
            "SELECT COALESCE(SUM(pi.amount),0) FROM purchase_items pi "
            "JOIN purchases pu ON pu.id=pi.purchase_id JOIN parts p ON p.id=pi.part_id "
            "WHERE p.item_kind='tyre' AND pu.purchase_date BETWEEN ? AND ?",
            (start, end),
        ).fetchone()[0]
        sales_rows = conn.execute(
            "SELECT DISTINCT s.* FROM sales s "
            "LEFT JOIN sale_items si ON si.sale_id=s.id "
            "LEFT JOIN parts p ON p.id=si.part_id "
            "WHERE (s.sale_channel='tyre' OR p.item_kind='tyre') AND COALESCE(s.is_preview,0)=0 AND s.sale_date BETWEEN ? AND ? "
            "ORDER BY s.sale_date DESC, s.id DESC",
            (start, end),
        ).fetchall()
        purchase_rows = conn.execute(
            "SELECT DISTINCT pu.* FROM purchases pu "
            "LEFT JOIN purchase_items pi ON pi.purchase_id=pu.id "
            "LEFT JOIN parts p ON p.id=pi.part_id "
            "WHERE (pu.purchase_channel='tyre' OR p.item_kind='tyre') AND pu.purchase_date BETWEEN ? AND ? "
            "ORDER BY pu.purchase_date DESC, pu.id DESC",
            (start, end),
        ).fetchall()
        stock_rows = conn.execute(
            "SELECT p.*, tp.model, tp.tyre_size, tp.tube_type FROM parts p "
            "LEFT JOIN tyre_profiles tp ON tp.part_id=p.id WHERE p.item_kind='tyre' ORDER BY p.brand, p.name"
        ).fetchall()
        low_stock_rows = [r for r in stock_rows if float(r["qty"]) <= float(r["min_qty"])]
        out_of_stock_rows = [r for r in stock_rows if float(r["qty"]) <= 0]
        daily_sales = conn.execute(
            "SELECT s.sale_date, COUNT(DISTINCT s.id) AS bill_count, COALESCE(SUM(si.qty),0) AS units, COALESCE(SUM(si.amount),0) AS total "
            "FROM sale_items si JOIN sales s ON s.id=si.sale_id JOIN parts p ON p.id=si.part_id "
            "WHERE p.item_kind='tyre' AND s.sale_date BETWEEN ? AND ? "
            "GROUP BY s.sale_date ORDER BY s.sale_date DESC",
            (start, end),
        ).fetchall()
        brand_sales = conn.execute(
            "SELECT COALESCE(NULLIF(p.brand,''), p.name) AS brand_name, COALESCE(SUM(si.qty),0) AS units, COALESCE(SUM(si.amount),0) AS total "
            "FROM sale_items si JOIN sales s ON s.id=si.sale_id JOIN parts p ON p.id=si.part_id "
            "WHERE p.item_kind='tyre' AND s.sale_date BETWEEN ? AND ? "
            "GROUP BY brand_name ORDER BY total DESC, units DESC",
            (start, end),
        ).fetchall()
        size_sales = conn.execute(
            "SELECT COALESCE(NULLIF(tp.tyre_size,''), 'Unspecified') AS size_name, COALESCE(SUM(si.qty),0) AS units, COALESCE(SUM(si.amount),0) AS total "
            "FROM sale_items si JOIN sales s ON s.id=si.sale_id JOIN parts p ON p.id=si.part_id "
            "LEFT JOIN tyre_profiles tp ON tp.part_id=p.id "
            "WHERE p.item_kind='tyre' AND s.sale_date BETWEEN ? AND ? "
            "GROUP BY size_name ORDER BY total DESC, units DESC",
            (start, end),
        ).fetchall()
        stock_summary = conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(qty*purchase_price),0) v, "
            "COALESCE(SUM(CASE WHEN qty<=min_qty THEN 1 ELSE 0 END),0) low, "
            "COALESCE(SUM(CASE WHEN qty<=0 THEN 1 ELSE 0 END),0) out_cnt "
            "FROM parts WHERE item_kind='tyre'"
        ).fetchone()
    return render_template(
        "tyre_reports.html",
        start=start,
        end=end,
        sales_total=sales_total,
        service_tyre_total=service_tyre_total,
        purchase_total=purchase_total,
        sales_rows=sales_rows,
        purchase_rows=purchase_rows,
        stock_rows=stock_rows,
        low_stock_rows=low_stock_rows,
        out_of_stock_rows=out_of_stock_rows,
        daily_sales=daily_sales,
        brand_sales=brand_sales,
        size_sales=size_sales,
        stock_summary=stock_summary,
    )


@app.get("/export/tyre-reports.csv")
def export_tyre_reports():
    default_start = date.today().replace(day=1).isoformat()
    default_end = date.today().isoformat()
    try:
        start = validate_iso_date(request.args.get("from", default_start), "From date")
        end = validate_iso_date(request.args.get("to", default_end), "To date")
        if start > end:
            start, end = default_start, default_end
    except ValueError:
        start, end = default_start, default_end
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT s.sale_date, s.invoice_no, s.customer_name, p.part_no, p.brand, tp.model, tp.tyre_size, si.qty, si.rate, si.amount "
            "FROM sale_items si JOIN sales s ON s.id=si.sale_id JOIN parts p ON p.id=si.part_id "
            "LEFT JOIN tyre_profiles tp ON tp.part_id=p.id "
            "WHERE p.item_kind='tyre' AND s.sale_date BETWEEN ? AND ? "
            "ORDER BY s.sale_date DESC, s.id DESC",
            (start, end),
        ).fetchall()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Date", "Invoice No", "Customer", "Tyre Code", "Brand", "Model", "Size", "Qty", "Rate", "Amount"])
    for row in rows:
        writer.writerow([csv_safe(v) for v in row])
    return Response(
        "\ufeff" + output.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=SwarnaGowri_Tyre_Sales_{start}_to_{end}.csv"},
    )


@app.get("/export/tyres.csv")
def export_tyres():
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT p.part_no, p.brand, tp.manufacturer, tp.model, tp.tyre_size, tp.tube_type, tp.position, "
            "tp.vehicle_category, p.qty, p.min_qty, p.purchase_price, p.sale_price, p.gst_rate, p.hsn_code, p.tax_classification "
            "FROM parts p LEFT JOIN tyre_profiles tp ON tp.part_id=p.id WHERE p.item_kind='tyre' ORDER BY p.brand, p.name"
        ).fetchall()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Tyre Code", "Brand", "Manufacturer", "Model", "Size", "Tube Type", "Position", "Vehicle Category", "Stock", "Min Stock", "Purchase Price", "Selling Price", "GST %", "HSN Code", "Tax Classification"])
    for row in rows:
        writer.writerow([csv_safe(v) for v in row])
    return Response(
        "\ufeff" + output.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=SwarnaGowri_Tyre_Stock_{date.today().strftime('%Y%m%d')}.csv"},
    )


@app.get("/purchases")
def purchases_list():
    with db_conn() as conn:
        rows = conn.execute("SELECT * FROM purchases ORDER BY purchase_date DESC,id DESC LIMIT 100").fetchall()
    return render_template("purchases.html", purchases=rows)


def _purchase_new_impl(channel: str = "general"):
    is_tyre = channel == "tyre"
    with db_conn() as conn:
        if is_tyre:
            parts = conn.execute(
                "SELECT p.*, tp.manufacturer, tp.model, tp.tyre_size, tp.tube_type, tp.position "
                "FROM parts p LEFT JOIN tyre_profiles tp ON tp.part_id=p.id "
                "WHERE p.item_kind='tyre' ORDER BY p.brand, p.name"
            ).fetchall()
        else:
            parts = conn.execute("SELECT * FROM parts ORDER BY item_kind, name").fetchall()
    if request.method == "POST":
        try:
            rows = parse_part_rows(request.form)
            supplier = validate_label(request.form.get("supplier_name", ""), "Supplier name", required=True, max_length=100)
            phone = validate_mobile(request.form.get("supplier_phone", ""), "Supplier mobile")
            invoice_ref = request.form.get("supplier_invoice_no", "").strip()
            if len(invoice_ref) > 60:
                raise ValueError("Supplier invoice reference must be 60 characters or fewer.")
            purchase_date = validate_iso_date(request.form.get("purchase_date", ""), "Purchase date", default_today=True)
            supplier_gstin = validate_gstin(request.form.get("supplier_gstin", ""))
            supplier_state = validate_indian_state(request.form.get("supplier_state", ""), "Supplier state")
            notes = request.form.get("notes", "").strip()[:500]
            pur_gsts = request.form.getlist("purchase_gst_rate")
            pur_hsns = request.form.getlist("purchase_hsn")
            shop_state = get_setting("shop_state", "Karnataka").strip() or "Karnataka"
            eff_supplier_state = supplier_state or shop_state
            line_inputs = []
            for idx_r, (part_id, qty, rate) in enumerate(rows):
                raw_pgst = pur_gsts[idx_r] if idx_r < len(pur_gsts) else "0"
                pgst = validate_gst_rate(raw_pgst, "Taxable")
                phsn = validate_hsn_code(pur_hsns[idx_r] if idx_r < len(pur_hsns) else "")
                line_inputs.append({"part_id": part_id, "qty": qty, "rate": rate, "gst_rate": pgst, "hsn_code": phsn, "tax_classification": "Taxable"})
            ptax = calculate_invoice_taxes(
                line_inputs,
                is_gst_bill=any(ln["gst_rate"] > 0 for ln in line_inputs),
                price_basis="exclusive",
                shop_state=shop_state,
                place_of_supply=eff_supplier_state,
                discount_mode="amount",
                discount_value=0,
                advance=0,
            )
            subtotal = ptax["subtotal"]
            loc = extract_storage_location(request.form)
            has_loc = any(loc.values())
            purchase_no = next_number("PUR", "purchases", "purchase_no")
            with db_conn() as conn:
                cur = conn.execute(
                    "INSERT INTO purchases(purchase_no,purchase_date,supplier_name,supplier_phone,supplier_invoice_no,supplier_gstin,supplier_state,subtotal,taxable_total,cgst_total,sgst_total,igst_total,tax_total,grand_total,purchase_channel,notes,storage_store,storage_rack,storage_shelf,storage_row,storage_col,storage_bin,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (purchase_no, purchase_date, supplier, phone, invoice_ref, supplier_gstin, supplier_state, subtotal, ptax["taxable_total"], ptax["cgst_total"], ptax["sgst_total"], ptax["igst_total"], ptax["tax_total"], ptax["total"], channel, notes, loc["storage_store"], loc["storage_rack"], loc["storage_shelf"], loc["storage_row"], loc["storage_col"], loc["storage_bin"], now_text()),
                )
                purchase_id = int(cur.lastrowid)
                for ln in ptax["lines"]:
                    part_id, qty, rate = ln["part_id"], ln["qty"], ln["rate"]
                    part = conn.execute("SELECT * FROM parts WHERE id=?", (part_id,)).fetchone()
                    if not part:
                        raise ValueError("A selected part no longer exists. Refresh and try again.")
                    before, after = float(part["qty"]), round(float(part["qty"]) + qty, 3)
                    conn.execute(
                        "INSERT INTO purchase_items(purchase_id,part_id,part_no_snapshot,part_name_snapshot,qty,rate,amount,gst_rate,hsn_code,tax_classification,purchase_gst_rate,purchase_hsn,taxable_value,cgst_amount,sgst_amount,igst_amount,line_total) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            purchase_id, part_id, part["part_no"], part["name"], qty, rate, ln["gross_amount"],
                            float(part["gst_rate"] or 0), part["hsn_code"] or "", part["tax_classification"] or "Taxable",
                            ln["gst_rate"], ln["hsn_code"] or (part["hsn_code"] or ""),
                            ln["taxable_value"], ln["cgst_amount"], ln["sgst_amount"], ln["igst_amount"], ln["line_total"],
                        ),
                    )
                    # Purchase GST never overwrites customer-facing parts.gst_rate
                    if has_loc:
                        conn.execute(
                            "UPDATE parts SET qty=?,purchase_price=?,storage_store=?,storage_rack=?,storage_shelf=?,storage_row=?,storage_col=?,storage_bin=?,updated_at=? WHERE id=?",
                            (after, rate, loc["storage_store"], loc["storage_rack"], loc["storage_shelf"], loc["storage_row"], loc["storage_col"], loc["storage_bin"], now_text(), part_id),
                        )
                    else:
                        conn.execute("UPDATE parts SET qty=?,purchase_price=?,updated_at=? WHERE id=?", (after, rate, now_text(), part_id))
                    record_stock_movement(conn, part_id, "PURCHASE", purchase_no, qty, before, after, "Tyre stock received" if is_tyre else "Stock received", purchase_date)
            flash(f"Purchase {purchase_no} saved. Stock has been increased automatically.", "success")
            return redirect(url_for("tyre_purchases_list" if is_tyre else "purchases_list"))
        except (ValueError, sqlite3.Error) as exc:
            errs = coerce_validation_errors(exc, "Purchase Entry")
            pur_restored, items_restored = restore_purchase_form(request.form)
            tmpl = "tyre_purchase_form.html" if is_tyre else "purchase_form.html"
            return render_template(tmpl, parts=parts, purchase=pur_restored, purchase_items=items_restored, revisions=[], form_errors=errs), 422
    tmpl = "tyre_purchase_form.html" if is_tyre else "purchase_form.html"
    return render_template(tmpl, parts=parts, purchase=None, purchase_items=[], revisions=[])


@app.route("/purchases/new", methods=["GET", "POST"])
def purchase_new():
    return _purchase_new_impl("general")


@app.route("/tyres/purchases/new", methods=["GET", "POST"])
def tyre_purchase_new():
    if request.method == "GET":
        return redirect(url_for("tyre_add_receive", mode="receive"))
    return _purchase_new_impl("tyre")


def _purchase_edit_impl(purchase_id: int, channel: str | None = None):
    with db_conn() as conn:
        purchase = conn.execute("SELECT * FROM purchases WHERE id=?", (purchase_id,)).fetchone()
        if not purchase:
            abort(404)
        effective_channel = channel or (purchase["purchase_channel"] or "general")
        is_tyre = effective_channel == "tyre"
        purchase_items = conn.execute("SELECT * FROM purchase_items WHERE purchase_id=? ORDER BY id", (purchase_id,)).fetchall()
        if is_tyre:
            existing_ids = tuple({int(it["part_id"]) for it in purchase_items})
            parts = conn.execute(
                "SELECT p.*, tp.manufacturer, tp.model, tp.tyre_size, tp.tube_type, tp.position "
                "FROM parts p LEFT JOIN tyre_profiles tp ON tp.part_id=p.id "
                "WHERE p.item_kind='tyre' OR p.id IN ({}) ORDER BY p.brand, p.name".format(
                    ",".join("?" for _ in existing_ids) if existing_ids else "-1"
                ),
                existing_ids,
            ).fetchall()
        else:
            parts = conn.execute("SELECT * FROM parts ORDER BY item_kind, name").fetchall()
        revisions = get_revisions(conn, "purchase", purchase_id)

    if request.method == "POST":
        try:
            rows = parse_part_rows(request.form)
            supplier = validate_label(request.form.get("supplier_name", ""), "Supplier name", required=True, max_length=100)
            phone = validate_mobile(request.form.get("supplier_phone", ""), "Supplier mobile")
            invoice_ref = request.form.get("supplier_invoice_no", "").strip()
            if len(invoice_ref) > 60:
                raise ValueError("Supplier invoice reference must be 60 characters or fewer.")
            purchase_date = validate_iso_date(request.form.get("purchase_date") or purchase["purchase_date"], "Purchase date")
            supplier_gstin = validate_gstin(request.form.get("supplier_gstin", ""))
            supplier_state = validate_indian_state(request.form.get("supplier_state", ""), "Supplier state")
            notes = request.form.get("notes", "").strip()[:500]
            pur_gsts = request.form.getlist("purchase_gst_rate")
            pur_hsns = request.form.getlist("purchase_hsn")
            shop_state = get_setting("shop_state", "Karnataka").strip() or "Karnataka"
            eff_supplier_state = supplier_state or shop_state
            line_inputs = []
            for idx_r, (part_id, qty, rate) in enumerate(rows):
                raw_pgst = pur_gsts[idx_r] if idx_r < len(pur_gsts) else "0"
                pgst = validate_gst_rate(raw_pgst, "Taxable")
                phsn = validate_hsn_code(pur_hsns[idx_r] if idx_r < len(pur_hsns) else "")
                line_inputs.append({"part_id": part_id, "qty": qty, "rate": rate, "gst_rate": pgst, "hsn_code": phsn, "tax_classification": "Taxable"})
            ptax = calculate_invoice_taxes(
                line_inputs,
                is_gst_bill=any(ln["gst_rate"] > 0 for ln in line_inputs),
                price_basis="exclusive",
                shop_state=shop_state,
                place_of_supply=eff_supplier_state,
                discount_mode="amount",
                discount_value=0,
                advance=0,
            )
            subtotal = ptax["subtotal"]
            purchase_no = purchase["purchase_no"]

            with db_conn() as conn:
                old_items = conn.execute("SELECT * FROM purchase_items WHERE purchase_id=? ORDER BY id", (purchase_id,)).fetchall()
                # 1. Reverse original received quantities
                for old in old_items:
                    part = conn.execute("SELECT * FROM parts WHERE id=?", (old["part_id"],)).fetchone()
                    if not part:
                        raise ValueError("A part from the original purchase no longer exists.")
                    before = float(part["qty"])
                    after = round(before - float(old["qty"]), 3)
                    conn.execute("UPDATE parts SET qty=?, updated_at=? WHERE id=?", (after, now_text(), old["part_id"]))
                    record_stock_movement(
                        conn, old["part_id"], "PURCHASE_REVERSAL", purchase_no,
                        -float(old["qty"]), before, after,
                        f"Reversed for edit of {purchase_no}", purchase_date,
                    )

                # 2. Apply edited purchased quantities
                conn.execute("DELETE FROM purchase_items WHERE purchase_id=?", (purchase_id,))
                touched_part_ids = {old["part_id"] for old in old_items}
                for ln in ptax["lines"]:
                    part_id, qty, rate = ln["part_id"], ln["qty"], ln["rate"]
                    part = conn.execute("SELECT * FROM parts WHERE id=?", (part_id,)).fetchone()
                    if not part:
                        raise ValueError("A selected part no longer exists. Refresh and try again.")
                    before = float(part["qty"])
                    after = round(before + qty, 3)
                    conn.execute(
                        "INSERT INTO purchase_items(purchase_id,part_id,part_no_snapshot,part_name_snapshot,qty,rate,amount,gst_rate,hsn_code,tax_classification,purchase_gst_rate,purchase_hsn,taxable_value,cgst_amount,sgst_amount,igst_amount,line_total) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            purchase_id, part_id, part["part_no"], part["name"], qty, rate, ln["gross_amount"],
                            float(part["gst_rate"] or 0), part["hsn_code"] or "", part["tax_classification"] or "Taxable",
                            ln["gst_rate"], ln["hsn_code"] or (part["hsn_code"] or ""),
                            ln["taxable_value"], ln["cgst_amount"], ln["sgst_amount"], ln["igst_amount"], ln["line_total"],
                        ),
                    )
                    conn.execute("UPDATE parts SET qty=?,purchase_price=?,updated_at=? WHERE id=?", (after, rate, now_text(), part_id))
                    record_stock_movement(conn, part_id, "PURCHASE", purchase_no, qty, before, after, f"Updated purchase {purchase_no}", purchase_date)
                    touched_part_ids.add(part_id)

                # 3. Ensure no affected part ends up with negative inventory
                for pid in touched_part_ids:
                    p_row = conn.execute("SELECT name, qty FROM parts WHERE id=?", (pid,)).fetchone()
                    if p_row and float(p_row["qty"]) < 0:
                        raise ValueError(f"Cannot reduce purchase for {p_row['name']}: resulting stock would be negative ({p_row['qty']:g}).")

                old_snapshot = {
                    "supplier_name": purchase["supplier_name"],
                    "supplier_phone": purchase["supplier_phone"],
                    "supplier_invoice_no": purchase["supplier_invoice_no"],
                    "supplier_gstin": purchase["supplier_gstin"] or "",
                    "supplier_state": purchase["supplier_state"] or "",
                    "purchase_date": purchase["purchase_date"],
                    "notes": purchase["notes"],
                    "items": [{"name": it["part_name_snapshot"], "qty": float(it["qty"]), "rate": float(it["rate"]), "amount": float(it["amount"])} for it in old_items],
                    "subtotal": float(purchase["subtotal"]),
                    "tax_total": float(purchase["tax_total"] or 0),
                    "grand_total": float(purchase["grand_total"] or purchase["subtotal"]),
                }
                loc = extract_storage_location(request.form)
                conn.execute(
                    "UPDATE purchases SET purchase_date=?,supplier_name=?,supplier_phone=?,supplier_invoice_no=?,supplier_gstin=?,supplier_state=?,subtotal=?,taxable_total=?,cgst_total=?,sgst_total=?,igst_total=?,tax_total=?,grand_total=?,notes=?,storage_store=?,storage_rack=?,storage_shelf=?,storage_row=?,storage_col=?,storage_bin=?,updated_at=? WHERE id=?",
                    (purchase_date, supplier, phone, invoice_ref, supplier_gstin, supplier_state, subtotal, ptax["taxable_total"], ptax["cgst_total"], ptax["sgst_total"], ptax["igst_total"], ptax["tax_total"], ptax["total"], notes, loc["storage_store"], loc["storage_rack"], loc["storage_shelf"], loc["storage_row"], loc["storage_col"], loc["storage_bin"], now_text(), purchase_id),
                )
                new_items = conn.execute("SELECT * FROM purchase_items WHERE purchase_id=? ORDER BY id", (purchase_id,)).fetchall()
                new_snapshot = {
                    "supplier_name": supplier,
                    "supplier_phone": phone,
                    "supplier_invoice_no": invoice_ref,
                    "supplier_gstin": supplier_gstin,
                    "supplier_state": supplier_state,
                    "purchase_date": purchase_date,
                    "notes": notes,
                    "items": [{"name": it["part_name_snapshot"], "qty": float(it["qty"]), "rate": float(it["rate"]), "amount": float(it["amount"])} for it in new_items],
                    "subtotal": subtotal,
                    "tax_total": ptax["tax_total"],
                    "grand_total": ptax["total"],
                }
                prev_rev = get_revision_count(conn, "purchase", purchase_id)
                new_rev = record_revision(conn, "purchase", purchase_id, purchase_no, old_snapshot, new_snapshot, float(purchase["grand_total"] or purchase["subtotal"]), ptax["total"])

            if new_rev > prev_rev:
                flash("Purchase updated successfully.", "success")
            else:
                flash("No changes detected. Purchase remains unchanged.", "info")
            return redirect(url_for("tyre_purchase_edit" if is_tyre else "purchase_edit", purchase_id=purchase_id))
        except (ValueError, sqlite3.Error) as exc:
            errs = coerce_validation_errors(exc, "Purchase Edit")
            pur_restored, items_restored = restore_purchase_form(request.form, purchase)
            tmpl = "tyre_purchase_form.html" if is_tyre else "purchase_form.html"
            return render_template(tmpl, parts=parts, purchase=pur_restored, purchase_items=items_restored, revisions=revisions, form_errors=errs), 422
    tmpl = "tyre_purchase_form.html" if is_tyre else "purchase_form.html"
    return render_template(tmpl, parts=parts, purchase=purchase, purchase_items=purchase_items, revisions=revisions)


@app.route("/purchases/<int:purchase_id>/edit", methods=["GET", "POST"])
def purchase_edit(purchase_id: int):
    return _purchase_edit_impl(purchase_id)


@app.route("/tyres/purchases/<int:purchase_id>/edit", methods=["GET", "POST"])
def tyre_purchase_edit(purchase_id: int):
    return _purchase_edit_impl(purchase_id, channel="tyre")


@app.get("/sales")
def sales_list():
    with db_conn() as conn:
        rows = conn.execute("SELECT * FROM sales WHERE COALESCE(is_preview,0)=0 ORDER BY sale_date DESC,id DESC LIMIT 100").fetchall()
    return render_template("sales.html", sales=rows)


def _sale_new_impl(channel: str = "general"):
    is_tyre = channel == "tyre"
    with db_conn() as conn:
        if is_tyre:
            parts = conn.execute(
                "SELECT p.*, tp.manufacturer, tp.model, tp.tyre_size, tp.tube_type, tp.position "
                "FROM parts p LEFT JOIN tyre_profiles tp ON tp.part_id=p.id "
                "WHERE p.item_kind='tyre' AND p.qty>0 ORDER BY p.brand, p.name"
            ).fetchall()
        else:
            parts = conn.execute("SELECT * FROM parts WHERE qty>0 ORDER BY item_kind, name").fetchall()
    if request.method == "POST":
        try:
            rows = parse_part_rows(request.form)
            customer_name = validate_person_name(request.form.get("customer_name", ""), "Customer name")
            customer_phone = validate_mobile(request.form.get("customer_phone", ""), "Customer mobile")
            customer_address = request.form.get("customer_address", "").strip()[:300]
            advance = amount_value(request.form.get("advance"), "Advance")
            sale_date = validate_iso_date(request.form.get("sale_date", ""), "Invoice date", default_today=True)
            payment_mode = validate_payment_mode(request.form.get("payment_mode", "Cash"))
            notes = request.form.get("notes", "").strip()[:500]
            if any(r <= 0 for _, _, r in rows):
                raise ValueError("Selling rate must be greater than ₹0.")
            tax_params = _extract_discount_and_gst_params(request.form, default_is_gst=False)
            invoice_no = next_number(
                "PREVIEW-SAL" if (is_dev_testing_mode() and tax_params["document_type"] in ("Non-GST Test Invoice", "GST Tax Invoice Test Preview")) else "SAL",
                "sales",
                "invoice_no",
            )
            whatsapp_consent = request.form.get("whatsapp_consent") == "1"
            with db_conn() as conn:
                raw_pids = [i for i, pid in enumerate(request.form.getlist("part_id")) if str(pid).strip()]
                line_inputs = []
                for idx_r, (part_id, qty, rate) in enumerate(rows):
                    form_row_idx = raw_pids[idx_r] if idx_r < len(raw_pids) else idx_r
                    part = conn.execute("SELECT * FROM parts WHERE id=?", (part_id,)).fetchone()
                    if not part:
                        raise FormValidationError("A selected part no longer exists. Refresh and try again.", field="part_id", section="Items", row_index=idx_r, row_group="part")
                    before = float(part["qty"])
                    if qty > before:
                        raise FormValidationError(f"Only {before:g} {part['unit']} are available. You entered {qty:g}.", field="qty", section="Items", row_index=idx_r, row_group="part")
                    p_basis = (part["selling_price_basis"] or "inherit").strip().lower()
                    eff_tc, line_treat, line_reason = _resolve_line_tax_treatment(
                        part["tax_classification"] or "Taxable", request.form, form_row_idx, row_group="part", section="Items"
                    )
                    line_inputs.append({
                        "part": part,
                        "part_id": part_id,
                        "row_index": idx_r,
                        "row_field": "part_id",
                        "qty": qty,
                        "rate": rate,
                        "gst_rate": float(part["gst_rate"] or 0),
                        "hsn_code": part["hsn_code"] or "",
                        "tax_classification": eff_tc,
                        "line_tax_treatment": line_treat,
                        "line_tax_reason": line_reason,
                        "tax_config_status": part["tax_config_status"] or "Configured",
                        "price_basis": "" if p_basis == "inherit" else p_basis,
                    })
                if tax_params["strict_doc_check"]:
                    doc_type, eff_is_gst = validate_document_type_eligibility(tax_params["document_type"], line_inputs)
                else:
                    doc_type, eff_is_gst = tax_params["document_type"], tax_params["is_gst_bill"]
                    if eff_is_gst:
                        validate_document_type_eligibility("GST Tax Invoice", line_inputs)
                tax_res = calculate_invoice_taxes(
                    line_inputs,
                    is_gst_bill=eff_is_gst,
                    price_basis=tax_params["price_basis"],
                    shop_state=tax_params["shop_state"],
                    place_of_supply=tax_params["place_of_supply"],
                    discount_mode=tax_params["discount_mode"],
                    discount_value=tax_params["discount_value"],
                    advance=advance,
                )
                qr_sel = resolve_invoice_qr_selection(conn, request.form, "Tyre Sales" if is_tyre else "Spare Parts Sales", payment_mode)
                customer_id = find_or_create_customer(customer_name, customer_phone, customer_address, conn, whatsapp_consent=whatsapp_consent if "whatsapp_consent" in request.form else None, gstin=tax_params["customer_gstin"])
                if not tax_params["customer_gstin"] and customer_id:
                    cust_gst_row = conn.execute("SELECT gstin FROM customers WHERE id=?", (customer_id,)).fetchone()
                    if cust_gst_row and (cust_gst_row["gstin"] or "").strip():
                        tax_params["customer_gstin"] = cust_gst_row["gstin"].strip().upper()
                        tax_params["supply_type"] = "B2B"
                is_prev_flag = 1 if (doc_type in ("Non-GST Test Invoice", "GST Tax Invoice Test Preview") or invoice_no.startswith(("PREVIEW-", "TEST-"))) else 0
                cur = conn.execute(
                    "INSERT INTO sales(invoice_no,sale_date,customer_id,customer_name,customer_phone,customer_address,"
                    "subtotal,discount,advance,total,payment_mode,sale_channel,notes,"
                    "is_gst_bill,gst_price_basis,shop_state,place_of_supply,discount_mode,discount_value,"
                    "taxable_total,cgst_total,sgst_total,igst_total,tax_total,"
                    "document_type,seller_gstin,customer_gstin,customer_state,delivery_address,supply_type,reverse_charge,is_preview,"
                    "qr_profile_id,qr_display_name_snapshot,qr_account_holder_snapshot,qr_upi_id_snapshot,qr_category_snapshot,qr_image_filename_snapshot,qr_selected_at,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        invoice_no, sale_date, customer_id, customer_name, customer_phone, customer_address,
                        tax_res["subtotal"], tax_res["discount_amount"], tax_res["advance"], tax_res["total"],
                        payment_mode, channel, notes,
                        tax_res["is_gst_bill"], tax_res["gst_price_basis"], tax_res["shop_state"], tax_res["place_of_supply"],
                        tax_res["discount_mode"], tax_res["discount_value"],
                        tax_res["taxable_total"], tax_res["cgst_total"], tax_res["sgst_total"], tax_res["igst_total"], tax_res["tax_total"],
                        doc_type, tax_params["seller_gstin"], tax_params["customer_gstin"], tax_params["customer_state"],
                        tax_params["delivery_address"], tax_params["supply_type"], tax_params["reverse_charge"], is_prev_flag,
                        qr_sel["qr_profile_id"], qr_sel["qr_display_name_snapshot"], qr_sel["qr_account_holder_snapshot"],
                        qr_sel["qr_upi_id_snapshot"], qr_sel["qr_category_snapshot"], qr_sel["qr_image_filename_snapshot"], qr_sel["qr_selected_at"],
                        now_text(),
                    ),
                )
                sale_id = int(cur.lastrowid)
                for ln in tax_res["lines"]:
                    part = ln["part"]
                    part_id = ln["part_id"]
                    qty = ln["qty"]
                    rate = ln["rate"]
                    before = float(part["qty"])
                    after = round(before - qty, 3)
                    conn.execute(
                        "INSERT INTO sale_items(sale_id,part_id,part_no_snapshot,part_name_snapshot,qty,rate,amount,"
                        "gst_rate,hsn_code,tax_classification,line_tax_treatment,line_tax_reason,discount_alloc,taxable_value,cgst_amount,sgst_amount,igst_amount,line_total,price_basis,unit_snapshot) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            sale_id, part_id, part["part_no"], part["name"], qty, rate, ln["gross_amount"],
                            ln["gst_rate"], ln["hsn_code"], ln["tax_classification"],
                            ln.get("line_tax_treatment", ""), ln.get("line_tax_reason", ""),
                            ln["discount_alloc"], ln["taxable_value"], ln["cgst_amount"], ln["sgst_amount"], ln["igst_amount"], ln["line_total"],
                            ln.get("price_basis", tax_params["price_basis"]), part["unit"] or "pcs",
                        ),
                    )
                    conn.execute("UPDATE parts SET qty=?,updated_at=? WHERE id=?", (after, now_text(), part_id))
                    record_stock_movement(conn, part_id, "SALE", invoice_no, -qty, before, after, "Sold to customer", sale_date)
                bill = conn.execute("SELECT * FROM sales WHERE id=?", (sale_id,)).fetchone()
                items = conn.execute(
            "SELECT si.*, COALESCE(p.unit, 'pcs') AS unit FROM sale_items si "
            "LEFT JOIN parts p ON p.id=si.part_id WHERE si.sale_id=? ORDER BY si.id",
            (sale_id,),
        ).fetchall()
            ensure_invoice_pdf("sales", bill, items, revision_count=0)
            flash(f"Sales invoice {invoice_no} created. Stock deducted automatically.", "success")
            if get_setting("whatsapp_auto_send", "0") == "1" and whatsapp_consent and customer_phone:
                wa_res = attempt_whatsapp_delivery(
                    "sales", sale_id,
                    include_balance_due=get_setting("whatsapp_include_balance_default", "0") == "1",
                    use_template=bool(get_setting("whatsapp_template_name", "").strip()),
                )
                if wa_res.get("ok"):
                    flash("WhatsApp PDF invoice sent via Business Cloud API.", "success")
                elif wa_res.get("status") == "Not configured":
                    flash("WhatsApp auto-send is enabled, but API credentials are not configured yet.", "info")
                else:
                    flash(f"Invoice saved, but WhatsApp PDF delivery failed: {wa_res.get('error')}", "error")
            return redirect(url_for("sales_invoice", sale_id=sale_id))
        except (ValueError, sqlite3.Error) as exc:
            errs = coerce_validation_errors(exc, "Sales Billing")
            bill_restored, items_restored = restore_sale_form(request.form)
            with db_conn() as conn:
                qr_ctx = get_qr_profiles_for_billing(conn, "Tyre Sales" if is_tyre else "Spare Parts Sales")
            tmpl = "tyre_sale_form.html" if is_tyre else "sale_form.html"
            return render_template(tmpl, parts=parts, bill=bill_restored, bill_items=items_restored, revisions=[], form_errors=errs, **qr_ctx), 422
    with db_conn() as conn:
        qr_ctx = get_qr_profiles_for_billing(conn, "Tyre Sales" if is_tyre else "Spare Parts Sales")
    tmpl = "tyre_sale_form.html" if is_tyre else "sale_form.html"
    return render_template(tmpl, parts=parts, bill=None, bill_items=[], revisions=[], **qr_ctx)


@app.route("/sales/<int:sale_id>/edit", methods=["GET", "POST"])
def sale_edit(sale_id: int):
    return _sale_edit_impl(sale_id)


@app.route("/tyres/sales/<int:sale_id>/edit", methods=["GET", "POST"])
def tyre_sale_edit(sale_id: int):
    return _sale_edit_impl(sale_id, channel="tyre")


@app.route("/sales/new", methods=["GET", "POST"])
def sale_new():
    return _sale_new_impl("general")


@app.route("/tyres/sales/new", methods=["GET", "POST"])
def tyre_sale_new():
    return _sale_new_impl("tyre")


def _sale_edit_impl(sale_id: int, channel: str | None = None):
    with db_conn() as conn:
        bill = conn.execute("SELECT * FROM sales WHERE id=?", (sale_id,)).fetchone()
        if not bill:
            abort(404)
        effective_channel = channel or (bill["sale_channel"] or "general")
        is_tyre = effective_channel == "tyre"
        bill_items = conn.execute("SELECT * FROM sale_items WHERE sale_id=? ORDER BY id", (sale_id,)).fetchall()
        existing_ids = {int(it["part_id"]) for it in bill_items}
        if is_tyre:
            all_parts = conn.execute(
                "SELECT p.*, tp.manufacturer, tp.model, tp.tyre_size, tp.tube_type, tp.position "
                "FROM parts p LEFT JOIN tyre_profiles tp ON tp.part_id=p.id "
                "WHERE p.item_kind='tyre' OR p.id IN ({}) ORDER BY p.brand, p.name".format(
                    ",".join("?" for _ in existing_ids) if existing_ids else "-1"
                ),
                tuple(existing_ids),
            ).fetchall()
        else:
            all_parts = conn.execute("SELECT * FROM parts ORDER BY item_kind, name").fetchall()
        parts = [p for p in all_parts if float(p["qty"]) > 0 or int(p["id"]) in existing_ids]
        revisions = get_revisions(conn, "sales", sale_id)

    qty_by_part: dict[int, float] = {}
    for it in bill_items:
        pid = int(it["part_id"])
        qty_by_part[pid] = qty_by_part.get(pid, 0.0) + float(it["qty"])

    if request.method == "POST":
        try:
            rows = parse_part_rows(request.form)
            customer_name = validate_person_name(request.form.get("customer_name", ""), "Customer name")
            customer_phone = validate_mobile(request.form.get("customer_phone", ""), "Customer mobile")
            customer_address = request.form.get("customer_address", "").strip()[:300]
            advance = amount_value(request.form.get("advance"), "Advance")
            sale_date = validate_iso_date(request.form.get("sale_date") or bill["sale_date"], "Invoice date")
            payment_mode = validate_payment_mode(request.form.get("payment_mode", "Cash"))
            notes = request.form.get("notes", "").strip()[:500]
            if any(r <= 0 for _, _, r in rows):
                raise ValueError("Selling rate must be greater than ₹0.")
            tax_params = _extract_discount_and_gst_params(
                request.form,
                default_is_gst=bool(bill["is_gst_bill"]),
                default_basis=bill["gst_price_basis"] or None,
                default_pos=bill["place_of_supply"] or None,
            )
            invoice_no = bill["invoice_no"]

            with db_conn() as conn:
                old_items = conn.execute("SELECT * FROM sale_items WHERE sale_id=? ORDER BY id", (sale_id,)).fetchall()
                old_gst_by_part = {int(it["part_id"]): (float(it["gst_rate"] or 0), it["hsn_code"] or "", it["tax_classification"] or "Taxable") for it in old_items}
                # 1. Reverse original stock impact
                for old in old_items:
                    part = conn.execute("SELECT * FROM parts WHERE id=?", (old["part_id"],)).fetchone()
                    if not part:
                        raise ValueError("A part from the original invoice no longer exists.")
                    before = float(part["qty"])
                    restored = round(before + float(old["qty"]), 3)
                    conn.execute("UPDATE parts SET qty=?, updated_at=? WHERE id=?", (restored, now_text(), old["part_id"]))
                    record_stock_movement(
                        conn, old["part_id"], "SALE_REVERSAL", invoice_no,
                        float(old["qty"]), before, restored,
                        f"Reversed for edit of {invoice_no}", sale_date,
                    )

                # 2. Validate and calculate tax lines
                line_inputs = []
                for idx_r, (part_id, qty, rate) in enumerate(rows):
                    part = conn.execute("SELECT * FROM parts WHERE id=?", (part_id,)).fetchone()
                    if not part:
                        raise ValueError("A selected part no longer exists. Refresh and try again.")
                    before = float(part["qty"])
                    if qty > before:
                        raise ValueError(f"Insufficient stock for {part['name']}. Available: {before:g} {part['unit']}.")
                    # Preserve historical item GST rate if part was already on this invoice
                    if part_id in old_gst_by_part:
                        item_gst, item_hsn, item_tc = old_gst_by_part[part_id]
                        item_cfg_status = "Configured"
                    else:
                        item_gst = float(part["gst_rate"] or 0)
                        item_hsn = part["hsn_code"] or ""
                        item_tc = part["tax_classification"] or "Taxable"
                        item_cfg_status = part["tax_config_status"] or "Configured"
                    master_tc = part["tax_classification"] or "Taxable"
                    if master_tc == SELECTABLE_TAX_CLASSIFICATION:
                        item_tc, line_treat, line_reason = _resolve_line_tax_treatment(
                            master_tc, request.form, idx_r, row_group="part", section="Items"
                        )
                    else:
                        line_treat, line_reason = "", ""
                    p_basis = (part["selling_price_basis"] or "inherit").strip().lower()
                    line_inputs.append({
                        "part": part,
                        "part_id": part_id,
                        "qty": qty,
                        "rate": rate,
                        "gst_rate": item_gst,
                        "hsn_code": item_hsn,
                        "tax_classification": item_tc,
                        "line_tax_treatment": line_treat,
                        "line_tax_reason": line_reason,
                        "tax_config_status": item_cfg_status,
                        "price_basis": "" if p_basis == "inherit" else p_basis,
                    })
                if tax_params["strict_doc_check"]:
                    doc_type, eff_is_gst = validate_document_type_eligibility(tax_params["document_type"], line_inputs)
                else:
                    doc_type, eff_is_gst = tax_params["document_type"], tax_params["is_gst_bill"]
                    if eff_is_gst:
                        validate_document_type_eligibility("GST Tax Invoice", line_inputs)
                tax_res = calculate_invoice_taxes(
                    line_inputs,
                    is_gst_bill=eff_is_gst,
                    price_basis=tax_params["price_basis"],
                    shop_state=tax_params["shop_state"],
                    place_of_supply=tax_params["place_of_supply"],
                    discount_mode=tax_params["discount_mode"],
                    discount_value=tax_params["discount_value"],
                    advance=advance,
                )

                conn.execute("DELETE FROM sale_items WHERE sale_id=?", (sale_id,))
                for ln in tax_res["lines"]:
                    part = ln["part"]
                    part_id = ln["part_id"]
                    qty = ln["qty"]
                    rate = ln["rate"]
                    cur_part = conn.execute("SELECT qty FROM parts WHERE id=?", (part_id,)).fetchone()
                    before = float(cur_part["qty"])
                    if qty > before:
                        raise ValueError(f"Insufficient stock for {part['name']}. Available: {before:g} {part['unit']}.")
                    after = round(before - qty, 3)
                    conn.execute(
                        "INSERT INTO sale_items(sale_id,part_id,part_no_snapshot,part_name_snapshot,qty,rate,amount,"
                        "gst_rate,hsn_code,tax_classification,line_tax_treatment,line_tax_reason,discount_alloc,taxable_value,cgst_amount,sgst_amount,igst_amount,line_total,price_basis,unit_snapshot) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            sale_id, part_id, part["part_no"], part["name"], qty, rate, ln["gross_amount"],
                            ln["gst_rate"], ln["hsn_code"], ln["tax_classification"],
                            ln.get("line_tax_treatment", ""), ln.get("line_tax_reason", ""),
                            ln["discount_alloc"], ln["taxable_value"], ln["cgst_amount"], ln["sgst_amount"], ln["igst_amount"], ln["line_total"],
                            ln.get("price_basis", tax_params["price_basis"]), part["unit"] or "pcs",
                        ),
                    )
                    conn.execute("UPDATE parts SET qty=?, updated_at=? WHERE id=?", (after, now_text(), part_id))
                    record_stock_movement(conn, part_id, "SALE", invoice_no, -qty, before, after, f"Updated sales invoice {invoice_no}", sale_date)

                qr_sel = resolve_invoice_qr_selection(conn, request.form, "Tyre Sales" if is_tyre else "Spare Parts Sales", payment_mode, existing_bill=bill)
                customer_id = find_or_create_customer(customer_name, customer_phone, customer_address, conn, gstin=tax_params["customer_gstin"])
                old_snapshot = {
                    "customer_name": bill["customer_name"],
                    "customer_phone": bill["customer_phone"],
                    "customer_address": bill["customer_address"],
                    "sale_date": bill["sale_date"],
                    "payment_mode": bill["payment_mode"],
                    "document_type": bill["document_type"] or "Non-GST Invoice",
                    "place_of_supply": bill["place_of_supply"] or "",
                    "gst_price_basis": bill["gst_price_basis"] or "exclusive",
                    "discount_mode": bill["discount_mode"] or "amount",
                    "discount_value": float(bill["discount_value"] or bill["discount"] or 0),
                    "discount": float(bill["discount"]),
                    "tax_total": float(bill["tax_total"] or 0),
                    "advance": float(bill["advance"]),
                    "notes": bill["notes"],
                    "qr_profile": bill["qr_display_name_snapshot"] or "None",
                    "items": [{"name": it["part_name_snapshot"], "qty": float(it["qty"]), "rate": float(it["rate"]), "amount": float(it["amount"])} for it in old_items],
                    "total": float(bill["total"]),
                }
                conn.execute(
                    "UPDATE sales SET sale_date=?,customer_id=?,customer_name=?,customer_phone=?,customer_address=?,"
                    "subtotal=?,discount=?,advance=?,total=?,payment_mode=?,notes=?,"
                    "is_gst_bill=?,gst_price_basis=?,shop_state=?,place_of_supply=?,discount_mode=?,discount_value=?,"
                    "taxable_total=?,cgst_total=?,sgst_total=?,igst_total=?,tax_total=?,"
                    "document_type=?,seller_gstin=?,customer_gstin=?,customer_state=?,delivery_address=?,supply_type=?,reverse_charge=?,"
                    "qr_profile_id=?,qr_display_name_snapshot=?,qr_account_holder_snapshot=?,qr_upi_id_snapshot=?,qr_category_snapshot=?,qr_image_filename_snapshot=?,qr_selected_at=?,updated_at=? WHERE id=?",
                    (
                        sale_date, customer_id, customer_name, customer_phone, customer_address,
                        tax_res["subtotal"], tax_res["discount_amount"], tax_res["advance"], tax_res["total"],
                        payment_mode, notes,
                        tax_res["is_gst_bill"], tax_res["gst_price_basis"], tax_res["shop_state"], tax_res["place_of_supply"],
                        tax_res["discount_mode"], tax_res["discount_value"],
                        tax_res["taxable_total"], tax_res["cgst_total"], tax_res["sgst_total"], tax_res["igst_total"], tax_res["tax_total"],
                        doc_type, tax_params["seller_gstin"], tax_params["customer_gstin"], tax_params["customer_state"],
                        tax_params["delivery_address"], tax_params["supply_type"], tax_params["reverse_charge"],
                        qr_sel["qr_profile_id"], qr_sel["qr_display_name_snapshot"], qr_sel["qr_account_holder_snapshot"],
                        qr_sel["qr_upi_id_snapshot"], qr_sel["qr_category_snapshot"], qr_sel["qr_image_filename_snapshot"], qr_sel["qr_selected_at"],
                        now_text(), sale_id,
                    ),
                )
                updated_bill = conn.execute("SELECT * FROM sales WHERE id=?", (sale_id,)).fetchone()
                updated_items = conn.execute("SELECT * FROM sale_items WHERE sale_id=? ORDER BY id", (sale_id,)).fetchall()
                new_snapshot = {
                    "customer_name": customer_name,
                    "customer_phone": customer_phone,
                    "customer_address": customer_address,
                    "sale_date": sale_date,
                    "payment_mode": payment_mode,
                    "document_type": doc_type,
                    "place_of_supply": tax_res["place_of_supply"],
                    "gst_price_basis": tax_res["gst_price_basis"],
                    "discount_mode": tax_res["discount_mode"],
                    "discount_value": tax_res["discount_value"],
                    "discount": tax_res["discount_amount"],
                    "tax_total": tax_res["tax_total"],
                    "advance": tax_res["advance"],
                    "notes": notes,
                    "qr_profile": qr_sel["qr_display_name_snapshot"] or "None",
                    "items": [{"name": it["part_name_snapshot"], "qty": float(it["qty"]), "rate": float(it["rate"]), "amount": float(it["amount"])} for it in updated_items],
                    "total": tax_res["total"],
                }
                prev_rev = get_revision_count(conn, "sales", sale_id)
                rev_no = record_revision(conn, "sales", sale_id, invoice_no, old_snapshot, new_snapshot, float(bill["total"]), tax_res["total"])

            ensure_invoice_pdf("sales", updated_bill, updated_items, revision_count=rev_no)
            if rev_no > prev_rev:
                flash("Invoice updated successfully. PDF regenerated successfully.", "success")
            else:
                flash("No changes detected. Invoice remains unchanged.", "info")
            return redirect(url_for("sales_invoice", sale_id=sale_id))
        except (ValueError, sqlite3.Error) as exc:
            errs = coerce_validation_errors(exc, "Edit Sales Invoice")
            bill_restored, items_restored = restore_sale_form(request.form, bill)
            with db_conn() as conn:
                qr_ctx = get_qr_profiles_for_billing(conn, "Tyre Sales" if is_tyre else "Spare Parts Sales")
            tmpl = "tyre_sale_form.html" if is_tyre else "sale_form.html"
            return render_template(tmpl, parts=parts, bill=bill_restored, bill_items=items_restored, qty_by_part=qty_by_part, revisions=revisions, form_errors=errs, **qr_ctx), 422
    with db_conn() as conn:
        qr_ctx = get_qr_profiles_for_billing(conn, "Tyre Sales" if is_tyre else "Spare Parts Sales")
    tmpl = "tyre_sale_form.html" if is_tyre else "sale_form.html"
    return render_template(tmpl, parts=parts, bill=bill, bill_items=bill_items, qty_by_part=qty_by_part, revisions=revisions, **qr_ctx)


@app.get("/sales/<int:sale_id>/invoice")
def sales_invoice(sale_id: int):
    with db_conn() as conn:
        bill = conn.execute("SELECT * FROM sales WHERE id=?", (sale_id,)).fetchone()
        if not bill:
            abort(404)
        items = conn.execute(
            "SELECT si.*, COALESCE(p.unit, 'pcs') AS unit FROM sale_items si "
            "LEFT JOIN parts p ON p.id=si.part_id WHERE si.sale_id=? ORDER BY si.id",
            (sale_id,),
        ).fetchall()
        revisions = get_revisions(conn, "sales", sale_id)
        rev_count = get_revision_count(conn, "sales", sale_id)
        wa_ctx = get_invoice_whatsapp_context(conn, "sales", bill)
    return render_template("invoice.html", bill=bill, items=items, kind="sales", revisions=revisions, rev_count=rev_count, **wa_ctx)


@app.get("/sales/<int:sale_id>/pdf")
def sales_pdf(sale_id: int):
    with db_conn() as conn:
        bill = conn.execute("SELECT * FROM sales WHERE id=?", (sale_id,)).fetchone()
        if not bill:
            abort(404)
        items = conn.execute(
            "SELECT si.*, COALESCE(p.unit, 'pcs') AS unit FROM sale_items si "
            "LEFT JOIN parts p ON p.id=si.part_id WHERE si.sale_id=? ORDER BY si.id",
            (sale_id,),
        ).fetchall()
        rev_count = get_revision_count(conn, "sales", sale_id)
    pdf_path = ensure_invoice_pdf("sales", bill, items, revision_count=rev_count)
    return send_file(pdf_path, as_attachment=True, download_name=invoice_pdf_filename(bill["invoice_no"], rev_count), mimetype="application/pdf")


@app.get("/services")
def services_list():
    with db_conn() as conn:
        rows = conn.execute("SELECT * FROM services WHERE COALESCE(is_preview,0)=0 ORDER BY service_date DESC,id DESC LIMIT 100").fetchall()
    return render_template("services.html", services=rows)


@app.route("/services/new", methods=["GET", "POST"])
def service_new():
    with db_conn() as conn:
        parts = conn.execute("SELECT * FROM parts WHERE qty>0 ORDER BY item_kind, name").fetchall()
    if request.method == "POST":
        try:
            part_rows = parse_part_rows(request.form, prefix="part_") if request.form.getlist("part_part_id") and any(request.form.getlist("part_part_id")) else []
            labour_names = request.form.getlist("labour_name")
            labour_amounts = request.form.getlist("labour_amount")
            labour_gsts = request.form.getlist("labour_gst_rate")
            labour_rows: list[tuple[str, float, float]] = []
            for idx_l, (name, amount) in enumerate(zip(labour_names, labour_amounts)):
                if name.strip():
                    clean_service_name = validate_label(name, "Service name", required=True, max_length=80)
                    value = amount_value(amount, "Service charge")
                    raw_lgst = labour_gsts[idx_l] if idx_l < len(labour_gsts) else "0"
                    lgst = validate_gst_rate(raw_lgst, "Taxable")
                    labour_rows.append((clean_service_name, value, lgst))
            if not part_rows and not labour_rows:
                raise ValueError("Add at least one spare part or service charge.")
            customer_name = validate_person_name(request.form.get("customer_name", ""), "Customer name", required=True)
            customer_phone = validate_mobile(request.form.get("customer_phone", ""), "Customer mobile")
            customer_address = request.form.get("customer_address", "").strip()[:300]
            vehicle_no = validate_vehicle_number(request.form.get("vehicle_no", ""), required=True)
            vehicle_model = validate_label(request.form.get("vehicle_model", ""), "Vehicle model", required=True, max_length=60)
            last_km = validate_kilometres(request.form.get("last_km", ""))
            advance = amount_value(request.form.get("advance"), "Advance")
            service_date = validate_iso_date(request.form.get("service_date", ""), "Service date", default_today=True)
            payment_mode = validate_payment_mode(request.form.get("payment_mode", "Cash"))
            tax_params = _extract_discount_and_gst_params(request.form, default_is_gst=False)
            invoice_no = next_number(
                "PREVIEW-SVC" if (is_dev_testing_mode() and tax_params["document_type"] in ("Non-GST Test Invoice", "GST Tax Invoice Test Preview")) else "INV",
                "services",
                "invoice_no",
            )
            job_card_no = next_number("JOB", "services", "job_card_no")
            whatsapp_consent = request.form.get("whatsapp_consent") == "1"
            with db_conn() as conn:
                raw_pids = [i for i, pid in enumerate(request.form.getlist("part_part_id")) if str(pid).strip()]
                line_inputs = []
                for idx_p, (part_id, qty, rate) in enumerate(part_rows):
                    form_row_idx = raw_pids[idx_p] if idx_p < len(raw_pids) else idx_p
                    part = conn.execute("SELECT * FROM parts WHERE id=?", (part_id,)).fetchone()
                    if not part:
                        raise FormValidationError("A selected part no longer exists. Refresh and try again.", field="part_part_id", section="Spare Parts & Tyres", row_index=idx_p, row_group="part")
                    before = float(part["qty"])
                    if qty > before:
                        raise FormValidationError(f"Only {before:g} {part['unit']} are available. You entered {qty:g}.", field="part_qty", section="Spare Parts & Tyres", row_index=idx_p, row_group="part")
                    p_basis = (part["selling_price_basis"] or "inherit").strip().lower()
                    eff_tc, line_treat, line_reason = _resolve_line_tax_treatment(
                        part["tax_classification"] or "Taxable", request.form, form_row_idx, row_group="part", section="Spare Parts & Tyres"
                    )
                    line_inputs.append({
                        "kind": "part",
                        "part": part,
                        "part_id": part_id,
                        "row_index": idx_p,
                        "row_field": "part_part_id",
                        "qty": qty,
                        "rate": rate,
                        "gst_rate": float(part["gst_rate"] or 0),
                        "hsn_code": part["hsn_code"] or "",
                        "tax_classification": eff_tc,
                        "line_tax_treatment": line_treat,
                        "line_tax_reason": line_reason,
                        "tax_config_status": part["tax_config_status"] or "Configured",
                        "price_basis": "" if p_basis == "inherit" else p_basis,
                    })
                for name, amount, lgst in labour_rows:
                    sc_row = conn.execute("SELECT sac_code, tax_classification FROM service_charges_master WHERE LOWER(service_name)=LOWER(?)", (name,)).fetchone()
                    line_inputs.append({
                        "kind": "labour",
                        "item_name": name,
                        "qty": 1,
                        "rate": amount,
                        "gst_rate": lgst,
                        "hsn_code": sc_row["sac_code"] if sc_row else "",
                        "tax_classification": sc_row["tax_classification"] if sc_row else "Taxable",
                        "tax_config_status": "Configured",
                    })
                if tax_params["strict_doc_check"]:
                    doc_type, eff_is_gst = validate_document_type_eligibility(tax_params["document_type"], line_inputs)
                else:
                    doc_type, eff_is_gst = tax_params["document_type"], tax_params["is_gst_bill"]
                    if eff_is_gst:
                        validate_document_type_eligibility("GST Tax Invoice", line_inputs)
                tax_res = calculate_invoice_taxes(
                    line_inputs,
                    is_gst_bill=eff_is_gst,
                    price_basis=tax_params["price_basis"],
                    shop_state=tax_params["shop_state"],
                    place_of_supply=tax_params["place_of_supply"],
                    discount_mode=tax_params["discount_mode"],
                    discount_value=tax_params["discount_value"],
                    advance=advance,
                )
                parts_cost = round(sum(ln["gross_amount"] for ln in tax_res["lines"] if ln["kind"] == "part"), 2)
                service_cost = round(sum(ln["gross_amount"] for ln in tax_res["lines"] if ln["kind"] == "labour"), 2)

                qr_sel = resolve_invoice_qr_selection(conn, request.form, "Service Bills", payment_mode)
                raw_jc_id = (request.form.get("job_card_id") or "").strip()
                linked_jc_id = int(raw_jc_id) if raw_jc_id.isdigit() else None
                if linked_jc_id is not None:
                    jc_row = conn.execute("SELECT id, job_card_number, linked_service_id, status FROM job_cards WHERE id=?", (linked_jc_id,)).fetchone()
                    if not jc_row:
                        raise ValueError("Linked Job Card no longer exists.")
                    if jc_row["linked_service_id"]:
                        raise ValueError(f"Job Card #{jc_row['job_card_number']} already has a linked service invoice.")
                customer_id = find_or_create_customer(customer_name, customer_phone, customer_address, conn, whatsapp_consent=whatsapp_consent if "whatsapp_consent" in request.form else None, gstin=tax_params["customer_gstin"])
                if not tax_params["customer_gstin"] and customer_id:
                    cust_gst_row = conn.execute("SELECT gstin FROM customers WHERE id=?", (customer_id,)).fetchone()
                    if cust_gst_row and (cust_gst_row["gstin"] or "").strip():
                        tax_params["customer_gstin"] = cust_gst_row["gstin"].strip().upper()
                        tax_params["supply_type"] = "B2B"
                is_prev_flag = 1 if (doc_type in ("Non-GST Test Invoice", "GST Tax Invoice Test Preview") or invoice_no.startswith(("PREVIEW-", "TEST-"))) else 0
                cur = conn.execute(
                    "INSERT INTO services(invoice_no,job_card_no,service_date,customer_id,customer_name,customer_phone,"
                    "vehicle_no,vehicle_model,last_km,parts_cost,service_cost,discount,advance,total,payment_mode,notes,"
                    "is_gst_bill,gst_price_basis,shop_state,place_of_supply,discount_mode,discount_value,"
                    "taxable_total,cgst_total,sgst_total,igst_total,tax_total,"
                    "document_type,seller_gstin,customer_gstin,customer_state,delivery_address,supply_type,reverse_charge,is_preview,"
                    "qr_profile_id,qr_display_name_snapshot,qr_account_holder_snapshot,qr_upi_id_snapshot,qr_category_snapshot,qr_image_filename_snapshot,qr_selected_at,job_card_id,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        invoice_no, job_card_no, service_date, customer_id, customer_name, customer_phone,
                        vehicle_no, vehicle_model, last_km, parts_cost, service_cost,
                        tax_res["discount_amount"], tax_res["advance"], tax_res["total"],
                        payment_mode, request.form.get("notes", "").strip()[:500],
                        tax_res["is_gst_bill"], tax_res["gst_price_basis"], tax_res["shop_state"], tax_res["place_of_supply"],
                        tax_res["discount_mode"], tax_res["discount_value"],
                        tax_res["taxable_total"], tax_res["cgst_total"], tax_res["sgst_total"], tax_res["igst_total"], tax_res["tax_total"],
                        doc_type, tax_params["seller_gstin"], tax_params["customer_gstin"], tax_params["customer_state"],
                        tax_params["delivery_address"], tax_params["supply_type"], tax_params["reverse_charge"], is_prev_flag,
                        qr_sel["qr_profile_id"], qr_sel["qr_display_name_snapshot"], qr_sel["qr_account_holder_snapshot"],
                        qr_sel["qr_upi_id_snapshot"], qr_sel["qr_category_snapshot"], qr_sel["qr_image_filename_snapshot"], qr_sel["qr_selected_at"],
                        linked_jc_id, now_text(),
                    ),
                )
                service_id = int(cur.lastrowid)
                if linked_jc_id is not None:
                    conn.execute(
                        "UPDATE job_cards SET linked_service_id=?, updated_at=? WHERE id=?",
                        (service_id, now_text(), linked_jc_id),
                    )
                    conn.execute(
                        "INSERT INTO job_card_activity_history(job_card_id,previous_status,new_status,changed_at,operator_name,remarks) VALUES(?,?,?,?,?,?)",
                        (linked_jc_id, jc_row["status"], jc_row["status"], now_text(), "Service Billing", f"Linked Service Invoice {invoice_no}"),
                    )
                for ln in tax_res["lines"]:
                    if ln["kind"] == "part":
                        part = ln["part"]
                        part_id = ln["part_id"]
                        qty = ln["qty"]
                        rate = ln["rate"]
                        before = float(part["qty"])
                        after = round(before - qty, 3)
                        conn.execute(
                            "INSERT INTO service_items(service_id,item_type,part_id,item_name,qty,rate,amount,"
                            "gst_rate,hsn_code,tax_classification,line_tax_treatment,line_tax_reason,discount_alloc,taxable_value,cgst_amount,sgst_amount,igst_amount,line_total) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                service_id, "part", part_id, part["name"], qty, rate, ln["gross_amount"],
                                ln["gst_rate"], ln["hsn_code"], ln["tax_classification"],
                                ln.get("line_tax_treatment", ""), ln.get("line_tax_reason", ""),
                                ln["discount_alloc"], ln["taxable_value"], ln["cgst_amount"], ln["sgst_amount"], ln["igst_amount"], ln["line_total"],
                            ),
                        )
                        conn.execute("UPDATE parts SET qty=?,updated_at=? WHERE id=?", (after, now_text(), part_id))
                        record_stock_movement(conn, part_id, "SERVICE", invoice_no, -qty, before, after, "Used in vehicle service", service_date)
                    else:
                        conn.execute(
                            "INSERT INTO service_items(service_id,item_type,part_id,item_name,qty,rate,amount,"
                            "gst_rate,hsn_code,tax_classification,discount_alloc,taxable_value,cgst_amount,sgst_amount,igst_amount,line_total) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                service_id, "labour", None, ln["item_name"], 1, ln["rate"], ln["gross_amount"],
                                ln["gst_rate"], ln.get("hsn_code", ""), ln.get("tax_classification", "Taxable"),
                                ln["discount_alloc"], ln["taxable_value"], ln["cgst_amount"], ln["sgst_amount"], ln["igst_amount"], ln["line_total"],
                            ),
                        )
                bill = conn.execute("SELECT * FROM services WHERE id=?", (service_id,)).fetchone()
                items = conn.execute(
                    "SELECT si.*, COALESCE(p.part_no, '') AS part_no FROM service_items si "
                    "LEFT JOIN parts p ON p.id=si.part_id WHERE si.service_id=? ORDER BY si.id",
                    (service_id,),
                ).fetchall()
            ensure_invoice_pdf("service", bill, items, revision_count=0)
            flash(f"Service invoice {invoice_no} created. Used parts have been deducted from stock.", "success")
            if get_setting("whatsapp_auto_send", "0") == "1" and whatsapp_consent and customer_phone:
                wa_res = attempt_whatsapp_delivery(
                    "service", service_id,
                    include_balance_due=get_setting("whatsapp_include_balance_default", "0") == "1",
                    use_template=bool(get_setting("whatsapp_template_name", "").strip()),
                )
                if wa_res.get("ok"):
                    flash("WhatsApp PDF invoice sent via Business Cloud API.", "success")
                elif wa_res.get("status") == "Not configured":
                    flash("WhatsApp auto-send is enabled, but API credentials are not configured yet.", "info")
                else:
                    flash(f"Invoice saved, but WhatsApp PDF delivery failed: {wa_res.get('error')}", "error")
            return redirect(url_for("service_invoice", service_id=service_id))
        except (ValueError, sqlite3.Error) as exc:
            errs = coerce_validation_errors(exc, "Service Billing")
            bill_restored, part_restored, labour_restored, addr_restored = restore_service_form(request.form)
            with db_conn() as conn:
                service_charges_master = conn.execute("SELECT * FROM service_charges_master WHERE is_active=1 ORDER BY service_name").fetchall()
                qr_ctx = get_qr_profiles_for_billing(conn, "Service Bills")
                raw_jc_id = (request.form.get("job_card_id") or request.args.get("job_card_id") or "").strip()
                source_jc = conn.execute("SELECT * FROM job_cards WHERE id=?", (int(raw_jc_id),)).fetchone() if raw_jc_id.isdigit() else None
            return render_template(
                "service_form.html",
                parts=parts,
                bill=bill_restored,
                part_items=part_restored,
                labour_items=labour_restored,
                customer_address=addr_restored,
                revisions=[],
                source_jc=source_jc,
                jc_std_jobs=[],
                jc_add_jobs=[],
                jc_unconfigured_jobs=[],
                service_charges_master=service_charges_master,
                form_errors=errs,
                **qr_ctx,
            ), 422
    with db_conn() as conn:
        service_charges_master = conn.execute("SELECT * FROM service_charges_master WHERE is_active=1 ORDER BY service_name").fetchall()
        qr_ctx = get_qr_profiles_for_billing(conn, "Service Bills")
        source_jc = None
        jc_std_jobs = []
        jc_add_jobs = []
        pre_labour_items = []
        jc_unconfigured_jobs = []
        raw_jc_id = request.args.get("job_card_id", "").strip()
        if raw_jc_id.isdigit():
            source_jc = conn.execute("SELECT * FROM job_cards WHERE id=?", (int(raw_jc_id),)).fetchone()
            if source_jc:
                if source_jc["linked_service_id"]:
                    flash(f"Job Card #{source_jc['job_card_number']} already has a linked service invoice.", "info")
                    return redirect(url_for("service_invoice", service_id=source_jc["linked_service_id"]))
                jc_std_jobs = conn.execute(
                    "SELECT * FROM job_card_standard_jobs WHERE job_card_id=? ORDER BY job_order",
                    (source_jc["id"],),
                ).fetchall()
                jc_add_jobs = conn.execute(
                    "SELECT * FROM job_card_additional_jobs WHERE job_card_id=? ORDER BY id",
                    (source_jc["id"],),
                ).fetchall()
                for sj in jc_std_jobs:
                    if int(sj["requested"] or 0) == 1:
                        sc_match = conn.execute(
                            "SELECT * FROM service_charges_master WHERE LOWER(service_name)=LOWER(?) LIMIT 1",
                            (sj["job_name"],),
                        ).fetchone()
                        def_amt = float(sc_match["default_amount"] or 0) if sc_match else 0.0
                        def_gst = float(sc_match["gst_rate"] or 0) if sc_match else 0.0
                        needs_cfg = (sc_match is None) or (def_amt <= 0)
                        if needs_cfg:
                            jc_unconfigured_jobs.append(sj["job_name"])
                        pre_labour_items.append({
                            "item_name": sc_match["service_name"] if sc_match else sj["job_name"],
                            "amount": def_amt,
                            "gst_rate": def_gst,
                            "needs_config": needs_cfg,
                        })
    return render_template(
        "service_form.html",
        parts=parts,
        bill=None,
        part_items=[],
        labour_items=pre_labour_items,
        customer_address=source_jc["customer_address"] if source_jc else "",
        revisions=[],
        source_jc=source_jc,
        jc_std_jobs=jc_std_jobs,
        jc_add_jobs=jc_add_jobs,
        jc_unconfigured_jobs=jc_unconfigured_jobs,
        service_charges_master=service_charges_master,
        **qr_ctx,
    )


@app.route("/services/<int:service_id>/edit", methods=["GET", "POST"])
def service_edit(service_id: int):
    with db_conn() as conn:
        bill = conn.execute("SELECT * FROM services WHERE id=?", (service_id,)).fetchone()
        if not bill:
            abort(404)
        all_items = conn.execute("SELECT * FROM service_items WHERE service_id=? ORDER BY id", (service_id,)).fetchall()
        part_items = [it for it in all_items if it["item_type"] == "part"]
        labour_items = [it for it in all_items if it["item_type"] == "labour"]
        existing_ids = {int(it["part_id"]) for it in part_items if it["part_id"] is not None}
        all_parts = conn.execute("SELECT * FROM parts ORDER BY item_kind, name").fetchall()
        parts = [p for p in all_parts if float(p["qty"]) > 0 or int(p["id"]) in existing_ids]
        customer_address = ""
        if bill["customer_id"]:
            cust = conn.execute("SELECT address FROM customers WHERE id=?", (bill["customer_id"],)).fetchone()
            if cust:
                customer_address = cust["address"] or ""
        revisions = get_revisions(conn, "service", service_id)

    qty_by_part: dict[int, float] = {}
    for it in part_items:
        if it["part_id"] is not None:
            pid = int(it["part_id"])
            qty_by_part[pid] = qty_by_part.get(pid, 0.0) + float(it["qty"])

    if request.method == "POST":
        try:
            part_rows = parse_part_rows(request.form, prefix="part_") if request.form.getlist("part_part_id") and any(request.form.getlist("part_part_id")) else []
            labour_names = request.form.getlist("labour_name")
            labour_amounts = request.form.getlist("labour_amount")
            labour_gsts = request.form.getlist("labour_gst_rate")
            labour_rows: list[tuple[str, float, float]] = []
            for idx_l, (name, amount) in enumerate(zip(labour_names, labour_amounts)):
                if name.strip():
                    clean_service_name = validate_label(name, "Service name", required=True, max_length=80)
                    value = amount_value(amount, "Service charge")
                    raw_lgst = labour_gsts[idx_l] if idx_l < len(labour_gsts) else "0"
                    lgst = validate_gst_rate(raw_lgst, "Taxable")
                    labour_rows.append((clean_service_name, value, lgst))
            if not part_rows and not labour_rows:
                raise ValueError("Add at least one spare part or service charge.")
            customer_name = validate_person_name(request.form.get("customer_name", ""), "Customer name", required=True)
            customer_phone = validate_mobile(request.form.get("customer_phone", ""), "Customer mobile")
            customer_address_new = request.form.get("customer_address", "").strip()[:300]
            vehicle_no = validate_vehicle_number(request.form.get("vehicle_no", ""), required=True)
            vehicle_model = validate_label(request.form.get("vehicle_model", ""), "Vehicle model", required=True, max_length=60)
            last_km = validate_kilometres(request.form.get("last_km", ""))
            advance = amount_value(request.form.get("advance"), "Advance")
            service_date = validate_iso_date(request.form.get("service_date") or bill["service_date"], "Service date")
            payment_mode = validate_payment_mode(request.form.get("payment_mode", "Cash"))
            notes = request.form.get("notes", "").strip()[:500]
            tax_params = _extract_discount_and_gst_params(
                request.form,
                default_is_gst=bool(bill["is_gst_bill"]),
                default_basis=bill["gst_price_basis"] or None,
                default_pos=bill["place_of_supply"] or None,
            )
            invoice_no = bill["invoice_no"]

            with db_conn() as conn:
                old_all_items = conn.execute("SELECT * FROM service_items WHERE service_id=? ORDER BY id", (service_id,)).fetchall()
                old_part_items = [it for it in old_all_items if it["item_type"] == "part" and it["part_id"] is not None]
                old_labour_items = [it for it in old_all_items if it["item_type"] == "labour"]
                old_gst_by_part = {int(it["part_id"]): (float(it["gst_rate"] or 0), it["hsn_code"] or "", it["tax_classification"] or "Taxable") for it in old_part_items}

                # 1. Reverse original spare-parts stock impact
                for old in old_part_items:
                    part = conn.execute("SELECT * FROM parts WHERE id=?", (old["part_id"],)).fetchone()
                    if not part:
                        raise ValueError("A part from the original service invoice no longer exists.")
                    before = float(part["qty"])
                    restored = round(before + float(old["qty"]), 3)
                    conn.execute("UPDATE parts SET qty=?, updated_at=? WHERE id=?", (restored, now_text(), old["part_id"]))
                    record_stock_movement(
                        conn, old["part_id"], "SERVICE_REVERSAL", invoice_no,
                        float(old["qty"]), before, restored,
                        f"Reversed for edit of {invoice_no}", service_date,
                    )

                # 2. Validate and calculate taxes
                line_inputs = []
                for idx_p, (part_id, qty, rate) in enumerate(part_rows):
                    part = conn.execute("SELECT * FROM parts WHERE id=?", (part_id,)).fetchone()
                    if not part:
                        raise ValueError("A selected part no longer exists. Refresh and try again.")
                    before = float(part["qty"])
                    if qty > before:
                        raise ValueError(f"Insufficient stock for {part['name']}. Available: {before:g} {part['unit']}.")
                    if part_id in old_gst_by_part:
                        item_gst, item_hsn, item_tc = old_gst_by_part[part_id]
                        item_cfg_status = "Configured"
                    else:
                        item_gst = float(part["gst_rate"] or 0)
                        item_hsn = part["hsn_code"] or ""
                        item_tc = part["tax_classification"] or "Taxable"
                        item_cfg_status = part["tax_config_status"] or "Configured"
                    master_tc = part["tax_classification"] or "Taxable"
                    if master_tc == SELECTABLE_TAX_CLASSIFICATION:
                        item_tc, line_treat, line_reason = _resolve_line_tax_treatment(
                            master_tc, request.form, idx_p, row_group="part", section="Spare Parts & Tyres"
                        )
                    else:
                        line_treat, line_reason = "", ""
                    p_basis = (part["selling_price_basis"] or "inherit").strip().lower()
                    line_inputs.append({
                        "kind": "part",
                        "part": part,
                        "part_id": part_id,
                        "qty": qty,
                        "rate": rate,
                        "gst_rate": item_gst,
                        "hsn_code": item_hsn,
                        "tax_classification": item_tc,
                        "line_tax_treatment": line_treat,
                        "line_tax_reason": line_reason,
                        "tax_config_status": "Configured" if part_id in old_gst_by_part else item_cfg_status,
                        "price_basis": "" if p_basis == "inherit" else p_basis,
                    })
                for name, amount, lgst in labour_rows:
                    sc_row = conn.execute("SELECT sac_code, tax_classification FROM service_charges_master WHERE LOWER(service_name)=LOWER(?)", (name,)).fetchone()
                    line_inputs.append({
                        "kind": "labour",
                        "item_name": name,
                        "qty": 1,
                        "rate": amount,
                        "gst_rate": lgst,
                        "hsn_code": sc_row["sac_code"] if sc_row else "",
                        "tax_classification": sc_row["tax_classification"] if sc_row else "Taxable",
                        "tax_config_status": "Configured",
                    })
                if tax_params["strict_doc_check"]:
                    doc_type, eff_is_gst = validate_document_type_eligibility(tax_params["document_type"], line_inputs)
                else:
                    doc_type, eff_is_gst = tax_params["document_type"], tax_params["is_gst_bill"]
                    if eff_is_gst:
                        validate_document_type_eligibility("GST Tax Invoice", line_inputs)
                tax_res = calculate_invoice_taxes(
                    line_inputs,
                    is_gst_bill=eff_is_gst,
                    price_basis=tax_params["price_basis"],
                    shop_state=tax_params["shop_state"],
                    place_of_supply=tax_params["place_of_supply"],
                    discount_mode=tax_params["discount_mode"],
                    discount_value=tax_params["discount_value"],
                    advance=advance,
                )
                parts_cost = round(sum(ln["gross_amount"] for ln in tax_res["lines"] if ln["kind"] == "part"), 2)
                service_cost = round(sum(ln["gross_amount"] for ln in tax_res["lines"] if ln["kind"] == "labour"), 2)

                conn.execute("DELETE FROM service_items WHERE service_id=?", (service_id,))
                for ln in tax_res["lines"]:
                    if ln["kind"] == "part":
                        part = ln["part"]
                        part_id = ln["part_id"]
                        qty = ln["qty"]
                        rate = ln["rate"]
                        cur_part = conn.execute("SELECT qty FROM parts WHERE id=?", (part_id,)).fetchone()
                        before = float(cur_part["qty"])
                        if qty > before:
                            raise ValueError(f"Insufficient stock for {part['name']}. Available: {before:g} {part['unit']}.")
                        after = round(before - qty, 3)
                        conn.execute(
                            "INSERT INTO service_items(service_id,item_type,part_id,item_name,qty,rate,amount,"
                            "gst_rate,hsn_code,tax_classification,line_tax_treatment,line_tax_reason,discount_alloc,taxable_value,cgst_amount,sgst_amount,igst_amount,line_total) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                service_id, "part", part_id, part["name"], qty, rate, ln["gross_amount"],
                                ln["gst_rate"], ln["hsn_code"], ln["tax_classification"],
                                ln.get("line_tax_treatment", ""), ln.get("line_tax_reason", ""),
                                ln["discount_alloc"], ln["taxable_value"], ln["cgst_amount"], ln["sgst_amount"], ln["igst_amount"], ln["line_total"],
                            ),
                        )
                        conn.execute("UPDATE parts SET qty=?, updated_at=? WHERE id=?", (after, now_text(), part_id))
                        record_stock_movement(conn, part_id, "SERVICE", invoice_no, -qty, before, after, f"Updated service invoice {invoice_no}", service_date)
                    else:
                        conn.execute(
                            "INSERT INTO service_items(service_id,item_type,part_id,item_name,qty,rate,amount,"
                            "gst_rate,hsn_code,tax_classification,discount_alloc,taxable_value,cgst_amount,sgst_amount,igst_amount,line_total) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                service_id, "labour", None, ln["item_name"], 1, ln["rate"], ln["gross_amount"],
                                ln["gst_rate"], ln.get("hsn_code", ""), ln.get("tax_classification", "Taxable"),
                                ln["discount_alloc"], ln["taxable_value"], ln["cgst_amount"], ln["sgst_amount"], ln["igst_amount"], ln["line_total"],
                            ),
                        )

                qr_sel = resolve_invoice_qr_selection(conn, request.form, "Service Bills", payment_mode, existing_bill=bill)
                customer_id = find_or_create_customer(customer_name, customer_phone, customer_address_new, conn)
                old_snapshot = {
                    "customer_name": bill["customer_name"],
                    "customer_phone": bill["customer_phone"],
                    "service_date": bill["service_date"],
                    "vehicle_no": bill["vehicle_no"],
                    "vehicle_model": bill["vehicle_model"],
                    "last_km": bill["last_km"],
                    "payment_mode": bill["payment_mode"],
                    "document_type": bill["document_type"] or "Non-GST Invoice",
                    "place_of_supply": bill["place_of_supply"] or "",
                    "gst_price_basis": bill["gst_price_basis"] or "exclusive",
                    "discount_mode": bill["discount_mode"] or "amount",
                    "discount_value": float(bill["discount_value"] or bill["discount"] or 0),
                    "discount": float(bill["discount"]),
                    "tax_total": float(bill["tax_total"] or 0),
                    "advance": float(bill["advance"]),
                    "notes": bill["notes"],
                    "qr_profile": bill["qr_display_name_snapshot"] or "None",
                    "parts": [{"name": it["item_name"], "qty": float(it["qty"]), "rate": float(it["rate"]), "amount": float(it["amount"])} for it in old_part_items],
                    "services": [{"name": it["item_name"], "amount": float(it["amount"])} for it in old_labour_items],
                    "total": float(bill["total"]),
                }
                conn.execute(
                    "UPDATE services SET service_date=?,customer_id=?,customer_name=?,customer_phone=?,vehicle_no=?,vehicle_model=?,last_km=?,"
                    "parts_cost=?,service_cost=?,discount=?,advance=?,total=?,payment_mode=?,notes=?,"
                    "is_gst_bill=?,gst_price_basis=?,shop_state=?,place_of_supply=?,discount_mode=?,discount_value=?,"
                    "taxable_total=?,cgst_total=?,sgst_total=?,igst_total=?,tax_total=?,"
                    "document_type=?,seller_gstin=?,customer_gstin=?,customer_state=?,delivery_address=?,supply_type=?,reverse_charge=?,"
                    "qr_profile_id=?,qr_display_name_snapshot=?,qr_account_holder_snapshot=?,qr_upi_id_snapshot=?,qr_category_snapshot=?,qr_image_filename_snapshot=?,qr_selected_at=?,updated_at=? WHERE id=?",
                    (
                        service_date, customer_id, customer_name, customer_phone, vehicle_no, vehicle_model, last_km,
                        parts_cost, service_cost, tax_res["discount_amount"], tax_res["advance"], tax_res["total"], payment_mode, notes,
                        tax_res["is_gst_bill"], tax_res["gst_price_basis"], tax_res["shop_state"], tax_res["place_of_supply"],
                        tax_res["discount_mode"], tax_res["discount_value"],
                        tax_res["taxable_total"], tax_res["cgst_total"], tax_res["sgst_total"], tax_res["igst_total"], tax_res["tax_total"],
                        doc_type, tax_params["seller_gstin"], tax_params["customer_gstin"], tax_params["customer_state"],
                        tax_params["delivery_address"], tax_params["supply_type"], tax_params["reverse_charge"],
                        qr_sel["qr_profile_id"], qr_sel["qr_display_name_snapshot"], qr_sel["qr_account_holder_snapshot"],
                        qr_sel["qr_upi_id_snapshot"], qr_sel["qr_category_snapshot"], qr_sel["qr_image_filename_snapshot"], qr_sel["qr_selected_at"],
                        now_text(), service_id,
                    ),
                )
                updated_bill = conn.execute("SELECT * FROM services WHERE id=?", (service_id,)).fetchone()
                updated_items = conn.execute("SELECT * FROM service_items WHERE service_id=? ORDER BY id", (service_id,)).fetchall()
                new_part_items = [it for it in updated_items if it["item_type"] == "part"]
                new_labour_items = [it for it in updated_items if it["item_type"] == "labour"]
                new_snapshot = {
                    "customer_name": customer_name,
                    "customer_phone": customer_phone,
                    "service_date": service_date,
                    "vehicle_no": vehicle_no,
                    "vehicle_model": vehicle_model,
                    "last_km": last_km,
                    "payment_mode": payment_mode,
                    "document_type": doc_type,
                    "place_of_supply": tax_res["place_of_supply"],
                    "gst_price_basis": tax_res["gst_price_basis"],
                    "discount_mode": tax_res["discount_mode"],
                    "discount_value": tax_res["discount_value"],
                    "discount": tax_res["discount_amount"],
                    "tax_total": tax_res["tax_total"],
                    "advance": tax_res["advance"],
                    "notes": notes,
                    "qr_profile": qr_sel["qr_display_name_snapshot"] or "None",
                    "parts": [{"name": it["item_name"], "qty": float(it["qty"]), "rate": float(it["rate"]), "amount": float(it["amount"])} for it in new_part_items],
                    "services": [{"name": it["item_name"], "amount": float(it["amount"])} for it in new_labour_items],
                    "total": tax_res["total"],
                }
                prev_rev = get_revision_count(conn, "service", service_id)
                rev_no = record_revision(conn, "service", service_id, invoice_no, old_snapshot, new_snapshot, float(bill["total"]), tax_res["total"])

                linked_jc = conn.execute("SELECT id FROM job_cards WHERE linked_service_id=?", (service_id,)).fetchone()
                linked_jc_bundle = _load_job_card_bundle(conn, linked_jc["id"]) if linked_jc else None

            ensure_invoice_pdf("service", updated_bill, updated_items, revision_count=rev_no)
            if linked_jc_bundle:
                _ensure_job_card_pdf_for_bundle(linked_jc_bundle)
            if rev_no > prev_rev:
                flash("Invoice updated successfully. PDF regenerated successfully.", "success")
            else:
                flash("No changes detected. Invoice remains unchanged.", "info")
            return redirect(url_for("service_invoice", service_id=service_id))
        except (ValueError, sqlite3.Error) as exc:
            errs = coerce_validation_errors(exc, "Edit Service Invoice")
            bill_restored, part_restored, labour_restored, addr_restored = restore_service_form(request.form, bill)
            with db_conn() as conn:
                service_charges_master = conn.execute("SELECT * FROM service_charges_master WHERE is_active=1 ORDER BY service_name").fetchall()
                qr_ctx = get_qr_profiles_for_billing(conn, "Service Bills")
            return render_template(
                "service_form.html",
                parts=parts,
                bill=bill_restored,
                part_items=part_restored,
                labour_items=labour_restored,
                customer_address=addr_restored,
                qty_by_part=qty_by_part,
                revisions=revisions,
                service_charges_master=service_charges_master,
                form_errors=errs,
                **qr_ctx,
            ), 422
    with db_conn() as conn:
        service_charges_master = conn.execute("SELECT * FROM service_charges_master WHERE is_active=1 ORDER BY service_name").fetchall()
        qr_ctx = get_qr_profiles_for_billing(conn, "Service Bills")
    return render_template("service_form.html", parts=parts, bill=bill, part_items=part_items, labour_items=labour_items, customer_address=customer_address, qty_by_part=qty_by_part, revisions=revisions, **qr_ctx)


@app.get("/services/<int:service_id>/invoice")
def service_invoice(service_id: int):
    with db_conn() as conn:
        bill = conn.execute("SELECT * FROM services WHERE id=?", (service_id,)).fetchone()
        if not bill:
            abort(404)
        items = conn.execute("SELECT * FROM service_items WHERE service_id=? ORDER BY id", (service_id,)).fetchall()
        revisions = get_revisions(conn, "service", service_id)
        rev_count = get_revision_count(conn, "service", service_id)
        wa_ctx = get_invoice_whatsapp_context(conn, "service", bill)
    return render_template("invoice.html", bill=bill, items=items, kind="service", revisions=revisions, rev_count=rev_count, **wa_ctx)


@app.get("/services/<int:service_id>/pdf")
def service_pdf(service_id: int):
    with db_conn() as conn:
        bill = conn.execute("SELECT * FROM services WHERE id=?", (service_id,)).fetchone()
        if not bill:
            abort(404)
        items = conn.execute(
            "SELECT si.*, COALESCE(p.part_no, '') AS part_no, COALESCE(p.unit, 'pcs') AS unit FROM service_items si "
            "LEFT JOIN parts p ON p.id=si.part_id WHERE si.service_id=? ORDER BY si.id",
            (service_id,),
        ).fetchall()
        rev_count = get_revision_count(conn, "service", service_id)
    pdf_path = ensure_invoice_pdf("service", bill, items, revision_count=rev_count)
    return send_file(pdf_path, as_attachment=True, download_name=invoice_pdf_filename(bill["invoice_no"], rev_count), mimetype="application/pdf")


@app.get("/sales/<int:sale_id>/qr")
def sales_upi_qr(sale_id: int):
    return _serve_invoice_qr("sales", sale_id)


@app.get("/api/customers/lookup")
def api_customer_lookup():
    phone = re.sub(r"\D", "", request.args.get("phone", "") or "")
    if len(phone) > 10 and phone.startswith("91"):
        phone = phone[2:]
    if len(phone) != 10:
        return jsonify({"found": False})
    with db_conn() as conn:
        row = conn.execute(
            "SELECT id, name, phone, address, gstin FROM customers WHERE phone=? ORDER BY id DESC LIMIT 1",
            (phone,),
        ).fetchone()
    if not row:
        return jsonify({"found": False})
    return jsonify({
        "found": True,
        "id": row["id"],
        "name": row["name"] or "",
        "phone": row["phone"] or "",
        "address": row["address"] or "",
        "gstin": row["gstin"] or "",
    })


@app.post("/dev/test-non-gst-preview/<kind>")
def dev_test_non_gst_preview(kind: str):
    """Development-only Non-GST preview using a separate test SQLite DB. Never modifies production records."""
    if not is_dev_preview_enabled():
        abort(403)
    norm_kind = "service" if kind == "service" else "sales"
    test_db_path = PDF_DIR.parent / "dev_test_preview.db"
    test_pdf_dir = PDF_DIR.parent / "dev_test_previews"
    test_db_path.parent.mkdir(parents=True, exist_ok=True)
    test_pdf_dir.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(test_db_path) as tconn:
        tconn.execute(
            "CREATE TABLE IF NOT EXISTS test_preview_seq (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, preview_no TEXT NOT NULL, created_at TEXT NOT NULL)"
        )
        cnt = tconn.execute("SELECT COUNT(*) FROM test_preview_seq").fetchone()[0] + 1
        preview_no = f"PREVIEW-DRF-{cnt:04d}"
        tconn.execute(
            "INSERT INTO test_preview_seq(kind, preview_no, created_at) VALUES(?,?,?)",
            (norm_kind, preview_no, now_text()),
        )
        tconn.commit()

    items: list[dict[str, Any]] = []
    parts_cost = 0.0
    service_cost = 0.0
    if norm_kind == "service":
        p_ids = request.form.getlist("part_part_id")
        p_qtys = request.form.getlist("part_qty")
        p_rates = request.form.getlist("part_rate")
        for i in range(max(len(p_ids), len(p_qtys), len(p_rates))):
            pid = p_ids[i] if i < len(p_ids) else ""
            if not str(pid).strip():
                continue
            q = max(float(p_qtys[i] or 1), 1.0) if i < len(p_qtys) else 1.0
            r = max(float(p_rates[i] or 0), 0.0) if i < len(p_rates) else 0.0
            amt = round(q * r, 2)
            parts_cost += amt
            items.append({"item_type": "part", "item_name": f"Test Part #{pid}", "qty": q, "rate": r, "amount": amt})
        l_names = request.form.getlist("labour_name")
        l_amts = request.form.getlist("labour_amount")
        for i in range(max(len(l_names), len(l_amts))):
            nm = (l_names[i] if i < len(l_names) else "").strip()
            if not nm:
                continue
            amt = max(float(l_amts[i] or 0), 0.0) if i < len(l_amts) else 0.0
            service_cost += amt
            items.append({"item_type": "labour", "item_name": nm, "qty": 1, "rate": amt, "amount": amt})
        if not items:
            items = [{"item_type": "labour", "item_name": "Sample Periodic Service", "qty": 1, "rate": 500.0, "amount": 500.0}]
            service_cost = 500.0
        subtotal = round(parts_cost + service_cost, 2)
    else:
        p_ids = request.form.getlist("part_id")
        p_qtys = request.form.getlist("qty")
        p_rates = request.form.getlist("rate")
        for i in range(max(len(p_ids), len(p_qtys), len(p_rates))):
            pid = p_ids[i] if i < len(p_ids) else ""
            if not str(pid).strip():
                continue
            q = max(float(p_qtys[i] or 1), 1.0) if i < len(p_qtys) else 1.0
            r = max(float(p_rates[i] or 0), 0.0) if i < len(p_rates) else 0.0
            amt = round(q * r, 2)
            parts_cost += amt
            items.append({"part_no_snapshot": f"TEST-{pid}", "part_name_snapshot": f"Test Part #{pid}", "qty": q, "rate": r, "amount": amt})
        if not items:
            items = [{"part_no_snapshot": "TEST-001", "part_name_snapshot": "Sample Spare Part", "qty": 1, "rate": 350.0, "amount": 350.0}]
            parts_cost = 350.0
        subtotal = round(parts_cost, 2)

    disc_raw = float(request.form.get("discount_value") or request.form.get("discount") or 0)
    disc_mode = (request.form.get("discount_mode") or "amount").strip().lower()
    discount = round(subtotal * disc_raw / 100.0, 2) if disc_mode == "percent" else min(max(disc_raw, 0.0), subtotal)
    advance = max(float(request.form.get("advance") or 0), 0.0)
    total = max(round(subtotal - discount, 2), 0.0)
    bill_payload = {
        "invoice_no": preview_no,
        "sale_date": request.form.get("sale_date") or date.today().isoformat(),
        "service_date": request.form.get("service_date") or date.today().isoformat(),
        "job_card_no": request.form.get("job_card_no") or "TEST-JC",
        "customer_name": request.form.get("customer_name") or "Test Preview Customer",
        "customer_phone": request.form.get("customer_phone") or "9000000000",
        "customer_address": request.form.get("customer_address") or "",
        "vehicle_no": request.form.get("vehicle_no") or "KA00TEST01",
        "vehicle_model": request.form.get("vehicle_model") or "Test Motorcycle",
        "last_km": request.form.get("last_km") or "1000",
        "payment_mode": request.form.get("payment_mode") or "Cash",
        "subtotal": subtotal,
        "parts_cost": round(parts_cost, 2),
        "service_cost": round(service_cost, 2),
        "discount": discount,
        "discount_mode": disc_mode,
        "discount_value": disc_raw,
        "advance": advance,
        "total": total,
        "is_gst_bill": 0,
        "notes": "Development-only Non-GST preview. Not valid for tax or accounting.",
    }
    pdf_path = generate_invoice_pdf(
        norm_kind,
        bill_payload,
        items,
        get_shop_dict(),
        test_pdf_dir,
        revision_count=0,
        is_test_preview=True,
    )
    return send_file(pdf_path, as_attachment=False, download_name=pdf_path.name, mimetype="application/pdf")


@app.get("/services/<int:service_id>/qr")
def service_upi_qr(service_id: int):
    return _serve_invoice_qr("service", service_id)


def _serve_invoice_qr(kind: str, bill_id: int):
    table = "services" if kind == "service" else "sales"
    with db_conn() as conn:
        bill = conn.execute(f"SELECT * FROM {table} WHERE id=?", (bill_id,)).fetchone()
        if not bill:
            abort(404)
        rev_count = get_revision_count(conn, kind, bill_id)
    upi_cfg = get_upi_config()
    qr_info = generate_upi_qr_for_invoice(
        kind=kind,
        bill=bill,
        upi_cfg=upi_cfg,
        out_dir=EXPORTS_DIR,
        static_qr_path=upi_cfg["static_qr_path"],
        revision_count=rev_count,
    )
    if not qr_info.get("generated") or not qr_info.get("path"):
        abort(404)
    as_dl = request.args.get("download") == "1"
    return send_file(qr_info["path"], as_attachment=as_dl, download_name=qr_info["filename"], mimetype=qr_info["mime_type"])


@app.post("/sales/<int:sale_id>/whatsapp/prepare-manual")
def sales_whatsapp_prepare_manual(sale_id: int):
    return _handle_whatsapp_prepare_manual("sales", sale_id)


@app.post("/services/<int:service_id>/whatsapp/prepare-manual")
def services_whatsapp_prepare_manual(service_id: int):
    return _handle_whatsapp_prepare_manual("service", service_id)


def _handle_whatsapp_prepare_manual(kind: str, bill_id: int):
    table = "services" if kind == "service" else "sales"
    items_table = "service_items" if kind == "service" else "sale_items"
    fk_col = "service_id" if kind == "service" else "sale_id"
    data = request.get_json(silent=True) or request.form
    include_balance_due = str(data.get("include_balance_due", "0")) in ("1", "true", "True")
    custom_message = str(data.get("message_text") or "").strip()

    with db_conn() as conn:
        bill = conn.execute(f"SELECT * FROM {table} WHERE id=?", (bill_id,)).fetchone()
        if not bill:
            return jsonify({"ok": False, "error": "Invoice not found."}), 404
        if kind == "service":
            items = conn.execute(
                "SELECT si.*, COALESCE(p.part_no, '') AS part_no, COALESCE(p.unit, 'pcs') AS unit FROM service_items si "
                "LEFT JOIN parts p ON p.id=si.part_id WHERE si.service_id=? ORDER BY si.id",
                (bill_id,),
            ).fetchall()
        else:
            items = conn.execute(
                "SELECT si.*, COALESCE(p.unit, 'pcs') AS unit FROM sale_items si "
                "LEFT JOIN parts p ON p.id=si.part_id WHERE si.sale_id=? ORDER BY si.id",
                (bill_id,),
            ).fetchall()
        rev_count = get_revision_count(conn, kind, bill_id)

    shop = get_shop_dict()
    share = build_whatsapp_share_payload(kind, bill, shop, include_balance_due=include_balance_due)
    if not share["valid"]:
        return jsonify({"ok": False, "error": share["error"]}), 400

    final_message = sanitize_message_text(custom_message) if custom_message else share["message"]
    att = prepare_invoice_attachments(kind, bill, items, rev_count, message_text=final_message)
    wa_url = build_wa_me_url(share["wa_digits"], final_message)

    qr = att["qr"]
    has_qr = bool(qr.get("generated"))
    instruction = (
        "WhatsApp is ready. Please attach the invoice PDF and UPI payment QR image from the opened folder before sending."
        if has_qr
        else "WhatsApp is ready. Please attach the invoice PDF from the opened folder before sending."
    )
    return jsonify({
        "ok": True,
        "wa_url": wa_url,
        "message": final_message,
        "outgoing_dir": str(att["outgoing_dir"]),
        "message_path": str(att["message_path"]),
        "pdf_path": str(att["pdf_path"]),
        "pdf_filename": att["pdf_filename"],
        "pdf_url": url_for("service_pdf" if kind == "service" else "sales_pdf", **({"service_id": bill_id} if kind == "service" else {"sale_id": bill_id})),
        "has_qr": has_qr,
        "qr_path": str(qr["path"]) if has_qr and qr.get("path") else "",
        "qr_filename": qr.get("filename", "") if has_qr else "",
        "qr_url": url_for("service_upi_qr" if kind == "service" else "sales_upi_qr", **({"service_id": bill_id} if kind == "service" else {"sale_id": bill_id})) if has_qr else "",
        "qr_note": qr.get("note", ""),
        "instruction": instruction,
    })


@app.post("/sales/<int:sale_id>/payment/record")
def sales_record_payment(sale_id: int):
    return _handle_record_payment("sales", sale_id)


@app.post("/services/<int:service_id>/payment/record")
def services_record_payment(service_id: int):
    return _handle_record_payment("service", service_id)


def _handle_record_payment(kind: str, bill_id: int):
    table = "services" if kind == "service" else "sales"
    redirect_endpoint = "service_invoice" if kind == "service" else "sales_invoice"
    id_kw = {"service_id": bill_id} if kind == "service" else {"sale_id": bill_id}
    status = request.form.get("payment_status", "Paid").strip()
    if status not in ("Unpaid", "Partial", "Paid"):
        status = "Paid"
    reference = request.form.get("payment_reference", "").strip()[:120]
    with db_conn() as conn:
        bill = conn.execute(f"SELECT id FROM {table} WHERE id=?", (bill_id,)).fetchone()
        if not bill:
            abort(404)
        conn.execute(
            f"UPDATE {table} SET payment_status=?, payment_reference=?, payment_recorded_at=? WHERE id=?",
            (status, reference, now_text(), bill_id),
        )
    flash(f"Payment status updated to {status}.", "success")
    return redirect(url_for(redirect_endpoint, **id_kw))


@app.post("/sales/<int:sale_id>/whatsapp/send")
def sales_whatsapp_send(sale_id: int):
    return _handle_whatsapp_send("sales", sale_id)


@app.post("/services/<int:service_id>/whatsapp/send")
def services_whatsapp_send(service_id: int):
    return _handle_whatsapp_send("service", service_id)


def _handle_whatsapp_send(kind: str, bill_id: int):
    table = "services" if kind == "service" else "sales"
    redirect_endpoint = "service_invoice" if kind == "service" else "sales_invoice"
    id_kw = {"service_id": bill_id} if kind == "service" else {"sale_id": bill_id}

    message_text = request.form.get("message_text", "")
    include_balance_due = request.form.get("include_balance_due") == "1"
    use_template = request.form.get("use_template") == "1"
    template_name = request.form.get("template_name", "").strip()
    consent_checked = request.form.get("whatsapp_consent") == "1"

    with db_conn() as conn:
        bill = conn.execute(f"SELECT id, customer_id, customer_phone FROM {table} WHERE id=?", (bill_id,)).fetchone()
        if not bill:
            abort(404)
        if consent_checked and bill["customer_id"]:
            conn.execute("UPDATE customers SET whatsapp_consent=1, updated_at=? WHERE id=?", (now_text(), bill["customer_id"]))
        has_consent = consent_checked or get_customer_consent(conn, bill["customer_id"])

    if not WhatsAppCloudClient().is_configured():
        flash("WhatsApp Business Cloud API is not configured. Set the required environment variables or use Manual Share below.", "error")
        return redirect(url_for(redirect_endpoint, **id_kw))
    if not has_consent:
        flash("Please confirm customer consent before sending automated WhatsApp business messages.", "error")
        return redirect(url_for(redirect_endpoint, **id_kw))

    result = attempt_whatsapp_delivery(
        kind,
        bill_id,
        message_text=message_text,
        include_balance_due=include_balance_due,
        use_template=use_template,
        template_name=template_name,
    )
    if result.get("ok"):
        flash("Invoice PDF sent via WhatsApp Business Cloud API. Waiting for delivery confirmation.", "success")
    elif result.get("partial_success"):
        flash(f"Partial WhatsApp delivery: one attachment succeeded while another failed ({result.get('error')}). Use Retry on the failed item below.", "info")
    else:
        flash(f"WhatsApp PDF delivery failed: {result.get('error')}", "error")
    return redirect(url_for(redirect_endpoint, **id_kw))


@app.post("/whatsapp/deliveries/<int:delivery_id>/retry")
def whatsapp_delivery_retry(delivery_id: int):
    with db_conn() as conn:
        delivery = conn.execute("SELECT * FROM whatsapp_deliveries WHERE id=?", (delivery_id,)).fetchone()
    if not delivery:
        abort(404)
    kind = delivery["entity_type"]
    bill_id = int(delivery["entity_id"])
    redirect_endpoint = "service_invoice" if kind == "service" else "sales_invoice"
    id_kw = {"service_id": bill_id} if kind == "service" else {"sale_id": bill_id}

    if not WhatsAppCloudClient().is_configured():
        flash("WhatsApp Business Cloud API is not configured.", "error")
        return redirect(url_for(redirect_endpoint, **id_kw))

    result = attempt_whatsapp_delivery(
        kind,
        bill_id,
        message_text=delivery["message_text"],
        include_balance_due=bool(delivery["include_balance_due"]),
        use_template=bool(delivery["use_template"]),
        template_name=delivery["template_name"],
        send_document=(delivery["attachment_type"] != "image"),
        send_qr=(delivery["attachment_type"] == "image"),
    )
    if result.get("ok"):
        flash("Retry succeeded via WhatsApp Business Cloud API.", "success")
    else:
        flash(f"Retry failed: {result.get('error')}", "error")
    return redirect(url_for(redirect_endpoint, **id_kw))


@app.get("/webhooks/whatsapp")
def whatsapp_webhook_verify():
    mode = request.args.get("hub.mode", "")
    token = request.args.get("hub.verify_token", "")
    challenge = request.args.get("hub.challenge", "")
    client = WhatsAppCloudClient()
    if mode == "subscribe" and client.verify_webhook_token(token):
        return Response(challenge, status=200, mimetype="text/plain")
    return Response("Forbidden", status=403, mimetype="text/plain")


@app.post("/webhooks/whatsapp")
def whatsapp_webhook_events():
    client = WhatsAppCloudClient()
    raw_body = request.get_data()
    sig = request.headers.get("X-Hub-Signature-256", "")
    if not client.verify_webhook_signature(raw_body, sig):
        return jsonify({"error": "Invalid signature"}), 403
    payload = request.get_json(silent=True) or {}
    status_map = {
        "sent": "Accepted by WhatsApp",
        "delivered": "Delivered",
        "read": "Read",
        "failed": "Failed",
    }
    status_rank = {
        "Uploading": 1,
        "Sending": 2,
        "Accepted by WhatsApp": 3,
        "Sent": 3,
        "Awaiting delivery confirmation": 3,
        "Delivered": 4,
        "Read": 5,
        "Failed": 0,
    }
    updated = 0
    with db_conn() as conn:
        for entry in payload.get("entry") or []:
            for change in entry.get("changes") or []:
                value = change.get("value") or {}
                for st in value.get("statuses") or []:
                    msg_id = str(st.get("id") or "").strip()
                    raw_status = str(st.get("status") or "").strip().lower()
                    mapped = status_map.get(raw_status)
                    if not msg_id or not mapped:
                        continue
                    existing = conn.execute(
                        "SELECT id, status FROM whatsapp_deliveries WHERE wa_message_id=?", (msg_id,)
                    ).fetchone()
                    if not existing:
                        continue
                    # Never downgrade Read -> Delivered -> Sent on out-of-order webhooks
                    cur_status = existing["status"]
                    if mapped != "Failed" and status_rank.get(mapped, 0) < status_rank.get(cur_status, 0):
                        continue
                    if mapped == "Failed" and cur_status in ("Delivered", "Read"):
                        continue
                    err_text = ""
                    if mapped == "Failed":
                        errs = st.get("errors") or []
                        if errs and isinstance(errs[0], dict):
                            err_text = str(errs[0].get("title") or errs[0].get("message") or "Delivery failed")
                    cur = conn.execute(
                        "UPDATE whatsapp_deliveries SET status=?, error_message=CASE WHEN ?='' THEN error_message ELSE ? END, updated_at=? WHERE id=?",
                        (mapped, err_text, err_text, now_text(), existing["id"]),
                    )
                    updated += cur.rowcount
    return jsonify({"ok": True, "updated": updated}), 200


@app.get("/customers")
def customers_list():
    q = request.args.get("q", "").strip()
    with db_conn() as conn:
        if q:
            rows = conn.execute("SELECT * FROM customers WHERE name LIKE ? OR phone LIKE ? ORDER BY name", (f"%{q}%", f"%{q}%")).fetchall()
        else:
            rows = conn.execute("SELECT * FROM customers ORDER BY id DESC LIMIT 200").fetchall()
    return render_template("customers.html", customers=rows, q=q)


@app.get("/customers/<int:customer_id>")
def customer_detail(customer_id: int):
    with db_conn() as conn:
        customer = conn.execute("SELECT * FROM customers WHERE id=?", (customer_id,)).fetchone()
        sales = conn.execute("SELECT * FROM sales WHERE customer_id=? AND COALESCE(is_preview,0)=0 ORDER BY sale_date DESC,id DESC", (customer_id,)).fetchall()
        services = conn.execute("SELECT * FROM services WHERE customer_id=? AND COALESCE(is_preview,0)=0 ORDER BY service_date DESC,id DESC", (customer_id,)).fetchall()
    if not customer:
        abort(404)
    return render_template("customer_detail.html", customer=customer, sales=sales, services=services)


@app.get("/reports")
def reports():
    default_start = date.today().replace(day=1).isoformat()
    default_end = date.today().isoformat()
    try:
        start = validate_iso_date(request.args.get("from", default_start), "From date")
        end = validate_iso_date(request.args.get("to", default_end), "To date")
        if start > end:
            raise ValueError("From date cannot be later than To date.")
    except ValueError as exc:
        flash(str(exc), "error")
        start, end = default_start, default_end
    with db_conn() as conn:
        sales_total = conn.execute("SELECT COALESCE(SUM(total),0) FROM sales WHERE sale_date BETWEEN ? AND ? AND COALESCE(is_preview,0)=0", (start, end)).fetchone()[0]
        purchase_total = conn.execute("SELECT COALESCE(SUM(subtotal),0) FROM purchases WHERE purchase_date BETWEEN ? AND ?", (start, end)).fetchone()[0]
        service_total = conn.execute("SELECT COALESCE(SUM(total),0) FROM services WHERE service_date BETWEEN ? AND ? AND COALESCE(is_preview,0)=0", (start, end)).fetchone()[0]
        sales_rows = conn.execute("SELECT * FROM sales WHERE sale_date BETWEEN ? AND ? AND COALESCE(is_preview,0)=0 ORDER BY sale_date DESC,id DESC", (start, end)).fetchall()
        service_rows = conn.execute("SELECT * FROM services WHERE service_date BETWEEN ? AND ? AND COALESCE(is_preview,0)=0 ORDER BY service_date DESC,id DESC", (start, end)).fetchall()
        purchase_rows = conn.execute("SELECT * FROM purchases WHERE purchase_date BETWEEN ? AND ? ORDER BY purchase_date DESC,id DESC", (start, end)).fetchall()
        stock_rows = conn.execute("SELECT * FROM parts ORDER BY name").fetchall()
        stock_summary = conn.execute("SELECT COUNT(*) n, COALESCE(SUM(qty*purchase_price),0) v, COALESCE(SUM(CASE WHEN qty<=min_qty THEN 1 ELSE 0 END),0) low FROM parts").fetchone()
    return render_template("reports.html", start=start, end=end, sales_total=sales_total,
                           purchase_total=purchase_total, service_total=service_total,
                           sales_rows=sales_rows, service_rows=service_rows, purchase_rows=purchase_rows,
                           stock_rows=stock_rows, stock_summary=stock_summary)


@app.get("/stock/movements")
def stock_movements():
    q = request.args.get("q", "").strip()
    with db_conn() as conn:
        sql = "SELECT m.*,p.part_no,p.name,p.unit FROM stock_movements m JOIN parts p ON p.id=m.part_id"
        params: list[Any] = []
        if q:
            sql += " WHERE p.part_no LIKE ? OR p.name LIKE ? OR m.reference_no LIKE ?"
            params.extend([f"%{q}%"] * 3)
        sql += " ORDER BY m.id DESC LIMIT 300"
        rows = conn.execute(sql, params).fetchall()
    return render_template("movements.html", movements=rows, q=q)


@app.route("/settings", methods=["GET", "POST"])
def settings():
    keys = [
        "shop_name", "owner_name", "shop_address", "shop_phone", "primary_phone",
        "business_type", "cloud_backup_path", "gst_rates_list",
        "gst_registered", "gstin", "shop_state", "gst_price_basis",
        "whatsapp_auto_send", "whatsapp_include_balance_default",
        "whatsapp_template_name", "whatsapp_template_language",
        "jc_damage_declaration", "jc_delivery_acknowledgment",
        "jc_operating_hours", "jc_lunch_timing",
        "jc_oil_brands", "jc_mechanics_list", "jc_supervisors_list",
    ]
    wa_config = WhatsAppCloudClient().get_config_status()
    if request.method == "POST":
        try:
            shop_name = validate_label(request.form.get("shop_name", ""), "Business name", required=True, max_length=100)
            owner_name = validate_person_name(request.form.get("owner_name", ""), "Owner name")
            primary_phone = validate_mobile(request.form.get("primary_phone", ""), "Additional contact number")
            raw_shop_phones = request.form.get("shop_phone", "").strip()
            shop_phones = []
            if raw_shop_phones:
                for entry in re.split(r"[,;]", raw_shop_phones):
                    if entry.strip():
                        shop_phones.append(validate_mobile(entry, "Shop contact number"))
            shop_phone = ", ".join(shop_phones)
            shop_address = request.form.get("shop_address", "").strip()[:300]
            business_type = validate_label(request.form.get("business_type", ""), "Business type", max_length=60)
            cloud_backup_path = request.form.get("cloud_backup_path", "").strip()[:500]
            raw_gst_rates = request.form.get("gst_rates_list", "0, 5, 12, 18, 28").strip()[:120]
            parsed_rates = []
            for tok in re.split(r"[,;\s]+", raw_gst_rates):
                tok = tok.strip().rstrip("%")
                if not tok:
                    continue
                val = round(float(tok), 2)
                if val < 0 or val > 100:
                    raise ValueError("GST rate options must be between 0 and 100.")
                if val not in parsed_rates:
                    parsed_rates.append(val)
            gst_rates_list = ", ".join(str(int(r)) if r.is_integer() else f"{r:g}" for r in sorted(parsed_rates)) or "0, 5, 12, 18, 28"
            gst_registered = "1" if request.form.get("gst_registered") == "1" else "0"
            gstin = validate_gstin(request.form.get("gstin", ""))
            shop_state = validate_indian_state(request.form.get("shop_state", "Karnataka"), "Shop state", required=True)
            gst_price_basis = (request.form.get("gst_price_basis", "exclusive") or "exclusive").strip().lower()
            if gst_price_basis not in ("exclusive", "inclusive"):
                gst_price_basis = "exclusive"
            wa_auto_send = "1" if request.form.get("whatsapp_auto_send") == "1" else "0"
            wa_include_balance = "1" if request.form.get("whatsapp_include_balance_default") == "1" else "0"
            wa_template_name = request.form.get("whatsapp_template_name", "").strip()[:120]
            wa_template_language = request.form.get("whatsapp_template_language", "en").strip()[:20] or "en"
            values_to_save = {
                "shop_name": shop_name, "owner_name": owner_name, "shop_address": shop_address,
                "shop_phone": shop_phone, "primary_phone": primary_phone,
                "business_type": business_type, "cloud_backup_path": cloud_backup_path,
                "gst_rates_list": gst_rates_list,
                "gst_registered": gst_registered,
                "gstin": gstin,
                "shop_state": shop_state,
                "gst_price_basis": gst_price_basis,
                "whatsapp_auto_send": wa_auto_send,
                "whatsapp_include_balance_default": wa_include_balance,
                "whatsapp_template_name": wa_template_name,
                "whatsapp_template_language": wa_template_language,
                "jc_damage_declaration": request.form.get("jc_damage_declaration", get_setting("jc_damage_declaration", "")).strip()[:300],
                "jc_delivery_acknowledgment": request.form.get("jc_delivery_acknowledgment", get_setting("jc_delivery_acknowledgment", "")).strip()[:300],
                "jc_operating_hours": request.form.get("jc_operating_hours", get_setting("jc_operating_hours", "8:30 AM - 6:30 PM")).strip()[:60],
                "jc_lunch_timing": request.form.get("jc_lunch_timing", get_setting("jc_lunch_timing", "1:30 PM - 2:30 PM")).strip()[:60],
                "jc_oil_brands": request.form.get("jc_oil_brands", get_setting("jc_oil_brands", "")).strip()[:300],
                "jc_mechanics_list": request.form.get("jc_mechanics_list", get_setting("jc_mechanics_list", "")).strip()[:300],
                "jc_supervisors_list": request.form.get("jc_supervisors_list", get_setting("jc_supervisors_list", "")).strip()[:300],
            }
            for key, value in values_to_save.items():
                set_setting(key, value)
        except ValueError as exc:
            flash(str(exc), "error")
            values = {key: request.form.get(key, "").strip() for key in keys}
            backup_files = sorted(BACKUP_DIR.glob("garage_backup_*.sqlite3"), key=lambda p: p.stat().st_mtime, reverse=True)
            return render_template("settings.html", values=values, backup_files=backup_files[:10],
                                   backup_path=str(BACKUP_DIR), last_backup=get_setting("last_auto_backup_date", "Not yet"),
                                   last_cloud_status=get_setting("last_cloud_backup_status", "Not attempted"),
                                   wa_config=wa_config)
        flash("Shop details saved successfully.", "success")
        return redirect(url_for("settings"))
    values = {key: get_setting(key, "") for key in keys}
    backup_files = sorted(BACKUP_DIR.glob("garage_backup_*.sqlite3"), key=lambda p: p.stat().st_mtime, reverse=True)
    return render_template("settings.html", values=values, backup_files=backup_files[:10],
                           backup_path=str(BACKUP_DIR), last_backup=get_setting("last_auto_backup_date", "Not yet"),
                           last_cloud_status=get_setting("last_cloud_backup_status", "Not attempted"),
                           wa_config=wa_config)


@app.post("/backup/create")
def backup_create():
    try:
        path = make_backup()
        flash(f"Backup created: {path.name}", "success")
    except Exception as exc:
        flash(f"Backup could not be completed: {exc}", "error")
    return redirect(request.referrer or url_for("settings"))


@app.get("/backup/download/<path:filename>")
def backup_download(filename: str):
    if "/" in filename or "\\" in filename or ".." in filename or not filename.startswith("garage_backup_") or not filename.endswith(".sqlite3"):
        abort(404)
    path = (BACKUP_DIR / filename).resolve()
    if path.parent != BACKUP_DIR.resolve() or not path.is_file():
        abort(404)
    return send_file(path, as_attachment=True, download_name=filename)


def validate_and_restore_backup(source_path: Path) -> Path:
    """
    Validate a SQLite backup file, create a safety backup of the current DB,
    and restore atomically using SQLite's online backup API.
    """
    if not source_path.is_file() or source_path.stat().st_size < 100:
        raise ValueError("Selected backup file is empty or invalid.")
    with source_path.open("rb") as fh:
        header = fh.read(16)
    if header != b"SQLite format 3\x00":
        raise ValueError("Invalid backup file format. Only SQLite database backups are supported.")

    required_tables = {"settings", "parts", "customers", "purchases", "sales", "services", "stock_movements"}
    src_uri = f"{source_path.resolve().as_uri()}?mode=ro"
    src_conn = sqlite3.connect(src_uri, uri=True)
    try:
        integrity = src_conn.execute("PRAGMA integrity_check").fetchone()
        if not integrity or integrity[0] != "ok":
            raise ValueError("Backup file failed SQLite integrity check.")
        existing_tables = {
            r[0] for r in src_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        missing = required_tables - existing_tables
        if missing:
            raise ValueError(f"Backup file is missing required garage tables: {', '.join(sorted(missing))}.")
    finally:
        src_conn.close()

    safety_backup = make_backup()
    src_conn = sqlite3.connect(src_uri, uri=True)
    dst_conn = connect()
    try:
        src_conn.backup(dst_conn)
        dst_conn.commit()
    finally:
        dst_conn.close()
        src_conn.close()

    # Ensure schema migrations (e.g. invoice_revisions, whatsapp_deliveries) are applied if restoring a v1 backup.
    init_db()
    return safety_backup


@app.post("/backup/restore")
def backup_restore():
    import tempfile as _tempfile
    backup_filename = request.form.get("backup_filename", "").strip()
    uploaded = request.files.get("backup_file")
    tmp_path: Path | None = None
    try:
        if backup_filename:
            if "/" in backup_filename or "\\" in backup_filename or ".." in backup_filename or not backup_filename.startswith("garage_backup_") or not backup_filename.endswith(".sqlite3"):
                raise ValueError("Invalid backup filename.")
            source = (BACKUP_DIR / backup_filename).resolve()
            if source.parent != BACKUP_DIR.resolve() or not source.is_file():
                raise ValueError("Selected backup snapshot was not found.")
            safety = validate_and_restore_backup(source)
            flash(f"Database restored from {backup_filename}. Safety backup created: {safety.name}", "success")
        elif uploaded and uploaded.filename:
            ext = Path(uploaded.filename).suffix.lower()
            if ext not in {".sqlite3", ".db", ".sqlite"}:
                raise ValueError("Upload a valid .sqlite3 or .db backup file.")
            fd, raw_tmp = _tempfile.mkstemp(suffix=ext)
            os.close(fd)
            tmp_path = Path(raw_tmp)
            uploaded.save(tmp_path)
            safety = validate_and_restore_backup(tmp_path)
            flash(f"Database restored from uploaded file. Safety backup created: {safety.name}", "success")
        else:
            raise ValueError("Choose a backup snapshot or upload a backup file to restore.")
    except (ValueError, sqlite3.Error, OSError) as exc:
        flash(f"Restore failed. Current database was not changed. {exc}", "error")
    finally:
        if tmp_path and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return redirect(url_for("settings"))


@app.get("/export/stock.csv")
def export_stock():
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT item_kind,part_no,name,brand,category,unit,qty,min_qty,purchase_price,sale_price,gst_rate,hsn_code,tax_classification FROM parts ORDER BY item_kind,name"
        ).fetchall()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Product Type", "Part / Tyre Code", "Name", "Brand", "Category", "Unit", "Stock", "Minimum Stock", "Purchase Price", "Selling Price", "GST %", "HSN Code", "Tax Classification"])
    for row in rows:
        formatted = [format_item_type_label(row["item_kind"])] + [row[k] for k in ("part_no", "name", "brand", "category", "unit", "qty", "min_qty", "purchase_price", "sale_price", "gst_rate", "hsn_code", "tax_classification")]
        writer.writerow([csv_safe(v) for v in formatted])
    return Response("\ufeff" + output.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=SwarnaGowri_Stock_Report_{date.today().strftime('%Y%m%d')}.csv"})


@app.get("/export/reports.csv")
def export_reports():
    default_start = date.today().replace(day=1).isoformat()
    default_end = date.today().isoformat()
    try:
        start = validate_iso_date(request.args.get("from", default_start), "From date")
        end = validate_iso_date(request.args.get("to", default_end), "To date")
        if start > end:
            start, end = default_start, default_end
    except ValueError:
        start, end = default_start, default_end
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Type", "Date", "Reference", "Customer/Supplier", "Vehicle", "Amount"])
    with db_conn() as conn:
        for row in conn.execute("SELECT sale_date,invoice_no,customer_name,total FROM sales WHERE sale_date BETWEEN ? AND ? AND COALESCE(is_preview,0)=0 ORDER BY sale_date", (start, end)):
            writer.writerow([csv_safe(v) for v in ["Sales", row[0], row[1], row[2], "", row[3]]])
        for row in conn.execute("SELECT service_date,invoice_no,customer_name,vehicle_no,total FROM services WHERE service_date BETWEEN ? AND ? AND COALESCE(is_preview,0)=0 ORDER BY service_date", (start, end)):
            writer.writerow([csv_safe(v) for v in ["Service", row[0], row[1], row[2], row[3], row[4]]])
        for row in conn.execute("SELECT purchase_date,purchase_no,supplier_name,subtotal FROM purchases WHERE purchase_date BETWEEN ? AND ? ORDER BY purchase_date", (start, end)):
            writer.writerow([csv_safe(v) for v in ["Purchase", row[0], row[1], row[2], "", row[3]]])
    return Response("\ufeff" + output.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=SwarnaGowri_Reports_{start}_to_{end}.csv"})


@app.get("/help")
def help_guide():
    return render_template("help.html", data_root=str(INSTANCE_DIR), db_path=str(DB_PATH), backups_dir=str(BACKUP_DIR))


@app.route("/setup", methods=["GET", "POST"])
def setup_wizard():
    if get_setting("setup_completed", "0") == "1" and not session.get("setup_recovery_preview"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        try:
            pin = request.form.get("owner_pin", "").strip()
            pin_confirm = request.form.get("owner_pin_confirm", "").strip()
            if pin != pin_confirm:
                raise ValueError("Owner PIN and confirmation PIN do not match.")
            pin_hash = hash_pin(pin)
            recovery_plain, recovery_hash = generate_recovery_code()

            shop_name = validate_label(request.form.get("shop_name", ""), "Business name", required=True, max_length=100)
            owner_name = validate_person_name(request.form.get("owner_name", ""), "Owner name", required=True)
            primary_phone = validate_mobile(request.form.get("primary_phone", ""), "Primary contact number")
            raw_shop_phones = request.form.get("shop_phone", "").strip()
            shop_phones = []
            if raw_shop_phones:
                for entry in re.split(r"[,;]", raw_shop_phones):
                    if entry.strip():
                        shop_phones.append(validate_mobile(entry, "Shop contact number"))
            shop_phone = ", ".join(shop_phones)
            shop_address = request.form.get("shop_address", "").strip()[:300]
            business_type = validate_label(request.form.get("business_type", ""), "Business type", max_length=60)
            invoice_footer = request.form.get("invoice_footer_note", "").strip()[:200] or "Computer-generated invoice · Keep this bill for your records"

            wa_token = request.form.get("whatsapp_access_token", "").strip()
            wa_phone_id = request.form.get("whatsapp_phone_number_id", "").strip()
            if wa_token and wa_phone_id:
                set_secret("WHATSAPP_ACCESS_TOKEN", wa_token)
                set_secret("WHATSAPP_PHONE_NUMBER_ID", wa_phone_id)

            for k, v in {
                "shop_name": shop_name,
                "owner_name": owner_name,
                "shop_address": shop_address,
                "shop_phone": shop_phone,
                "primary_phone": primary_phone,
                "business_type": business_type,
                "invoice_footer_note": invoice_footer,
                "owner_pin_hash": pin_hash,
                "owner_recovery_hash": recovery_hash,
                "setup_completed": "1",
            }.items():
                set_setting(k, v)

            session["owner_unlocked"] = True
            session["setup_recovery_preview"] = recovery_plain
            return render_template("setup_complete.html", recovery_code=recovery_plain, shop_name=shop_name)
        except (ValueError, RuntimeError) as exc:
            flash(str(exc), "error")

    keys = ["shop_name", "owner_name", "shop_address", "shop_phone", "primary_phone", "business_type", "invoice_footer_note"]
    values = {k: get_setting(k, "") for k in keys}
    return render_template("setup.html", values=values, keyring=get_keyring_status())


@app.route("/owner/unlock", methods=["GET", "POST"])
def owner_unlock():
    next_url = request.args.get("next") or request.form.get("next") or url_for("settings")
    if not next_url.startswith("/") or next_url.startswith("//"):
        next_url = url_for("settings")
    if request.method == "POST":
        pin = request.form.get("owner_pin", "").strip()
        if verify_pin(pin, get_setting("owner_pin_hash", "")):
            session["owner_unlocked"] = True
            flash("Owner settings unlocked.", "success")
            return redirect(next_url)
        flash("Incorrect Owner PIN. Please try again.", "error")
    return render_template("owner_unlock.html", next_url=next_url)


@app.post("/owner/lock")
def owner_lock():
    session.pop("owner_unlocked", None)
    flash("Owner settings locked.", "info")
    return redirect(url_for("dashboard"))


@app.route("/owner/recover", methods=["GET", "POST"])
def owner_recover():
    if request.method == "POST":
        code = request.form.get("recovery_code", "").strip()
        new_pin = request.form.get("new_pin", "").strip()
        confirm_pin = request.form.get("confirm_pin", "").strip()
        if not verify_recovery_code(code, get_setting("owner_recovery_hash", "")):
            flash("Invalid offline recovery code.", "error")
        elif new_pin != confirm_pin:
            flash("New PIN and confirmation do not match.", "error")
        else:
            try:
                new_hash = hash_pin(new_pin)
                new_plain, new_rec_hash = generate_recovery_code()
                set_setting("owner_pin_hash", new_hash)
                set_setting("owner_recovery_hash", new_rec_hash)
                session["owner_unlocked"] = True
                flash(f"Owner PIN reset successfully. New offline recovery code: {new_plain} (save this safely).", "success")
                return redirect(url_for("settings"))
            except ValueError as exc:
                flash(str(exc), "error")
    return render_template("owner_recover.html")


@app.route("/settings/whatsapp", methods=["GET", "POST"])
def whatsapp_automation_settings():
    if request.method == "POST":
        action = request.form.get("action", "save_all")
        try:
            if action == "remove_credentials":
                clear_all_whatsapp_secrets()
                flash("WhatsApp API credentials removed from Windows Credential Manager.", "success")
                return redirect(url_for("whatsapp_automation_settings"))

            # Update credentials only if provided (never overwrite existing secret with blank unless cleared)
            token = request.form.get("whatsapp_access_token", "").strip()
            phone_id = request.form.get("whatsapp_phone_number_id", "").strip()
            waba_id = request.form.get("whatsapp_business_account_id", "").strip()
            api_ver = request.form.get("whatsapp_api_version", "").strip() or "v21.0"
            verify_tok = request.form.get("whatsapp_webhook_verify_token", "").strip()
            app_sec = request.form.get("whatsapp_app_secret", "").strip()

            if token:
                set_secret("WHATSAPP_ACCESS_TOKEN", token)
            if phone_id:
                set_secret("WHATSAPP_PHONE_NUMBER_ID", phone_id)
            if waba_id:
                set_secret("WHATSAPP_BUSINESS_ACCOUNT_ID", waba_id)
            set_secret("WHATSAPP_API_VERSION", api_ver)
            if verify_tok:
                set_secret("WHATSAPP_WEBHOOK_VERIFY_TOKEN", verify_tok)
            if app_sec:
                set_secret("WHATSAPP_APP_SECRET", app_sec)

            set_setting("whatsapp_auto_send", "1" if request.form.get("whatsapp_auto_send") == "1" else "0")
            set_setting("whatsapp_include_balance_default", "1" if request.form.get("whatsapp_include_balance_default") == "1" else "0")
            set_setting("whatsapp_consent_default", "1" if request.form.get("whatsapp_consent_default") == "1" else "0")
            set_setting("whatsapp_template_name", request.form.get("whatsapp_template_name", "").strip()[:120])
            set_setting("whatsapp_template_language", request.form.get("whatsapp_template_language", "en").strip()[:20] or "en")
            set_setting("whatsapp_webhook_receiver_url", request.form.get("whatsapp_webhook_receiver_url", "").strip()[:300])
            sync_tok = request.form.get("whatsapp_webhook_sync_token", "").strip()
            if sync_tok:
                set_setting("whatsapp_webhook_sync_token", sync_tok[:200])

            flash("WhatsApp Automation settings saved securely.", "success")
            return redirect(url_for("whatsapp_automation_settings"))
        except (ValueError, RuntimeError) as exc:
            flash(str(exc), "error")

    wa_config = WhatsAppCloudClient().get_config_status()
    non_secret = {
        "whatsapp_phone_number_id": get_secret("WHATSAPP_PHONE_NUMBER_ID"),
        "whatsapp_business_account_id": get_secret("WHATSAPP_BUSINESS_ACCOUNT_ID"),
        "whatsapp_api_version": get_secret("WHATSAPP_API_VERSION", "v21.0"),
        "whatsapp_auto_send": get_setting("whatsapp_auto_send", "0"),
        "whatsapp_include_balance_default": get_setting("whatsapp_include_balance_default", "0"),
        "whatsapp_consent_default": get_setting("whatsapp_consent_default", "0"),
        "whatsapp_template_name": get_setting("whatsapp_template_name", ""),
        "whatsapp_template_language": get_setting("whatsapp_template_language", "en"),
        "whatsapp_webhook_receiver_url": get_setting("whatsapp_webhook_receiver_url", ""),
        "has_access_token": bool(get_secret("WHATSAPP_ACCESS_TOKEN")),
        "has_verify_token": bool(get_secret("WHATSAPP_WEBHOOK_VERIFY_TOKEN")),
        "has_app_secret": bool(get_secret("WHATSAPP_APP_SECRET")),
        "has_sync_token": bool(get_setting("whatsapp_webhook_sync_token", "")),
    }
    with db_conn() as conn:
        deliveries = conn.execute("SELECT * FROM whatsapp_deliveries ORDER BY id DESC LIMIT 30").fetchall()
    return render_template("whatsapp_settings.html", wa_config=wa_config, cfg=non_secret, deliveries=deliveries)


@app.post("/settings/whatsapp/test")
def whatsapp_test_connection():
    res = WhatsAppCloudClient().test_connection()
    if res.get("ok"):
        flash(f"API connection verified: {res.get('verified_name') or 'Connected'} ({res.get('display_phone_number') or 'OK'}).", "success")
    else:
        flash(f"API connection test failed: {res.get('error')}", "error")
    return redirect(url_for("whatsapp_automation_settings"))


@app.post("/settings/whatsapp/test-pdf")
def whatsapp_send_test_pdf():
    test_phone = request.form.get("test_phone", "").strip()
    consent = request.form.get("test_consent") == "1"
    if not consent:
        flash("Confirm test recipient consent before sending a test PDF.", "error")
        return redirect(url_for("whatsapp_automation_settings"))
    try:
        clean_phone = validate_mobile(test_phone, "Test mobile number")
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("whatsapp_automation_settings"))
    client = WhatsAppCloudClient()
    if not client.is_configured():
        flash("Save your WhatsApp Access Token and Phone Number ID first.", "error")
        return redirect(url_for("whatsapp_automation_settings"))

    sample_bill = {
        "invoice_no": "TEST-PDF-001",
        "sale_date": date.today().isoformat(),
        "customer_name": "Test Recipient",
        "customer_phone": clean_phone,
        "customer_address": "Local Test",
        "payment_mode": "Cash",
        "subtotal": 100.0,
        "discount": 0.0,
        "advance": 0.0,
        "total": 100.0,
        "notes": "Test PDF delivery from WhatsApp Automation Settings",
    }
    sample_items = [{"part_no_snapshot": "TEST", "part_name_snapshot": "Test Item", "qty": 1, "rate": 100.0, "amount": 100.0}]
    pdf_path = ensure_invoice_pdf("sales", sample_bill, sample_items, revision_count=0)
    res = client.send_invoice_pdf(
        to_phone=clean_phone,
        pdf_path=pdf_path,
        filename="TEST-PDF-001.pdf",
        caption=f"Test invoice PDF from {get_setting('shop_name', 'SWARNA GOWRI AUTO WORLD')}",
        use_template=bool(get_setting("whatsapp_template_name", "").strip()),
        template_name=get_setting("whatsapp_template_name", ""),
        language_code=get_setting("whatsapp_template_language", "en"),
    )
    if res.get("ok"):
        flash(f"Test PDF accepted by WhatsApp (Message ID: {res.get('wa_message_id')}).", "success")
    else:
        flash(f"Test PDF failed: {res.get('error')}", "error")
    return redirect(url_for("whatsapp_automation_settings"))


@app.post("/api/whatsapp/sync-webhook-statuses")
def whatsapp_sync_webhook_statuses():
    """Optional Mode B sync: pull verified delivery/read statuses from owner's webhook receiver."""
    receiver_url = get_setting("whatsapp_webhook_receiver_url", "").strip().rstrip("/")
    sync_token = get_setting("whatsapp_webhook_sync_token", "").strip()
    if not receiver_url:
        flash("No optional webhook receiver URL configured.", "info")
        return redirect(request.referrer or url_for("whatsapp_automation_settings"))
    import requests as _req
    try:
        headers = {"Authorization": f"Bearer {sync_token}"} if sync_token else {}
        resp = _req.get(f"{receiver_url}/statuses", headers=headers, timeout=10)
        resp.raise_for_status()
        events = (resp.json() or {}).get("statuses") or []
    except Exception as exc:
        flash(f"Could not reach webhook receiver: {exc}", "error")
        return redirect(request.referrer or url_for("whatsapp_automation_settings"))

    status_map = {"sent": "Accepted by WhatsApp", "delivered": "Delivered", "read": "Read", "failed": "Failed"}
    status_rank = {"Uploading": 1, "Sending": 2, "Accepted by WhatsApp": 3, "Sent": 3, "Awaiting delivery confirmation": 3, "Delivered": 4, "Read": 5, "Failed": 0}
    updated = 0
    with db_conn() as conn:
        for st in events:
            msg_id = str(st.get("wa_message_id") or "").strip()
            mapped = status_map.get(str(st.get("status") or "").lower())
            if not msg_id or not mapped:
                continue
            existing = conn.execute("SELECT id, status FROM whatsapp_deliveries WHERE wa_message_id=?", (msg_id,)).fetchone()
            if not existing:
                continue
            cur_status = existing["status"]
            if mapped != "Failed" and status_rank.get(mapped, 0) < status_rank.get(cur_status, 0):
                continue
            if mapped == "Failed" and cur_status in ("Delivered", "Read"):
                continue
            err_msg = str(st.get("error_message") or "")
            conn.execute(
                "UPDATE whatsapp_deliveries SET status=?, error_message=CASE WHEN ?='' THEN error_message ELSE ? END, updated_at=? WHERE id=?",
                (mapped, err_msg, err_msg, now_text(), existing["id"]),
            )
            updated += 1
    flash(f"Synced {updated} delivery status update(s) from webhook receiver.", "success")
    return redirect(request.referrer or url_for("whatsapp_automation_settings"))


def get_qr_profiles_for_billing(conn: sqlite3.Connection, billing_category: str) -> dict[str, Any]:
    rows = conn.execute("SELECT * FROM upi_qr_profiles WHERE is_active=1 ORDER BY display_name COLLATE NOCASE").fetchall()
    relevant = []
    for r in rows:
        try:
            cats = json.loads(r["categories"] or "[]")
        except Exception:
            cats = []
        if not cats or billing_category in cats or "General Payments" in cats:
            relevant.append({**dict(r), "categories_list": cats})
    default_row = conn.execute(
        "SELECT d.qr_profile_id FROM upi_qr_category_defaults d "
        "JOIN upi_qr_profiles q ON q.id=d.qr_profile_id "
        "WHERE d.category=? AND q.is_active=1",
        (billing_category,),
    ).fetchone()
    if not default_row and billing_category != "General Payments":
        default_row = conn.execute(
            "SELECT d.qr_profile_id FROM upi_qr_category_defaults d "
            "JOIN upi_qr_profiles q ON q.id=d.qr_profile_id "
            "WHERE d.category='General Payments' AND q.is_active=1",
        ).fetchone()
    return {
        "qr_profiles": relevant,
        "qr_default_id": int(default_row["qr_profile_id"]) if default_row else None,
        "qr_category": billing_category,
    }


def resolve_invoice_qr_selection(
    conn: sqlite3.Connection,
    form: Any,
    billing_category: str,
    payment_mode: str,
    existing_bill: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    empty = {
        "qr_profile_id": None,
        "qr_display_name_snapshot": "",
        "qr_account_holder_snapshot": "",
        "qr_upi_id_snapshot": "",
        "qr_category_snapshot": "",
        "qr_image_filename_snapshot": "",
        "qr_selected_at": "",
    }
    raw_choice = form.get("qr_profile_choice")
    if raw_choice is None:
        # Preserve existing historical QR snapshot if form didn't resubmit the field
        if existing_bill and existing_bill["qr_profile_id"] is not None:
            return {
                "qr_profile_id": existing_bill["qr_profile_id"],
                "qr_display_name_snapshot": existing_bill["qr_display_name_snapshot"] or "",
                "qr_account_holder_snapshot": existing_bill["qr_account_holder_snapshot"] or "",
                "qr_upi_id_snapshot": existing_bill["qr_upi_id_snapshot"] or "",
                "qr_category_snapshot": existing_bill["qr_category_snapshot"] or "",
                "qr_image_filename_snapshot": existing_bill["qr_image_filename_snapshot"] or "",
                "qr_selected_at": existing_bill["qr_selected_at"] or "",
            }
        return empty

    choice = str(raw_choice).strip()
    if choice in ("", "none"):
        return empty

    if choice == "default":
        if payment_mode != "UPI":
            return empty
        ctx = get_qr_profiles_for_billing(conn, billing_category)
        if not ctx["qr_default_id"]:
            return empty
        target_id = ctx["qr_default_id"]
    else:
        try:
            target_id = int(choice)
        except ValueError:
            raise ValueError("Invalid UPI QR selection.")

    # When editing, allow keeping the already-selected profile even if it was later deactivated
    if existing_bill and existing_bill["qr_profile_id"] == target_id:
        return {
            "qr_profile_id": existing_bill["qr_profile_id"],
            "qr_display_name_snapshot": existing_bill["qr_display_name_snapshot"] or "",
            "qr_account_holder_snapshot": existing_bill["qr_account_holder_snapshot"] or "",
            "qr_upi_id_snapshot": existing_bill["qr_upi_id_snapshot"] or "",
            "qr_category_snapshot": existing_bill["qr_category_snapshot"] or "",
            "qr_image_filename_snapshot": existing_bill["qr_image_filename_snapshot"] or "",
            "qr_selected_at": existing_bill["qr_selected_at"] or "",
        }

    prof = conn.execute("SELECT * FROM upi_qr_profiles WHERE id=? AND is_active=1", (target_id,)).fetchone()
    if not prof:
        raise ValueError("Selected UPI QR profile is inactive or does not exist.")
    return {
        "qr_profile_id": int(prof["id"]),
        "qr_display_name_snapshot": prof["display_name"],
        "qr_account_holder_snapshot": prof["account_holder_name"],
        "qr_upi_id_snapshot": prof["upi_id"] or "",
        "qr_category_snapshot": billing_category,
        "qr_image_filename_snapshot": prof["qr_image_filename"],
        "qr_selected_at": now_text(),
    }


@app.get("/upi-qr-images/<path:filename>")
def serve_upi_qr_image(filename: str):
    if "/" in filename or "\\" in filename or ".." in filename:
        abort(400)
    target = (UPI_QR_DIR / filename).resolve()
    if target.parent != UPI_QR_DIR.resolve() or not target.is_file():
        abort(404)
    return send_file(target)


@app.get("/settings/upi-qr")
def upi_qr_management():
    with db_conn() as conn:
        profiles = conn.execute("SELECT * FROM upi_qr_profiles ORDER BY is_active DESC, display_name COLLATE NOCASE").fetchall()
        defaults_rows = conn.execute("SELECT category, qr_profile_id FROM upi_qr_category_defaults").fetchall()
        defaults_map = {r["category"]: int(r["qr_profile_id"]) for r in defaults_rows}
        enriched = []
        for p in profiles:
            try:
                cats = json.loads(p["categories"] or "[]")
            except Exception:
                cats = []
            used_sales = conn.execute("SELECT COUNT(*) FROM sales WHERE qr_profile_id=?", (p["id"],)).fetchone()[0]
            used_svc = conn.execute("SELECT COUNT(*) FROM services WHERE qr_profile_id=?", (p["id"],)).fetchone()[0]
            enriched.append({
                **dict(p),
                "categories_list": cats,
                "usage_count": int(used_sales) + int(used_svc),
            })
    return render_template("upi_qr_management.html", profiles=enriched, categories=UPI_QR_CATEGORIES, defaults_map=defaults_map, cfg=get_upi_config())


@app.post("/settings/upi-qr/new")
def upi_qr_create():
    try:
        display_name = validate_label(request.form.get("display_name", ""), "QR display name", required=True, max_length=80)
        account_holder = validate_label(request.form.get("account_holder_name", ""), "UPI account holder name", required=True, max_length=80)
        raw_upi = request.form.get("upi_id", "").strip()
        responsible_person = str(request.form.get("responsible_person", "") or "").strip()[:80]
        notes = str(request.form.get("notes", "") or "").strip()[:500]
        selected_cats = [c for c in request.form.getlist("categories") if c in UPI_QR_CATEGORIES]
        if not selected_cats:
            selected_cats = ["General Payments"]

        filename, decoded = validate_and_save_qr_image(request.files.get("qr_image"), UPI_QR_DIR)
        upi_id = validate_upi_id(raw_upi or decoded.get("upi_id", ""), required=False)
        profile_code = f"QR-{uuid.uuid4().hex[:8].upper()}" if "uuid" in globals() else f"QR-{os.urandom(4).hex().upper()}"
        with db_conn() as conn:
            cur = conn.execute(
                "INSERT INTO upi_qr_profiles(profile_code,display_name,account_holder_name,upi_id,decoded_uri,qr_image_filename,responsible_person,categories,is_active,notes,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,1,?,?,?)",
                (
                    profile_code, display_name, account_holder, upi_id, decoded.get("uri", ""),
                    filename, responsible_person, json.dumps(selected_cats), notes, now_text(), now_text(),
                ),
            )
            new_id = int(cur.lastrowid)
            if request.form.get("set_default") == "1":
                for cat in selected_cats:
                    conn.execute(
                        "INSERT INTO upi_qr_category_defaults(category, qr_profile_id) VALUES(?,?) "
                        "ON CONFLICT(category) DO UPDATE SET qr_profile_id=excluded.qr_profile_id",
                        (cat, new_id),
                    )
        msg = f"UPI QR profile '{display_name}' added."
        if decoded.get("message") and not decoded.get("decoded"):
            msg += f" {decoded['message']}"
        flash(msg, "success")
    except (ValueError, sqlite3.Error, OSError) as exc:
        flash(str(exc), "error")
    return redirect(url_for("upi_qr_management"))


@app.post("/settings/upi-qr/<int:qr_id>/edit")
def upi_qr_edit(qr_id: int):
    try:
        with db_conn() as conn:
            existing = conn.execute("SELECT * FROM upi_qr_profiles WHERE id=?", (qr_id,)).fetchone()
            if not existing:
                abort(404)
            display_name = validate_label(request.form.get("display_name", ""), "QR display name", required=True, max_length=80)
            account_holder = validate_label(request.form.get("account_holder_name", ""), "UPI account holder name", required=True, max_length=80)
            raw_upi = request.form.get("upi_id", "").strip()
            responsible_person = str(request.form.get("responsible_person", "") or "").strip()[:80]
            notes = str(request.form.get("notes", "") or "").strip()[:500]
            selected_cats = [c for c in request.form.getlist("categories") if c in UPI_QR_CATEGORIES]
            if not selected_cats:
                selected_cats = ["General Payments"]

            filename = existing["qr_image_filename"]
            decoded_uri = existing["decoded_uri"] or ""
            uploaded = request.files.get("qr_image")
            if uploaded and uploaded.filename:
                filename, decoded = validate_and_save_qr_image(uploaded, UPI_QR_DIR)
                if decoded.get("uri"):
                    decoded_uri = decoded["uri"]
                if not raw_upi and decoded.get("upi_id"):
                    raw_upi = decoded["upi_id"]

            upi_id = validate_upi_id(raw_upi, required=False)
            conn.execute(
                "UPDATE upi_qr_profiles SET display_name=?,account_holder_name=?,upi_id=?,decoded_uri=?,qr_image_filename=?,responsible_person=?,categories=?,notes=?,updated_at=? WHERE id=?",
                (display_name, account_holder, upi_id, decoded_uri, filename, responsible_person, json.dumps(selected_cats), notes, now_text(), qr_id),
            )
        flash(f"UPI QR profile '{display_name}' updated.", "success")
    except (ValueError, sqlite3.Error, OSError) as exc:
        flash(str(exc), "error")
    return redirect(url_for("upi_qr_management"))


@app.post("/settings/upi-qr/<int:qr_id>/toggle")
def upi_qr_toggle(qr_id: int):
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM upi_qr_profiles WHERE id=?", (qr_id,)).fetchone()
        if not row:
            abort(404)
        new_active = 0 if row["is_active"] else 1
        conn.execute("UPDATE upi_qr_profiles SET is_active=?, updated_at=? WHERE id=?", (new_active, now_text(), qr_id))
        if not new_active:
            conn.execute("DELETE FROM upi_qr_category_defaults WHERE qr_profile_id=?", (qr_id,))
    flash(f"UPI QR '{row['display_name']}' {'restored' if new_active else 'deactivated'}.", "success")
    return redirect(url_for("upi_qr_management"))


@app.post("/settings/upi-qr/<int:qr_id>/delete")
def upi_qr_delete(qr_id: int):
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM upi_qr_profiles WHERE id=?", (qr_id,)).fetchone()
        if not row:
            abort(404)
        used_sales = conn.execute("SELECT COUNT(*) FROM sales WHERE qr_profile_id=?", (qr_id,)).fetchone()[0]
        used_svc = conn.execute("SELECT COUNT(*) FROM services WHERE qr_profile_id=?", (qr_id,)).fetchone()[0]
        if used_sales or used_svc:
            flash("This QR profile is referenced by existing invoices and cannot be deleted. Deactivate it instead.", "error")
            return redirect(url_for("upi_qr_management"))
        conn.execute("DELETE FROM upi_qr_category_defaults WHERE qr_profile_id=?", (qr_id,))
        conn.execute("DELETE FROM upi_qr_profiles WHERE id=?", (qr_id,))
    flash(f"UPI QR '{row['display_name']}' deleted.", "success")
    return redirect(url_for("upi_qr_management"))


@app.post("/settings/upi-qr/defaults")
def upi_qr_defaults():
    try:
        with db_conn() as conn:
            for cat in UPI_QR_CATEGORIES:
                raw_id = request.form.get(f"default_{cat}", "").strip()
                if not raw_id:
                    conn.execute("DELETE FROM upi_qr_category_defaults WHERE category=?", (cat,))
                    continue
                qr_id = int(raw_id)
                prof = conn.execute("SELECT id FROM upi_qr_profiles WHERE id=? AND is_active=1", (qr_id,)).fetchone()
                if not prof:
                    raise ValueError(f"Default QR for {cat} must be an active QR profile.")
                conn.execute(
                    "INSERT INTO upi_qr_category_defaults(category, qr_profile_id) VALUES(?,?) "
                    "ON CONFLICT(category) DO UPDATE SET qr_profile_id=excluded.qr_profile_id",
                    (cat, qr_id),
                )
        flash("Category default QR profiles saved.", "success")
    except (ValueError, sqlite3.Error) as exc:
        flash(str(exc), "error")
    return redirect(url_for("upi_qr_management"))


@app.route("/settings/gst", methods=["GET", "POST"])
def business_gst_settings():
    keys = [
        "legal_business_name", "gst_registered", "gstin", "gst_registration_type",
        "shop_state", "gst_state_code", "principal_place_of_business",
        "gst_price_basis", "gst_rates_list",
    ]
    if request.method == "POST":
        try:
            legal_name = validate_label(request.form.get("legal_business_name", ""), "Legal business name", required=True, max_length=120)
            reg_type = request.form.get("gst_registration_type", "Regular").strip()
            if reg_type not in ALLOWED_GST_REG_TYPES:
                raise ValueError("Select a valid GST registration type (Regular, Composition, or Unregistered).")
            gst_registered = "1" if (request.form.get("gst_registered") == "1" and reg_type != "Unregistered") else "0"
            gstin = validate_gstin(request.form.get("gstin", ""))
            if gst_registered == "1" and not gstin:
                raise ValueError("Enter a valid 15-character GSTIN when GST registered is enabled.")
            shop_state = validate_indian_state(request.form.get("shop_state", "Karnataka"), "State of registration", required=True)
            state_code = INDIAN_STATE_CODES.get(shop_state, request.form.get("gst_state_code", "").strip()[:2])
            principal_place = request.form.get("principal_place_of_business", "").strip()[:300]
            price_basis = (request.form.get("gst_price_basis", "exclusive") or "exclusive").strip().lower()
            if price_basis not in ("exclusive", "inclusive"):
                price_basis = "exclusive"
            raw_gst_rates = request.form.get("gst_rates_list", "0, 5, 12, 18, 28").strip()[:120]
            parsed_rates = []
            for tok in re.split(r"[,;\s]+", raw_gst_rates):
                tok = tok.strip().rstrip("%")
                if not tok:
                    continue
                val = round(float(tok), 2)
                if val < 0 or val > 100:
                    raise ValueError("GST rate options must be between 0 and 100.")
                if val not in parsed_rates:
                    parsed_rates.append(val)
            gst_rates_list = ", ".join(str(int(r)) if r.is_integer() else f"{r:g}" for r in sorted(parsed_rates)) or "0, 5, 12, 18, 28"
            for k, v in {
                "legal_business_name": legal_name,
                "gst_registered": gst_registered,
                "gstin": gstin,
                "gst_registration_type": reg_type,
                "shop_state": shop_state,
                "gst_state_code": state_code,
                "principal_place_of_business": principal_place,
                "gst_price_basis": price_basis,
                "gst_rates_list": gst_rates_list,
            }.items():
                set_setting(k, v)
            flash("Business GST Configuration saved.", "success")
            return redirect(url_for("business_gst_settings"))
        except ValueError as exc:
            errs = coerce_validation_errors(exc, "Business GST Configuration")
            values = {k: request.form.get(k, get_setting(k, "")) for k in keys}
            values["gst_registered"] = "1" if request.form.get("gst_registered") == "1" else "0"
            return render_template("gst_settings.html", values=values, reg_types=ALLOWED_GST_REG_TYPES, state_codes=INDIAN_STATE_CODES, form_errors=errs), 422
    values = {k: get_setting(k, "") for k in keys}
    return render_template("gst_settings.html", values=values, reg_types=ALLOWED_GST_REG_TYPES, state_codes=INDIAN_STATE_CODES)


@app.route("/settings/service-charges", methods=["GET", "POST"])
def service_charges_master():
    if request.method == "POST":
        action = request.form.get("action", "create")
        try:
            with db_conn() as conn:
                if action == "toggle":
                    sc_id = int(request.form.get("sc_id", "0"))
                    row = conn.execute("SELECT is_active FROM service_charges_master WHERE id=?", (sc_id,)).fetchone()
                    if row:
                        conn.execute("UPDATE service_charges_master SET is_active=?, updated_at=? WHERE id=?", (0 if row["is_active"] else 1, now_text(), sc_id))
                    flash("Service charge status updated.", "success")
                    return redirect(url_for("service_charges_master"))

                sname = validate_label(request.form.get("service_name", ""), "Service name", required=True, max_length=80)
                desc = str(request.form.get("description", "") or "").strip()[:200]
                sac = validate_hsn_code(request.form.get("sac_code", ""))
                tclass = validate_tax_classification(request.form.get("tax_classification", "Taxable"))
                grate = validate_gst_rate(request.form.get("gst_rate", "0"), tclass)
                def_amt = amount_value(request.form.get("default_amount", "0"), "Default amount")
                ts = now_text()
                conn.execute(
                    "INSERT INTO service_charges_master(service_name,description,sac_code,tax_classification,gst_rate,default_amount,is_active,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,1,?,?) "
                    "ON CONFLICT(service_name) DO UPDATE SET description=excluded.description,sac_code=excluded.sac_code,"
                    "tax_classification=excluded.tax_classification,gst_rate=excluded.gst_rate,default_amount=excluded.default_amount,updated_at=excluded.updated_at",
                    (sname, desc, sac, tclass, grate, def_amt, ts, ts),
                )
            flash(f"Service charge '{sname}' saved.", "success")
            return redirect(url_for("service_charges_master"))
        except (ValueError, sqlite3.Error) as exc:
            errs = coerce_validation_errors(exc, "Service Charges Master")
            with db_conn() as conn:
                items = conn.execute("SELECT * FROM service_charges_master ORDER BY is_active DESC, service_name COLLATE NOCASE").fetchall()
            return render_template("service_charges.html", items=items, form_errors=errs, draft=FormObj(request.form)), 422
    with db_conn() as conn:
        items = conn.execute("SELECT * FROM service_charges_master ORDER BY is_active DESC, service_name COLLATE NOCASE").fetchall()
    return render_template("service_charges.html", items=items)


@app.route("/settings/upi", methods=["GET", "POST"])
def upi_payment_settings():
    if request.method == "POST":
        action = request.form.get("action", "save")
        try:
            if action == "remove_static_qr":
                old_fn = get_setting("upi_static_qr_filename", "").strip()
                if old_fn:
                    old_path = (INSTANCE_DIR / old_fn).resolve()
                    if old_path.parent == INSTANCE_DIR.resolve() and old_path.is_file():
                        old_path.unlink()
                set_setting("upi_static_qr_filename", "")
                flash("Static UPI QR image removed.", "success")
                return redirect(url_for("upi_qr_management") + "#preferences")

            upi_enabled = request.form.get("upi_enabled") == "1"
            raw_vpa = request.form.get("upi_id", "").strip()
            payee_name = validate_label(request.form.get("upi_payee_name", ""), "Payee name", required=False, max_length=80)
            biz_name = validate_label(request.form.get("upi_business_display_name", ""), "Business display name", required=False, max_length=100)

            uploaded = request.files.get("upi_static_qr")
            static_fn = get_setting("upi_static_qr_filename", "").strip()
            if uploaded and uploaded.filename:
                ext = Path(uploaded.filename).suffix.lower()
                if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
                    raise ValueError("Static UPI QR image must be PNG, JPG, or WEBP.")
                target_name = f"upi_static_qr{ext}"
                target_path = (INSTANCE_DIR / target_name).resolve()
                INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
                uploaded.save(target_path)
                if not target_path.is_file() or target_path.stat().st_size == 0:
                    raise ValueError("Uploaded static QR image is empty.")
                static_fn = target_name

            clean_vpa = validate_upi_id(raw_vpa, required=bool(upi_enabled and not static_fn))
            set_setting("upi_enabled", "1" if upi_enabled else "0")
            set_setting("upi_id", clean_vpa)
            set_setting("upi_payee_name", payee_name)
            set_setting("upi_business_display_name", biz_name)
            set_setting("upi_static_qr_filename", static_fn)
            flash("UPI Payment Settings saved locally.", "success")
            return redirect(url_for("upi_qr_management") + "#preferences")
        except (ValueError, OSError) as exc:
            flash(str(exc), "error")
            return redirect(url_for("upi_qr_management") + "#preferences")

    return redirect(url_for("upi_qr_management") + "#preferences")


@app.get("/settings/upi/static-qr")
def upi_static_qr_preview():
    cfg = get_upi_config()
    path = cfg.get("static_qr_path")
    if not path or not path.is_file():
        abort(404)
    return send_file(path)


# ── Job Card Management Module ────────────────────────────────────────────────

STANDARD_JOB_CHECKLIST = (
    "Engine Oil Level Check",
    "Air Filter Cleaning",
    "Tappet Clearance Check / Adjustment",
    "Spark Plug Cleaning & Gap Adjustment",
    "Carburetor Tuning",
    "Clutch Inspection & Adjustment",
    "Drive Chain Cleaning & Adjustment",
    "Brake Wear Inspection & Adjustment",
    "Battery Electrolyte Level Check / Top Up",
    "Fuel Strainer Cleaning",
    "Engine Oil Filter Cleaning (Alternate Service)",
    "Electrical Check",
    "Cables Operation Check",
    "Nuts, Bolts & Fasteners Check",
)

RECEIPT_CONDITION_ITEMS = (
    ("Headlight", "condition"),
    ("Tail Light", "condition"),
    ("Brake Light", "condition"),
    ("Indicators", "condition"),
    ("Pilot Light", "condition"),
    ("Battery", "yesno"),
    ("Tool Kit", "yesno"),
    ("Left Rear View Mirror", "condition"),
    ("Right Rear View Mirror", "condition"),
    ("Existing Dents", "yesno"),
    ("Existing Scratches", "yesno"),
    ("Choke Cap", "yesno"),
)

CONDITION_CHOICES = ("Good", "Not Working", "Damaged", "Missing", "Not Applicable")
YESNO_CHOICES = ("Yes", "No", "Not Applicable")
FUEL_LEVEL_CHOICES = ("E", "1/4", "1/2", "3/4", "F")
DAMAGE_AREAS = ("Mud Guard", "Visor", "Shield Right", "Shield Left", "Cowl", "Tank")
JOB_CARD_STATUSES = (
    "Received",
    "Under Inspection",
    "Awaiting Customer Approval",
    "In Progress",
    "Waiting for Parts",
    "Ready for Delivery",
    "Delivered",
    "Cancelled",
)


def _split_csv_list(raw: str) -> list[str]:
    return [x.strip() for x in str(raw or "").split(",") if x.strip()]


def get_jc_settings() -> dict[str, str]:
    keys = (
        "jc_damage_declaration", "jc_delivery_acknowledgment",
        "jc_operating_hours", "jc_lunch_timing",
        "jc_oil_brands", "jc_mechanics_list", "jc_supervisors_list",
    )
    return {k: get_setting(k, "") for k in keys}


def next_job_card_number(conn: sqlite3.Connection) -> int:
    """Allocate a strictly sequential numeric Job Card number (1, 2, 3...) inside the active transaction."""
    conn.execute("INSERT OR IGNORE INTO job_card_sequence(id, last_number) VALUES(1, 0)")
    row = conn.execute("UPDATE job_card_sequence SET last_number = last_number + 1 WHERE id = 1 RETURNING last_number").fetchone()
    return int(row[0])


def find_or_create_vehicle(
    conn: sqlite3.Connection,
    *,
    customer_id: int | None,
    registration_no: str,
    model: str,
    colour: str = "",
    key_no: str = "",
    engine_no: str = "",
    frame_no: str = "",
    date_of_sale: str = "",
    history_card_no: str = "",
    last_km: str = "",
) -> int:
    existing = conn.execute("SELECT * FROM vehicles WHERE registration_no=?", (registration_no,)).fetchone()
    ts = now_text()
    if existing:
        conn.execute(
            "UPDATE vehicles SET customer_id=COALESCE(?, customer_id), model=CASE WHEN ?='' THEN model ELSE ? END, "
            "colour=CASE WHEN ?='' THEN colour ELSE ? END, key_no=CASE WHEN ?='' THEN key_no ELSE ? END, "
            "engine_no=CASE WHEN ?='' THEN engine_no ELSE ? END, frame_no=CASE WHEN ?='' THEN frame_no ELSE ? END, "
            "date_of_sale=CASE WHEN ?='' THEN date_of_sale ELSE ? END, history_card_no=CASE WHEN ?='' THEN history_card_no ELSE ? END, "
            "last_km=CASE WHEN ?='' THEN last_km ELSE ? END, updated_at=? WHERE id=?",
            (
                customer_id, model, model, colour, colour, key_no, key_no,
                engine_no, engine_no, frame_no, frame_no, date_of_sale, date_of_sale,
                history_card_no, history_card_no, last_km, last_km, ts, existing["id"],
            ),
        )
        return int(existing["id"])
    cur = conn.execute(
        "INSERT INTO vehicles(customer_id,registration_no,model,colour,key_no,engine_no,frame_no,date_of_sale,history_card_no,last_km,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (customer_id, registration_no, model, colour, key_no, engine_no, frame_no, date_of_sale, history_card_no, last_km, ts, ts),
    )
    return int(cur.lastrowid)


def get_vehicle_repair_history(conn: sqlite3.Connection, registration_no: str, exclude_service_id: int | None = None) -> list[dict[str, Any]]:
    reg = re.sub(r"[\s-]", "", str(registration_no or "").strip().upper())
    if not reg:
        return []
    rows = conn.execute(
        "SELECT s.id, s.service_date, s.invoice_no, s.job_card_no, s.job_card_id, jc.job_card_number "
        "FROM services s LEFT JOIN job_cards jc ON jc.id=s.job_card_id "
        "WHERE UPPER(REPLACE(REPLACE(s.vehicle_no,' ',''),'-',''))=? "
        "AND (? IS NULL OR s.id!=?) "
        "ORDER BY s.service_date DESC, s.id DESC LIMIT 2",
        (reg, exclude_service_id, exclude_service_id),
    ).fetchall()
    history = []
    for r in rows:
        items = conn.execute("SELECT item_name FROM service_items WHERE service_id=? ORDER BY id LIMIT 4", (r["id"],)).fetchall()
        summary = ", ".join(it["item_name"] for it in items) or "General service"
        history.append({
            "service_date": r["service_date"],
            "invoice_no": r["invoice_no"],
            "jc_num": r["job_card_number"] or "",
            "summary": summary,
        })
    return history


def _load_job_card_bundle(conn: sqlite3.Connection, jc_id: int) -> dict[str, Any] | None:
    jc = conn.execute("SELECT * FROM job_cards WHERE id=?", (jc_id,)).fetchone()
    if not jc:
        return None
    std_jobs = conn.execute("SELECT * FROM job_card_standard_jobs WHERE job_card_id=? ORDER BY job_order", (jc_id,)).fetchall()
    add_jobs = conn.execute("SELECT * FROM job_card_additional_jobs WHERE job_card_id=? ORDER BY id", (jc_id,)).fetchall()
    inspections = conn.execute("SELECT * FROM job_card_vehicle_inspections WHERE job_card_id=? ORDER BY id", (jc_id,)).fetchall()
    damages = conn.execute("SELECT * FROM job_card_damages WHERE job_card_id=? ORDER BY id", (jc_id,)).fetchall()
    delivery = conn.execute("SELECT * FROM job_card_delivery WHERE job_card_id=?", (jc_id,)).fetchone()
    activity = conn.execute("SELECT * FROM job_card_activity_history WHERE job_card_id=? ORDER BY id DESC", (jc_id,)).fetchall()
    shares = conn.execute("SELECT * FROM job_card_document_sharing WHERE job_card_id=? ORDER BY id DESC", (jc_id,)).fetchall()
    linked_service = None
    linked_service_items = []
    if jc["linked_service_id"]:
        linked_service = conn.execute("SELECT * FROM services WHERE id=?", (jc["linked_service_id"],)).fetchone()
        linked_service_items = conn.execute(
            "SELECT si.*, COALESCE(p.part_no, '') AS part_no "
            "FROM service_items si LEFT JOIN parts p ON p.id=si.part_id "
            "WHERE si.service_id=? ORDER BY si.id",
            (jc["linked_service_id"],),
        ).fetchall()
    history = get_vehicle_repair_history(conn, jc["registration_no"], exclude_service_id=jc["linked_service_id"])
    return {
        "jc": jc,
        "std_jobs": std_jobs,
        "add_jobs": add_jobs,
        "inspections": inspections,
        "damages": damages,
        "delivery": delivery,
        "activity": activity,
        "shares": shares,
        "linked_service": linked_service,
        "linked_service_items": linked_service_items,
        "repair_history": history,
    }


def _ensure_job_card_pdf_for_bundle(bundle: dict[str, Any]) -> Path:
    return generate_job_card_pdf(
        bundle["jc"],
        bundle["std_jobs"],
        bundle["add_jobs"],
        bundle["inspections"],
        bundle["damages"],
        bundle["repair_history"],
        bundle["delivery"],
        get_shop_dict(),
        get_jc_settings(),
        JOB_CARDS_DIR,
        linked_service=bundle.get("linked_service"),
        linked_service_items=bundle.get("linked_service_items") or [],
    )


def _save_job_card_children(conn: sqlite3.Connection, jc_id: int, form: Any) -> None:
    conn.execute("DELETE FROM job_card_standard_jobs WHERE job_card_id=?", (jc_id,))
    for idx, jname in enumerate(STANDARD_JOB_CHECKLIST, start=1):
        req = 1 if form.get(f"std_req_{idx}") == "1" else 0
        comp = 1 if form.get(f"std_comp_{idx}") == "1" else 0
        na = 1 if form.get(f"std_na_{idx}") == "1" else 0
        if na:
            req = 0
            comp = 0
        conn.execute(
            "INSERT INTO job_card_standard_jobs(job_card_id,job_order,job_name,requested,completed,not_applicable) VALUES(?,?,?,?,?,?)",
            (jc_id, idx, jname, req, comp, na),
        )

    conn.execute("DELETE FROM job_card_additional_jobs WHERE job_card_id=?", (jc_id,))
    add_descs = form.getlist("additional_job_desc")
    for idx, desc in enumerate(add_descs):
        clean_desc = str(desc or "").strip()[:200]
        if clean_desc:
            comp = 1 if form.get(f"additional_job_comp_{idx}") == "1" else 0
            conn.execute(
                "INSERT INTO job_card_additional_jobs(job_card_id,description,completed) VALUES(?,?,?)",
                (jc_id, clean_desc, comp),
            )

    conn.execute("DELETE FROM job_card_vehicle_inspections WHERE job_card_id=?", (jc_id,))
    for item_name, kind_type in RECEIPT_CONDITION_ITEMS:
        key = re.sub(r"[^a-z0-9]+", "_", item_name.lower()).strip("_")
        default_val = "Yes" if kind_type == "yesno" else "Good"
        val = str(form.get(f"insp_{key}", default_val) or default_val).strip()[:40]
        allowed = YESNO_CHOICES if kind_type == "yesno" else CONDITION_CHOICES
        if val not in allowed:
            val = default_val
        conn.execute(
            "INSERT INTO job_card_vehicle_inspections(job_card_id,item_name,item_value,notes) VALUES(?,?,?,?)",
            (jc_id, item_name, val, ""),
        )

    conn.execute("DELETE FROM job_card_damages WHERE job_card_id=?", (jc_id,))
    for area in DAMAGE_AREAS:
        key = re.sub(r"[^a-z0-9]+", "_", area.lower()).strip("_")
        dent = 1 if form.get(f"dmg_dent_{key}") == "1" else 0
        scratch = 1 if form.get(f"dmg_scratch_{key}") == "1" else 0
        note = str(form.get(f"dmg_note_{key}", "") or "").strip()[:120]
        conn.execute(
            "INSERT INTO job_card_damages(job_card_id,area_name,has_dent,has_scratch,notes) VALUES(?,?,?,?,?)",
            (jc_id, area, dent, scratch, note),
        )


def _validate_job_card_header(form: Any) -> dict[str, Any]:
    customer_name = validate_person_name(form.get("customer_name", ""), "Customer name", required=True)
    mobile_number = validate_mobile(form.get("mobile_number", ""), "Mobile number")
    office_phone = re.sub(r"[^\d+\- ]", "", str(form.get("office_phone", "") or "").strip())[:20]
    residential_phone = re.sub(r"[^\d+\- ]", "", str(form.get("residential_phone", "") or "").strip())[:20]
    email_address = str(form.get("email_address", "") or "").strip()[:120]
    if email_address and "@" not in email_address:
        raise ValueError("Enter a valid email address.")
    customer_address = str(form.get("customer_address", "") or "").strip()[:200]
    good_life_holder = 1 if form.get("good_life_holder") == "1" else 0

    warranty_type = str(form.get("warranty_type", "Post Warranty") or "Post Warranty").strip()
    if warranty_type not in ("Warranty", "Post Warranty"):
        raise ValueError("Select either Warranty or Post Warranty.")
    job_card_date = validate_iso_date(form.get("job_card_date", ""), "Job Card date", default_today=True)
    time_in = str(form.get("time_in", "") or datetime.now().strftime("%I:%M %p")).strip()[:20]

    registration_no = validate_vehicle_number(form.get("registration_no", ""), required=True)
    vehicle_model = validate_label(form.get("vehicle_model", ""), "Motorcycle model", required=True, max_length=60)
    vehicle_colour = str(form.get("vehicle_colour", "") or "").strip()[:30]
    key_number = str(form.get("key_number", "") or "").strip()[:30]
    km_reading = validate_kilometres(form.get("km_reading", ""))
    engine_no = re.sub(r"[^A-Za-z0-9\-]", "", str(form.get("engine_no", "") or "").strip().upper())[:40]
    frame_no = re.sub(r"[^A-Za-z0-9\-]", "", str(form.get("frame_no", "") or "").strip().upper())[:40]
    raw_dos = str(form.get("date_of_sale", "") or "").strip()
    date_of_sale = validate_iso_date(raw_dos, "Date of sale") if raw_dos else ""
    history_card_no = str(form.get("history_card_no", "") or "").strip()[:40]

    oil_change_required = 1 if form.get("oil_change_required") == "1" else 0
    oil_type = str(form.get("oil_type", "") or "").strip()[:40]
    oil_brand = str(form.get("oil_brand", "Hero Genuine Oil 4T Plus") or "").strip()[:80]
    oil_grade = str(form.get("oil_grade", "") or "").strip()[:30]
    oil_qty = str(form.get("oil_qty", "") or "").strip()[:20]
    raw_oil_pid = str(form.get("oil_part_id", "") or "").strip()
    oil_part_id = int(raw_oil_pid) if raw_oil_pid.isdigit() else None
    oil_notes = str(form.get("oil_notes", "") or "").strip()[:200]

    supervisor_comments = str(form.get("supervisor_comments", "") or "").strip()[:400]
    fuel_level = str(form.get("fuel_level", "1/2") or "1/2").strip()
    if fuel_level not in FUEL_LEVEL_CHOICES:
        fuel_level = "1/2"
    dents_notes = str(form.get("dents_notes", "") or "").strip()[:200]
    scratches_notes = str(form.get("scratches_notes", "") or "").strip()[:200]
    other_observations = str(form.get("other_observations", "") or "").strip()[:200]

    accessories = [x.strip()[:50] for x in form.getlist("accessories") if x.strip()]
    extra_acc = str(form.get("accessories_other", "") or "").strip()
    if extra_acc:
        for tok in extra_acc.split(","):
            if tok.strip():
                accessories.append(tok.strip()[:50])

    raw_exp_date = str(form.get("expected_delivery_date", "") or "").strip()
    expected_delivery_date = validate_iso_date(raw_exp_date, "Expected delivery date") if raw_exp_date else ""
    expected_delivery_time = str(form.get("expected_delivery_time", "") or "").strip()[:20]
    mechanic_name = str(form.get("mechanic_name", "") or "").strip()[:60]
    supervisor_name = str(form.get("supervisor_name", "") or "").strip()[:60]

    return {
        "job_card_date": job_card_date,
        "time_in": time_in,
        "warranty_type": warranty_type,
        "customer_name": customer_name,
        "good_life_holder": good_life_holder,
        "customer_address": customer_address,
        "office_phone": office_phone,
        "residential_phone": residential_phone,
        "mobile_number": mobile_number,
        "email_address": email_address,
        "vehicle_model": vehicle_model,
        "vehicle_colour": vehicle_colour,
        "key_number": key_number,
        "registration_no": registration_no,
        "km_reading": km_reading,
        "engine_no": engine_no,
        "frame_no": frame_no,
        "date_of_sale": date_of_sale,
        "history_card_no": history_card_no,
        "oil_change_required": oil_change_required,
        "oil_type": oil_type,
        "oil_brand": oil_brand,
        "oil_grade": oil_grade,
        "oil_qty": oil_qty,
        "oil_part_id": oil_part_id,
        "oil_notes": oil_notes,
        "supervisor_comments": supervisor_comments,
        "fuel_level": fuel_level,
        "dents_notes": dents_notes,
        "scratches_notes": scratches_notes,
        "other_observations": other_observations,
        "accessories_json": json.dumps(accessories),
        "expected_delivery_date": expected_delivery_date,
        "expected_delivery_time": expected_delivery_time,
        "mechanic_name": mechanic_name,
        "supervisor_name": supervisor_name,
    }


@app.get("/api/job-cards/lookup")
def job_card_lookup_api():
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify({"matches": []})
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT v.id AS vehicle_id, v.registration_no, v.model, v.colour, v.key_no, v.engine_no, v.frame_no, v.date_of_sale, v.history_card_no, v.last_km, "
            "c.id AS customer_id, c.name AS customer_name, c.phone AS mobile_number, c.address AS customer_address "
            "FROM vehicles v LEFT JOIN customers c ON c.id=v.customer_id "
            "WHERE v.registration_no LIKE ? OR c.name LIKE ? OR c.phone LIKE ? "
            "ORDER BY v.updated_at DESC LIMIT 10",
            (f"%{q}%", f"%{q}%", f"%{q}%"),
        ).fetchall()
        matches = [dict(r) for r in rows]
        if not matches:
            custs = conn.execute(
                "SELECT id AS customer_id, name AS customer_name, phone AS mobile_number, address AS customer_address FROM customers WHERE name LIKE ? OR phone LIKE ? ORDER BY id DESC LIMIT 10",
                (f"%{q}%", f"%{q}%"),
            ).fetchall()
            matches = [dict(c) for c in custs]
    return jsonify({"matches": matches})


@app.get("/job-cards/dashboard")
def job_card_dashboard():
    today_str = date.today().isoformat()
    with db_conn() as conn:
        counts = {
            "received_today": conn.execute("SELECT COUNT(*) FROM job_cards WHERE job_card_date=?", (today_str,)).fetchone()[0],
            "open_total": conn.execute("SELECT COUNT(*) FROM job_cards WHERE status NOT IN ('Delivered','Cancelled')").fetchone()[0],
            "under_inspection": conn.execute("SELECT COUNT(*) FROM job_cards WHERE status='Under Inspection'").fetchone()[0],
            "awaiting_approval": conn.execute("SELECT COUNT(*) FROM job_cards WHERE status='Awaiting Customer Approval'").fetchone()[0],
            "in_progress": conn.execute("SELECT COUNT(*) FROM job_cards WHERE status='In Progress'").fetchone()[0],
            "waiting_parts": conn.execute("SELECT COUNT(*) FROM job_cards WHERE status='Waiting for Parts'").fetchone()[0],
            "ready_delivery": conn.execute("SELECT COUNT(*) FROM job_cards WHERE status='Ready for Delivery'").fetchone()[0],
            "delivered_today": conn.execute("SELECT COUNT(*) FROM job_card_delivery WHERE actual_delivery_date=?", (today_str,)).fetchone()[0],
        }
        recent = conn.execute("SELECT * FROM job_cards ORDER BY job_card_number DESC LIMIT 15").fetchall()
    return render_template("job_card_dashboard.html", counts=counts, recent=recent)


@app.get("/job-cards")
def job_cards_list():
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "").strip()
    mechanic = request.args.get("mechanic", "").strip()
    bucket = request.args.get("bucket", "").strip()
    date_from = request.args.get("from", "").strip()
    date_to = request.args.get("to", "").strip()

    sql = "SELECT jc.*, s.invoice_no AS linked_invoice_no FROM job_cards jc LEFT JOIN services s ON s.id=jc.linked_service_id WHERE 1=1"
    params: list[Any] = []
    if q:
        if q.isdigit():
            sql += " AND (jc.job_card_number=? OR jc.mobile_number LIKE ? OR jc.registration_no LIKE ?)"
            params.extend([int(q), f"%{q}%", f"%{q}%"])
        else:
            sql += " AND (jc.customer_name LIKE ? OR jc.mobile_number LIKE ? OR jc.registration_no LIKE ? OR jc.vehicle_model LIKE ? OR jc.mechanic_name LIKE ?)"
            params.extend([f"%{q}%"] * 5)
    if status and status in JOB_CARD_STATUSES:
        sql += " AND jc.status=?"
        params.append(status)
    if mechanic:
        sql += " AND jc.mechanic_name=?"
        params.append(mechanic)
    if bucket == "pending":
        sql += " AND jc.status NOT IN ('Delivered','Cancelled')"
    elif bucket == "delivered":
        sql += " AND jc.status='Delivered'"
    if date_from:
        sql += " AND jc.job_card_date>=?"
        params.append(date_from)
    if date_to:
        sql += " AND jc.job_card_date<=?"
        params.append(date_to)
    sql += " ORDER BY jc.job_card_number DESC LIMIT 200"

    with db_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return render_template(
        "job_cards.html",
        job_cards=rows,
        q=q,
        status=status,
        mechanic=mechanic,
        bucket=bucket,
        date_from=date_from,
        date_to=date_to,
        statuses=JOB_CARD_STATUSES,
        mechanics=_split_csv_list(get_setting("jc_mechanics_list", "")),
    )


def _job_card_form_context(conn: sqlite3.Connection, jc_bundle: dict[str, Any] | None = None) -> dict[str, Any]:
    parts = conn.execute("SELECT id, part_no, name, brand, qty, unit FROM parts ORDER BY name").fetchall()
    return {
        "bundle": jc_bundle,
        "standard_jobs_list": STANDARD_JOB_CHECKLIST,
        "receipt_items": RECEIPT_CONDITION_ITEMS,
        "condition_choices": CONDITION_CHOICES,
        "yesno_choices": YESNO_CHOICES,
        "fuel_choices": FUEL_LEVEL_CHOICES,
        "damage_areas": DAMAGE_AREAS,
        "oil_brands": _split_csv_list(get_setting("jc_oil_brands", "")),
        "mechanics": _split_csv_list(get_setting("jc_mechanics_list", "")),
        "supervisors": _split_csv_list(get_setting("jc_supervisors_list", "")),
        "oil_parts": parts,
        "default_time_in": datetime.now().strftime("%I:%M %p"),
        "jc_settings": get_jc_settings(),
    }


@app.route("/job-cards/new", methods=["GET", "POST"])
def job_card_new():
    if request.method == "POST":
        try:
            clean = _validate_job_card_header(request.form)
            ts = now_text()
            with db_conn() as conn:
                jc_num = next_job_card_number(conn)
                cust_id = find_or_create_customer(clean["customer_name"], clean["mobile_number"], clean["customer_address"], conn)
                veh_id = find_or_create_vehicle(
                    conn,
                    customer_id=cust_id,
                    registration_no=clean["registration_no"],
                    model=clean["vehicle_model"],
                    colour=clean["vehicle_colour"],
                    key_no=clean["key_number"],
                    engine_no=clean["engine_no"],
                    frame_no=clean["frame_no"],
                    date_of_sale=clean["date_of_sale"],
                    history_card_no=clean["history_card_no"],
                    last_km=clean["km_reading"],
                )
                cur = conn.execute(
                    "INSERT INTO job_cards(job_card_number,job_card_date,time_in,warranty_type,customer_id,vehicle_id,"
                    "customer_name,good_life_holder,customer_address,office_phone,residential_phone,mobile_number,email_address,"
                    "vehicle_model,vehicle_colour,key_number,registration_no,km_reading,engine_no,frame_no,date_of_sale,history_card_no,"
                    "oil_change_required,oil_type,oil_brand,oil_grade,oil_qty,oil_part_id,oil_notes,supervisor_comments,"
                    "fuel_level,dents_notes,scratches_notes,other_observations,accessories_json,"
                    "expected_delivery_date,expected_delivery_time,mechanic_name,supervisor_name,status,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        jc_num, clean["job_card_date"], clean["time_in"], clean["warranty_type"], cust_id, veh_id,
                        clean["customer_name"], clean["good_life_holder"], clean["customer_address"], clean["office_phone"],
                        clean["residential_phone"], clean["mobile_number"], clean["email_address"],
                        clean["vehicle_model"], clean["vehicle_colour"], clean["key_number"], clean["registration_no"],
                        clean["km_reading"], clean["engine_no"], clean["frame_no"], clean["date_of_sale"], clean["history_card_no"],
                        clean["oil_change_required"], clean["oil_type"], clean["oil_brand"], clean["oil_grade"], clean["oil_qty"],
                        clean["oil_part_id"], clean["oil_notes"], clean["supervisor_comments"],
                        clean["fuel_level"], clean["dents_notes"], clean["scratches_notes"], clean["other_observations"],
                        clean["accessories_json"], clean["expected_delivery_date"], clean["expected_delivery_time"],
                        clean["mechanic_name"], clean["supervisor_name"], "Received", ts, ts,
                    ),
                )
                jc_id = int(cur.lastrowid)
                _save_job_card_children(conn, jc_id, request.form)
                conn.execute(
                    "INSERT INTO job_card_activity_history(job_card_id,previous_status,new_status,changed_at,operator_name,remarks) VALUES(?,?,?,?,?,?)",
                    (jc_id, "", "Received", ts, clean["supervisor_name"] or "Service Advisor", "Job Card created"),
                )
                bundle = _load_job_card_bundle(conn, jc_id)
            if bundle:
                _ensure_job_card_pdf_for_bundle(bundle)
            flash(f"Job Card #{jc_num} created successfully.", "success")
            return redirect(url_for("job_card_detail", jc_id=jc_id))
        except (ValueError, sqlite3.Error) as exc:
            errs = coerce_validation_errors(exc, "Job Card")
            with db_conn() as conn:
                ctx = _job_card_form_context(conn)
            ctx["bundle"] = restore_job_card_bundle(
                request.form,
                STANDARD_JOB_CHECKLIST,
                RECEIPT_CONDITION_ITEMS,
                DAMAGE_AREAS,
            )
            return render_template("job_card_form.html", **ctx, form_errors=errs), 422
    with db_conn() as conn:
        ctx = _job_card_form_context(conn)
    return render_template("job_card_form.html", **ctx)


@app.route("/job-cards/<int:jc_id>/edit", methods=["GET", "POST"])
def job_card_edit(jc_id: int):
    with db_conn() as conn:
        bundle = _load_job_card_bundle(conn, jc_id)
        if not bundle:
            abort(404)
    if request.method == "POST":
        try:
            clean = _validate_job_card_header(request.form)
            ts = now_text()
            with db_conn() as conn:
                jc = conn.execute("SELECT * FROM job_cards WHERE id=?", (jc_id,)).fetchone()
                if not jc:
                    abort(404)
                cust_id = find_or_create_customer(clean["customer_name"], clean["mobile_number"], clean["customer_address"], conn)
                veh_id = find_or_create_vehicle(
                    conn,
                    customer_id=cust_id,
                    registration_no=clean["registration_no"],
                    model=clean["vehicle_model"],
                    colour=clean["vehicle_colour"],
                    key_no=clean["key_number"],
                    engine_no=clean["engine_no"],
                    frame_no=clean["frame_no"],
                    date_of_sale=clean["date_of_sale"],
                    history_card_no=clean["history_card_no"],
                    last_km=clean["km_reading"],
                )
                conn.execute(
                    "UPDATE job_cards SET job_card_date=?,time_in=?,warranty_type=?,customer_id=?,vehicle_id=?,"
                    "customer_name=?,good_life_holder=?,customer_address=?,office_phone=?,residential_phone=?,mobile_number=?,email_address=?,"
                    "vehicle_model=?,vehicle_colour=?,key_number=?,registration_no=?,km_reading=?,engine_no=?,frame_no=?,date_of_sale=?,history_card_no=?,"
                    "oil_change_required=?,oil_type=?,oil_brand=?,oil_grade=?,oil_qty=?,oil_part_id=?,oil_notes=?,supervisor_comments=?,"
                    "fuel_level=?,dents_notes=?,scratches_notes=?,other_observations=?,accessories_json=?,"
                    "expected_delivery_date=?,expected_delivery_time=?,mechanic_name=?,supervisor_name=?,updated_at=? WHERE id=?",
                    (
                        clean["job_card_date"], clean["time_in"], clean["warranty_type"], cust_id, veh_id,
                        clean["customer_name"], clean["good_life_holder"], clean["customer_address"], clean["office_phone"],
                        clean["residential_phone"], clean["mobile_number"], clean["email_address"],
                        clean["vehicle_model"], clean["vehicle_colour"], clean["key_number"], clean["registration_no"],
                        clean["km_reading"], clean["engine_no"], clean["frame_no"], clean["date_of_sale"], clean["history_card_no"],
                        clean["oil_change_required"], clean["oil_type"], clean["oil_brand"], clean["oil_grade"], clean["oil_qty"],
                        clean["oil_part_id"], clean["oil_notes"], clean["supervisor_comments"],
                        clean["fuel_level"], clean["dents_notes"], clean["scratches_notes"], clean["other_observations"],
                        clean["accessories_json"], clean["expected_delivery_date"], clean["expected_delivery_time"],
                        clean["mechanic_name"], clean["supervisor_name"], ts, jc_id,
                    ),
                )
                _save_job_card_children(conn, jc_id, request.form)
                conn.execute(
                    "INSERT INTO job_card_activity_history(job_card_id,previous_status,new_status,changed_at,operator_name,remarks) VALUES(?,?,?,?,?,?)",
                    (jc_id, jc["status"], jc["status"], ts, clean["supervisor_name"] or "Operator", "Job Card details updated"),
                )
                updated_bundle = _load_job_card_bundle(conn, jc_id)
            if updated_bundle:
                _ensure_job_card_pdf_for_bundle(updated_bundle)
            flash(f"Job Card #{bundle['jc']['job_card_number']} updated.", "success")
            return redirect(url_for("job_card_detail", jc_id=jc_id))
        except (ValueError, sqlite3.Error) as exc:
            errs = coerce_validation_errors(exc, "Job Card")
            with db_conn() as conn:
                ctx = _job_card_form_context(conn, bundle)
            ctx["bundle"] = restore_job_card_bundle(
                request.form,
                STANDARD_JOB_CHECKLIST,
                RECEIPT_CONDITION_ITEMS,
                DAMAGE_AREAS,
                existing_bundle=bundle,
            )
            return render_template("job_card_form.html", **ctx, form_errors=errs), 422
    with db_conn() as conn:
        ctx = _job_card_form_context(conn, bundle)
    return render_template("job_card_form.html", **ctx)


def _build_job_card_whatsapp_message(jc: Any, shop_name: str) -> str:
    lines = [
        f"Hello {format_customer_name(jc['customer_name'])},",
        "",
        f"Your motorcycle has been received at {shop_name}.",
        "",
        f"Job Card Number: {jc['job_card_number']}",
        f"Vehicle Number: {jc['registration_no']}",
        f"Model: {jc['vehicle_model']}",
        f"Date Received: {format_display_date(jc['job_card_date'])}",
        f"Expected Delivery: {format_display_date(jc['expected_delivery_date']) if jc['expected_delivery_date'] else 'To be confirmed'}",
        "",
        "Please find your Job Card attached.",
        "",
        f"Thank you for choosing {shop_name}.",
    ]
    return "\n".join(lines)


@app.get("/job-cards/<int:jc_id>")
def job_card_detail(jc_id: int):
    with db_conn() as conn:
        bundle = _load_job_card_bundle(conn, jc_id)
        if not bundle:
            abort(404)
    jc = bundle["jc"]
    shop_name = get_setting("shop_name", "SWARNA GOWRI AUTO WORLD")
    wa_msg = _build_job_card_whatsapp_message(jc, shop_name)
    e164, wa_digits = normalize_indian_mobile(str(jc["mobile_number"] or ""))
    return render_template(
        "job_card_detail.html",
        **bundle,
        statuses=JOB_CARD_STATUSES,
        jc_settings=get_jc_settings(),
        wa_message=wa_msg,
        wa_phone_e164=e164,
        wa_digits=wa_digits,
        wa_api_configured=WhatsAppCloudClient().is_configured(),
    )


@app.post("/job-cards/<int:jc_id>/status")
def job_card_update_status(jc_id: int):
    new_status = request.form.get("status", "").strip()
    operator = str(request.form.get("operator_name", "") or "Supervisor").strip()[:60]
    remarks = str(request.form.get("remarks", "") or "").strip()[:200]
    if new_status not in JOB_CARD_STATUSES:
        flash("Invalid Job Card status.", "error")
        return redirect(url_for("job_card_detail", jc_id=jc_id))
    with db_conn() as conn:
        jc = conn.execute("SELECT * FROM job_cards WHERE id=?", (jc_id,)).fetchone()
        if not jc:
            abort(404)
        prev = jc["status"]
        conn.execute("UPDATE job_cards SET status=?, updated_at=? WHERE id=?", (new_status, now_text(), jc_id))
        conn.execute(
            "INSERT INTO job_card_activity_history(job_card_id,previous_status,new_status,changed_at,operator_name,remarks) VALUES(?,?,?,?,?,?)",
            (jc_id, prev, new_status, now_text(), operator, remarks),
        )
        bundle = _load_job_card_bundle(conn, jc_id)
    if bundle:
        _ensure_job_card_pdf_for_bundle(bundle)
    flash(f"Job Card status updated to {new_status}.", "success")
    return redirect(url_for("job_card_detail", jc_id=jc_id))


@app.route("/job-cards/<int:jc_id>/delivery", methods=["GET", "POST"])
def job_card_delivery_page(jc_id: int):
    with db_conn() as conn:
        bundle = _load_job_card_bundle(conn, jc_id)
        if not bundle:
            abort(404)
    if request.method == "POST":
        try:
            actual_date = validate_iso_date(request.form.get("actual_delivery_date", ""), "Actual delivery date", default_today=True)
            actual_time = str(request.form.get("actual_delivery_time", "") or datetime.now().strftime("%I:%M %p")).strip()[:20]
            feedback = str(request.form.get("delivery_feedback", "") or "").strip()[:300]
            sup_name = str(request.form.get("supervisor_name", "") or "").strip()[:60]
            ack = 1 if request.form.get("customer_acknowledged") == "1" else 0
            mark_delivered = request.form.get("mark_delivered") == "1"
            ts = now_text()
            with db_conn() as conn:
                jc = conn.execute("SELECT * FROM job_cards WHERE id=?", (jc_id,)).fetchone()
                conn.execute(
                    "INSERT INTO job_card_delivery(job_card_id,actual_delivery_date,actual_delivery_time,delivery_feedback,supervisor_name,customer_acknowledged,recorded_at) "
                    "VALUES(?,?,?,?,?,?,?) "
                    "ON CONFLICT(job_card_id) DO UPDATE SET actual_delivery_date=excluded.actual_delivery_date,actual_delivery_time=excluded.actual_delivery_time,"
                    "delivery_feedback=excluded.delivery_feedback,supervisor_name=excluded.supervisor_name,customer_acknowledged=excluded.customer_acknowledged,recorded_at=excluded.recorded_at",
                    (jc_id, actual_date, actual_time, feedback, sup_name, ack, ts),
                )
                final_washing = str(request.form.get("final_washing", "") or "").strip()[:40]
                final_oil_change = str(request.form.get("final_oil_change", "") or "").strip()[:40]
                final_jobs_listed = str(request.form.get("final_jobs_listed", "") or "").strip()[:40]
                final_pending = str(request.form.get("final_pending", "") or "").strip()[:120]
                final_advice = str(request.form.get("final_advice", "") or "").strip()[:200]
                ok_for_delivery = 1 if request.form.get("ok_for_delivery") == "1" else 0
                out_descs = request.form.getlist("outside_job_desc")
                out_amts = request.form.getlist("outside_job_amount")
                outside_jobs = []
                for od, oa in zip(out_descs, out_amts):
                    if str(od or "").strip():
                        outside_jobs.append({"description": str(od).strip()[:120], "labour": round(float(oa or 0), 2)})
                def _opt_float(key: str) -> float | None:
                    raw = str(request.form.get(key, "") or "").strip()
                    return round(float(raw), 2) if raw != "" else None
                est_l = _opt_float("est_labour")
                est_p = _opt_float("est_parts")
                est_c = _opt_float("est_consumables")
                est_t = _opt_float("est_total")
                if est_t is None and any(v is not None for v in (est_l, est_p, est_c)):
                    est_t = round((est_l or 0.0) + (est_p or 0.0) + (est_c or 0.0), 2)
                conn.execute(
                    "UPDATE job_cards SET final_washing=?,final_oil_change=?,final_jobs_listed=?,final_pending=?,final_advice=?,"
                    "ok_for_delivery=?,outside_jobs_json=?,est_labour=?,est_parts=?,est_consumables=?,est_total=?,updated_at=? WHERE id=?",
                    (
                        final_washing, final_oil_change, final_jobs_listed, final_pending, final_advice,
                        ok_for_delivery, json.dumps(outside_jobs), est_l, est_p, est_c, est_t, ts, jc_id,
                    ),
                )
                if mark_delivered:
                    prev = jc["status"]
                    conn.execute("UPDATE job_cards SET status='Delivered', updated_at=? WHERE id=?", (ts, jc_id))
                    conn.execute(
                        "INSERT INTO job_card_activity_history(job_card_id,previous_status,new_status,changed_at,operator_name,remarks) VALUES(?,?,?,?,?,?)",
                        (jc_id, prev, "Delivered", ts, sup_name or "Supervisor", "Vehicle handed over to customer"),
                    )
                updated_bundle = _load_job_card_bundle(conn, jc_id)
            if updated_bundle:
                _ensure_job_card_pdf_for_bundle(updated_bundle)
            flash("Delivery details recorded.", "success")
            return redirect(url_for("job_card_detail", jc_id=jc_id))
        except (ValueError, sqlite3.Error) as exc:
            errs = coerce_validation_errors(exc, "Job Card")
            with db_conn() as conn:
                ctx = _job_card_form_context(conn, bundle)
            ctx["bundle"] = restore_job_card_bundle(
                request.form,
                STANDARD_JOB_CHECKLIST,
                RECEIPT_CONDITION_ITEMS,
                DAMAGE_AREAS,
                existing_bundle=bundle,
            )
            return render_template("job_card_form.html", **ctx, form_errors=errs), 422
    return render_template("job_card_delivery.html", **bundle, jc_settings=get_jc_settings(), default_time=datetime.now().strftime("%I:%M %p"))


@app.get("/job-cards/<int:jc_id>/print")
def job_card_print_preview(jc_id: int):
    with db_conn() as conn:
        bundle = _load_job_card_bundle(conn, jc_id)
        if not bundle:
            abort(404)
    return render_template("job_card_print.html", **bundle, jc_settings=get_jc_settings())


@app.get("/job-cards/<int:jc_id>/pdf")
def job_card_pdf_download(jc_id: int):
    with db_conn() as conn:
        bundle = _load_job_card_bundle(conn, jc_id)
        if not bundle:
            abort(404)
    pdf_path = _ensure_job_card_pdf_for_bundle(bundle)
    return send_file(pdf_path, as_attachment=True, download_name=pdf_path.name, mimetype="application/pdf")


@app.post("/job-cards/<int:jc_id>/whatsapp/prepare-manual")
def job_card_whatsapp_prepare_manual(jc_id: int):
    data = request.get_json(silent=True) or request.form
    custom_msg = str(data.get("message_text") or "").strip()
    with db_conn() as conn:
        bundle = _load_job_card_bundle(conn, jc_id)
        if not bundle:
            return jsonify({"ok": False, "error": "Job Card not found."}), 404
    jc = bundle["jc"]
    e164, wa_digits = normalize_indian_mobile(str(jc["mobile_number"] or ""))
    if not wa_digits:
        return jsonify({"ok": False, "error": "Customer mobile number is missing or invalid for WhatsApp."}), 400
    pdf_path = _ensure_job_card_pdf_for_bundle(bundle)
    outgoing_dir = EXPORTS_DIR / "Outgoing" / f"JobCard_{jc['job_card_number']}"
    outgoing_dir.mkdir(parents=True, exist_ok=True)
    out_pdf = outgoing_dir / pdf_path.name
    shutil.copy2(pdf_path, out_pdf)
    msg = sanitize_message_text(custom_msg) if custom_msg else _build_job_card_whatsapp_message(jc, get_setting("shop_name", "SWARNA GOWRI AUTO WORLD"))
    msg_path = outgoing_dir / "message.txt"
    msg_path.write_text(msg, encoding="utf-8")
    wa_url = build_wa_me_url(wa_digits, msg)
    return jsonify({
        "ok": True,
        "wa_url": wa_url,
        "message": msg,
        "outgoing_dir": str(outgoing_dir),
        "pdf_path": str(out_pdf),
        "pdf_filename": out_pdf.name,
        "message_path": str(msg_path),
        "instruction": "WhatsApp is ready. Please attach the Job Card PDF from the opened folder before sending.",
    })


@app.post("/job-cards/<int:jc_id>/whatsapp/send")
def job_card_whatsapp_send(jc_id: int):
    with db_conn() as conn:
        bundle = _load_job_card_bundle(conn, jc_id)
        if not bundle:
            abort(404)
        jc = bundle["jc"]
        consent = request.form.get("whatsapp_consent") == "1" or get_customer_consent(conn, jc["customer_id"])
        if request.form.get("whatsapp_consent") == "1" and jc["customer_id"]:
            conn.execute("UPDATE customers SET whatsapp_consent=1, updated_at=? WHERE id=?", (now_text(), jc["customer_id"]))
    client = WhatsAppCloudClient()
    if not client.is_configured():
        flash("WhatsApp Business Cloud API is not configured. Use Manual Share instead.", "error")
        return redirect(url_for("job_card_detail", jc_id=jc_id))
    if not consent:
        flash("Please confirm customer consent before sending automated WhatsApp messages.", "error")
        return redirect(url_for("job_card_detail", jc_id=jc_id))

    pdf_path = _ensure_job_card_pdf_for_bundle(bundle)
    msg = sanitize_message_text(request.form.get("message_text") or "") or _build_job_card_whatsapp_message(jc, get_setting("shop_name", "SWARNA GOWRI AUTO WORLD"))
    e164, _ = normalize_indian_mobile(str(jc["mobile_number"] or ""))
    use_tpl = request.form.get("use_template") == "1"
    tpl_name = request.form.get("template_name", "").strip()
    ts = now_text()
    res = client.send_invoice_pdf(
        to_phone=str(jc["mobile_number"] or ""),
        pdf_path=pdf_path,
        filename=pdf_path.name,
        caption=msg,
        use_template=use_tpl,
        template_name=tpl_name,
        language_code=get_setting("whatsapp_template_language", "en") or "en",
        template_body_params=[format_customer_name(jc["customer_name"]), str(jc["job_card_number"]), format_display_date(jc["job_card_date"]), str(jc["registration_no"])] if use_tpl else None,
    )
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO job_card_document_sharing(job_card_id,job_card_number,channel,recipient_phone,message_text,media_id,wa_message_id,status,error_message,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (jc_id, jc["job_card_number"], "cloud_api", e164 or jc["mobile_number"], msg, res["media_id"], res["wa_message_id"], res["status"], res["error"], ts, ts),
        )
    if res.get("ok"):
        flash("Job Card PDF sent via WhatsApp Business Cloud API. Waiting for delivery confirmation.", "success")
    else:
        flash(f"Job Card WhatsApp delivery failed: {res.get('error')}", "error")
    return redirect(url_for("job_card_detail", jc_id=jc_id))


@app.errorhandler(404)
def not_found(_error):
    return render_template("error.html", code=404, message="The page or record you requested was not found."), 404


@app.errorhandler(500)
def server_error(_error):
    return render_template("error.html", code=500, message="Something went wrong. Your local database has not been intentionally reset."), 500


init_db()

if __name__ == "__main__":
    print("SWARNA GOWRI AUTO WORLD Garage Management System")
    if is_dev_testing_mode():
        print("DEVELOPMENT TESTING MODE: ENABLED")
        print(f"Active Database: {DB_PATH}")
    print("Open http://127.0.0.1:5000 in your browser. Keep this terminal window open while using the app.")
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")), debug=False)
