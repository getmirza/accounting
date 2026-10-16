"""FastAPI server configuration."""

import dataclasses
import os
from pathlib import Path

import dotenv
from fastapi_mongo_base.core import config

dotenv.load_dotenv()


@dataclasses.dataclass
class Settings(config.Settings):
    """Application settings configuration."""

    base_dir: Path = Path(__file__).resolve().parent.parent
    base_path: str = "/api/accounting/v1"

    coverage_dir: Path = base_dir / "htmlcov"

    DATABASE_URL: str = os.getenv(
        "DATABASE_URL",
        default="sqlite+aiosqlite:///./db.sqlite3",
    )
    DATABASE_URL_SYNC: str = os.getenv(
        "DATABASE_URL_SYNC",
        default="sqlite:///./db.sqlite3",
    )

    transaction_export_max_rows: int = int(
        os.getenv("TRANSACTION_EXPORT_MAX_ROWS", "10000"),
    )

    platform_workspace_id: str | None = os.getenv("PLATFORM_WORKSPACE_ID")

    # Neon-specific database settings
    DB_POOL_SIZE: int = int(os.getenv("DB_POOL_SIZE", "5"))
    DB_MAX_OVERFLOW: int = int(os.getenv("DB_MAX_OVERFLOW", "10"))
    DB_POOL_TIMEOUT: int = int(os.getenv("DB_POOL_TIMEOUT", "20"))
    DB_POOL_RECYCLE: int = int(os.getenv("DB_POOL_RECYCLE", "300"))
    DB_STATEMENT_TIMEOUT: int = int(os.getenv("DB_STATEMENT_TIMEOUT", "30000"))

    # Environment detection
    @property
    def is_neon_database(self) -> bool:
        """Check if using Neon database."""
        return (
            "neon" in self.DATABASE_URL.lower()
            or "neon.tech" in self.DATABASE_URL.lower()
        )

    @property
    def is_serverless_environment(self) -> bool:
        """Check if running in serverless environment."""
        return self.is_neon_database or os.getenv(
            "SERVERLESS_ENVIRONMENT", ""
        ).lower() in ("true", "1", "yes")

    @classmethod
    def get_log_config(
        cls,
        console_level: str = "INFO",
        **kwargs: object,
    ) -> dict[str, object]:
        """Get logging configuration."""
        log_config = {
            "formatters": {
                "standard": {
                    "format": "[{levelname} : {filename}:{lineno} : {asctime} -> {funcName:10}] [trace={trace_id}] {message}",  # ruff:ignore[line-too-long]
                    "style": "{",
                    "defaults": {"trace_id": "-"},
                },
            },
            "handlers": {
                "console": {
                    "class": "logging.StreamHandler",
                    "level": console_level,
                    "formatter": "standard",
                },
                "file": {
                    "class": "logging.FileHandler",
                    "level": "INFO",
                    "formatter": "standard",
                    "filename": "logs/app.log",
                },
            },
            "loggers": {
                "": {
                    "handlers": [
                        "console",
                        "file",
                    ],
                    "level": "INFO",
                    "propagate": True,
                },
            },
            "version": 1,
        }
        return log_config
