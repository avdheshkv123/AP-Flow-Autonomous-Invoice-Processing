import json
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import database as db
from engine import run_invoice_pipeline

BASE_DIR = Path(__file__).parent
SAMPLE_DIR = BASE_DIR / "sample_invoices"
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="Zamp ASA PS-1 — Autonomous AP Invoice Processor")
db.init_db()

SAMPLE_CATALOG = [
    {
        "filename": "01_happy_path_acme_cloud.pdf",
        "tag": "Happy Path",
        "tag_color": "emerald",
        "title": "Acme Cloud Systems — Exact PO Match",
        "subtitle": "Clean digital PDF · Explicit PO-2026-101 · $6,480.00 -> Auto-Approved",
    },
    {
        "filename": "02_split_po_part1_cloudscale.pdf",
        "tag": "Edge Case 1A · Split PO",
        "tag_color": "blue",
        "title": "CloudScale — Partial Invoice 1 of 2",
        "subtitle": "Bills $6,000 against $10,000 PO-2026-102 -> Auto-Approved (Leaves $4,000)",
    },
    {
        "filename": "03_split_po_part2_overcap_cloudscale.pdf",
        "tag": "Edge Case 1B · Over Cap",
        "tag_color": "amber",
        "title": "CloudScale — Partial Invoice 2 of 2",
        "subtitle": "Bills $5,200 vs $4,000 remaining PO balance (+12% over cap) -> Flagged",
    },
    {
        "filename": "04_scanned_math_mismatch_novalogistics.pdf",
        "tag": "Edge Case 2 · Scanned OCR",
        "tag_color": "amber",
        "title": "Nova Logistics — Scanned PDF + Math Error",
        "subtitle": "Image-only tilted scan triggers OCR · Catches $420 arithmetic overcharge",
    },
    {
        "filename": "05_near_duplicate_apex_freight.pdf",
        "tag": "Edge Case 3 · Near-Dup",
        "tag_color": "rose",
        "title": "Apex Freight — Near-Duplicate Invoice",
        "subtitle": "INV-8841-R matches paid INV-8841 ($3,450, 3 days apart) -> Rejected",
    },
    {
        "filename": "06_missing_po_fuzzy_match_vanguard.pdf",
        "tag": "Edge Case 4 · Missing PO",
        "tag_color": "indigo",
        "title": "Vanguard Security — Missing PO Reference",
        "subtitle": "No PO # printed · Fuzzy-matches PO-2026-104 within +1.04% tolerance",
    },
]


class OverrideRequest(BaseModel):
    decision: str  # MANUALLY_APPROVED or REJECTED
    note: str = ""


class RulesUpdate(BaseModel):
    tolerance_pct: Optional[float] = None
    tolerance_abs: Optional[float] = None
    near_dup_days: Optional[int] = None


@app.get("/", response_class=HTMLResponse)
def index():
    html_path = STATIC_DIR / "index.html"
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


@app.get("/api/samples")
def get_samples():
    items = []
    for s in SAMPLE_CATALOG:
        p = SAMPLE_DIR / s["filename"]
        if p.exists():
            items.append({**s, "size_kb": round(p.stat().st_size / 1024, 1)})
    return {"samples": items}


@app.post("/api/process/upload")
async def process_upload(file: UploadFile = File(...)):
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Please upload a PDF invoice file.")
    pdf_bytes = await file.read()

    def event_stream():
        for evt in run_invoice_pipeline(pdf_bytes, file.filename, simulate_pacing=True):
            yield f"data: {json.dumps(evt)}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/api/process/sample/{filename}")
def process_sample(filename: str):
    target = (SAMPLE_DIR / filename).resolve()
    if not target.exists() or target.parent != SAMPLE_DIR.resolve():
        raise HTTPException(status_code=404, detail="Sample invoice not found.")
    pdf_bytes = target.read_bytes()

    def event_stream():
        for evt in run_invoice_pipeline(pdf_bytes, filename, simulate_pacing=True):
            yield f"data: {json.dumps(evt)}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/api/runs")
def get_runs():
    runs = db.list_runs()
    # Strip heavy base64 preview from list endpoint for fast dashboard loads
    summary_runs = []
    for r in runs:
        p = dict(r["payload"])
        p.pop("preview_png", None)
        summary_runs.append({**r, "payload": p})

    total = len(summary_runs)
    approved = sum(1 for r in summary_runs if r["decision"] in ("AUTO_APPROVED", "MANUALLY_APPROVED"))
    review = sum(1 for r in summary_runs if r["decision"] == "NEEDS_REVIEW")
    rejected = sum(1 for r in summary_runs if r["decision"] == "REJECTED")
    total_val = round(sum(float(r.get("total_amount") or 0) for r in summary_runs), 2)
    exceptions_caught = review + rejected

    return {
        "kpis": {
            "total_runs": total,
            "approved": approved,
            "needs_review": review,
            "rejected": rejected,
            "total_value": total_val,
            "exceptions_caught": exceptions_caught,
        },
        "runs": summary_runs,
    }


@app.get("/api/runs/{run_id}")
def get_run_detail(run_id: str):
    r = db.get_run(run_id)
    if not r:
        raise HTTPException(status_code=404, detail="Run not found.")
    return r


@app.post("/api/runs/{run_id}/override")
def override_run(run_id: str, req: OverrideRequest):
    if req.decision not in ("MANUALLY_APPROVED", "REJECTED"):
        raise HTTPException(status_code=400, detail="Decision must be MANUALLY_APPROVED or REJECTED.")
    updated = db.apply_human_override(run_id, req.decision, req.note or "Reviewed by AP Analyst")
    if not updated:
        raise HTTPException(status_code=404, detail="Run not found.")
    return updated


@app.get("/api/ledger")
def get_ledger():
    return {
        "vendors": db.list_vendors(),
        "purchase_orders": db.list_pos(),
        "rules": db.get_rules(),
    }


@app.post("/api/rules")
def set_rules(req: RulesUpdate):
    updates = {k: v for k, v in req.model_dump().items() if v is not None}
    return {"rules": db.update_rules(updates)}


@app.post("/api/reset")
def reset_demo():
    db.init_db(force_reset=True)
    return {"status": "reset_complete"}
