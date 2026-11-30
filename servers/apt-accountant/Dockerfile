FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app/servers/accountant
COPY servers/accountant/pyproject.toml ./
RUN uv sync --frozen --no-dev --no-install-project

COPY servers/accountant/src ./src
RUN uv sync --frozen --no-dev

FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONUNBUFFERED=1 \
    PATH="/app/servers/accountant/.venv/bin:$PATH" \
    MCP_TRANSPORT="streamable-http" \
    MCP_HOST="0.0.0.0" \
    MCP_PORT="8000" \
    MCP_PATH="/mcp" \
    APARTMENT_DB_PATH="/data/apartment.db" \
    REPORTS_DIR="/reports"

WORKDIR /app/servers/accountant
COPY --from=builder /app/servers/accountant/.venv /app/servers/accountant/.venv
COPY --from=builder /app/servers/accountant/src /app/servers/accountant/src

EXPOSE 8000
CMD ["python", "-m", "accountant_mcp.server"]