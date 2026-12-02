# AP Flow — Autonomous Invoice Processing (Zamp ASA Case Study · PS-1)

A live, runnable end-to-end Accounts Payable (AP) invoice processing system built for **PS-1: Invoice Processing — From PDF to Decision**.

## What It Does
1. **Real Document Ingestion & Extraction**: Accepts real PDF uploads (native digital PDFs AND image-only scanned PDFs). Automatically falls back to **Tesseract OCR** when a PDF has no embedded text layer, or uses **Gemini 2.5 Flash Multimodal** if `GEMINI_API_KEY` is set.
2. **Schema & Arithmetic Audit**: Verifies mandatory invoice fields and cross-checks `sum(line_items) + tax == printed_total` to catch hidden overcharges even when an invoice falls under the PO cap.
3. **Approved Vendor Master & Exact / Near-Duplicate Engine**: Validates against approved vendors and catches both exact duplicate invoice IDs and near-duplicates (same vendor + identical amount + within 14 days + revised invoice number like `INV-8841-R`).
4. **Explicit & Fuzzy PO Matching + Stateful Balance Ledger**: Matches explicit PO references or infers missing PO numbers by vendor + line-item token overlap, enforces configurable tolerance thresholds (`±2%` / `$50`), and decrements remaining PO balances live in SQLite across partial/split invoices.
5. **Live Run UI, History Dashboard & Human-in-the-Loop (HITL)**: Streams all 5 stages in real time via Server-Sent Events (SSE), renders a preview of the actual PDF page alongside extracted JSON and PO utilization bars, and lets AP analysts approve/reject flagged exceptions with audit notes.

## Quick Start (Run Locally in 60 Seconds)

```bash
# 1. Install system OCR dependency (one-time)
# macOS: brew install tesseract
# Ubuntu/Debian: sudo apt-get install -y tesseract-ocr

# 2. Install Python dependencies
pip install -r requirements.txt

# 3. Start the live web app
uvicorn app:app --reload --port 8000
```
Open **http://localhost:8000** in your browser.

*(Optional)* Enable Gemini Multimodal AI extraction:
```bash
export GEMINI_API_KEY="your-key-here"
uvicorn app:app --reload --port 8000
```

## Deploy to a Free Live Public URL (for Day 7 Submission)
1. Push this folder to a GitHub repository.
2. Go to [Render.com](https://render.com) → **New +** → **Blueprint** (or **Web Service** using the included `Dockerfile`).
3. Connect your repo — Render reads `render.yaml` and `Dockerfile` (which automatically installs `tesseract-ocr`), builds in ~2 minutes, and gives you a live `https://...onrender.com` URL ready to submit!

## Included Test Suite (`sample_invoices/`)
| File | Scenario | Expected Outcome |
| :--- | :--- | :--- |
| `01_happy_path_acme_cloud.pdf` | Happy Path (Clean digital PDF, exact PO match) | **Auto-Approved** (PO-2026-101 balance → `$0.00`) |
| `02_split_po_part1_cloudscale.pdf` | Edge Case 1A: Partial Billing 1/2 (`$6,000` of `$10,000`) | **Auto-Approved** (PO-2026-102 balance → `$4,000.00`) |
| `03_split_po_part2_overcap_cloudscale.pdf` | Edge Case 1B: Partial Billing 2/2 (`$5,200` vs `$4,000` left) | **Flagged for AP Review** (`+$1,200` / `+12%` over cap) |
| `04_scanned_math_mismatch_novalogistics.pdf` | Edge Case 2: Tilted image-only scan + `$420` math error | **Flagged for AP Review** (OCR fallback + math catch) |
| `05_near_duplicate_apex_freight.pdf` | Edge Case 3: Near-duplicate `INV-8841-R` vs paid `INV-8841` | **Rejected** (Near-duplicate blocked) |
| `06_missing_po_fuzzy_match_vanguard.pdf` | Edge Case 4: Missing PO #, fuzzy-matched within `+1.04%` | **Flagged for AP Review** (1-click PO confirmation) |
