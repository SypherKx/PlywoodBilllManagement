import re
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

TWO_PLACES = Decimal("0.01")


def parse_indian_decimal(raw: str | int | float | Decimal | None) -> Decimal | None:
    """Parse Indian-formatted numbers like '1,00,000.00', '+0.20', '-0.08' into Decimal."""
    if raw is None:
        return None
    if isinstance(raw, Decimal):
        return raw
    if isinstance(raw, int):
        return Decimal(raw)
    if isinstance(raw, float):
        return Decimal(str(raw))

    cleaned = raw.strip()
    if not cleaned:
        return None
    cleaned = cleaned.replace(",", "").replace("₹", "").replace("Rs.", "").replace("Rs", "").strip()
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1].strip()
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def quantize_money(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def format_indian_currency(value: Decimal | None) -> str:
    """Format Decimal in Indian numbering style, e.g. 1,00,000.00."""
    if value is None:
        return ""
    q = quantize_money(value)
    sign = "-" if q < 0 else ""
    q = abs(q)
    int_part, dec_part = f"{q:.2f}".split(".")
    if len(int_part) <= 3:
        return f"{sign}{int_part}.{dec_part}"
    last_three = int_part[-3:]
    rest = int_part[:-3]
    groups = []
    while len(rest) > 2:
        groups.append(rest[-2:])
        rest = rest[:-2]
    if rest:
        groups.append(rest)
    groups.reverse()
    return f"{sign}{','.join(groups)},{last_three}.{dec_part}"


def financial_year_for_date(d: date) -> str:
    """Indian financial year runs April 1 to March 31 (e.g. 2026-27)."""
    if d.month >= 4:
        start_year = d.year
    else:
        start_year = d.year - 1
    end_short = str((start_year + 1) % 100).zfill(2)
    return f"{start_year}-{end_short}"


_WORDS_MAP: dict[str, int] = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fourty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}

_SCALES: dict[str, int] = {
    "hundred": 100,
    "thousand": 1000,
    "lakh": 100000,
    "lac": 100000,
    "lakhs": 100000,
    "lacs": 100000,
    "crore": 10000000,
    "crores": 10000000,
}


def _words_to_int(tokens: list[str]) -> int | None:
    if not tokens:
        return None
    total = 0
    current = 0
    matched_any = False
    for tok in tokens:
        if tok in _WORDS_MAP:
            current += _WORDS_MAP[tok]
            matched_any = True
        elif tok == "hundred":
            current = (current if current else 1) * 100
            matched_any = True
        elif tok in _SCALES:
            scale = _SCALES[tok]
            total += (current if current else 1) * scale
            current = 0
            matched_any = True
        elif tok in {"and", "rupee", "rupees", "only", "inr", "rs"}:
            continue
        else:
            return None
    if not matched_any:
        return None
    return total + current


def parse_amount_in_words(text: str | None) -> Decimal | None:
    """Parse Indian English amount-in-words like 'Rupees Forty Two Thousand Four Hundred Ninety Two Only'."""
    if not text:
        return None
    normalized = re.sub(r"[^a-zA-Z\s]", " ", text.lower())
    tokens = [t for t in normalized.split() if t]
    if not tokens:
        return None

    paise_val = 0
    rupee_tokens = tokens
    for kw in ("paise", "paisa"):
        if kw in tokens:
            idx = tokens.index(kw)
            rupee_tokens = tokens[:idx]
            if idx + 1 < len(tokens):
                after = [t for t in tokens[idx + 1 :] if t != "only"]
                p = _words_to_int(after)
                if p is not None:
                    paise_val = p
            break

    rupees_val = _words_to_int(rupee_tokens)
    if rupees_val is None:
        return None
    return quantize_money(Decimal(rupees_val) + (Decimal(paise_val) / Decimal(100)))
