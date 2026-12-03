"""Deterministic business rules. The LLM never decides anything here: every decision is
traceable to a named rule with a message a clerk can act on."""
from __future__ import annotations

import os
import re
from datetime import date, timedelta

from rapidfuzz import fuzz

from . import db
from .extract import close

PRICE_TOLERANCE = float(os.environ.get("PRICE_TOLERANCE_PCT", "2")) / 100   # unit price over PO
PO_VALUE_TOLERANCE = float(os.environ.get("PO_VALUE_TOLERANCE_PCT", "2")) / 100
MIN_CONFIDENCE = 0.6
DUP_WINDOW_DAYS = 30
GST_SLABS = [0, 5, 12, 18, 28]

SEVERITY = {"pass": 0, "info": 1, "warn": 2, "hold": 3, "reject": 4}

# queue + next action per hold/reject category, in priority order
CATEGORIES = {
    "duplicate": ("Closed — do not pay", "Do not pay. Reply to the vendor quoting the original invoice and payment."),
    "fraud": ("AP manager — payment security",
              "Verify the bank change by calling the vendor on the phone number held in the vendor master (not the one on "
              "the invoice). Update the vendor master only after confirmation."),
    "vendor": ("Vendor onboarding", "Vendor is not onboarded or not payable. Start or complete vendor onboarding before payment."),
    "data": ("AP clerk — data check", "Open the PDF and correct or confirm the flagged fields, then re-run."),
    "po_confirm": ("AP clerk — confirm PO", "Confirm the suggested PO (one click) or pick the correct PO."),
    "po": ("Procurement — PO owner", "Ask the PO owner to amend the PO / confirm receipt, or ask the vendor for a corrected invoice."),
    "tax": ("Tax team", "Ask the vendor for a corrected tax invoice; input tax credit is at risk."),
}
CATEGORY_ORDER = list(CATEGORIES)


def F(rule, title, status, message, category=None, **detail):
    return dict(rule=rule, title=title, status=status, message=message, category=category, detail=detail or None)


def inr(x):
    if x is None:
        return "—"
    neg = x < 0
    s = f"{abs(x):,.2f}"
    whole, frac = s.split(".")
    whole = whole.replace(",", "")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        parts.insert(0, head) if head else None
        whole = ",".join(parts) + "," + tail
    return ("-" if neg else "") + "₹" + whole + "." + frac


# ---------------------------------------------------------------- validate


def validate(n: dict, ex: dict, master) -> list[dict]:
    out = []
    conf = ex.get("confidence", {})

    if ex.get("reading_issues"):
        out.append(F("READ-EVIDENCE", "Document evidence", "hold",
                     "Check unreadable or uncited fields: " + ", ".join(ex["reading_issues"]), "data"))
    if ex.get("method") == "vlm":
        if n["currency"].upper() != "INR":
            out.append(F("CURRENCY", "Invoice currency", "hold", "Only INR is supported for this PO dataset.", "data"))
        if n["tax_inclusive"] and (n["gst_rate"] is None or n["gst_rate"] < 0):
            out.append(F("TAX-BASIS", "Tax-inclusive pricing", "hold", "The GST rate is needed to compare net prices.", "tax"))
        if ex.get("balance_due") is not None and n["total"] is not None and not close(
            ex["balance_due"], n["total"], rel=0, abs_tol=1
        ):
            out.append(F("BALANCE-DUE", "Balance due", "hold", "Balance due differs from the invoice total.", "data"))
        if any(l["qty"] <= 0 or l["unit_price"] < 0 or l["amount"] < 0 for l in n["lines"]):
            out.append(F("LINE-VALUES", "Line quantities and amounts", "hold", "Check zero quantities or negative line amounts.", "data"))

    missing_hold = [f for f in ("invoice_number", "total") if n.get(f) is None]
    if not n["lines"]:
        missing_hold.append("line items")
    if not (n.get("vendor_name") or n["vendor"].get("seller_gstin")):
        missing_hold.append("vendor identity")
    if missing_hold:
        out.append(F("REQ-FIELDS", "Required fields", "hold",
                     f"Missing {', '.join(missing_hold)} — cannot be processed automatically.", "data", missing=missing_hold))
    else:
        out.append(F("REQ-FIELDS", "Required fields", "pass", "Invoice number, total, vendor and line items present."))
    if n.get("invoice_date") is None:
        out.append(F("REQ-DATE", "Invoice date", "warn", "No invoice date found; using the received date for ageing."))
    else:
        d = date.fromisoformat(n["invoice_date"])
        today = date.today()
        if d > today + timedelta(days=1):
            out.append(F("DATE-FUTURE", "Invoice date", "hold", f"Invoice is dated in the future ({d.isoformat()}).", "data"))
        elif d < today - timedelta(days=365):
            out.append(F("DATE-OLD", "Invoice date", "warn", f"Invoice is more than a year old ({d.isoformat()})."))
        else:
            out.append(F("DATE", "Invoice date", "pass", f"Dated {d.strftime('%d %b %Y')}."))

    low = [f for f in ("invoice_number", "total", "po_reference") if 0 < conf.get(f, 1) < MIN_CONFIDENCE]
    if low:
        out.append(F("CONFIDENCE", "Extraction confidence", "hold",
                     f"Low confidence on {', '.join(low)} — needs a human to confirm.", "data",
                     confidence={k: conf.get(k) for k in low}))
    elif ex.get("source") == "ocr":
        out.append(F("CONFIDENCE", "Extraction confidence", "info",
                     f"Scanned document read by OCR ({ex.get('ocr_confidence')}% mean word confidence); "
                     "all amounts re-verified by the arithmetic checks below."))

    # arithmetic
    bad_lines = [l for l in n["lines"] if not close(l["qty"] * l["unit_price"], l["amount"], rel=0.001)]
    if bad_lines:
        out.append(F("MATH-LINES", "Line arithmetic", "hold",
                     f"{len(bad_lines)} line(s) where qty × rate ≠ amount.", "data",
                     lines=[l["description"] for l in bad_lines]))
    lines_sum = round(sum(l["amount"] for l in n["lines"]), 2)
    base = n["total"] if n["tax_inclusive"] else n["subtotal"]
    base_name = "total (tax-inclusive)" if n["tax_inclusive"] else "subtotal"
    if n["lines"] and base is not None:
        if close(lines_sum, base, rel=0, abs_tol=1.0):
            out.append(F("MATH-SUBTOTAL", "Lines add up", "pass", f"Line items add up to the {base_name} ({inr(base)})."))
        else:
            out.append(F("MATH-SUBTOTAL", "Lines add up", "hold",
                         f"Line items add up to {inr(lines_sum)} but the {base_name} says {inr(base)}.", "data",
                         lines_sum=lines_sum, stated=base))
    if not n["tax_inclusive"] and None not in (n["subtotal"], n["tax_total"], n["total"]):
        calc = round(n["subtotal"] + n["tax_total"], 2)
        if close(calc, n["total"], rel=0, abs_tol=1.0):
            out.append(F("MATH-TOTAL", "Total reconciles", "pass",
                         f"Subtotal {inr(n['subtotal'])} + tax {inr(n['tax_total'])} = {inr(n['total'])}."))
        else:
            out.append(F("MATH-TOTAL", "Total reconciles", "hold",
                         f"Subtotal + tax = {inr(calc)} but the invoice total is {inr(n['total'])}.", "data"))

    # GST
    sg = n["vendor"].get("seller_gstin")
    if not sg:
        out.append(F("GSTIN", "Vendor GSTIN", "hold", "No vendor GSTIN on the invoice; input tax credit cannot be claimed.", "tax"))
    elif not n["vendor"].get("seller_gstin_valid"):
        out.append(F("GSTIN", "Vendor GSTIN", "hold", f"Vendor GSTIN {sg} fails format/checksum validation.", "tax"))
    else:
        out.append(F("GSTIN", "Vendor GSTIN", "pass", f"{sg} is valid (format + checksum)."))

    our = master.buyer["gstin"]
    if n["vendor"].get("buyer_gstin_on_invoice") == our:
        out.append(F("BUYER", "Billed to us", "pass", f"Invoice is addressed to our GSTIN {our}."))
    elif n["vendor"].get("other_gstins"):
        out.append(F("BUYER", "Billed to us", "hold",
                     f"Invoice is billed to {n['vendor']['other_gstins'][0]}, not our GSTIN {our}.", "tax"))
    else:
        out.append(F("BUYER", "Billed to us", "warn", "Our GSTIN is not printed on the invoice."))

    if n["tax_total"] and n["subtotal"]:
        eff = n["tax_total"] / n["subtotal"] * 100
        slab = min(GST_SLABS, key=lambda s: abs(s - eff))
        if abs(eff - slab) <= 0.25:
            out.append(F("GST-RATE", "GST rate", "pass", f"Effective GST {eff:.2f}% matches the {slab}% slab."))
        else:
            out.append(F("GST-RATE", "GST rate", "warn", f"Effective GST {eff:.2f}% is not a standard slab."))
    types = set(n["tax_types"])
    if n["supply_type"] and types:
        want = {"CGST", "SGST"} if n["supply_type"] == "intra-state" else {"IGST"}
        if types == want or (n["supply_type"] == "intra-state" and types == {"CGST", "UTGST"}):
            out.append(F("GST-TYPE", "GST type", "pass",
                         f"{n['supply_type'].capitalize()} supply charged {' + '.join(sorted(types))} — correct."))
        else:
            out.append(F("GST-TYPE", "GST type", "hold",
                         f"{n['supply_type'].capitalize()} supply should carry {' + '.join(sorted(want))} but the invoice "
                         f"shows {' + '.join(sorted(types))}; input tax credit would be lost.", "tax"))
    elif not types:
        out.append(F("GST-TYPE", "GST type", "warn", "No GST shown on the invoice."))
    basis = n.get("tax_basis") or ""
    if basis.startswith("corrected"):
        why = ("the invoice says prices include GST" if basis.endswith("wording")
               else "line amounts add up to the grand total" if n["tax_inclusive"]
               else "line amounts plus tax add up to the grand total")
        out.append(F("TAX-BASIS-FIX", "Tax basis", "info",
                     f"Treated as {'GST-inclusive' if n['tax_inclusive'] else 'GST on top'} because {why}. "
                     "The model's reading said otherwise."))
    if n["tax_inclusive"] and n.get("gst_rate_source") == "page text":
        out.append(F("TAX-RATE-PAGE", "GST rate", "info",
                     f"No tax row was extracted; used the {n['gst_rate']:g}% rate printed on the invoice."))
    if n["tax_inclusive"] and n["gst_rate"] is not None:
        out.append(F("TAX-INCL", "Tax-inclusive pricing", "info",
                     f"Prices include GST; converted to pre-tax values at {n['gst_rate']:g}% before comparing with the PO."))
    return out


# ---------------------------------------------------------------- vendor


def vendor_checks(n: dict, master) -> list[dict]:
    out = []
    vi = n["vendor"]
    if not n["vendor_id"]:
        out.append(F("VENDOR-KNOWN", "Vendor in master", "hold",
                     f"'{n['vendor_name_on_invoice']}' (GSTIN {vi.get('seller_gstin') or '—'}) is not in the vendor master.",
                     "vendor"))
        return out
    v = master.vendor_by_id[n["vendor_id"]]
    how = {"gstin": "GSTIN", "gstin+name": "GSTIN and name", "name": "name only"}[vi["matched_by"]]
    out.append(F("VENDOR-KNOWN", "Vendor in master", "pass", f"Identified as {v['name']} ({v['vendor_id']}) by {how}."))
    if vi.get("conflict"):
        out.append(F("VENDOR-CONFLICT", "Vendor identity", "hold", vi["conflict"] + ".", "fraud"))
    if v["status"] != "approved":
        out.append(F("VENDOR-STATUS", "Vendor status", "reject",
                     f"Vendor status is '{v['status']}' — payments are not allowed.", "vendor"))
    else:
        out.append(F("VENDOR-STATUS", "Vendor status", "pass", "Vendor is approved for payment."))
    if vi.get("seller_gstin") and vi["seller_gstin"] != v["gstin"]:
        out.append(F("VENDOR-GSTIN", "GSTIN matches master", "hold",
                     f"Invoice GSTIN {vi['seller_gstin']} differs from the master record {v['gstin']}.", "fraud"))
    bank = n.get("bank") or {}
    acct, ifsc = bank.get("account_no"), bank.get("ifsc")
    if not acct:
        out.append(F("BANK", "Bank details", "info", "No bank details on the invoice; payment goes to the account on file."))
    elif acct != v["account_no"] or (ifsc and ifsc != v["ifsc"]):
        out.append(F("BANK", "Bank details", "hold",
                     f"Remittance account on the invoice (…{acct[-4:]}, {ifsc or '—'}) does not match the vendor master "
                     f"(…{v['account_no'][-4:]}, {v['ifsc']}). Possible payment-diversion fraud.", "fraud",
                     invoice_account=acct, master_account=v["account_no"]))
    else:
        out.append(F("BANK", "Bank details", "pass", f"Bank account …{acct[-4:]} matches the vendor master."))
    return out


# ---------------------------------------------------------------- duplicates


def duplicate_check(n: dict, run_id: str, exclude_run: str | None = None) -> tuple[list[dict], dict]:
    out, hits = [], []
    num = n["invoice_number_norm"]
    vid = n["vendor_id"]
    prior = []
    if vid:
        prior += [dict(r, where="paid history", ref=r["invoice_number"])
                  for r in db.q("SELECT * FROM history WHERE vendor_id=?", (vid,))]
        prior += [dict(r, where="earlier run", ref=r["id"], status=r["decision"])
                  for r in db.q("SELECT * FROM runs WHERE vendor_id=? AND id<>? AND id<>? AND source<>'preview' AND status='completed' "
                                "AND decision<>'REJECTED' AND COALESCE(review_status,'')<>'rejected'", (vid, run_id, exclude_run or ""))]
    else:
        prior += [dict(r, where="earlier run", ref=r["id"], status=r["decision"])
                  for r in db.q("SELECT * FROM runs WHERE vendor_id IS NULL AND vendor_name=? AND id<>? AND id<>? AND source<>'preview' AND "
                                "status='completed' AND decision<>'REJECTED'", (n["vendor_name"], run_id, exclude_run or ""))]

    same_file = db.q(
        "SELECT p.id FROM runs p JOIN runs r ON p.file_sha256=r.file_sha256 "
        "WHERE r.id=? AND p.id<>r.id AND p.id<>? AND p.source<>'preview' AND p.status='completed' AND p.decision<>'REJECTED' "
        "AND COALESCE(p.review_status,'')<>'rejected' ORDER BY p.created_at LIMIT 1", (run_id, exclude_run or ""))
    if same_file:
        ref = same_file[0]["id"]
        return [F("DUP-EXACT", "Duplicate invoice file", "reject",
                  f"Identical PDF already processed in run {ref}.", "duplicate", original=ref)], dict(checked=len(prior), normalised_number=num,
                                                                 hits=[dict(ref=ref, where="identical PDF")])

    exact = [p for p in prior if num and p["invoice_number_norm"] == num]
    if exact:
        p = exact[0]
        same_amt = n["total"] is not None and close(float(p["total"] or 0), n["total"], rel=0, abs_tol=1.0)
        src = "paid before go-live" if p["where"] == "paid history" else f"run {p['ref']}, {p.get('status')}"
        label = f"{p['invoice_number']} ({src}; dated {p['invoice_date']}, {inr(p['total'])})"
        if same_amt:
            fmt = "" if p["invoice_number"] == n["invoice_number"] else \
                f" Printed as '{n['invoice_number']}' — same number in a different format."
            out.append(F("DUP-EXACT", "Duplicate invoice", "reject",
                         f"Already processed: {label}.{fmt}", "duplicate", original=p["ref"], where=p["where"]))
        else:
            out.append(F("DUP-NUMBER", "Duplicate invoice number", "hold",
                         f"Invoice number already used on {label} with a different amount — possible revised invoice.",
                         "duplicate", original=p["ref"]))
        hits.append(p)
    else:
        near = []
        d = n.get("invoice_date")
        for p in prior:
            if n["total"] is None or not close(float(p["total"] or 0), n["total"], rel=0, abs_tol=1.0):
                continue
            if d and p.get("invoice_date"):
                gap = abs((date.fromisoformat(d) - date.fromisoformat(p["invoice_date"])).days)
                if gap > DUP_WINDOW_DAYS:
                    continue
            near.append(p)
        if near:
            p = near[0]
            out.append(F("DUP-NEAR", "Possible duplicate", "hold",
                         f"Same vendor and same amount ({inr(n['total'])}) as {p['invoice_number']} within "
                         f"{DUP_WINDOW_DAYS} days, under a different invoice number.", "duplicate", original=p["ref"]))
            hits.append(p)
        else:
            out.append(F("DUP", "Duplicate check", "pass",
                         f"No match on normalised number '{num}' or on amount + date across {len(prior)} prior invoice(s) "
                         f"from this vendor."))
    return out, dict(checked=len(prior), normalised_number=num,
                     hits=[{k: h.get(k) for k in ("invoice_number", "where", "invoice_date", "total", "ref")} for h in hits])


# ---------------------------------------------------------------- PO matching

UNIT_ALIASES = dict(pc="each", pcs="each", pieces="each", piece="each", nos="each", ea="each",
                    hours="hour", hrs="hour", hr="hour", boxes="box", reams="ream", cartons="carton",
                    sets="set", lots="lot", metres="m", meter="m", meters="m", metre="m")
EACH_UNITS = {"chair", "chairs", "desk", "desks", "tray", "trays", "unit", "units"}


def norm_unit(value):
    value = value.lower().strip(" .")
    return "each" if value in EACH_UNITS else UNIT_ALIASES.get(value, value)


ABBR = {"dp": "double pole", "sp": "single pole", "sqmm": "sq mm", "pcs": "nos", "pc": "nos", "qty": "",
        "hrs": "hours", "hr": "hour"}


def norm_desc(s: str) -> str:
    s = s.lower()
    s = re.sub(r"(\d)([a-z])", r"\1 \2", s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return " ".join(ABBR.get(t, t) for t in s.split()).strip()


def line_score(inv: dict, pol: dict) -> float:
    if inv.get("item_code") and inv["item_code"].upper() == pol["item_code"].upper():
        return 1.0
    a, b = norm_desc(inv["description"]), norm_desc(pol["description"])
    s = max(fuzz.token_set_ratio(a, b), fuzz.token_sort_ratio(a, b)) / 100
    if close(inv["unit_price_ex_tax"], pol["unit_price"], rel=0.05, abs_tol=0):
        s += 0.1
    return min(s, 0.99)


def assign_lines(inv_lines, po_lines, threshold=0.6, confirmed=None):
    pairs = sorted(((line_score(il, pl), i, j) for i, il in enumerate(inv_lines) for j, pl in enumerate(po_lines)),
                   reverse=True)
    out = {}
    for i, j in (confirmed or {}).items():
        out[i] = (j, round(line_score(inv_lines[i], po_lines[j]), 3))
    used_i, used_j = set(out), {j for j, _ in out.values()}
    for s, i, j in pairs:
        if s < threshold:
            break
        if i in used_i or j in used_j:
            continue
        used_i.add(i)
        used_j.add(j)
        out[i] = (j, round(s, 3))
    return out


def score_po(n, po, master, exclude_run=None):
    pls = master.po_lines[po["po_number"]]
    billed = db.billed_by_line(po["po_number"], exclude_run)
    asg = assign_lines(n["lines"], pls)
    if not n["lines"]:
        return 0.0, asg
    coverage = len(asg) / len(n["lines"])
    avg = sum(s for _, s in asg.values()) / len(asg) if asg else 0
    fits = 0
    for i, (j, _) in asg.items():
        pl = pls[j]
        remaining = pl["qty_ordered"] - (billed.get(pl["line_no"], {}).get("qty") or 0)
        fits += n["lines"][i]["qty"] <= remaining + 1e-9
    qty_fit = fits / len(asg) if asg else 0
    return round(coverage * avg * (0.7 + 0.3 * qty_fit), 3), asg


def po_match(n: dict, master, line_choices: dict[int, int] | None = None, *,
             exclude_run: str | None = None) -> tuple[list[dict], dict]:
    out = []
    data = dict(po_number=None, inferred=False, candidates=[], lines=[], po_value=None, billed_before=None,
                billed_after=None, invoices_before=None)
    po = None
    ref = n["po_number"]
    if ref:
        po = master.pos.get(ref)
        if not po:
            out.append(F("PO-EXISTS", "PO exists", "hold", f"{ref} quoted on the invoice does not exist.", "po"))
        else:
            out.append(F("PO-EXISTS", "PO exists", "pass", f"{ref} found ({po['description']})."))
    if po is None and n["vendor_id"] and not ref:
        cands = []
        for p in master.open_pos_for(n["vendor_id"]):
            sc, _ = score_po(n, p, master, exclude_run)
            cands.append(dict(po_number=p["po_number"], score=sc, description=p["description"]))
        cands.sort(key=lambda c: -c["score"])
        data["candidates"] = cands
        if cands and cands[0]["score"] >= 0.75 and (len(cands) == 1 or cands[0]["score"] - cands[1]["score"] >= 0.2):
            po = master.pos[cands[0]["po_number"]]
            data["inferred"] = True
            others = "; ".join(f"{c['po_number']} {c['score']:.0%}" for c in cands[1:]) or "no other open POs"
            out.append(F("PO-INFER", "PO reference", "hold",
                         f"No PO number on the invoice. Best match is {po['po_number']} ({cands[0]['score']:.0%} match on "
                         f"items, prices and open quantity; {others}). Needs confirmation before payment.",
                         "po_confirm", suggested=po["po_number"]))
        else:
            out.append(F("PO-INFER", "PO reference", "hold",
                         "No PO number on the invoice and no open PO for this vendor matches confidently.", "po",
                         candidates=cands))
    elif po is None and not ref:
        out.append(F("PO-INFER", "PO reference", "hold", "No PO number on the invoice.", "po"))

    if po is None:
        return out, data

    data["po_number"] = po["po_number"]
    data["po_value"] = po["po_value"]
    if n["vendor_id"] and po["vendor_id"] != n["vendor_id"]:
        out.append(F("PO-VENDOR", "PO belongs to vendor", "hold",
                     f"{po['po_number']} was raised on {master.vendor_by_id[po['vendor_id']]['name']}, not this vendor.", "po"))
        return out, data
    if po["status"] != "open":
        out.append(F("PO-STATUS", "PO open", "hold", f"{po['po_number']} is {po['status']}.", "po"))

    pls = master.po_lines[po["po_number"]]
    billed = db.billed_by_line(po["po_number"], exclude_run)
    confirmed = {}
    for i, line_no in (line_choices or {}).items():
        if not 0 <= i < len(n["lines"]):
            raise ValueError("The selected invoice line no longer exists.")
        j = next((j for j, p in enumerate(pls) if p["line_no"] == line_no), None)
        if j is None or j in confirmed.values() or line_score(n["lines"][i], pls[j]) < 0.6:
            raise ValueError("Choose a different valid PO line for each invoice line.")
        confirmed[i] = j
    asg = assign_lines(n["lines"], pls, confirmed=confirmed)
    price_hold, price_warn, qty_issues, unmatched, unit_issues, ambiguous = [], [], [], [], [], []
    for i, il in enumerate(n["lines"]):
        row = dict(invoice_line=i, invoice_desc=il["description"], qty=il["qty"], unit_price=round(il["unit_price_ex_tax"], 2),
                   amount=il["amount_ex_tax"], match=None)
        if i not in asg:
            unmatched.append(il["description"])
            row["status"] = "hold"
            row["note"] = "Not on PO"
            data["lines"].append(row)
            continue
        j, sc = asg[i]
        pl = pls[j]
        alternatives = [
            dict(line_no=candidate["line_no"], description=candidate["description"], score=round(score, 3))
            for k, candidate in enumerate(pls)
            if k != j and k not in confirmed.values() and (score := line_score(il, candidate)) >= max(0.6, sc - 0.05)
            and (sc < 1.0 or score == 1.0)
        ]
        if alternatives:
            row["candidates"] = [dict(line_no=pl["line_no"], description=pl["description"], score=sc), *alternatives]
            if i not in confirmed:
                ambiguous.append(f"{il['description']} (PO lines " +
                                 ", ".join(str(c["line_no"]) for c in row["candidates"]) + ")")
        prior_qty = billed.get(pl["line_no"], {}).get("qty") or 0
        cum = prior_qty + il["qty"]
        var = (il["unit_price_ex_tax"] - pl["unit_price"]) / pl["unit_price"]
        row.update(match=dict(line_no=pl["line_no"], item_code=pl["item_code"], description=pl["description"],
                              score=sc, po_unit_price=pl["unit_price"], qty_ordered=pl["qty_ordered"],
                              qty_received=pl["qty_received"], qty_billed_before=prior_qty),
                   price_variance_pct=round(var * 100, 2), status="pass", note="")
        notes = []
        if row.get("candidates") and i not in confirmed:
            notes.append("PO line needs confirmation")
        if i in confirmed:
            notes.append("PO line confirmed by reviewer")
        if il.get("unit") and norm_unit(il["unit"]) != norm_unit(pl["uom"]):
            unit_issues.append(f"{pl['description']}: invoice {il['unit']}, PO {pl['uom']}")
        if var > PRICE_TOLERANCE + 1e-9:
            price_hold.append(f"{pl['description']}: {inr(il['unit_price_ex_tax'])} vs PO {inr(pl['unit_price'])} (+{var:.1%})")
            row["status"] = "hold"
            notes.append(f"price +{var:.1%}")
        elif var > 0.0005:
            price_warn.append(f"{pl['description']} +{var:.2%}")
            row["status"] = "warn"
            notes.append(f"price +{var:.2%}")
        elif var < -0.0005:
            notes.append(f"price {var:.2%} (below PO)")
        if cum > pl["qty_ordered"] + 1e-9:
            qty_issues.append(f"{pl['description']}: billed {cum:g} in total ({prior_qty:g} before + {il['qty']:g} now) "
                              f"against {pl['qty_ordered']:g} ordered")
            row["status"] = "hold"
            notes.append("over ordered qty")
        elif cum > pl["qty_received"] + 1e-9:
            qty_issues.append(f"{pl['description']}: billed {cum:g} but only {pl['qty_received']:g} received (GRN)")
            row["status"] = "hold"
            notes.append("over received qty")
        if row.get("candidates") and i not in confirmed:
            row["status"] = "hold"
        row["note"] = ", ".join(notes)
        data["lines"].append(row)

    matched_n = len(n["lines"]) - len(unmatched)
    if unmatched:
        out.append(F("PO-LINES", "Lines on PO", "hold", f"{len(unmatched)} invoice line(s) not on {po['po_number']}: "
                     + "; ".join(unmatched) + ".", "po"))
    else:
        out.append(F("PO-LINES", "Lines on PO", "pass", f"All {matched_n} invoice line(s) matched to PO lines."))
    if ambiguous:
        out.append(F("PO-LINE-AMBIGUOUS", "Ambiguous PO lines", "hold",
                     "Confirm the PO line for " + "; ".join(ambiguous), "po"))
    if unit_issues:
        out.append(F("PO-UOM", "Units of measure", "hold", "Confirm units before comparing quantities: "
                     + ", ".join(unit_issues), "po"))
    if price_hold:
        out.append(F("PO-PRICE", "Unit prices", "hold",
                     f"Price above PO beyond the {PRICE_TOLERANCE:.0%} tolerance — " + "; ".join(price_hold) + ".", "po"))
    elif price_warn:
        out.append(F("PO-PRICE", "Unit prices", "warn",
                     f"Price slightly above PO but within the {PRICE_TOLERANCE:.0%} tolerance — " + "; ".join(price_warn) + "."))
    elif matched_n:
        out.append(F("PO-PRICE", "Unit prices", "pass", "Unit prices match the PO."))
    if qty_issues:
        out.append(F("PO-QTY", "Quantities (3-way match)", "hold", "; ".join(qty_issues) + ".", "po"))
    elif matched_n:
        out.append(F("PO-QTY", "Quantities (3-way match)", "pass",
                     "Billed quantities are within ordered and received (goods receipt) quantities."))

    before, n_before = db.billed_total(po["po_number"], exclude_run)
    after = round(before + (n["subtotal"] or 0), 2)
    pct = after / po["po_value"] if po["po_value"] else 0
    data.update(billed_before=before, billed_after=after, invoices_before=n_before, consumed_pct=round(pct * 100, 1))
    ctx = f"{n_before} earlier invoice(s) {inr(before)} + this {inr(n['subtotal'])} = {inr(after)} of {inr(po['po_value'])}"
    if pct > 1 + PO_VALUE_TOLERANCE + 1e-9:
        out.append(F("PO-VALUE", "PO value (cumulative)", "hold",
                     f"Would take {po['po_number']} to {pct:.1%} of its value: {ctx}.", "po"))
    elif pct > 1 + 1e-9:
        out.append(F("PO-VALUE", "PO value (cumulative)", "warn",
                     f"{po['po_number']} reaches {pct:.1%} of its value (within {PO_VALUE_TOLERANCE:.0%} tolerance): {ctx}."))
    else:
        out.append(F("PO-VALUE", "PO value (cumulative)", "pass", f"{pct:.1%} of PO consumed: {ctx}."))
    return out, data


# ---------------------------------------------------------------- decision


def decide(findings: list[dict], n: dict, match: dict) -> dict:
    worst = max((SEVERITY[f["status"]] for f in findings), default=0)
    decision = {4: "REJECTED", 3: "ON_HOLD", 2: "APPROVED_WITH_NOTES"}.get(worst, "APPROVED")
    blocking = [f for f in findings if SEVERITY[f["status"]] == worst and worst >= 3]
    blocking.sort(key=lambda f: CATEGORY_ORDER.index(f["category"]) if f["category"] in CATEGORY_ORDER else 99)
    notes = [f for f in findings if f["status"] == "warn"]
    amount = inr(n.get("total"))
    if decision in ("APPROVED", "APPROVED_WITH_NOTES"):
        po = match.get("po_number")
        summary = (f"Approved for payment: {amount} to {n['vendor_name']}, matched to {po} "
                   f"({len(match.get('lines', []))} line(s)) with goods received and totals reconciled.")
        if notes:
            summary += " Notes: " + " ".join(f["message"] for f in notes)
        queue, action = "Payment run", "Schedule in the next payment run per vendor terms."
    else:
        primary = blocking[0]
        queue, action = CATEGORIES.get(primary["category"], ("AP clerk", "Review the flagged items."))
        summary = primary["message"]
        if len(blocking) > 1:
            summary += f" (+{len(blocking) - 1} more issue{'s' if len(blocking) > 2 else ''})"
    return dict(decision=decision, summary=summary, queue=queue, next_action=action,
                reasons=[f["rule"] for f in blocking], notes=[f["rule"] for f in notes])
