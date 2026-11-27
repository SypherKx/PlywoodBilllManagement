from decimal import Decimal
from django import template

from bills.services.indian_numbers import format_indian_currency

register = template.Library()


@register.filter
def inr(value):
    if value is None or value == "":
        return "—"
    if not isinstance(value, Decimal):
        try:
            value = Decimal(str(value))
        except Exception:
            return str(value)
    formatted = format_indian_currency(value)
    if formatted.startswith("-"):
        return f"-₹ {formatted[1:]}"
    return f"₹ {formatted}"


@register.filter
def inr_plain(value):
    if value is None or value == "":
        return ""
    if not isinstance(value, Decimal):
        try:
            value = Decimal(str(value))
        except Exception:
            return str(value)
    return format_indian_currency(value)


@register.filter
def get_item(mapping, key):
    if mapping is None:
        return None
    return mapping.get(key)
