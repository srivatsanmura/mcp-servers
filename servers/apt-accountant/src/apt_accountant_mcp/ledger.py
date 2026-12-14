from __future__ import annotations

import sqlite3
from typing import Any

VALID_FUND_TYPES = ("maintenance", "special_project", "corpus")
VALID_ACTOR_TYPES = ("human", "agent", "process")
REALLOC_PROCESS_REF = "ledger.reallocate_surplus"


def _round_money(value: float) -> float:
    return round(float(value), 2)


def _validate_fund_type(fund_type: str) -> str:
    if fund_type not in VALID_FUND_TYPES:
        raise ValueError(f"Invalid fund_type '{fund_type}'. Must be one of {VALID_FUND_TYPES}")
    return fund_type


def _validate_actor_type(actor_type: str) -> str:
    if actor_type not in VALID_ACTOR_TYPES:
        raise ValueError(f"Invalid actor_type '{actor_type}'. Must be one of {VALID_ACTOR_TYPES}")
    return actor_type


def _validate_row_exists(conn: sqlite3.Connection, row_id: int, label: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM monthly_activity WHERE row_id = ?",
        (row_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"{label} row_id={row_id} does not exist in monthly_activity")
    return row


def get_expected_due(conn: sqlite3.Connection, apartment_id: str, month_year: str) -> float:
    """Resolve active monthly maintenance due for an apartment and accounting period (YYYY-MM)."""
    period_start = f"{month_year}-01"
    row = conn.execute(
        """
        SELECT monthly_due
        FROM apartment_dues_scd
        WHERE apartment_id = ?
          AND effective_from <= ?
          AND (effective_to IS NULL OR effective_to >= ?)
        ORDER BY effective_from DESC, id DESC
        LIMIT 1
        """,
        (apartment_id, period_start, period_start),
    ).fetchone()
    if row is None:
        return 0.0
    return _round_money(row["monthly_due"])


def _expense_remaining_due(conn: sqlite3.Connection, expense_row_id: int) -> float:
    """Compute remaining unpaid due for an expense row without mutating it."""
    ## Reimbursement rows reference the expense row via target_row_id, so we can sum all reimbursement_paid for that expense.
    ## Expense rows are always reimbursed.  The reimbursement either results in a payment to the apartment or 
    ## converted into a contribution activity of that apartment.
    ## We also validate that the expense_row_id exists and is of type 'expense'.
    exp_row = _validate_row_exists(conn, expense_row_id, "Expense")
    if exp_row["activity_type"] != "expense":
        raise ValueError(f"Row {expense_row_id} is '{exp_row['activity_type']}', expected 'expense'")

    paid_row = conn.execute(
        """
        SELECT COALESCE(SUM(reimbursement_paid), 0.0) AS paid_sum
        FROM monthly_activity
        WHERE activity_type = 'reimbursement' AND target_row_id = ?
        """,
        (expense_row_id,),
    ).fetchone()

    remaining = float(exp_row["reimbursement_due"]) - float(paid_row["paid_sum"])
    return max(0.0, _round_money(remaining))



def _period_surplus_pool(
    conn: sqlite3.Connection,
    apartment_id: str,
    month_year: str,
) -> dict[str, Any] | None:
    """Compute gross and remaining available maintenance contribution surplus for (apartment_id, month_year)."""
    expected_due = get_expected_due(conn, apartment_id, month_year)
    contrib_agg = conn.execute(
        """
        SELECT COALESCE(SUM(contribution_amount), 0.0) AS total_contrib
        FROM monthly_activity
        WHERE activity_type = 'contribution'
          AND fund_type = 'maintenance'
          AND apartmentId = ?
          AND month_year = ?
        """,
        (apartment_id, month_year),
    ).fetchone()
    total_contrib = _round_money(contrib_agg["total_contrib"])
    gross_surplus = _round_money(max(0.0, total_contrib - expected_due))
    if gross_surplus <= 0:
        return None

    latest_natural_contrib = conn.execute(
        """
        SELECT row_id, transaction_date
        FROM monthly_activity
        WHERE activity_type = 'contribution'
          AND fund_type = 'maintenance'
          AND actor_type != 'process'
          AND apartmentId = ?
          AND month_year = ?
        ORDER BY transaction_date DESC, row_id DESC
        LIMIT 1
        """,
        (apartment_id, month_year),
    ).fetchone()
    if latest_natural_contrib is None:
        return None

    used_row = conn.execute(
        """
        SELECT COALESCE(SUM(a.reallocated_amount), 0.0) AS used_sum
        FROM monthly_activity a
        JOIN monthly_activity c ON c.row_id = a.source_row_id
        WHERE a.activity_type = 'reallocation'
          AND a.fund_type = 'maintenance'
          AND c.activity_type = 'contribution'
          AND c.fund_type = 'maintenance'
          AND c.apartmentId = ?
          AND c.month_year = ?
        """,
        (apartment_id, month_year),
    ).fetchone()

    used_amt = _round_money(float(used_row["used_sum"]))
    remaining_surplus = _round_money(max(0.0, gross_surplus - used_amt))

    return {
        "anchor_row_id": int(latest_natural_contrib["row_id"]),
        "anchor_transaction_date": latest_natural_contrib["transaction_date"],
        "month_year": month_year,
        "apartmentId": apartment_id,
        "gross_surplus": gross_surplus,
        "used_surplus": used_amt,
        "remaining_surplus": remaining_surplus,
    }


def rebuild_projections(conn: sqlite3.Connection) -> None:
    """Deterministically rebuild apartment_monthly_balance (maintenance) and society_monthly_cashflow (natural cash)."""
    conn.execute("DELETE FROM apartment_monthly_balance")

    maint_pairs: set[tuple[str, str]] = set()
    for r in conn.execute(
        """
        SELECT DISTINCT month_year, apartmentId
        FROM monthly_activity
        WHERE fund_type = 'maintenance'
        """
    ).fetchall():
        maint_pairs.add((r["month_year"], r["apartmentId"]))

    for month_year, apt_id in sorted(maint_pairs):
        expected_due = get_expected_due(conn, apt_id, month_year)

        agg = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN activity_type = 'contribution' THEN contribution_amount ELSE 0.0 END), 0.0) AS total_contrib,
                COALESCE(SUM(CASE WHEN activity_type = 'expense' THEN expense_amount ELSE 0.0 END), 0.0) AS total_expense,
                COALESCE(SUM(CASE WHEN activity_type = 'reimbursement' THEN reimbursement_paid ELSE 0.0 END), 0.0) AS total_reimb_paid,
                COALESCE(SUM(CASE WHEN activity_type = 'reallocation' THEN reallocated_amount ELSE 0.0 END), 0.0) AS realloc_in,
                COALESCE(SUM(CASE WHEN activity_type = 'expense' THEN reimbursement_due ELSE 0.0 END), 0.0) AS expense_reimb_due
            FROM monthly_activity
            WHERE apartmentId = ?
              AND month_year = ?
              AND fund_type = 'maintenance'
            """,
            (apt_id, month_year),
        ).fetchone()

        total_contrib = _round_money(agg["total_contrib"])
        total_expense = _round_money(agg["total_expense"])
        total_reimb_paid = _round_money(agg["total_reimb_paid"])
        realloc_in = _round_money(agg["realloc_in"])
        expense_reimb_due = _round_money(agg["expense_reimb_due"])

        # Symmetrical equations across natural + reallocation-sourced contributions
        shortfall_amount = _round_money(max(0.0, expected_due - total_contrib))
        surplus_amount = _round_money(max(0.0, total_contrib - expected_due))
        total_reimb_due = _round_money(expense_reimb_due + surplus_amount)

        conn.execute(
            """
            INSERT INTO apartment_monthly_balance (
                month_year, apartmentId, expected_due, total_contributions,
                reallocated_in, shortfall_amount, surplus_amount,
                total_expenses, total_reimbursement_due, total_reimbursement_paid
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                month_year,
                apt_id,
                expected_due,
                total_contrib,
                realloc_in,
                shortfall_amount,
                surplus_amount,
                total_expense,
                total_reimb_due,
                total_reimb_paid,
            ),
        )

    # society_monthly_cashflow counts natural contributions (excluding process reallocation synthetic rows)
    existing_cashflow = {
        r["month_year"]: dict(r)
        for r in conn.execute("SELECT * FROM society_monthly_cashflow").fetchall()
    }
    activity_months = {
        r["month_year"]
        for r in conn.execute("SELECT DISTINCT month_year FROM monthly_activity").fetchall()
    }
    all_months = sorted(activity_months | set(existing_cashflow.keys()))

    prev_closing: float | None = None
    for month_year in all_months:
        totals = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN activity_type = 'contribution' AND actor_type != 'process' THEN contribution_amount ELSE 0.0 END), 0.0) AS contrib,
                COALESCE(SUM(CASE WHEN activity_type = 'expense' THEN expense_amount ELSE 0.0 END), 0.0) AS expense,
                COALESCE(SUM(CASE WHEN activity_type = 'reimbursement' THEN reimbursement_paid ELSE 0.0 END), 0.0) AS reimb_paid
            FROM monthly_activity
            WHERE month_year = ?
            """,
            (month_year,),
        ).fetchone()

        contrib = _round_money(totals["contrib"])
        expense = _round_money(totals["expense"])
        reimb_paid = _round_money(totals["reimb_paid"])

        prior_cfg = existing_cashflow.get(month_year, {})
        anchored = int(prior_cfg.get("closing_anchored", 0))

        if prev_closing is not None and not anchored:
            opening = prev_closing
        else:
            opening = _round_money(prior_cfg.get("opening_cash_balance", 0.0))

        if anchored and "closing_cash_balance" in prior_cfg:
            closing = _round_money(prior_cfg["closing_cash_balance"])
        else:
            closing = _round_money(opening + contrib - expense)

        conn.execute(
            """
            INSERT INTO society_monthly_cashflow (
                month_year, opening_cash_balance, total_contributions,
                total_expenses, total_reimbursements_paid, closing_cash_balance, closing_anchored
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(month_year) DO UPDATE SET
                opening_cash_balance = excluded.opening_cash_balance,
                total_contributions = excluded.total_contributions,
                total_expenses = excluded.total_expenses,
                total_reimbursements_paid = excluded.total_reimbursements_paid,
                closing_cash_balance = excluded.closing_cash_balance,
                closing_anchored = excluded.closing_anchored
            """,
            (month_year, opening, contrib, expense, reimb_paid, closing, anchored),
        )
        prev_closing = closing

    conn.commit()


def record_contribution(
    conn: sqlite3.Connection,
    transaction_date: str,
    month_year: str,
    apartment_id: str,
    amount: float,
    source_row_id: int | None = None,
    notes: str = "",
    auto_reallocate: bool = False,
    fund_type: str = "maintenance",
    project_ref: str | None = None,
    actor_type: str = "human",
    actor_ref: str | None = None,
) -> int:
    """Append a contribution activity row without mutating prior rows."""
    if amount <= 0:
        raise ValueError("Contribution amount must be greater than 0")
    ft = _validate_fund_type(fund_type)
    actor = _validate_actor_type(actor_type)
    if source_row_id is not None:
        _validate_row_exists(conn, source_row_id, "Source")

    cur = conn.execute(
        """
        INSERT INTO monthly_activity (
            activity_type, actor_type, actor_ref, fund_type, project_ref,
            transaction_date, month_year, apartmentId,
            contribution_amount, expense_amount, reimbursement_due,
            reimbursement_paid, reallocated_amount, source_row_id, target_row_id, notes
        ) VALUES ('contribution', ?, ?, ?, ?, ?, ?, ?, ?, 0.0, 0.0, 0.0, 0.0, ?, NULL, ?)
        """,
        (
            actor,
            actor_ref,
            ft,
            project_ref,
            transaction_date,
            month_year,
            apartment_id,
            _round_money(amount),
            source_row_id,
            notes,
        ),
    )
    row_id = int(cur.lastrowid)
    rebuild_projections(conn)
    if auto_reallocate and ft == "maintenance":
        reallocate_surplus(conn, apartment_id=apartment_id, transaction_date=transaction_date)
    return row_id


def record_expense(
    conn: sqlite3.Connection,
    transaction_date: str,
    month_year: str,
    apartment_id: str,
    amount: float,
    reimbursement_due: float | None = None,
    notes: str = "",
    fund_type: str = "maintenance",
    project_ref: str | None = None,
    actor_type: str = "human",
    actor_ref: str | None = None,
) -> int:
    """Append an expense activity row; reimbursement_due defaults to expense amount."""
    if amount <= 0:
        raise ValueError("Expense amount must be greater than 0")
    ft = _validate_fund_type(fund_type)
    actor = _validate_actor_type(actor_type)
    due = _round_money(amount if reimbursement_due is None else reimbursement_due)
    if due < 0:
        raise ValueError("reimbursement_due cannot be negative")

    cur = conn.execute(
        """
        INSERT INTO monthly_activity (
            activity_type, actor_type, actor_ref, fund_type, project_ref,
            transaction_date, month_year, apartmentId,
            contribution_amount, expense_amount, reimbursement_due,
            reimbursement_paid, reallocated_amount, source_row_id, target_row_id, notes
        ) VALUES ('expense', ?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?, 0.0, 0.0, NULL, NULL, ?)
        """,
        (
            actor,
            actor_ref,
            ft,
            project_ref,
            transaction_date,
            month_year,
            apartment_id,
            _round_money(amount),
            due,
            notes,
        ),
    )
    row_id = int(cur.lastrowid)
    rebuild_projections(conn)
    return row_id


def record_reimbursement(
    conn: sqlite3.Connection,
    transaction_date: str,
    month_year: str,
    apartment_id: str,
    amount: float,
    target_row_id: int,
    notes: str = "",
    actor_type: str = "human",
    actor_ref: str | None = None,
) -> int:
    """Append a reimbursement payout row referencing an expense row_id via target_row_id."""
    if amount <= 0:
        raise ValueError("Reimbursement amount must be greater than 0")
    actor = _validate_actor_type(actor_type)

    target_row = _validate_row_exists(conn, target_row_id, "Target")
    remaining = _expense_remaining_due(conn, target_row_id)
    paid_amt = _round_money(amount)
    if paid_amt > remaining + 1e-9:
        raise ValueError(
            f"Reimbursement {paid_amt} exceeds remaining due {remaining} on row {target_row_id}"
        )

    cur = conn.execute(
        """
        INSERT INTO monthly_activity (
            activity_type, actor_type, actor_ref, fund_type, project_ref,
            transaction_date, month_year, apartmentId,
            contribution_amount, expense_amount, reimbursement_due,
            reimbursement_paid, reallocated_amount, source_row_id, target_row_id, notes
        ) VALUES ('reimbursement', ?, ?, ?, ?, ?, ?, ?, 0.0, 0.0, 0.0, ?, 0.0, NULL, ?, ?)
        """,
        (
            actor,
            actor_ref,
            target_row["fund_type"],
            target_row["project_ref"],
            transaction_date,
            month_year,
            apartment_id,
            paid_amt,
            target_row_id,
            notes,
        ),
    )
    row_id = int(cur.lastrowid)
    rebuild_projections(conn)
    return row_id


def reallocate_surplus(
    conn: sqlite3.Connection,
    apartment_id: str,
    transaction_date: str | None = None,
    actor_ref: str = REALLOC_PROCESS_REF,
) -> list[int]:
    """Append reallocation + synthetic contribution rows capped so target total_contributions <= expected_due."""
    rebuild_projections(conn)
    created_ids: list[int] = []

    surplus_periods = conn.execute(
        """
        SELECT month_year
        FROM apartment_monthly_balance
        WHERE apartmentId = ?
          AND surplus_amount > 0
        ORDER BY month_year ASC
        """,
        (apartment_id,),
    ).fetchall()

    shortfall_rows = conn.execute(
        """
        SELECT month_year, expected_due, total_contributions, shortfall_amount
        FROM apartment_monthly_balance
        WHERE apartmentId = ?
          AND shortfall_amount > 0
        ORDER BY month_year ASC
        """,
        (apartment_id,),
    ).fetchall()

    shortfalls = [
        {
            "month_year": r["month_year"],
            "remaining": _round_money(max(0.0, float(r["expected_due"]) - float(r["total_contributions"]))),
        }
        for r in shortfall_rows
    ]

    for sp in surplus_periods:
        pool = _period_surplus_pool(conn, apartment_id, sp["month_year"])
        if pool is None:
            continue
        avail = float(pool["remaining_surplus"])
        if avail <= 0:
            continue

        for sf in shortfalls:
            if avail <= 0:
                break
            if sf["remaining"] <= 0:
                continue

            # Capped at sf["remaining"] so target month total_contributions never exceeds expected_due
            alloc = _round_money(min(avail, sf["remaining"]))
            if alloc <= 0:
                continue

            eff_date = transaction_date or pool["anchor_transaction_date"]
            realloc_cur = conn.execute(
                """
                INSERT INTO monthly_activity (
                    activity_type, actor_type, actor_ref, fund_type, project_ref,
                    transaction_date, month_year, apartmentId,
                    contribution_amount, expense_amount, reimbursement_due,
                    reimbursement_paid, reallocated_amount, source_row_id, target_row_id, notes
                ) VALUES ('reallocation', 'process', ?, 'maintenance', NULL, ?, ?, ?, 0.0, 0.0, 0.0, 0.0, ?, ?, NULL, ?)
                """,
                (
                    actor_ref,
                    eff_date,
                    sf["month_year"],
                    apartment_id,
                    alloc,
                    pool["anchor_row_id"],
                    f"Reallocate surplus from {pool['month_year']} (row {pool['anchor_row_id']}) to {sf['month_year']}",
                ),
            )
            realloc_id = int(realloc_cur.lastrowid)

            conn.execute(
                """
                INSERT INTO monthly_activity (
                    activity_type, actor_type, actor_ref, fund_type, project_ref,
                    transaction_date, month_year, apartmentId,
                    contribution_amount, expense_amount, reimbursement_due,
                    reimbursement_paid, reallocated_amount, source_row_id, target_row_id, notes
                ) VALUES ('contribution', 'process', ?, 'maintenance', NULL, ?, ?, ?, ?, 0.0, 0.0, 0.0, 0.0, ?, NULL, ?)
                """,
                (
                    actor_ref,
                    eff_date,
                    sf["month_year"],
                    apartment_id,
                    alloc,
                    realloc_id,
                    f"Synthetic contribution from surplus reallocation (row {realloc_id})",
                ),
            )

            created_ids.append(realloc_id)
            avail = _round_money(avail - alloc)
            sf["remaining"] = _round_money(sf["remaining"] - alloc)

    if created_ids:
        rebuild_projections(conn)
    return created_ids


def list_unpaid_reimbursements(
    conn: sqlite3.Connection,
    apartment_id: str | None = None,
    month_year: str | None = None,
    fund_type: str | None = None,
) -> list[dict[str, Any]]:
    """List expense rows with remaining unpaid/unreallocated reimbursement_due."""
    sql = """
        SELECT
            ma.row_id,
            ma.activity_type,
            ma.actor_type,
            ma.actor_ref,
            ma.fund_type,
            ma.project_ref,
            ma.transaction_date,
            ma.month_year,
            ma.apartmentId,
            ma.reimbursement_due AS initial_due,
            COALESCE((
                SELECT SUM(r.reimbursement_paid)
                FROM monthly_activity r
                WHERE r.activity_type = 'reimbursement' AND r.target_row_id = ma.row_id
            ), 0.0) AS total_paid,
            COALESCE((
                SELECT SUM(a.reallocated_amount)
                FROM monthly_activity a
                WHERE a.activity_type = 'reallocation' AND a.source_row_id = ma.row_id
            ), 0.0) AS total_reallocated,
            ma.notes
        FROM monthly_activity ma
        WHERE ma.activity_type = 'expense'
          AND ma.reimbursement_due > 0
    """
    params: list[Any] = []
    if apartment_id is not None:
        sql += " AND ma.apartmentId = ?"
        params.append(apartment_id)
    if month_year is not None:
        sql += " AND ma.month_year = ?"
        params.append(month_year)
    if fund_type is not None:
        sql += " AND ma.fund_type = ?"
        params.append(_validate_fund_type(fund_type))

    sql += " ORDER BY ma.month_year ASC, ma.transaction_date ASC, ma.row_id ASC"

    results: list[dict[str, Any]] = []
    for r in conn.execute(sql, params).fetchall():
        remaining = _round_money(
            max(0.0, float(r["initial_due"]) - float(r["total_paid"]) - float(r["total_reallocated"]))
        )
        if remaining > 0:
            results.append(
                {
                    "row_id": r["row_id"],
                    "activity_type": r["activity_type"],
                    "actor_type": r["actor_type"],
                    "actor_ref": r["actor_ref"],
                    "fund_type": r["fund_type"],
                    "project_ref": r["project_ref"],
                    "transaction_date": r["transaction_date"],
                    "month_year": r["month_year"],
                    "apartmentId": r["apartmentId"],
                    "initial_due": _round_money(r["initial_due"]),
                    "total_paid": _round_money(r["total_paid"]),
                    "total_reallocated": _round_money(r["total_reallocated"]),
                    "remaining_due": remaining,
                    "notes": r["notes"],
                }
            )
    return results
