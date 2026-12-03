"""Real-model slips seen in live runs, replayed with fixtures.

1. gpt-4.1-mini skipped per-row citations (lines.N / taxes.N), which held every clean invoice.
   Rows whose numbers appear in the page's own text must count as backed.
2. gpt-5.4-mini missed "prices inclusive of GST" on invoice 02, so the inclusive total was compared with the
   pre-tax PO value. The invoice's arithmetic must decide the tax basis.
3. Guard: on an image-only page with no OCR text, an uncited row must still be held.
"""
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
_tmp = tempfile.mkdtemp()
os.environ["DB_PATH"] = f"{_tmp}/test.db"
os.environ["UPLOAD_DIR"] = f"{_tmp}/uploads"
os.environ["STAGE_DELAY_SECONDS"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import extract  # noqa: E402
from app.main import app  # noqa: E402
from model_fixtures import invoice_response  # noqa: E402
from scripts.generate_data import SAMPLE_SPECS  # noqa: E402

client = TestClient(app)
SPEC = {s["file"]: s for s in SAMPLE_SPECS}


def no_row_citations(resp):
    resp["evidence"] = [e for e in resp["evidence"] if not e["field"].startswith(("lines.", "taxes."))]
    return resp


def run(name, mutate, *, image_only=False):
    def read(pages, model):
        return mutate(invoice_response(SPEC[name]["inv"]))

    patches = dict(llm_provider=lambda: "openai", openai_invoice=read)
    if image_only:
        real = extract.render_pages
        patches["render_pages"] = lambda path: [(img, "", "image only") for img, _, _ in real(path)]
    with patch.multiple(extract, **patches):
        rid = client.post(f"/api/runs/sample/{name}").json()["id"]
        import time
        for _ in range(400):
            r = client.get(f"/api/runs/{rid}").json()
            if r["status"] in ("completed", "failed"):
                return r
            time.sleep(0.05)
    raise TimeoutError(name)


def main():
    client.post("/api/admin/reset")
    # 1. no row citations on text PDFs -> rows grounded in the text layer
    for name in ("01_apex_clean_happy_path.pdf", "02_coastal_gst_inclusive.pdf"):
        r = run(name, no_row_citations)
        assert r["decision"] == SPEC[name]["expected"], (name, r["decision"], r["summary"])
        client.post("/api/admin/reset")
    print("PASS uncited rows backed by page text")

    # 2. wrong tax_inclusive flag on 02 (and no citations at the same time)
    def wrong_flag(resp):
        resp = no_row_citations(resp)
        resp["tax_inclusive"] = False
        return resp
    r = run("02_coastal_gst_inclusive.pdf", wrong_flag)
    assert r["decision"] == "APPROVED_WITH_NOTES", (r["decision"], r["summary"])
    rules = {f["rule"] for f in r["result"]["findings"]}
    assert "TAX-BASIS-FIX" in rules and "TAX-INCL" in rules, rules
    client.post("/api/admin/reset")
    # The live gpt-5.4-mini miss on invoice 02 could come from any of these readings; each must still work.
    def no_tax_rows(resp):
        resp = wrong_flag(resp)
        resp["taxes"] = []
        resp["evidence"] = [e for e in resp["evidence"] if not e["field"].startswith("taxes")]
        return resp

    def total_as_subtotal(resp):
        resp = no_row_citations(resp)
        return dict(resp, tax_inclusive=True, subtotal=resp["total"])

    def flag_null(resp):
        return dict(no_row_citations(resp), tax_inclusive=None)

    for label, slip in (("no tax rows", no_tax_rows), ("total filed as subtotal", total_as_subtotal),
                        ("flag null", flag_null)):
        r = run("02_coastal_gst_inclusive.pdf", slip)
        assert r["decision"] == "APPROVED_WITH_NOTES", (label, r["decision"], r["summary"])
        po = r["result"]["match"]
        assert po["consumed_pct"] < 101, (label, po["consumed_pct"])
        client.post("/api/admin/reset")

    # An invented total (tax added on top of an inclusive total) is not on the page: never approve silently.
    def invented_total(resp):
        resp = wrong_flag(resp)
        return dict(resp, total=round(resp["total"] + sum(t["amount"] for t in resp["taxes"]), 2))
    r = run("02_coastal_gst_inclusive.pdf", invented_total)
    assert r["decision"] == "ON_HOLD", (r["decision"], r["summary"])
    client.post("/api/admin/reset")

    # ...and the opposite slip on an exclusive invoice
    r = run("01_apex_clean_happy_path.pdf", lambda resp: dict(resp, tax_inclusive=True))
    assert r["decision"] == "APPROVED", (r["decision"], r["summary"])
    client.post("/api/admin/reset")
    print("PASS tax basis decided by the invoice's arithmetic")

    # Reviewer approval re-runs every check: rows backed by page text must stay backed on the recheck.
    r = run("06_kiran_missing_po_reference.pdf", no_row_citations)
    assert r["decision"] == "ON_HOLD" and not any(f["rule"] == "READ-EVIDENCE" for f in r["result"]["findings"])
    assert r["result"]["extracted"].get("raw_text"), "page text must be kept for rechecks"
    # A correction makes the recheck re-read every field against the stored page text.
    reviewed = client.post(f"/api/runs/{r['id']}/review", json=dict(
        action="approve", note="PO-4512 confirmed by the buyer", corrections=dict(po_reference="PO-4512"))).json()
    assert reviewed.get("review_status") == "approved", reviewed
    client.post("/api/admin/reset")
    print("PASS page-text checks survive the reviewer recheck")

    # 3. image-only page, no OCR text, no row citations -> must still hold
    r = run("01_apex_clean_happy_path.pdf", no_row_citations, image_only=True)
    assert r["decision"] == "ON_HOLD", (r["decision"], r["summary"])
    assert any(f["rule"] == "READ-EVIDENCE" for f in r["result"]["findings"])
    print("PASS uncited rows on image-only pages still held")
    client.post("/api/admin/reset")

    scanned = "03_sunrise_scanned_happy_path.pdf"
    ocr_text = "SST-033 _ Stapler Heavy Duty 25 410.00 10,250.00\nIFSC: BARBOKAROLB"

    def scanned_slips(resp):
        return dict(resp, bank_ifsc="BARBOKAROLB",
                    unreadable=["lines.2.description partial trailing text after item name"])

    with patch.object(extract, "scan_hint", return_value=ocr_text):
        r = run(scanned, scanned_slips)
        assert r["decision"] == "APPROVED", r["summary"]
        extracted = r["result"]["extracted"]
        assert extracted["fields"]["bank_ifsc"] == "BARBOKAROLB"
        assert extracted["bank"]["ifsc"] == "BARB0KAROLB"
        client.post("/api/admin/reset")
        r = run(scanned, lambda resp: dict(scanned_slips(resp), bank_ifsc="BARBOKAROLC"))
        assert r["decision"] == "ON_HOLD"
        assert any(f["rule"] == "BANK" and f["status"] == "hold" for f in r["result"]["findings"])
        client.post("/api/admin/reset")

    with patch.object(extract, "scan_hint", return_value=ocr_text.replace("Duty 25", "Duty Large 25")):
        r = run(scanned, scanned_slips)
        assert r["decision"] == "ON_HOLD"
        assert any(f["rule"] == "READ-EVIDENCE" for f in r["result"]["findings"])
    print("PASS scanned IFSC typo and description uncertainty, with real mismatches still held")
    print("MODEL-SLIP TESTS PASS")


if __name__ == "__main__":
    main()
