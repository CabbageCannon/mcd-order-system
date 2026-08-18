from __future__ import annotations

from typing import Any

from app.integrations.mcd_mcp.errors import McpToolMissingError, McpToolSchemaChangedError
from app.integrations.mcd_mcp.schemas import McpClientProtocol, McpToolDefinition


CAPABILITY_KEYWORDS = {
    "search_stores": (("store", "restaurant", "shop"), ("search", "near", "query", "list")),
    "get_menu": (("menu", "catalog", "product"), ("store", "available", "sale", "list")),
    "get_meal_detail": (("detail", "product", "meal", "combo"), ("detail", "get", "query")),
    "calculate_price": (("price", "calculate", "quote"), ("price", "calculate", "quote")),
    "create_order": (("create", "submit", "place"), ("order",)),
    "query_order": (("query", "get", "detail"), ("order",)),
}

ARGUMENT_ALIASES = {
    "query": ("query", "keyword", "search", "storeQuery", "store_query"),
    "store_id": ("storeId", "store_id", "storeCode", "store_code", "restaurantId"),
    "product_code": ("productCode", "product_code", "mealCode", "meal_code", "comboCode", "combo_code"),
    "customizations": ("customizations", "modifications", "modificationList", "modification_list"),
    "takeaway_type": ("takeawayType", "takeaway_type", "fulfillmentType", "fulfillment_type"),
    "order_id": ("orderId", "order_id", "providerOrderId", "provider_order_id"),
}


class McpToolAdapter:
    """Resolves capabilities from live tools/list instead of trusting static tool names."""

    def __init__(self, client: McpClientProtocol) -> None:
        self.client = client
        self._tools: list[McpToolDefinition] | None = None

    async def _get_tools(self) -> list[McpToolDefinition]:
        if self._tools is None:
            self._tools = await self.client.list_tools()
        return self._tools

    async def _tool_for(self, capability: str) -> McpToolDefinition:
        groups = CAPABILITY_KEYWORDS[capability]
        candidates: list[McpToolDefinition] = []
        for tool in await self._get_tools():
            haystack = f"{tool.name} {tool.description}".lower()
            if all(any(keyword in haystack for keyword in group) for group in groups):
                candidates.append(tool)
        if not candidates:
            raise McpToolMissingError(f"MCP does not expose a compatible {capability} tool.")
        if len(candidates) > 1:
            names = ", ".join(tool.name for tool in candidates)
            raise McpToolMissingError(f"MCP exposes ambiguous tools for {capability}: {names}.")
        return candidates[0]

    @staticmethod
    def _adapt_arguments(tool: McpToolDefinition, canonical: dict[str, Any]) -> dict[str, Any]:
        schema = tool.input_schema
        properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
        required = schema.get("required", []) if isinstance(schema, dict) else []
        if not isinstance(properties, dict):
            raise McpToolSchemaChangedError(f"Tool {tool.name} has no readable input schema.")
        adapted: dict[str, Any] = {}
        for key, value in canonical.items():
            property_name = next((alias for alias in ARGUMENT_ALIASES.get(key, (key,)) if alias in properties), None)
            if property_name:
                adapted[property_name] = value
        missing = [name for name in required if name not in adapted]
        if missing:
            raise McpToolSchemaChangedError(f"Tool {tool.name} now requires unsupported parameters: {', '.join(missing)}.")
        if not adapted and canonical:
            raise McpToolSchemaChangedError(f"Tool {tool.name} no longer accepts the required Agent arguments.")
        return adapted

    async def call(self, capability: str, arguments: dict[str, Any]) -> dict[str, Any]:
        tool = await self._tool_for(capability)
        payload = self._adapt_arguments(tool, arguments)
        return await self.client.call_tool(tool.name, payload, is_create=capability == "create_order")
