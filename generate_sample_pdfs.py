import os
import io
import random
from pathlib import Path
from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.pdfgen import canvas
import pypdfium2 as pdfium
from PIL import Image, ImageFilter, ImageEnhance, ImageOps

OUT_DIR = Path(__file__).parent / "sample_invoices"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def draw_invoice_canvas(c, data):
    w, h = letter
    # Header bar
    accent = data.get("accent", colors.HexColor("#1E3A8A"))
    c.setFillColor(accent)
    c.rect(0, h - 85, w, 85, fill=1, stroke=0)

    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 20)
    c.drawString(45, h - 48, data["vendor_name"])
    c.setFont("Helvetica", 9.5)
    c.drawString(45, h - 66, data["vendor_address"])

    c.setFont("Helvetica-Bold", 22)
    c.drawRightString(w - 45, h - 52, "INVOICE")

    # Meta grid
    y = h - 125
    c.setFillColor(colors.HexColor("#111827"))
    c.setFont("Helvetica-Bold", 10)
    c.drawString(45, y, "BILL TO:")
    c.setFont("Helvetica", 10)
    c.drawString(45, y - 16, "Meridian Tech Corp.")
    c.drawString(45, y - 30, "Accounts Payable Department")
    c.drawString(45, y - 44, "500 Market Street, Suite 400, San Francisco, CA 94105")

    # Right meta block
    mx = 365
    c.setFont("Helvetica-Bold", 10)
    c.drawString(mx, y, "Invoice Number:")
    c.setFont("Helvetica", 10)
    c.drawRightString(w - 45, y, data["invoice_number"])

    c.setFont("Helvetica-Bold", 10)
    c.drawString(mx, y - 18, "Invoice Date:")
    c.setFont("Helvetica", 10)
    c.drawRightString(w - 45, y - 18, data["invoice_date"])

    c.setFont("Helvetica-Bold", 10)
    c.drawString(mx, y - 36, "Due Date:")
    c.setFont("Helvetica", 10)
    c.drawRightString(w - 45, y - 36, data["due_date"])

    if data.get("po_number"):
        c.setFont("Helvetica-Bold", 10)
        c.drawString(mx, y - 54, "PO Reference:")
        c.setFont("Helvetica", 10)
        c.drawRightString(w - 45, y - 54, data["po_number"])

    # Line items table header
    ty = y - 95
    c.setFillColor(colors.HexColor("#F3F4F6"))
    c.rect(45, ty - 6, w - 90, 24, fill=1, stroke=0)
    c.setFillColor(colors.HexColor("#111827"))
    c.setFont("Helvetica-Bold", 10)
    c.drawString(55, ty + 2, "Description")
    c.drawRightString(390, ty + 2, "Qty")
    c.drawRightString(470, ty + 2, "Unit Price")
    c.drawRightString(w - 55, ty + 2, "Amount")

    row_y = ty - 28
    c.setFont("Helvetica", 10)
    for item in data["line_items"]:
        c.drawString(55, row_y, item["description"])
        c.drawRightString(390, row_y, str(item["qty"]))
        c.drawRightString(470, row_y, f"${item['unit_price']:,.2f}")
        c.drawRightString(w - 55, row_y, f"${item['amount']:,.2f}")
        c.setStrokeColor(colors.HexColor("#E5E7EB"))
        c.line(45, row_y - 8, w - 45, row_y - 8)
        row_y -= 26

    # Totals block
    tot_y = row_y - 18
    c.setFont("Helvetica", 10.5)
    c.drawString(380, tot_y, "Subtotal:")
    c.drawRightString(w - 55, tot_y, f"${data['subtotal']:,.2f}")

    c.drawString(380, tot_y - 20, f"Tax ({data.get('tax_label', '8%')}):")
    c.drawRightString(w - 55, tot_y - 20, f"${data['tax']:,.2f}")

    c.setFillColor(colors.HexColor("#EFF6FF"))
    c.rect(370, tot_y - 52, w - 415, 26, fill=1, stroke=0)
    c.setFillColor(colors.HexColor("#111827"))
    c.setFont("Helvetica-Bold", 12)
    c.drawString(380, tot_y - 43, "Total Due:")
    c.drawRightString(w - 55, tot_y - 43, f"${data['total']:,.2f}")

    # Notes
    if data.get("notes"):
        c.setFont("Helvetica-Bold", 9.5)
        c.drawString(45, tot_y - 95, "Notes / Payment Terms:")
        c.setFont("Helvetica", 9.5)
        c.setFillColor(colors.HexColor("#4B5563"))
        c.drawString(45, tot_y - 111, data["notes"])

    # Footer
    c.setFont("Helvetica", 8.5)
    c.setFillColor(colors.HexColor("#6B7280"))
    c.drawCentredString(w / 2, 42, f"Remit payment to {data['vendor_name']} • Thank you for your business.")


def build_digital_pdf(filepath: Path, data: dict):
    c = canvas.Canvas(str(filepath), pagesize=letter)
    draw_invoice_canvas(c, data)
    c.save()


def build_scanned_pdf(filepath: Path, data: dict):
    # First draw to an in-memory PDF, rasterize at 220 DPI, add realistic scan rotation + slight noise, save as image-only PDF
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    draw_invoice_canvas(c, data)
    c.save()
    buf.seek(0)

    pdf = pdfium.PdfDocument(buf.read())
    page = pdf[0]
    bitmap = page.render(scale=220 / 72.0)
    img = bitmap.to_pil().convert("RGB")

    # Convert to slightly warm grayscale scan look, slight rotation, subtle contrast
    gray = ImageOps.grayscale(img)
    gray = ImageEnhance.Contrast(gray).enhance(1.15)
    rotated = gray.rotate(-0.9, resample=Image.BICUBIC, expand=False, fillcolor=248)
    # Add light scan speckles
    rng = random.Random(42)
    px = rotated.load()
    iw, ih = rotated.size
    for _ in range(1800):
        rx = rng.randint(0, iw - 1)
        ry = rng.randint(0, ih - 1)
        px[rx, ry] = rng.randint(170, 225)

    scanned_rgb = rotated.convert("RGB")
    scanned_rgb.save(str(filepath), "PDF", resolution=220.0)


SAMPLES = [
    (
        "01_happy_path_acme_cloud.pdf",
        False,
        {
            "vendor_name": "Acme Cloud Systems Inc.",
            "vendor_address": "1200 Cloud Way, Seattle, WA 98101 | billing@acmecloud.io",
            "invoice_number": "INV-2026-4401",
            "invoice_date": "2026-11-18",
            "due_date": "2026-12-18",
            "po_number": "PO-2026-101",
            "line_items": [
                {"description": "Production Kubernetes Cluster - Nov 2026", "qty": 1, "unit_price": 4200.00, "amount": 4200.00},
                {"description": "Managed PostgreSQL Enterprise Tier", "qty": 1, "unit_price": 1800.00, "amount": 1800.00},
            ],
            "subtotal": 6000.00,
            "tax": 480.00,
            "tax_label": "8%",
            "total": 6480.00,
            "notes": "Net 30. Standard monthly cloud infrastructure billing per PO-2026-101.",
            "accent": colors.HexColor("#1D4ED8"),
        },
    ),
    (
        "02_split_po_part1_cloudscale.pdf",
        False,
        {
            "vendor_name": "CloudScale Infrastructure LLC",
            "vendor_address": "880 Congress Ave, Austin, TX 78701 | ar@cloudscale.dev",
            "invoice_number": "INV-CS-901",
            "invoice_date": "2026-11-10",
            "due_date": "2026-12-10",
            "po_number": "PO-2026-102",
            "line_items": [
                {"description": "Q4 Data Pipeline Migration - Milestone 1 (60%)", "qty": 1, "unit_price": 5555.56, "amount": 5555.56},
            ],
            "subtotal": 5555.56,
            "tax": 444.44,
            "tax_label": "8%",
            "total": 6000.00,
            "notes": "Partial Invoice 1 of 2 against PO-2026-102 ($10,000.00 cap).",
            "accent": colors.HexColor("#0F766E"),
        },
    ),
    (
        "03_split_po_part2_overcap_cloudscale.pdf",
        False,
        {
            "vendor_name": "CloudScale Infrastructure LLC",
            "vendor_address": "880 Congress Ave, Austin, TX 78701 | ar@cloudscale.dev",
            "invoice_number": "INV-CS-902",
            "invoice_date": "2026-11-24",
            "due_date": "2026-12-24",
            "po_number": "PO-2026-102",
            "line_items": [
                {"description": "Q4 Data Pipeline Migration - Milestone 2 (Final)", "qty": 1, "unit_price": 3703.70, "amount": 3703.70},
                {"description": "Unscheduled Weekend Cutover Surcharge", "qty": 1, "unit_price": 1111.11, "amount": 1111.11},
            ],
            "subtotal": 4814.81,
            "tax": 385.19,
            "tax_label": "8%",
            "total": 5200.00,
            "notes": "Partial Invoice 2 of 2 against PO-2026-102. Includes weekend cutover surcharge.",
            "accent": colors.HexColor("#0F766E"),
        },
    ),
    (
        "04_scanned_math_mismatch_novalogistics.pdf",
        True,  # REAL SCANNED IMAGE-ONLY PDF!
        {
            "vendor_name": "Nova Supply & Logistics",
            "vendor_address": "410 Harbor Blvd, Newark, NJ 07105 | billing@novalogistics.co",
            "invoice_number": "NV-2026-319",
            "invoice_date": "2026-11-19",
            "due_date": "2026-12-19",
            "po_number": "PO-2026-103",
            "line_items": [
                {"description": "East Coast Pallet Freight Delivery (14 Pallets)", "qty": 14, "unit_price": 132.14, "amount": 1850.00},
                {"description": "Cold-Chain Warehouse Handling Fee", "qty": 1, "unit_price": 950.00, "amount": 950.00},
            ],
            "subtotal": 2800.00,
            "tax": 224.00,
            "tax_label": "8%",
            "total": 3444.00,  # INTENTIONAL $420 MATH OVERCHARGE (2800 + 224 = 3024, printed 3444)
            "notes": "Scanned copy of signed warehouse invoice. Net 30.",
            "accent": colors.HexColor("#374151"),
        },
    ),
    (
        "05_near_duplicate_apex_freight.pdf",
        False,
        {
            "vendor_name": "Apex Freight Partners",
            "vendor_address": "95 Logistics Pkwy, Chicago, IL 60607 | ar@apexfreight.com",
            "invoice_number": "INV-8841-R",
            "invoice_date": "2026-11-15",
            "due_date": "2026-12-15",
            "po_number": "PO-2026-105",
            "line_items": [
                {"description": "Midwest Express Distribution Batch #11", "qty": 1, "unit_price": 3194.44, "amount": 3194.44},
            ],
            "subtotal": 3194.44,
            "tax": 255.56,
            "tax_label": "8%",
            "total": 3450.00,
            "notes": "Re-issued invoice copy for Batch #11 shipment.",
            "accent": colors.HexColor("#7C2D12"),
        },
    ),
    (
        "06_missing_po_fuzzy_match_vanguard.pdf",
        False,
        {
            "vendor_name": "Vanguard Security Audits",
            "vendor_address": "200 Park Ave, New York, NY 10166 | invoices@vanguardsec.io",
            "invoice_number": "VSA-2026-77",
            "invoice_date": "2026-11-20",
            "due_date": "2026-12-20",
            "po_number": None,  # INTENTIONALLY OMITTED PO NUMBER
            "line_items": [
                {"description": "Annual SOC2 Type II Penetration Testing & Final Report", "qty": 1, "unit_price": 4850.00, "amount": 4850.00},
            ],
            "subtotal": 4850.00,
            "tax": 0.00,
            "tax_label": "0% Exempt",
            "total": 4850.00,
            "notes": "Professional security assessment services. Net 30.",
            "accent": colors.HexColor("#4338CA"),
        },
    ),
]


def main():
    for filename, is_scanned, data in SAMPLES:
        path = OUT_DIR / filename
        if is_scanned:
            build_scanned_pdf(path, data)
            print(f"Generated SCANNED PDF: {path.name} ({path.stat().st_size:,} bytes)")
        else:
            build_digital_pdf(path, data)
            print(f"Generated DIGITAL PDF: {path.name} ({path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
