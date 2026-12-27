"""Invoice PDF generator for SWARNA GOWRI AUTO WORLD."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

from fpdf import FPDF
from fpdf.enums import XPos, YPos

try:
    from desktop.paths import get_resource_root
except Exception:
    def get_resource_root() -> Path:
        return Path(__file__).resolve().parent


# Configurable invoice watermark settings
WATERMARK_ENABLED = True
WATERMARK_WIDTH_MM = 165.0
WATERMARK_ASPECT_HEIGHT_OVER_WIDTH = 424.0 / 723.0  # Preserves original 723x424 ratio


def _branding_asset(filename: str) -> Path | None:
    root = get_resource_root()
    candidate = root / "static" / "images" / filename
    return candidate if candidate.exists() else None


class _BrandedInvoicePDF(FPDF):
    """FPDF subclass that renders the subtle faded watermark behind every page."""

    def __init__(self, watermark_path: Path | None = None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._watermark_path = watermark_path

    def header(self) -> None:
        if not WATERMARK_ENABLED or not self._watermark_path or not self._watermark_path.exists():
            return
        # Draw centered background watermark before any page content so it sits behind text & tables
        page_w = self.w
        page_h = self.h
        wm_w = min(WATERMARK_WIDTH_MM, page_w - 28.0)
        wm_h = wm_w * WATERMARK_ASPECT_HEIGHT_OVER_WIDTH
        x = (page_w - wm_w) / 2.0
        y = (page_h - wm_h) / 2.0
        self.image(str(self._watermark_path), x=x, y=y, w=wm_w, h=wm_h)


def _ascii_safe(text: Any) -> str:
    """Normalize text for built-in PDF Helvetica font (replace unsupported symbols cleanly)."""
    raw = str(text or "")
    return (
        raw.replace("₹", "Rs. ")
        .replace("·", "|")
        .replace("—", "-")
        .replace("–", "-")
        .encode("latin-1", "replace")
        .decode("latin-1")
    )


def _fmt_qty(val: Any) -> str:
    try:
        num = float(val or 0)
        return str(int(num)) if num.is_integer() else f"{num:.3g}"
    except (TypeError, ValueError):
        return "0"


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


def _format_display_date(raw_date: Any) -> str:
    text = str(raw_date or "").strip()
    try:
        dt = datetime.strptime(text, "%Y-%m-%d")
        return f"{dt.day} {dt.strftime('%B %Y')}"
    except ValueError:
        return text


def invoice_pdf_filename(invoice_no: str, revision_count: int = 0) -> str:
    safe_no = "".join(ch for ch in str(invoice_no) if ch.isalnum() or ch in ("-", "_"))
    if revision_count > 0:
        return f"{safe_no}_rev{revision_count}.pdf"
    return f"{safe_no}.pdf"


def generate_invoice_pdf(
    kind: str,
    bill: Mapping[str, Any],
    items: Sequence[Mapping[str, Any]],
    shop: Mapping[str, Any],
    pdf_dir: Path,
    revision_count: int = 0,
) -> Path:
    """Generate (or regenerate) the current A4 PDF for a sales or service invoice."""
    pdf_dir.mkdir(parents=True, exist_ok=True)
    invoice_no = str(bill["invoice_no"])
    safe_no = "".join(ch for ch in invoice_no if ch.isalnum() or ch in ("-", "_"))
    out_path = pdf_dir / f"{kind}_{safe_no}.pdf"

    watermark_path = _branding_asset("bill_background_faded.jpg")
    logo_path = _branding_asset("logo_god_thumb.jpg") or _branding_asset("logo_god.jpg")

    pdf = _BrandedInvoicePDF(watermark_path=watermark_path, orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=14)
    pdf.add_page()

    blue = (23, 77, 165)
    dark = (23, 41, 67)
    muted = (95, 110, 130)
    light_bg = (244, 247, 252)
    border = (218, 226, 238)

    # Header logo + Shop info (preserving 3:4 portrait aspect ratio of god_photo_for_logo.jpg)
    if logo_path:
        pdf.set_draw_color(*border)
        pdf.rect(12, 11, 15, 20, style="D")
        pdf.image(str(logo_path), x=12.4, y=11.4, w=14.2, h=19.2)
    else:
        pdf.set_fill_color(*blue)
        pdf.set_text_color(255, 255, 255)
        pdf.set_font("Helvetica", "B", 14)
        pdf.rect(12, 12, 14, 14, style="F")
        pdf.set_xy(12, 15.5)
        pdf.cell(14, 7, "SG", align="C")

    pdf.set_xy(30, 12)
    pdf.set_text_color(*blue)
    pdf.set_font("Helvetica", "B", 15)
    pdf.cell(110, 6, _ascii_safe(shop.get("shop_name", "SWARNA GOWRI AUTO WORLD")), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_x(30)
    pdf.set_text_color(*muted)
    pdf.set_font("Helvetica", "", 8.5)
    owner = _ascii_safe(shop.get("owner_name", ""))
    if owner:
        pdf.cell(110, 4.2, owner, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_x(30)
    addr = _ascii_safe(shop.get("shop_address", ""))
    if addr:
        pdf.multi_cell(105, 4.2, addr)
        pdf.set_x(30)
    phones = " / ".join(p for p in [shop.get("primary_phone", ""), shop.get("shop_phone", "")] if p)
    if phones:
        pdf.cell(110, 4.2, _ascii_safe(f"Mob: {phones}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    y_header_left = pdf.get_y()

    # Right title
    pdf.set_xy(140, 12)
    pdf.set_text_color(*blue)
    pdf.set_font("Helvetica", "B", 14)
    pdf.cell(58, 6, "SERVICE INVOICE" if kind == "service" else "SALES INVOICE", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_x(140)
    pdf.set_text_color(*muted)
    pdf.set_font("Helvetica", "", 8)
    pdf.cell(58, 4.5, _ascii_safe(shop.get("business_type", "")), align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    if revision_count > 0:
        pdf.set_x(140)
        pdf.set_font("Helvetica", "B", 8)
        pdf.cell(58, 4.5, f"Current Version: Rev #{revision_count}", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    y_header_right = pdf.get_y()

    # Blue divider — always below both left shop block and right title block
    y_rule = max(y_header_left, y_header_right, 33) + 4
    pdf.set_draw_color(*blue)
    pdf.set_line_width(0.8)
    pdf.line(12, y_rule, 198, y_rule)
    pdf.set_line_width(0.2)

    # Customer & Invoice metadata
    y_meta = y_rule + 5
    pdf.set_xy(12, y_meta)
    pdf.set_text_color(*blue)
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(95, 5, "Customer & Vehicle Details" if kind == "service" else "Customer Details", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_text_color(*dark)
    pdf.set_font("Helvetica", "", 9)
    cust_name = _ascii_safe(bill["customer_name"] or "Walk-in customer")
    cust_phone = _ascii_safe(bill["customer_phone"] or "-")
    pdf.set_x(12)
    pdf.cell(95, 5, f"Name: {cust_name}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_x(12)
    pdf.cell(95, 5, f"Mobile: {cust_phone}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    if kind == "service":
        pdf.set_x(12)
        pdf.cell(95, 5, _ascii_safe(f"Vehicle No: {bill['vehicle_no'] or '-'}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_x(12)
        pdf.cell(95, 5, _ascii_safe(f"Model: {bill['vehicle_model'] or '-'}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_x(12)
        pdf.cell(95, 5, _ascii_safe(f"Last KM: {bill['last_km'] or '-'}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    else:
        pdf.set_x(12)
        pdf.multi_cell(95, 5, _ascii_safe(f"Address: {bill['customer_address'] or '-'}"))
    y_left_end = pdf.get_y()

    pdf.set_xy(120, y_meta + 5)
    pdf.cell(78, 5, _ascii_safe(f"Invoice No: {invoice_no}"), align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    if kind == "service":
        pdf.set_x(120)
        pdf.cell(78, 5, _ascii_safe(f"Job Card No: {bill['job_card_no']}"), align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    bill_date = _format_display_date(bill["service_date"] if kind == "service" else bill["sale_date"])
    pdf.set_x(120)
    pdf.cell(78, 5, _ascii_safe(f"Date: {bill_date}"), align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_x(120)
    pdf.cell(78, 5, _ascii_safe(f"Payment: {bill['payment_mode']}"), align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    y_right_end = pdf.get_y()

    y_cur = max(y_left_end, y_right_end) + 4
    pdf.set_draw_color(*border)
    pdf.line(12, y_cur, 198, y_cur)
    y_cur += 5

    # Parts table
    part_items = [it for it in items if kind == "sales" or it["item_type"] == "part"]
    pdf.set_xy(12, y_cur)
    pdf.set_text_color(*blue)
    pdf.set_font("Helvetica", "B", 10.5)
    pdf.cell(186, 6, "Spare Parts" if kind == "service" else "Items Sold", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_fill_color(*blue)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 8.5)
    if kind == "sales":
        pdf.cell(34, 7, "Part No", border=1, fill=True)
        pdf.cell(78, 7, "Part Name", border=1, fill=True)
        pdf.cell(18, 7, "Qty", border=1, align="R", fill=True)
        pdf.cell(28, 7, "Rate", border=1, align="R", fill=True)
        pdf.cell(28, 7, "Amount", border=1, align="R", fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    else:
        pdf.cell(112, 7, "Part Name", border=1, fill=True)
        pdf.cell(18, 7, "Qty", border=1, align="R", fill=True)
        pdf.cell(28, 7, "Rate", border=1, align="R", fill=True)
        pdf.cell(28, 7, "Amount", border=1, align="R", fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_text_color(*dark)
    pdf.set_font("Helvetica", "", 8.5)
    if part_items:
        for idx, item in enumerate(part_items):
            fill = idx % 2 == 1
            if fill:
                pdf.set_fill_color(*light_bg)
            if kind == "sales":
                pdf.cell(34, 6.5, _ascii_safe(item["part_no_snapshot"])[:20], border=1, fill=fill)
                pdf.cell(78, 6.5, _ascii_safe(item["part_name_snapshot"])[:44], border=1, fill=fill)
            else:
                pdf.cell(112, 6.5, _ascii_safe(item["item_name"])[:60], border=1, fill=fill)
            pdf.cell(18, 6.5, _fmt_qty(item["qty"]), border=1, align="R", fill=fill)
            pdf.cell(28, 6.5, _fmt_money(item["rate"]), border=1, align="R", fill=fill)
            pdf.cell(28, 6.5, _fmt_money(item["amount"]), border=1, align="R", fill=fill, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    else:
        pdf.cell(186, 6.5, "No spare parts", border=1, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    # Labour table for service invoices
    if kind == "service":
        labour_items = [it for it in items if it["item_type"] == "labour"]
        pdf.ln(4)
        pdf.set_text_color(*blue)
        pdf.set_font("Helvetica", "B", 10.5)
        pdf.cell(186, 6, "Services / Labour Charges", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_fill_color(*blue)
        pdf.set_text_color(255, 255, 255)
        pdf.set_font("Helvetica", "B", 8.5)
        pdf.cell(158, 7, "Service Name", border=1, fill=True)
        pdf.cell(28, 7, "Amount", border=1, align="R", fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

        pdf.set_text_color(*dark)
        pdf.set_font("Helvetica", "", 8.5)
        if labour_items:
            for idx, item in enumerate(labour_items):
                fill = idx % 2 == 1
                if fill:
                    pdf.set_fill_color(*light_bg)
                pdf.cell(158, 6.5, _ascii_safe(item["item_name"])[:80], border=1, fill=fill)
                pdf.cell(28, 6.5, _fmt_money(item["amount"]), border=1, align="R", fill=fill, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        else:
            pdf.cell(186, 6.5, "No service charges", border=1, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    # Bottom notes + totals (avoid splitting totals/footer across pages)
    pdf.ln(6)
    if pdf.get_y() > 225:
        pdf.add_page()
    y_bottom = pdf.get_y()
    y_notes_end = y_bottom
    if bill["notes"]:
        pdf.set_xy(12, y_bottom)
        pdf.set_font("Helvetica", "B", 9)
        pdf.set_text_color(*dark)
        pdf.cell(100, 5, "Notes:", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_font("Helvetica", "", 8.5)
        pdf.set_text_color(*muted)
        pdf.multi_cell(100, 4.5, _ascii_safe(bill["notes"]))
        y_notes_end = pdf.get_y()

    pdf.set_xy(124, y_bottom)
    pdf.set_font("Helvetica", "", 9)
    pdf.set_text_color(*dark)

    def _tot_row(label: str, value: str, highlight: bool = False) -> None:
        pdf.set_x(124)
        if highlight:
            pdf.set_fill_color(*blue)
            pdf.set_text_color(255, 255, 255)
            pdf.set_font("Helvetica", "B", 9.5)
            pdf.cell(42, 7.5, label, border=1, fill=True)
            pdf.cell(32, 7.5, value, border=1, align="R", fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.set_text_color(*dark)
            pdf.set_font("Helvetica", "", 9)
        else:
            pdf.cell(42, 6, label, border="B")
            pdf.set_font("Helvetica", "B", 9)
            pdf.cell(32, 6, value, border="B", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.set_font("Helvetica", "", 9)

    if kind == "service":
        _tot_row("Parts Cost", _fmt_money(bill["parts_cost"]))
        _tot_row("Service Cost", _fmt_money(bill["service_cost"]))
    else:
        _tot_row("Subtotal", _fmt_money(bill["subtotal"]))
    _tot_row("Discount", _fmt_money(bill["discount"]))
    _tot_row("Advance", _fmt_money(bill["advance"]))
    total_label = "Estimated Total" if kind == "service" else "Total Amount"
    _tot_row(total_label, _fmt_money(bill["total"]), highlight=True)
    balance_due = max(float(bill["total"] or 0) - float(bill["advance"] or 0), 0.0)
    _tot_row("Balance Due", _fmt_money(balance_due))
    y_totals_end = pdf.get_y()

    pdf.set_y(max(y_notes_end, y_totals_end) + 8)
    if pdf.get_y() > 272:
        pdf.add_page()
    pdf.set_draw_color(*border)
    pdf.line(12, pdf.get_y(), 198, pdf.get_y())
    pdf.ln(3)
    pdf.set_text_color(*muted)
    pdf.set_font("Helvetica", "", 8.5)
    pdf.cell(186, 5, _ascii_safe(f"Thank you for choosing {shop.get('shop_name', 'SWARNA GOWRI AUTO WORLD')}"), align="C", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "", 7.5)
    version_tag = f" | Revision #{revision_count}" if revision_count > 0 else " | Original"
    pdf.cell(186, 4, f"Computer-generated invoice{version_tag} | Keep this bill for your records", align="C", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.output(str(out_path))
    return out_path
