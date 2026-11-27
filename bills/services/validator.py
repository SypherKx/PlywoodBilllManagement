import hashlib
import json
from decimal import Decimal

from bills.models import Bill, LedgerEntry
from bills.services.indian_numbers import parse_amount_in_words, quantize_money

TOLERANCE = Decimal("0.01")


def compute_bill_content_hash(bill: Bill) -> str:
    """Canonical SHA-256 hash of bill content (number, date, customer, totals, lines)."""
    payload = {
        "bill_number": bill.bill_number,
        "financial_year": bill.financial_year,
        "bill_date": bill.bill_date.isoformat() if bill.bill_date else None,
        "customer_name": bill.customer_name.strip(),
        "goods_total": str(quantize_money(bill.goods_total)),
        "cgst_amount": str(quantize_money(bill.cgst_amount)),
        "sgst_amount": str(quantize_money(bill.sgst_amount)),
        "freight_charged": str(quantize_money(bill.freight_charged)),
        "round_off": str(quantize_money(bill.round_off)),
        "grand_total": str(quantize_money(bill.grand_total)),
        "lines": [
            {
                "serial_no": ln.serial_no,
                "raw_description": ln.raw_description.strip(),
                "quantity": str(ln.quantity),
                "unit": ln.unit.strip(),
                "selling_price": str(quantize_money(ln.selling_price)),
                "discount": str(quantize_money(ln.discount)),
                "line_amount": str(quantize_money(ln.line_amount)),
            }
            for ln in sorted(bill.lines.all(), key=lambda x: x.serial_no)
        ],
    }
    encoded = json.dumps(payload, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_bill(
    bill: Bill,
    ledger_entries: list[LedgerEntry] | None = None,
    extra_warnings: list[str] | None = None,
) -> tuple[str, list[str]]:
    """
    Validate every bill against math, words, discount ambiguity, and ledger cross-check.
    Returns (status, review_reasons) where status is 'Verified' or 'Needs Review'.
    """
    reasons: list[str] = list(extra_warnings or [])

    if not bill.bill_number or bill.bill_number.startswith(("UNKNOWN-", "REVIEW-")):
        reasons.append("Bill number missing or unreadable")

    lines = list(bill.lines.all())
    if not lines:
        reasons.append("No line items extracted from bill")

    sum_lines = Decimal("0.00")
    for ln in lines:
        ln_reasons: list[str] = []
        gross = quantize_money(ln.quantity * ln.selling_price)
        if ln.discount != Decimal("0.00"):
            after_rs = quantize_money(gross - ln.discount)
            after_pct = quantize_money(gross * (Decimal("1") - ln.discount / Decimal("100")))
            if abs(after_rs - ln.line_amount) <= TOLERANCE:
                ln.discount_type = "amount"
                ln_reasons.append(f"Line {ln.serial_no}: Non-zero discount (Rs {ln.discount}) - please verify")
            elif abs(after_pct - ln.line_amount) <= TOLERANCE:
                ln.discount_type = "percent"
                ln_reasons.append(f"Line {ln.serial_no}: Non-zero discount ({ln.discount}%) - please verify")
            else:
                ln.discount_type = "unknown"
                ln_reasons.append(
                    f"Line {ln.serial_no}: Qty x Price after discount does not match Amount ({ln.line_amount})"
                )
        else:
            ln.discount_type = "none"
            if abs(gross - ln.line_amount) > TOLERANCE:
                ln_reasons.append(
                    f"Line {ln.serial_no}: Qty ({ln.quantity}) x Price ({ln.selling_price}) = {gross}, printed Amount is {ln.line_amount}"
                )

        if ln.is_truncated:
            ln_reasons.append(
                f"Line {ln.serial_no}: Description appears cut off ('{ln.raw_description}') - add full size if needed"
            )

        if ln_reasons:
            ln.needs_review = True
            ln.review_reason = "; ".join(ln_reasons)
            reasons.extend(ln_reasons)
        else:
            ln.needs_review = False
            ln.review_reason = ""
        ln.save(update_fields=["discount_type", "needs_review", "review_reason"])

        sum_lines += ln.line_amount

    sum_lines = quantize_money(sum_lines)
    bill.goods_total = sum_lines

    expected_grand = quantize_money(
        sum_lines + bill.cgst_amount + bill.sgst_amount + bill.freight_charged + bill.round_off
    )
    if abs(expected_grand - bill.grand_total) > TOLERANCE:
        reasons.append(
            f"Grand Total mismatch: lines ({sum_lines}) + CGST ({bill.cgst_amount}) + SGST ({bill.sgst_amount}) + freight ({bill.freight_charged}) + round-off ({bill.round_off}) = {expected_grand}, printed Grand Total = {bill.grand_total}"
        )

    if bill.amount_in_words:
        words_val = parse_amount_in_words(bill.amount_in_words)
        if words_val is None:
            reasons.append(f"Could not parse amount in words: '{bill.amount_in_words}'")
        elif abs(words_val - bill.grand_total) > TOLERANCE:
            reasons.append(
                f"Amount in words ({words_val}) does not match Grand Total ({bill.grand_total})"
            )

    if ledger_entries:
        matching = [le for le in ledger_entries if le.bill_number == bill.bill_number]
        if matching:
            le = matching[0]
            if abs(le.amount - bill.grand_total) > TOLERANCE:
                reasons.append(
                    f"Ledger amount ({le.amount}) differs from Bill Grand Total ({bill.grand_total})"
                )
            if le.bill_date and bill.bill_date and le.bill_date != bill.bill_date:
                reasons.append(
                    f"Ledger date ({le.bill_date.strftime('%d-%m-%Y')}) differs from Bill date ({bill.bill_date.strftime('%d-%m-%Y')})"
                )

    if bill.is_duplicate_conflict:
        reasons.append("Duplicate bill number in same financial year with different content - choose correct bill")

    unique_reasons = list(dict.fromkeys(reasons))

    if bill.owner_confirmed and not bill.is_duplicate_conflict:
        status = "Verified"
        unique_reasons = []
        for ln in lines:
            if ln.needs_review or ln.review_reason:
                ln.needs_review = False
                ln.review_reason = ""
                ln.save(update_fields=["needs_review", "review_reason"])
    else:
        status = "Verified" if not unique_reasons else "Needs Review"

    bill.status = status
    bill.review_reasons = unique_reasons
    bill.content_hash = compute_bill_content_hash(bill)
    bill.save(update_fields=["goods_total", "status", "review_reasons", "content_hash"])
    return status, unique_reasons
