from io import BytesIO
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from bills.models import Bill
from bills.services.profit import compute_bill_profit

HEADER_FILL = PatternFill(start_color="008254", end_color="008254", fill_type="solid")
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
TITLE_FILL = PatternFill(start_color="00482F", end_color="00482F", fill_type="solid")
TITLE_FONT = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
SUBTITLE_FILL = PatternFill(start_color="EFFCF8", end_color="EFFCF8", fill_type="solid")
ZEBRA_FILL = PatternFill(start_color="F7F7F7", end_color="F7F7F7", fill_type="solid")
TOTAL_FILL = PatternFill(start_color="E3FAF2", end_color="E3FAF2", fill_type="solid")
BOLD_FONT = Font(name="Calibri", size=11, bold=True, color="000000")
RED_FONT = Font(name="Calibri", size=11, bold=True, color="DE2828")
GREEN_FONT = Font(name="Calibri", size=11, bold=True, color="006642")

THIN_SIDE = Side(style="thin", color="D8D9DA")
DARK_SIDE = Side(style="thin", color="00482F")
DOUBLE_SIDE = Side(style="double", color="00482F")
CELL_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)
TOTAL_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=DARK_SIDE, bottom=DOUBLE_SIDE)

INR_FORMAT = '"₹" #,##,##0.00'
QTY_FORMAT = '#,##0.00'
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _safe_excel_text(value: str | None) -> str:
    """Neutralize Excel/CSV formula injection on untrusted text values."""
    text = "" if value is None else str(value)
    if text and text[0] in _FORMULA_PREFIXES:
        return "'" + text
    return text


def _style_header(ws, row_idx: int, col_count: int, left_cols: int = 3) -> None:
    ws.row_dimensions[row_idx].height = 24
    for col in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=col)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.border = CELL_BORDER
        cell.alignment = Alignment(
            horizontal="left" if col <= left_cols else "right",
            vertical="center",
            wrap_text=True,
        )


def _style_data_row(ws, row_idx: int, col_count: int, is_zebra: bool, left_cols: int = 3) -> None:
    ws.row_dimensions[row_idx].height = 20
    for col in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=col)
        cell.border = CELL_BORDER
        if is_zebra:
            cell.fill = ZEBRA_FILL
        if not cell.alignment or cell.alignment.horizontal is None:
            cell.alignment = Alignment(
                horizontal="left" if col <= left_cols else "right",
                vertical="center",
            )


def _auto_fit(ws) -> None:
    for col in ws.columns:
        max_len = 0
        col_letter = get_column_letter(col[0].column)
        for cell in col:
            if cell.row == 1:
                continue
            val = str(cell.value or "")
            if val.startswith("="):
                val = "₹ 1,00,000.00"
            max_len = max(max_len, len(val))
        ws.column_dimensions[col_letter].width = min(max(max_len + 4, 13), 42)


def generate_excel_report(
    bills: list[Bill],
    title_label: str,
    showroom_name: str = "Plywood Showroom",
    person_info: dict | None = None,
) -> bytes:
    """
    Generate an ERP-grade Excel (.xlsx) workbook with live formulas compatible with Google Sheets.
    Sheets: Day Summary, Item Details, Bill Report, Needs Review.
    """
    wb = Workbook()

    # 1. Day Summary
    ws_sum = wb.active
    ws_sum.title = "Day Summary"
    ws_sum.views.sheetView[0].showGridLines = True

    sum_headers = [
        "Date",
        "Bill No.",
        "Customer",
        "Goods Sales",
        "CGST",
        "SGST",
        "Freight Charged",
        "Round-off",
        "Grand Total",
        "Total Cost (CP)",
        "Goods Profit",
        "Freight Cost",
        "Net Profit",
        "Margin %",
        "Status",
    ]
    col_count = len(sum_headers)
    last_col_letter = get_column_letter(col_count)

    # Banner rows
    ws_sum.merge_cells(f"A1:{last_col_letter}1")
    ws_sum["A1"] = f"{showroom_name.upper()} — BILL-WISE PROFIT REPORT"
    ws_sum["A1"].fill = TITLE_FILL
    ws_sum["A1"].font = TITLE_FONT
    ws_sum["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws_sum.row_dimensions[1].height = 28

    meta_parts = [f"Report: {title_label}", f"Generated: {timezone.localdate().strftime('%d-%m-%Y')}"]
    if person_info and person_info.get("name"):
        meta_parts.append(f"Customer: {person_info['name']}")
        if person_info.get("mobile"):
            meta_parts.append(f"Mobile: {person_info['mobile']}")
    ws_sum.merge_cells(f"A2:{last_col_letter}2")
    ws_sum["A2"] = "   |   ".join(meta_parts)
    ws_sum["A2"].fill = SUBTITLE_FILL
    ws_sum["A2"].font = BOLD_FONT
    ws_sum["A2"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws_sum.row_dimensions[2].height = 22

    header_row = 4
    for col_i, h in enumerate(sum_headers, start=1):
        ws_sum.cell(row=header_row, column=col_i, value=h)
    _style_header(ws_sum, header_row, col_count, left_cols=3)
    ws_sum.freeze_panes = f"A{header_row + 1}"

    # 2. Item Details
    ws_items = wb.create_sheet(title="Item Details")
    item_headers = [
        "Bill No.",
        "Product",
        "Category",
        "Qty",
        "Unit",
        "CP per unit",
        "SP per unit",
        "Total CP",
        "Total SP",
        "Profit",
    ]
    for col_i, h in enumerate(item_headers, start=1):
        ws_items.cell(row=1, column=col_i, value=h)
    _style_header(ws_items, 1, len(item_headers), left_cols=3)
    ws_items.freeze_panes = "A2"

    item_row = 2
    sum_row = header_row + 1
    data_start_row = sum_row

    for bill_idx, bill in enumerate(bills):
        p = compute_bill_profit(bill)
        bill_item_start = item_row
        for line in bill.lines.all():
            desc = line.raw_description
            if line.full_size_note:
                desc = f"{desc} [{line.full_size_note}]"
            ws_items.cell(row=item_row, column=1, value=_safe_excel_text(bill.bill_number))
            ws_items.cell(row=item_row, column=2, value=_safe_excel_text(desc))
            ws_items.cell(row=item_row, column=3, value=_safe_excel_text(line.category))
            c_qty = ws_items.cell(row=item_row, column=4, value=float(line.quantity))
            c_qty.number_format = QTY_FORMAT
            ws_items.cell(row=item_row, column=5, value=_safe_excel_text(line.unit))

            cp_cell = ws_items.cell(
                row=item_row,
                column=6,
                value=float(line.cost_price_per_unit) if line.cost_price_per_unit is not None else None,
            )
            sp_cell = ws_items.cell(row=item_row, column=7, value=float(line.selling_price))
            tot_cp_cell = ws_items.cell(
                row=item_row,
                column=8,
                value=f'=IF(ISBLANK(F{item_row}),"",D{item_row}*F{item_row})',
            )
            tot_sp_cell = ws_items.cell(row=item_row, column=9, value=float(line.line_amount))
            prof_cell = ws_items.cell(
                row=item_row,
                column=10,
                value=f'=IF(ISBLANK(F{item_row}),"Pending",I{item_row}-H{item_row})',
            )

            _style_data_row(ws_items, item_row, len(item_headers), is_zebra=(item_row % 2 == 1), left_cols=3)
            for c in (cp_cell, sp_cell, tot_cp_cell, tot_sp_cell, prof_cell):
                c.number_format = INR_FORMAT
            if p.line_map.get(line.id) and p.line_map[line.id].is_loss:
                prof_cell.font = RED_FONT
            elif p.line_map.get(line.id) and not p.line_map[line.id].is_pending:
                prof_cell.font = GREEN_FONT
            item_row += 1
        bill_item_end = item_row - 1

        status_label = "Final" if not p.is_excluded_from_totals else (p.exclusion_reason or "Pending")
        ws_sum.cell(
            row=sum_row,
            column=1,
            value=bill.bill_date.strftime("%d-%m-%Y") if bill.bill_date else "Unknown",
        )
        ws_sum.cell(row=sum_row, column=2, value=_safe_excel_text(bill.bill_number))
        ws_sum.cell(row=sum_row, column=3, value=_safe_excel_text(bill.customer_name or "-"))

        if bill_item_end >= bill_item_start:
            sales_formula = f"=SUM('Item Details'!I{bill_item_start}:I{bill_item_end})"
            cost_formula = (
                f'=IF(COUNTBLANK(\'Item Details\'!F{bill_item_start}:F{bill_item_end})>0,"",'
                f"SUM('Item Details'!H{bill_item_start}:H{bill_item_end}))"
            )
        else:
            sales_formula = float(bill.goods_total)
            cost_formula = ""

        c_sales = ws_sum.cell(row=sum_row, column=4, value=sales_formula)
        c_cgst = ws_sum.cell(row=sum_row, column=5, value=float(bill.cgst_amount))
        c_sgst = ws_sum.cell(row=sum_row, column=6, value=float(bill.sgst_amount))
        c_fc = ws_sum.cell(row=sum_row, column=7, value=float(bill.freight_charged))
        c_ro = ws_sum.cell(row=sum_row, column=8, value=float(bill.round_off))
        c_gt = ws_sum.cell(row=sum_row, column=9, value=f"=D{sum_row}+E{sum_row}+F{sum_row}+G{sum_row}+H{sum_row}")
        c_cost = ws_sum.cell(row=sum_row, column=10, value=cost_formula)
        c_gp = ws_sum.cell(row=sum_row, column=11, value=f'=IF(J{sum_row}="","",D{sum_row}-J{sum_row})')
        c_af = ws_sum.cell(
            row=sum_row,
            column=12,
            value=float(bill.actual_freight_cost) if bill.actual_freight_cost is not None else None,
        )
        c_np = ws_sum.cell(
            row=sum_row,
            column=13,
            value=(
                f'=IF(K{sum_row}="","",K{sum_row}+H{sum_row}+'
                f'IF(AND(G{sum_row}>0,NOT(ISBLANK(L{sum_row}))),G{sum_row}-L{sum_row},0))'
            ),
        )
        c_mg = ws_sum.cell(
            row=sum_row,
            column=14,
            value=f'=IF(OR(K{sum_row}="",D{sum_row}=0),"",K{sum_row}/D{sum_row})',
        )
        c_st = ws_sum.cell(row=sum_row, column=15, value=status_label)

        _style_data_row(ws_sum, sum_row, col_count, is_zebra=(bill_idx % 2 == 1), left_cols=3)
        c_st.alignment = Alignment(horizontal="center", vertical="center")
        for c in (c_sales, c_cgst, c_sgst, c_fc, c_ro, c_gt, c_cost, c_gp, c_af, c_np):
            c.number_format = INR_FORMAT
        c_mg.number_format = "0.00%"
        if p.has_loss:
            c_np.font = RED_FONT
        elif not p.is_excluded_from_totals:
            c_np.font = GREEN_FONT

        sum_row += 1

    # Totals row on Day Summary (Final bills only via SUMIF on Status="Final")
    if sum_row > data_start_row:
        last_data_row = sum_row - 1
        ws_sum.auto_filter.ref = f"A{header_row}:{last_col_letter}{last_data_row}"
        ws_sum.row_dimensions[sum_row].height = 24
        ws_sum.cell(row=sum_row, column=1, value="TOTAL (Final Bills Only)").font = BOLD_FONT
        for col_idx in range(1, col_count + 1):
            cell = ws_sum.cell(row=sum_row, column=col_idx)
            cell.fill = TOTAL_FILL
            cell.border = TOTAL_BORDER
            cell.font = BOLD_FONT
        for col_idx in range(4, 14):
            col_let = get_column_letter(col_idx)
            cell = ws_sum.cell(
                row=sum_row,
                column=col_idx,
                value=f'=SUMIF($O${data_start_row}:$O${last_data_row},"Final",{col_let}{data_start_row}:{col_let}{last_data_row})',
            )
            cell.number_format = INR_FORMAT
            cell.alignment = Alignment(horizontal="right", vertical="center")
        mg_tot = ws_sum.cell(
            row=sum_row,
            column=14,
            value=f'=IF(D{sum_row}=0,0,K{sum_row}/D{sum_row})',
        )
        mg_tot.number_format = "0.00%"
        mg_tot.alignment = Alignment(horizontal="right", vertical="center")

    if item_row > 2:
        ws_items.auto_filter.ref = f"A1:J{item_row - 1}"
        ws_items.row_dimensions[item_row].height = 24
        ws_items.cell(row=item_row, column=1, value="TOTAL").font = BOLD_FONT
        for col_idx in range(1, len(item_headers) + 1):
            c = ws_items.cell(row=item_row, column=col_idx)
            c.fill = TOTAL_FILL
            c.border = TOTAL_BORDER
            c.font = BOLD_FONT
        for col_idx in (8, 9):
            col_let = get_column_letter(col_idx)
            c = ws_items.cell(row=item_row, column=col_idx, value=f"=SUM({col_let}2:{col_let}{item_row - 1})")
            c.number_format = INR_FORMAT
        c_tot_prof = ws_items.cell(row=item_row, column=10, value=f"=I{item_row}-H{item_row}")
        c_tot_prof.number_format = INR_FORMAT

    # 3. Bill Report (separate block per bill)
    ws_rep = wb.create_sheet(title="Bill Report")
    rep_row = 1
    for bill in bills:
        p = compute_bill_profit(bill)
        ws_rep.cell(row=rep_row, column=1, value=f"Bill No: {bill.bill_number}").font = BOLD_FONT
        ws_rep.cell(
            row=rep_row,
            column=2,
            value=f"Date: {bill.bill_date.strftime('%d-%m-%Y') if bill.bill_date else 'Unknown'}",
        ).font = BOLD_FONT
        ws_rep.cell(row=rep_row, column=3, value=f"Customer: {bill.customer_name or '-'}").font = BOLD_FONT
        rep_row += 1

        block_headers = ["Product", "Qty", "Unit", "CP", "SP", "Profit"]
        for c_i, h in enumerate(block_headers, start=1):
            ws_rep.cell(row=rep_row, column=c_i, value=h)
        _style_header(ws_rep, rep_row, len(block_headers), left_cols=3)
        rep_row += 1

        start_lines = rep_row
        for idx_l, line in enumerate(bill.lines.all()):
            ws_rep.cell(row=rep_row, column=1, value=line.raw_description)
            c_q = ws_rep.cell(row=rep_row, column=2, value=float(line.quantity))
            c_q.number_format = QTY_FORMAT
            ws_rep.cell(row=rep_row, column=3, value=line.unit)
            c_cp = ws_rep.cell(
                row=rep_row,
                column=4,
                value=float(line.cost_price_per_unit) if line.cost_price_per_unit is not None else None,
            )
            c_sp = ws_rep.cell(row=rep_row, column=5, value=float(line.selling_price))
            c_pr = ws_rep.cell(
                row=rep_row,
                column=6,
                value=f'=IF(ISBLANK(D{rep_row}),"Pending",({float(line.line_amount)})-(B{rep_row}*D{rep_row}))',
            )
            _style_data_row(ws_rep, rep_row, len(block_headers), is_zebra=(idx_l % 2 == 1), left_cols=3)
            for c in (c_cp, c_sp, c_pr):
                c.number_format = INR_FORMAT
            rep_row += 1
        end_lines = rep_row - 1

        ws_rep.cell(row=rep_row, column=5, value="Bill Net Profit:").font = BOLD_FONT
        if end_lines >= start_lines:
            freight_adj = (
                float(bill.freight_charged - bill.actual_freight_cost)
                if (bill.freight_charged > 0 and bill.actual_freight_cost is not None)
                else 0.0
            )
            net_formula = (
                f'=IF(COUNTBLANK(D{start_lines}:D{end_lines})>0,"Pending",'
                f"SUM(F{start_lines}:F{end_lines})+({float(bill.round_off)})+({freight_adj}))"
            )
        else:
            net_formula = "Pending"
        c_net = ws_rep.cell(row=rep_row, column=6, value=net_formula)
        c_net.font = RED_FONT if p.has_loss else GREEN_FONT
        c_net.number_format = INR_FORMAT
        c_net.fill = TOTAL_FILL
        c_net.border = TOTAL_BORDER
        rep_row += 2

    # 4. Needs Review
    ws_rev = wb.create_sheet(title="Needs Review")
    rev_headers = ["Bill No.", "Date", "Customer", "Status", "Reasons / Pending Info", "Source File & Pages"]
    for col_i, h in enumerate(rev_headers, start=1):
        ws_rev.cell(row=1, column=col_i, value=h)
    _style_header(ws_rev, 1, len(rev_headers), left_cols=6)
    rev_row = 2
    for bill in bills:
        p = compute_bill_profit(bill)
        if bill.status == "Needs Review" or p.is_pending or bill.is_duplicate_conflict:
            reasons = list(bill.review_reasons or [])
            if p.is_pending:
                reasons.append(f"Cost price pending for {p.pending_line_count} item(s)")
            if p.freight_status_note:
                reasons.append(p.freight_status_note)
            vals = [
                _safe_excel_text(bill.bill_number),
                bill.bill_date.strftime("%d-%m-%Y") if bill.bill_date else "Unknown",
                _safe_excel_text(bill.customer_name or "-"),
                bill.status,
                _safe_excel_text("; ".join(reasons)),
                _safe_excel_text(f"{bill.source_file} (p. {', '.join(map(str, bill.source_pages))})"),
            ]
            for c_i, v in enumerate(vals, start=1):
                ws_rev.cell(row=rev_row, column=c_i, value=v)
            _style_data_row(ws_rev, rev_row, len(rev_headers), is_zebra=(rev_row % 2 == 1), left_cols=6)
            rev_row += 1

    for ws in (ws_sum, ws_items, ws_rep, ws_rev):
        _auto_fit(ws)

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
