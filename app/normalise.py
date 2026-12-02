"""Normalisation: dates, identifiers, vendor resolution, tax-inclusive conversion."""
from __future__ import annotations

import re
from datetime import date

from dateutil import parser as dparser
from rapidfuzz import fuzz

from .gst import state_of


def norm_invoice_number(s: str | None) -> str | None:
    """INV/2026/0042, INV-2026-42 and inv 2026 042 all normalise to INV-2026-42."""
    if not s:
        return None
    toks = re.findall(r"[A-Za-z]+|\d+", s)
    return "-".join(str(int(t)) if t.isdigit() else t.upper() for t in toks) or None


def norm_po(s: str | None) -> str | None:
    if not s:
        return None
    nums = re.findall(r"\d{3,7}", s)
    return f"PO-{nums[-1]}" if nums else None


def parse_date(s: str | None) -> date | None:
    if not s:
        return None
    try:
        return dparser.parse(s, dayfirst=not re.match(r"^\d{4}-", s.strip())).date()
    except (ValueError, OverflowError):
        return None


def _clean_name(n: str) -> str:
    n = n.lower().replace("&", " and ")
    n = re.sub(r"\b(pvt|private|ltd|limited|llp|co|company|inc)\b\.?", " ", n)
    return re.sub(r"[^a-z0-9 ]", " ", n).strip()


def resolve_vendor(name: str | None, gstins: list[dict], master, buyer_gstin: str):
    """Identify the seller. Returns (vendor_record|None, info dict).
    GSTIN is the strongest key; the name is fuzzy-matched as a second, independent signal."""
    seller_g = [g for g in gstins if g.get("role") != "buyer_gstin" and g["value"] != buyer_gstin]
    buyer_seen = [g for g in gstins if g.get("role") != "vendor_gstin" and g["value"] == buyer_gstin]
    other_buyers = [g["value"] for g in gstins if g.get("role") == "buyer_gstin" and g["value"] != buyer_gstin]
    seller_gstin = seller_g[0]["value"] if seller_g else None

    by_gstin = master.vendor_by_gstin.get(seller_gstin) if seller_gstin else None
    best, best_score = None, 0.0
    if name:
        for v in master.vendors:
            sc = fuzz.token_set_ratio(_clean_name(name), _clean_name(v["name"]))
            if sc > best_score:
                best, best_score = v, sc
    by_name = best if best_score >= 88 else None

    info = dict(seller_gstin=seller_gstin, seller_gstin_valid=seller_g[0]["valid"] if seller_g else None,
                buyer_gstin_on_invoice=buyer_seen[0]["value"] if buyer_seen else None,
                other_gstins=other_buyers + [g["value"] for g in seller_g[1:]],
                name_match=best["name"] if best else None, name_score=round(best_score, 1),
                matched_by=None, conflict=None)
    if by_gstin and by_name and by_gstin["vendor_id"] != by_name["vendor_id"]:
        info["conflict"] = f"GSTIN belongs to {by_gstin['name']} but the name looks like {by_name['name']}"
        info["matched_by"] = "gstin"
        return by_gstin, info
    if by_gstin:
        info["matched_by"] = "gstin+name" if by_name else "gstin"
        return by_gstin, info
    if by_name:
        info["matched_by"] = "name"
        return by_name, info
    return None, info


def normalise(ex: dict, master) -> dict:
    buyer_gstin = master.buyer["gstin"]
    vendor, vinfo = resolve_vendor(ex.get("vendor_name"), ex.get("gstins", []), master, buyer_gstin)
    d = parse_date(ex.get("invoice_date"))

    taxes = ex.get("taxes") or []
    rates = [t["rate"] for t in taxes if t.get("rate")]
    tax_types = sorted({t["type"] for t in taxes})
    # effective GST rate: IGST rate, or CGST+SGST
    if "IGST" in tax_types:
        rate = next((t["rate"] for t in taxes if t["type"] == "IGST" and t.get("rate")), None)
    else:
        rate = sum(t["rate"] for t in taxes if t.get("rate")) if rates else None

    tax_total = ex.get("tax_total")
    total = ex.get("total")
    subtotal = ex.get("subtotal")
    inclusive = bool(ex.get("tax_inclusive"))
    lines = []
    divisor = 1 + rate / 100 if inclusive and rate and rate > 0 else 1.0
    for ln in ex.get("lines") or []:
        lines.append(dict(ln, unit_price_ex_tax=round(ln["unit_price"] / divisor, 4),
                          amount_ex_tax=round(ln["amount"] / divisor, 2)))
    if inclusive:
        if subtotal is None and total is not None and tax_total is not None:
            subtotal = round(total - tax_total, 2)
    elif subtotal is None and lines:
        subtotal = round(sum(l["amount"] for l in lines), 2)

    vendor_state = state_of(vinfo["seller_gstin"])
    buyer_state = state_of(buyer_gstin)
    return dict(
        vendor_id=vendor["vendor_id"] if vendor else None,
        vendor_name=vendor["name"] if vendor else ex.get("vendor_name"),
        vendor_name_on_invoice=ex.get("vendor_name"),
        vendor=vinfo,
        invoice_number=ex.get("invoice_number"),
        invoice_number_norm=norm_invoice_number(ex.get("invoice_number")),
        invoice_date=d.isoformat() if d else None,
        po_reference_raw=ex.get("po_reference"),
        po_number=norm_po(ex.get("po_reference")),
        currency=ex.get("currency") or "INR",
        tax_inclusive=inclusive, gst_rate=rate, tax_types=tax_types,
        supply_type=("intra-state" if vendor_state == buyer_state else "inter-state") if vendor_state else None,
        subtotal=subtotal, tax_total=tax_total, total=total,
        lines=lines, bank=ex.get("bank") or {},
    )
