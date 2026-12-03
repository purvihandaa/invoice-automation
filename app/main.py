"""HTTP API + static UI."""
from __future__ import annotations

import asyncio
import json
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pdfplumber
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import db, pipeline, rules
from .extract import PROVIDER_NAMES, llm_model, llm_provider

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples"
STATIC = ROOT / "static"
MAX_BYTES = 15 * 1024 * 1024

app = FastAPI(title="AP Invoice Agent", version="1.0")
db.conn()


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("R%y%m%d-%H%M%S-") + uuid.uuid4().hex[:4].upper()


def start(path_src: Path, filename: str, source: str, corrected=None, original_id=None) -> str:
    rid = new_run_id()
    dst = db.UPLOADS / f"{rid}.pdf"
    shutil.copyfile(path_src, dst)
    pipeline.create_run(rid, filename, dst, source)
    threading.Thread(target=pipeline.run_pipeline, args=(rid, dst, corrected, original_id), daemon=True).start()
    return rid


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/config")
def config():
    provider = llm_provider()
    return dict(llm_enabled=provider is not None, llm_provider=PROVIDER_NAMES.get(provider),
                llm_model=llm_model(provider) if provider else None,
                price_tolerance_pct=rules.PRICE_TOLERANCE * 100,
                po_value_tolerance_pct=rules.PO_VALUE_TOLERANCE * 100, stage_delay=pipeline.STAGE_DELAY,
                buyer=db.MASTER.buyer, stages=[dict(key=k, title=t) for k, t in pipeline.STAGES])


@app.get("/api/samples")
def samples():
    return json.loads((SAMPLES / "manifest.json").read_text())


@app.get("/api/samples/{name}/file")
def sample_file(name: str):
    p = SAMPLES / Path(name).name
    if not p.exists() or p.suffix != ".pdf":
        raise HTTPException(404)
    return FileResponse(p, media_type="application/pdf")


@app.post("/api/runs/sample/{name}")
def run_sample(name: str):
    p = SAMPLES / Path(name).name
    if not p.exists() or p.suffix != ".pdf":
        raise HTTPException(404, "Unknown sample")
    return {"id": start(p, p.name, "sample")}


@app.post("/api/runs")
async def run_upload(file: UploadFile = File(...)):
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "File too large (15 MB max)")
    if not data.startswith(b"%PDF-"):
        raise HTTPException(400, "Please upload a PDF invoice")
    tmp = db.UPLOADS / f"tmp-{uuid.uuid4().hex}.pdf"
    tmp.write_bytes(data)
    try:
        rid = start(tmp, Path(file.filename or "invoice.pdf").name, "upload")
    finally:
        tmp.unlink(missing_ok=True)
    return {"id": rid}


LIST_COLS = ("id, created_at, finished_at, filename, source, status, decision, summary, queue, next_action, vendor_id, "
             "vendor_name, invoice_number, invoice_date, po_number, po_inferred, total, extraction_method, duration_ms, "
             "review_status, review_note, reviewed_at, error")


@app.get("/api/runs")
def list_runs(limit: int = 200):
    runs = db.q(f"SELECT {LIST_COLS} FROM runs ORDER BY created_at DESC LIMIT ?", (limit,))
    if runs:
        # per-stage status strip for the dashboard (one small query, no result JSON)
        marks = {}
        ids = [r["id"] for r in runs]
        rows = db.q(f"SELECT run_id, key, status FROM stages WHERE run_id IN ({','.join('?' * len(ids))}) ORDER BY run_id, seq", ids)
        for s in rows:
            marks.setdefault(s["run_id"], []).append({"key": s["key"], "status": s["status"]})
        for r in runs:
            r["stage_marks"] = marks.get(r["id"], [])
    return runs


def run_detail(rid: str):
    r = db.q("SELECT * FROM runs WHERE id=?", (rid,))
    if not r:
        raise HTTPException(404, "Run not found")
    run = r[0]
    run["result"] = json.loads(run.pop("result_json") or "null")
    stages = db.q("SELECT key, title, status, started_at, finished_at, duration_ms, summary, data_json FROM stages "
                  "WHERE run_id=? ORDER BY seq", (rid,))
    for s in stages:
        s["data"] = json.loads(s.pop("data_json") or "null")
    run["stages"] = stages
    return run


@app.get("/api/runs/{rid}")
def get_run(rid: str):
    return run_detail(rid)


@app.get("/api/runs/{rid}/file")
def run_file(rid: str):
    p = db.UPLOADS / f"{Path(rid).name}.pdf"
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type="application/pdf")


@app.get("/api/runs/{rid}/pages")
def run_pages(rid: str):
    p = db.UPLOADS / f"{Path(rid).name}.pdf"
    if not p.exists():
        raise HTTPException(404)
    try:
        with pdfplumber.open(p) as pdf:
            return {"pages": len(pdf.pages)}
    except Exception:
        return {"pages": 0}


@app.get("/api/runs/{rid}/pages/{n}.png")
def run_page_image(rid: str, n: int):
    p = db.UPLOADS / f"{Path(rid).name}.pdf"
    if not p.exists():
        raise HTTPException(404)
    cache = db.UPLOADS / f"{Path(rid).name}.p{n}.png"
    if not cache.exists():
        try:
            with pdfplumber.open(p) as pdf:
                if not 1 <= n <= min(len(pdf.pages), 20):
                    raise HTTPException(404)
                page = pdf.pages[n - 1]
                page.to_image(resolution=min(130, 1600 * 72 / max(page.width, page.height))).original.save(cache, format="PNG")
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(422, "Page could not be rendered")
    return FileResponse(cache, media_type="image/png", headers={"Cache-Control": "max-age=3600"})


@app.get("/api/runs/{rid}/stream")
async def stream(rid: str):
    run_detail(rid)  # 404 early

    async def gen():
        last = None
        for _ in range(1200):  # ~3 minutes max
            snap = run_detail(rid)
            key = json.dumps([(s["status"], s["summary"]) for s in snap["stages"]] + [snap["status"], snap["review_status"]])
            if key != last:
                last = key
                yield f"data: {json.dumps(snap, default=str)}\n\n"
            if snap["status"] in ("completed", "failed"):
                yield "event: end\ndata: {}\n\n"
                return
            await asyncio.sleep(0.15)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/runs/{rid}/retry")
def retry_run(rid: str):
    try:
        pipeline.retry(rid)
    except KeyError:
        raise HTTPException(404, "Run not found")
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return {"id": rid}


class Rerun(BaseModel):
    corrections: dict
    verified_fields: list[str] | None = None


@app.post("/api/runs/{rid}/rerun")
def rerun(rid: str, body: Rerun):
    run = run_detail(rid)
    result = run.get("result") or {}
    extraction = result.get("reviewed_extraction") or result.get("extracted")
    if run["status"] != "completed" or not extraction or "fields" not in extraction:
        raise HTTPException(409, "A completed extraction is required.")
    if not body.corrections and not body.verified_fields:
        raise HTTPException(400, "Make a correction or verify a flagged field before rerunning.")
    try:
        corrected = pipeline.correct_extraction(extraction, body.corrections, body.verified_fields)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc))
    original_id = result.get("original_run_id", rid)
    path = db.UPLOADS / f"{rid}.pdf"
    if not path.is_file():
        raise HTTPException(404, "Invoice PDF is unavailable.")
    return {"id": start(path, run["filename"], "preview", corrected, original_id)}


class Review(BaseModel):
    action: str
    note: str = ""
    po_number: str | None = None
    corrections: dict | None = None
    line_choices: dict[int, int] | None = None
    verified_fields: list[str] | None = None


@app.post("/api/runs/{rid}/review")
def review(rid: str, body: Review):
    if body.action == "approve" and len(body.note.strip()) < 3:
        raise HTTPException(400, "A short reason is required to approve a held invoice.")
    try:
        return pipeline.review(rid, body.action, body.note.strip(), body.po_number, body.corrections, body.line_choices, body.verified_fields)
    except KeyError:
        raise HTTPException(404, "Run not found")
    except ValueError as e:
        raise HTTPException(400, str(e))


def effective(r):
    if r["review_status"] == "approved":
        return "APPROVED"
    if r["review_status"] == "rejected":
        return "REJECTED"
    return r["decision"]


@app.get("/api/stats")
def stats():
    runs = db.q("SELECT decision, review_status, total, duration_ms, status, created_at FROM runs WHERE source<>'preview' AND status IN ('completed','failed')")
    done = [r for r in runs if r["status"] == "completed"]
    by = {}
    for r in done:
        by[r["decision"]] = by.get(r["decision"], 0) + 1
    auto = sum(1 for r in done if r["decision"] in ("APPROVED", "APPROVED_WITH_NOTES"))
    pending = sum(1 for r in done if r["decision"] == "ON_HOLD" and r["review_status"] == "pending")
    approved_value = sum(r["total"] or 0 for r in done if effective(r) in ("APPROVED", "APPROVED_WITH_NOTES"))
    held_value = sum(r["total"] or 0 for r in done if r["decision"] == "ON_HOLD" and r["review_status"] == "pending")
    blocked_value = sum(r["total"] or 0 for r in done if effective(r) == "REJECTED")
    durs = [r["duration_ms"] for r in done if r["duration_ms"]]
    reasons: dict[str, dict] = {}
    for row in db.q("SELECT result_json FROM runs WHERE source<>'preview' AND status='completed' AND decision IN ('ON_HOLD','REJECTED')"):
        result = json.loads(row["result_json"] or "null") or {}
        seen = set()
        for f in result.get("findings") or []:
            if f.get("status") in ("hold", "reject") and f.get("title") not in seen:
                seen.add(f.get("title"))
                entry = reasons.setdefault(f["title"], dict(title=f["title"], count=0, reject=0))
                entry["count"] += 1
                entry["reject"] += f["status"] == "reject"
    return dict(total=len(runs), completed=len(done), failed=len(runs) - len(done), by_decision=by,
                straight_through_rate=round(auto / len(done) * 100, 1) if done else None,
                pending_review=pending, approved_value=approved_value, held_value=held_value,
                blocked_value=blocked_value,
                stop_reasons=sorted(reasons.values(), key=lambda e: (-e["count"], e["title"])),
                avg_seconds=round(sum(durs) / len(durs) / 1000, 1) if durs else None)


@app.get("/api/master")
def master():
    m = db.MASTER
    pos = []
    for p in m.pos.values():
        billed = db.billed_by_line(p["po_number"])
        amt, n = db.billed_total(p["po_number"])
        lines = [dict(l, qty_billed=(billed.get(l["line_no"], {}).get("qty") or 0)) for l in m.po_lines[p["po_number"]]]
        pos.append(dict(p, vendor_name=m.vendor_by_id[p["vendor_id"]]["name"], billed=amt, invoices=n,
                        consumed_pct=round(amt / p["po_value"] * 100, 1), lines=lines))
    vendors = [dict(v, account_masked="…" + v["account_no"][-4:]) for v in m.vendors]
    for v in vendors:
        v.pop("account_no")
    history = db.q("SELECT * FROM history ORDER BY invoice_date")
    return dict(vendors=vendors, pos=sorted(pos, key=lambda p: p["po_number"]), history=history, buyer=m.buyer)


@app.post("/api/admin/reset")
def reset():
    with pipeline.RUN_LOCK:
        db.reset()
    return {"ok": True}


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
