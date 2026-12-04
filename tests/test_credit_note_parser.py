from datetime import date
from decimal import Decimal
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from bills.services.pdf_parser import parse_pdf_file


def _build_credit_note_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=A4)
    c.setFont("Helvetica", 10)
    lines = [
        "GSTIN :",
        "Credit Note",
        "PLYWOOD CENTRE",
        "Party Details : Cr. Note No. : 50/2026-27",
        "ARCH. AKSHAY GUPTA /RESIDENCE (PERSONAL) Cr. Note Date : 03-12-2026",
        "BHUSATOLI, KANPUR Org. Inv. No. : 467",
        "Org. Inv. Date : 01-12-2026",
        "GSTIN / UIN :",
        "S.N. Description of Goods HSN/SAC Code Qty. Unit List Price Discount Price Amount",
        "1. MWUD-1MM- SF (4012) 4823 1.00 Pcs. 1,585.00 0.00 % 1,585.00 1,585.00",
        "Grand Total 1.00 Pcs. 1,585.00",
        "Tax Rate Taxable Amt. CGST Amt. SGST Amt. Total Tax",
        "Exempt 1,585.00 -- -- 0.00",
        "Rupees One Thousand Five Hundred Eighty Five Only",
    ]
    y = 780
    for ln in lines:
        c.drawString(40, y, ln)
        y -= 20
    c.save()


def test_credit_note_return_pdf_extraction(tmp_path: Path) -> None:
    pdf_path = tmp_path / "credit_note_50.pdf"
    _build_credit_note_pdf(pdf_path)

    res = parse_pdf_file(pdf_path)
    assert res.page_count == 1
    assert len(res.bills) == 1

    bill = res.bills[0]
    assert not bill.is_scanned_or_unknown
    assert bill.bill_number == "50/2026-27"
    assert bill.bill_date == date(2026, 12, 3)
    assert bill.customer_name == "ARCH. AKSHAY GUPTA /RESIDENCE (PERSONAL)"
    assert bill.customer_address == "BHUSATOLI, KANPUR"
    assert len(bill.lines) == 1

    ln = bill.lines[0]
    assert ln.serial_no == 1
    assert ln.raw_description == "MWUD-1MM- SF (4012)"
    assert ln.quantity == Decimal("1.00")
    assert ln.unit == "Pcs."
    assert ln.selling_price == Decimal("1585.00")
    assert ln.discount == Decimal("0.00")
    assert ln.line_amount == Decimal("1585.00")
    assert bill.goods_total == Decimal("1585.00")
    assert bill.grand_total == Decimal("1585.00")
