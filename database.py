import json
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

DB_PATH = Path(__file__).parent / "ap_ledger.db"

SEED_VENDORS = [
    ("V-101", "Acme Cloud Systems Inc.", "approved", "Net 30", "billing@acmecloud.io"),
    ("V-102", "CloudScale Infrastructure LLC", "approved", "Net 30", "ar@cloudscale.dev"),
    ("V-103", "Nova Supply & Logistics", "approved", "Net 30", "billing@novalogistics.co"),
    ("V-104", "Vanguard Security Audits", "approved", "Net 30", "invoices@vanguardsec.io"),
    ("V-105", "Apex Freight Partners", "approved", "Net 30", "ar@apexfreight.com"),
]

SEED_POS = [
    ("PO-2026-101", "V-101", "Acme Cloud Systems Inc.", "Monthly Production Cloud Infrastructure & Managed Postgres", 6480.00, 6480.00, "open"),
    ("PO-2026-102", "V-102", "CloudScale Infrastructure LLC", "Q4 Data Pipeline Migration (Milestones 1 & 2)", 10000.00, 10000.00, "open"),
    ("PO-2026-103", "V-103", "Nova Supply & Logistics", "East Coast Pallet Freight & Cold-Chain Handling", 3500.00, 3500.00, "open"),
    ("PO-2026-104", "V-104", "Vanguard Security Audits", "Annual SOC2 Type II Penetration Testing & Final Report", 4800.00, 4800.00, "open"),
    ("PO-2026-105", "V-105", "Apex Freight Partners", "Midwest Express Distribution Batch #11", 3450.00, 0.00, "closed"),
]

# Pre-seed 1 historical paid invoice so Near-Duplicate detection (INV-8841 vs INV-8841-R) works immediately
SEED_HISTORICAL_RUNS = [
    {
        "run_id": "RUN-HIST-001",
        "created_at": "2026-11-12T14:22:00Z",
        "filename": "INV-8841_apex_freight_original.pdf",
        "vendor_name": "Apex Freight Partners",
        "invoice_number": "INV-8841",
        "invoice_date": "2026-11-12",
        "po_number": "PO-2026-105",
        "total_amount": 3450.00,
        "decision": "AUTO_APPROVED",
        "decision_summary": "Exact match to PO-2026-105 ($3,450.00). Approved and paid via ACH.",
        "extraction_method": "Native PDF Text Parser",
        "processing_ms": 142,
        "human_override": None,
        "payload_json": json.dumps({
            "extracted": {
                "vendor_name": "Apex Freight Partners",
                "invoice_number": "INV-8841",
                "invoice_date": "2026-11-12",
                "po_number": "PO-2026-105",
                "subtotal": 3194.44,
                "tax": 255.56,
                "total": 3450.00,
                "line_items": [{"description": "Midwest Express Distribution Batch #11", "qty": 1, "unit_price": 3194.44, "amount": 3194.44}],
            },
            "stages": [
                {"id": "ingest", "name": "Document Ingestion & Extraction", "status": "passed", "detail": "Parsed native PDF text (confidence 99%).", "duration_ms": 48},
                {"id": "validate", "name": "Schema & Arithmetic Audit", "status": "passed", "detail": "All mandatory fields present; $3,194.44 + $255.56 = $3,450.00 exact.", "duration_ms": 19},
                {"id": "vendor_dup", "name": "Vendor Master & Duplicate Check", "status": "passed", "detail": "Approved vendor V-105; no prior duplicate found.", "duration_ms": 24},
                {"id": "po_match", "name": "PO Matching & Tolerance Engine", "status": "passed", "detail": "Matched PO-2026-105 ($3,450.00); 0.0% variance.", "duration_ms": 31},
                {"id": "decision", "name": "Decision & Ledger Update", "status": "passed", "detail": "Auto-Approved. PO-2026-105 balance updated to $0.00.", "duration_ms": 20},
            ],
            "reasons": ["All 5 automated checks passed with zero exceptions."],
            "po_impact": {"po_number": "PO-2026-105", "po_total": 3450.00, "remaining_before": 3450.00, "remaining_after": 0.00},
        }),
    }
]


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(force_reset: bool = False):
    conn = get_conn()
    cur = conn.cursor()
    if force_reset:
        cur.executescript("""
            DROP TABLE IF EXISTS runs;
            DROP TABLE IF EXISTS purchase_orders;
            DROP TABLE IF EXISTS vendors;
            DROP TABLE IF EXISTS rules_config;
        """)

    cur.executescript("""
        CREATE TABLE IF NOT EXISTS vendors (
            vendor_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            status TEXT NOT NULL,
            payment_terms TEXT NOT NULL,
            email TEXT
        );

        CREATE TABLE IF NOT EXISTS purchase_orders (
            po_number TEXT PRIMARY KEY,
            vendor_id TEXT NOT NULL,
            vendor_name TEXT NOT NULL,
            description TEXT NOT NULL,
            po_amount REAL NOT NULL,
            remaining_balance REAL NOT NULL,
            status TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS runs (
            run_id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            filename TEXT NOT NULL,
            vendor_name TEXT,
            invoice_number TEXT,
            invoice_date TEXT,
            po_number TEXT,
            total_amount REAL,
            decision TEXT NOT NULL,
            decision_summary TEXT NOT NULL,
            extraction_method TEXT,
            processing_ms INTEGER,
            human_override TEXT,
            payload_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS rules_config (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
    """)

    if cur.execute("SELECT COUNT(*) FROM vendors").fetchone()[0] == 0:
        cur.executemany("INSERT INTO vendors VALUES (?, ?, ?, ?, ?)", SEED_VENDORS)

    if cur.execute("SELECT COUNT(*) FROM purchase_orders").fetchone()[0] == 0:
        cur.executemany("INSERT INTO purchase_orders VALUES (?, ?, ?, ?, ?, ?, ?)", SEED_POS)

    if cur.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0:
        for r in SEED_HISTORICAL_RUNS:
            cur.execute("""
                INSERT INTO runs (
                    run_id, created_at, filename, vendor_name, invoice_number, invoice_date,
                    po_number, total_amount, decision, decision_summary, extraction_method,
                    processing_ms, human_override, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                r["run_id"], r["created_at"], r["filename"], r["vendor_name"], r["invoice_number"],
                r["invoice_date"], r["po_number"], r["total_amount"], r["decision"],
                r["decision_summary"], r["extraction_method"], r["processing_ms"],
                r["human_override"], r["payload_json"]
            ))

    if cur.execute("SELECT COUNT(*) FROM rules_config").fetchone()[0] == 0:
        defaults = [
            ("tolerance_pct", "2.0"),
            ("tolerance_abs", "50.0"),
            ("near_dup_days", "14"),
            ("auto_approve_limit", "25000.0"),
        ]
        cur.executemany("INSERT INTO rules_config VALUES (?, ?)", defaults)

    conn.commit()
    conn.close()


def get_rules():
    conn = get_conn()
    rows = conn.execute("SELECT key, value FROM rules_config").fetchall()
    conn.close()
    cfg = {r["key"]: float(r["value"]) for r in rows}
    return cfg


def update_rules(updates: dict):
    conn = get_conn()
    for k, v in updates.items():
        conn.execute("INSERT OR REPLACE INTO rules_config (key, value) VALUES (?, ?)", (k, str(v)))
    conn.commit()
    conn.close()
    return get_rules()


def list_vendors():
    conn = get_conn()
    rows = [dict(r) for r in conn.execute("SELECT * FROM vendors ORDER BY vendor_id").fetchall()]
    conn.close()
    return rows


def list_pos():
    conn = get_conn()
    rows = [dict(r) for r in conn.execute("SELECT * FROM purchase_orders ORDER BY po_number").fetchall()]
    conn.close()
    return rows


def deduct_po_balance(po_number: str, amount: float):
    conn = get_conn()
    row = conn.execute("SELECT remaining_balance FROM purchase_orders WHERE po_number = ?", (po_number,)).fetchone()
    if row:
        new_bal = max(0.0, round(row["remaining_balance"] - amount, 2))
        new_status = "closed" if new_bal <= 0.01 else "partial"
        conn.execute(
            "UPDATE purchase_orders SET remaining_balance = ?, status = ? WHERE po_number = ?",
            (new_bal, new_status, po_number),
        )
        conn.commit()
        conn.close()
        return new_bal
    conn.close()
    return None


def save_run(run_record: dict):
    conn = get_conn()
    conn.execute("""
        INSERT INTO runs (
            run_id, created_at, filename, vendor_name, invoice_number, invoice_date,
            po_number, total_amount, decision, decision_summary, extraction_method,
            processing_ms, human_override, payload_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        run_record["run_id"],
        run_record["created_at"],
        run_record["filename"],
        run_record["vendor_name"],
        run_record["invoice_number"],
        run_record["invoice_date"],
        run_record["po_number"],
        run_record["total_amount"],
        run_record["decision"],
        run_record["decision_summary"],
        run_record["extraction_method"],
        run_record["processing_ms"],
        run_record.get("human_override"),
        json.dumps(run_record["payload"]),
    ))
    conn.commit()
    conn.close()


def list_runs():
    conn = get_conn()
    rows = conn.execute("SELECT * FROM runs ORDER BY created_at DESC").fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        d["payload"] = json.loads(d.pop("payload_json"))
        out.append(d)
    return out


def get_run(run_id: str):
    conn = get_conn()
    r = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    conn.close()
    if not r:
        return None
    d = dict(r)
    d["payload"] = json.loads(d.pop("payload_json"))
    return d


def apply_human_override(run_id: str, new_decision: str, note: str):
    conn = get_conn()
    r = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    if not r:
        conn.close()
        return None
    payload = json.loads(r["payload_json"])
    override_info = {
        "decision": new_decision,
        "note": note,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    payload["human_override"] = override_info

    # If human approves a previously flagged invoice tied to an open PO, deduct PO balance
    if new_decision == "MANUALLY_APPROVED" and r["decision"] != "AUTO_APPROVED" and r["po_number"] and r["total_amount"]:
        po_row = conn.execute("SELECT remaining_balance FROM purchase_orders WHERE po_number = ?", (r["po_number"],)).fetchone()
        if po_row:
            new_bal = max(0.0, round(po_row["remaining_balance"] - float(r["total_amount"]), 2))
            new_status = "closed" if new_bal <= 0.01 else "partial"
            conn.execute(
                "UPDATE purchase_orders SET remaining_balance = ?, status = ? WHERE po_number = ?",
                (new_bal, new_status, r["po_number"]),
            )
            if payload.get("po_impact"):
                payload["po_impact"]["remaining_after"] = new_bal

    conn.execute(
        "UPDATE runs SET decision = ?, human_override = ?, payload_json = ? WHERE run_id = ?",
        (new_decision, note, json.dumps(payload), run_id),
    )
    conn.commit()
    conn.close()
    return get_run(run_id)
