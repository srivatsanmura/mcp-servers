from pathlib import Path
import sqlite3


def get_connection(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: Path) -> None:
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS apartment_dues_scd (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                apartmentId TEXT NOT NULL,
                effective_from TEXT NOT NULL,                 -- YYYY-MM-DD
                effective_to TEXT,                            -- NULL means currently active
                monthly_due REAL NOT NULL CHECK (monthly_due >= 0),
                notes TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_dues_scd_apt_dates
                ON apartment_dues_scd (apartmentId, effective_from, effective_to);

            CREATE TABLE IF NOT EXISTS monthly_activity (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                transaction_date TEXT NOT NULL,               -- YYYY-MM-DD
                apartmentId TEXT NOT NULL,
                contribution_amount REAL NOT NULL DEFAULT 0.0 CHECK (contribution_amount >= 0),
                contribution_shortfall REAL NOT NULL DEFAULT 0.0 CHECK (contribution_shortfall >= 0),
                expense_amount REAL NOT NULL DEFAULT 0.0 CHECK (expense_amount >= 0),
                reimbursement_due REAL NOT NULL DEFAULT 0.0 CHECK (reimbursement_due >= 0),
                notes TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_activity_apt_date
                ON monthly_activity (apartmentId, transaction_date);

            CREATE INDEX IF NOT EXISTS idx_activity_month
                ON monthly_activity (transaction_date);

            CREATE INDEX IF NOT EXISTS idx_activity_shortfall
                ON monthly_activity (transaction_date ASC, id ASC)
                WHERE contribution_shortfall > 0;

            CREATE INDEX IF NOT EXISTS idx_activity_reimbursement
                ON monthly_activity (transaction_date ASC, id ASC)
                WHERE reimbursement_due > 0;

            CREATE TABLE IF NOT EXISTS monthly_balance (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                year_month TEXT NOT NULL UNIQUE,                -- YYYY-MM (society-wide)
                opening_cash_balance REAL NOT NULL DEFAULT 0.0,
                total_expected_dues REAL NOT NULL DEFAULT 0.0 CHECK (total_expected_dues >= 0),
                total_contributions REAL NOT NULL DEFAULT 0.0 CHECK (total_contributions >= 0),
                total_expenses REAL NOT NULL DEFAULT 0.0 CHECK (total_expenses >= 0),
                total_reimbursements_paid REAL NOT NULL DEFAULT 0.0 CHECK (total_reimbursements_paid >= 0),
                closing_cash_balance REAL NOT NULL DEFAULT 0.0,
                outstanding_shortfalls REAL NOT NULL DEFAULT 0.0 CHECK (outstanding_shortfalls >= 0),
                outstanding_reimbursements REAL NOT NULL DEFAULT 0.0 CHECK (outstanding_reimbursements >= 0),
                closing_anchored INTEGER NOT NULL DEFAULT 0 CHECK (closing_anchored IN (0, 1)),
                notes TEXT,
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS idx_monthly_balance_ym
                ON monthly_balance (year_month);
            """
        )
        conn.commit()