from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS apartment_dues_scd (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    apartment_id TEXT NOT NULL,
    monthly_due REAL NOT NULL CHECK (monthly_due >= 0),
    effective_from TEXT NOT NULL,
    effective_to TEXT
);

CREATE INDEX IF NOT EXISTS idx_dues_scd_apt_period
    ON apartment_dues_scd (apartment_id, effective_from);

-- Strictly append-only event log: rows are never updated or deleted.
-- actor_type and actor_ref record whether an entry came from a human, an AI agent,
-- or an automated ledger process (such as surplus reallocation).
CREATE TABLE IF NOT EXISTS monthly_activity (
    row_id INTEGER PRIMARY KEY AUTOINCREMENT,
    activity_type TEXT NOT NULL CHECK (
        activity_type IN ('contribution', 'expense', 'reimbursement', 'reallocation')
    ),
    actor_type TEXT NOT NULL DEFAULT 'human' CHECK (
        actor_type IN ('human', 'agent', 'process')
    ),
    actor_ref TEXT,
    fund_type TEXT NOT NULL DEFAULT 'maintenance' CHECK (
        fund_type IN ('maintenance', 'special_project', 'corpus')
    ),
    project_ref TEXT,
    transaction_date TEXT NOT NULL,
    month_year TEXT NOT NULL,
    apartmentId TEXT NOT NULL,
    contribution_amount REAL NOT NULL DEFAULT 0.0 CHECK (contribution_amount >= 0),
    expense_amount REAL NOT NULL DEFAULT 0.0 CHECK (expense_amount >= 0),
    reimbursement_due REAL NOT NULL DEFAULT 0.0 CHECK (reimbursement_due >= 0),
    reimbursement_paid REAL NOT NULL DEFAULT 0.0 CHECK (reimbursement_paid >= 0),
    reallocated_amount REAL NOT NULL DEFAULT 0.0 CHECK (reallocated_amount >= 0),
    source_row_id INTEGER REFERENCES monthly_activity(row_id),
    target_row_id INTEGER REFERENCES monthly_activity(row_id),
    notes TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_activity_apt_month
    ON monthly_activity (apartmentId, month_year);

CREATE INDEX IF NOT EXISTS idx_activity_actor
    ON monthly_activity (actor_type, transaction_date);

CREATE INDEX IF NOT EXISTS idx_activity_fund_type
    ON monthly_activity (fund_type, month_year);

CREATE INDEX IF NOT EXISTS idx_activity_target_row
    ON monthly_activity (target_row_id);

CREATE INDEX IF NOT EXISTS idx_activity_source_row
    ON monthly_activity (source_row_id);

CREATE TABLE IF NOT EXISTS apartment_monthly_balance (
    month_year TEXT NOT NULL,
    apartmentId TEXT NOT NULL,
    expected_due REAL NOT NULL DEFAULT 0.0,
    total_contributions REAL NOT NULL DEFAULT 0.0,
    reallocated_in REAL NOT NULL DEFAULT 0.0,
    shortfall_amount REAL NOT NULL DEFAULT 0.0,
    surplus_amount REAL NOT NULL DEFAULT 0.0,
    total_expenses REAL NOT NULL DEFAULT 0.0,
    total_reimbursement_due REAL NOT NULL DEFAULT 0.0,
    total_reimbursement_paid REAL NOT NULL DEFAULT 0.0,
    PRIMARY KEY (month_year, apartmentId)
);

CREATE TABLE IF NOT EXISTS society_monthly_cashflow (
    month_year TEXT PRIMARY KEY,
    opening_cash_balance REAL NOT NULL DEFAULT 0.0,
    total_contributions REAL NOT NULL DEFAULT 0.0,
    total_expenses REAL NOT NULL DEFAULT 0.0,
    total_reimbursements_paid REAL NOT NULL DEFAULT 0.0,
    closing_cash_balance REAL NOT NULL DEFAULT 0.0,
    closing_anchored INTEGER NOT NULL DEFAULT 0 CHECK (closing_anchored IN (0, 1))
);
"""


def get_connection(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)
    conn.commit()