from datetime import date
from decimal import Decimal

from bills.services.categorizer import auto_tag_description, is_truncated_description, token_similarity
from bills.services.indian_numbers import (
    financial_year_for_date,
    format_indian_currency,
    parse_amount_in_words,
    parse_indian_decimal,
)


def test_indian_number_parsing_and_formatting():
    assert parse_indian_decimal("1,00,000.00") == Decimal("100000.00")
    assert parse_indian_decimal("-0.08") == Decimal("-0.08")
    assert parse_indian_decimal("+0.20") == Decimal("0.20")
    assert format_indian_currency(Decimal("100000.00")) == "1,00,000.00"
    assert format_indian_currency(Decimal("51657.00")) == "51,657.00"


def test_amount_in_words_indian():
    assert parse_amount_in_words("Rupees Five Thousand Six Hundred Ninety Seven Only") == Decimal("5697.00")
    assert parse_amount_in_words("Rupees Forty Two Thousand Four Hundred Ninety Two Only") == Decimal("42492.00")
    assert parse_amount_in_words("Rupees Three Thousand Four Hundred Sixty Eight Only") == Decimal("3468.00")
    assert parse_amount_in_words("Rupees One Lakh Twenty Five Thousand Only") == Decimal("125000.00")


def test_financial_year_april_to_march():
    assert financial_year_for_date(date(2026, 10, 10)) == "2026-27"
    assert financial_year_for_date(date(2027, 3, 31)) == "2026-27"
    assert financial_year_for_date(date(2027, 4, 1)) == "2027-28"


def test_truncated_and_alias_matching():
    assert is_truncated_description("ASUTIN GOLD F/DOOR 30 MM (2.29 X 0") is True
    assert is_truncated_description("GREENPLY-HDHMR-PLAIN-3MM") is False

    sim = token_similarity("GREENPLY-HDHMR-PLAIN-3MM", "3 MM HDHMR (GREENPLY)")
    assert sim >= 0.65

    tags = auto_tag_description("GREENPLY-HDHMR-PLAIN-3MM")
    assert tags.category == "HDHMR"
    assert tags.brand == "Greenply"
    assert tags.thickness == "3 MM"
    assert tags.size == "Unknown"
