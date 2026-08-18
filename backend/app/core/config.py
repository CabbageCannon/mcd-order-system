from __future__ import annotations

from functools import cached_property

import bcrypt
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./data/app.db"
    jwt_secret: str = "change-me-use-a-long-random-secret"
    admin_username: str = "admin"
    admin_password: str = "change-me"
    admin_password_hash: str = ""
    frontend_url: str = "http://localhost:5173"
    jwt_expire_minutes: int = 480

    @cached_property
    def runtime_admin_password_hash(self) -> bytes:
        """A raw development password is only transformed into a bcrypt hash in memory."""
        if self.admin_password_hash:
            return self.admin_password_hash.encode("utf-8")
        return bcrypt.hashpw(self.admin_password.encode("utf-8"), bcrypt.gensalt())


settings = Settings()

