from __future__ import annotations

import bcrypt
import pytest
from fastapi.testclient import TestClient

from app.api import admin
from app.core import security
from app.core.config import BACKEND_ENV_PATH, AdminPasswordHashFormatError, Settings
from app.db.session import get_db
from app.integrations.mcd_mcp.client import McpRegistry
from app.integrations.mcd_mcp.fake import FakeMcDonaldsMCPClient
import app.main as main_module
from app.main import app


def make_settings(*, username: str = "owner", password: str = "fallback-password", password_hash: str = "") -> Settings:
    return Settings(
        _env_file=None,
        admin_username=username,
        admin_password=password,
        admin_password_hash=password_hash,
        jwt_secret="a-test-jwt-secret-that-is-not-the-default",
    )


@pytest.fixture()
def auth_client(db, monkeypatch):
    def build(config: Settings):
        monkeypatch.setattr(admin, "settings", config)
        monkeypatch.setattr(security, "settings", config)
        monkeypatch.setattr(main_module, "build_mcp_registry", lambda: McpRegistry(FakeMcDonaldsMCPClient()))
        app.dependency_overrides[get_db] = lambda: db
        return TestClient(app)

    yield build
    app.dependency_overrides.clear()


def login(client: TestClient, username: str, password: str):
    return client.post("/api/admin/login", json={"username": username, "password": password})


def test_login_accepts_correct_bcrypt_hash(auth_client):
    password_hash = bcrypt.hashpw(b"correct password", bcrypt.gensalt()).decode()
    with auth_client(make_settings(password="different fallback", password_hash=password_hash)) as client:
        response = login(client, "owner", "correct password")
    assert response.status_code == 200
    assert response.json()["access_token"]


def test_login_rejects_wrong_password_and_wrong_username(auth_client):
    password_hash = bcrypt.hashpw(b"correct password", bcrypt.gensalt()).decode()
    with auth_client(make_settings(password_hash=password_hash)) as client:
        wrong_password = login(client, "owner", "incorrect password")
        wrong_username = login(client, "other", "correct password")
    assert wrong_password.status_code == 401
    assert wrong_password.json()["code"] == "INVALID_CREDENTIALS"
    assert wrong_username.status_code == 401
    assert wrong_username.json()["code"] == "INVALID_CREDENTIALS"


def test_login_falls_back_to_admin_password_only_when_hash_is_empty(auth_client):
    with auth_client(make_settings(password="password with spaces ", password_hash="")) as client:
        response = login(client, "owner", "password with spaces ")
    assert response.status_code == 200


def test_password_hash_has_priority_over_admin_password(auth_client):
    password_hash = bcrypt.hashpw(b"hash password", bcrypt.gensalt()).decode()
    config = make_settings(password="raw password must be ignored", password_hash=password_hash)
    with auth_client(config) as client:
        hash_login = login(client, "owner", "hash password")
        raw_login = login(client, "owner", "raw password must be ignored")
    assert hash_login.status_code == 200
    assert raw_login.status_code == 401


def test_malformed_bcrypt_hash_has_clear_server_configuration_error(auth_client):
    config = make_settings(password_hash='b"$2b$12$not-a-real-hash"')
    assert config.admin_password_source == "HASH_INVALID"
    with auth_client(config) as client:
        response = login(client, "owner", "anything")
    assert response.status_code == 500
    assert response.json()["code"] == "ADMIN_PASSWORD_HASH_FORMAT_INVALID"


def test_explicit_backend_env_path_is_independent_of_current_directory(monkeypatch):
    monkeypatch.chdir(BACKEND_ENV_PATH.parent.parent)
    assert BACKEND_ENV_PATH.is_absolute()
    assert Settings.model_config["env_file"] == BACKEND_ENV_PATH


def test_login_token_can_access_dashboard_and_rejects_invalid_subject(auth_client):
    password_hash = bcrypt.hashpw(b"correct password", bcrypt.gensalt()).decode()
    config = make_settings(password_hash=password_hash)
    with auth_client(config) as client:
        response = login(client, "owner", "correct password")
        token = response.json()["access_token"]
        dashboard = client.get("/api/admin/dashboard", headers={"Authorization": f"Bearer {token}"})
        malformed = client.get("/api/admin/dashboard", headers={"Authorization": "Bearer not-a-jwt"})
        wrong_subject = security.create_access_token("someone-else")
        rejected_subject = client.get("/api/admin/dashboard", headers={"Authorization": f"Bearer {wrong_subject}"})
    assert dashboard.status_code == 200
    assert malformed.status_code == 401
    assert rejected_subject.status_code == 401


def test_verify_admin_password_raises_only_for_malformed_configured_hash():
    malformed = make_settings(password_hash='b"$2b$12$not-a-real-hash"')
    with pytest.raises(AdminPasswordHashFormatError):
        security.verify_admin_password("anything", malformed)


def test_mcp_status_is_cached_and_refresh_is_explicit(db, monkeypatch):
    class CountingClient(FakeMcDonaldsMCPClient):
        def __init__(self):
            super().__init__()
            self.list_calls = 0

        async def list_tools(self):
            self.list_calls += 1
            return await super().list_tools()

    config = make_settings()
    client_impl = CountingClient()
    monkeypatch.setattr(admin, "settings", config)
    monkeypatch.setattr(security, "settings", config)
    monkeypatch.setattr(main_module, "build_mcp_registry", lambda: McpRegistry(client_impl))
    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app) as client:
            token = login(client, "owner", "fallback-password").json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}
            assert client_impl.list_calls == 1  # lifespan refresh
            assert client.get("/api/admin/mcp/status", headers=headers).status_code == 200
            assert client_impl.list_calls == 1
            assert client.post("/api/admin/mcp/refresh", headers=headers).status_code == 200
            assert client_impl.list_calls == 2
    finally:
        app.dependency_overrides.clear()
