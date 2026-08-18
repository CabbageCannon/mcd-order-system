from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class McpToolDefinition:
    name: str
    description: str
    input_schema: dict[str, Any]


class McpClientProtocol(Protocol):
    is_live: bool

    async def check_connection(self) -> None: ...

    async def list_tools(self) -> list[McpToolDefinition]: ...

    async def call_tool(self, tool_name: str, arguments: dict[str, Any], *, is_create: bool = False) -> dict[str, Any]: ...
