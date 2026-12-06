from datetime import date
from pathlib import Path
import sqlite3
from typing import Any
import logging

from .db import get_connection, init_db

logger = logging.getLogger(__name__)


def _round_money(value: float) -> float:
    return round(float(value), 2)


def _year_month_from_date(tx_date: str) -> str:
    return tx_date[:7]


def _month_end_date(year_month: str) -> str:
    year_s, month_s = year_month.split("-")
    year, month = int(year_s), int(month_s)
    if month == 12:
        next_month_first = date(year + 1, 1, 1)
    else:
        next_month_first = date(year, month + 1, 1)
    return date.fromordinal(next_month_first.toordinal() - 1).isoformat()


def _expected_dues_for_month(conn: sqlite3.Connection, year_month: str) -> float:
    as_of = _month_end_date(year_month)
    rows = conn.execute(
        """
        SELECT apartmentId, monthly_due
        FROM apartment_dues_scd
        WHERE effective_from <= ?
          AND (effective_to IS NULL OR effective_to >= ?)
        ORDER BY apartmentId ASC, effective_from DESC, id DESC
        """,
        (as_of, f"{year_month}-01"),
    ).fetchall()

    seen_apartments: set[str] = set()
    total_dues = 0.0
    for row in rows:
        apt_id = row["apartmentId"]
        if apt_id not in seen_apartments:
            seen_apartments.add(apt_id)
            total_dues = _round_money(total_dues + float(row["monthly_due"]))
    return total_dues


def _ensure_monthly_balance_row(conn: sqlite3.Connection, year_month: str) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO monthly_balance (year_month)
        VALUES (?)
        """,
        (year_month,),
    )


def _refresh_month_aggregates_and_cascade(
    conn: sqlite3.Connection,
    start_year_month: str,
    recompute_activity_from: str | None = None,
) -> None:
    """
    Recomputes society-level monthly_balance activity totals for affected months,
    then cascades opening_cash_balance and unanchored closing_cash_balance
    forward from start_year_month onward.

    closing_cash_balance = opening_cash_balance + total_contributions - total_expenses
    (total_reimbursements_paid does not reduce closing_cash_balance).
    """
    _ensure_monthly_balance_row(conn, start_year_month)

    months_to_refresh: set[str] = {start_year_month}
    if recompute_activity_from is not None:
        activity_months = conn.execute(
            """
            SELECT DISTINCT substr(transaction_date, 1, 7) AS ym
            FROM monthly_activity
            WHERE substr(transaction_date, 1, 7) >= ?
            """,
            (recompute_activity_from,),
        ).fetchall()
        for r in activity_months:
            months_to_refresh.add(r["ym"])
            _ensure_monthly_balance_row(conn, r["ym"])

    later_balance_months = conn.execute(
        """
        SELECT year_month
        FROM monthly_balance
        WHERE year_month >= ?
        """,
        (start_year_month,),
    ).fetchall()
    for r in later_balance_months:
        months_to_refresh.add(r["year_month"])

    for ym in sorted(months_to_refresh):
        agg = conn.execute(
            """
            SELECT
                COALESCE(SUM(contribution_amount), 0.0) AS total_contributions,
                COALESCE(SUM(expense_amount), 0.0) AS total_expenses,
                COALESCE(SUM(reimbursement_due), 0.0) AS outstanding_reimbursements,
                COALESCE(SUM(contribution_shortfall), 0.0) AS outstanding_shortfalls
            FROM monthly_activity
            WHERE substr(transaction_date, 1, 7) = ?
            """,
            (ym,),
        ).fetchone()

        expected_dues = _expected_dues_for_month(conn, ym)
        conn.execute(
            """
            UPDATE monthly_balance
            SET total_expected_dues = ?,
                total_contributions = ?,
                total_expenses = ?,
                outstanding_shortfalls = ?,
                outstanding_reimbursements = ?,
                updated_at = datetime('now')
            WHERE year_month = ?
            """,
            (
                expected_dues,
                _round_money(agg["total_contributions"]),
                _round_money(agg["total_expenses"]),
                _round_money(agg["outstanding_shortfalls"]),
                _round_money(agg["outstanding_reimbursements"]),
                ym,
            ),
        )

    ordered_rows = conn.execute(
        """
        SELECT year_month, opening_cash_balance, total_contributions,
               total_expenses, closing_cash_balance, closing_anchored
        FROM monthly_balance
        WHERE year_month >= ?
        ORDER BY year_month ASC
        """,
        (start_year_month,),
    ).fetchall()

    prev_row = conn.execute(
        """
        SELECT closing_cash_balance
        FROM monthly_balance
        WHERE year_month < ?
        ORDER BY year_month DESC
        LIMIT 1
        """,
        (start_year_month,),
    ).fetchone()

    prev_closing: float | None = (
        _round_money(prev_row["closing_cash_balance"]) if prev_row is not None else None
    )

    for idx, row in enumerate(ordered_rows):
        ym = row["year_month"]
        contrib = _round_money(row["total_contributions"])
        expenses = _round_money(row["total_expenses"])
        anchored = int(row["closing_anchored"]) == 1

        if idx == 0:
            opening = _round_money(row["opening_cash_balance"])
        else:
            opening = prev_closing if prev_closing is not None else _round_money(row["opening_cash_balance"])

        if anchored and idx == 0 and start_year_month == ym:
            closing = _round_money(row["closing_cash_balance"])
        elif anchored and idx > 0:
            closing = _round_money(row["closing_cash_balance"])
        else:
            closing = _round_money(opening + contrib - expenses)

        conn.execute(
            """
            UPDATE monthly_balance
            SET opening_cash_balance = ?,
                closing_cash_balance = ?,
                updated_at = datetime('now')
            WHERE year_month = ?
            """,
            (opening, closing, ym),
        )
        prev_closing = closing


def _reconcile_fifo_in_tx(
    conn: sqlite3.Connection,
    apartment_id: str | None = None,
) -> dict[str, Any]:
    """
    Allocates oldest reimbursement_due against oldest contribution_shortfall
    ordered by transaction_date ASC, id ASC. expense_amount is never mutated.
    Returns allocation details and the earliest affected year_month.
    """
    allocations: list[dict[str, Any]] = []
    earliest_ym: str | None = None

    apt_filter = "AND apartmentId = ?" if apartment_id else ""
    params: tuple[Any, ...] = (apartment_id,) if apartment_id else ()

    shortfall_rows = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT id, transaction_date, apartmentId, contribution_shortfall
            FROM monthly_activity
            WHERE contribution_shortfall > 0
              {apt_filter}
            ORDER BY transaction_date ASC, id ASC
            """,
            params,
        ).fetchall()
    ]

    reimb_rows = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT id, transaction_date, apartmentId, reimbursement_due
            FROM monthly_activity
            WHERE reimbursement_due > 0
              {apt_filter}
            ORDER BY transaction_date ASC, id ASC
            """,
            params,
        ).fetchall()
    ]

    s_idx = 0
    r_idx = 0
    total_allocated = 0.0

    while s_idx < len(shortfall_rows) and r_idx < len(reimb_rows):
        s_row = shortfall_rows[s_idx]
        r_row = reimb_rows[r_idx]
        avail_shortfall = _round_money(s_row["contribution_shortfall"])
        avail_reimb = _round_money(r_row["reimbursement_due"])

        if avail_shortfall <= 0:
            s_idx += 1
            continue
        if avail_reimb <= 0:
            r_idx += 1
            continue

        applied = _round_money(min(avail_shortfall, avail_reimb))
        s_row["contribution_shortfall"] = _round_money(avail_shortfall - applied)
        r_row["reimbursement_due"] = _round_money(avail_reimb - applied)
        total_allocated = _round_money(total_allocated + applied)

        for candidate_ym in (
            _year_month_from_date(s_row["transaction_date"]),
            _year_month_from_date(r_row["transaction_date"]),
        ):
            if earliest_ym is None or candidate_ym < earliest_ym:
                earliest_ym = candidate_ym

        allocations.append(
            {
                "shortfall_row_id": s_row["id"],
                "shortfall_date": s_row["transaction_date"],
                "reimbursement_row_id": r_row["id"],
                "reimbursement_date": r_row["transaction_date"],
                "apartmentId": s_row["apartmentId"],
                "amount_applied": applied,
            }
        )

        if s_row["contribution_shortfall"] == 0:
            s_idx += 1
        if r_row["reimbursement_due"] == 0:
            r_idx += 1

    for s_row in shortfall_rows:
        conn.execute(
            "UPDATE monthly_activity SET contribution_shortfall = ? WHERE id = ?",
            (s_row["contribution_shortfall"], s_row["id"]),
        )

    for r_row in reimb_rows:
        conn.execute(
            "UPDATE monthly_activity SET reimbursement_due = ? WHERE id = ?",
            (r_row["reimbursement_due"], r_row["id"]),
        )

    return {
        "total_allocated": total_allocated,
        "allocations_count": len(allocations),
        "allocations": allocations,
        "earliest_affected_year_month": earliest_ym,
    }


def set_apartment_due(
    db_path: Path,
    apartment_id: str,
    effective_from: str,
    monthly_due: float,
    notes: str | None = None,
) -> dict[str, Any]:
    init_db(db_path)
    due_val = _round_money(monthly_due)
    affected_ym = _year_month_from_date(effective_from)

    with get_connection(db_path) as conn:
        conn.execute(
            """
            UPDATE apartment_dues_scd
            SET effective_to = date(?, '-1 day')
            WHERE apartmentId = ?
              AND effective_to IS NULL
              AND effective_from <= ?
            """,
            (effective_from, apartment_id, effective_from),
        )
        cur = conn.execute(
            """
            INSERT INTO apartment_dues_scd (
                apartmentId, effective_from, effective_to, monthly_due, notes
            )
            VALUES (?, ?, NULL, ?, ?)
            """,
            (apartment_id, effective_from, due_val, notes),
        )
        _refresh_month_aggregates_and_cascade(conn, start_year_month=affected_ym)
        conn.commit()

    return {
        "scd_id": cur.lastrowid,
        "apartmentId": apartment_id,
        "effective_from": effective_from,
        "monthly_due": due_val,
    }


def get_active_due(db_path: Path, apartment_id: str, as_of_date: str) -> float:
    init_db(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT monthly_due
            FROM apartment_dues_scd
            WHERE apartmentId = ?
              AND effective_from <= ?
              AND (effective_to IS NULL OR effective_to >= ?)
            ORDER BY effective_from DESC, id DESC
            LIMIT 1
            """,
            (apartment_id, as_of_date, as_of_date),
        ).fetchone()
        return _round_money(row["monthly_due"]) if row else 0.0


def record_activity(
    db_path: Path,
    transaction_date: str,
    apartment_id: str,
    contribution_amount: float = 0.0,
    expense_amount: float = 0.0,
    reimbursement_due: float = 0.0,
    expected_due: float | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    init_db(db_path)
    contrib_val = _round_money(contribution_amount)
    expense_val = _round_money(expense_amount)
    reimb_val = _round_money(reimbursement_due)
    tx_ym = _year_month_from_date(transaction_date)

    ## Safety checks/ Guardrails
    if contrib_val > 0 and expense_val > 0:
        raise ValueError(
            "An activity must be either a contribution or an expense, not both."
        )

    if contrib_val < 0 or expense_val < 0:
        raise ValueError("contribution_amount and expense_amount must be >= 0")

    if reimbursement_due is not None and reimbursement_due > 0:
        reimb_val = _round_money(reimbursement_due)
        if reimb_val < 0:
            raise ValueError("reimbursement_due must be >= 0")
    elif expense_val > 0:
        reimb_val = expense_val
    else:
        reimb_val = 0.0

    with get_connection(db_path) as conn:
        if expected_due is not None:
            due_val = _round_money(expected_due)
        else:
            due_row = conn.execute(
                """
                SELECT monthly_due
                FROM apartment_dues_scd
                WHERE apartmentId = ?
                  AND effective_from <= ?
                  AND (effective_to IS NULL OR effective_to >= ?)
                ORDER BY effective_from DESC, id DESC
                LIMIT 1
                """,
                (apartment_id, transaction_date, transaction_date),
            ).fetchone()
            due_val = _round_money(due_row["monthly_due"]) if due_row else 0.0

        shortfall_val = _round_money(max(0.0, due_val - contrib_val)) if contrib_val > 0 else 0.0

        cur = conn.execute(
            """
            INSERT INTO monthly_activity (
                transaction_date, apartmentId, contribution_amount,
                contribution_shortfall, expense_amount, reimbursement_due, notes
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                transaction_date,
                apartment_id,
                contrib_val,
                shortfall_val,
                expense_val,
                reimb_val,
                notes,
            ),
        )
        row_id = cur.lastrowid

        fifo_result = _reconcile_fifo_in_tx(conn, apartment_id=apartment_id)
        earliest_ym = fifo_result["earliest_affected_year_month"]
        cascade_start = min(tx_ym, earliest_ym) if earliest_ym else tx_ym

        _refresh_month_aggregates_and_cascade(
            conn,
            start_year_month=cascade_start,
            recompute_activity_from=cascade_start,
        )
        conn.commit()

        balance_row = dict(
            conn.execute(
                "SELECT * FROM monthly_balance WHERE year_month = ?",
                (tx_ym,),
            ).fetchone()
        )

    return {
        "row_id": row_id,
        "apartmentId": apartment_id,
        "transaction_date": transaction_date,
        "year_month": tx_ym,
        "expected_due": due_val,
        "contribution_amount": contrib_val,
        "contribution_shortfall_recorded": shortfall_val,
        "expense_amount": expense_val,
        "reimbursement_due_recorded": reimb_val,
        "fifo_reconciliation": {
            "total_allocated": fifo_result["total_allocated"],
            "allocations_count": fifo_result["allocations_count"],
            "allocations": fifo_result["allocations"],
        },
        "society_monthly_balance": balance_row,
    }


def reconcile_fifo(db_path: Path, apartment_id: str | None = None) -> dict[str, Any]:
    init_db(db_path)
    with get_connection(db_path) as conn:
        fifo_result = _reconcile_fifo_in_tx(conn, apartment_id=apartment_id)
        earliest_ym = fifo_result["earliest_affected_year_month"]
        if earliest_ym:
            _refresh_month_aggregates_and_cascade(
                conn,
                start_year_month=earliest_ym,
                recompute_activity_from=earliest_ym,
            )
        conn.commit()

    return {
        "total_allocated": fifo_result["total_allocated"],
        "allocations_count": fifo_result["allocations_count"],
        "allocations": fifo_result["allocations"],
    }


def set_closing_balance(
    db_path: Path,
    year_month: str,
    closing_cash_balance: float,
    notes: str | None = None,
) -> dict[str, Any]:
    """
    Sets the society-level closing_cash_balance for year_month (YYYY-MM) and
    cascades opening_cash_balance forward to subsequent months only.
    Does not mutate prior months or deduct reimbursements paid from closing cash.
    """
    init_db(db_path)
    closing_val = _round_money(closing_cash_balance)

    with get_connection(db_path) as conn:
        _ensure_monthly_balance_row(conn, year_month)
        if notes is not None:
            conn.execute(
                """
                UPDATE monthly_balance
                SET closing_cash_balance = ?,
                    closing_anchored = 1,
                    notes = ?,
                    updated_at = datetime('now')
                WHERE year_month = ?
                """,
                (closing_val, notes, year_month),
            )
        else:
            conn.execute(
                """
                UPDATE monthly_balance
                SET closing_cash_balance = ?,
                    closing_anchored = 1,
                    updated_at = datetime('now')
                WHERE year_month = ?
                """,
                (closing_val, year_month),
            )

        _refresh_month_aggregates_and_cascade(conn, start_year_month=year_month)
        conn.commit()

        updated_row = dict(
            conn.execute(
                "SELECT * FROM monthly_balance WHERE year_month = ?",
                (year_month,),
            ).fetchone()
        )

    return {
        "year_month": year_month,
        "closing_cash_balance": closing_val,
        "society_monthly_balance": updated_row,
    }


def get_monthly_balance(db_path: Path, year_month: str) -> dict[str, Any]:
    init_db(db_path)
    with get_connection(db_path) as conn:
        _ensure_monthly_balance_row(conn, year_month)
        _refresh_month_aggregates_and_cascade(conn, start_year_month=year_month)
        conn.commit()
        row = conn.execute(
            "SELECT * FROM monthly_balance WHERE year_month = ?",
            (year_month,),
        ).fetchone()
        return dict(row) if row else {}

def list_reimbursement_activities(
    db_path: Path,
    apartment_id: str | None = None,
    year_month: str | None = None,
    transaction_date: str | None = None,
    only_open: bool = False,
) -> list[dict[str, Any]]:
    """List monthly_activity rows so an agent can locate the right row_id before updating."""
    init_db(db_path)
    clauses: list[str] = []
    params: list[Any] = []

    if apartment_id:
        clauses.append("apartmentId = ?")
        params.append(apartment_id)
    if year_month:
        clauses.append("substr(transaction_date, 1, 7) = ?")
        params.append(year_month)
    if transaction_date:
        clauses.append("transaction_date = ?")
        params.append(transaction_date)
    if only_open:
        clauses.append("reimbursement_due > 0")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT id, transaction_date, apartmentId, contribution_amount,
                   contribution_shortfall, expense_amount, reimbursement_due, notes
            FROM monthly_activity
            {where_sql}
            ORDER BY transaction_date ASC, id ASC
            """,
            params,
        ).fetchall()
        return [dict(r) for r in rows]


def update_reimbursement_due(
    db_path: Path,
    reimbursement_due: float,
    row_id: int | None = None,
    apartment_id: str | None = None,
    transaction_date: str | None = None,
    year_month: str | None = None,
    notes_contains: str | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    """
    Updates reimbursement_due on a monthly_activity row (resolved by row_id or
    matching filters), increments total_reimbursements_paid on monthly_balance when
    reimbursement_due decreases, re-runs FIFO reconciliation, and refreshes
    monthly_balance from the earliest affected month onward.
    Never mutates expense_amount or deducts reimbursements from closing_cash_balance.
    """
    init_db(db_path)
    new_reimb = _round_money(reimbursement_due)
    if new_reimb < 0:
        raise ValueError("reimbursement_due must be >= 0")

    with get_connection(db_path) as conn:
        if row_id is not None:
            logger.info(f"Looking up monthly_activity row by row_id: {row_id}")
            candidates = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, transaction_date, apartmentId, reimbursement_due, expense_amount, notes
                    FROM monthly_activity
                    WHERE id = ?
                    """,
                    (row_id,),
                ).fetchall()
            ]
            logger.info(f"Found {len(candidates)} candidates for row_id {row_id}")
        else:
            logger.info(f"No row_id provided, filtering by other params")
            clauses: list[str] = []
            params: list[Any] = []
            if apartment_id:
                clauses.append("apartmentId = ?")
                params.append(apartment_id)
            if transaction_date:
                clauses.append("transaction_date = ?")
                params.append(transaction_date)
            if year_month:
                clauses.append("substr(transaction_date, 1, 7) = ?")
                params.append(year_month)
            if notes_contains:
                clauses.append("LOWER(COALESCE(notes, '')) LIKE ?")
                params.append(f"%{notes_contains.lower()}%")

            if not clauses:
                raise ValueError(
                    "Provide row_id or at least one filter (apartment_id, transaction_date, year_month, notes_contains)."
                )

            where_sql = " AND ".join(clauses)
            logger.info(f"Looking up monthly_activity row by filters: {where_sql} with params {params}")
            candidates = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT id, transaction_date, apartmentId, reimbursement_due, expense_amount, notes
                    FROM monthly_activity
                    WHERE {where_sql}
                    ORDER BY transaction_date ASC, id ASC
                    """,
                    params,
                ).fetchall()
            ]

            logger.info(f"Found {len(candidates)} candidates for filters: {where_sql} with params {params}")

        if not candidates:
            return {
                "status": "not_found",
                "message": "No matching monthly_activity row found.",
            }

        if len(candidates) > 1:
            return {
                "status": "ambiguous",
                "message": "Multiple monthly_activity rows matched; specify row_id or narrow filters.",
                "candidates": candidates,
            }

        logger.info(f"Identified one candidate activity - {candidates[0]}")

        target = candidates[0]
        target_id = int(target["id"])
        apt_id = str(target["apartmentId"])
        tx_date = str(target["transaction_date"])
        row_ym = _year_month_from_date(tx_date)
        prev_reimb = _round_money(target["reimbursement_due"])
        paid_delta = _round_money(max(0.0, prev_reimb - new_reimb))

        if notes is not None:
            logger.info(f"Updating reimbursement_due and notes for row_id {target_id}: new_reimb={new_reimb}, notes={notes}")
            conn.execute(
                """
                UPDATE monthly_activity
                SET reimbursement_due = ?, notes = ?
                WHERE id = ?
                """,
                (new_reimb, notes, target_id),
            )
        else:
            logger.info(f"Updating reimbursement_due for row_id {target_id}: new_reimb={new_reimb}")
            conn.execute(
                """
                UPDATE monthly_activity
                SET reimbursement_due = ?
                WHERE id = ?
                """,
                (new_reimb, target_id),
            )

        _ensure_monthly_balance_row(conn, row_ym)
        if paid_delta > 0:
            logger.info(f"Incrementing total_reimbursements_paid by {paid_delta} for year_month {row_ym}")
            conn.execute(
                """
                UPDATE monthly_balance
                SET total_reimbursements_paid = ROUND(total_reimbursements_paid + ?, 2),
                    updated_at = datetime('now')
                WHERE year_month = ?
                """,
                (paid_delta, row_ym),
            )

        logger.info(f"Reconciling FIFO for apartment_id {apt_id}")
        fifo_result = _reconcile_fifo_in_tx(conn, apartment_id=apt_id)
        earliest_ym = fifo_result["earliest_affected_year_month"]
        cascade_start = min(row_ym, earliest_ym) if earliest_ym else row_ym

        logger.info(f"Refreshing month aggregates and cascading from year_month {cascade_start}")
        _refresh_month_aggregates_and_cascade(
            conn,
            start_year_month=cascade_start,
            recompute_activity_from=cascade_start,
        )
        conn.commit()

        updated_row = dict(
            conn.execute(
                "SELECT * FROM monthly_activity WHERE id = ?",
                (target_id,),
            ).fetchone()
        )
        balance_row = dict(
            conn.execute(
                "SELECT * FROM monthly_balance WHERE year_month = ?",
                (row_ym,),
            ).fetchone()
        )

    return {
        "status": "updated",
        "row_id": target_id,
        "apartmentId": apt_id,
        "year_month": row_ym,
        "previous_reimbursement_due": prev_reimb,
        "new_reimbursement_due": new_reimb,
        "reimbursement_paid_recorded": paid_delta,
        "activity_row": updated_row,
        "fifo_reconciliation": {
            "total_allocated": fifo_result["total_allocated"],
            "allocations_count": fifo_result["allocations_count"],
            "allocations": fifo_result["allocations"],
        },
        "society_monthly_balance": balance_row,
    }