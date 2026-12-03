"""Generate the demo master data (vendors, POs, goods receipts, invoice history)
and the sample invoice PDFs (three vendor layouts + scanned variants).

Run:  python scripts/generate_data.py
All amounts are computed here, so every invoice is arithmetically consistent
unless an error is introduced on purpose.
"""
import csv
import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageFilter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.gst import make_gstin  # noqa: E402

DATA = ROOT / "data"
SAMPLES = ROOT / "samples"
DATA.mkdir(exist_ok=True)
SAMPLES.mkdir(exist_ok=True)

BUYER = {
    "name": "Northwind Retail Pvt Ltd",
    "address": "Plot 14, Okhla Industrial Area Phase II, New Delhi 110020",
    "gstin": make_gstin("07", "AAFCN4821K"),
}

VENDORS = [
    dict(vendor_id="V001", name="Apex Office Supplies Pvt Ltd", gstin=make_gstin("07", "AAKCA7712M"),
         city="New Delhi", status="approved", bank_name="HDFC Bank", account_no="50200041374821",
         ifsc="HDFC0001234", email="accounts@apexoffice.in", category="Office furniture & supplies"),
    dict(vendor_id="V002", name="Bluestone IT Services LLP", gstin=make_gstin("29", "AAQFB3390P"),
         city="Bengaluru", status="approved", bank_name="Axis Bank", account_no="917020045563310",
         ifsc="UTIB0000432", email="billing@bluestoneit.com", category="IT consulting"),
    dict(vendor_id="V003", name="Coastal Packaging Industries", gstin=make_gstin("27", "AAHFC5521D"),
         city="Navi Mumbai", status="approved", bank_name="Kotak Mahindra Bank", account_no="3812004417",
         ifsc="KKBK0000652", email="finance@coastalpack.in", category="Packaging material"),
    dict(vendor_id="V004", name="Greenleaf Facility Services", gstin=make_gstin("07", "AAJFG2208H"),
         city="New Delhi", status="approved", bank_name="ICICI Bank", account_no="057105004417",
         ifsc="ICIC0000571", email="ar@greenleaffs.in", category="Facility management"),
    dict(vendor_id="V005", name="Kiran Electricals & Hardware", gstin=make_gstin("06", "ABMPK6630Q"),
         city="Gurugram", status="approved", bank_name="Punjab National Bank", account_no="0612002100045519",
         ifsc="PUNB0061200", email="kiranelectricals@gmail.com", category="Electricals"),
    dict(vendor_id="V006", name="Metro Logistics Co", gstin=make_gstin("09", "AAGCM1187L"),
         city="Noida", status="blocked", bank_name="State Bank of India", account_no="38455102291",
         ifsc="SBIN0011456", email="ops@metrologistics.co.in", category="Logistics"),
    dict(vendor_id="V007", name="Sunrise Stationers", gstin=make_gstin("07", "ADKPS4410C"),
         city="New Delhi", status="approved", bank_name="Bank of Baroda", account_no="29870200001187",
         ifsc="BARB0KAROLB", email="sunrisestationers@yahoo.in", category="Stationery"),
]
V = {v["vendor_id"]: v for v in VENDORS}

# po_number, vendor, date, status, description, lines: (item_code, desc, uom, qty_ordered, unit_price, qty_received)
UPLOAD_DEMO_PO = (
    "PO-4599", "V001", "2026-11-15", "open", "Demo upload - office accessories", [
        ("AOS-2100", "Aluminium Laptop Stand", "nos", 8, 1250.00, 8),
        ("AOS-2110", "USB-C Docking Station", "nos", 4, 3800.00, 4),
    ],
)

POS = [
    UPLOAD_DEMO_PO,
    ("PO-4480", "V001", "2026-08-28", "closed", "Copier paper — Q3 replenishment",
     [("AOS-1001", "A4 Copier Paper 75 GSM (box of 5 reams)", "box", 50, 1250.00, 50)]),
    ("PO-4472", "V002", "2026-08-20", "open", "ERP rollout — consulting (milestone billing)",
     [("BIS-WS1", "Solution design workshop", "lot", 1, 150000.00, 1),
      ("BIS-IMP", "Implementation consulting", "hour", 400, 2500.00, 400),
      ("BIS-UAT", "UAT support", "hour", 80, 2000.00, 80)]),
    ("PO-4498", "V005", "2026-10-06", "open", "Warehouse ventilation",
     [("KEH-610", "Exhaust Fan 12 inch Heavy Duty", "nos", 30, 1640.00, 30),
      ("KEH-501", "LED Panel Light 2x2 ft 36W", "nos", 20, 1150.00, 20)]),
    ("PO-4501", "V001", "2026-10-14", "open", "New office floor — furniture",
     [("AOS-1021", "Ergonomic Mesh Office Chair", "nos", 20, 6450.00, 20),
      ("AOS-1034", "Height Adjustable Desk 120x60", "nos", 10, 14200.00, 10),
      ("AOS-1102", "Cable Management Tray", "nos", 20, 850.00, 20)]),
    ("PO-4503", "V003", "2026-10-16", "open", "Festive season packaging stock",
     [("CPI-220", "Corrugated Shipping Box 5-ply 18x12x12", "nos", 2000, 42.00, 2000),
      ("CPI-310", "Bubble Wrap Roll 1m x 100m", "roll", 40, 1850.00, 40),
      ("CPI-415", "BOPP Packing Tape 48mm (pack of 6)", "pack", 150, 390.00, 150)]),
    ("PO-4507", "V007", "2026-10-22", "open", "Monthly stationery",
     [("SST-014", "Gel Pen Blue (box of 50)", "box", 30, 640.00, 30),
      ("SST-027", "Spiral Notebook A5 200 pages", "nos", 200, 85.00, 200),
      ("SST-033", "Stapler Heavy Duty", "nos", 25, 410.00, 25)]),
    ("PO-4509", "V004", "2026-11-01", "open", "Facility services — November",
     [("GFS-HK", "Housekeeping services - November 2026", "month", 1, 84000.00, 1),
      ("GFS-PC", "Pest control treatment - quarterly", "visit", 1, 12500.00, 1)]),
    ("PO-4512", "V005", "2026-11-03", "open", "Store electrical refit",
     [("KEH-501", "LED Panel Light 2x2 ft 36W", "nos", 80, 1150.00, 80),
      ("KEH-522", "MCB 32A Double Pole", "nos", 40, 540.00, 40),
      ("KEH-540", "FR Copper Wire 2.5 sq mm (90m coil)", "coil", 12, 2980.00, 12)]),
    ("PO-4515", "V001", "2026-11-05", "open", "Training centre furniture",
     [("AOS-1021", "Ergonomic Mesh Office Chair", "nos", 100, 6450.00, 60),
      ("AOS-1210", "Whiteboard 4x3 ft Magnetic", "nos", 15, 3200.00, 15)]),
]

# Invoices already processed and paid before this system went live.
# (vendor_id, invoice_number, invoice_date, po_number, [(line_no, qty, unit_price)], tax_mode)
HISTORY = [
    ("V001", "INV-2026-0042", "2026-09-18", "PO-4480", [(1, 50, 1250.00)], "intra"),
    ("V002", "BIS/INV/0311", "2026-09-30", "PO-4472", [(1, 1, 150000.00), (2, 200, 2500.00)], "inter"),
    ("V002", "BIS/INV/0327", "2026-10-31", "PO-4472", [(2, 150, 2500.00)], "inter"),
]


def r2(x):
    return round(x + 1e-9, 2)


def money(x):
    """Indian digit grouping: 1234567.5 -> 12,34,567.50"""
    neg = x < 0
    s = f"{abs(x):.2f}"
    whole, frac = s.split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts) + "," + tail
    return ("-" if neg else "") + whole + "." + frac


def tax_mode_for(vendor):
    return "intra" if vendor["gstin"][:2] == BUYER["gstin"][:2] else "inter"


def compute(lines, tax_mode, inclusive=False, rate=18.0):
    """lines: list of dicts with qty, rate. Returns totals dict."""
    for ln in lines:
        ln["amount"] = r2(ln["qty"] * ln["rate"])
    if inclusive:
        total = r2(sum(l["amount"] for l in lines))
        taxable = r2(total / (1 + rate / 100))
        tax = r2(total - taxable)
        return dict(subtotal=taxable, tax=tax, total=total, cgst=None, sgst=None, igst=None)
    sub = r2(sum(l["amount"] for l in lines))
    if tax_mode == "intra":
        c = r2(sub * rate / 200)
        return dict(subtotal=sub, cgst=c, sgst=c, igst=None, tax=r2(2 * c), total=r2(sub + 2 * c))
    i = r2(sub * rate / 100)
    return dict(subtotal=sub, cgst=None, sgst=None, igst=i, tax=i, total=r2(sub + i))


# ----------------------------------------------------------------- layouts

def _tax_rows(t, rate=18.0):
    rows = []
    if t["cgst"] is not None:
        rows += [(f"CGST @ {rate/2:g}%", t["cgst"]), (f"SGST @ {rate/2:g}%", t["sgst"])]
    if t["igst"] is not None:
        rows += [(f"IGST @ {rate:g}%", t["igst"])]
    return rows


def layout_classic(c, inv, vendor, t):
    """Layout A: traditional Indian tax invoice with item codes."""
    W, H = A4
    c.setFont("Helvetica-Bold", 16)
    c.drawString(40, H - 55, vendor["name"])
    c.setFont("Helvetica", 9)
    c.drawString(40, H - 70, f"{vendor['city']}, India  |  {vendor['email']}")
    c.drawString(40, H - 82, f"GSTIN: {vendor['gstin']}")
    c.setFont("Helvetica-Bold", 14)
    c.drawRightString(W - 40, H - 55, "TAX INVOICE")
    c.setFont("Helvetica", 10)
    y = H - 75
    c.drawRightString(W - 40, y, f"Invoice No: {inv['invoice_no']}")
    c.drawRightString(W - 40, y - 14, f"Invoice Date: {inv['date']}")
    if inv.get("po_ref"):
        c.drawRightString(W - 40, y - 28, f"PO No: {inv['po_ref']}")
    c.line(40, H - 110, W - 40, H - 110)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(40, H - 128, "Bill To")
    c.setFont("Helvetica", 10)
    c.drawString(40, H - 142, BUYER["name"])
    c.drawString(40, H - 155, BUYER["address"])
    c.drawString(40, H - 168, f"GSTIN: {BUYER['gstin']}")
    y = H - 200
    c.setFillColor(colors.HexColor("#1f3a5f"))
    c.rect(40, y - 4, W - 80, 18, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 9)
    c.drawString(46, y + 1, "Item Code")
    c.drawString(120, y + 1, "Description")
    c.drawRightString(370, y + 1, "Qty")
    c.drawRightString(460, y + 1, "Unit Price")
    c.drawRightString(W - 46, y + 1, "Amount")
    c.setFillColor(colors.black)
    c.setFont("Helvetica", 9)
    y -= 20
    for ln in inv["lines"]:
        c.drawString(46, y, ln["code"] or "")
        c.drawString(120, y, ln["desc"])
        c.drawRightString(370, y, f"{ln['qty']:g}")
        c.drawRightString(460, y, money(ln["rate"]))
        c.drawRightString(W - 46, y, money(ln["amount"]))
        y -= 16
    c.line(40, y + 6, W - 40, y + 6)
    y -= 10
    rows = [("Sub Total", t["subtotal"])] + _tax_rows(t) + [("Grand Total (Rs.)", t["total"])]
    for label, val in rows:
        bold = label.startswith("Grand")
        c.setFont("Helvetica-Bold" if bold else "Helvetica", 10)
        c.drawRightString(460, y, label)
        c.drawRightString(W - 46, y, money(val))
        y -= 15
    _bank_block(c, inv, vendor, 40, 150)
    if inv.get("note"):
        c.setFont("Helvetica-Oblique", 9)
        c.drawString(40, 95, inv["note"])
    c.setFont("Helvetica", 8)
    c.drawString(40, 60, "This is a computer generated invoice. Subject to New Delhi jurisdiction.")


def layout_modern(c, inv, vendor, t):
    """Layout B: modern services-style invoice, no item codes, different labels."""
    W, H = A4
    c.setFillColor(colors.HexColor("#0e7c66"))
    c.rect(0, H - 90, W, 90, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 26)
    c.drawString(40, H - 55, "INVOICE")
    c.setFont("Helvetica-Bold", 12)
    c.drawRightString(W - 40, H - 45, vendor["name"])
    c.setFont("Helvetica", 9)
    c.drawRightString(W - 40, H - 60, f"{vendor['city']} | GSTIN {vendor['gstin']}")
    c.setFillColor(colors.black)
    c.setFont("Helvetica", 10)
    y = H - 120
    c.drawString(40, y, f"Invoice # {inv['invoice_no']}")
    c.drawString(40, y - 15, f"Dated: {inv['date']}")
    if inv.get("po_ref"):
        c.drawString(40, y - 30, f"Your Order Ref: {inv['po_ref']}")
    c.drawString(320, y, "Billed to:")
    c.setFont("Helvetica-Bold", 10)
    c.drawString(320, y - 15, BUYER["name"])
    c.setFont("Helvetica", 9)
    c.drawString(320, y - 28, "Okhla Industrial Area Phase II, New Delhi")
    c.drawString(320, y - 40, f"GSTIN {BUYER['gstin']}")
    y = H - 200
    c.setFont("Helvetica-Bold", 9)
    c.drawString(40, y, "DESCRIPTION")
    c.drawRightString(360, y, "QTY / HRS")
    c.drawRightString(450, y, "RATE")
    c.drawRightString(W - 40, y, "LINE TOTAL")
    c.line(40, y - 5, W - 40, y - 5)
    c.setFont("Helvetica", 10)
    y -= 22
    for ln in inv["lines"]:
        c.drawString(40, y, ln["desc"])
        c.drawRightString(360, y, f"{ln['qty']:g}")
        c.drawRightString(450, y, money(ln["rate"]))
        c.drawRightString(W - 40, y, money(ln["amount"]))
        y -= 18
    c.line(300, y + 8, W - 40, y + 8)
    y -= 8
    rows = [("Taxable Value", t["subtotal"])] + _tax_rows(t) + [("Amount Payable (INR)", t["total"])]
    for label, val in rows:
        bold = label.startswith("Amount")
        c.setFont("Helvetica-Bold" if bold else "Helvetica", 10)
        c.drawRightString(450, y, label)
        c.drawRightString(W - 40, y, money(val))
        y -= 16
    _bank_block(c, inv, vendor, 40, 160)
    if inv.get("note"):
        c.setFont("Helvetica-Oblique", 9)
        c.drawString(40, 100, inv["note"])
    c.setFont("Helvetica", 8)
    c.drawString(40, 60, "Payment due within 30 days. Thank you for your business.")


def layout_inclusive(c, inv, vendor, t):
    """Layout C: GST-inclusive pricing, serial numbers, tax shown as 'included'."""
    W, H = A4
    c.setFont("Helvetica-Bold", 18)
    c.drawCentredString(W / 2, H - 50, vendor["name"].upper())
    c.setFont("Helvetica", 9)
    c.drawCentredString(W / 2, H - 64, f"{vendor['city']}, Maharashtra  -  GSTIN {vendor['gstin']}")
    c.setFont("Helvetica-Bold", 12)
    c.drawCentredString(W / 2, H - 88, "Tax Invoice")
    c.setFont("Helvetica", 10)
    y = H - 115
    c.drawString(40, y, f"Invoice Number : {inv['invoice_no']}")
    c.drawString(40, y - 14, f"Date : {inv['date']}")
    if inv.get("po_ref"):
        c.drawString(40, y - 28, f"Purchase Order : {inv['po_ref']}")
    c.drawString(330, y, f"Buyer : {BUYER['name']}")
    c.drawString(330, y - 14, f"Buyer GSTIN : {BUYER['gstin']}")
    c.drawString(330, y - 28, "Place of supply : Delhi (07)")
    y = H - 175
    c.setFont("Helvetica-Bold", 9)
    c.drawString(40, y, "S.No")
    c.drawString(75, y, "Item")
    c.drawRightString(360, y, "Qty")
    c.drawRightString(455, y, "Rate (incl. GST)")
    c.drawRightString(W - 40, y, "Amount")
    c.line(40, y - 5, W - 40, y - 5)
    c.setFont("Helvetica", 9)
    y -= 20
    for i, ln in enumerate(inv["lines"], 1):
        c.drawString(44, y, f"{i}.")
        c.drawString(75, y, ln["desc"])
        c.drawRightString(360, y, f"{ln['qty']:g}")
        c.drawRightString(455, y, money(ln["rate"]))
        c.drawRightString(W - 40, y, money(ln["amount"]))
        y -= 16
    c.line(40, y + 6, W - 40, y + 6)
    y -= 12
    c.setFont("Helvetica-Bold", 10)
    c.drawRightString(455, y, "Total (incl. GST)")
    c.drawRightString(W - 40, y, money(t["total"]))
    c.setFont("Helvetica", 9)
    c.drawRightString(455, y - 15, "IGST included @ 18%")
    c.drawRightString(W - 40, y - 15, money(t["tax"]))
    c.drawString(40, y - 40, "All prices are inclusive of GST.")
    _bank_block(c, inv, vendor, 40, 140)
    c.setFont("Helvetica", 8)
    c.drawString(40, 60, "E. & O.E.  Goods once sold will not be taken back.")


def _bank_block(c, inv, vendor, x, y):
    bank = inv.get("bank") or vendor
    c.setFont("Helvetica-Bold", 9)
    c.drawString(x, y, "Bank details for payment")
    c.setFont("Helvetica", 9)
    c.drawString(x, y - 13, f"Bank: {bank['bank_name']}")
    c.drawString(x, y - 26, f"A/c No: {bank['account_no']}")
    c.drawString(x, y - 39, f"IFSC: {bank['ifsc']}")


LAYOUTS = {"classic": layout_classic, "modern": layout_modern, "inclusive": layout_inclusive}


def render_pdf(path: Path, inv: dict):
    vendor = inv["vendor"]
    mode = inv.get("tax_mode") or tax_mode_for(vendor)
    t = compute(inv["lines"], mode, inclusive=inv.get("inclusive", False))
    if inv.get("override_total") is not None:
        t["total"] = inv["override_total"]
    c = canvas.Canvas(str(path), pagesize=A4)
    c.setTitle(f"Invoice {inv['invoice_no']}")
    LAYOUTS[inv["layout"]](c, inv, vendor, t)
    if inv.get("demo_upload"):
        c.setFont("Helvetica-Bold", 9)
        c.drawCentredString(A4[0] / 2, 28, "Fictional invoice for demonstration")
    c.showPage()
    c.save()
    return t


def make_scanned(src: Path, dst: Path, seed: int, angle: float):
    """Rasterise a PDF and degrade it so it looks like an office scan (image only, no text layer)."""
    rnd = random.Random(seed)
    with tempfile.TemporaryDirectory() as td:
        subprocess.run(["pdftoppm", "-r", "170", "-gray", "-png", str(src), f"{td}/p"], check=True)
        img = Image.open(next(Path(td).glob("p*.png"))).convert("L")
    img = img.rotate(angle, resample=Image.BICUBIC, expand=False, fillcolor=255)
    img = img.filter(ImageFilter.GaussianBlur(0.45))
    px = img.load()
    w, h = img.size
    for _ in range(w * h // 70):  # speckle noise
        x, y = rnd.randrange(w), rnd.randrange(h)
        px[x, y] = max(0, px[x, y] - rnd.randrange(40, 120))
    img = img.point(lambda v: int(v * 0.93 + 8))  # slightly grey paper
    img.save(dst, "PDF", resolution=170)


def L(code, desc, qty, rate):
    return dict(code=code, desc=desc, qty=qty, rate=rate)


SAMPLE_SPECS = [
    dict(file="01_apex_clean_happy_path.pdf", kind="happy", title="Clean invoice, exact PO match",
         story="Apex bills the full furniture order on PO-4501. Text PDF, explicit PO, every line matches the PO and the goods receipt.",
         expected="APPROVED",
         inv=dict(layout="classic", vendor=V["V001"], invoice_no="INV-2026-0118", date="21/11/2026", po_ref="PO-4501",
                  lines=[L("AOS-1021", "Ergonomic Mesh Office Chair", 20, 6450.00),
                         L("AOS-1034", "Height Adjustable Desk 120x60", 10, 14200.00),
                         L("AOS-1102", "Cable Management Tray", 20, 850.00)])),
    dict(file="02_coastal_gst_inclusive.pdf", kind="happy", title="Different layout, GST-inclusive prices",
         story="Coastal quotes prices inclusive of GST in its own layout. The process converts them to pre-tax values before comparing with the PO. One unit price is 1.2% above the PO, which is inside tolerance, so it is approved with a note.",
         expected="APPROVED_WITH_NOTES",
         inv=dict(layout="inclusive", vendor=V["V003"], invoice_no="CPI/1187/26-27", date="19-Nov-2026", po_ref="PO 4503",
                  inclusive=True,
                  lines=[L(None, "Corrugated Shipping Box 5-ply 18x12x12", 2000, 50.15),
                         L(None, "Bubble Wrap Roll 1m x 100m", 40, 2183.00),
                         L(None, "BOPP Packing Tape 48mm (pack of 6)", 150, 460.20)])),
    dict(file="03_sunrise_scanned_happy_path.pdf", kind="happy", title="Scanned invoice (no text layer)",
         story="Sunrise sends a scanned paper invoice. The model reads the page image, then the process validates and matches the extracted values.",
         expected="APPROVED", scanned=dict(seed=3, angle=0.5),
         inv=dict(layout="classic", vendor=V["V007"], invoice_no="SS-2611", date="24/11/2026", po_ref="PO-4507",
                  lines=[L("SST-014", "Gel Pen Blue (box of 50)", 30, 640.00),
                         L("SST-027", "Spiral Notebook A5 200 pages", 200, 85.00),
                         L("SST-033", "Stapler Heavy Duty", 25, 410.00)])),
    dict(file="04_bluestone_split_po_overbilling.pdf", kind="edge", title="Split PO — cumulative overbilling",
         story="Bluestone bills PO-4472 in milestones. This third invoice looks fine on its own, but with the two invoices already paid it takes implementation hours to 440 against 400 ordered, and the PO to 107.6% of its value.",
         expected="ON_HOLD",
         inv=dict(layout="modern", vendor=V["V002"], invoice_no="BIS/INV/0352", date="26/11/2026", po_ref="PO-4472",
                  lines=[L(None, "Implementation consulting", 90, 2500.00),
                         L(None, "UAT support", 80, 2000.00)])),
    dict(file="05_apex_duplicate_resubmission_scan.pdf", kind="edge", title="Duplicate — already-paid invoice re-sent as a scan",
         story="Apex re-sends September's invoice INV-2026-0042 (already paid) as a scan, with the number printed as INV/2026/0042. An exact-match check would miss it; the normalised number + vendor + amount check catches it.",
         expected="REJECTED", scanned=dict(seed=5, angle=-0.7),
         inv=dict(layout="classic", vendor=V["V001"], invoice_no="INV/2026/0042", date="18/09/2026", po_ref="PO-4480",
                  lines=[L("AOS-1001", "A4 Copier Paper 75 GSM (box of 5 reams)", 50, 1250.00)])),
    dict(file="06_kiran_missing_po_reference.pdf", kind="edge", title="No PO reference — PO must be inferred",
         story="Kiran's invoice has no PO number and item names differ from the PO. Kiran has two open POs that share an item. The process scores both, proposes PO-4512 with its reasoning, and holds for one-click confirmation instead of paying against an assumed PO.",
         expected="ON_HOLD",
         inv=dict(layout="modern", vendor=V["V005"], invoice_no="KEH/2026/1574", date="22/11/2026", po_ref=None,
                  lines=[L(None, "LED Panel 2x2 36W", 80, 1150.00),
                         L(None, "MCB 32A DP", 40, 540.00),
                         L(None, "FR Copper Wire 2.5sqmm 90m", 12, 2980.00)])),
    dict(file="07_greenleaf_bank_details_changed.pdf", kind="edge", title="Bank account differs from vendor master",
         story="Everything matches PO-4509 perfectly, but the remittance account on the invoice is not the one on file. That is the classic payment-fraud pattern, so it is held for verification regardless of the match.",
         expected="ON_HOLD",
         inv=dict(layout="modern", vendor=V["V004"], invoice_no="GFS-NOV-26-031", date="28/11/2026", po_ref="PO-4509",
                  bank=dict(bank_name="ICICI Bank", account_no="057105009934", ifsc="ICIC0000571"),
                  note="Please note our updated bank details for remittance with effect from this invoice.",
                  lines=[L(None, "Housekeeping services - November 2026", 1, 84000.00),
                         L(None, "Pest control treatment - quarterly", 1, 12500.00)])),
    dict(file="08_apex_billed_more_than_received.pdf", kind="edge", title="Billed quantity exceeds goods received",
         story="Apex bills all 100 chairs on PO-4515, but the warehouse has only received 60. The 3-way match (invoice vs PO vs goods receipt) holds it.",
         expected="ON_HOLD",
         inv=dict(layout="classic", vendor=V["V001"], invoice_no="INV-2026-0131", date="27/11/2026", po_ref="PO-4515",
                  lines=[L("AOS-1021", "Ergonomic Mesh Office Chair", 100, 6450.00),
                         L("AOS-1210", "Whiteboard 4x3 ft Magnetic", 15, 3200.00)])),
    dict(file="09_unknown_vendor.pdf", kind="edge", title="Vendor not in the vendor master",
         story="An invoice from a supplier that was never onboarded, quoting a PO number that does not exist. Routed to vendor onboarding, never paid automatically.",
         expected="ON_HOLD",
         inv=dict(layout="classic",
                  vendor=dict(name="Zenith Trading Corporation", gstin=make_gstin("07", "AAZCZ9081F"), city="New Delhi",
                              email="sales@zenithtrading.in", bank_name="Yes Bank", account_no="001263400009812",
                              ifsc="YESB0000012"),
                  invoice_no="ZTC/26/0907", date="25/11/2026", po_ref="PO-4520",
                  lines=[L("ZT-88", "Industrial Floor Cleaner 5L", 40, 780.00),
                         L("ZT-91", "Microfiber Mop Set", 25, 1240.00)])),
]


def render_upload_demo():
    po, vendor, _, _, _, lines = UPLOAD_DEMO_PO
    return render_pdf(SAMPLES / "Demo-Upload-Invoice.pdf", dict(
        layout="modern", vendor=V[vendor], invoice_no="AOS-DEMO-4599", date="26/11/2026",
        po_ref=po, lines=[L(code, desc, qty, rate) for code, desc, _, qty, rate, _ in lines],
        demo_upload=True,
    ))


def main():
    with open(DATA / "vendors.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(VENDORS[0].keys()))
        w.writeheader()
        w.writerows(VENDORS)

    with open(DATA / "purchase_orders.csv", "w", newline="") as f, open(DATA / "po_lines.csv", "w", newline="") as g:
        wp = csv.writer(f)
        wl = csv.writer(g)
        wp.writerow(["po_number", "vendor_id", "po_date", "status", "description", "currency", "po_value"])
        wl.writerow(["po_number", "line_no", "item_code", "description", "uom", "qty_ordered", "unit_price", "qty_received"])
        for po, vid, d, st, desc, lines in POS:
            value = r2(sum(q * p for _, _, _, q, p, _ in lines))
            wp.writerow([po, vid, d, st, desc, "INR", f"{value:.2f}"])
            for i, (code, ldesc, uom, q, p, rec) in enumerate(lines, 1):
                wl.writerow([po, i, code, ldesc, uom, q, f"{p:.2f}", rec])

    po_lines = {po: lines for po, _, _, _, _, lines in POS}
    with open(DATA / "invoice_history.csv", "w", newline="") as f, open(DATA / "invoice_history_lines.csv", "w", newline="") as g:
        wh = csv.writer(f)
        wl = csv.writer(g)
        wh.writerow(["vendor_id", "invoice_number", "invoice_date", "po_number", "subtotal", "tax", "total", "status"])
        wl.writerow(["vendor_id", "invoice_number", "po_number", "po_line_no", "qty", "amount"])
        for vid, num, d, po, lines, mode in HISTORY:
            ls = [dict(qty=q, rate=p) for _, q, p in lines]
            t = compute(ls, mode)
            wh.writerow([vid, num, d, po, f"{t['subtotal']:.2f}", f"{t['tax']:.2f}", f"{t['total']:.2f}", "paid"])
            for (ln, q, p), l in zip(lines, ls):
                assert abs(po_lines[po][ln - 1][4] - p) < 0.01
                wl.writerow([vid, num, po, ln, q, f"{l['amount']:.2f}"])

    with open(DATA / "buyer.json", "w") as f:
        json.dump(BUYER, f, indent=2)

    render_upload_demo()
    manifest = []
    for spec in SAMPLE_SPECS:
        inv = json.loads(json.dumps(spec["inv"]))  # deep copy
        out = SAMPLES / spec["file"]
        if spec.get("scanned"):
            with tempfile.TemporaryDirectory() as td:
                clean = Path(td) / "clean.pdf"
                t = render_pdf(clean, inv)
                make_scanned(clean, out, **spec["scanned"])
        else:
            t = render_pdf(out, inv)
        manifest.append(dict(file=spec["file"], kind=spec["kind"], title=spec["title"], story=spec["story"],
                             expected=spec["expected"], vendor=inv["vendor"]["name"], total=t["total"],
                             scanned=bool(spec.get("scanned"))))
        print(f"{spec['file']:<45} total {money(t['total']):>14}  expected {spec['expected']}")
    with open(SAMPLES / "manifest.json", "w") as f:
        json.dump(manifest, f, indent=2)


if __name__ == "__main__":
    main()
