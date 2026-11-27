from dataclasses import dataclass
from decimal import Decimal

from bills.models import Bill
from bills.services.indian_numbers import quantize_money


@dataclass
class LineProfitResult:
    line_id: int
    line_cost: Decimal | None
    line_profit: Decimal | None
    is_pending: bool
    is_loss: bool
    cp_higher_than_sp: bool


@dataclass
class BillProfitResult:
    bill_id: int
    goods_sales: Decimal
    total_cost: Decimal | None
    goods_profit: Decimal | None
    margin_pct: Decimal | None
    freight_charged: Decimal
    actual_freight_cost: Decimal | None
    freight_profit: Decimal | None
    freight_status_note: str | None
    round_off: Decimal
    net_profit: Decimal | None
    is_pending: bool
    pending_line_count: int
    is_excluded_from_totals: bool
    exclusion_reason: str | None
    has_loss: bool
    line_results: list[LineProfitResult]
    line_map: dict[int, LineProfitResult]


def compute_bill_profit(bill: Bill) -> BillProfitResult:
    """Compute all profit figures using Decimal arithmetic. Backend is the single source of truth."""
    line_results: list[LineProfitResult] = []
    line_map: dict[int, LineProfitResult] = {}
    goods_sales = Decimal("0.00")
    total_cost = Decimal("0.00")
    goods_profit = Decimal("0.00")
    pending_line_count = 0
    has_loss = False

    lines = list(bill.lines.all())
    for line in lines:
        goods_sales += line.line_amount
        if line.cost_price_per_unit is None:
            pending_line_count += 1
            res = LineProfitResult(
                line_id=line.id,
                line_cost=None,
                line_profit=None,
                is_pending=True,
                is_loss=False,
                cp_higher_than_sp=False,
            )
        else:
            line_cost = quantize_money(line.cost_price_per_unit * line.quantity)
            line_profit = quantize_money(line.line_amount - line_cost)
            cp_higher = line.cost_price_per_unit > line.selling_price
            is_loss = line_profit < Decimal("0.00")
            if is_loss or cp_higher:
                has_loss = True
            total_cost += line_cost
            goods_profit += line_profit
            res = LineProfitResult(
                line_id=line.id,
                line_cost=line_cost,
                line_profit=line_profit,
                is_pending=False,
                is_loss=is_loss,
                cp_higher_than_sp=cp_higher,
            )
        line_results.append(res)
        line_map[line.id] = res

    goods_sales = quantize_money(goods_sales)
    is_pending = pending_line_count > 0 or len(lines) == 0

    freight_charged = quantize_money(bill.freight_charged)
    actual_freight_cost = (
        quantize_money(bill.actual_freight_cost) if bill.actual_freight_cost is not None else None
    )
    round_off = quantize_money(bill.round_off)

    freight_profit: Decimal | None = None
    freight_status_note: str | None = None
    freight_term = Decimal("0.00")

    if freight_charged > Decimal("0.00"):
        if actual_freight_cost is None:
            freight_status_note = "Freight cost not entered"
        else:
            freight_profit = quantize_money(freight_charged - actual_freight_cost)
            freight_term = freight_profit
            if freight_profit < Decimal("0.00"):
                has_loss = True

    if is_pending:
        computed_total_cost = None
        computed_goods_profit = None
        margin_pct = None
        net_profit = None
    else:
        computed_total_cost = quantize_money(total_cost)
        computed_goods_profit = quantize_money(goods_profit)
        if goods_sales > Decimal("0.00"):
            margin_pct = quantize_money((computed_goods_profit / goods_sales) * Decimal("100"))
        else:
            margin_pct = Decimal("0.00")
        net_profit = quantize_money(computed_goods_profit + round_off + freight_term)
        if net_profit < Decimal("0.00"):
            has_loss = True

    is_excluded = (bill.status != "Verified") or is_pending or bill.is_duplicate_conflict or (not bill.is_active)
    exclusion_reason = None
    if not bill.is_active:
        exclusion_reason = "Inactive duplicate"
    elif bill.is_duplicate_conflict:
        exclusion_reason = "Duplicate bill conflict"
    elif bill.status != "Verified":
        exclusion_reason = "Needs Review"
    elif is_pending:
        exclusion_reason = f"Pending cost ({pending_line_count} item{'s' if pending_line_count != 1 else ''})"

    return BillProfitResult(
        bill_id=bill.id,
        goods_sales=goods_sales,
        total_cost=computed_total_cost,
        goods_profit=computed_goods_profit,
        margin_pct=margin_pct,
        freight_charged=freight_charged,
        actual_freight_cost=actual_freight_cost,
        freight_profit=freight_profit,
        freight_status_note=freight_status_note,
        round_off=round_off,
        net_profit=net_profit,
        is_pending=is_pending,
        pending_line_count=pending_line_count,
        is_excluded_from_totals=is_excluded,
        exclusion_reason=exclusion_reason,
        has_loss=has_loss,
        line_results=line_results,
        line_map=line_map,
    )
