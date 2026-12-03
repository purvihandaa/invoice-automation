"""SQLite persistence + read-only master data (vendors, POs, goods receipts, invoice history)."""
from __future__ import annotations

import csv
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DB_PATH = Path(os.environ.get("DB_PATH", ROOT / "runtime" / "ap.db"))
UPLOADS = Path(os.environ.get("UPLOAD_DIR", ROOT / "runtime" / "uploads"))

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, created_at TEXT, finished_at TEXT, filename TEXT, source TEXT, file_sha256 TEXT,
  status TEXT, decision TEXT, summary TEXT, next_action TEXT, queue TEXT,
  vendor_id TEXT, vendor_name TEXT, invoice_number TEXT, invoice_number_norm TEXT, invoice_date TEXT,
  po_number TEXT, po_inferred INTEGER DEFAULT 0, subtotal REAL, tax REAL, total REAL,
  extraction_method TEXT, duration_ms INTEGER, error TEXT, result_json TEXT,
  review_status TEXT, review_note TEXT, reviewed_at TEXT
);
CREATE TABLE IF NOT EXISTS stages (
  run_id TEXT, seq INTEGER, key TEXT, title TEXT, status TEXT, started_at TEXT, finished_at TEXT,
  duration_ms INTEGER, summary TEXT, data_json TEXT, PRIMARY KEY (run_id, seq)
);
CREATE TABLE IF NOT EXISTS history (
  vendor_id TEXT, invoice_number TEXT, invoice_number_norm TEXT, invoice_date TEXT, po_number TEXT,
  subtotal REAL, tax REAL, total REAL, status TEXT
);
CREATE TABLE IF NOT EXISTS billed_lines (
  source TEXT, ref TEXT, po_number TEXT, po_line_no INTEGER, qty REAL, amount REAL
);
"""


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        UPLOADS.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(SCHEMA)
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT COUNT(*) FROM history").fetchone()[0] == 0:
                _seed_history(connection)
            connection.commit()
        except BaseException:
            connection.close()
            raise
        _conn = connection
    return _conn


def q(sql, params=()):
    with _lock:
        return [dict(r) for r in conn().execute(sql, params).fetchall()]


def x(sql, params=()):
    with _lock:
        conn().execute(sql, params)


@contextmanager
def write_transaction():
    """Serialize ledger decisions across workers and commit all their writes together."""
    with _lock:
        c = conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            yield
            c.commit()
        except BaseException:
            c.rollback()
            raise


def _seed_history(c):
    from .normalise import norm_invoice_number

    with open(DATA / "invoice_history.csv") as f:
        for r in csv.DictReader(f):
            c.execute("INSERT INTO history VALUES (?,?,?,?,?,?,?,?,?)",
                      (r["vendor_id"], r["invoice_number"], norm_invoice_number(r["invoice_number"]), r["invoice_date"],
                       r["po_number"], float(r["subtotal"]), float(r["tax"]), float(r["total"]), r["status"]))
    with open(DATA / "invoice_history_lines.csv") as f:
        for r in csv.DictReader(f):
            c.execute("INSERT INTO billed_lines VALUES (?,?,?,?,?,?)",
                      ("history", r["invoice_number"], r["po_number"], int(r["po_line_no"]), float(r["qty"]), float(r["amount"])))


def reset():
    """Wipe all runs and restore the seeded history (used before a demo)."""
    with write_transaction():
        c = conn()
        for table in ("runs", "stages", "history", "billed_lines"):
            c.execute(f"DELETE FROM {table}")
        _seed_history(c)
    for f in UPLOADS.glob("*"):
        f.unlink(missing_ok=True)


# ---------------------------------------------------------------- master data


class Master:
    def __init__(self):
        with open(DATA / "vendors.csv") as f:
            self.vendors = list(csv.DictReader(f))
        with open(DATA / "purchase_orders.csv") as f:
            self.pos = {r["po_number"]: dict(r, po_value=float(r["po_value"])) for r in csv.DictReader(f)}
        self.po_lines: dict[str, list[dict]] = {}
        with open(DATA / "po_lines.csv") as f:
            for r in csv.DictReader(f):
                self.po_lines.setdefault(r["po_number"], []).append(dict(
                    r, line_no=int(r["line_no"]), qty_ordered=float(r["qty_ordered"]),
                    unit_price=float(r["unit_price"]), qty_received=float(r["qty_received"])))
        with open(DATA / "buyer.json") as f:
            self.buyer = json.load(f)
        self.vendor_by_id = {v["vendor_id"]: v for v in self.vendors}
        self.vendor_by_gstin = {v["gstin"]: v for v in self.vendors}

    def open_pos_for(self, vendor_id):
        return [p for p in self.pos.values() if p["vendor_id"] == vendor_id and p["status"] == "open"]


MASTER = Master()


def billed_by_line(po_number: str, exclude_run: str | None = None) -> dict[int, dict]:
    rows = q("SELECT po_line_no, SUM(qty) qty, SUM(amount) amount, COUNT(DISTINCT ref) n FROM billed_lines "
             "WHERE po_number=? AND NOT (source='run' AND ref=?) GROUP BY po_line_no", (po_number, exclude_run or ""))
    return {r["po_line_no"]: r for r in rows}


def billed_total(po_number: str, exclude_run: str | None = None) -> tuple[float, int]:
    r = q("SELECT COALESCE(SUM(amount),0) amt, COUNT(DISTINCT source||ref) n FROM billed_lines "
          "WHERE po_number=? AND NOT (source='run' AND ref=?)",
          (po_number, exclude_run or ""))[0]
    return float(r["amt"]), int(r["n"])
