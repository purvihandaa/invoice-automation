"""End-to-end scenario tests: every sample through the real pipeline, decisions and reasons asserted.
Run:  python -m pytest -q tests   (or: python tests/test_scenarios.py)
"""
import json
import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp()
os.environ["DB_PATH"] = f"{_tmp}/test.db"
os.environ["UPLOAD_DIR"] = f"{_tmp}/uploads"
os.environ["STAGE_DELAY_SECONDS"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app import extract, pipeline  # noqa: E402
from scripts.generate_data import SAMPLE_SPECS  # noqa: E402
from model_fixtures import model_response, invoice_response  # noqa: E402

client = TestClient(app)


def run(name):
    spec = next(s for s in SAMPLE_SPECS if s["file"] == name)
    with model_response(spec["inv"], scanned=spec.get("scanned", False)):
        return run_sample(name)


def run_sample(name):
    rid = client.post(f"/api/runs/sample/{name}").json()["id"]
    return wait(rid)


def wait(rid):
    # wait for the worker thread to finish
    with pipeline.RUN_LOCK:
        pass
    for _ in range(200):
        r = client.get(f"/api/runs/{rid}").json()
        if r["status"] in ("completed", "failed"):
            return r
        import time
        time.sleep(0.05)
    raise TimeoutError(name)


def rules_fired(r, status=("hold", "reject")):
    return {f["rule"] for f in r["result"]["findings"] if f["status"] in status}


def test_all():
    client.post("/api/admin/reset")
    manifest = client.get("/api/samples").json()
    results = {}
    for s in manifest:
        r = run(s["file"])
        results[s["file"]] = r
        assert r["status"] == "completed", (s["file"], r.get("error"))
        assert r["decision"] == s["expected"], (s["file"], r["decision"], r["summary"])
        assert all(st["status"] != "error" for st in r["stages"]), s["file"]

    r = results["01_apex_clean_happy_path.pdf"]
    assert rules_fired(r, ("hold", "reject", "warn")) == set()
    assert r["po_number"] == "PO-4501"

    r = results["02_coastal_gst_inclusive.pdf"]
    assert rules_fired(r, ("warn",)) == {"PO-PRICE", "PO-VALUE"}, rules_fired(r, ("warn",))
    assert abs(r["subtotal"] - 217500) < 0.01

    r = results["03_sunrise_scanned_happy_path.pdf"]
    assert r["result"]["extracted"]["source"] == "pages"
    assert r["vendor_id"] == "V007"

    r = results["04_bluestone_split_po_overbilling.pdf"]
    assert {"PO-QTY", "PO-VALUE"} <= rules_fired(r)
    assert r["result"]["match"]["invoices_before"] == 2

    r = results["05_apex_duplicate_resubmission_scan.pdf"]
    assert "DUP-EXACT" in rules_fired(r)
    assert r["stages"][6]["status"] == "skipped"

    r = results["06_kiran_missing_po_reference.pdf"]
    assert rules_fired(r) == {"PO-INFER"}, rules_fired(r)
    assert r["po_number"] == "PO-4512" and r["po_inferred"] == 1

    r = results["07_greenleaf_bank_details_changed.pdf"]
    assert rules_fired(r) == {"BANK"}, rules_fired(r)

    r = results["08_apex_billed_more_than_received.pdf"]
    assert rules_fired(r) == {"PO-QTY"}, rules_fired(r)

    r = results["09_unknown_vendor.pdf"]
    assert {"VENDOR-KNOWN", "PO-EXISTS"} <= rules_fired(r)

    # Re-submitting the happy-path invoice must now be caught as an exact duplicate
    again = run("01_apex_clean_happy_path.pdf")
    assert again["decision"] == "REJECTED" and "DUP-EXACT" in rules_fired(again)

    # Human-in-the-loop: confirm the inferred PO for Kiran -> PO consumption updates
    rid = results["06_kiran_missing_po_reference.pdf"]["id"]
    assert client.post(f"/api/runs/{rid}/review", json={"action": "approve", "note": ""}).status_code == 400
    ok = client.post(f"/api/runs/{rid}/review", json={"action": "approve", "note": "PO-4512 confirmed with buyer"})
    assert ok.status_code == 200 and ok.json()["review_status"] == "approved"
    po = next(p for p in client.get("/api/master").json()["pos"] if p["po_number"] == "PO-4512")
    assert po["consumed_pct"] == 100.0
    # cannot review twice
    assert client.post(f"/api/runs/{rid}/review", json={"action": "reject", "note": "x"}).status_code == 400

    # Non-PDF input is refused
    assert client.post("/api/runs", files={"file": ("x.pdf", b"hello", "application/pdf")}).status_code == 400

    stats = client.get("/api/stats").json()
    assert stats["completed"] == 10
    print(json.dumps(stats, indent=2))
    for name, r in results.items():
        print(f"{name:<45} {r['decision']:<20} {r['summary'][:110]}")


def test_retry_and_correct():
    client.post("/api/admin/reset")
    spec = SAMPLE_SPECS[0]
    with patch.object(extract, "llm_provider", return_value=None):
        failed = run_sample(spec["file"])
    assert failed["decision"] == "RETRY"
    rid = failed["id"]
    data = invoice_response(spec["inv"])
    response = dict(data, invoice_number=None, unreadable=["invoice_number"],
                    evidence=[row for row in data["evidence"] if row["field"] != "total"])
    real_render = extract.render_pages
    image_only = lambda path: [(img, "", "image only") for img, _, _ in real_render(path)]  # noqa: E731
    # Image-only page: nothing in a text layer can back the uncited total, so the reviewer must confirm it.
    with patch.object(extract, "llm_provider", return_value="openai"), patch.object(
        extract, "openai_invoice", return_value=response
    ), patch.object(extract, "render_pages", image_only):
        assert client.post(f"/api/runs/{rid}/retry").status_code == 200
        held = wait(rid)
    assert held["decision"] == "ON_HOLD" and "READ-EVIDENCE" in rules_fired(held)
    assert client.post(f"/api/runs/{rid}/retry").status_code == 409

    invalid = client.post(f"/api/runs/{rid}/review", json=dict(
        action="approve", note="Reviewing page 1", verified_fields=["invoice_number"]))
    assert invalid.status_code == 400
    body = dict(action="approve", note="Verified invoice number and total on page 1",
                corrections=dict(invoice_number=data["invoice_number"]), verified_fields=["total"])
    reviewed = client.post(f"/api/runs/{rid}/review", json=body)
    assert reviewed.json()["review_status"] == "approved", reviewed.json()
    assert client.get(f"/api/runs/{rid}").json()["result"]["extracted"]["invoice_number"] is None

    bank_case = run(SAMPLE_SPECS[6]["file"])
    review = client.post(f"/api/runs/{bank_case['id']}/review",
                         json=dict(action="approve", note="Checked documents"))
    assert review.json()["review_status"] == "pending"
    assert "does not match" in review.json()["summary"]
    assert not pipeline.db.q("SELECT * FROM billed_lines WHERE ref=?", (bank_case["id"],))


def test_simultaneous_duplicate():
    client.post("/api/admin/reset")
    spec = SAMPLE_SPECS[0]
    with model_response(spec["inv"]), ThreadPoolExecutor(max_workers=2) as pool:
        runs = list(pool.map(run_sample, [spec["file"]] * 2))
    assert {r["decision"] for r in runs} == {"APPROVED", "REJECTED"}
    entries = pipeline.db.q("SELECT DISTINCT ref FROM billed_lines WHERE source='run'")
    assert entries == [{"ref": next(r["id"] for r in runs if r["decision"] == "APPROVED")}]


def test_choose_ambiguous_line():
    client.post("/api/admin/reset")
    spec = SAMPLE_SPECS[0]
    payload = invoice_response(spec["inv"])
    payload["lines"][0]["item_code"] = None
    lines = pipeline.db.MASTER.po_lines
    po = "PO-4501"
    extra = dict(lines[po][0], line_no=99, item_code="ALTERNATE", qty_received=1)
    with patch.dict(lines, {po: lines[po] + [extra]}):
        with patch.object(extract, "llm_provider", return_value="openai"), patch.object(
            extract, "openai_invoice", return_value=payload
        ):
            outcome = run_sample(spec["file"])
        assert "PO-LINE-AMBIGUOUS" in rules_fired(outcome)
        rid = outcome["id"]
        url = f"/api/runs/{rid}/review"
        body = dict(action="approve", note="Confirmed line from the purchase order")
        invalid = client.post(url, json=dict(body, line_choices={"0": 777}))
        assert invalid.status_code == 400
        short = client.post(url, json=dict(body, line_choices={"0": 99}))
        assert short.json()["review_status"] == "pending"
        assert "only 1 received" in short.json()["summary"]
        assert not pipeline.db.q("SELECT * FROM billed_lines WHERE ref=?", (rid,))
        resolved = client.post(url, json=dict(body, line_choices={"0": lines[po][0]["line_no"]}))
        assert resolved.json()["review_status"] == "approved", resolved.json()
        result = client.get(f"/api/runs/{rid}").json()["result"]
        assert [event["confirmed_lines"]["0"] for event in result["reviews"]] == [99, lines[po][0]["line_no"]]


def test_corrected_rerun():
    client.post("/api/admin/reset")
    original = run(SAMPLE_SPECS[0]["file"])
    assert original["decision"] == "APPROVED"
    rid = original["id"]
    before = pipeline.db.q("SELECT * FROM billed_lines")
    with patch.object(pipeline, "extract", side_effect=AssertionError("Reuse the corrected extraction")):
        response = client.post(f"/api/runs/{rid}/rerun", json={"corrections": {"invoice_number": "PREVIEW-123"}})
        assert response.status_code == 200, response.text
        preview = wait(response.json()["id"])
        assert preview["decision"] == "APPROVED", preview["summary"]
        assert preview["invoice_number"] == "PREVIEW-123"
        assert preview["result"]["original_run_id"] == rid
        response = client.post(f"/api/runs/{preview['id']}/rerun", json={"corrections": {"total": 100}})
        assert response.status_code == 200, response.text
        held = wait(response.json()["id"])
        assert held["decision"] == "ON_HOLD"
        assert held["review_status"] is None
        assert held["result"]["original_run_id"] == rid
    assert pipeline.db.q("SELECT * FROM billed_lines") == before
    assert client.get(f"/api/runs/{rid}").json()["invoice_number"] == original["invoice_number"]
    assert run(SAMPLE_SPECS[0]["file"])["decision"] == "REJECTED"


if __name__ == "__main__":
    test_all()
    test_retry_and_correct()
    test_simultaneous_duplicate()
    test_choose_ambiguous_line()
    test_corrected_rerun()
    print("ALL SCENARIOS PASS")
