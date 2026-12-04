import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pdfplumber

from bills.services.categorizer import auto_tag_description, is_truncated_description
from bills.services.indian_numbers import financial_year_for_date, parse_indian_decimal, quantize_money

PARSER_VERSION = "v1"

_EST_NO_RE = re.compile(r"EST\.?\s*No\.?\s*[:\-]?\s*([A-Za-z0-9/\-]+)", re.IGNORECASE)
_CR_NOTE_NO_RE = re.compile(r"(?:Cr\.?\s*Note|Credit\s*Note)\s*No\.?\s*[:\-]?\s*([A-Za-z0-9/\-]+)", re.IGNORECASE)
_DATED_RE = re.compile(r"Dated\s*[:\-]?\s*(\d{2}[-/]\d{2}[-/]\d{4})", re.IGNORECASE)
_CR_NOTE_DATE_RE = re.compile(r"(?:Cr\.?\s*Note|Credit\s*Note)\s*Date\s*[:\-]?\s*(\d{2}[-/]\d{2}[-/]\d{4})", re.IGNORECASE)
_ORG_INV_RE = re.compile(r"Org\.?\s*Inv\.?\s*(?:No\.?|Date)\s*[:\-]?\s*[A-Za-z0-9/\-]+", re.IGNORECASE)
_MOBILE_RE = re.compile(r"(?:Mob(?:ile)?|Ph(?:one)?|Tel)?\s*[:\-]?\s*(\b[6-9]\d{9}\b)", re.IGNORECASE)
_FREIGHT_RE = re.compile(
    r"^[^\n\r]*\b(?:Freight(?:\s*(?:&|and)\s*Forwarding)?|Transportation|Transport|Cartage)(?:\s*Charges?)?\b[^\n\r]*?\s([+-]?[\d,]+\.\d{2}|[+-]?[\d,]+)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_TRANSPORT_LINE_RE = re.compile(
    r"^(?:transportation|transport|freight(?:\s*(?:&|and)\s*forwarding)?|cartage)(?:\s+charges?)?(?:\s*[\(\[@\-:].*)?$",
    re.IGNORECASE,
)
_CGST_RE = re.compile(
    r"(?:Add\s*:\s*CGST|CGST\s*(?:@|[:\-]))[^\d\n\r\-+]*?(?:@\s*\d+(?:\.\d+)?\s*%[^\d\n\r\-+]*)?([\d,]+\.\d{2})",
    re.IGNORECASE,
)
_SGST_RE = re.compile(
    r"(?:Add\s*:\s*SGST|SGST\s*(?:@|[:\-]))[^\d\n\r\-+]*?(?:@\s*\d+(?:\.\d+)?\s*%[^\d\n\r\-+]*)?([\d,]+\.\d{2})",
    re.IGNORECASE,
)
_ROUND_ADD_RE = re.compile(
    r"Add\s*:\s*Rounded\s*Off\s*(?:\(\+\))?[^\d\n\r\-+]*([+-]?[\d,]+\.\d{2}|[+-]?[\d,]+)",
    re.IGNORECASE,
)
_ROUND_LESS_RE = re.compile(
    r"Less\s*:\s*Rounded\s*Off\s*(?:\(\-\))?[^\d\n\r\-+]*([+-]?[\d,]+\.\d{2}|[+-]?[\d,]+)",
    re.IGNORECASE,
)
_GRAND_TOTAL_RE = re.compile(
    r"Grand\s*Total[^\n\r]*?([\d,]+\.\d{2})\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_GRAND_TOTAL_FALLBACK_RE = re.compile(
    r"Grand\s*Total[^\d\n\r]*([\d,]+\.\d{2}|[\d,]+)",
    re.IGNORECASE,
)
_AMOUNT_WORDS_RE = re.compile(
    r"(?:Rupees|INR|Rs\.?)\s+[A-Za-z\s\-]+?(?:Only|Paise\s+[A-Za-z\s]+Only)",
    re.IGNORECASE,
)
_DUAL_QTY_RE = re.compile(
    r"(\d[\d,]*\.?\d*)\s*(Pcs\.?|PCS|SQ\s*FT|Sq\.?\s*Ft\.?|SQFT|Sft|Nos\.?|Sheet|Sheets|Kg|Mtr)",
    re.IGNORECASE,
)

# Item row regex: S.N.(optional dot) | Description | Qty | Unit(optional) | Price | Disc | Amount
_ITEM_LINE_RE = re.compile(
    r"^\s*(\d{1,3})\.?\s+(.+?)\s+(\d[\d,]*(?:\.\d+)?)\s*(?:(Pcs\.?|PCS|Nos\.?|Sq\.?\s*Ft\.?|SQ\s*FT|Sheet|Sheets|Kg|Mtr)\s+)?([\d,]+\.\d{2})\s+([\d,]+\.\d{2}|0(?:\.00)?)\s+([\d,]+\.\d{2})\s*$",
    re.IGNORECASE,
)
# Credit Note row regex: S.N. | Description | HSN(optional) | Qty | Unit(optional) | List Price | Discount % | Price | Amount
_CR_ITEM_LINE_RE = re.compile(
    r"^\s*(\d{1,3})\.?\s+(.+?)\s+(?:\d{4,8}\s+)?(\d[\d,]*(?:\.\d+)?)\s*(?:(Pcs\.?|PCS|Nos\.?|Sq\.?\s*Ft\.?|SQ\s*FT|Sheet|Sheets|Kg|Mtr)\s+)?([\d,]+\.\d{2})\s+([\d,]+\.\d{2}|0(?:\.00)?)\s*%\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s*$",
    re.IGNORECASE,
)

# Ledger row regex: supports "1. 10-10-2026 Sale 394 Sales 5,697.00 24,782.00 Dr" and "10-10-2026 EST. No. 394 5,697.00"
_LEDGER_ROW_RE = re.compile(
    r"(?:^\s*\d+\.?\s+(\d{2}[-/]\d{2}[-/]\d{4})\s+\S+\s+([A-Za-z0-9/\-]+)\s+.+?([\d,]+\.\d{2})(?:\s+[\d,]+\.\d{2})?|(\d{2}[-/]\d{2}[-/]\d{4}).*?EST\.?\s*(?:No\.?)?\s*[:\-]?\s*([A-Za-z0-9/\-]+).*?([\d,]+\.\d{2}))",
    re.IGNORECASE,
)


@dataclass
class ParsedLine:
    serial_no: int
    raw_description: str
    quantity: Decimal
    unit: str
    selling_price: Decimal
    discount: Decimal
    line_amount: Decimal
    is_truncated: bool
    category: str
    brand: str
    thickness: str
    size: str


@dataclass
class ParsedLedgerEntry:
    page_number: int
    bill_number: str
    bill_date: date | None
    amount: Decimal
    raw_line: str


@dataclass
class ParsedBill:
    bill_number: str
    bill_date: date | None
    financial_year: str
    customer_name: str
    customer_address: str
    customer_mobile: str
    source_pages: list[int] = field(default_factory=list)
    lines: list[ParsedLine] = field(default_factory=list)
    goods_total: Decimal = Decimal("0.00")
    cgst_amount: Decimal = Decimal("0.00")
    sgst_amount: Decimal = Decimal("0.00")
    freight_charged: Decimal = Decimal("0.00")
    round_off: Decimal = Decimal("0.00")
    grand_total: Decimal = Decimal("0.00")
    amount_in_words: str = ""
    qty_summary: list[dict[str, str]] = field(default_factory=list)
    is_scanned_or_unknown: bool = False
    parse_warnings: list[str] = field(default_factory=list)


@dataclass
class ParsedPdfResult:
    page_count: int
    ledger_entries: list[ParsedLedgerEntry]
    bills: list[ParsedBill]
    skipped_or_unknown_pages: list[int]


def _parse_dd_mm_yyyy(raw: str) -> date | None:
    cleaned = raw.strip().replace("/", "-")
    try:
        return datetime.strptime(cleaned, "%d-%m-%Y").date()
    except ValueError:
        return None


def _classify_page(text: str) -> str:
    stripped = text.strip()
    if len(stripped) < 30:
        return "scanned_or_unknown"
    upper = stripped.upper()
    has_est_header = bool(_EST_NO_RE.search(stripped) or _CR_NOTE_NO_RE.search(stripped))
    is_ledger = (
        "ACCOUNT LEDGER" in upper
        or ("PREVIOUS BAL" in upper and "CURRENT BAL" in upper and not has_est_header)
        or ("LEDGER" in upper and "OPENING BALANCE" in upper and not has_est_header)
    )
    if is_ledger:
        return "ledger"
    if has_est_header:
        return "bill"
    if (
        "GRAND TOTAL" in upper
        or "ROUNDED OFF" in upper
        or "FREIGHT & FORWARDING" in upper
        or "TRANSPORTATION" in upper
        or "TRANSPORT CHARGE" in upper
        or any(_ITEM_LINE_RE.match(ln) or _CR_ITEM_LINE_RE.match(ln) for ln in stripped.splitlines())
    ):
        return "continuation"
    return "scanned_or_unknown"


def _extract_ledger_entries(page_num: int, text: str) -> list[ParsedLedgerEntry]:
    entries: list[ParsedLedgerEntry] = []
    for line in text.splitlines():
        upper = line.upper()
        if "PREVIOUS BAL" in upper or "CURRENT BAL" in upper or "OPENING BAL" in upper or "CLOSING BAL" in upper:
            continue
        m = _LEDGER_ROW_RE.search(line)
        if m:
            raw_d = m.group(1) or m.group(4)
            raw_no = m.group(2) or m.group(5)
            raw_amt = m.group(3) or m.group(6)
            d = _parse_dd_mm_yyyy(raw_d)
            bill_no = raw_no.strip()
            amt = parse_indian_decimal(raw_amt)
            if amt is not None:
                entries.append(
                    ParsedLedgerEntry(
                        page_number=page_num,
                        bill_number=bill_no,
                        bill_date=d,
                        amount=quantize_money(amt),
                        raw_line=line.strip(),
                    )
                )
    return entries


def _extract_customer_details(lines: list[str]) -> tuple[str, str, str]:
    name = ""
    address_parts: list[str] = []
    mobile = ""
    in_customer = False
    for line in lines:
        s = line.strip()
        if not s:
            continue
        upper = s.upper()
        if "CUSTOMER DETAILS" in upper or "PARTY DETAILS" in upper:
            in_customer = True
            after = re.sub(r"(?:Customer|Party)\s*Details\s*[:\-]?", "", s, flags=re.IGNORECASE)
            after = _EST_NO_RE.sub("", after)
            after = _CR_NOTE_NO_RE.sub("", after)
            after = _CR_NOTE_DATE_RE.sub("", after)
            after = _ORG_INV_RE.sub("", after).strip()
            if after:
                if not name:
                    name = after
                else:
                    address_parts.append(after)
            continue
        if in_customer:
            if any(k in upper for k in ("S.N.", "SR.", "DESCRIPTION", "QTY")):
                break
            cleaned = _EST_NO_RE.sub("", s)
            cleaned = _CR_NOTE_NO_RE.sub("", cleaned)
            cleaned = _DATED_RE.sub("", cleaned)
            cleaned = _CR_NOTE_DATE_RE.sub("", cleaned)
            cleaned = _ORG_INV_RE.sub("", cleaned).strip()
            if not cleaned or re.match(r"^GSTIN\s*/?\s*UIN\s*[:\-]?$", cleaned, re.IGNORECASE):
                continue
            mob_m = _MOBILE_RE.search(cleaned)
            if mob_m:
                mobile = mob_m.group(1)
                cleaned_addr = _MOBILE_RE.sub("", cleaned).strip(" ,:-")
                if cleaned_addr:
                    address_parts.append(cleaned_addr)
            elif not name:
                name = cleaned
            else:
                address_parts.append(cleaned)
    return name, ", ".join(address_parts), mobile


def _extract_lines_and_footer(text: str, bill: ParsedBill) -> None:
    raw_lines = text.splitlines()
    in_items = False
    last_line: ParsedLine | None = None
    for raw in raw_lines:
        s = raw.strip()
        if not s:
            continue
        upper = s.upper()
        if "DESCRIPTION" in upper and ("QTY" in upper or "PRICE" in upper or "AMOUNT" in upper):
            in_items = True
            continue
        if any(
            k in upper
            for k in (
                "ADD : FREIGHT",
                "ADD: FREIGHT",
                "ADD : TRANSPORTATION",
                "ADD: TRANSPORTATION",
                "ADD : TRANSPORT",
                "ADD: TRANSPORT",
                "CGST",
                "SGST",
                "ROUNDED OFF",
                "GRAND TOTAL",
                "PREVIOUS BAL",
                "CURRENT BAL",
                "TAX RATE",
                "TAXABLE AMT",
            )
        ):
            in_items = False

        m = _ITEM_LINE_RE.match(s)
        cr_m = None if m else _CR_ITEM_LINE_RE.match(s)
        if m or cr_m:
            in_items = True
            if m:
                serial = int(m.group(1))
                desc = m.group(2).strip()
                qty = parse_indian_decimal(m.group(3)) or Decimal("0")
                unit = (m.group(4) or "Pcs.").strip()
                price = parse_indian_decimal(m.group(5)) or Decimal("0.00")
                disc = parse_indian_decimal(m.group(6)) or Decimal("0.00")
                amt = parse_indian_decimal(m.group(7)) or Decimal("0.00")
            else:
                assert cr_m is not None
                serial = int(cr_m.group(1))
                desc = cr_m.group(2).strip()
                qty = parse_indian_decimal(cr_m.group(3)) or Decimal("0")
                unit = (cr_m.group(4) or "Pcs.").strip()
                disc = parse_indian_decimal(cr_m.group(6)) or Decimal("0.00")
                price = parse_indian_decimal(cr_m.group(7)) or Decimal("0.00")
                amt = parse_indian_decimal(cr_m.group(8)) or Decimal("0.00")
            if _TRANSPORT_LINE_RE.match(desc):
                bill.freight_charged = quantize_money(bill.freight_charged + quantize_money(amt))
                last_line = None
                continue
            tags = auto_tag_description(desc)
            parsed_line = ParsedLine(
                serial_no=serial,
                raw_description=desc,
                quantity=qty,
                unit=unit,
                selling_price=quantize_money(price),
                discount=quantize_money(disc),
                line_amount=quantize_money(amt),
                is_truncated=is_truncated_description(desc),
                category=tags.category,
                brand=tags.brand,
                thickness=tags.thickness,
                size=tags.size,
            )
            bill.lines.append(parsed_line)
            last_line = parsed_line
        elif in_items and last_line is not None:
            if not re.search(r"\d+\.\d{2}\s*$", s):
                last_line.raw_description = f"{last_line.raw_description} {s}".strip()
                last_line.is_truncated = is_truncated_description(last_line.raw_description)
                tags = auto_tag_description(last_line.raw_description)
                last_line.category = tags.category
                last_line.brand = tags.brand
                last_line.thickness = tags.thickness
                last_line.size = tags.size
            else:
                bill.parse_warnings.append(f"Unparsed item row on page {bill.source_pages[-1]}: {s}")

    non_item_text = "\n".join(
        ln for ln in raw_lines if not (_ITEM_LINE_RE.match(ln.strip()) or _CR_ITEM_LINE_RE.match(ln.strip()))
    )
    for f_m in _FREIGHT_RE.finditer(non_item_text):
        val = parse_indian_decimal(f_m.group(1))
        if val is not None:
            bill.freight_charged = quantize_money(bill.freight_charged + quantize_money(val))

    cgst_m = _CGST_RE.search(text)
    if cgst_m:
        val = parse_indian_decimal(cgst_m.group(1))
        if val is not None:
            bill.cgst_amount = quantize_money(val)

    sgst_m = _SGST_RE.search(text)
    if sgst_m:
        val = parse_indian_decimal(sgst_m.group(1))
        if val is not None:
            bill.sgst_amount = quantize_money(val)

    ra_m = _ROUND_ADD_RE.search(text)
    if ra_m:
        val = parse_indian_decimal(ra_m.group(1))
        if val is not None:
            bill.round_off = quantize_money(abs(val))

    rl_m = _ROUND_LESS_RE.search(text)
    if rl_m:
        val = parse_indian_decimal(rl_m.group(1))
        if val is not None:
            bill.round_off = quantize_money(-abs(val))

    gt_m = _GRAND_TOTAL_RE.search(text) or _GRAND_TOTAL_FALLBACK_RE.search(text)
    if gt_m:
        val = parse_indian_decimal(gt_m.group(1))
        if val is not None:
            bill.grand_total = quantize_money(val)

    aw_m = _AMOUNT_WORDS_RE.search(text)
    if aw_m:
        bill.amount_in_words = re.sub(r"\s+", " ", aw_m.group(0)).strip()

    for line in raw_lines:
        upper = line.upper()
        if "TOTAL" in upper or "QTY" in upper or ("PCS" in upper and "SQ" in upper):
            matches = _DUAL_QTY_RE.findall(line)
            if matches:
                bill.qty_summary = [{"qty": q, "unit": u.strip()} for q, u in matches]

    bill.goods_total = quantize_money(sum((ln.line_amount for ln in bill.lines), Decimal("0.00")))


def parse_pdf_file(pdf_path: Path) -> ParsedPdfResult:
    """Extract ledger entries and bills from a digital PDF using pdfplumber."""
    ledger_entries: list[ParsedLedgerEntry] = []
    bills: list[ParsedBill] = []
    skipped_or_unknown_pages: list[int] = []

    with pdfplumber.open(str(pdf_path)) as pdf:
        page_count = len(pdf.pages)
        current_bill: ParsedBill | None = None

        for idx, page in enumerate(pdf.pages, start=1):
            text = page.extract_text(layout=True) or ""
            if not text.strip():
                text = page.extract_text() or ""

            page_type = _classify_page(text)

            if page_type == "ledger":
                current_bill = None
                ledger_entries.extend(_extract_ledger_entries(idx, text))
                continue

            if page_type == "bill":
                est_m = _EST_NO_RE.search(text) or _CR_NOTE_NO_RE.search(text)
                dated_m = _DATED_RE.search(text) or _CR_NOTE_DATE_RE.search(text)
                bill_no = est_m.group(1).strip() if est_m else f"UNKNOWN-P{idx}"
                bill_date = _parse_dd_mm_yyyy(dated_m.group(1)) if dated_m else None
                fy = financial_year_for_date(bill_date) if bill_date else "Unknown"
                cust_name, cust_addr, cust_mob = _extract_customer_details(text.splitlines())

                current_bill = ParsedBill(
                    bill_number=bill_no,
                    bill_date=bill_date,
                    financial_year=fy,
                    customer_name=cust_name,
                    customer_address=cust_addr,
                    customer_mobile=cust_mob,
                    source_pages=[idx],
                )
                if not est_m:
                    current_bill.parse_warnings.append("Missing EST. No.")
                if not bill_date:
                    current_bill.parse_warnings.append("Missing or invalid bill date")
                _extract_lines_and_footer(text, current_bill)
                bills.append(current_bill)
                continue

            if page_type == "continuation" and current_bill is not None:
                current_bill.source_pages.append(idx)
                _extract_lines_and_footer(text, current_bill)
                continue

            skipped_or_unknown_pages.append(idx)
            current_bill = None
            bills.append(
                ParsedBill(
                    bill_number=f"REVIEW-P{idx}",
                    bill_date=None,
                    financial_year="Unknown",
                    customer_name="",
                    customer_address="",
                    customer_mobile="",
                    source_pages=[idx],
                    is_scanned_or_unknown=True,
                    parse_warnings=[
                        f"Page {idx} appears to be scanned or an unknown layout - manual entry required"
                    ],
                )
            )

    return ParsedPdfResult(
        page_count=page_count,
        ledger_entries=ledger_entries,
        bills=bills,
        skipped_or_unknown_pages=skipped_or_unknown_pages,
    )


def compute_file_sha256(file_bytes: bytes) -> str:
    return hashlib.sha256(file_bytes).hexdigest()
