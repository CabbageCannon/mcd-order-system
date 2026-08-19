"""Read and save a redacted official MCP ``tools/list`` schema snapshot.

This inspector only performs initialize, notifications/initialized and
tools/list through ``McDonaldsMCPClient``. It has no create-order code path.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.integrations.mcd_mcp.client import McDonaldsMCPClient
from app.integrations.mcd_mcp.errors import McpError

SENSITIVE_KEYS = {"authorization", "token", "api_key", "apikey", "password", "secret"}


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: "[REDACTED]" if key.lower() in SENSITIVE_KEYS else redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str) and settings.mcd_mcp_token:
        return value.replace(settings.mcd_mcp_token, "[REDACTED]")
    return value


def print_tool(tool) -> None:
    properties = tool.input_schema.get("properties", {})
    required = tool.input_schema.get("required", [])
    print(f"\nTool: {tool.name}")
    print(f"Description: {tool.description}")
    print("Required:", ", ".join(required) if required else "(none)")
    if not isinstance(properties, dict):
        print("Properties: (unreadable)")
        return
    for name, schema in properties.items():
        field = schema if isinstance(schema, dict) else {}
        details = [f"type={field.get('type', 'unknown')}"]
        if field.get("description"):
            details.append(f"description={field['description']}")
        if "enum" in field:
            details.append(f"enum={field['enum']}")
        if "default" in field:
            details.append(f"default={field['default']}")
        print(f"  - {name}: {'; '.join(details)}")


async def main() -> int:
    if not settings.mcd_mcp_token:
        print("INSPECTOR SKIPPED: MCD_MCP_TOKEN is empty in backend/.env.")
        return 0
    try:
        tools = await McDonaldsMCPClient(settings).list_tools()
    except McpError as error:
        print(f"INSPECTOR FAILED: {error.code}")
        return 1
    snapshot = {"tools": [
        {"name": tool.name, "description": tool.description, "inputSchema": tool.input_schema}
        for tool in tools
    ]}
    output_dir = Path(__file__).resolve().parents[2] / ".runtime"
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / "mcd-tools-schema.json"
    output_path.write_text(json.dumps(redact(snapshot), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"MCP CONNECTED: {len(tools)} tools")
    for tool in tools:
        print_tool(tool)
    print(f"Saved redacted schema: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
