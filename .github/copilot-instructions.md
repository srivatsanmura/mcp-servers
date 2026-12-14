# Project instructions

## Repository

- This is a Python 3.12+ uv workspace for multiple MCP servers.
- Use `uv` and the workspace configuration in `pyproject.toml`; do not add packages or tooling outside the relevant server's `pyproject.toml`.
- Run project commands from the repository root unless a server README defines a narrower command.
- Keep changes scoped to the server or shared surface being modified. Avoid unrelated fixes.

## Layout

- `servers/<server>/src/<package>/` contains application code.
- `servers/<server>/tests/` contains pytest tests.
- MCP tools belong in `server.py`; database access belongs in `db.py`; domain operations belong in `ledger.py` or the server's equivalent module.
- Do not import from or write to `tests/` from production code.
- Preserve package-relative imports and existing module names.

## Apt accountant

- Treat `servers/apt-accountant/src/apt_accountant_mcp/ledger.py` and `db.py` as the source of truth for the append-only ledger model and SQLite schema.
- Ledger activity is event-based: add rows to `monthly_activity` rather than updating or deleting historical activity rows.
- Keep `fund_type` limited to `maintenance`, `special_project`, or `corpus`; keep `actor_type` limited to `human`, `agent`, or `process`.
- Use `YYYY-MM-DD` for `transaction_date` and `effective_from`/`effective_to`, and `YYYY-MM` for `month_year`.
- Use parameterized SQLite queries. Use `_round_money`-style rounding for money values and preserve two-decimal accounting behavior.
- Rebuild projection tables with `rebuild_projections(conn)` after ledger mutations; do not maintain apartment or society projections independently.
- Reimbursements and reallocations must reference valid source or target rows and must not exceed remaining due or surplus.
- Reuse existing SCD effective-dating behavior for apartment dues. Do not infer dues from a row whose date range does not contain the accounting period.
- Update both the MCP tool surface and report/export code when adding or changing ledger operations.

## Validation and tests

- Run the smallest relevant test file first:
  - `uv run --project servers/apt-accountant pytest -q servers/apt-accountant/tests`
  - `uv run --project servers/weather pytest -q servers/weather/tests`
- Add or update pytest coverage for behavior changes. Use `tmp_path` and `init_db`/fixture setup rather than a repository database.
- Verify SQLite behavior by querying through `sqlite3.Row` connections and test append-only, effective-date, rounding, reimbursement, and projection invariants.
- If a focused test is unavailable, add one before relying on the change.
- Report test failures and baseline incompatibilities explicitly; do not describe a failing change as successful.

## Known apt-accountant consistency issue

- The apt-accountant ledger implementation and schema are not fully aligned with older tests and modules.
- `ledger.py` currently exposes functions such as `record_contribution`, `record_expense`, `record_reimbursement`, `reallocate_surplus`, and `list_unpaid_reimbursements`.
- Older code and tests still reference names such as `record_activity`, `get_active_due`, `get_monthly_balance`, `monthly_balance`, and `contribution_shortfall`.
- Before making unrelated changes, identify and repair or deliberately migrate the affected API/schema surface so `ledger.py`, `db.py`, `server.py`, `reports.py`, and tests agree.
