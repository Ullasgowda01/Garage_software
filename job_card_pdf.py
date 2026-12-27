"""Two-page A4 portrait Quick Service Job Card PDF generator for SWARNA GOWRI AUTO WORLD."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

from fpdf import FPDF

try:
    from desktop.paths import get_resource_root
except Exception:
    def get_resource_root() -> Path:
        return Path(__file__).resolve().parent

WATERMARK_WIDTH_MM = 165.0
WATERMARK_ASPECT_HEIGHT_OVER_WIDTH = 424.0 / 723.0


def _branding_asset(filename: str) -> Path | None:
    candidate = get_resource_root() / "static" / "images" / filename
    return candidate if candidate.exists() else None


class _BrandedJobCardPDF(FPDF):
    """FPDF subclass that renders the subtle faded background watermark on every page."""

    def __init__(self, watermark_path: Path | None = None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._watermark_path = watermark_path

    def header(self) -> None:
        if not self._watermark_path or not self._watermark_path.exists():
            return
        wm_w = min(WATERMARK_WIDTH_MM, self.w - 24.0)
        wm_h = wm_w * WATERMARK_ASPECT_HEIGHT_OVER_WIDTH
        x = (self.w - wm_w) / 2.0
        y = (self.h - wm_h) / 2.0
        self.image(str(self._watermark_path), x=x, y=y, w=wm_w, h=wm_h)


def _safe(text: Any) -> str:
    raw = str(text or "")
    return (
        raw.replace("₹", "Rs.")
        .replace("·", "|")
        .replace("—", "-")
        .replace("–", "-")
        .encode("latin-1", "replace")
        .decode("latin-1")
    )


def _fmt_date(raw_date: Any) -> str:
    text = str(raw_date or "").strip()
    if not text:
        return ""
    try:
        dt = datetime.strptime(text, "%Y-%m-%d")
        return f"{dt.day:02d}/{dt.month:02d}/{dt.year}"
    except ValueError:
        return text


def _draw_checkbox(pdf: FPDF, x: float, y: float, checked: bool = False, size: float = 2.6) -> None:
    pdf.rect(x, y, size, size, style="D")
    if checked:
        pdf.set_line_width(0.35)
        pdf.line(x + 0.4, y + size * 0.55, x + size * 0.42, y + size - 0.4)
        pdf.line(x + size * 0.42, y + size - 0.4, x + size - 0.35, y + 0.4)
        pdf.set_line_width(0.2)


def _draw_fuel_gauge(pdf: FPDF, x: float, y: float, w: float, fuel_level: str) -> None:
    """Draw a compact monochrome E-to-F fuel gauge."""
    levels = ("E", "1/4", "1/2", "3/4", "F")
    cur = fuel_level if fuel_level in levels else "1/2"
    pdf.set_font("Helvetica", "B", 6)
    pdf.set_xy(x, y)
    pdf.cell(6, 3.2, "E", align="L")
    bar_x = x + 4.5
    bar_w = w - 9.0
    seg_w = bar_w / 4.0
    pdf.line(bar_x, y + 2.2, bar_x + bar_w, y + 2.2)
    for i in range(5):
        tx = bar_x + i * seg_w
        pdf.line(tx, y + 1.0, tx, y + 2.8)
    idx = levels.index(cur)
    marker_x = bar_x + idx * seg_w
    pdf.set_fill_color(20, 20, 20)
    pdf.rect(marker_x - 1.0, y + 0.6, 2.0, 2.4, style="F")
    pdf.set_xy(x + w - 5, y)
    pdf.cell(5, 3.2, "F", align="R")


def _clip_line(pdf: FPDF, text: str, max_w: float) -> str:
    s = _safe(text)
    if pdf.get_string_width(s) <= max_w:
        return s
    while len(s) > 1 and pdf.get_string_width(s + "..") > max_w:
        s = s[:-1]
    return (s + "..") if s else ""


def _fmt_money(val: Any) -> str:
    try:
        amount = float(val or 0)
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
    return f"{'-' if neg else ''}Rs. {whole_str}.{frac_str}"


def generate_job_card_pdf(
    job_card: Mapping[str, Any],
    standard_jobs: Sequence[Mapping[str, Any]],
    additional_jobs: Sequence[Mapping[str, Any]],
    inspections: Sequence[Mapping[str, Any]],
    damages: Sequence[Mapping[str, Any]],
    repair_history: Sequence[Mapping[str, Any]],
    delivery: Mapping[str, Any] | None,
    shop: Mapping[str, Any],
    jc_settings: Mapping[str, str],
    out_dir: Path,
    linked_service: Mapping[str, Any] | None = None,
    linked_service_items: Sequence[Mapping[str, Any]] | None = None,
) -> Path:
    """
    Generate a two-page A4 portrait (210mm x 297mm) printable Quick Service Job Card PDF.
    Page 1: Intake, Checklist, Inspection, Damages, Delivery Feedback & Customer Retention Slip.
    Page 2: Service Job Card - Final Inspection Report (with continuation pages if parts overflow).
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    job_card = dict(job_card)
    standard_jobs = [dict(r) for r in standard_jobs]
    additional_jobs = [dict(r) for r in additional_jobs]
    inspections = [dict(r) for r in inspections]
    damages = [dict(r) for r in damages]
    repair_history = [dict(r) for r in repair_history]
    delivery = dict(delivery) if delivery else {}
    linked_service = dict(linked_service) if linked_service else None
    linked_parts = [d for d in (dict(it) for it in (linked_service_items or [])) if str(d.get("item_type") or "part") == "part"]
    jc_num = int(job_card["job_card_number"])
    out_path = out_dir / f"JobCard_{jc_num}.pdf"

    watermark_path = _branding_asset("bill_background_faded.jpg")
    pdf = _BrandedJobCardPDF(watermark_path=watermark_path, orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=False)
    pdf.set_margins(8, 7, 8)
    pdf.add_page()
    pdf.set_draw_color(30, 30, 30)
    pdf.set_text_color(20, 20, 20)
    pdf.set_line_width(0.22)

    L = 8.0
    R = 202.0
    W = R - L  # 194mm

    # ── 1. TOP HEADER (y = 7 .. 29) ───────────────────────────────────────────
    logo_path = get_resource_root() / "static" / "images" / "logo_god_thumb.jpg"
    if not logo_path.exists():
        logo_path = get_resource_root() / "static" / "images" / "logo_god.jpg"
    if logo_path.exists():
        pdf.rect(L, 7.5, 13.5, 18.0, style="D")
        pdf.image(str(logo_path), x=L + 0.3, y=7.8, w=12.9, h=17.4)

    shop_x = L + 16.0
    pdf.set_xy(shop_x, 7.5)
    pdf.set_font("Helvetica", "B", 13)
    pdf.cell(102, 5.2, _clip_line(pdf, shop.get("shop_name", "SWARNA GOWRI AUTO WORLD"), 102))
    pdf.set_xy(shop_x, 12.6)
    pdf.set_font("Helvetica", "", 7)
    pdf.multi_cell(100, 3.2, _safe(shop.get("shop_address", "")))
    phones = " / ".join(p for p in [shop.get("primary_phone", ""), shop.get("shop_phone", "")] if p)
    pdf.set_xy(shop_x, 19.6)
    pdf.set_font("Helvetica", "B", 7)
    pdf.cell(100, 3.5, _clip_line(pdf, f"Ph: {phones}", 100))
    pdf.set_xy(shop_x, 23.0)
    pdf.set_font("Helvetica", "", 6.5)
    pdf.cell(100, 3.2, _clip_line(pdf, shop.get("business_type", "MULTI BRAND DEALER"), 100))

    # Right header box
    rx = 126.0
    rw = R - rx  # 76mm
    pdf.rect(rx, 7.5, rw, 19.5, style="D")
    pdf.set_fill_color(235, 238, 242)
    pdf.rect(rx, 7.5, rw, 5.5, style="DF")
    pdf.set_xy(rx, 8.2)
    pdf.set_font("Helvetica", "B", 9.5)
    pdf.cell(rw, 4.2, "QUICK SERVICE JOB CARD", align="C")

    is_warranty = str(job_card.get("warranty_type") or "") == "Warranty"
    pdf.set_font("Helvetica", "B", 7.2)
    _draw_checkbox(pdf, rx + 3, 14.5, is_warranty)
    pdf.set_xy(rx + 6.5, 14.2)
    pdf.cell(24, 3.2, "Warranty")
    _draw_checkbox(pdf, rx + 35, 14.5, not is_warranty)
    pdf.set_xy(rx + 38.5, 14.2)
    pdf.cell(32, 3.2, "Post Warranty")

    pdf.line(rx, 19.0, R, 19.0)
    pdf.set_xy(rx + 2, 20.0)
    pdf.set_font("Helvetica", "B", 8.5)
    pdf.cell(36, 5.5, f"Job Card No: {jc_num}")
    pdf.set_xy(rx + 38, 20.0)
    pdf.set_font("Helvetica", "", 7.5)
    pdf.cell(36, 5.5, f"Date: {_fmt_date(job_card.get('job_card_date'))}", align="R")

    # ── 2. CUSTOMER & MOTORCYCLE DETAILS (y = 28.5 .. 65.5) ───────────────────
    y2 = 28.5
    h2 = 37.0
    col_w = W / 2.0  # 97mm
    pdf.rect(L, y2, col_w, h2, style="D")
    pdf.rect(L + col_w, y2, col_w, h2, style="D")

    pdf.set_fill_color(240, 242, 245)
    pdf.rect(L, y2, col_w, 4.5, style="DF")
    pdf.rect(L + col_w, y2, col_w, 4.5, style="DF")
    pdf.set_font("Helvetica", "B", 7.5)
    pdf.set_xy(L + 2, y2 + 0.6)
    pdf.cell(col_w - 4, 3.3, "CUSTOMER DETAILS")
    pdf.set_xy(L + col_w + 2, y2 + 0.6)
    pdf.cell(col_w - 4, 3.3, "MOTORCYCLE DETAILS")

    # Left: Customer rows
    cust_rows = [
        ("Customer Name:", job_card.get("customer_name", "")),
        ("HMCL Good Life:", "Yes" if job_card.get("good_life_holder") else "No"),
        ("Address:", job_card.get("customer_address", "")),
        ("Office / Res Ph:", " / ".join(x for x in [job_card.get("office_phone", ""), job_card.get("residential_phone", "")] if x) or "-"),
        ("Mobile No:", job_card.get("mobile_number", "") or "-"),
        ("Email:", job_card.get("email_address", "") or "-"),
    ]
    cy = y2 + 5.5
    for lbl, val in cust_rows:
        pdf.set_xy(L + 2, cy)
        pdf.set_font("Helvetica", "B", 6.8)
        pdf.cell(26, 4.5, lbl)
        pdf.set_font("Helvetica", "", 7)
        pdf.cell(col_w - 30, 4.5, _clip_line(pdf, str(val), col_w - 30))
        cy += 5.0

    # Right: Motorcycle rows (2 sub-columns)
    mx = L + col_w + 2
    mw = col_w - 4
    moto_pairs = [
        ("Model:", job_card.get("vehicle_model", ""), "Colour:", job_card.get("vehicle_colour", "") or "-"),
        ("Reg. No:", job_card.get("registration_no", ""), "Key No:", job_card.get("key_number", "") or "-"),
        ("KM Reading:", job_card.get("km_reading", "") or "-", "D.O.S.:", _fmt_date(job_card.get("date_of_sale")) or "-"),
        ("Engine No:", job_card.get("engine_no", "") or "-", "History No:", job_card.get("history_card_no", "") or "-"),
        ("Frame/Chassis:", job_card.get("frame_no", "") or "-", "", ""),
    ]
    my = y2 + 5.5
    for l1, v1, l2, v2 in moto_pairs:
        pdf.set_xy(mx, my)
        pdf.set_font("Helvetica", "B", 6.6)
        pdf.cell(19, 4.8, l1)
        pdf.set_font("Helvetica", "", 6.8)
        if l2:
            pdf.cell(28, 4.8, _clip_line(pdf, str(v1), 27))
            pdf.set_font("Helvetica", "B", 6.6)
            pdf.cell(16, 4.8, l2)
            pdf.set_font("Helvetica", "", 6.8)
            pdf.cell(mw - 63, 4.8, _clip_line(pdf, str(v2), mw - 64))
        else:
            pdf.cell(mw - 19, 4.8, _clip_line(pdf, str(v1), mw - 20))
        my += 5.8

    # ── 3. STANDARD JOBS | OTHER JOBS | SUPERVISOR COMMENTS (y = 67 .. 127) ──
    y3 = 67.0
    h3 = 60.0
    w_std = 86.0
    w_oth = 58.0
    w_sup = W - w_std - w_oth  # 50mm
    pdf.rect(L, y3, w_std, h3, style="D")
    pdf.rect(L + w_std, y3, w_oth, h3, style="D")
    pdf.rect(L + w_std + w_oth, y3, w_sup, h3, style="D")

    pdf.set_fill_color(240, 242, 245)
    pdf.rect(L, y3, w_std, 4.5, style="DF")
    pdf.rect(L + w_std, y3, w_oth, 4.5, style="DF")
    pdf.rect(L + w_std + w_oth, y3, w_sup, 4.5, style="DF")
    pdf.set_font("Helvetica", "B", 7.2)
    pdf.set_xy(L + 1.5, y3 + 0.6)
    pdf.cell(55, 3.3, "STANDARD JOBS")
    pdf.set_font("Helvetica", "B", 6)
    pdf.cell(14, 3.3, "Req", align="C")
    pdf.cell(14, 3.3, "Done", align="C")
    pdf.set_xy(L + w_std + 1.5, y3 + 0.6)
    pdf.set_font("Helvetica", "B", 7.2)
    pdf.cell(w_oth - 3, 3.3, "OTHER JOBS / COMPLAINTS")
    pdf.set_xy(L + w_std + w_oth + 1.5, y3 + 0.6)
    pdf.cell(w_sup - 3, 3.3, "SUPERVISOR COMMENTS")

    jy = y3 + 5.2
    for idx, job in enumerate(list(standard_jobs)[:14], start=1):
        pdf.set_xy(L + 1.5, jy)
        pdf.set_font("Helvetica", "", 6.2)
        pdf.cell(59, 3.7, _clip_line(pdf, f"{idx}. {job.get('job_name', '')}", 58.5))
        _draw_checkbox(pdf, L + 65.0, jy + 0.5, bool(job.get("requested")), size=2.4)
        _draw_checkbox(pdf, L + 77.5, jy + 0.5, bool(job.get("completed")), size=2.4)
        jy += 3.85

    oy = y3 + 5.5
    pdf.set_font("Helvetica", "", 6.5)
    if additional_jobs:
        for idx, aj in enumerate(list(additional_jobs)[:11], start=1):
            _draw_checkbox(pdf, L + w_std + 2.0, oy + 0.6, bool(aj.get("completed")), size=2.3)
            pdf.set_xy(L + w_std + 5.5, oy)
            pdf.cell(w_oth - 7, 4.2, _clip_line(pdf, f"{idx}. {aj.get('description', '')}", w_oth - 8))
            oy += 4.6
    else:
        pdf.set_xy(L + w_std + 2, oy)
        pdf.cell(w_oth - 4, 4.2, "None recorded")

    pdf.set_xy(L + w_std + w_oth + 1.5, y3 + 5.5)
    pdf.set_font("Helvetica", "", 6.5)
    sup_text = _safe(job_card.get("supervisor_comments", "") or "-")
    pdf.multi_cell(w_sup - 3, 3.4, sup_text[:340])

    # ── 4. OIL CHANGE INFORMATION (y = 128.5 .. 140.5) ────────────────────────
    y4 = 128.5
    h4 = 12.0
    pdf.rect(L, y4, W, h4, style="D")
    pdf.set_fill_color(240, 242, 245)
    pdf.rect(L, y4, W, 4.2, style="DF")
    pdf.set_xy(L + 2, y4 + 0.4)
    pdf.set_font("Helvetica", "B", 7.2)
    pdf.cell(60, 3.3, "OIL CHANGE INFORMATION")
    oil_req = bool(job_card.get("oil_change_required"))
    pdf.set_font("Helvetica", "B", 6.8)
    pdf.set_xy(L + 65, y4 + 0.5)
    pdf.cell(18, 3.2, "Required:")
    _draw_checkbox(pdf, L + 83, y4 + 0.8, oil_req, size=2.4)
    pdf.set_xy(L + 86.2, y4 + 0.5)
    pdf.cell(10, 3.2, "Yes")
    _draw_checkbox(pdf, L + 97, y4 + 0.8, not oil_req, size=2.4)
    pdf.set_xy(L + 100.2, y4 + 0.5)
    pdf.cell(10, 3.2, "No")

    pdf.set_xy(L + 2, y4 + 5.0)
    pdf.set_font("Helvetica", "", 6.8)
    oil_line = (
        f"Brand: {job_card.get('oil_brand', '-') or '-'}   |   "
        f"Type: {job_card.get('oil_type', '-') or '-'}   |   "
        f"Grade: {job_card.get('oil_grade', '-') or '-'}   |   "
        f"Qty: {job_card.get('oil_qty', '-') or '-'}   |   "
        f"Notes: {job_card.get('oil_notes', '-') or '-'}"
    )
    pdf.cell(W - 4, 5.5, _clip_line(pdf, oil_line, W - 5))

    # ── 5. MOTORCYCLE RECEIPT REPORT (y = 142 .. 184) ─────────────────────────
    y5 = 142.0
    h5 = 42.0
    pdf.rect(L, y5, W, h5, style="D")
    pdf.set_fill_color(240, 242, 245)
    pdf.rect(L, y5, W, 4.3, style="DF")
    pdf.set_xy(L + 2, y5 + 0.5)
    pdf.set_font("Helvetica", "B", 7.2)
    pdf.cell(120, 3.3, "MOTORCYCLE RECEIPT REPORT (PRE-SERVICE CONDITION)")

    insp_map = {str(it.get("item_name", "")): str(it.get("item_value", "")) for it in inspections}
    grid_items = [
        "Headlight", "Tail Light", "Brake Light", "Indicators", "Pilot Light",
        "Battery", "Tool Kit", "Left Rear View Mirror", "Right Rear View Mirror", "Choke Cap",
        "Existing Dents", "Existing Scratches",
    ]
    c3_w = (W - 60) / 3.0
    iy = y5 + 5.2
    for idx, name in enumerate(grid_items):
        col = idx % 3
        row = idx // 3
        ix = L + 2 + col * c3_w
        ry = iy + row * 4.5
        pdf.set_xy(ix, ry)
        pdf.set_font("Helvetica", "B", 6.2)
        pdf.cell(25, 4.0, _clip_line(pdf, name + ":", 25))
        pdf.set_font("Helvetica", "", 6.2)
        pdf.cell(c3_w - 26, 4.0, _clip_line(pdf, insp_map.get(name, "-"), c3_w - 27))

    # Right side of Receipt Report: Fuel Gauge + Accessories
    fx = L + 2 + 3 * c3_w + 2
    fw = R - fx - 2
    pdf.set_xy(fx, y5 + 5.0)
    pdf.set_font("Helvetica", "B", 6.6)
    pdf.cell(fw, 3.5, f"Fuel Level: {job_card.get('fuel_level', '1/2')}")
    _draw_fuel_gauge(pdf, fx, y5 + 8.8, fw, str(job_card.get("fuel_level") or "1/2"))

    try:
        acc_list = json.loads(job_card.get("accessories_json") or "[]")
    except Exception:
        acc_list = []
    pdf.set_xy(fx, y5 + 14.0)
    pdf.set_font("Helvetica", "B", 6.5)
    pdf.cell(fw, 3.5, "Accessories Received:")
    pdf.set_xy(fx, y5 + 17.5)
    pdf.set_font("Helvetica", "", 6.2)
    acc_txt = ", ".join(str(a) for a in acc_list) if acc_list else "None"
    pdf.multi_cell(fw, 3.3, _clip_line(pdf, acc_txt, fw * 2.5))

    pdf.line(L, y5 + 24.5, R, y5 + 24.5)
    pdf.set_xy(L + 2, y5 + 25.3)
    pdf.set_font("Helvetica", "B", 6.5)
    pdf.cell(28, 4.0, "Dents Notes:")
    pdf.set_font("Helvetica", "", 6.5)
    pdf.cell(W - 32, 4.0, _clip_line(pdf, job_card.get("dents_notes", "") or "-", W - 34))
    pdf.set_xy(L + 2, y5 + 30.0)
    pdf.set_font("Helvetica", "B", 6.5)
    pdf.cell(28, 4.0, "Scratches Notes:")
    pdf.set_font("Helvetica", "", 6.5)
    pdf.cell(W - 32, 4.0, _clip_line(pdf, job_card.get("scratches_notes", "") or "-", W - 34))
    pdf.set_xy(L + 2, y5 + 34.7)
    pdf.set_font("Helvetica", "B", 6.5)
    pdf.cell(28, 4.0, "Other Observations:")
    pdf.set_font("Helvetica", "", 6.5)
    pdf.cell(W - 32, 4.0, _clip_line(pdf, job_card.get("other_observations", "") or "-", W - 34))

    # ── 6. REPAIR HISTORY & JOB SCHEDULE (y = 185.5 .. 207.5) ─────────────────
    y6 = 185.5
    h6 = 22.0
    pdf.rect(L, y6, col_w, h6, style="D")
    pdf.rect(L + col_w, y6, col_w, h6, style="D")
    pdf.set_fill_color(240, 242, 245)
    pdf.rect(L, y6, col_w, 4.2, style="DF")
    pdf.rect(L + col_w, y6, col_w, 4.2, style="DF")
    pdf.set_font("Helvetica", "B", 7.0)
    pdf.set_xy(L + 2, y6 + 0.4)
    pdf.cell(col_w - 4, 3.3, "REPAIR HISTORY (LAST 2 SERVICES)")
    pdf.set_xy(L + col_w + 2, y6 + 0.4)
    pdf.cell(col_w - 4, 3.3, "JOB SCHEDULE")

    hy = y6 + 5.2
    pdf.set_font("Helvetica", "", 6.4)
    if repair_history:
        for rh in list(repair_history)[:2]:
            pdf.set_xy(L + 2, hy)
            jc_ref = f"JC#{rh['jc_num']}" if rh.get("jc_num") else "-"
            line = f"{_fmt_date(rh.get('service_date'))} | {rh.get('invoice_no', '')} ({jc_ref}) | {rh.get('summary', '')}"
            pdf.cell(col_w - 4, 4.5, _clip_line(pdf, line, col_w - 5))
            hy += 6.5
    else:
        pdf.set_xy(L + 2, hy)
        pdf.cell(col_w - 4, 5.0, "No previous service history available.")

    sy = y6 + 5.0
    sx = L + col_w + 2
    sched_rows = [
        ("Time In:", job_card.get("time_in", "") or "-", "Exp. Del Date:", _fmt_date(job_card.get("expected_delivery_date")) or "-"),
        ("Exp. Del Time:", job_card.get("expected_delivery_time", "") or "-", "Mechanic:", job_card.get("mechanic_name", "") or "-"),
        ("Supervisor:", job_card.get("supervisor_name", "") or "-", "Status:", job_card.get("status", "Received")),
    ]
    for l1, v1, l2, v2 in sched_rows:
        pdf.set_xy(sx, sy)
        pdf.set_font("Helvetica", "B", 6.5)
        pdf.cell(19, 4.6, l1)
        pdf.set_font("Helvetica", "", 6.6)
        pdf.cell(26, 4.6, _clip_line(pdf, str(v1), 25))
        pdf.set_font("Helvetica", "B", 6.5)
        pdf.cell(19, 4.6, l2)
        pdf.set_font("Helvetica", "", 6.6)
        pdf.cell(28, 4.6, _clip_line(pdf, str(v2), 27))
        sy += 5.2

    # ── 7. DAMAGE DECLARATION, SIGNATURES & DAMAGE CHECKLIST (y = 209 .. 239) ─
    y7 = 209.0
    h7 = 30.0
    pdf.rect(L, y7, W, h7, style="D")
    decl = jc_settings.get(
        "jc_damage_declaration",
        "Swarna Gowri Auto World will not be responsible for any damage to the motorcycle during repair, testing and storage.",
    )
    pdf.set_xy(L + 2, y7 + 1.0)
    pdf.set_font("Helvetica", "I", 6.8)
    pdf.multi_cell(W - 4, 3.3, _safe(decl))

    # Printed physical signature blanks
    pdf.set_font("Helvetica", "B", 7.0)
    pdf.line(L + 4, y7 + 17.5, L + 78, y7 + 17.5)
    pdf.set_xy(L + 4, y7 + 18.0)
    pdf.cell(74, 3.5, _clip_line(pdf, f"Team Supervisor: {job_card.get('supervisor_name', '')}", 74))

    pdf.line(R - 78, y7 + 17.5, R - 4, y7 + 17.5)
    pdf.set_xy(R - 78, y7 + 18.0)
    pdf.cell(74, 3.5, "Customer Signature (Printed Only)", align="R")

    # Compact horizontal 6-area damage checklist
    pdf.line(L, y7 + 22.3, R, y7 + 22.3)
    dmg_map = {str(d.get("area_name", "")): d for d in damages}
    areas = ("Mud Guard", "Visor", "Shield Right", "Shield Left", "Cowl", "Tank")
    aw = (W - 4) / 6.0
    for idx, area in enumerate(areas):
        ax = L + 2 + idx * aw
        drow = dmg_map.get(area, {})
        marked = bool(drow.get("has_dent") or drow.get("has_scratch"))
        _draw_checkbox(pdf, ax, y7 + 24.3, marked, size=2.4)
        pdf.set_xy(ax + 3.2, y7 + 23.8)
        pdf.set_font("Helvetica", "B", 6.3)
        pdf.cell(aw - 4, 3.5, area)

    # ── 8. DELIVERY FEEDBACK (y = 240.5 .. 264) ───────────────────────────────
    y8 = 240.5
    h8 = 23.5
    pdf.rect(L, y8, W, h8, style="D")
    pdf.set_fill_color(240, 242, 245)
    pdf.rect(L, y8, W, 4.2, style="DF")
    pdf.set_xy(L + 2, y8 + 0.4)
    pdf.set_font("Helvetica", "B", 7.2)
    pdf.cell(60, 3.3, "DELIVERY FEEDBACK")

    deliv = delivery or {}
    ack = jc_settings.get(
        "jc_delivery_acknowledgment",
        "I have received the motorcycle duly serviced / repaired to my entire satisfaction and replaced parts if any, are returned to me.",
    )
    pdf.set_xy(L + 2, y8 + 4.8)
    pdf.set_font("Helvetica", "", 6.5)
    pdf.multi_cell(W - 4, 3.2, _safe(ack))

    pdf.set_xy(L + 2, y8 + 11.8)
    pdf.set_font("Helvetica", "", 6.6)
    del_meta = (
        f"Actual Delivery: {_fmt_date(deliv.get('actual_delivery_date')) or '____/____/____'}  "
        f"Time: {deliv.get('actual_delivery_time') or '______'}   |   "
        f"Feedback: {deliv.get('delivery_feedback') or '-'}"
    )
    pdf.cell(W - 4, 3.8, _clip_line(pdf, del_meta, W - 5))

    pdf.set_font("Helvetica", "B", 6.8)
    pdf.line(L + 4, y8 + 19.5, L + 78, y8 + 19.5)
    pdf.set_xy(L + 4, y8 + 19.8)
    pdf.cell(74, 3.2, _clip_line(pdf, f"Team Supervisor: {deliv.get('supervisor_name') or job_card.get('supervisor_name', '')}", 74))

    pdf.line(R - 78, y8 + 19.5, R - 4, y8 + 19.5)
    pdf.set_xy(R - 78, y8 + 19.8)
    pdf.cell(74, 3.2, "Customer Signature", align="R")

    # ── 9. PERFORATION SEPARATOR + CUSTOMER RETENTION SLIP (y = 266.5 .. 290) ─
    pdf.set_dash_pattern(dash=2.0, gap=1.5)
    pdf.line(L, 266.0, R, 266.0)
    pdf.set_dash_pattern()

    y9 = 267.5
    h9 = 22.5
    pdf.rect(L, y9, W, h9, style="D")
    pdf.set_fill_color(240, 242, 245)
    pdf.rect(L, y9, W, 4.2, style="DF")
    pdf.set_xy(L + 2, y9 + 0.4)
    pdf.set_font("Helvetica", "B", 7.2)
    pdf.cell(100, 3.3, "CUSTOMER RETENTION SLIP")
    pdf.set_xy(R - 80, y9 + 0.4)
    pdf.set_font("Helvetica", "", 6.5)
    pdf.cell(78, 3.3, _clip_line(pdf, shop.get("shop_name", "SWARNA GOWRI AUTO WORLD"), 78), align="R")

    pdf.set_xy(L + 2, y9 + 5.2)
    pdf.set_font("Helvetica", "B", 7.2)
    pdf.cell(45, 4.2, f"Job Card No: {jc_num}")
    pdf.cell(52, 4.2, f"Reg. No: {_safe(job_card.get('registration_no', ''))}")
    pdf.cell(52, 4.2, f"Agreed Delivery: {_fmt_date(job_card.get('expected_delivery_date')) or '-'}")
    pdf.cell(40, 4.2, f"Time: {_safe(job_card.get('expected_delivery_time', '') or '-')}", align="R")

    pdf.set_xy(L + 2, y9 + 10.5)
    pdf.set_font("Helvetica", "", 6.8)
    hours = jc_settings.get("jc_operating_hours", "8:30 AM - 6:30 PM")
    lunch = jc_settings.get("jc_lunch_timing", "1:30 PM - 2:30 PM")
    pdf.cell(95, 4.0, _clip_line(pdf, f"Operating Hours: {hours}   |   Lunch: {lunch}", 94))
    pdf.cell(95, 4.0, _clip_line(pdf, f"Supervisor: {job_card.get('supervisor_name', '') or '-'}", 94), align="R")

    pdf.set_xy(L + 2, y9 + 15.5)
    pdf.set_font("Helvetica", "B", 6.8)
    pdf.cell(W - 4, 4.0, _clip_line(pdf, f"Workshop Contact: {phones}", W - 5))

    # ══════════════════════════════════════════════════════════════════════════
    # PAGE 2: SERVICE JOB CARD - FINAL INSPECTION REPORT
    # ══════════════════════════════════════════════════════════════════════════
    pdf.add_page()
    pdf.set_draw_color(30, 30, 30)
    pdf.set_text_color(20, 20, 20)
    pdf.set_line_width(0.22)

    # Top header banner
    pdf.set_fill_color(23, 77, 165)
    pdf.rect(L, 8.0, W, 9.0, style="F")
    pdf.set_xy(L + 3, 9.6)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(125, 5.5, "SERVICE JOB CARD - FINAL INSPECTION REPORT")
    pdf.set_font("Helvetica", "B", 8.5)
    pdf.cell(W - 131, 5.5, f"Job Card No: {jc_num}   |   Date: {_fmt_date(job_card.get('job_card_date'))}", align="R")

    pdf.set_text_color(20, 20, 20)
    pdf.rect(L, 17.0, W, 8.5, style="D")
    pdf.set_xy(L + 2, 18.2)
    pdf.set_font("Helvetica", "B", 7.5)
    pdf.cell(52, 5.5, _clip_line(pdf, f"Customer: {job_card.get('customer_name', '')}", 51))
    pdf.cell(40, 5.5, _clip_line(pdf, f"Reg. No: {job_card.get('registration_no', '')}", 39))
    pdf.cell(52, 5.5, _clip_line(pdf, f"Model: {job_card.get('vehicle_model', '')}", 51))
    inv_ref = linked_service.get("invoice_no", "") if linked_service else "Not Yet Billed"
    pdf.cell(W - 148, 5.5, _clip_line(pdf, f"Service Bill: {inv_ref}", W - 149), align="R")

    # Section 1: Final Inspection Status
    y_s1 = 28.0
    pdf.set_fill_color(240, 242, 245)
    pdf.rect(L, y_s1, W, 5.0, style="DF")
    pdf.set_xy(L + 2, y_s1 + 0.8)
    pdf.set_font("Helvetica", "B", 8)
    pdf.cell(W - 4, 3.5, "1. FINAL INSPECTION STATUS")

    s1_cols = [
        ("Job", 20.0),
        ("Washing", 26.0),
        ("Oil Change", 28.0),
        ("Jobs as Listed", 32.0),
        ("Pending (if any)", 42.0),
        ("Advice to Customer", W - 148.0),
    ]
    y_s1_hdr = y_s1 + 5.0
    cx = L
    pdf.set_font("Helvetica", "B", 7.2)
    for title, cw in s1_cols:
        pdf.rect(cx, y_s1_hdr, cw, 5.5, style="D")
        pdf.set_xy(cx + 1, y_s1_hdr + 1.0)
        pdf.cell(cw - 2, 3.5, title, align="C")
        cx += cw

    y_s1_row = y_s1_hdr + 5.5
    s1_vals = [
        "Status",
        str(job_card.get("final_washing") or ""),
        str(job_card.get("final_oil_change") or ""),
        str(job_card.get("final_jobs_listed") or ""),
        str(job_card.get("final_pending") or ""),
        str(job_card.get("final_advice") or ""),
    ]
    cx = L
    pdf.set_font("Helvetica", "", 7.2)
    for val, (_, cw) in zip(s1_vals, s1_cols):
        pdf.rect(cx, y_s1_row, cw, 8.0, style="D")
        pdf.set_xy(cx + 1.2, y_s1_row + 1.2)
        pdf.multi_cell(cw - 2.4, 3.0, _clip_line(pdf, val, cw - 3))
        cx += cw

    # Section 2: Parts Replaced (from linked saved Service Bill)
    y_s2 = y_s1_row + 10.5
    pdf.set_fill_color(240, 242, 245)
    pdf.rect(L, y_s2, W, 5.0, style="DF")
    pdf.set_xy(L + 2, y_s2 + 0.8)
    pdf.set_font("Helvetica", "B", 8)
    pdf.cell(120, 3.5, "2. PARTS REPLACED (FROM LINKED SERVICE BILL)")
    if not linked_service:
        pdf.set_font("Helvetica", "I", 7.2)
        pdf.cell(W - 124, 3.5, "No Service Bill linked yet", align="R")

    p_cols = [
        ("Sl.", 10.0, "C"),
        ("Job", 18.0, "C"),
        ("Part No.", 30.0, "L"),
        ("Part Name", 66.0, "L"),
        ("Qty.", 16.0, "R"),
        ("Amount", 26.0, "R"),
        ("Supervisor Sign", W - 166.0, "C"),
    ]

    def _draw_parts_header(y_pos: float) -> float:
        pdf.set_fill_color(232, 238, 248)
        px = L
        pdf.set_font("Helvetica", "B", 7.2)
        for title, cw, al in p_cols:
            pdf.rect(px, y_pos, cw, 5.5, style="DF")
            pdf.set_xy(px + 1, y_pos + 1.0)
            pdf.cell(cw - 2, 3.5, title, align=al)
            px += cw
        return y_pos + 5.5

    y_cur = _draw_parts_header(y_s2 + 5.0)
    row_h = 5.6
    # Ensure at least 10 readable rows on Page 2, and continue to Page 3+ if parts exceed Page 2 capacity
    total_rows_to_draw = max(10, len(linked_parts))
    max_y_page2 = 198.0  # Leaves room for Sections 3..7 on Page 2
    max_y_cont = 278.0

    for idx in range(total_rows_to_draw):
        limit_y = max_y_page2 if pdf.page_no() == 2 else max_y_cont
        if y_cur + row_h > limit_y:
            pdf.add_page()
            pdf.set_xy(L, 9.0)
            pdf.set_font("Helvetica", "B", 8.5)
            pdf.cell(W, 5.0, f"JOB CARD #{jc_num} - PARTS REPLACED (CONTINUED)")
            y_cur = _draw_parts_header(15.0)

        item = linked_parts[idx] if idx < len(linked_parts) else None
        px = L
        pdf.set_font("Helvetica", "", 7.2)
        if item:
            qty_val = float(item.get("qty") or 0)
            qty_str = str(int(qty_val)) if qty_val.is_integer() else f"{qty_val:.3g}"
            amt_val = item.get("line_total") if item.get("line_total") is not None else item.get("amount")
            row_vals = [
                str(idx + 1),
                "",
                str(item.get("part_no") or "-"),
                str(item.get("item_name") or ""),
                qty_str,
                _fmt_money(amt_val),
                "",
            ]
        else:
            row_vals = [str(idx + 1) if idx < 10 and not linked_parts else "", "", "", "", "", "", ""]

        for val, (_, cw, al) in zip(row_vals, p_cols):
            pdf.rect(px, y_cur, cw, row_h, style="D")
            pdf.set_xy(px + 1, y_cur + 1.0)
            pdf.cell(cw - 2, 3.6, _clip_line(pdf, val, cw - 2.5), align=al)
            px += cw
        y_cur += row_h

    # If parts overflowed onto a continuation page and left little room, start a clean footer page only if needed
    if pdf.page_no() > 2 and y_cur > 205.0:
        pdf.add_page()
        y_cur = 12.0
    elif pdf.page_no() == 2:
        y_cur = max(y_cur + 3.0, 198.0)
    else:
        y_cur += 4.0

    # Section 3 (Outside Jobs) + Section 5 (Cost Summary) side by side
    left_w = 102.0
    right_x = L + left_w + 4.0
    right_w = W - left_w - 4.0

    pdf.set_fill_color(240, 242, 245)
    pdf.rect(L, y_cur, left_w, 5.0, style="DF")
    pdf.set_xy(L + 2, y_cur + 0.8)
    pdf.set_font("Helvetica", "B", 7.8)
    pdf.cell(left_w - 4, 3.5, "3. OUTSIDE JOBS")

    pdf.rect(right_x, y_cur, right_w, 5.0, style="DF")
    pdf.set_xy(right_x + 2, y_cur + 0.8)
    pdf.cell(right_w - 4, 3.5, "5. COST SUMMARY (LINKED SERVICE BILL)")

    y_sec = y_cur + 5.0
    try:
        outside_jobs = json.loads(job_card.get("outside_jobs_json") or "[]")
    except Exception:
        outside_jobs = []
    # Outside jobs table header + 4 rows
    pdf.set_font("Helvetica", "B", 7.0)
    pdf.rect(L, y_sec, 74.0, 5.0, style="D")
    pdf.set_xy(L + 1.5, y_sec + 0.8)
    pdf.cell(71.0, 3.4, "Job Description")
    pdf.rect(L + 74.0, y_sec, left_w - 74.0, 5.0, style="D")
    pdf.set_xy(L + 75.0, y_sec + 0.8)
    pdf.cell(left_w - 76.0, 3.4, "Labour", align="R")

    pdf.set_font("Helvetica", "", 7.0)
    for oj_i in range(4):
        oy = y_sec + 5.0 + oj_i * 5.2
        oj = outside_jobs[oj_i] if oj_i < len(outside_jobs) else None
        pdf.rect(L, oy, 74.0, 5.2, style="D")
        pdf.set_xy(L + 1.5, oy + 0.9)
        pdf.cell(71.0, 3.4, _clip_line(pdf, oj.get("description", "") if oj else "", 70.0))
        pdf.rect(L + 74.0, oy, left_w - 74.0, 5.2, style="D")
        pdf.set_xy(L + 75.0, oy + 0.9)
        pdf.cell(left_w - 76.0, 3.4, _fmt_money(oj.get("labour", 0)) if oj else "", align="R")

    # Cost summary rows (5 rows x 5.16mm = 25.8mm, matching Outside Jobs height)
    if linked_service:
        cost_rows = [
            ("Total Labour", _fmt_money(linked_service.get("service_cost", 0))),
            ("Oil Change", "-"),
            ("Parts Amount", _fmt_money(linked_service.get("parts_cost", 0))),
            ("GST / Tax Total", _fmt_money(linked_service.get("tax_total", 0))),
            ("Grand Total", _fmt_money(linked_service.get("total", 0))),
        ]
    else:
        cost_rows = [
            ("Total Labour", ""),
            ("Oil Change", ""),
            ("Parts Amount", ""),
            ("GST / Tax Total", ""),
            ("Grand Total", ""),
        ]
    for ci, (clabel, cval) in enumerate(cost_rows):
        cy = y_sec + ci * 5.16
        is_grand = clabel == "Grand Total"
        pdf.set_font("Helvetica", "B" if is_grand else "", 7.2)
        pdf.rect(right_x, cy, right_w - 30.0, 5.16, style="D")
        pdf.set_xy(right_x + 1.5, cy + 0.9)
        pdf.cell(right_w - 33.0, 3.4, clabel)
        pdf.rect(right_x + right_w - 30.0, cy, 30.0, 5.16, style="D")
        pdf.set_xy(right_x + right_w - 29.0, cy + 0.9)
        pdf.cell(28.0, 3.4, cval, align="R")

    # Section 4 (Delivery Approval) + Section 6 (Estimate) side by side
    y_s4 = y_sec + 28.0
    pdf.set_fill_color(240, 242, 245)
    pdf.rect(L, y_s4, left_w, 5.0, style="DF")
    pdf.set_xy(L + 2, y_s4 + 0.8)
    pdf.set_font("Helvetica", "B", 7.8)
    pdf.cell(left_w - 4, 3.5, "4. DELIVERY APPROVAL")

    pdf.rect(right_x, y_s4, right_w, 5.0, style="DF")
    pdf.set_xy(right_x + 2, y_s4 + 0.8)
    pdf.cell(right_w - 4, 3.5, "6. ESTIMATE")

    y_b4 = y_s4 + 5.0
    pdf.rect(L, y_b4, left_w, 22.0, style="D")
    ok_deliv = bool(job_card.get("ok_for_delivery"))
    _draw_checkbox(pdf, L + 3, y_b4 + 3.0, ok_deliv, size=2.8)
    pdf.set_xy(L + 7.5, y_b4 + 2.6)
    pdf.set_font("Helvetica", "B", 7.4)
    pdf.cell(60, 3.8, "OK for Delivery")

    sup_name = (delivery.get("supervisor_name") or job_card.get("supervisor_name") or "")
    pdf.set_xy(L + 3, y_b4 + 8.5)
    pdf.set_font("Helvetica", "", 7.2)
    pdf.cell(left_w - 6, 3.8, _clip_line(pdf, f"Team Supervisor: {sup_name}", left_w - 7))
    pdf.line(L + 3, y_b4 + 17.5, L + left_w - 4, y_b4 + 17.5)
    pdf.set_xy(L + 3, y_b4 + 18.0)
    pdf.set_font("Helvetica", "B", 6.8)
    pdf.cell(left_w - 6, 3.2, "Supervisor Signature", align="R")

    est_rows = [
        ("Labour", job_card.get("est_labour")),
        ("Parts", job_card.get("est_parts")),
        ("Consumables", job_card.get("est_consumables")),
        ("Total", job_card.get("est_total")),
    ]
    for ei, (elabel, eval_) in enumerate(est_rows):
        ey = y_b4 + ei * 5.5
        pdf.set_font("Helvetica", "B" if elabel == "Total" else "", 7.2)
        pdf.rect(right_x, ey, right_w - 30.0, 5.5, style="D")
        pdf.set_xy(right_x + 1.5, ey + 1.0)
        pdf.cell(right_w - 33.0, 3.5, elabel)
        pdf.rect(right_x + right_w - 30.0, ey, 30.0, 5.5, style="D")
        pdf.set_xy(right_x + right_w - 29.0, ey + 1.0)
        pdf.cell(28.0, 3.5, _fmt_money(eval_) if eval_ is not None else "", align="R")

    # Section 7: Footer Terms & Shop Contact
    y_s7 = y_b4 + 25.0
    pdf.rect(L, y_s7, W, 13.0, style="D")
    pdf.set_xy(L + 2.5, y_s7 + 1.8)
    pdf.set_font("Helvetica", "B", 7.3)
    pdf.cell(W - 5, 4.0, "Demurrage charges @ Rs. 20 per day after one day.")
    pdf.set_xy(L + 2.5, y_s7 + 6.5)
    pdf.set_font("Helvetica", "", 7.0)
    pdf.cell(W - 5, 4.0, _clip_line(pdf, f"{shop.get('shop_name', 'SWARNA GOWRI AUTO WORLD')} | Ph: {phones} | {shop.get('shop_address', '')}", W - 6))

    pdf.output(str(out_path))
    return out_path
