import logging
from mcp.server import MCPServer

from .config import Settings
from .db import init_db
from .ledger import (
    get_monthly_balance,
    list_reimbursement_activities,
    reconcile_fifo,
    record_activity,
    set_apartment_due,
    set_closing_balance,
    update_reimbursement_due,
)
from .reports import generate_monthly_report

logger = logging.getLogger("apt_accountant_mcp")

settings = Settings.from_environment()
init_db(settings.apartment_db_path)

mcp = MCPServer("apt-accountant-mcp")


@mcp.tool()
def set_monthly_due(
    apartment_id: str,
    effective_from: str,
    monthly_due: float,
    notes: str | None = None,
) -> dict:
    """Set or update the monthly maintenance due for an apartment using SCD effective dating (YYYY-MM-DD)."""
    return set_apartment_due(
        db_path=settings.apartment_db_path,
        apartment_id=apartment_id,
        effective_from=effective_from,
        monthly_due=monthly_due,
        notes=notes,
    )


@mcp.tool()
def log_monthly_activity(
    transaction_date: str,
    apartment_id: str,
    contribution_amount: float = 0.0,
    expense_amount: float = 0.0,
    reimbursement_due: float = 0.0,
    expected_due: float | None = None,
    notes: str | None = None,
) -> dict:
    """Record apartment ledger activity.
       This method also performs run FIFO reconciliation, and refresh society monthly balances."""
    return record_activity(
        db_path=settings.apartment_db_path,
        transaction_date=transaction_date,
        apartment_id=apartment_id,
        contribution_amount=contribution_amount,
        expense_amount=expense_amount,
        reimbursement_due=reimbursement_due,
        expected_due=expected_due,
        notes=notes,
    )


@mcp.tool()
def find_reimbursement_activities(
    apartment_id: str | None = None,
    year_month: str | None = None,
    transaction_date: str | None = None,
    only_open: bool = False,
) -> list[dict]:
    """Search monthly_activity rows by apartment, YYYY-MM month, date, or open reimbursement status to locate row_id."""
    return list_reimbursement_activities(
        db_path=settings.apartment_db_path,
        apartment_id=apartment_id,
        year_month=year_month,
        transaction_date=transaction_date,
        only_open=only_open,
    )


@mcp.tool()
def update_activity_reimbursement_due(
    reimbursement_due: float,
    row_id: int | None = None,
    apartment_id: str | None = None,
    transaction_date: str | None = None,
    year_month: str | None = None,
    notes_contains: str | None = None,
    notes: str | None = None,
) -> dict:
    """Update reimbursement_due on a monthly_activity row, track paid delta, re-run FIFO, and refresh monthly balances."""
    return update_reimbursement_due(
        db_path=settings.apartment_db_path,
        reimbursement_due=reimbursement_due,
        row_id=row_id,
        apartment_id=apartment_id,
        transaction_date=transaction_date,
        year_month=year_month,
        notes_contains=notes_contains,
        notes=notes,
    )


@mcp.tool()
def run_fifo_reconciliation(apartment_id: str | None = None) -> dict:
    """Allocate oldest reimbursement_due against oldest contribution_shortfall (transaction_date ASC, id ASC)."""
    return reconcile_fifo(
        db_path=settings.apartment_db_path,
        apartment_id=apartment_id,
    )


@mcp.tool()
def set_society_closing_balance(
    year_month: str,
    closing_cash_balance: float,
    notes: str | None = None,
) -> dict:
    """Pin the society closing cash balance for a YYYY-MM month and cascade forward to subsequent months."""
    return set_closing_balance(
        db_path=settings.apartment_db_path,
        year_month=year_month,
        closing_cash_balance=closing_cash_balance,
        notes=notes,
    )


@mcp.tool()
def get_society_monthly_balance(year_month: str) -> dict:
    """Get the society-level monthly_balance cash and obligation summary for a YYYY-MM month."""
    return get_monthly_balance(
        db_path=settings.apartment_db_path,
        year_month=year_month,
    )


@mcp.tool()
def export_monthly_report(year_month: str, apartment_id: str | None = None) -> dict:
    """Generate a formatted Excel (.xlsx) report for a given YYYY-MM month and return its file path."""
    report_path = generate_monthly_report(
        db_path=settings.apartment_db_path,
        reports_dir=settings.reports_dir,
        year_month=year_month,
        apartment_id=apartment_id,
    )
    return {
        "report_path": str(report_path),
        "year_month": year_month,
        "apartmentId": apartment_id,
    }


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if settings.mcp_transport in ("http", "streamable-http"):
        logger.info(
            "Starting apt-accountant-mcp on %s:%s%s",
            settings.mcp_host,
            settings.mcp_port,
            settings.mcp_path,
        )
        mcp.run(
            transport="streamable-http",
            host=settings.mcp_host,
            port=settings.mcp_port,
            path=settings.mcp_path,
        )
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()