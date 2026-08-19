from __future__ import annotations

import re
from functools import cached_property
from pathlib import Path

import bcrypt
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


BACKEND_DIR = Path(__file__).resolve().parents[2]
BACKEND_ENV_PATH = BACKEND_DIR / ".env"
DEFAULT_JWT_SECRET = "change-me-use-a-long-random-secret"


class AdminPasswordHashFormatError(RuntimeError):
    """Raised only for an invalid configured bcrypt hash, never for a bad login password."""


def _normalize_hash(value: str) -> str:
    candidate = value.strip()
    if len(candidate) >= 2 and candidate[0] == candidate[-1] and candidate[0] in {"'", '"'}:
        candidate = candidate[1:-1]
    return candidate


def admin_password_hash_issue(value: str) -> str | None:
    """Validate bcrypt syntax without testing or retaining an administrator password."""
    if not value:
        return None
    if value.startswith(("b'", 'b"')):
        return "ADMIN_PASSWORD_HASH must be a bcrypt string, not a Python bytes literal."
    if not re.fullmatch(r"\$2[aby]\$[0-3][0-9]\$[./A-Za-z0-9]{53}", value):
        return "ADMIN_PASSWORD_HASH is malformed."
    try:
        bcrypt.checkpw(b"", value.encode("utf-8"))
    except ValueError:
        return "ADMIN_PASSWORD_HASH is malformed."
    return None


class Settings(BaseSettings):
    """Runtime configuration read from the one explicit backend environment file."""

    model_config = SettingsConfigDict(env_file=BACKEND_ENV_PATH, env_file_encoding="utf-8", extra="ignore")

    database_url: str = "sqlite:///./data/app.db"
    jwt_secret: str = "change-me-use-a-long-random-secret"
    admin_username: str = "admin"
    admin_password: str = "change-me"
    admin_password_hash: str = ""
    frontend_url: str = "http://localhost:5173"
    jwt_expire_minutes: int = 480
    mcd_mcp_url: str = "https://mcp.mcd.cn"
    mcd_mcp_token: str = ""
    llm_provider: str = "openai-compatible"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    enable_mcd_live_tools: bool = True
    allow_live_order_creation: bool = False
    live_test_max_orders: int = 2
    min_profit_cents: int = 100
    max_agent_steps: int = 20
    mcd_tool_timeout_seconds: float = 15.0
    mcd_read_retry_attempts: int = 3
    max_order_status_query_attempts: int = 20
    allow_with_order_card_purchase: bool = False
    meal_auto_match_min_confidence: float = 0.92
    meal_auto_match_min_margin: float = 0.15
    meal_match_recall_limit: int = 10
    component_auto_match_min_score: float = 0.92
    component_auto_match_min_margin: float = 0.15
    component_match_recall_limit: int = 12

    @field_validator("admin_password_hash", mode="before")
    @classmethod
    def normalize_admin_password_hash(cls, value: object) -> str:
        return _normalize_hash(value) if isinstance(value, str) else ""

    @cached_property
    def runtime_admin_password_hash(self) -> bytes:
        """A raw development password is only transformed into a bcrypt hash in memory."""
        if self.admin_password_hash:
            if issue := admin_password_hash_issue(self.admin_password_hash):
                raise AdminPasswordHashFormatError(issue)
            return self.admin_password_hash.encode("utf-8")
        return bcrypt.hashpw(self.admin_password.encode("utf-8"), bcrypt.gensalt())

    @property
    def admin_password_source(self) -> str:
        if not self.admin_password_hash:
            return "PASSWORD"
        return "HASH_INVALID" if admin_password_hash_issue(self.admin_password_hash) else "HASH"

    def safe_summary(self) -> dict[str, str | bool]:
        return {
            "backend_env_path": str(BACKEND_ENV_PATH),
            "admin_username_configured": bool(self.admin_username),
            "admin_password_configured": bool(self.admin_password),
            "admin_password_hash_configured": bool(self.admin_password_hash),
            "admin_password_source": self.admin_password_source,
            "jwt_secret_configured": bool(self.jwt_secret),
            "jwt_secret_using_default": self.jwt_secret == DEFAULT_JWT_SECRET,
            "mcd_mcp_token_configured": bool(self.mcd_mcp_token),
            "live_order_creation": self.allow_live_order_creation,
        }


settings = Settings()
