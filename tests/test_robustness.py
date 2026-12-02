"""Unseen invoice variants (layouts swapped across vendors, deliberate errors) to check the
extractor and rules are not tuned to the nine demo samples."""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp()
os.environ["DB_PATH"] = f"{_tmp}/rob.db"
os.environ["UPLOAD_DIR"] = f"{_tmp}/uploads"
os.environ["STAGE_DELAY_SECONDS"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from scripts.generate_data import L, V, render_pdf
from model_fixtures import model_response
import pdfplumber  # noqa: E402

client = TestClient(app)

CASES = [
    # name, invoice spec, expected decision, rules that must fire (hold/reject)
    ("apex_in_modern_layout", dict(layout="modern", vendor=V["V001"], invoice_no="AOS/7781", date="2026-11-20", po_ref="PO-4501",
        lines=[L(None, "Ergonomic Mesh Office Chair", 20, 6450.0), L(None, "Height Adjustable Desk 120x60", 10, 14200.0),
               L(None, "Cable Management Tray", 20, 850.0)]), "APPROVED", set()),
    ("kiran_classic_scanned", dict(layout="classic", vendor=V["V005"], invoice_no="KEH-1601", date="23 Nov 2026", po_ref="PO-4498",
        lines=[L("KEH-610", "Exhaust Fan 12 inch Heavy Duty", 30, 1640.0)]), "APPROVED", set()),
    ("total_mismatch", dict(layout="classic", vendor=V["V007"], invoice_no="SS-2620", date="25/11/2026", po_ref="PO-4507",
        override_total=55811.00, lines=[L("SST-014", "Gel Pen Blue (box of 50)", 30, 640.0), L("SST-027", "Spiral Notebook A5 200 pages", 200, 85.0),
               L("SST-033", "Stapler Heavy Duty", 25, 410.0)]), "ON_HOLD", {"MATH-TOTAL"}),
    ("wrong_gst_type", dict(layout="modern", vendor=V["V004"], invoice_no="GFS-NOV-26-040", date="28/11/2026", po_ref="PO-4509",
        tax_mode="inter", lines=[L(None, "Housekeeping services - November 2026", 1, 84000.0),
                                 L(None, "Pest control treatment - quarterly", 1, 12500.0)]), "ON_HOLD", {"GST-TYPE"}),
    ("price_over_tolerance", dict(layout="classic", vendor=V["V001"], invoice_no="INV-2026-0140", date="28/11/2026", po_ref="PO-4515",
        lines=[L("AOS-1210", "Whiteboard 4x3 ft Magnetic", 15, 3330.0)]), "ON_HOLD", {"PO-PRICE"}),
    ("blocked_vendor", dict(layout="modern", vendor=V["V006"], invoice_no="MLC/552", date="26/11/2026", po_ref=None,
        lines=[L(None, "Line haul Delhi - Jaipur", 4, 18500.0)]), "REJECTED", {"VENDOR-STATUS"}),
]


def wait(rid):
    for _ in range(400):
        r = client.get(f"/api/runs/{rid}").json()
        if r["status"] in ("completed", "failed"):
            return r
        time.sleep(0.05)
    raise TimeoutError(rid)


def test_variants():
    client.post("/api/admin/reset")
    out = Path(_tmp) / "variants"
    out.mkdir(exist_ok=True)
    for name, inv, expected, must in CASES:
        path = out / f"{name}.pdf"
        if name.endswith("scanned"):
            clean = out / f"{name}_clean.pdf"
            render_pdf(clean, inv)
            with pdfplumber.open(clean) as invoice:
                invoice.pages[0].to_image(resolution=150).original.save(path, "PDF")
        else:
            render_pdf(path, inv)
        with model_response(inv, scanned=name.endswith("scanned")), open(path, "rb") as f:
            rid = client.post("/api/runs", files={"file": (path.name, f, "application/pdf")}).json()["id"]
            r = wait(rid)
        fired = {f["rule"] for f in r["result"]["findings"] if f["status"] in ("hold", "reject")}
        print(f"{name:<24} {r['decision']:<20} fired={sorted(fired)}")
        assert r["decision"] == expected, (name, r["decision"], r["summary"])
        assert must <= fired, (name, fired)
        if expected == "APPROVED":
            assert not fired


if __name__ == "__main__":
    test_variants()
    print("ALL VARIANTS PASS")
