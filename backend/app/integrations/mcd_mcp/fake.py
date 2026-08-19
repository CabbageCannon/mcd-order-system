from __future__ import annotations

from copy import deepcopy
from typing import Any

from app.integrations.mcd_mcp.errors import McpCreateUnknownResultError
from app.integrations.mcd_mcp.schemas import McpToolDefinition


class FakeMcDonaldsMCPClient:
    """Deterministic MCP double used only by automated tests; never selected in production."""

    is_live = False

    def __init__(self, *, stores: list[dict[str, Any]] | None = None, menu: list[dict[str, Any]] | None = None, detail: dict[str, Any] | None = None, price_cents: int = 1200, create_timeout: bool = False) -> None:
        self.stores = stores or [{"storeCode": "STORE_WUSHAN", "name": "麦当劳五山店", "address": "广州五山路"}]
        self.menu = menu or [{"productCode": "COMBO_GOLD_A", "name": "麦金卡四件套", "displayName": "麦金卡四件套"}]
        self.detail = detail or {
            "productCode": "COMBO_GOLD_A",
            "name": "麦金卡四件套",
            "components": [
                {"role": "main", "productCode": "BURGER_SPICY", "name": "麦辣鸡腿堡"},
                {"role": "side", "productCode": "FRIES_M", "name": "中薯"},
                {"role": "drink", "productCode": "COKE_M", "name": "中杯可乐"},
            ],
            "customizations": [{"code": "LESS_ICE", "name": "少冰", "target": "中杯可乐"}],
        }
        self.price_cents = price_cents
        self.create_timeout = create_timeout
        self.create_calls = 0
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.query_response: dict[str, Any] = {"status": "待支付", "pickupCode": "A037"}

    async def check_connection(self) -> None:
        return None

    async def list_tools(self) -> list[McpToolDefinition]:
        return [
            McpToolDefinition("query-nearby-stores", "official pickup store search", {"type": "object", "properties": {"city": {"type": "string"}, "keyword": {"type": "string"}, "searchType": {"type": "integer"}, "beType": {"type": "integer"}}, "required": ["city", "keyword", "searchType", "beType"]}),
            McpToolDefinition("query-meals", "official pickup menu", {"type": "object", "properties": {"storeCode": {"type": "string"}, "orderType": {"type": "integer"}, "beType": {"type": "integer"}}, "required": ["storeCode", "orderType", "beType"]}),
            McpToolDefinition("query-meal-detail", "official pickup meal detail", {"type": "object", "properties": {"storeCode": {"type": "string"}, "orderType": {"type": "integer"}, "beType": {"type": "integer"}, "code": {"type": "string"}}, "required": ["storeCode", "orderType", "beType", "code"]}),
            McpToolDefinition("calculate-price", "official pickup price", {"type": "object", "properties": {"storeCode": {"type": "string"}, "orderType": {"type": "integer"}, "beType": {"type": "integer"}, "items": {"type": "array"}}, "required": ["storeCode", "orderType", "beType", "items"]}),
            McpToolDefinition("create-order", "create an unpaid pickup order", {"type": "object", "properties": {"storeCode": {"type": "string"}, "orderType": {"type": "integer"}, "beType": {"type": "integer"}, "takeWayCode": {"type": "string"}, "items": {"type": "array"}}, "required": ["storeCode", "orderType", "beType", "takeWayCode", "items"]}),
            McpToolDefinition("query-order", "query order status", {"type": "object", "properties": {"orderId": {"type": "string"}}, "required": ["orderId"]}),
            McpToolDefinition("order-list", "list order history", {"type": "object", "properties": {"storeCode": {"type": "string"}}, "required": []}),
        ]

    async def call_tool(self, tool_name: str, arguments: dict[str, Any], *, is_create: bool = False) -> dict[str, Any]:
        self.calls.append((tool_name, deepcopy(arguments)))
        if tool_name == "query-nearby-stores":
            return {"stores": deepcopy(self.stores)}
        if tool_name == "query-meals":
            return {"products": deepcopy(self.menu)}
        if tool_name == "query-meal-detail":
            return deepcopy(self.detail)
        if tool_name == "calculate-price":
            return {"data": {"totalCents": self.price_cents, "itemCents": self.price_cents, "discountCents": 0, "discountType": "MCGOLD", "takeWayList": [{"code": "DINE_IN", "name": "店内取餐"}]}}
        if tool_name == "create-order":
            self.create_calls += 1
            if self.create_timeout:
                raise McpCreateUnknownResultError("Fake create-order timed out.")
            return {"orderId": "TEST123", "payId": "PAY123", "payH5Url": "https://example.test/pay/TEST123"}
        if tool_name == "query-order":
            return deepcopy(self.query_response)
        if tool_name == "order-list":
            return {"orders": []}
        raise AssertionError(f"Unexpected fake tool: {tool_name}")
