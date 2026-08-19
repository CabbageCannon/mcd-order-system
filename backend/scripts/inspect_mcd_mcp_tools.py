"""Read and save a redacted official MCP ``tools/list`` schema snapshot.

This inspector only performs initialize, notifications/initialized and
tools/list through ``McDonaldsMCPClient``. It has no create-order code path.
"""

from __future__ import annotations

import asyncio
import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")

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


def print_schema_node(name: str, schema: Any, *, indent: int = 0, required: bool = False) -> None:
    field = schema if isinstance(schema, dict) else {}
    details = [f"type={field.get('type', 'unknown')}"]
    if required:
        details.append("required")
    if field.get("description"):
        details.append(f"description={field['description']}")
    if "enum" in field:
        details.append(f"enum={field['enum']}")
    if "default" in field:
        details.append(f"default={field['default']}")
    print(f"{'  ' * indent}- {name}: {'; '.join(details)}")
    properties = field.get("properties")
    required_fields = field.get("required", [])
    if isinstance(properties, dict):
        for child_name, child_schema in properties.items():
            print_schema_node(str(child_name), child_schema, indent=indent + 1, required=child_name in required_fields)
    if "items" in field:
        print_schema_node("items", field["items"], indent=indent + 1)


def print_tool(tool) -> None:
    print(f"\nTool: {tool.name}")
    print(f"Description: {tool.description}")
    print_schema_node("input", tool.input_schema)


async def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect a redacted MCP tools/list schema; never creates orders.")
    parser.add_argument("--tool", action="append", help="Exact official tool name to print recursively. Repeatable.")
    args = parser.parse_args()
    if not settings.mcd_mcp_token:
        print("INSPECTOR SKIPPED: MCD_MCP_TOKEN is empty in backend/.env.")
        return 0
    try:
        tools = await McDonaldsMCPClient(settings).list_tools()
    except McpError as error:
        print(f"INSPECTOR FAILED: {error.code}: {error.message}")
        return 1
    snapshot = {"tools": [
        {"name": tool.name, "description": tool.description, "inputSchema": tool.input_schema}
        for tool in tools
    ]}
    output_dir = Path(__file__).resolve().parents[2] / ".runtime"
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / "mcd-tools-schema.json"
    output_path.write_text(json.dumps(redact(snapshot), ensure_ascii=False, indent=2), encoding="utf-8")
    selected = tools if not args.tool else [tool for tool in tools if tool.name in set(args.tool)]
    if args.tool and len(selected) != len(set(args.tool)):
        missing = sorted(set(args.tool) - {tool.name for tool in selected})
        print("INSPECTOR TOOL NOT FOUND:", ", ".join(missing))
        return 2
    print(f"MCP CONNECTED: {len(tools)} tools")
    for tool in selected:
        print_tool(tool)
    print(f"Saved redacted schema: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
