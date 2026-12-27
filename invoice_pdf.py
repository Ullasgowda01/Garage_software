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

try:
    from tax_engine import UNION_TERRITORIES_UTGST
except Exception:
    UNION_TERRITORIES_UTGST = set()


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


def _clip(pdf: FPDF, text: Any, max_w: float) -> str:
    s = _ascii_safe(text)
    if pdf.get_string_width(s) <= max_w:
        return s
    while len(s) > 1 and pdf.get_string_width(s + "..") > max_w:
        s = s[:-1]
    return (s + "..") if s else ""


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


def _fmt_num(val: Any) -> str:
    try:
        amount = float(val or 0)
    except (TypeError, ValueError):
        amount = 0.0
    return f"{amount:,.2f}"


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


def _bget(obj: Mapping[str, Any], key: str, default: Any = "") -> Any:
    try:
        val = obj[key]
        return default if val is None else val
    except (KeyError, IndexError, TypeError):
        return default


def generate_invoice_pdf(
    kind: str,
    bill: Mapping[str, Any],
    items: Sequence[Mapping[str, Any]],
    shop: Mapping[str, Any],
    pdf_dir: Path,
    revision_count: int = 0,
    qr_image_path: Path | None = None,
) -> Path:
    """Generate (or regenerate) the current A4 PDF for a sales or service invoice."""
    pdf_dir.mkdir(parents=True, exist_ok=True)
    invoice_no = str(bill["invoice_no"])
    safe_no = "".join(ch for ch in invoice_no if ch.isalnum() or ch in ("-", "_"))
    out_path = pdf_dir / f"{kind}_{safe_no}.pdf"

    is_gst_bill = bool(int(_bget(bill, "is_gst_bill", 0) or 0))
    doc_type = str(_bget(bill, "document_type", "") or "").strip()
    seller_gstin = str(_bget(bill, "seller_gstin", "") or shop.get("gstin", "") or "").strip()
    customer_gstin = str(_bget(bill, "customer_gstin", "") or "").strip()
    place_of_supply = str(_bget(bill, "place_of_supply", "") or "").strip()
    supply_type = str(_bget(bill, "supply_type", "") or "").strip()
    reverse_charge = bool(int(_bget(bill, "reverse_charge", 0) or 0))

    if is_gst_bill:
        header_title = "GST TAX INVOICE"
        sub_title = "SERVICE INVOICE" if kind == "service" else "SALES INVOICE"
    elif doc_type == "Bill of Supply":
        header_title = "BILL OF SUPPLY"
        sub_title = "SERVICE BILL" if kind == "service" else "SALES BILL"
    else:
        header_title = "SERVICE INVOICE" if kind == "service" else "SALES INVOICE"
        sub_title = str(shop.get("business_type", "") or "")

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

    # Header logo + Shop info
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

    pdf.set_xy(30, 11.5)
    pdf.set_text_color(*blue)
    pdf.set_font("Helvetica", "B", 14.5)
    pdf.cell(108, 5.8, _ascii_safe(shop.get("shop_name", "SWARNA GOWRI AUTO WORLD")), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_x(30)
    pdf.set_text_color(*muted)
    pdf.set_font("Helvetica", "", 8.2)
    owner = _ascii_safe(shop.get("owner_name", ""))
    if owner:
        pdf.cell(108, 4.0, owner, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_x(30)
    addr = _ascii_safe(shop.get("shop_address", ""))
    if addr:
        pdf.multi_cell(105, 4.0, addr)
        pdf.set_x(30)
    phones = " / ".join(p for p in [shop.get("primary_phone", ""), shop.get("shop_phone", "")] if p)
    if phones:
        pdf.cell(108, 4.0, _ascii_safe(f"Mob: {phones}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_x(30)
    if seller_gstin:
        pdf.set_text_color(*dark)
        pdf.set_font("Helvetica", "B", 8.2)
        pdf.cell(108, 4.2, _ascii_safe(f"GSTIN: {seller_gstin}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    y_header_left = pdf.get_y()

    # Right title
    pdf.set_xy(138, 12)
    pdf.set_text_color(*blue)
    pdf.set_font("Helvetica", "B", 13.5)
    pdf.cell(60, 6, header_title, align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_x(138)
    pdf.set_text_color(*muted)
    pdf.set_font("Helvetica", "", 8)
    pdf.cell(60, 4.2, _ascii_safe(sub_title), align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    if revision_count > 0:
        pdf.set_x(138)
        pdf.set_font("Helvetica", "B", 8)
        pdf.cell(60, 4.2, f"Current Version: Rev #{revision_count}", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    y_header_right = pdf.get_y()

    # Blue divider
    y_rule = max(y_header_left, y_header_right, 33) + 3.5
    pdf.set_draw_color(*blue)
    pdf.set_line_width(0.8)
    pdf.line(12, y_rule, 198, y_rule)
    pdf.set_line_width(0.2)

    # Customer & Invoice metadata
    y_meta = y_rule + 4.5
    pdf.set_xy(12, y_meta)
    pdf.set_text_color(*blue)
    pdf.set_font("Helvetica", "B", 9.5)
    pdf.cell(95, 5, "Customer & Vehicle Details" if kind == "service" else "Customer Details", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_text_color(*dark)
    pdf.set_font("Helvetica", "", 8.6)
    cust_name = _ascii_safe(_bget(bill, "customer_name", "") or "Walk-in customer")
    cust_phone = _ascii_safe(_bget(bill, "customer_phone", "") or "-")
    pdf.set_x(12)
    pdf.cell(95, 4.5, f"Name: {cust_name}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_x(12)
    pdf.cell(95, 4.5, f"Mobile: {cust_phone}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    if kind == "service":
        pdf.set_x(12)
        pdf.cell(95, 4.5, _ascii_safe(f"Vehicle No: {_bget(bill, 'vehicle_no', '-') or '-'}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_x(12)
        pdf.cell(95, 4.5, _ascii_safe(f"Model: {_bget(bill, 'vehicle_model', '-') or '-'}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_x(12)
        pdf.cell(95, 4.5, _ascii_safe(f"Last KM: {_bget(bill, 'last_km', '-') or '-'}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    else:
        pdf.set_x(12)
        pdf.multi_cell(95, 4.5, _ascii_safe(f"Address: {_bget(bill, 'customer_address', '-') or '-'}"))
    if customer_gstin:
        pdf.set_x(12)
        pdf.cell(95, 4.5, _ascii_safe(f"Customer GSTIN: {customer_gstin}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    y_left_end = pdf.get_y()

    pdf.set_xy(116, y_meta + 4.5)
    pdf.cell(82, 4.5, _ascii_safe(f"Invoice No: {invoice_no}"), align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    if kind == "service":
        pdf.set_x(116)
        pdf.cell(82, 4.5, _ascii_safe(f"Job Card No: {_bget(bill, 'job_card_no', '-')}"), align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    bill_date = _format_display_date(_bget(bill, "service_date" if kind == "service" else "sale_date"))
    pdf.set_x(116)
    pdf.cell(82, 4.5, _ascii_safe(f"Date: {bill_date}"), align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_x(116)
    pdf.cell(82, 4.5, _ascii_safe(f"Payment: {_bget(bill, 'payment_mode', 'Cash')}"), align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    if is_gst_bill and place_of_supply:
        pdf.set_x(116)
        pos_label = f"Place of Supply: {place_of_supply}"
        if supply_type:
            pos_label += f" ({supply_type})"
        pdf.cell(82, 4.5, _ascii_safe(pos_label), align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    if is_gst_bill and reverse_charge:
        pdf.set_x(116)
        pdf.cell(82, 4.5, "Reverse Charge: Yes", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    y_right_end = pdf.get_y()

    y_cur = max(y_left_end, y_right_end) + 3.5
    pdf.set_draw_color(*border)
    pdf.line(12, y_cur, 198, y_cur)
    y_cur += 4.5

    # Parts table
    part_items = [it for it in items if kind == "sales" or _bget(it, "item_type", "part") == "part"]
    pdf.set_xy(12, y_cur)
    pdf.set_text_color(*blue)
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(186, 5.5, "Spare Parts & Tyres" if kind == "service" else "Items Sold", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    def _draw_parts_hdr() -> None:
        pdf.set_fill_color(*blue)
        pdf.set_text_color(255, 255, 255)
        if is_gst_bill:
            pdf.set_font("Helvetica", "B", 7.3)
            pdf.cell(7, 6.5, "Sl", border=1, align="C", fill=True)
            pdf.cell(20, 6.5, "Part No", border=1, fill=True)
            pdf.cell(39, 6.5, "Description", border=1, fill=True)
            pdf.cell(16, 6.5, "HSN", border=1, align="C", fill=True)
            pdf.cell(10, 6.5, "Qty", border=1, align="R", fill=True)
            pdf.cell(18, 6.5, "Rate", border=1, align="R", fill=True)
            pdf.cell(14, 6.5, "Disc.", border=1, align="R", fill=True)
            pdf.cell(19, 6.5, "Taxable", border=1, align="R", fill=True)
            pdf.cell(10, 6.5, "GST%", border=1, align="R", fill=True)
            pdf.cell(15, 6.5, "Tax", border=1, align="R", fill=True)
            pdf.cell(18, 6.5, "Total", border=1, align="R", fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        else:
            pdf.set_font("Helvetica", "B", 8.5)
            if kind == "sales":
                pdf.cell(34, 6.5, "Part No", border=1, fill=True)
                pdf.cell(78, 6.5, "Part Name", border=1, fill=True)
                pdf.cell(18, 6.5, "Qty", border=1, align="R", fill=True)
                pdf.cell(28, 6.5, "Rate", border=1, align="R", fill=True)
                pdf.cell(28, 6.5, "Amount", border=1, align="R", fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            else:
                pdf.cell(112, 6.5, "Part Name", border=1, fill=True)
                pdf.cell(18, 6.5, "Qty", border=1, align="R", fill=True)
                pdf.cell(28, 6.5, "Rate", border=1, align="R", fill=True)
                pdf.cell(28, 6.5, "Amount", border=1, align="R", fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    _draw_parts_hdr()
    pdf.set_text_color(*dark)
    if part_items:
        for idx, item in enumerate(part_items):
            if pdf.get_y() > 265:
                pdf.add_page()
                _draw_parts_hdr()
                pdf.set_text_color(*dark)
            fill = idx % 2 == 1
            if fill:
                pdf.set_fill_color(*light_bg)
            if is_gst_bill:
                pdf.set_font("Helvetica", "", 7.2)
                pno = _bget(item, "part_no_snapshot", "") or _bget(item, "part_no", "") or "-"
                pname = _bget(item, "part_name_snapshot", "") or _bget(item, "item_name", "")
                hsn = _bget(item, "hsn_code", "") or "-"
                disc_a = float(_bget(item, "discount_alloc", 0) or 0)
                taxable_v = float(_bget(item, "taxable_value", 0) or 0)
                grate = float(_bget(item, "gst_rate", 0) or 0)
                ltax = float(_bget(item, "cgst_amount", 0) or 0) + float(_bget(item, "sgst_amount", 0) or 0) + float(_bget(item, "igst_amount", 0) or 0)
                ltot = float(_bget(item, "line_total", 0) or _bget(item, "amount", 0) or 0)
                pdf.cell(7, 6.0, str(idx + 1), border=1, align="C", fill=fill)
                pdf.cell(20, 6.0, _clip(pdf, pno, 18.5), border=1, fill=fill)
                pdf.cell(39, 6.0, _clip(pdf, pname, 37.5), border=1, fill=fill)
                pdf.cell(16, 6.0, _clip(pdf, hsn, 14.5), border=1, align="C", fill=fill)
                pdf.cell(10, 6.0, _fmt_qty(item["qty"]), border=1, align="R", fill=fill)
                pdf.cell(18, 6.0, _fmt_num(item["rate"]), border=1, align="R", fill=fill)
                pdf.cell(14, 6.0, _fmt_num(disc_a), border=1, align="R", fill=fill)
                pdf.cell(19, 6.0, _fmt_num(taxable_v), border=1, align="R", fill=fill)
                pdf.cell(10, 6.0, f"{grate:g}%", border=1, align="R", fill=fill)
                pdf.cell(15, 6.0, _fmt_num(ltax), border=1, align="R", fill=fill)
                pdf.cell(18, 6.0, _fmt_num(ltot), border=1, align="R", fill=fill, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            else:
                pdf.set_font("Helvetica", "", 8.4)
                if kind == "sales":
                    pdf.cell(34, 6.2, _clip(pdf, _bget(item, "part_no_snapshot", ""), 32), border=1, fill=fill)
                    pdf.cell(78, 6.2, _clip(pdf, _bget(item, "part_name_snapshot", ""), 76), border=1, fill=fill)
                else:
                    pdf.cell(112, 6.2, _clip(pdf, _bget(item, "item_name", ""), 110), border=1, fill=fill)
                pdf.cell(18, 6.2, _fmt_qty(item["qty"]), border=1, align="R", fill=fill)
                pdf.cell(28, 6.2, _fmt_money(item["rate"]), border=1, align="R", fill=fill)
                pdf.cell(28, 6.2, _fmt_money(item["amount"]), border=1, align="R", fill=fill, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    else:
        pdf.set_font("Helvetica", "", 8.4)
        pdf.cell(186, 6.2, "No spare parts", border=1, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    # Labour table for service invoices
    if kind == "service":
        labour_items = [it for it in items if _bget(it, "item_type", "") == "labour"]
        pdf.ln(3.5)
        if pdf.get_y() > 255:
            pdf.add_page()
        pdf.set_text_color(*blue)
        pdf.set_font("Helvetica", "B", 10)
        pdf.cell(186, 5.5, "Services / Labour Charges", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

        def _draw_labour_hdr() -> None:
            pdf.set_fill_color(*blue)
            pdf.set_text_color(255, 255, 255)
            if is_gst_bill:
                pdf.set_font("Helvetica", "B", 7.3)
                pdf.cell(7, 6.5, "Sl", border=1, align="C", fill=True)
                pdf.cell(69, 6.5, "Service Description", border=1, fill=True)
                pdf.cell(16, 6.5, "SAC", border=1, align="C", fill=True)
                pdf.cell(18, 6.5, "Rate", border=1, align="R", fill=True)
                pdf.cell(14, 6.5, "Disc.", border=1, align="R", fill=True)
                pdf.cell(19, 6.5, "Taxable", border=1, align="R", fill=True)
                pdf.cell(10, 6.5, "GST%", border=1, align="R", fill=True)
                pdf.cell(15, 6.5, "Tax", border=1, align="R", fill=True)
                pdf.cell(18, 6.5, "Total", border=1, align="R", fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            else:
                pdf.set_font("Helvetica", "B", 8.5)
                pdf.cell(158, 6.5, "Service Name", border=1, fill=True)
                pdf.cell(28, 6.5, "Amount", border=1, align="R", fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

        _draw_labour_hdr()
        pdf.set_text_color(*dark)
        if labour_items:
            for idx, item in enumerate(labour_items):
                if pdf.get_y() > 265:
                    pdf.add_page()
                    _draw_labour_hdr()
                    pdf.set_text_color(*dark)
                fill = idx % 2 == 1
                if fill:
                    pdf.set_fill_color(*light_bg)
                if is_gst_bill:
                    pdf.set_font("Helvetica", "", 7.2)
                    sac = _bget(item, "hsn_code", "") or "-"
                    disc_a = float(_bget(item, "discount_alloc", 0) or 0)
                    taxable_v = float(_bget(item, "taxable_value", 0) or 0)
                    grate = float(_bget(item, "gst_rate", 0) or 0)
                    ltax = float(_bget(item, "cgst_amount", 0) or 0) + float(_bget(item, "sgst_amount", 0) or 0) + float(_bget(item, "igst_amount", 0) or 0)
                    ltot = float(_bget(item, "line_total", 0) or _bget(item, "amount", 0) or 0)
                    pdf.cell(7, 6.0, str(idx + 1), border=1, align="C", fill=fill)
                    pdf.cell(69, 6.0, _clip(pdf, _bget(item, "item_name", ""), 67.5), border=1, fill=fill)
                    pdf.cell(16, 6.0, _clip(pdf, sac, 14.5), border=1, align="C", fill=fill)
                    pdf.cell(18, 6.0, _fmt_num(item["amount"]), border=1, align="R", fill=fill)
                    pdf.cell(14, 6.0, _fmt_num(disc_a), border=1, align="R", fill=fill)
                    pdf.cell(19, 6.0, _fmt_num(taxable_v), border=1, align="R", fill=fill)
                    pdf.cell(10, 6.0, f"{grate:g}%", border=1, align="R", fill=fill)
                    pdf.cell(15, 6.0, _fmt_num(ltax), border=1, align="R", fill=fill)
                    pdf.cell(18, 6.0, _fmt_num(ltot), border=1, align="R", fill=fill, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
                else:
                    pdf.set_font("Helvetica", "", 8.4)
                    pdf.cell(158, 6.2, _clip(pdf, _bget(item, "item_name", ""), 155), border=1, fill=fill)
                    pdf.cell(28, 6.2, _fmt_money(item["amount"]), border=1, align="R", fill=fill, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        else:
            pdf.set_font("Helvetica", "", 8.4)
            pdf.cell(186, 6.2, "No service charges", border=1, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    # Bottom tax breakup + notes + totals
    pdf.ln(5)
    if pdf.get_y() > 212:
        pdf.add_page()
    y_bottom = pdf.get_y()

    # Left column: Rate-wise GST breakup (when GST bill) + Notes + optional UPI QR
    pdf.set_xy(12, y_bottom)
    if is_gst_bill and items:
        rate_groups: dict[float, dict[str, float]] = {}
        for it in items:
            gr = round(float(_bget(it, "gst_rate", 0) or 0), 2)
            grp = rate_groups.setdefault(gr, {"taxable": 0.0, "cgst": 0.0, "sgst": 0.0, "igst": 0.0})
            grp["taxable"] += float(_bget(it, "taxable_value", 0) or 0)
            grp["cgst"] += float(_bget(it, "cgst_amount", 0) or 0)
            grp["sgst"] += float(_bget(it, "sgst_amount", 0) or 0)
            grp["igst"] += float(_bget(it, "igst_amount", 0) or 0)

        pdf.set_text_color(*blue)
        pdf.set_font("Helvetica", "B", 8.2)
        pdf.cell(102, 5, "GST Rate Summary", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_x(12)
        pdf.set_fill_color(*light_bg)
        pdf.set_text_color(*dark)
        pdf.set_font("Helvetica", "B", 7.2)
        igst_total_val = float(_bget(bill, "igst_total", 0) or 0)
        is_ut = place_of_supply in UNION_TERRITORIES_UTGST
        sgst_lbl = "UTGST" if is_ut else "SGST"
        pdf.cell(16, 5.2, "GST %", border=1, align="R", fill=True)
        pdf.cell(26, 5.2, "Taxable", border=1, align="R", fill=True)
        if igst_total_val > 0:
            pdf.cell(32, 5.2, "IGST", border=1, align="R", fill=True)
        else:
            pdf.cell(16, 5.2, "CGST", border=1, align="R", fill=True)
            pdf.cell(16, 5.2, sgst_lbl, border=1, align="R", fill=True)
        pdf.cell(28, 5.2, "Total Tax", border=1, align="R", fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

        pdf.set_font("Helvetica", "", 7.2)
        for gr in sorted(rate_groups):
            grp = rate_groups[gr]
            pdf.set_x(12)
            pdf.cell(16, 5.0, f"{gr:g}%", border=1, align="R")
            pdf.cell(26, 5.0, _fmt_num(grp["taxable"]), border=1, align="R")
            if igst_total_val > 0:
                pdf.cell(32, 5.0, _fmt_num(grp["igst"]), border=1, align="R")
            else:
                pdf.cell(16, 5.0, _fmt_num(grp["cgst"]), border=1, align="R")
                pdf.cell(16, 5.0, _fmt_num(grp["sgst"]), border=1, align="R")
            pdf.cell(28, 5.0, _fmt_num(grp["cgst"] + grp["sgst"] + grp["igst"]), border=1, align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(3)

    if _bget(bill, "notes", ""):
        pdf.set_x(12)
        pdf.set_font("Helvetica", "B", 8.5)
        pdf.set_text_color(*dark)
        pdf.cell(102, 4.5, "Notes:", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_x(12)
        pdf.set_font("Helvetica", "", 8.0)
        pdf.set_text_color(*muted)
        pdf.multi_cell(102, 4.2, _ascii_safe(bill["notes"]))

    if qr_image_path and Path(qr_image_path).is_file():
        pdf.ln(2)
        y_qr = pdf.get_y()
        pdf.set_draw_color(*border)
        pdf.rect(12, y_qr, 24, 24, style="D")
        pdf.image(str(qr_image_path), x=12.5, y=y_qr + 0.5, w=23, h=23)
        pdf.set_xy(38, y_qr + 2)
        pdf.set_text_color(*dark)
        pdf.set_font("Helvetica", "B", 8.0)
        pdf.cell(76, 4.2, "Scan to Pay via UPI", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_x(38)
        pdf.set_font("Helvetica", "", 7.5)
        pdf.set_text_color(*muted)
        qr_holder = str(_bget(bill, "qr_account_holder_snapshot", "") or _bget(bill, "qr_display_name_snapshot", "") or "")
        qr_upi = str(_bget(bill, "qr_upi_id_snapshot", "") or "")
        if qr_holder:
            pdf.cell(76, 4.0, _clip(pdf, qr_holder, 74), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.set_x(38)
        if qr_upi:
            pdf.cell(76, 4.0, _clip(pdf, f"UPI ID: {qr_upi}", 74), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_y(max(pdf.get_y(), y_qr + 25))
    y_notes_end = pdf.get_y()

    # Right column: Totals box
    pdf.set_xy(120, y_bottom)
    pdf.set_font("Helvetica", "", 8.6)
    pdf.set_text_color(*dark)

    def _tot_row(label: str, value: str, highlight: bool = False) -> None:
        pdf.set_x(120)
        if highlight:
            pdf.set_fill_color(*blue)
            pdf.set_text_color(255, 255, 255)
            pdf.set_font("Helvetica", "B", 9.2)
            pdf.cell(44, 7.0, label, border=1, fill=True)
            pdf.cell(34, 7.0, value, border=1, align="R", fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.set_text_color(*dark)
            pdf.set_font("Helvetica", "", 8.6)
        else:
            pdf.cell(44, 5.6, label, border="B")
            pdf.set_font("Helvetica", "B", 8.6)
            pdf.cell(34, 5.6, value, border="B", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.set_font("Helvetica", "", 8.6)

    if kind == "service":
        _tot_row("Parts Cost", _fmt_money(_bget(bill, "parts_cost", 0)))
        _tot_row("Service Cost", _fmt_money(_bget(bill, "service_cost", 0)))
    else:
        _tot_row("Subtotal", _fmt_money(_bget(bill, "subtotal", 0)))

    disc_mode = str(_bget(bill, "discount_mode", "amount") or "amount")
    disc_val = float(_bget(bill, "discount_value", 0) or 0)
    disc_lbl = f"Discount ({disc_val:g}%)" if disc_mode == "percent" and disc_val > 0 else "Discount"
    _tot_row(disc_lbl, _fmt_money(_bget(bill, "discount", 0)))

    if is_gst_bill:
        _tot_row("Taxable Value", _fmt_money(_bget(bill, "taxable_total", 0)))
        igst_v = float(_bget(bill, "igst_total", 0) or 0)
        cgst_v = float(_bget(bill, "cgst_total", 0) or 0)
        sgst_v = float(_bget(bill, "sgst_total", 0) or 0)
        if igst_v > 0:
            _tot_row("IGST", _fmt_money(igst_v))
        else:
            _tot_row("CGST", _fmt_money(cgst_v))
            _tot_row("UTGST" if place_of_supply in UNION_TERRITORIES_UTGST else "SGST", _fmt_money(sgst_v))
        _tot_row("Total GST", _fmt_money(_bget(bill, "tax_total", 0)))

    _tot_row("Advance", _fmt_money(_bget(bill, "advance", 0)))
    total_label = "Grand Total" if is_gst_bill else ("Estimated Total" if kind == "service" else "Total Amount")
    _tot_row(total_label, _fmt_money(_bget(bill, "total", 0)), highlight=True)
    balance_due = max(float(_bget(bill, "total", 0) or 0) - float(_bget(bill, "advance", 0) or 0), 0.0)
    _tot_row("Balance Due", _fmt_money(balance_due))
    y_totals_end = pdf.get_y()

    pdf.set_y(max(y_notes_end, y_totals_end) + 7)
    if pdf.get_y() > 272:
        pdf.add_page()
    pdf.set_draw_color(*border)
    pdf.line(12, pdf.get_y(), 198, pdf.get_y())
    pdf.ln(2.5)
    pdf.set_text_color(*muted)
    pdf.set_font("Helvetica", "", 8.2)
    pdf.cell(186, 4.5, _ascii_safe(f"Thank you for choosing {shop.get('shop_name', 'SWARNA GOWRI AUTO WORLD')}"), align="C", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "", 7.4)
    version_tag = f" | Revision #{revision_count}" if revision_count > 0 else " | Original"
    pdf.cell(186, 4.0, f"Computer-generated invoice{version_tag} | Keep this bill for your records", align="C", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.output(str(out_path))
    return out_path
