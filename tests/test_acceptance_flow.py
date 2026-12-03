from decimal import Decimal
from pathlib import Path
from io import BytesIO

import openpyxl
import pytest
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from bills.models import Bill, UploadBatch
from bills.services.excel_export import generate_excel_report
from bills.services.ingestion import ingest_pdf_bytes
from bills.services.profit import compute_bill_profit


def _build_synthetic_4page_sample_pdf() -> bytes:
    """
    Build a synthetic 4-page PDF matching the acceptance test layout:
    Page 1: Account Ledger (not a bill)
    Page 2: EST. No. 394 (10-10-2026)
    Page 3: EST. No. 401 (14-10-2026), 6 lines
    Page 4: EST. No. 415 (27-10-2026)
    """
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Courier", 10)

    # Page 1: Account Ledger
    y = 800
    for line in [
        "Account Ledger",
        "PREVIOUS BAL : 19,085.00",
        "10-10-2026  EST. No. 394   5,697.00",
        "14-10-2026  EST. No. 401  42,492.00",
        "27-10-2026  EST. No. 415   3,468.00",
        "CURRENT BAL : 70,742.00",
    ]:
        c.drawString(40, y, line)
        y -= 18
    c.showPage()

    # Page 2: Bill 394
    c.setFont("Courier", 10)
    y = 800
    for line in [
        "EST. No. 394                     Dated : 10-10-2026",
        "Customer Details : Test Timber Mart",
        "S.N. Description                         Qty.   Price    Disc.   Amount",
        "1    GREENPLY-HDHMR-PLAIN-3MM            10 Pcs. 544.68  0.00    5,446.80",
        "Add : Freight & Forwarding Charges                               250.00",
        "Add : Rounded Off (+)                                              0.20",
        "Grand Total                                                    5,697.00",
        "Rupees Five Thousand Six Hundred Ninety Seven Only",
    ]:
        c.drawString(40, y, line)
        y -= 18
    c.showPage()

    # Page 3: Bill 401 (6 lines, 10 pcs, goods 42,491.53, no freight, round-off +0.47, total 42,492.00)
    c.setFont("Courier", 10)
    y = 800
    for line in [
        "EST. No. 401                     Dated : 14-10-2026",
        "Customer Details : Test Builders",
        "S.N. Description                         Qty.   Price    Disc.   Amount",
        "1    ASUTIN GOLD F/DOOR 30 MM (2.29 X 0   2 Pcs. 4000.00 0.00   8,000.00",
        "2    ASUTIN GOLD F/DOOR 30 MM (2.29 X 0   2 Pcs. 4200.00 0.00   8,400.00",
        "3    ASUTIN GOLD F/DOOR 30 MM (2.29 X 0   2 Pcs. 4500.00 0.00   9,000.00",
        "4    CENTURY PLY 19MM BWR                 2 Pcs. 3000.00 0.00   6,000.00",
        "5    MERINO LAMINATE 1MM                  1 Pcs. 5000.00 0.00   5,000.00",
        "6    3 MM HDHMR (GREENPLY)                1 Pcs. 6091.53 0.00   6,091.53",
        "Total Qty: 10.00 Pcs.",
        "Add : Rounded Off (+)                                              0.47",
        "Grand Total                                                   42,492.00",
        "Rupees Forty Two Thousand Four Hundred Ninety Two Only",
    ]:
        c.drawString(40, y, line)
        y -= 18
    c.showPage()

    # Page 4: Bill 415
    c.setFont("Courier", 10)
    y = 800
    for line in [
        "EST. No. 415                     Dated : 27-10-2026",
        "Customer Details : Test Timber Mart",
        "S.N. Description                         Qty.   Price    Disc.   Amount",
        "1    GREENPLY-HDHMR-PLAIN-3MM             6 Pcs. 544.68  0.00    3,268.08",
        "Total Qty: 6.00 Pcs. / 192.24 SQ FT",
        "Add : Freight & Forwarding Charges                               200.00",
        "Less : Rounded Off (-)                                             0.08",
        "Grand Total                                                    3,468.00",
        "Rupees Three Thousand Four Hundred Sixty Eight Only",
    ]:
        c.drawString(40, y, line)
        y -= 18
    c.showPage()

    c.save()
    return buf.getvalue()


@pytest.mark.django_db
def test_synthetic_end_to_end_profit_and_duplicate_rules(tmp_path, settings):
    settings.PRIVATE_STORAGE_ROOT = tmp_path
    batch = UploadBatch.objects.create(label="Test Batch")
    pdf_bytes = _build_synthetic_4page_sample_pdf()

    pdf_rec, summary = ingest_pdf_bytes(batch, "sample_synthetic.pdf", pdf_bytes)
    assert pdf_rec.status == "completed"
    assert summary["bills_created"] == 3
    assert summary["ledger_rows"] == 3

    bills = list(Bill.objects.filter(batch=batch, is_active=True).order_by("bill_number"))
    assert [b.bill_number for b in bills] == ["394", "401", "415"]
    assert sum((b.grand_total for b in bills), Decimal("0.00")) == Decimal("51657.00")

    b394, b401, b415 = bills
    assert b394.status == "Needs Review"
    assert b415.status == "Needs Review"
    assert b401.status == "Needs Review"

    # Simulate Master Admin verifying clean bills 394 and 415
    from bills.services.validator import validate_bill
    for b in (b394, b415):
        b.owner_confirmed = True
        b.save(update_fields=["owner_confirmed"])
        validate_bill(b, list(pdf_rec.ledger_entries.all()))
        assert b.status == "Verified"

    # Enter dummy CP 500.00 on 394 and 415, freight cost blank
    for b in (b394, b415):
        ln = b.lines.first()
        ln.cost_price_per_unit = Decimal("500.00")
        ln.save()

    p394 = compute_bill_profit(b394)
    assert p394.goods_profit == Decimal("446.80")
    assert p394.net_profit == Decimal("447.00")
    assert p394.freight_status_note == "Freight cost not entered"

    p415 = compute_bill_profit(b415)
    assert p415.goods_profit == Decimal("268.08")
    assert p415.net_profit == Decimal("268.00")
    assert p415.freight_status_note == "Freight cost not entered"

    # 401 stays Pending until all 6 costs are entered
    p401 = compute_bill_profit(b401)
    assert p401.is_pending is True
    assert p401.pending_line_count == 6
    assert p401.net_profit is None

    # Re-uploading same PDF adds nothing
    dup_rec, dup_summary = ingest_pdf_bytes(batch, "sample_synthetic.pdf", pdf_bytes)
    assert dup_rec.status == "duplicate"
    assert dup_summary["bills_created"] == 0
    assert Bill.objects.filter(is_active=True).count() == 3

    # Excel export has all 4 sheets with live formulas
    xlsx_bytes = generate_excel_report(bills, "Test Batch")
    wb = openpyxl.load_workbook(BytesIO(xlsx_bytes), data_only=False)
    assert wb.sheetnames == ["Day Summary", "Item Details", "Bill Report", "Needs Review"]
    ws_sum = wb["Day Summary"]
    assert str(ws_sum["D5"].value).startswith("=SUM(")
