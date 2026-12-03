"""Runs one invoice through the stages, recording every stage so the UI can show it live."""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

from . import db, rules
from .extract import ExtractionUnavailable, extract, invoice_fields
from .normalise import normalise

STAGE_DELAY = float(os.environ.get("STAGE_DELAY_SECONDS", "0.5"))  # pacing so a human can follow the live view
RUN_LOCK = threading.Lock()  # one invoice at a time: cumulative PO billing must be consistent

STAGES = [
    ("ingest", "Receive document"),
    ("extract", "Read & extract fields"),
    ("normalise", "Normalise & identify vendor"),
    ("validate", "Validate invoice"),
    ("vendor", "Vendor & payment checks"),
    ("duplicate", "Duplicate check"),
    ("match", "Match to PO & goods receipt"),
    ("decide", "Decide"),
    ("record", "Explain & record"),
]


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def worst(findings):
    if not findings:
        return "pass"
    return max((f["status"] for f in findings), key=lambda s: rules.SEVERITY[s])


class Stage:
    def __init__(self, run_id, seq, key, title):
        self.run_id, self.seq, self.key, self.title = run_id, seq, key, title

    def __enter__(self):
        self.t0 = time.perf_counter()
        db.x("UPDATE stages SET status='running', started_at=? WHERE run_id=? AND seq=?", (now(), self.run_id, self.seq))
        return self

    def done(self, status, summary, data=None, *, pace=True):
        if pace and STAGE_DELAY:
            time.sleep(STAGE_DELAY)
        ms = int((time.perf_counter() - self.t0) * 1000)
        db.x("UPDATE stages SET status=?, finished_at=?, duration_ms=?, summary=?, data_json=? WHERE run_id=? AND seq=?",
             (status, now(), ms, summary, json.dumps(data, default=str), self.run_id, self.seq))

    def __exit__(self, et, ev, tb):
        if et is not None:
            ms = int((time.perf_counter() - self.t0) * 1000)
            db.x("UPDATE stages SET status='error', finished_at=?, duration_ms=?, summary=? WHERE run_id=? AND seq=?",
                 (now(), ms, f"{et.__name__}: {ev}", self.run_id, self.seq))
        return False


def create_run(run_id: str, filename: str, path: Path, source: str):
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    db.x("INSERT INTO runs (id, created_at, filename, source, file_sha256, status) VALUES (?,?,?,?,?, 'queued')",
         (run_id, now(), filename, source, sha))
    for i, (key, title) in enumerate(STAGES):
        db.x("INSERT INTO stages (run_id, seq, key, title, status) VALUES (?,?,?,?, 'pending')", (run_id, i, key, title))


def skip(run_id, seq, reason):
    db.x("UPDATE stages SET status='skipped', summary=?, finished_at=? WHERE run_id=? AND seq=?", (reason, now(), run_id, seq))


def run_pipeline(run_id: str, path: Path, corrected=None, original_id=None):
    with RUN_LOCK:
        _run(run_id, path, corrected, original_id)


def _run(run_id: str, path: Path, corrected, original_id):
    master = db.MASTER
    t_start = time.perf_counter()
    db.x("UPDATE runs SET status='running' WHERE id=?", (run_id,))
    findings: list[dict] = []
    try:
        # 1 ingest
        with Stage(run_id, 0, *STAGES[0]) as s:
            size = path.stat().st_size
            head = path.read_bytes()[:5]
            if head != b"%PDF-":
                s.done("reject", "Not a PDF file.", dict(bytes=size))
                raise ValueError("Input is not a PDF")
            s.done("pass", f"PDF received ({size / 1024:.0f} KB).", dict(bytes=size, filename=path.name))

        # 2 extract
        with Stage(run_id, 1, *STAGES[1]) as s:
            ex = corrected if corrected is not None else extract(path)
            summary = (f"{ex['provider']} ({ex['model']}) read {ex['pages']} page(s). "
                       f"Found {len(ex['lines'])} line item(s), total {rules.inr(ex['total'])}.")
            if original_id:
                summary = f"Used saved extraction from {original_id} with reviewer corrections."
            data = dict(ex, raw_text=ex["raw_text"][:6000])
            s.done("hold" if ex["reading_issues"] else "pass", summary, data)
        db.x("UPDATE runs SET extraction_method=? WHERE id=?", (f"pages | {ex['provider']} ({ex['model']})", run_id))

        # 3 normalise
        with Stage(run_id, 2, *STAGES[2]) as s:
            n = normalise(ex, master)
            vi = n["vendor"]
            if n["vendor_id"]:
                vtxt = f"Vendor resolved to {n['vendor_name']} ({n['vendor_id']}) by {vi['matched_by']}."
            else:
                vtxt = f"Vendor '{n['vendor_name_on_invoice']}' not found in the master."
            extra = []
            if n["po_number"]:
                extra.append(f"PO ref '{n['po_reference_raw']}' → {n['po_number']}")
            if n["tax_inclusive"] and n["gst_rate"] is not None:
                extra.append(f"tax-inclusive prices converted at {n['gst_rate']:g}%")
            extra.append(f"invoice no. normalised to {n['invoice_number_norm']}")
            s.done("pass" if n["vendor_id"] else "hold", vtxt + " " + "; ".join(extra) + ".", n)
        db.x("UPDATE runs SET vendor_id=?, vendor_name=?, invoice_number=?, invoice_number_norm=?, invoice_date=?, "
             "subtotal=?, tax=?, total=? WHERE id=?",
             (n["vendor_id"], n["vendor_name"], n["invoice_number"], n["invoice_number_norm"], n["invoice_date"],
              n["subtotal"], n["tax_total"], n["total"], run_id))

        # 4 validate
        with Stage(run_id, 3, *STAGES[3]) as s:
            f = rules.validate(n, ex, master)
            findings += f
            s.done(worst(f), _stage_summary(f), dict(findings=f))

        # 5 vendor
        with Stage(run_id, 4, *STAGES[4]) as s:
            f = rules.vendor_checks(n, master)
            findings += f
            s.done(worst(f), _stage_summary(f), dict(findings=f))

        preliminary = list(findings)

        # 6 duplicates
        with Stage(run_id, 5, *STAGES[5]) as s:
            f, dup = rules.duplicate_check(n, run_id, original_id)
            findings += f
            s.done(worst(f), _stage_summary(f), dict(findings=f, **dup))
        is_duplicate = any(x["rule"] == "DUP-EXACT" for x in f)

        # 7 PO match (skipped for confirmed duplicates: matching would double-count against the PO)
        match = dict(po_number=None, inferred=False, lines=[])
        if is_duplicate:
            skip(run_id, 6, "Skipped — confirmed duplicate. Matching it to the PO would double-count billed quantities.")
        else:
            with Stage(run_id, 6, *STAGES[6]) as s:
                f, match = rules.po_match(n, master, exclude_run=original_id)
                findings += f
                s.done(worst(f), _stage_summary(f), dict(findings=f, **match))

        # 8 decide
        with Stage(run_id, 7, *STAGES[7]) as s:
            dec = rules.decide(findings, n, match)
            status = {"APPROVED": "pass", "APPROVED_WITH_NOTES": "warn", "ON_HOLD": "hold", "REJECTED": "reject"}[dec["decision"]]
            s.done(status, dec["summary"], dec)

        # Recheck the ledger under a SQLite write lock before recording a decision.
        with Stage(run_id, 8, *STAGES[8]) as stage:
            with db.write_transaction():
                current, final_match, final_dec, duplicate, matching = decide_again(run_id, n, preliminary, exclude_run=original_id)
                if (findings, match, dec) != (current, final_match, final_dec):
                    refresh_decision_stages(run_id, duplicate, matching, final_match, final_dec)
                if original_id:
                    rec = "Preview complete. The outcome is available on this run."
                elif final_dec["decision"] in ("APPROVED", "APPROVED_WITH_NOTES") and final_match["po_number"]:
                    record_billing(run_id, final_match)
                    rec = f"Posted to the AP ledger against {final_match['po_number']}; PO consumption updated."
                else:
                    rec = f"Routed to {final_dec['queue']}. Next action: {final_dec['next_action']}"
                result = dict(extracted={**ex, "raw_text": ex.get("raw_text", "")[:60000]}, normalised=n,
                              findings=current, match=final_match, decision=final_dec, llm_enabled=True)
                if original_id:
                    result["original_run_id"] = original_id
                db.x("UPDATE runs SET status='completed', finished_at=?, decision=?, summary=?, next_action=?, queue=?, "
                     "po_number=?, po_inferred=?, duration_ms=?, result_json=?, review_status=? WHERE id=?",
                     (now(), final_dec["decision"], final_dec["summary"], final_dec["next_action"], final_dec["queue"],
                      final_match["po_number"], int(bool(final_match["inferred"])),
                      int((time.perf_counter() - t_start) * 1000), json.dumps(result),
                      "pending" if final_dec["decision"] == "ON_HOLD" and not original_id else None, run_id))
                stage.done("pass", rec, dict(queue=final_dec["queue"], next_action=final_dec["next_action"]), pace=False)
    except ExtractionUnavailable as exc:
        db.x("UPDATE stages SET status='skipped', summary='Waiting for extraction retry' "
             "WHERE run_id=? AND status='pending'", (run_id,))
        db.x("UPDATE runs SET status='failed', finished_at=?, decision='RETRY', error=?, summary=?, duration_ms=? WHERE id=?",
             (now(), str(exc), str(exc), int((time.perf_counter() - t_start) * 1000), run_id))
    except Exception as e:  # a run never dies silently: it fails visibly with the error recorded
        traceback.print_exc()
        db.x("UPDATE stages SET status='skipped', summary='Not run' WHERE run_id=? AND status='pending'", (run_id,))
        db.x("UPDATE runs SET status='failed', finished_at=?, decision='ERROR', error=?, summary=?, duration_ms=? WHERE id=?",
             (now(), f"{type(e).__name__}: {e}", f"Processing failed: {e}", int((time.perf_counter() - t_start) * 1000),
              run_id))


def _stage_summary(findings):
    issues = [f for f in findings if f["status"] in ("warn", "hold", "reject")]
    passed = sum(1 for f in findings if f["status"] in ("pass", "info"))
    if not issues:
        return f"All {passed} check(s) passed."
    return f"{len(issues)} issue(s), {passed} passed: " + " ".join(f["message"] for f in issues[:2])


def record_billing(run_id: str, match: dict):
    """Approved invoices consume PO quantity/value so later invoices are checked cumulatively."""
    db.x("DELETE FROM billed_lines WHERE source='run' AND ref=?", (run_id,))
    for ln in match.get("lines", []):
        if ln.get("match"):
            db.x("INSERT INTO billed_lines VALUES ('run',?,?,?,?,?)",
                 (run_id, match["po_number"], ln["match"]["line_no"], ln["qty"], ln["amount"]))


def decide_again(run_id, n, preliminary, line_choices=None, exclude_run=None):
    duplicate, details = rules.duplicate_check(n, run_id, exclude_run)
    matching = []
    match = dict(po_number=None, inferred=False, lines=[])
    if not any(f["rule"] == "DUP-EXACT" for f in duplicate):
        matching, match = rules.po_match(n, db.MASTER, line_choices, exclude_run=exclude_run)
    findings = preliminary + duplicate + matching
    return findings, match, rules.decide(findings, n, match), dict(findings=duplicate, **details), matching


def refresh_decision_stages(run_id, duplicate, matching, match, dec):
    status = {"APPROVED": "pass", "APPROVED_WITH_NOTES": "warn", "ON_HOLD": "hold", "REJECTED": "reject"}
    rows = [(5, worst(duplicate["findings"]), _stage_summary(duplicate["findings"]), duplicate),
            (7, status[dec["decision"]], dec["summary"], dec)]
    if any(f["rule"] == "DUP-EXACT" for f in duplicate["findings"]):
        rows.append((6, "skipped", "Skipped after confirming a duplicate.", None))
    else:
        rows.append((6, worst(matching), _stage_summary(matching), dict(findings=matching, **match)))
    for seq, state, summary, data in rows:
        db.x("UPDATE stages SET status=?, summary=?, data_json=? WHERE run_id=? AND seq=?",
             (state, summary, json.dumps(data), run_id, seq))


def retry(run_id):
    path = db.UPLOADS / f"{run_id}.pdf"
    with db.write_transaction():
        rows = db.q("SELECT status, decision FROM runs WHERE id=?", (run_id,))
        if not rows or not path.is_file():
            raise KeyError(run_id)
        if rows[0] != {"status": "failed", "decision": "RETRY"}:
            raise ValueError("This invoice is not waiting for an extraction retry.")
        db.x("UPDATE runs SET status='queued', decision=NULL, error=NULL, summary=NULL, finished_at=NULL "
             "WHERE id=?", (run_id,))
        db.x("UPDATE stages SET status='pending', started_at=NULL, finished_at=NULL, duration_ms=NULL, "
             "summary=NULL, data_json=NULL WHERE run_id=?", (run_id,))
    threading.Thread(target=run_pipeline, args=(run_id, path), daemon=True).start()


def has_extracted_value(fields, path):
    value = fields
    for part in path.split("."):
        if isinstance(value, dict):
            value = value.get(part)
        elif isinstance(value, list) and part.isdecimal() and int(part) < len(value):
            value = value[int(part)]
        else:
            return False
    return value is not None and value != "" and value != []


def correct_extraction(ex, corrections, verified_fields=None):
    if "fields" not in ex:
        raise ValueError("Rerun this older invoice to correct its extraction.")
    fields = dict(ex["fields"])
    changes = corrections or {}
    if changes.keys() - (fields.keys() - {"evidence"}):
        raise ValueError("Unknown correction field.")
    fields.update(changes)
    confirmed_fields = set(verified_fields or [])
    unresolved = ex.get("reading_issues", [])
    if confirmed_fields - set(unresolved) or any(
        not has_extracted_value(fields, key) for key in confirmed_fields
    ):
        raise ValueError("Confirm only flagged fields with a readable value, or enter a correction.")
    verified = sorted(set(ex.get("reviewed_fields", [])) | confirmed_fields | (changes.keys() - {"unreadable"}))
    read = invoice_fields(fields, ex["pages"], verified, page_text=ex.get("raw_text", ""))
    ex = {**ex, **read, "reviewed_fields": verified}
    return ex


def review(run_id: str, action: str, note: str, po_number=None, corrections=None, line_choices=None, verified_fields=None) -> dict:
    """Evaluate the held invoice again against the latest ledger and record the review."""
    with db.write_transaction():
        run = db.q("SELECT * FROM runs WHERE id=?", (run_id,))
        if not run:
            raise KeyError(run_id)
        run = run[0]
        if run["source"] == "preview" or run["decision"] != "ON_HOLD" or run["review_status"] not in ("pending", None):
            raise ValueError("Only pending held invoices can be reviewed.")
        result = json.loads(run["result_json"])
        audit = result.setdefault("reviews", [])
        entry = dict(action=action, note=note, at=now())
        audit.append(entry)
        if action == "approve":
            original = result["extracted"]
            ex = result.get("reviewed_extraction", original)
            if corrections or verified_fields:
                ex = correct_extraction(ex, corrections, verified_fields)
                confirmed_fields = set(verified_fields or [])
                result["reviewed_extraction"] = ex
                if corrections:
                    entry["corrections"] = corrections
                if confirmed_fields:
                    entry["verified_fields"] = sorted(confirmed_fields)
            n = normalise(ex, db.MASTER)
            prior_review = result.get("review_result", {})
            last_match = prior_review.get("match", result["match"])
            if po_number is None and not n["po_number"] and last_match.get("inferred"):
                po_number = last_match["po_number"]
            last_confirmed = prior_review.get("confirmed_po")
            if po_number is None and not n["po_number"] and last_confirmed:
                po_number = last_confirmed
            if po_number:
                candidates = {c["po_number"] for c in last_match.get("candidates", [])}
                if last_confirmed:
                    candidates.add(last_confirmed)
                po = db.MASTER.pos.get(po_number)
                if n["po_number"] or po_number not in candidates or not po or po["vendor_id"] != n["vendor_id"]:
                    raise ValueError("Select a candidate PO for this vendor, or correct the printed PO reference.")
                n["po_number"] = po_number
                entry["confirmed_po"] = po_number
            preliminary = rules.validate(n, ex, db.MASTER) + rules.vendor_checks(n, db.MASTER)
            choices = {}
            if n["po_number"] and n["po_number"] == last_match.get("po_number") and not (
                corrections and ("lines" in corrections or "po_reference" in corrections)
            ):
                choices.update({int(i): line for i, line in prior_review.get("confirmed_lines", {}).items()})
                for index, line_no in (line_choices or {}).items():
                    allowed = next((row["candidates"] for row in last_match["lines"]
                                    if row.get("invoice_line") == index and row.get("candidates")), ())
                    if line_no not in {row["line_no"] for row in allowed}:
                        raise ValueError("Select one of the displayed candidates for that invoice line.")
                    choices[index] = line_no
            elif line_choices:
                raise ValueError("Recheck changes to the PO or invoice lines before confirming a line match.")
            if line_choices:
                entry["confirmed_lines"] = line_choices
            findings, match, dec, _, _ = decide_again(run_id, n, preliminary, choices)
            result["review_result"] = dict(normalised=n, findings=findings, match=match, decision=dec,
                                           confirmed_po=po_number, confirmed_lines=choices)
            entry["decision"] = dec["decision"]
            approved = dec["decision"] in ("APPROVED", "APPROVED_WITH_NOTES")
            state = "approved" if approved else "pending"
            if approved:
                record_billing(run_id, match)
            db.x("UPDATE runs SET vendor_id=?, vendor_name=?, invoice_number=?, invoice_number_norm=?, invoice_date=?, "
                 "subtotal=?, tax=?, total=?, po_number=?, po_inferred=0, summary=?, queue=?, next_action=? WHERE id=?",
                 (n["vendor_id"], n["vendor_name"], n["invoice_number"], n["invoice_number_norm"], n["invoice_date"],
                  n["subtotal"], n["tax_total"], n["total"], match["po_number"], dec["summary"], dec["queue"],
                  dec["next_action"], run_id))
        elif action == "reject":
            state = "rejected"
        else:
            raise ValueError("action must be approve or reject")
        db.x("UPDATE runs SET review_status=?, review_note=?, reviewed_at=?, result_json=? WHERE id=?",
             (state, note, entry["at"], json.dumps(result), run_id))
        return db.q("SELECT id, decision, review_status, review_note, summary FROM runs WHERE id=?", (run_id,))[0]
