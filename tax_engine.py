"""Decimal-safe GST, CGST/SGST/IGST, and flexible discount calculation engine."""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any

TWO_PLACES = Decimal("0.01")

INDIAN_STATES_AND_UTS = (
    "Andhra Pradesh",
    "Arunachal Pradesh",
    "Assam",
    "Bihar",
    "Chhattisgarh",
    "Goa",
    "Gujarat",
    "Haryana",
    "Himachal Pradesh",
    "Jharkhand",
    "Karnataka",
    "Kerala",
    "Madhya Pradesh",
    "Maharashtra",
    "Manipur",
    "Meghalaya",
    "Mizoram",
    "Nagaland",
    "Odisha",
    "Punjab",
    "Rajasthan",
    "Sikkim",
    "Tamil Nadu",
    "Telangana",
    "Tripura",
    "Uttar Pradesh",
    "Uttarakhand",
    "West Bengal",
    "Andaman and Nicobar Islands",
    "Chandigarh",
    "Dadra and Nagar Haveli and Daman and Diu",
    "Delhi",
    "Jammu and Kashmir",
    "Ladakh",
    "Lakshadweep",
    "Puducherry",
)

UNION_TERRITORIES_UTGST = {
    "Andaman and Nicobar Islands",
    "Chandigarh",
    "Dadra and Nagar Haveli and Daman and Diu",
    "Ladakh",
    "Lakshadweep",
}

INDIAN_STATE_CODES = {
    "Jammu and Kashmir": "01", "Himachal Pradesh": "02", "Punjab": "03", "Chandigarh": "04",
    "Uttarakhand": "05", "Haryana": "06", "Delhi": "07", "Rajasthan": "08",
    "Uttar Pradesh": "09", "Bihar": "10", "Sikkim": "11", "Arunachal Pradesh": "12",
    "Nagaland": "13", "Manipur": "14", "Mizoram": "15", "Tripura": "16",
    "Meghalaya": "17", "Assam": "18", "West Bengal": "19", "Jharkhand": "20",
    "Odisha": "21", "Chhattisgarh": "22", "Madhya Pradesh": "23", "Gujarat": "24",
    "Dadra and Nagar Haveli and Daman and Diu": "26", "Maharashtra": "27", "Karnataka": "29",
    "Goa": "30", "Lakshadweep": "31", "Kerala": "32", "Tamil Nadu": "33",
    "Puducherry": "34", "Andaman and Nicobar Islands": "35", "Telangana": "36",
    "Andhra Pradesh": "37", "Ladakh": "38",
}


def q2(value: Decimal | float | int | str) -> Decimal:
    return Decimal(str(value)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def compute_discount_amount(
    subtotal: float | Decimal,
    discount_mode: str,
    discount_value: float | Decimal,
) -> tuple[str, float, float]:
    """Validate and compute (discount_mode, discount_value, discount_amount)."""
    mode = str(discount_mode or "amount").strip().lower()
    if mode not in ("amount", "percent"):
        raise ValueError("Select a valid discount mode (Fixed Amount or Percentage).")
    sub_d = q2(subtotal)
    val_d = q2(discount_value or 0)
    if val_d < Decimal("0.00"):
        raise ValueError("Discount cannot be negative.")
    if mode == "percent":
        if val_d > Decimal("100.00"):
            raise ValueError("Discount percentage cannot exceed 100%.")
        disc_amt = q2(sub_d * val_d / Decimal("100"))
    else:
        disc_amt = val_d
    if disc_amt > sub_d:
        raise ValueError("Discount cannot be greater than the bill subtotal.")
    return mode, float(val_d), float(disc_amt)


def calculate_invoice_taxes(
    lines: list[dict[str, Any]],
    *,
    is_gst_bill: bool,
    price_basis: str = "exclusive",
    shop_state: str = "",
    place_of_supply: str = "",
    discount_mode: str = "amount",
    discount_value: float = 0.0,
    advance: float = 0.0,
) -> dict[str, Any]:
    """
    Calculate line-level and invoice-level GST, CGST/SGST/IGST, and discount totals.

    Each input line dict should have:
      - qty: float
      - rate: float
      - gst_rate: float (0..100)
      - tax_classification: str ('Taxable', 'Exempt', 'Non-Taxable')
    """
    basis = str(price_basis or "exclusive").strip().lower()
    if basis not in ("exclusive", "inclusive"):
        basis = "exclusive"

    shop_st = str(shop_state or "").strip()
    pos_st = str(place_of_supply or "").strip() or shop_st
    if is_gst_bill:
        if not shop_st:
            raise ValueError("Shop state is required in Shop & Backup Settings before issuing a GST invoice.")
        if not pos_st:
            raise ValueError("Place of supply state is required before issuing a GST invoice.")

    intra_state = bool(shop_st and pos_st and shop_st.lower() == pos_st.lower())
    is_utgst = intra_state and (pos_st in UNION_TERRITORIES_UTGST)

    gross_lines: list[Decimal] = []
    for ln in lines:
        qty_d = Decimal(str(ln.get("qty") or 0))
        rate_d = Decimal(str(ln.get("rate") or 0))
        gross_lines.append(q2(qty_d * rate_d))

    subtotal_d = q2(sum(gross_lines, Decimal("0.00")))
    disc_mode, disc_val, disc_amt = compute_discount_amount(subtotal_d, discount_mode, discount_value)
    disc_amt_d = q2(disc_amt)

    # Distribute bill-level discount proportionally across lines with positive gross amount
    allocs: list[Decimal] = [Decimal("0.00")] * len(lines)
    if disc_amt_d > Decimal("0.00") and subtotal_d > Decimal("0.00"):
        remaining = disc_amt_d
        positive_indices = [i for i, g in enumerate(gross_lines) if g > Decimal("0.00")]
        for idx_pos, i in enumerate(positive_indices):
            if idx_pos == len(positive_indices) - 1:
                alloc = remaining
            else:
                alloc = q2(disc_amt_d * gross_lines[i] / subtotal_d)
                if alloc > remaining:
                    alloc = remaining
                remaining -= alloc
            allocs[i] = alloc

    computed_lines: list[dict[str, Any]] = []
    taxable_total_d = Decimal("0.00")
    cgst_total_d = Decimal("0.00")
    sgst_total_d = Decimal("0.00")
    igst_total_d = Decimal("0.00")

    for i, ln in enumerate(lines):
        gross_d = gross_lines[i]
        alloc_d = allocs[i]
        net_d = max(Decimal("0.00"), gross_d - alloc_d)
        tax_class = str(ln.get("tax_classification") or "Taxable").strip()
        raw_gst = Decimal(str(ln.get("gst_rate") or 0))
        eff_gst = raw_gst if (is_gst_bill and tax_class == "Taxable" and raw_gst > Decimal("0")) else Decimal("0.00")
        line_basis = str(ln.get("price_basis") or "").strip().lower()
        if line_basis not in ("exclusive", "inclusive"):
            line_basis = basis

        if not is_gst_bill or eff_gst == Decimal("0.00"):
            taxable_d = net_d
            gst_d = Decimal("0.00")
        elif line_basis == "inclusive":
            divisor = Decimal("1") + (eff_gst / Decimal("100"))
            taxable_d = (net_d / divisor).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
            gst_d = net_d - taxable_d
        else:
            taxable_d = net_d
            gst_d = q2(taxable_d * eff_gst / Decimal("100"))

        if gst_d > Decimal("0.00"):
            if intra_state:
                cgst_d = q2(gst_d / Decimal("2"))
                sgst_d = gst_d - cgst_d
                igst_d = Decimal("0.00")
            else:
                cgst_d = Decimal("0.00")
                sgst_d = Decimal("0.00")
                igst_d = gst_d
        else:
            cgst_d = sgst_d = igst_d = Decimal("0.00")

        line_total_d = taxable_d + cgst_d + sgst_d + igst_d
        taxable_total_d += taxable_d
        cgst_total_d += cgst_d
        sgst_total_d += sgst_d
        igst_total_d += igst_d

        computed_lines.append({
            **ln,
            "price_basis": line_basis,
            "gross_amount": float(gross_d),
            "discount_alloc": float(alloc_d),
            "taxable_value": float(taxable_d),
            "gst_rate": float(eff_gst if is_gst_bill else Decimal(str(ln.get("gst_rate") or 0))),
            "effective_gst_rate": float(eff_gst),
            "cgst_amount": float(cgst_d),
            "sgst_amount": float(sgst_d),
            "igst_amount": float(igst_d),
            "line_total": float(line_total_d),
        })

    tax_total_d = cgst_total_d + sgst_total_d + igst_total_d
    grand_total_d = taxable_total_d + tax_total_d
    advance_d = q2(advance or 0)
    if advance_d < Decimal("0.00"):
        raise ValueError("Advance received cannot be negative.")
    if advance_d > grand_total_d:
        raise ValueError("Advance received cannot be greater than the final bill total.")
    balance_due_d = grand_total_d - advance_d

    return {
        "is_gst_bill": 1 if is_gst_bill else 0,
        "gst_price_basis": basis,
        "shop_state": shop_st,
        "place_of_supply": pos_st,
        "intra_state": intra_state,
        "is_utgst": is_utgst,
        "discount_mode": disc_mode,
        "discount_value": disc_val,
        "discount_amount": float(disc_amt_d),
        "subtotal": float(subtotal_d),
        "taxable_total": float(taxable_total_d),
        "cgst_total": float(cgst_total_d),
        "sgst_total": float(sgst_total_d),
        "igst_total": float(igst_total_d),
        "tax_total": float(tax_total_d),
        "total": float(grand_total_d),
        "advance": float(advance_d),
        "balance_due": float(balance_due_d),
        "lines": computed_lines,
    }
