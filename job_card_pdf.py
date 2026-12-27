"""One-page A4 portrait Quick Service Job Card PDF generator for SWARNA GOWRI AUTO WORLD."""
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
) -> Path:
    """
    Generate an exact one-page A4 portrait (210mm x 297mm) printable Quick Service Job Card PDF.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    job_card = dict(job_card)
    standard_jobs = [dict(r) for r in standard_jobs]
    additional_jobs = [dict(r) for r in additional_jobs]
    inspections = [dict(r) for r in inspections]
    damages = [dict(r) for r in damages]
    repair_history = [dict(r) for r in repair_history]
    delivery = dict(delivery) if delivery else {}
    jc_num = int(job_card["job_card_number"])
    out_path = out_dir / f"JobCard_{jc_num}.pdf"

    pdf = FPDF(orientation="P", unit="mm", format="A4")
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

    pdf.output(str(out_path))
    return out_path
