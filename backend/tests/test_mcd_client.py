from __future__ import annotations

import asyncio

import httpx
import pytest

from app.core.config import Settings
from app.integrations.mcd_mcp.client import McDonaldsMCPClient
from app.integrations.mcd_mcp.errors import McpConnectionError


def test_remote_protocol_disconnect_becomes_a_safe_retryable_mcp_error(monkeypatch):
    class DisconnectingClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

        async def post(self, *args, **kwargs):
            raise httpx.RemoteProtocolError("")

    monkeypatch.setattr("app.integrations.mcd_mcp.client.httpx.AsyncClient", lambda **kwargs: DisconnectingClient())
    client = McDonaldsMCPClient(Settings(_env_file=None, mcd_mcp_token="unit-test-token", mcd_read_retry_attempts=1))
    with pytest.raises(McpConnectionError) as error:
        asyncio.run(client._request("tools/list", {}, retry=True))
    assert "RemoteProtocolError" in error.value.message
    assert "unit-test-token" not in error.value.message


def test_initialized_notification_retries_transient_transport_errors(monkeypatch):
    class Response:
        headers = {}

        def raise_for_status(self):
            return None

    class FlakyClient:
        attempts = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

        async def post(self, *args, **kwargs):
            FlakyClient.attempts += 1
            if FlakyClient.attempts == 1:
                raise httpx.ConnectError("temporary")
            return Response()

    monkeypatch.setattr("app.integrations.mcd_mcp.client.httpx.AsyncClient", lambda **kwargs: FlakyClient())
    client = McDonaldsMCPClient(Settings(_env_file=None, mcd_mcp_token="unit-test-token", mcd_read_retry_attempts=2))
    asyncio.run(client._notify("notifications/initialized", {}))
    assert FlakyClient.attempts == 2
