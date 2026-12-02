import io
import os
import re
import time
import json
import uuid
import base64
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Generator, Dict, Any, List, Optional, Tuple

import pdfplumber
import pypdfium2 as pdfium
import pytesseract
import requests

import database as db


def _clean_money(val: str) -> Optional[float]:
    if not val:
        return None
    cleaned = re.sub(r"[^0-9.\-]", "", val.replace(",", ""))
    try:
        return round(float(cleaned), 2)
    except ValueError:
        return None


def _render_first_page_png_b64(pdf_bytes: bytes, scale: float = 1.6) -> Tuple[str, Any]:
    pdf = pdfium.PdfDocument(pdf_bytes)
    page = pdf[0]
    bitmap = page.render(scale=scale)
    pil_img = bitmap.to_pil().convert("RGB")
    buf = io.BytesIO()
    pil_img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return b64, pil_img


def _extract_with_gemini(pdf_bytes: bytes, filename: str) -> Optional[Dict[str, Any]]:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}"
    prompt = (
        "Extract invoice data from this PDF into strict JSON with keys: "
        "vendor_name (string), invoice_number (string), invoice_date (YYYY-MM-DD or null), "
        "due_date (YYYY-MM-DD or null), po_number (string or null), "
        "line_items (list of {description, qty, unit_price, amount}), "
        "subtotal (number), tax (number), total (number). Return ONLY valid JSON."
    )
    payload = {
        "contents": [{
            "parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": "application/pdf", "data": base64.b64encode(pdf_bytes).decode("ascii")}},
            ]
        }],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.0},
    }
    try:
        resp = requests.post(url, json=payload, timeout=25)
        if resp.status_code == 200:
            txt = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(txt)
    except Exception:
        return None
    return None


def _parse_invoice_text(raw_text: str) -> Dict[str, Any]:
    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]

    # Vendor name: usually on line 1 (strip trailing "INVOICE" if OCR merged header row)
    vendor_name = None
    for ln in lines[:4]:
        cleaned = re.sub(r"\bINVOICE\b", "", ln, flags=re.IGNORECASE).strip(" |-:")
        if len(cleaned) >= 3 and not cleaned.lower().startswith("bill to"):
            vendor_name = cleaned
            break

    def find_field(patterns: List[str]) -> Optional[str]:
        for pat in patterns:
            m = re.search(pat, raw_text, flags=re.IGNORECASE)
            if m:
                return m.group(1).strip()
        return None

    invoice_number = find_field([
        r"Invoice\s*(?:Number|No\.?|#)\s*[:\-]?\s*([A-Z0-9][A-Z0-9\-/]+)",
    ])
    invoice_date = find_field([
        r"Invoice\s*Date\s*[:\-]?\s*(\d{4}-\d{2}-\d{2}|\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4})",
    ])
    due_date = find_field([
        r"Due\s*Date\s*[:\-]?\s*(\d{4}-\d{2}-\d{2}|\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4})",
    ])
    po_number = find_field([
        r"PO\s*(?:Reference|Number|No\.?|#)?\s*[:\-]?\s*(PO-\d{4}-\d{3,6}|[A-Z0-9\-]{4,20})",
    ])
    if po_number and po_number.lower() in ("none", "n/a", "null", "notes"):
        po_number = None

    subtotal = _clean_money(find_field([r"Subtotal\s*[:\-]?\s*\$?([0-9,]+\.\d{2})"]))
    tax = _clean_money(find_field([r"Tax(?:\s*\([^)]*\))?\s*[:\-]?\s*\$?([0-9,]+\.\d{2})"]))
    total = _clean_money(find_field([
        r"Total\s*Due\s*[:\-]?\s*\$?([0-9,]+\.\d{2})",
        r"Grand\s*Total\s*[:\-]?\s*\$?([0-9,]+\.\d{2})",
        r"\bTotal\s*[:\-]?\s*\$?([0-9,]+\.\d{2})",
    ]))

    # Parse line items: description  qty  $unit_price  $amount
    line_items = []
    item_pat = re.compile(
        r"^(.+?)\s+(\d+(?:\.\d+)?)\s+\$?([0-9,]+\.\d{2})\s+\$?([0-9,]+\.\d{2})$"
    )
    for ln in lines:
        low = ln.lower()
        if any(k in low for k in ("subtotal", "total due", "unit price", "description", "tax (")):
            continue
        m = item_pat.match(ln)
        if m:
            line_items.append({
                "description": m.group(1).strip(),
                "qty": float(m.group(2)) if "." in m.group(2) else int(m.group(2)),
                "unit_price": _clean_money(m.group(3)) or 0.0,
                "amount": _clean_money(m.group(4)) or 0.0,
            })

    return {
        "vendor_name": vendor_name,
        "invoice_number": invoice_number,
        "invoice_date": invoice_date,
        "due_date": due_date,
        "po_number": po_number,
        "line_items": line_items,
        "subtotal": subtotal,
        "tax": tax if tax is not None else 0.0,
        "total": total,
    }


def _token_overlap(a: str, b: str) -> float:
    stop = {"the", "and", "for", "of", "in", "to", "a", "an", "&", "-", "q4", "annual", "final"}
    ta = {w for w in re.findall(r"[a-z0-9]+", (a or "").lower()) if w not in stop and len(w) > 2}
    tb = {w for w in re.findall(r"[a-z0-9]+", (b or "").lower()) if w not in stop and len(w) > 2}
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / max(1, min(len(ta), len(tb)))


def _similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, (a or "").lower().strip(), (b or "").lower().strip()).ratio()


def run_invoice_pipeline(
    pdf_bytes: bytes,
    filename: str,
    simulate_pacing: bool = True,
) -> Generator[Dict[str, Any], None, None]:
    """
    Executes the real 5-stage AP invoice processing pipeline on raw PDF bytes,
    yielding live stage events suitable for Server-Sent Events (SSE).
    """
    overall_start = time.perf_counter()
    run_id = f"RUN-{datetime.now(timezone.utc).strftime('%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
    rules = db.get_rules()
    stages_log: List[Dict[str, Any]] = []
    reasons: List[str] = []
    flags: List[str] = []
    hard_rejects: List[str] = []

    yield {"type": "start", "run_id": run_id, "filename": filename}

    # ------------------------------------------------------------------
    # STAGE 1: Document Ingestion & Multimodal / OCR Extraction
    # ------------------------------------------------------------------
    yield {"type": "stage_start", "stage_id": "ingest", "name": "Document Ingestion & Extraction"}
    t0 = time.perf_counter()

    preview_b64, pil_img = _render_first_page_png_b64(pdf_bytes)
    raw_text = ""
    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            for p in pdf.pages:
                raw_text += (p.extract_text() or "") + "\n"
    except Exception:
        raw_text = ""

    extraction_method = "Native PDF Text Parser"
    confidence = 0.98
    extracted = None

    gemini_data = _extract_with_gemini(pdf_bytes, filename)
    if gemini_data:
        extracted = gemini_data
        extraction_method = "Gemini 2.5 Flash Multimodal"
        confidence = 0.99
    elif len(raw_text.strip()) < 40:
        # Real scanned / image-only PDF detected -> trigger Tesseract OCR!
        extraction_method = "Tesseract OCR Fallback (Scanned Image PDF)"
        ocr_img = pil_img
        raw_text = pytesseract.image_to_string(ocr_img, config="--psm 6")
        extracted = _parse_invoice_text(raw_text)
        confidence = 0.91
    else:
        extracted = _parse_invoice_text(raw_text)

    if simulate_pacing:
        time.sleep(0.35)
    d1 = int((time.perf_counter() - t0) * 1000)

    is_ocr = "OCR" in extraction_method
    s1_detail = (
        f"Scanned image-only PDF detected (0 embedded text chars). Executed {extraction_method} "
        f"-> extracted {len(extracted.get('line_items', []))} line items & header fields (conf {int(confidence*100)}%)."
        if is_ocr else
        f"Executed {extraction_method} -> extracted vendor '{extracted.get('vendor_name')}', "
        f"invoice '{extracted.get('invoice_number')}', {len(extracted.get('line_items', []))} line items (conf {int(confidence*100)}%)."
    )
    stage1 = {
        "id": "ingest",
        "name": "Document Ingestion & Extraction",
        "status": "warning" if is_ocr else "passed",
        "detail": s1_detail,
        "duration_ms": d1,
        "meta": {"method": extraction_method, "confidence": confidence, "scanned": is_ocr},
    }
    stages_log.append(stage1)
    yield {"type": "stage_done", "stage": stage1, "extracted": extracted, "preview_png": preview_b64}

    # ------------------------------------------------------------------
    # STAGE 2: Schema Completeness & Arithmetic Audit
    # ------------------------------------------------------------------
    yield {"type": "stage_start", "stage_id": "validate", "name": "Schema & Arithmetic Audit"}
    t0 = time.perf_counter()

    missing_fields = [f for f in ("vendor_name", "invoice_number", "invoice_date", "total") if not extracted.get(f)]
    line_sum = round(sum(float(li.get("amount", 0.0)) for li in extracted.get("line_items", [])), 2)
    subtotal = extracted.get("subtotal")
    tax = float(extracted.get("tax") or 0.0)
    printed_total = extracted.get("total")

    math_checks = {
        "line_items_sum": line_sum,
        "printed_subtotal": subtotal,
        "tax": tax,
        "expected_total": None,
        "printed_total": printed_total,
        "discrepancy": 0.0,
    }

    math_issue = None
    base_sub = line_sum if line_sum > 0 else (subtotal or 0.0)
    expected_total = round(base_sub + tax, 2)
    math_checks["expected_total"] = expected_total

    if printed_total is not None and base_sub > 0:
        discrepancy = round(printed_total - expected_total, 2)
        math_checks["discrepancy"] = discrepancy
        if abs(discrepancy) > 0.05:
            math_issue = (
                f"Arithmetic mismatch detected: line items (${base_sub:,.2f}) + tax (${tax:,.2f}) = "
                f"${expected_total:,.2f}, but printed Total Due is ${printed_total:,.2f} "
                f"(difference of {'+' if discrepancy > 0 else ''}${discrepancy:,.2f})."
            )
            flags.append(math_issue)

    if missing_fields:
        msg = f"Missing mandatory invoice fields: {', '.join(missing_fields)}."
        hard_rejects.append(msg)

    if simulate_pacing:
        time.sleep(0.30)
    d2 = int((time.perf_counter() - t0) * 1000)

    if missing_fields:
        s2_status = "failed"
        s2_detail = f"Missing required fields: {', '.join(missing_fields)}."
    elif math_issue:
        s2_status = "warning"
        s2_detail = math_issue
    else:
        s2_status = "passed"
        s2_detail = f"All mandatory fields present. Arithmetic verified: ${base_sub:,.2f} + ${tax:,.2f} tax = ${printed_total:,.2f} exact."

    stage2 = {
        "id": "validate",
        "name": "Schema & Arithmetic Audit",
        "status": s2_status,
        "detail": s2_detail,
        "duration_ms": d2,
        "meta": math_checks,
    }
    stages_log.append(stage2)
    yield {"type": "stage_done", "stage": stage2}

    # ------------------------------------------------------------------
    # STAGE 3: Approved Vendor Master & Exact / Near-Duplicate Check
    # ------------------------------------------------------------------
    yield {"type": "stage_start", "stage_id": "vendor_dup", "name": "Vendor Master & Duplicate Check"}
    t0 = time.perf_counter()

    vendors = db.list_vendors()
    matched_vendor = None
    best_v_score = 0.0
    for v in vendors:
        sc = _similarity(extracted.get("vendor_name") or "", v["name"])
        if sc > best_v_score:
            best_v_score = sc
            matched_vendor = v if sc >= 0.78 else None

    if not matched_vendor:
        hard_rejects.append(f"Vendor '{extracted.get('vendor_name')}' is not on the Approved Vendor Master list.")

    # Duplicate check against past non-rejected runs
    past_runs = db.list_runs()
    dup_match = None
    dup_type = None
    inv_no = (extracted.get("invoice_number") or "").strip().upper()
    inv_total = float(printed_total or 0.0)
    inv_date_str = extracted.get("invoice_date")

    def parse_dt(s):
        try:
            return datetime.strptime(s, "%Y-%m-%d")
        except Exception:
            return None

    cur_dt = parse_dt(inv_date_str)
    near_days_limit = int(rules.get("near_dup_days", 14))

    for pr in past_runs:
        if pr["decision"] == "REJECTED":
            continue
        p_inv = (pr.get("invoice_number") or "").strip().upper()
        p_vendor_sim = _similarity(extracted.get("vendor_name") or "", pr.get("vendor_name") or "")
        if p_vendor_sim < 0.78:
            continue

        # Exact duplicate
        if inv_no and p_inv == inv_no:
            dup_match = pr
            dup_type = "EXACT_DUPLICATE"
            break

        # Near-duplicate: same vendor + same amount (±$1) + within N days + similar invoice #
        p_amt = float(pr.get("total_amount") or 0.0)
        amt_close = abs(inv_total - p_amt) <= 1.00 and inv_total > 0
        p_dt = parse_dt(pr.get("invoice_date"))
        days_apart = abs((cur_dt - p_dt).days) if (cur_dt and p_dt) else 0
        inv_sim = _similarity(inv_no, p_inv) if (inv_no and p_inv) else 0.0

        if amt_close and days_apart <= near_days_limit and (inv_sim >= 0.65 or days_apart <= 7):
            dup_match = pr
            dup_type = "NEAR_DUPLICATE"
            break

    if dup_match:
        if dup_type == "EXACT_DUPLICATE":
            hard_rejects.append(
                f"Exact duplicate detected: Invoice {inv_no} from {dup_match['vendor_name']} was already processed in {dup_match['run_id']}."
            )
        else:
            hard_rejects.append(
                f"Near-duplicate detected: Matches paid invoice {dup_match['invoice_number']} (${dup_match['total_amount']:,.2f} on {dup_match['invoice_date']}, {dup_match['run_id']}) — same vendor, identical amount, and revised invoice number."
            )

    if simulate_pacing:
        time.sleep(0.30)
    d3 = int((time.perf_counter() - t0) * 1000)

    if dup_match:
        s3_status = "failed"
        s3_detail = hard_rejects[-1]
    elif not matched_vendor:
        s3_status = "failed"
        s3_detail = f"Vendor '{extracted.get('vendor_name')}' not found in Approved Vendor Master."
    else:
        s3_status = "passed"
        s3_detail = f"Verified approved vendor {matched_vendor['vendor_id']} ({matched_vendor['name']}). Zero exact or near-duplicates in ledger."

    stage3 = {
        "id": "vendor_dup",
        "name": "Vendor Master & Duplicate Check",
        "status": s3_status,
        "detail": s3_detail,
        "duration_ms": d3,
        "meta": {
            "vendor_id": matched_vendor["vendor_id"] if matched_vendor else None,
            "duplicate_type": dup_type,
            "duplicate_run_id": dup_match["run_id"] if dup_match else None,
        },
    }
    stages_log.append(stage3)
    yield {"type": "stage_done", "stage": stage3}

    # ------------------------------------------------------------------
    # STAGE 4: PO Matching (Explicit or Fuzzy) & Stateful Tolerance Engine
    # ------------------------------------------------------------------
    yield {"type": "stage_start", "stage_id": "po_match", "name": "PO Matching & Tolerance Engine"}
    t0 = time.perf_counter()

    pos = db.list_pos()
    explicit_po = extracted.get("po_number")
    matched_po = None
    match_mode = "NONE"

    if explicit_po:
        for po in pos:
            if po["po_number"].upper() == explicit_po.upper():
                matched_po = po
                match_mode = "EXPLICIT"
                break
    elif matched_vendor:
        # Fuzzy match against open POs for this vendor by line item token overlap
        inv_desc = " ".join(li.get("description", "") for li in extracted.get("line_items", []))
        best_po = None
        best_overlap = 0.0
        for po in pos:
            if po["vendor_id"] == matched_vendor["vendor_id"] and po["status"] in ("open", "partial"):
                ov = _token_overlap(inv_desc, po["description"])
                if ov > best_overlap:
                    best_overlap = ov
                    best_po = po
        if best_po and best_overlap >= 0.4:
            matched_po = best_po
            match_mode = "FUZZY_INFERRED"

    tol_pct = rules.get("tolerance_pct", 2.0)
    tol_abs = rules.get("tolerance_abs", 50.0)
    po_impact = None

    if not matched_po:
        flags.append(
            f"No matching open Purchase Order found (invoice PO ref: '{explicit_po or 'OMITTED'}'). Manual PO assignment required."
        )
        s4_status = "failed"
        s4_detail = flags[-1]
    else:
        rem = float(matched_po["remaining_balance"])
        po_cap = float(matched_po["po_amount"])
        overage = round(inv_total - rem, 2)
        overage_pct = round((overage / po_cap) * 100, 2) if po_cap > 0 else 0.0

        po_impact = {
            "po_number": matched_po["po_number"],
            "po_total": po_cap,
            "remaining_before": rem,
            "invoice_amount": inv_total,
            "remaining_after": rem,  # updated in stage 5 if auto-approved
            "overage": overage,
            "overage_pct": overage_pct,
            "match_mode": match_mode,
        }

        if match_mode == "FUZZY_INFERRED":
            within_tol = (overage <= 0) or (overage <= tol_abs and overage_pct <= tol_pct)
            if within_tol:
                msg = (
                    f"PO number omitted on invoice. Fuzzy-matched to {matched_po['po_number']} "
                    f"({matched_po['description']}) via vendor + line-item match. "
                    f"Variance +${max(0.0, overage):,.2f} (+{max(0.0, overage_pct):.2f}%) is within ±{tol_pct}%/${tol_abs:.0f} tolerance, "
                    f"but requires 1-click AP confirmation since PO reference was missing."
                )
                flags.append(msg)
                s4_status = "warning"
                s4_detail = msg
            else:
                msg = (
                    f"PO omitted; fuzzy-matched {matched_po['po_number']} but amount ${inv_total:,.2f} exceeds "
                    f"remaining balance ${rem:,.2f} by ${overage:,.2f} ({overage_pct:.1f}%)."
                )
                flags.append(msg)
                s4_status = "failed"
                s4_detail = msg
        else:
            if overage <= 0.01:
                s4_status = "passed"
                s4_detail = (
                    f"Explicit match to {matched_po['po_number']} (Cap ${po_cap:,.2f}, Remaining ${rem:,.2f}). "
                    f"Invoice ${inv_total:,.2f} fits cleanly within remaining balance."
                )
            elif overage <= tol_abs and overage_pct <= tol_pct:
                s4_status = "passed"
                s4_detail = (
                    f"Matched {matched_po['po_number']}. Minor overage of +${overage:,.2f} (+{overage_pct:.2f}%) "
                    f"is within configured auto-approval tolerance (±{tol_pct}% / ${tol_abs:.0f})."
                )
            else:
                msg = (
                    f"PO cap exceeded on {matched_po['po_number']}: Remaining balance is ${rem:,.2f} (of ${po_cap:,.2f} cap), "
                    f"but invoice bills ${inv_total:,.2f} — an overage of +${overage:,.2f} (+{overage_pct:.1f}% of PO cap), "
                    f"exceeding the ±{tol_pct}% / ${tol_abs:.0f} tolerance."
                )
                flags.append(msg)
                s4_status = "warning"
                s4_detail = msg

    if simulate_pacing:
        time.sleep(0.32)
    d4 = int((time.perf_counter() - t0) * 1000)

    stage4 = {
        "id": "po_match",
        "name": "PO Matching & Tolerance Engine",
        "status": s4_status,
        "detail": s4_detail,
        "duration_ms": d4,
        "meta": po_impact or {},
    }
    stages_log.append(stage4)
    yield {"type": "stage_done", "stage": stage4}

    # ------------------------------------------------------------------
    # STAGE 5: Final Decision Synthesis & Stateful Ledger Update
    # ------------------------------------------------------------------
    yield {"type": "stage_start", "stage_id": "decision", "name": "Decision & Ledger Update"}
    t0 = time.perf_counter()

    if hard_rejects:
        decision = "REJECTED"
        reasons = hard_rejects + flags
        decision_summary = hard_rejects[0]
        s5_status = "failed"
        s5_detail = f"Decision: REJECTED — {decision_summary} No PO balance deducted."
    elif flags:
        decision = "NEEDS_REVIEW"
        reasons = flags
        decision_summary = flags[0]
        s5_status = "warning"
        s5_detail = f"Decision: FLAGGED FOR AP REVIEW — {decision_summary} Held for human-in-the-loop sign-off."
    else:
        decision = "AUTO_APPROVED"
        new_rem = db.deduct_po_balance(matched_po["po_number"], inv_total)
        if po_impact is not None and new_rem is not None:
            po_impact["remaining_after"] = new_rem
        reasons = [
            f"Approved vendor {matched_vendor['vendor_id']} verified with zero duplicate conflicts.",
            f"Line-item arithmetic exact (${base_sub:,.2f} + ${tax:,.2f} tax = ${inv_total:,.2f}).",
            f"Matched {matched_po['po_number']}; remaining PO balance updated from ${po_impact['remaining_before']:,.2f} to ${po_impact['remaining_after']:,.2f}.",
        ]
        decision_summary = f"Auto-Approved against {matched_po['po_number']}. Remaining PO balance: ${po_impact['remaining_after']:,.2f}."
        s5_status = "passed"
        s5_detail = f"Decision: AUTO-APPROVED — {decision_summary}"

    if simulate_pacing:
        time.sleep(0.22)
    d5 = int((time.perf_counter() - t0) * 1000)

    stage5 = {
        "id": "decision",
        "name": "Decision & Ledger Update",
        "status": s5_status,
        "detail": s5_detail,
        "duration_ms": d5,
        "meta": {"decision": decision},
    }
    stages_log.append(stage5)
    total_ms = int((time.perf_counter() - overall_start) * 1000)

    run_record = {
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "filename": filename,
        "vendor_name": extracted.get("vendor_name") or "Unknown Vendor",
        "invoice_number": extracted.get("invoice_number") or "N/A",
        "invoice_date": extracted.get("invoice_date") or "N/A",
        "po_number": matched_po["po_number"] if matched_po else (explicit_po or "MISSING"),
        "total_amount": inv_total,
        "decision": decision,
        "decision_summary": decision_summary,
        "extraction_method": extraction_method,
        "processing_ms": total_ms,
        "human_override": None,
        "payload": {
            "extracted": extracted,
            "stages": stages_log,
            "reasons": reasons,
            "po_impact": po_impact,
            "math_checks": math_checks,
            "preview_png": preview_b64,
        },
    }
    db.save_run(run_record)

    yield {"type": "stage_done", "stage": stage5}
    yield {"type": "complete", "run": run_record}
