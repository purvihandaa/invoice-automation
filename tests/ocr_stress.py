"""OCR stress test: scan every sample invoice at several noise seeds / skew angles and measure
field-level extraction accuracy. Informational (not a pass/fail gate)."""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.extract import extract_rules  # noqa: E402
from app.normalise import norm_invoice_number, norm_po  # noqa: E402
from scripts.generate_data import SAMPLE_SPECS, compute, make_scanned, render_pdf, tax_mode_for  # noqa: E402

fields = {"invoice_number": 0, "total": 0, "po": 0, "gstin": 0, "lines": 0}
n = 0
fails = []
with tempfile.TemporaryDirectory() as td:
    for spec in SAMPLE_SPECS:
        inv = json.loads(json.dumps(spec["inv"]))
        clean = Path(td) / "c.pdf"
        t = render_pdf(clean, inv)
        for seed, angle in [(1, -1.0), (2, 0.4), (3, 1.2)]:
            out = Path(td) / "s.pdf"
            make_scanned(clean, out, seed=seed, angle=angle)
            r = extract_rules(out)
            n += 1
            ok = {
                "invoice_number": norm_invoice_number(r["invoice_number"]) == norm_invoice_number(inv["invoice_no"]),
                "total": r["total"] is not None and abs(r["total"] - t["total"]) < 0.01,
                "po": norm_po(r["po_reference"]) == norm_po(inv.get("po_ref")),
                "gstin": inv["vendor"]["gstin"] in [g["value"] for g in r["gstins"]],
                "lines": len(r["lines"]) == len(inv["lines"]),
            }
            for k, v in ok.items():
                fields[k] += v
                if not v:
                    fails.append((spec["file"], seed, k))
print(f"{n} scanned invoices")
for k, v in fields.items():
    print(f"  {k:<15} {v}/{n}  ({v / n:.0%})")
for f in fails:
    print("  miss:", f)
