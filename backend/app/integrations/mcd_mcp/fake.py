from __future__ import annotations

from copy import deepcopy
from typing import Any

from app.integrations.mcd_mcp.errors import McpCreateUnknownResultError
from app.integrations.mcd_mcp.schemas import McpToolDefinition


class FakeMcDonaldsMCPClient:
    """Deterministic MCP double used only by automated tests; never selected in production."""

    is_live = False

    def __init__(self, *, stores: list[dict[str, Any]] | None = None, menu: list[dict[str, Any]] | None = None, detail: dict[str, Any] | None = None, price_cents: int = 1200, price_response: dict[str, Any] | None = None, create_response: dict[str, Any] | None = None, create_timeout: bool = False) -> None:
        self.stores = stores or [{"storeCode": "STORE_WUSHAN", "name": "麦当劳五山店", "address": "广州五山路"}]
        self.menu = menu or [{"productCode": "COMBO_GOLD_A", "name": "麦金卡四件套", "displayName": "麦金卡四件套"}]
        self.detail = detail or {
            "productCode": "COMBO_GOLD_A",
            "name": "麦金卡四件套",
            "roundList": [{"round": "R1", "comboItemList": [
                {"role": "main", "code": "BURGER_SPICY", "name": "麦辣鸡腿堡", "quantity": 1, "isDefault": 1},
                {"role": "side", "code": "FRIES_M", "name": "中薯", "quantity": 1, "isDefault": 1},
                {"role": "drink", "code": "COKE_M", "name": "中杯可乐", "quantity": 1, "isDefault": 1},
            ]}],
            "modificationList": [{
                "code": "LESS_ICE", "name": "少冰", "target": "中杯可乐", "isDefault": 1,
                "selectedKey": "LESS_ICE", "unselectedKey": "NORMAL_ICE",
                "selectedQuantity": 1, "unselectedQuantity": 0,
            }],
        }
        self.price_cents = price_cents
        self.price_response = price_response
        self.create_response = create_response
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
            McpToolDefinition("calculate-price", "official pickup price", {"type": "object", "properties": {"storeCode": {"type": "string"}, "orderType": {"type": "integer"}, "beType": {"type": "integer"}, "items": _items_schema()}, "required": ["storeCode", "orderType", "beType", "items"]}),
            McpToolDefinition("create-order", "create an unpaid pickup order", {"type": "object", "properties": {"storeCode": {"type": "string"}, "orderType": {"type": "integer"}, "beType": {"type": "integer"}, "takeWayCode": {"type": "string"}, "items": _items_schema()}, "required": ["storeCode", "orderType", "beType", "takeWayCode", "items"]}),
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
            _validate_request_items(arguments)
            if self.price_response is not None:
                return deepcopy(self.price_response)
            return {"data": {"totalCents": self.price_cents, "itemCents": self.price_cents, "discountCents": 0, "discountType": "MCGOLD", "takeWayList": [{"code": "DINE_IN", "name": "店内取餐"}]}}
        if tool_name == "create-order":
            _validate_request_items(arguments)
            self.create_calls += 1
            if self.create_timeout:
                raise McpCreateUnknownResultError("Fake create-order timed out.")
            if self.create_response is not None:
                return deepcopy(self.create_response)
            return {"data": {"orderId": "TEST123", "payId": "PAY123", "payH5Url": "https://example.test/pay/TEST123", "orderDetail": {"orderId": "TEST123", "orderStatus": "待支付", "status": "10", "totalAmount": "12", "realTotalAmount": "12", "totalDiscountAmount": "0", "productPrice": "12", "couponList": []}}}
        if tool_name == "query-order":
            return deepcopy(self.query_response)
        if tool_name == "order-list":
            return {"orders": []}
        raise AssertionError(f"Unexpected fake tool: {tool_name}")


def _items_schema() -> dict[str, Any]:
    modification = {"type": "object", "properties": {"values": {"type": "array", "items": {"type": "object", "properties": {"code": {"type": "string"}, "key": {"type": "string"}, "quantity": {"type": "integer"}}, "required": ["code", "key", "quantity"]}}}, "required": ["values"]}
    combo = {"type": "object", "properties": {"code": {"type": "string"}, "quantity": {"type": "integer"}, "modification": modification}, "required": ["code", "quantity"]}
    round_item = {"type": "object", "properties": {"round": {"type": "string"}, "comboItemList": {"type": "array", "items": combo}}, "required": ["round", "comboItemList"]}
    return {"type": "array", "items": {"type": "object", "properties": {"productCode": {"type": "string"}, "quantity": {"type": "integer"}, "modification": modification, "roundList": {"type": "array", "items": round_item}}, "required": ["productCode", "quantity"]}}


def _validate_modification(value: Any) -> None:
    assert isinstance(value, dict) and isinstance(value.get("values"), list) and value["values"], "modification.values is required"
    for option in value["values"]:
        assert isinstance(option, dict) and isinstance(option.get("code"), str) and isinstance(option.get("key"), str), "modification value needs code/key"
        assert isinstance(option.get("quantity"), int) and option["quantity"] >= 0, "modification quantity must be >= 0"


def _validate_request_items(arguments: dict[str, Any]) -> None:
    items = arguments.get("items")
    assert isinstance(items, list) and items, "items must be a non-empty list"
    for item in items:
        assert isinstance(item, dict) and "customizations" not in item, "response-only customizations must not be sent"
        assert isinstance(item.get("productCode"), str) and isinstance(item.get("quantity"), int) and item["quantity"] >= 1, "item needs productCode and quantity >= 1"
        if "modification" in item:
            _validate_modification(item["modification"])
        for round_item in item.get("roundList", []):
            assert isinstance(round_item.get("round"), str), "roundList uses request field round"
            for combo in round_item.get("comboItemList", []):
                assert isinstance(combo.get("code"), str) and isinstance(combo.get("quantity"), int) and combo["quantity"] >= 1, "combo needs code and quantity"
                if "modification" in combo:
                    _validate_modification(combo["modification"])
