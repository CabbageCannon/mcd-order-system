from __future__ import annotations

from datetime import UTC, datetime, timedelta

import bcrypt
import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import AdminPasswordHashFormatError, Settings, settings
from app.core.errors import BusinessError

_bearer = HTTPBearer(auto_error=False)


def verify_admin_password(password: str, config: Settings | None = None) -> bool:
    active_config = config or settings
    try:
        return bcrypt.checkpw(password.encode("utf-8"), active_config.runtime_admin_password_hash)
    except AdminPasswordHashFormatError:
        raise
    except ValueError:
        return False


def create_access_token(subject: str) -> str:
    expires_at = datetime.now(UTC) + timedelta(minutes=settings.jwt_expire_minutes)
    return jwt.encode({"sub": subject, "exp": expires_at}, settings.jwt_secret, algorithm="HS256")


def require_admin(credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> str:
    if credentials is None:
        raise BusinessError("ADMIN_AUTH_REQUIRED", "请先登录管理员账号。", 401)
    try:
        payload = jwt.decode(credentials.credentials, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError as error:
        raise BusinessError("ADMIN_AUTH_INVALID", "登录已失效，请重新登录。", 401) from error
    if payload.get("sub") != settings.admin_username:
        raise BusinessError("ADMIN_AUTH_INVALID", "管理员身份无效。", 401)
    return settings.admin_username
