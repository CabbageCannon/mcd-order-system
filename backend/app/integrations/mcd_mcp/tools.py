from __future__ import annotations

from typing import Any

from app.integrations.mcd_mcp.errors import McpToolMissingError, McpToolSchemaChangedError
from app.integrations.mcd_mcp.normalizers import validate_mcp_ready_items
from app.integrations.mcd_mcp.schemas import McdOrderContext, McpClientProtocol, McpToolDefinition


# These are the official tools used by the first, pickup-only Order Agent.
# A capability must never be resolved by looking for similar words in any of
# the other provider tools: a delivery or party-order tool can have a very
# different contract while still containing the word "store" or "order".
CAPABILITY_TOOL_NAMES: dict[str, str] = {
    "search_stores": "query-nearby-stores",
    "get_menu": "query-meals",
    "get_meal_detail": "query-meal-detail",
    "calculate_price": "calculate-price",
    "create_order": "create-order",
    "query_order": "query-order",
    "list_orders": "order-list",
}

PICKUP_BE_TYPE = 1
PICKUP_ORDER_TYPE = 1
NEARBY_KEYWORD_SEARCH_TYPE = 2


class McpToolAdapter:
    """Build pickup-order payloads against the current live ``tools/list`` schema.

    Tool discovery is deliberately exact. Field aliases only account for a
    provider changing a JSON-property spelling; they do not permit missing
    facts to be invented. Required and conditional schema fields are checked
    before ``tools/call``.
    """

    def __init__(self, client: McpClientProtocol) -> None:
        self.client = client
        self._tools: list[McpToolDefinition] | None = None

    async def refresh_tools(self) -> list[McpToolDefinition]:
        self._tools = await self.client.list_tools()
        return self._tools

    async def _get_tools(self) -> list[McpToolDefinition]:
        return self._tools if self._tools is not None else await self.refresh_tools()

    @staticmethod
    def expected_tool_name(capability: str) -> str:
        try:
            return CAPABILITY_TOOL_NAMES[capability]
        except KeyError as error:
            raise McpToolMissingError(f"Unsupported MCP capability: {capability}.") from error

    async def resolve_tool(self, capability: str) -> McpToolDefinition:
        expected_name = self.expected_tool_name(capability)
        for tool in await self._get_tools():
            if tool.name == expected_name:
                return tool
        raise McpToolMissingError(f"EXPECTED_MCP_TOOL_MISSING: expected {expected_name} for capability {capability}.")

    @staticmethod
    def _properties(tool: McpToolDefinition) -> tuple[dict[str, dict[str, Any]], list[str], dict[str, Any]]:
        schema = tool.input_schema
        properties = schema.get("properties") if isinstance(schema, dict) else None
        required = schema.get("required", []) if isinstance(schema, dict) else []
        if not isinstance(properties, dict) or not all(isinstance(item, str) for item in required):
            raise McpToolSchemaChangedError(f"Tool {tool.name} has no readable object input schema.")
        return {str(name): value for name, value in properties.items() if isinstance(value, dict)}, list(required), schema

    @staticmethod
    def _conditional_required(schema: dict[str, Any], arguments: dict[str, Any]) -> set[str]:
        """Handle the common JSON-Schema dependency form without guessing values."""
        dependent_required = schema.get("dependentRequired", schema.get("dependencies", {}))
        if not isinstance(dependent_required, dict):
            return set()
        required: set[str] = set()
        for trigger, dependencies in dependent_required.items():
            if trigger not in arguments or not isinstance(dependencies, list):
                continue
            required.update(item for item in dependencies if isinstance(item, str))
        return required

    @classmethod
    def _build(cls, tool: McpToolDefinition, values: list[tuple[tuple[str, ...], Any]]) -> dict[str, Any]:
        properties, required, schema = cls._properties(tool)
        lookup = {name.lower(): name for name in properties}
        arguments: dict[str, Any] = {}
        for aliases, value in values:
            if value is None:
                continue
            property_name = next((lookup[alias.lower()] for alias in aliases if alias.lower() in lookup), None)
            if property_name:
                arguments[property_name] = value
        required_names = [*required, *sorted(cls._conditional_required(schema, arguments))]
        for name in required_names:
            if name in arguments:
                continue
            field = properties.get(name)
            if field is None:
                raise McpToolSchemaChangedError(f"Tool {tool.name} requires unknown field {name}.")
            if "default" in field:
                arguments[name] = field["default"]
                continue
            enum = field.get("enum")
            if isinstance(enum, list) and len(enum) == 1:
                arguments[name] = enum[0]
                continue
            raise McpToolSchemaChangedError(f"Tool {tool.name} requires {name}, but the Agent has no MCP-derived value for it.")
        return arguments

    @staticmethod
    def _assert_pickup_only(context: McdOrderContext) -> None:
        def compatible(value: int | str | None, expected: int) -> bool:
            return value is None or str(value) == str(expected)

        if not compatible(context.be_type, PICKUP_BE_TYPE) or not compatible(context.order_type, PICKUP_ORDER_TYPE):
            raise McpToolSchemaChangedError(
                "The current Order Agent supports pickup only: beType=1 and orderType=1. "
                "Delivery, drive-through, and party-order payloads are not enabled."
            )

    def build_search_stores_arguments(self, tool: McpToolDefinition, context: McdOrderContext) -> dict[str, Any]:
        self._assert_pickup_only(context)
        return self._build(tool, [
            (("searchType", "search_type"), NEARBY_KEYWORD_SEARCH_TYPE),
            (("beType", "be_type"), PICKUP_BE_TYPE),
            (("city", "cityName", "city_name"), context.city),
            (("keyword", "query", "search", "storeQuery", "store_query"), context.store_query),
        ])

    def build_get_menu_arguments(self, tool: McpToolDefinition, context: McdOrderContext) -> dict[str, Any]:
        return self._build(tool, self._pickup_store_values(context))

    def build_get_meal_detail_arguments(self, tool: McpToolDefinition, context: McdOrderContext) -> dict[str, Any]:
        return self._build(tool, [
            *self._pickup_store_values(context),
            (("code", "productCode", "product_code", "mealCode", "meal_code", "comboCode", "combo_code"), context.product_code),
        ])

    def build_calculate_price_arguments(self, tool: McpToolDefinition, context: McdOrderContext) -> dict[str, Any]:
        self._validate_items(context.resolved_mcd_items)
        return self._build(tool, [
            *self._pickup_store_values(context),
            (("items", "orderItems", "order_items", "productList", "product_list"), context.resolved_mcd_items),
        ])

    def build_create_order_arguments(self, tool: McpToolDefinition, context: McdOrderContext) -> dict[str, Any]:
        self._validate_items(context.resolved_mcd_items)
        return self._build(tool, [
            *self._pickup_store_values(context),
            (("takeWayCode", "take_way_code", "takeawayType", "takeaway_type"), context.take_way_code),
            (("items", "orderItems", "order_items", "productList", "product_list"), context.resolved_mcd_items),
        ])

    def build_query_order_arguments(self, tool: McpToolDefinition, context: McdOrderContext) -> dict[str, Any]:
        return self._build(tool, [
            (("orderId", "order_id", "providerOrderId", "provider_order_id", "mcdOrderId", "mcd_order_id"), context.order_id),
            (("storeCode", "store_code", "storeId", "store_id"), context.store_code),
        ])

    def build_list_orders_arguments(self, tool: McpToolDefinition, context: McdOrderContext) -> dict[str, Any]:
        return self._build(tool, [
            *self._pickup_store_values(context),
            (("reservationDate", "reservation_date", "date"), context.reservation_date),
        ])

    def _pickup_store_values(self, context: McdOrderContext) -> list[tuple[tuple[str, ...], Any]]:
        self._assert_pickup_only(context)
        # beCode is intentionally absent: ordinary pickup store search does
        # not return it, and downstream pickup tools do not need it.
        return [
            (("storeCode", "store_code", "storeId", "store_id", "restaurantId"), context.store_code),
            (("orderType", "order_type", "fulfillmentType", "fulfillment_type"), PICKUP_ORDER_TYPE),
            (("beType", "be_type"), PICKUP_BE_TYPE),
        ]

    @staticmethod
    def _validate_items(items: list[dict[str, Any]] | None) -> None:
        try:
            validate_mcp_ready_items(items)
        except ValueError as error:
            raise McpToolSchemaChangedError(f"MCP-ready items are invalid: {error}.") from error

    async def call(self, capability: str, context: McdOrderContext) -> dict[str, Any]:
        tool = await self.resolve_tool(capability)
        builders = {
            "search_stores": self.build_search_stores_arguments,
            "get_menu": self.build_get_menu_arguments,
            "get_meal_detail": self.build_get_meal_detail_arguments,
            "calculate_price": self.build_calculate_price_arguments,
            "create_order": self.build_create_order_arguments,
            "query_order": self.build_query_order_arguments,
            "list_orders": self.build_list_orders_arguments,
        }
        payload = builders[capability](tool, context)
        return await self.client.call_tool(tool.name, payload, is_create=capability == "create_order")
