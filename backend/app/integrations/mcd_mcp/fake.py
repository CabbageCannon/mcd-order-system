from __future__ import annotations

from copy import deepcopy
from typing import Any

from app.integrations.mcd_mcp.errors import McpCreateUnknownResultError
from app.integrations.mcd_mcp.schemas import McpToolDefinition


class FakeMcDonaldsMCPClient:
    """Deterministic MCP double used only by automated tests; never selected in production."""

    is_live = False

    def __init__(self, *, stores: list[dict[str, Any]] | None = None, menu: list[dict[str, Any]] | None = None, detail: dict[str, Any] | None = None, price_cents: int = 1200, create_timeout: bool = False) -> None:
        self.stores = stores or [{"storeId": "STORE_WUSHAN", "name": "麦当劳五山店", "address": "广州五山路"}]
        self.menu = menu or [{"productCode": "COMBO_GOLD_A", "name": "麦金卡四件套", "displayName": "麦金卡四件套"}]
        self.detail = detail or {
            "productCode": "COMBO_GOLD_A",
            "name": "麦金卡四件套",
            "components": [
                {"role": "main", "name": "麦辣鸡腿堡"}, {"role": "side", "name": "中薯"}, {"role": "drink", "name": "中杯可乐"},
            ],
            "customizations": [{"code": "LESS_ICE", "name": "少冰", "target": "中杯可乐"}],
        }
        self.price_cents = price_cents
        self.create_timeout = create_timeout
        self.create_calls = 0
        self.query_response: dict[str, Any] = {"status": "待支付", "pickupCode": "A037"}

    async def check_connection(self) -> None:
        return None

    async def list_tools(self) -> list[McpToolDefinition]:
        return [
            McpToolDefinition("search_stores", "search store candidates", {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}),
            McpToolDefinition("get_store_menu", "get available menu for a store", {"type": "object", "properties": {"storeId": {"type": "string"}}, "required": ["storeId"]}),
            McpToolDefinition("get_meal_detail", "get meal product detail", {"type": "object", "properties": {"storeId": {"type": "string"}, "productCode": {"type": "string"}}, "required": ["storeId", "productCode"]}),
            McpToolDefinition("calculate_price", "calculate order price", {"type": "object", "properties": {"storeId": {"type": "string"}, "productCode": {"type": "string"}, "customizations": {"type": "array"}, "takeawayType": {"type": "string"}}, "required": ["storeId", "productCode"]}),
            McpToolDefinition("create_order", "create an unpaid order", {"type": "object", "properties": {"storeId": {"type": "string"}, "productCode": {"type": "string"}, "customizations": {"type": "array"}, "takeawayType": {"type": "string"}}, "required": ["storeId", "productCode"]}),
            McpToolDefinition("query_order", "query order status", {"type": "object", "properties": {"orderId": {"type": "string"}}, "required": ["orderId"]}),
        ]

    async def call_tool(self, tool_name: str, arguments: dict[str, Any], *, is_create: bool = False) -> dict[str, Any]:
        if tool_name == "search_stores":
            return {"stores": deepcopy(self.stores)}
        if tool_name == "get_store_menu":
            return {"products": deepcopy(self.menu)}
        if tool_name == "get_meal_detail":
            return deepcopy(self.detail)
        if tool_name == "calculate_price":
            return {"totalCents": self.price_cents, "itemCents": self.price_cents, "discountCents": 0}
        if tool_name == "create_order":
            self.create_calls += 1
            if self.create_timeout:
                raise McpCreateUnknownResultError("Fake create-order timed out.")
            return {"orderId": "TEST123", "payId": "PAY123", "payH5Url": "https://example.test/pay/TEST123"}
        if tool_name == "query_order":
            return deepcopy(self.query_response)
        raise AssertionError(f"Unexpected fake tool: {tool_name}")
