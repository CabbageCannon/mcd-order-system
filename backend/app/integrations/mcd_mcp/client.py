from __future__ import annotations

import asyncio
import json
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from app.core.config import Settings, settings
from app.integrations.mcd_mcp.errors import (
    McpConfigurationError, McpConnectionError, McpCreateUnknownResultError, McpProtocolError,
)
from app.integrations.mcd_mcp.schemas import McpClientProtocol, McpToolDefinition


def _redact(value: str, secret: str) -> str:
    return value.replace(secret, "[REDACTED]") if secret else value


def _connection_error_message(error: Exception | None, secret: str) -> str:
    """Keep transport errors useful when ``str(httpx_error)`` is blank."""
    if error is None:
        return "MCP request failed."
    detail = str(error).strip() or f"{type(error).__name__} while contacting the MCP server."
    return _redact(detail, secret)


def _json_from_sse(payload: str) -> dict[str, Any]:
    for line in payload.splitlines():
        if line.startswith("data:"):
            try:
                candidate = json.loads(line.removeprefix("data:").strip())
            except json.JSONDecodeError:
                continue
            if isinstance(candidate, dict):
                return candidate
    raise McpProtocolError("MCP returned an SSE response without a JSON-RPC message.")


@dataclass
class McpHealth:
    connected: bool = False
    tools: list[McpToolDefinition] = field(default_factory=list)
    error: str | None = None
    checked_at: datetime | None = None


class McDonaldsMCPClient(McpClientProtocol):
    """Minimal Streamable HTTP JSON-RPC client; credentials never leave this module."""

    is_live = True

    def __init__(self, config: Settings = settings) -> None:
        self._url = config.mcd_mcp_url.rstrip("/")
        self._token = config.mcd_mcp_token
        self._timeout = config.mcd_tool_timeout_seconds
        self._read_retry_attempts = max(1, config.mcd_read_retry_attempts)
        self._session_id: str | None = None
        self._initialized = False
        self._request_id = 0

    def _headers(self) -> dict[str, str]:
        if not self._token:
            raise McpConfigurationError("MCD_MCP_TOKEN is not configured.")
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    async def _request(self, method: str, params: dict[str, Any], *, retry: bool) -> dict[str, Any]:
        # Reads may be retried for transient network failures.  The caller
        # always sets retry=False for create-order, so a possible creation is
        # never replayed.
        attempts = self._read_retry_attempts if retry else 1
        last_error: Exception | None = None
        for attempt in range(attempts):
            self._request_id += 1
            payload = {"jsonrpc": "2.0", "id": self._request_id, "method": method, "params": params}
            try:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    response = await client.post(self._url, headers=self._headers(), json=payload)
                session_id = response.headers.get("Mcp-Session-Id")
                if session_id:
                    self._session_id = session_id
                response.raise_for_status()
                data = _json_from_sse(response.text) if "text/event-stream" in response.headers.get("content-type", "") else response.json()
                if not isinstance(data, dict):
                    raise McpProtocolError("MCP returned a non-object JSON-RPC payload.")
                if "error" in data:
                    error = data["error"]
                    message = error.get("message", "Unknown MCP error") if isinstance(error, dict) else str(error)
                    raise McpProtocolError(_redact(message, self._token))
                result = data.get("result")
                if not isinstance(result, dict):
                    raise McpProtocolError("MCP response did not include a result object.")
                return result
            except httpx.TransportError as error:
                last_error = error
                if attempt + 1 < attempts:
                    await asyncio.sleep(0.2 * (attempt + 1))
                    continue
            except httpx.HTTPStatusError as error:
                last_error = error
                if retry and response.status_code >= 500 and attempt + 1 < attempts:
                    await asyncio.sleep(0.2 * (attempt + 1))
                    continue
                break
            except McpProtocolError:
                raise
        message = _connection_error_message(last_error, self._token)
        raise McpConnectionError(message)

    async def _notify(self, method: str, params: dict[str, Any]) -> None:
        """Send an idempotent JSON-RPC lifecycle notification.

        ``notifications/initialized`` is not an order mutation.  Retrying it
        protects a read-only MCP session from the same transient transport
        failures already handled for tools/list and ordinary read tools.
        """
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        last_error: Exception | None = None
        for attempt in range(self._read_retry_attempts):
            try:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    response = await client.post(self._url, headers=self._headers(), json=payload)
                session_id = response.headers.get("Mcp-Session-Id")
                if session_id:
                    self._session_id = session_id
                response.raise_for_status()
                return
            except (httpx.TransportError, httpx.HTTPStatusError) as error:
                last_error = error
                if isinstance(error, httpx.HTTPStatusError) and error.response.status_code < 500:
                    break
                if attempt + 1 < self._read_retry_attempts:
                    await asyncio.sleep(0.2 * (attempt + 1))
        raise McpConnectionError(_connection_error_message(last_error, self._token)) from last_error

    async def _ensure_initialized(self) -> None:
        if self._initialized:
            return
        await self._request(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "mcd-order-agent", "version": "0.2.0"},
            },
            retry=True,
        )
        await self._notify("notifications/initialized", {})
        self._initialized = True

    async def check_connection(self) -> None:
        await self.list_tools()

    async def list_tools(self) -> list[McpToolDefinition]:
        await self._ensure_initialized()
        result = await self._request("tools/list", {}, retry=True)
        tools = result.get("tools")
        if not isinstance(tools, list):
            raise McpProtocolError("MCP tools/list response did not include tools.")
        definitions: list[McpToolDefinition] = []
        for item in tools:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                continue
            schema = item.get("inputSchema") or item.get("input_schema") or {}
            definitions.append(McpToolDefinition(item["name"], str(item.get("description", "")), schema if isinstance(schema, dict) else {}))
        return definitions

    async def call_tool(self, tool_name: str, arguments: dict[str, Any], *, is_create: bool = False) -> dict[str, Any]:
        await self._ensure_initialized()
        try:
            result = await self._request("tools/call", {"name": tool_name, "arguments": arguments}, retry=not is_create)
        except McpConnectionError as error:
            if is_create:
                raise McpCreateUnknownResultError("create-order result is unknown; it was not retried.") from error
            raise
        return _tool_content_to_object(result)


def _tool_content_to_object(result: dict[str, Any]) -> dict[str, Any]:
    if isinstance(result.get("structuredContent"), dict):
        return result["structuredContent"]
    if isinstance(result.get("data"), dict):
        return result["data"]
    content = result.get("content")
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                try:
                    parsed = json.loads(block["text"])
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict):
                    return parsed
    return result


class UnavailableMCPClient(McpClientProtocol):
    is_live = True

    async def check_connection(self) -> None:
        raise McpConfigurationError("MCD_MCP_TOKEN is not configured or live MCP tools are disabled.")

    async def list_tools(self) -> list[McpToolDefinition]:
        await self.check_connection()
        return []

    async def call_tool(self, tool_name: str, arguments: dict[str, Any], *, is_create: bool = False) -> dict[str, Any]:
        await self.check_connection()
        return {}


class McpRegistry:
    def __init__(self, client: McpClientProtocol, secret: str = "") -> None:
        self.client = client
        self._secret = secret
        self.health = McpHealth()

    async def refresh_health(self) -> McpHealth:
        try:
            tools = await self.client.list_tools()
            self.health = McpHealth(connected=True, tools=tools, checked_at=datetime.now(UTC))
        except Exception as error:  # Health must never prevent app startup.
            self.health = McpHealth(connected=False, error=_redact(str(error), self._secret), checked_at=datetime.now(UTC))
        return self.health


def build_mcp_registry(config: Settings = settings) -> McpRegistry:
    client: McpClientProtocol
    if config.enable_mcd_live_tools and config.mcd_mcp_token:
        client = McDonaldsMCPClient(config)
    else:
        client = UnavailableMCPClient()
    return McpRegistry(client, config.mcd_mcp_token)
