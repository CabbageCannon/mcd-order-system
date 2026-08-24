from __future__ import annotations

import bcrypt

from app.core.config import BACKEND_ENV_PATH, DEFAULT_JWT_SECRET, Settings, admin_password_hash_issue


def test_settings_uses_explicit_backend_env_path():
    assert BACKEND_ENV_PATH.name == ".env"
    assert BACKEND_ENV_PATH.parent.name == "backend"
    assert Settings.model_config["env_file"] == BACKEND_ENV_PATH


def test_hash_quotes_are_normalized_and_python_bytes_literal_is_rejected():
    password_hash = bcrypt.hashpw(b"test-password", bcrypt.gensalt()).decode()
    quoted = Settings(_env_file=None, admin_password_hash=f'"{password_hash}"')
    assert quoted.admin_password_hash == password_hash
    assert admin_password_hash_issue(quoted.admin_password_hash) is None
    invalid = Settings(_env_file=None, admin_password_hash='b"$2b$12$not-a-real-hash"')
    assert invalid.admin_password_source == "HASH_INVALID"


def test_safe_summary_has_only_configuration_state():
    summary = Settings(_env_file=None, jwt_secret=DEFAULT_JWT_SECRET).safe_summary()
    assert summary["jwt_secret_using_default"] is True
    assert "jwt_secret" not in summary
