from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Protocol


@dataclass(frozen=True)
class McpToolDefinition:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class McdOrderContext:
    """Facts and user intent passed between MCP capability builders.

    IDs, codes, price values, take-way codes, and discount facts are populated
    only from prior MCP responses. The LLM contributes only the textual intent
    fields such as ``city`` and ``store_query``.
    """

    city: str | None = None
    store_query: str | None = None
    meal_query: str | None = None
    store_code: str | None = None
    be_code: str | None = None
    store_name: str | None = None
    order_type: int | str | None = None
    be_type: int | str | None = None
    search_type: int | str | None = None
    reservation_date: str | None = None
    product_code: str | None = None
    resolved_mcd_items: list[dict[str, Any]] | None = None
    customizations: list[dict[str, Any]] | None = None
    take_way_code: str | None = None
    with_order: bool | None = None
    provider_discount_type: str | None = None
    order_id: str | None = None

    def with_updates(self, **values: Any) -> "McdOrderContext":
        return replace(self, **{key: value for key, value in values.items() if value is not None})


class McpClientProtocol(Protocol):
    is_live: bool

    async def check_connection(self) -> None: ...

    async def list_tools(self) -> list[McpToolDefinition]: ...

    async def call_tool(self, tool_name: str, arguments: dict[str, Any], *, is_create: bool = False) -> dict[str, Any]: ...
