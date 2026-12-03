"""Run all 9 sample invoices through the REAL vision model and compare with the expected decisions.

Uses a throwaway database, so your demo data is untouched. Needs the provider key in the environment.

  PowerShell:
    $env:OPENAI_API_KEY = "sk-..."
    python scripts/check_live.py                      # default model (OPENAI_MODEL or gpt-5.4-mini)
    python scripts/check_live.py gpt-4.1-mini gpt-5.4-mini   # compare models side by side
"""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp()
os.environ["DB_PATH"] = f"{_tmp}/live.db"
os.environ["UPLOAD_DIR"] = f"{_tmp}/uploads"
os.environ["STAGE_DELAY_SECONDS"] = "0"
os.environ.setdefault("LLM_PROVIDER", "openai")

from fastapi.testclient import TestClient  # noqa: E402

from app import pipeline  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)


def wait(rid, timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = client.get(f"/api/runs/{rid}").json()
        if r["status"] in ("completed", "failed"):
            return r
        time.sleep(0.25)
    raise TimeoutError(rid)


def run_model(model):
    if model:
        os.environ["OPENAI_MODEL"] = model
    cfg = client.get("/api/config").json()
    if not cfg["llm_enabled"]:
        sys.exit("No provider key found. Set OPENAI_API_KEY (or another provider's key) first.")
    print(f"\n=== {cfg['llm_provider']} · {cfg['llm_model']} ===")
    client.post("/api/admin/reset")
    ok = 0
    rows = []
    for s in client.get("/api/samples").json():
        t0 = time.time()
        rid = client.post(f"/api/runs/sample/{s['file']}").json()["id"]
        r = wait(rid)
        secs = time.time() - t0
        got = r["decision"]
        ext = next((st for st in r["stages"] if st["key"] == "extract"), {})
        issues = (ext.get("data") or {}).get("reading_issues") or []
        good = got == s["expected"]
        ok += good
        rows.append((secs, issues))
        print(f"{'PASS' if good else 'FAIL'}  {s['file']:<44} expected {s['expected']:<20} got {got:<20} "
              f"{secs:5.1f}s  {('uncited: ' + ', '.join(issues)) if issues else ''}")
        if not good:
            print(f"      {r.get('summary') or r.get('error')}")
            res = r.get("result") or {}
            f = (res.get("extracted") or {}).get("fields") or {}
            n = res.get("normalised") or {}
            if f:
                print(f"      model read: tax_inclusive={f.get('tax_inclusive')} subtotal={f.get('subtotal')} "
                      f"total={f.get('total')} taxes={[(t.get('type'), t.get('rate'), t.get('amount')) for t in f.get('taxes') or []]} "
                      f"lines_sum={round(sum((l.get('amount') or 0) for l in f.get('lines') or []), 2)}")
            if n:
                print(f"      used: tax_inclusive={n.get('tax_inclusive')} ({n.get('tax_basis')}) rate={n.get('gst_rate')} "
                      f"({n.get('gst_rate_source')}) subtotal={n.get('subtotal')}")
    avg = sum(x[0] for x in rows) / len(rows)
    print(f"--> {ok}/{len(rows)} match, avg {avg:.1f}s per invoice")
    return ok == len(rows)


if __name__ == "__main__":
    models = sys.argv[1:] or [None]
    results = [run_model(m) for m in models]
    sys.exit(0 if all(results) else 1)
