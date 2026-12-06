from pathlib import Path
import logging

from apt_accountant_mcp.db import get_connection, init_db
from apt_accountant_mcp.ledger import (
    get_active_due,
    get_monthly_balance,
    list_reimbursement_activities,
    reconcile_fifo,
    record_activity,
    set_apartment_due,
    set_closing_balance,
    update_reimbursement_due,
)


def test_scd_dues_effective_dates_and_active_lookup(tmp_path: Path) -> None:
    db_path = tmp_path / "apartment.db"
    init_db(db_path)

    set_apartment_due(db_path, "3A", "2026-01-01", 3000.0)
    assert get_active_due(db_path, "3A", "2026-03-15") == 3000.0

    set_apartment_due(db_path, "3A", "2026-04-01", 3500.0)
    assert get_active_due(db_path, "3A", "2026-03-31") == 3000.0
    assert get_active_due(db_path, "3A", "2026-04-01") == 3500.0

    set_apartment_due(db_path, "3B", "2026-01-01", 3000.0)
    assert get_active_due(db_path, "3B", "2026-03-01") == 3000.0

    set_apartment_due(db_path, "3B", "2026-08-01", 1500.0)
    assert get_active_due(db_path, "3B", "2026-08-01") == 1500.0
    assert get_active_due(db_path, "3B", "2026-10-01") == 1500.0

def test_contribution_shortfall_and_reimbursement_payment(tmp_path: Path) -> None:
    db_path = tmp_path / "apartment.db"
    init_db(db_path)

    logging.basicConfig(level=logging.DEBUG)
    logger = logging.getLogger(__name__)

    # Set a due of 3000 for apartment 2A effective from 2026-04-01
    set_apartment_due(db_path, "2A", "2026-04-01", 3000.0)
    # record an expense of 1200 for 2A
    res = record_activity(
        db_path=db_path,
        transaction_date="2026-04-05",
        apartment_id="2A",
        contribution_amount=0.0,
        expense_amount=1200.0,
        notes="Housekeeping and maintenance",
    )

    #logger.info(f"res: {res}")

    assert res["reimbursement_due_recorded"] == 1200.0


    # record an expense activity for apartment 3A with reimbursement_due set to 0
    res = record_activity(
        db_path=db_path,
        transaction_date="2026-04-07",
        apartment_id="3A",
        contribution_amount=0.0,
        expense_amount=800.0,
        reimbursement_due=0.0,
        notes="Plumbing repair",
    )
    assert res["reimbursement_due_recorded"] == 800.0


    set_apartment_due(db_path, "2B", "2026-04-01", 3500.0)
    # Contribution of 2000 against 3500 due leaves 1500 shortfall; 
    res = record_activity(
        db_path=db_path,
        transaction_date="2026-04-10",
        apartment_id="2B",
        contribution_amount=2000.0,
        expense_amount=0.0,
        reimbursement_due=0.0,
        notes="April partial contribution",
    )
    assert res["contribution_shortfall_recorded"] == 1500.0

    # Second Contribution of 1500 against 3500 due should reset contribution_shortfall to 0
    res = record_activity(
        db_path=db_path,
        transaction_date="2026-04-12",
        apartment_id="2B",
        contribution_amount=1500.0,
        expense_amount=0.0,
        reimbursement_due=0.0,
        notes="April remaining contribution",
    )
    assert res["contribution_shortfall_recorded"] == 0.0

    # record an expense of 1200, which is less than the shortfall, so reimbursement_due should be 1200
    res = record_activity(
        db_path=db_path,
        transaction_date="2026-04-15",
        apartment_id="2B",
        contribution_amount=0.0,
        expense_amount=1200.0,
        notes="Fixing of rolling gate",
    )

    assert res["reimbursement_due_recorded"] == 1200.0
    #logger.info(f"res['fifo_reconciliation']: {res}")

    # Marking reimbursement_due down to 0 records 500 paid, without reducing closing_cash_balance
    upd = update_reimbursement_due(
        db_path=db_path,
        reimbursement_due=0.0,
        apartment_id="2B",
        row_id=res["row_id"],
        year_month="2026-04",
    )

    logger.info(f"upd: {upd}")
    assert upd["status"] == "updated"
    assert upd["reimbursement_paid_recorded"] == 1200.0
    

    bal = get_monthly_balance(db_path, "2026-04")
    # 0 + 2000 - 1200 = 800 (not 300)
    assert bal["closing_cash_balance"] == 800.0
    assert bal["total_reimbursements_paid"] == 1200.0


# def test_fifo_order_and_immutable_expense(tmp_path: Path) -> None:
#     db_path = tmp_path / "apartment.db"
#     init_db(db_path)

#     record_activity(
#         db_path=db_path,
#         transaction_date="2026-02-05",
#         apartment_id="B-202",
#         contribution_amount=1000.0,
#         notes="Feb partial due",
#     )
#     record_activity(
#         db_path=db_path,
#         transaction_date="2026-03-10",
#         apartment_id="B-202",
#         contribution_amount=0.0,
#         expense_amount=400.0,
#         reimbursement_due=1200.0,
#         notes="Mar reimbursement",
#     )

#     fifo = reconcile_fifo(db_path, apartment_id="B-202")
#     assert fifo["total_allocated"] == 1200.0

#     with get_connection(db_path) as conn:
#         rows = conn.execute(
#             """
#             SELECT id, transaction_date, contribution_shortfall, expense_amount, reimbursement_due
#             FROM monthly_activity
#             WHERE apartmentId = 'B-202'
#             ORDER BY transaction_date ASC, id ASC
#             """
#         ).fetchall()

#     assert rows[0]["contribution_shortfall"] == 300.0
#     assert rows[0]["expense_amount"] == 900.0
#     assert rows[1]["reimbursement_due"] == 0.0
#     assert rows[1]["expense_amount"] == 400.0


# def test_forward_cascade_and_closing_anchored(tmp_path: Path) -> None:
#     db_path = tmp_path / "apartment.db"
#     init_db(db_path)

#     record_activity(db_path, "2026-01-10", "A-101", contribution_amount=5000.0, expense_amount=1000.0)
#     record_activity(db_path, "2026-02-10", "A-101", contribution_amount=4000.0, expense_amount=2000.0)
#     record_activity(db_path, "2026-03-10", "A-101", contribution_amount=3000.0, expense_amount=1000.0)

#     # Pin March closing balance so cascade from Feb updates Feb and Mar opening, but preserves Mar anchored closing
#     set_closing_balance(db_path, "2026-03", 9999.0, notes="Audited bank balance")
#     set_closing_balance(db_path, "2026-02", 7000.0, notes="Feb bank statement")

#     jan_bal = get_monthly_balance(db_path, "2026-01")
#     feb_bal = get_monthly_balance(db_path, "2026-02")
#     mar_bal = get_monthly_balance(db_path, "2026-03")

#     assert jan_bal["closing_cash_balance"] == 4000.0
#     assert feb_bal["closing_cash_balance"] == 7000.0
#     assert mar_bal["opening_cash_balance"] == 7000.0
#     assert mar_bal["closing_cash_balance"] == 9999.0


# def test_ambiguous_reimbursement_update_returns_candidates(tmp_path: Path) -> None:
#     db_path = tmp_path / "apartment.db"
#     init_db(db_path)

#     record_activity(db_path, "2026-05-02", "C-303", reimbursement_due=400.0, notes="Intercom wire")
#     record_activity(db_path, "2026-05-18", "C-303", reimbursement_due=600.0, notes="Intercom battery")

#     matches = list_reimbursement_activities(db_path, apartment_id="C-303", year_month="2026-05")
#     assert len(matches) == 2

#     ambiguous = update_reimbursement_due(
#         db_path=db_path,
#         reimbursement_due=0.0,
#         apartment_id="C-303",
#         year_month="2026-05",
#     )
#     assert ambiguous["status"] == "ambiguous"
#     assert len(ambiguous["candidates"]) == 2