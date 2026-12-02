from decimal import Decimal
from io import BytesIO

from django.conf import settings
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from bills.models import Bill
from bills.services.indian_numbers import format_indian_currency, quantize_money
from bills.services.profit import compute_bill_profit

PRIMARY_GREEN = colors.HexColor("#008254")
FOREST_GREEN = colors.HexColor("#00482F")
MINT_BG = colors.HexColor("#EFFCF8")
ALT_ROW_BG = colors.HexColor("#F7F7F7")
BORDER_GRAY = colors.HexColor("#D8D9DA")
LOSS_RED = colors.HexColor("#DE2828")


def _fmt_rs(amount: Decimal | None) -> str:
    if amount is None:
        return "Pending"
    return format_indian_currency(amount).replace("₹", "Rs.")


def _table_style(align_right_cols: list[int] | None = None) -> TableStyle:
    cmds = [
        ("BACKGROUND", (0, 0), (-1, 0), FOREST_GREEN),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 8.5),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 6),
        ("TOPPADDING", (0, 0), (-1, 0), 6),
        ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 1), (-1, -1), 8),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, ALT_ROW_BG]),
        ("GRID", (0, 0), (-1, -1), 0.4, BORDER_GRAY),
        ("TOPPADDING", (0, 1), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 1), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
    ]
    for col in (align_right_cols or []):
        cmds.append(("ALIGN", (col, 0), (col, -1), "RIGHT"))
    return TableStyle(cmds)


def generate_pdf_report(
    bills: list[Bill],
    title_label: str,
    showroom_name: str = "Plywood Center",
    period: str = "day",
    person_info: dict | None = None,
) -> bytes:
    """
    Generate a clean, client-friendly A4 PDF business report with:
    1. Executive Summary (Total SP, Total CP, Net Profit, Margin %)
    2. Day-wise Breakdown (for Weekly / Monthly / Search reports)
    3. Category-wise Sales & Profit
    4. Product-wise Sales Summary
    5. Bill-wise Breakdown
    """
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=f"{showroom_name} - {title_label}",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ReportTitle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=16,
        textColor=FOREST_GREEN,
        spaceAfter=2,
    )
    sub_style = ParagraphStyle(
        "ReportSub",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        textColor=colors.HexColor("#3D4045"),
        spaceAfter=10,
    )
    sec_style = ParagraphStyle(
        "SectionTitle",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=11,
        textColor=FOREST_GREEN,
        spaceBefore=10,
        spaceAfter=5,
    )
    cell_style = ParagraphStyle(
        "CellText",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8,
        leading=10,
        textColor=colors.HexColor("#1F2937"),
    )

    # Aggregate data from bills
    total_sp = Decimal("0.00")
    total_cp = Decimal("0.00")
    total_profit = Decimal("0.00")
    total_goods_profit = Decimal("0.00")
    included_count = 0
    excluded_count = 0

    day_map: dict = {}
    cat_map: dict[str, dict] = {}
    prod_map: dict[tuple[str, str, str], dict] = {}
    bill_rows_data = []

    sale_bills = [b for b in bills if not getattr(b, "is_return", False)]
    return_bills = [b for b in bills if getattr(b, "is_return", False)]

    for bill in sale_bills:
        bp = compute_bill_profit(bill)
        lines = list(bill.lines.all())

        d_key = bill.batch.upload_date if bill.batch_id else bill.bill_date
        d_entry = day_map.setdefault(
            d_key,
            {
                "date": d_key,
                "label": d_key.strftime("%d-%m-%Y") if d_key else "Unknown",
                "bills": 0,
                "sp": Decimal("0.00"),
                "cp": Decimal("0.00"),
                "profit": Decimal("0.00"),
            },
        )
        d_entry["bills"] += 1

        if bp.is_excluded_from_totals:
            excluded_count += 1
        else:
            included_count += 1
            bill_cp = bp.total_cost or Decimal("0.00")
            bill_profit = bp.net_profit or Decimal("0.00")
            total_sp += bp.goods_sales
            total_cp += bill_cp
            total_goods_profit += bp.goods_profit or Decimal("0.00")
            total_profit += bill_profit

            d_entry["sp"] += bp.goods_sales
            d_entry["cp"] += bill_cp
            d_entry["profit"] += bill_profit

            for ln in lines:
                lp = bp.line_map[ln.id]
                cat = ln.category or "Unknown"
                c_ent = cat_map.setdefault(
                    cat,
                    {"category": cat, "sp": Decimal("0.00"), "cp": Decimal("0.00"), "profit": Decimal("0.00")},
                )
                c_ent["sp"] += ln.line_amount
                c_ent["cp"] += lp.line_cost or Decimal("0.00")
                c_ent["profit"] += lp.line_profit or Decimal("0.00")

                p_key = (ln.raw_description, cat, ln.unit or "Pcs.")
                p_ent = prod_map.setdefault(
                    p_key,
                    {
                        "name": ln.raw_description,
                        "category": cat,
                        "unit": ln.unit or "Pcs.",
                        "qty": Decimal("0.00"),
                        "sp": Decimal("0.00"),
                        "cp": Decimal("0.00"),
                        "profit": Decimal("0.00"),
                    },
                )
                p_ent["qty"] += ln.quantity
                p_ent["sp"] += ln.line_amount
                p_ent["cp"] += lp.line_cost or Decimal("0.00")
                p_ent["profit"] += lp.line_profit or Decimal("0.00")

        bill_rows_data.append(
            [
                f"EST #{bill.bill_number}",
                bill.bill_date.strftime("%d-%m-%Y") if bill.bill_date else "-",
                Paragraph(bill.customer_name or "-", cell_style),
                _fmt_rs(bp.goods_sales),
                _fmt_rs(bp.total_cost),
                _fmt_rs(bp.net_profit),
                "Final" if not bp.is_excluded_from_totals else (bp.exclusion_reason or "Pending"),
            ]
        )

    margin_pct = (
        quantize_money((total_goods_profit / total_sp) * Decimal("100"))
        if total_sp > Decimal("0.00")
        else Decimal("0.00")
    )

    elements = []
    logo_path = settings.BASE_DIR / "static" / "bills" / "logo.png"
    if logo_path.exists():
        logo_img = Image(str(logo_path), width=52 * mm, height=20 * mm, kind="proportional")
        logo_img.hAlign = "LEFT"
        elements.append(logo_img)
        elements.append(Spacer(1, 3 * mm))

    elements.extend(
        [
            Paragraph("Sales &amp; Profit Report", title_style),
            Paragraph(
                f"<b>Report:</b> {title_label} &nbsp;|&nbsp; <b>Finalized Bills:</b> {included_count} "
                f"&nbsp;|&nbsp; <b>Pending/Excluded:</b> {excluded_count}",
                sub_style,
            ),
        ]
    )

    if person_info:
        elements.append(
            Paragraph(
                f"<b>Customer:</b> {person_info.get('name', '-')} &nbsp;|&nbsp; "
                f"<b>Source PDF:</b> {person_info.get('source_file', '-')}",
                sub_style,
            )
        )

    # 1. Executive Summary
    elements.append(Paragraph("1. Executive Summary", sec_style))
    summary_table = Table(
        [
            ["Total Selling Price (SP)", "Total Cost Price (CP)", "Net Profit", "Margin (%)"],
            [_fmt_rs(total_sp), _fmt_rs(total_cp), _fmt_rs(total_profit), f"{margin_pct}%"],
        ],
        colWidths=[46 * mm, 46 * mm, 46 * mm, 44 * mm],
    )
    summary_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), MINT_BG),
                ("TEXTCOLOR", (0, 0), (-1, 0), FOREST_GREEN),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, 0), 8.5),
                ("FONTNAME", (0, 1), (-1, 1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 1), (-1, 1), 11),
                ("TEXTCOLOR", (2, 1), (2, 1), LOSS_RED if total_profit < 0 else PRIMARY_GREEN),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("GRID", (0, 0), (-1, -1), 0.6, PRIMARY_GREEN),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elements.append(summary_table)
    elements.append(Spacer(1, 6))

    # 2. Day-by-Day Summary (especially useful for Weekly / Monthly / Search reports)
    if len(day_map) > 1 or period in ("week", "month"):
        elements.append(Paragraph("2. Day-by-Day Summary (Upload Date)", sec_style))
        day_rows = [["Upload Date", "Bills", "Total SP", "Total CP", "Net Profit"]]
        for d_ent in sorted(day_map.values(), key=lambda x: (x["date"] is None, x["date"] or "")):
            day_rows.append(
                [
                    d_ent["label"],
                    str(d_ent["bills"]),
                    _fmt_rs(d_ent["sp"]),
                    _fmt_rs(d_ent["cp"]),
                    _fmt_rs(d_ent["profit"]),
                ]
            )
        t_day = Table(day_rows, colWidths=[38 * mm, 20 * mm, 42 * mm, 41 * mm, 41 * mm], repeatRows=1)
        t_day.setStyle(_table_style([1, 2, 3, 4]))
        elements.append(t_day)
        elements.append(Spacer(1, 6))

    # 3. Category-wise Summary
    if cat_map:
        elements.append(Paragraph("Category-wise Sales &amp; Profit", sec_style))
        cat_rows = [["Category", "Total SP", "Total CP", "Net Profit"]]
        for c_ent in sorted(cat_map.values(), key=lambda x: x["sp"], reverse=True):
            cat_rows.append(
                [
                    c_ent["category"],
                    _fmt_rs(c_ent["sp"]),
                    _fmt_rs(c_ent["cp"]),
                    _fmt_rs(c_ent["profit"]),
                ]
            )
        t_cat = Table(cat_rows, colWidths=[56 * mm, 42 * mm, 42 * mm, 42 * mm], repeatRows=1)
        t_cat.setStyle(_table_style([1, 2, 3]))
        elements.append(t_cat)
        elements.append(Spacer(1, 6))

    # 4. Product-wise Sales Summary
    if prod_map:
        elements.append(Paragraph("Product-wise Sales &amp; Profit", sec_style))
        prod_rows = [["Product", "Category", "Qty", "Total SP", "Total CP", "Profit"]]
        for p_ent in sorted(prod_map.values(), key=lambda x: x["sp"], reverse=True):
            prod_rows.append(
                [
                    Paragraph(p_ent["name"], cell_style),
                    p_ent["category"],
                    f"{p_ent['qty']:.2f} {p_ent['unit']}",
                    _fmt_rs(p_ent["sp"]),
                    _fmt_rs(p_ent["cp"]),
                    _fmt_rs(p_ent["profit"]),
                ]
            )
        t_prod = Table(
            prod_rows,
            colWidths=[58 * mm, 24 * mm, 22 * mm, 26 * mm, 26 * mm, 26 * mm],
            repeatRows=1,
        )
        t_prod.setStyle(_table_style([2, 3, 4, 5]))
        elements.append(t_prod)
        elements.append(Spacer(1, 6))

    # 5. Bill-wise Breakdown
    if bill_rows_data:
        elements.append(Paragraph("Bill-wise Breakdown", sec_style))
        b_rows = [["Bill No.", "Date", "Customer", "Total SP", "Total CP", "Net Profit", "Status"]] + bill_rows_data
        t_bills = Table(
            b_rows,
            colWidths=[22 * mm, 21 * mm, 45 * mm, 24 * mm, 24 * mm, 24 * mm, 22 * mm],
            repeatRows=1,
        )
        t_bills.setStyle(_table_style([3, 4, 5]))
        elements.append(t_bills)

    # 6. Returns Summary (deducted at the end)
    if return_bills:
        ret_sales = Decimal("0.00")
        ret_cost = Decimal("0.00")
        ret_profit = Decimal("0.00")
        ret_rows = [["Return Bill No.", "Date", "Customer", "Return SP", "Return CP", "Profit Deducted", "Status"]]
        for rb in return_bills:
            rbp = compute_bill_profit(rb)
            if not rbp.is_excluded_from_totals:
                ret_sales += rbp.goods_sales
                ret_cost += rbp.total_cost or Decimal("0.00")
                ret_profit += rbp.net_profit or Decimal("0.00")
            ret_rows.append(
                [
                    rb.bill_number,
                    rb.bill_date.strftime("%d-%m-%Y") if rb.bill_date else "-",
                    Paragraph(rb.customer_name or "-", cell_style),
                    _fmt_rs(rbp.goods_sales),
                    _fmt_rs(rbp.total_cost),
                    _fmt_rs(-rbp.net_profit) if rbp.net_profit is not None else "Pending",
                    "Deducted" if not rbp.is_excluded_from_totals else (rbp.exclusion_reason or "Pending"),
                ]
            )
        net_after_returns = quantize_money(total_profit - ret_profit)
        elements.append(Spacer(1, 8))
        elements.append(Paragraph("Returns Summary", sec_style))
        t_ret = Table(
            ret_rows,
            colWidths=[22 * mm, 21 * mm, 45 * mm, 24 * mm, 24 * mm, 24 * mm, 22 * mm],
            repeatRows=1,
        )
        t_ret.setStyle(_table_style([3, 4, 5]))
        elements.append(t_ret)
        elements.append(Spacer(1, 4))
        t_net = Table(
            [
                ["Sales Net Profit", "Returns Deducted", "Final Net Profit (After Returns)"],
                [_fmt_rs(total_profit), f"- {_fmt_rs(ret_profit)}", _fmt_rs(net_after_returns)],
            ],
            colWidths=[60 * mm, 60 * mm, 62 * mm],
        )
        t_net.setStyle(_table_style([0, 1, 2]))
        elements.append(t_net)

    doc.build(elements)
    return buf.getvalue()
