from pathlib import Path
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .db import get_connection, init_db
from .ledger import get_monthly_balance


def _auto_fit_columns(ws, min_width: int = 12, max_width: int = 42) -> None:
    for col_idx in range(1, ws.max_column + 1):
        col_letter = get_column_letter(col_idx)
        max_len = 0
        for row_idx in range(1, ws.max_row + 1):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is not None:
                max_len = max(max_len, len(str(val)))
        ws.column_dimensions[col_letter].width = max(min_width, min(max_width, max_len + 4))


def generate_monthly_report(
    db_path: Path,
    reports_dir: Path,
    year_month: str,
    apartment_id: str | None = None,
) -> Path:
    """
    Generate an Excel (.xlsx) report for a YYYY-MM period containing:
      1. 'Monthly Balance' — society-level monthly_balance summary for year_month
         (plus prior/subsequent society balance rows if present for context).
      2. 'Monthly Activity' — granular monthly_activity ledger rows for year_month
         (optionally filtered by apartment_id).
    """
    init_db(db_path)
    reports_dir.mkdir(parents=True, exist_ok=True)

    # Ensure the requested month's society balance is up to date before reading
    get_monthly_balance(db_path=db_path, year_month=year_month)

    with get_connection(db_path) as conn:
        target_balance_row = conn.execute(
            """
            SELECT *
            FROM monthly_balance
            WHERE year_month = ?
            """,
            (year_month,),
        ).fetchone()

        all_balance_rows = conn.execute(
            """
            SELECT year_month, opening_cash_balance, total_expected_dues,
                   total_contributions, total_expenses, total_reimbursements_paid,
                   closing_cash_balance, outstanding_shortfalls,
                   outstanding_reimbursements, closing_anchored, notes
            FROM monthly_balance
            ORDER BY year_month ASC
            """
        ).fetchall()

        if apartment_id:
            activity_rows = conn.execute(
                """
                SELECT id, transaction_date, apartmentId, contribution_amount,
                       contribution_shortfall, expense_amount, reimbursement_due, notes
                FROM monthly_activity
                WHERE substr(transaction_date, 1, 7) = ?
                  AND apartmentId = ?
                ORDER BY transaction_date ASC, id ASC
                """,
                (year_month, apartment_id),
            ).fetchall()
        else:
            activity_rows = conn.execute(
                """
                SELECT id, transaction_date, apartmentId, contribution_amount,
                       contribution_shortfall, expense_amount, reimbursement_due, notes
                FROM monthly_activity
                WHERE substr(transaction_date, 1, 7) = ?
                ORDER BY transaction_date ASC, id ASC
                """,
                (year_month,),
            ).fetchall()

    wb = Workbook()

    # Styling palette
    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    sub_header_fill = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")
    total_fill = PatternFill(start_color="F2F2F2", end_color="F2F2F2", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    bold_font = Font(bold=True)
    money_fmt = "#,##0.00"

    # -------------------------------------------------------------------------
    # Sheet 1: Monthly Balance (Society-Level Summary)
    # -------------------------------------------------------------------------
    ws_bal = wb.active
    ws_bal.title = "Monthly Balance"

    ws_bal["A1"] = f"Society Monthly Balance Summary ({year_month})"
    ws_bal["A1"].font = Font(size=14, bold=True)

    summary_headers = ["Metric", "Amount / Value"]
    ws_bal.append([])
    ws_bal.append(summary_headers)
    for col in range(1, 3):
        cell = ws_bal.cell(row=3, column=col)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="left" if col == 1 else "right")

    bal = dict(target_balance_row) if target_balance_row else {}
    summary_items: list[tuple[str, object, str | None]] = [
        ("Year-Month", year_month, None),
        ("Opening Cash Balance", float(bal.get("opening_cash_balance", 0.0)), money_fmt),
        ("Total Expected Dues", float(bal.get("total_expected_dues", 0.0)), money_fmt),
        ("Total Contributions", float(bal.get("total_contributions", 0.0)), money_fmt),
        ("Total Expenses", float(bal.get("total_expenses", 0.0)), money_fmt),
        ("Total Reimbursements Paid", float(bal.get("total_reimbursements_paid", 0.0)), money_fmt),
        ("Closing Cash Balance", float(bal.get("closing_cash_balance", 0.0)), money_fmt),
        ("Outstanding Shortfalls", float(bal.get("outstanding_shortfalls", 0.0)), money_fmt),
        ("Outstanding Reimbursements", float(bal.get("outstanding_reimbursements", 0.0)), money_fmt),
        ("Closing Anchored", "Yes" if int(bal.get("closing_anchored", 0)) == 1 else "No", None),
        ("Notes", bal.get("notes") or "", None),
    ]

    for idx, (label, val, num_fmt) in enumerate(summary_items, start=4):
        lbl_cell = ws_bal.cell(row=idx, column=1, value=label)
        val_cell = ws_bal.cell(row=idx, column=2, value=val)
        if label == "Closing Cash Balance":
            lbl_cell.font = bold_font
            val_cell.font = bold_font
        if num_fmt:
            val_cell.number_format = num_fmt
            val_cell.alignment = Alignment(horizontal="right")

    # Multi-month society balance history table on the same sheet
    history_start_row = 4 + len(summary_items) + 2
    ws_bal.cell(row=history_start_row, column=1, value="Society Balance History (All Recorded Months)").font = bold_font

    hist_headers = [
        "Year-Month",
        "Opening Cash",
        "Expected Dues",
        "Contributions",
        "Expenses",
        "Reimbursements Paid",
        "Closing Cash",
        "Open Shortfalls",
        "Open Reimbursements",
        "Anchored",
        "Notes",
    ]
    header_row_idx = history_start_row + 1
    for col_idx, h in enumerate(hist_headers, start=1):
        c = ws_bal.cell(row=header_row_idx, column=col_idx, value=h)
        c.fill = sub_header_fill
        c.font = bold_font

    for r_offset, r in enumerate(all_balance_rows, start=1):
        row_idx = header_row_idx + r_offset
        vals = [
            r["year_month"],
            float(r["opening_cash_balance"]),
            float(r["total_expected_dues"]),
            float(r["total_contributions"]),
            float(r["total_expenses"]),
            float(r["total_reimbursements_paid"]),
            float(r["closing_cash_balance"]),
            float(r["outstanding_shortfalls"]),
            float(r["outstanding_reimbursements"]),
            "Yes" if int(r["closing_anchored"]) == 1 else "No",
            r["notes"] or "",
        ]
        for col_idx, v in enumerate(vals, start=1):
            cell = ws_bal.cell(row=row_idx, column=col_idx, value=v)
            if col_idx in (2, 3, 4, 5, 6, 7, 8, 9):
                cell.number_format = money_fmt
                cell.alignment = Alignment(horizontal="right")

    _auto_fit_columns(ws_bal)

    # -------------------------------------------------------------------------
    # Sheet 2: Monthly Activity (Granular Ledger)
    # -------------------------------------------------------------------------
    ws_act = wb.create_sheet(title="Monthly Activity")
    scope_label = f" — Apartment {apartment_id}" if apartment_id else " — All Apartments"
    ws_act["A1"] = f"Monthly Activity Ledger ({year_month}){scope_label}"
    ws_act["A1"].font = Font(size=14, bold=True)

    act_headers = [
        "ID",
        "Date",
        "Apartment ID",
        "Contribution",
        "Contribution Shortfall",
        "Expense",
        "Reimbursement Due",
        "Notes",
    ]
    ws_act.append([])
    ws_act.append(act_headers)
    for col_idx in range(1, len(act_headers) + 1):
        cell = ws_act.cell(row=3, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font

    tot_contrib = 0.0
    tot_shortfall = 0.0
    tot_expense = 0.0
    tot_reimb = 0.0

    for idx, r in enumerate(activity_rows, start=4):
        c_amt = float(r["contribution_amount"])
        s_amt = float(r["contribution_shortfall"])
        e_amt = float(r["expense_amount"])
        rb_amt = float(r["reimbursement_due"])

        tot_contrib = round(tot_contrib + c_amt, 2)
        tot_shortfall = round(tot_shortfall + s_amt, 2)
        tot_expense = round(tot_expense + e_amt, 2)
        tot_reimb = round(tot_reimb + rb_amt, 2)

        row_vals = [
            int(r["id"]),
            r["transaction_date"],
            r["apartmentId"],
            c_amt,
            s_amt,
            e_amt,
            rb_amt,
            r["notes"] or "",
        ]
        for col_idx, v in enumerate(row_vals, start=1):
            cell = ws_act.cell(row=idx, column=col_idx, value=v)
            if col_idx in (4, 5, 6, 7):
                cell.number_format = money_fmt
                cell.alignment = Alignment(horizontal="right")

    total_row_idx = 4 + len(activity_rows)
    total_vals = [
        "",
        "TOTAL",
        "",
        tot_contrib,
        tot_shortfall,
        tot_expense,
        tot_reimb,
        "",
    ]
    for col_idx, v in enumerate(total_vals, start=1):
        cell = ws_act.cell(row=total_row_idx, column=col_idx, value=v)
        cell.fill = total_fill
        cell.font = bold_font
        if col_idx in (4, 5, 6, 7):
            cell.number_format = money_fmt
            cell.alignment = Alignment(horizontal="right")

    _auto_fit_columns(ws_act)

    apt_suffix = f"_{apartment_id}" if apartment_id else ""
    filename = f"apartment_report_{year_month}{apt_suffix}.xlsx"
    output_path = reports_dir / filename
    wb.save(str(output_path))
    return output_path