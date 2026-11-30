from dataclasses import dataclass
import os
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    apartment_db_path: Path
    reports_dir: Path
    mcp_transport: str
    mcp_host: str
    mcp_port: int
    mcp_path: str

    @classmethod
    def from_environment(cls) -> "Settings":
        return cls(
            apartment_db_path=Path(
                os.environ.get("APARTMENT_DB_PATH", "/data/apartment.db")
            ),
            reports_dir=Path(
                os.environ.get("REPORTS_DIR", "/reports")
            ),
            mcp_transport=os.environ.get("MCP_TRANSPORT", "streamable-http"),
            mcp_host=os.environ.get("MCP_HOST", "0.0.0.0"),
            mcp_port=int(os.environ.get("MCP_PORT", "8000")),
            mcp_path=os.environ.get("MCP_PATH", "/mcp"),
        )