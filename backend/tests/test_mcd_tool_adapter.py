from __future__ import annotations

import asyncio

import pytest

from app.integrations.llm import FACT_KEYS
from app.integrations.mcd_mcp.errors import McpToolMissingError, McpToolSchemaChangedError
from app.integrations.mcd_mcp.fake import FakeMcDonaldsMCPClient
from app.integrations.mcd_mcp.schemas import McdOrderContext, McpToolDefinition
from app.integrations.mcd_mcp.tools import CAPABILITY_TOOL_NAMES, McpToolAdapter


def tool(name: str, properties: dict, required: list[str], *, schema_extra: dict | None = None) -> McpToolDefinition:
    schema = {"type": "object", "properties": properties, "required": required}
    schema.update(schema_extra or {})
    return McpToolDefinition(name, name, schema)


class ToolListClient(FakeMcDonaldsMCPClient):
    def __init__(self, definitions: list[McpToolDefinition]) -> None:
        super().__init__()
        self.definitions = definitions

    async def list_tools(self) -> list[McpToolDefinition]:
        return self.definitions


def pickup_context() -> McdOrderContext:
    return McdOrderContext(
        city="广州市", store_query="五山", store_code="STORE_WUSHAN", be_code="MUST_NOT_SEND",
        product_code="MCP_MENU_CODE", resolved_mcd_items=[{"productCode": "MCP_MENU_CODE", "quantity": 1}],
        take_way_code="DINE_IN", order_type=1, be_type=1, search_type=2,
    )


def test_capability_mapping_is_the_official_exact_tool_names():
    assert CAPABILITY_TOOL_NAMES == {
        "search_stores": "query-nearby-stores",
        "get_menu": "query-meals",
        "get_meal_detail": "query-meal-detail",
        "calculate_price": "calculate-price",
        "create_order": "create-order",
        "query_order": "query-order",
        "list_orders": "order-list",
    }


def test_search_store_resolution_uses_exact_official_name_not_competing_store_tools():
    client = ToolListClient([
        tool("delivery-query-stores", {}, []),
        tool("query-party-store", {}, []),
        tool("query-store-coupons", {}, []),
        tool("query-nearby-stores", {}, []),
    ])
    resolved = asyncio.run(McpToolAdapter(client).resolve_tool("search_stores"))
    assert resolved.name == "query-nearby-stores"


@pytest.mark.parametrize(("capability", "expected"), [
    ("get_menu", "query-meals"),
    ("get_meal_detail", "query-meal-detail"),
    ("calculate_price", "calculate-price"),
])
def test_core_capabilities_use_exact_official_names(capability: str, expected: str):
    client = ToolListClient([tool(expected, {}, [])])
    assert asyncio.run(McpToolAdapter(client).resolve_tool(capability)).name == expected


def test_missing_exact_official_tool_does_not_fall_back_to_a_similar_name():
    client = ToolListClient([tool("delivery-query-stores", {}, [])])
    with pytest.raises(McpToolMissingError, match="EXPECTED_MCP_TOOL_MISSING: expected query-nearby-stores"):
        asyncio.run(McpToolAdapter(client).resolve_tool("search_stores"))


def test_pickup_builders_use_exact_payloads_and_never_send_be_code():
    adapter = McpToolAdapter(FakeMcDonaldsMCPClient())
    context = pickup_context()
    search = tool("query-nearby-stores", {"searchType": {}, "beType": {}, "city": {}, "keyword": {}}, ["searchType", "beType", "city", "keyword"])
    menu = tool("query-meals", {"storeCode": {}, "orderType": {}, "beType": {}}, ["storeCode", "orderType", "beType"])
    detail = tool("query-meal-detail", {"storeCode": {}, "orderType": {}, "beType": {}, "code": {}}, ["storeCode", "orderType", "beType", "code"])
    calculate = tool("calculate-price", {"storeCode": {}, "orderType": {}, "beType": {}, "items": {}}, ["storeCode", "orderType", "beType", "items"])
    create = tool("create-order", {"storeCode": {}, "orderType": {}, "beType": {}, "takeWayCode": {}, "items": {}}, ["storeCode", "orderType", "beType", "takeWayCode", "items"])

    assert adapter.build_search_stores_arguments(search, context) == {"searchType": 2, "beType": 1, "city": "广州市", "keyword": "五山"}
    assert adapter.build_get_menu_arguments(menu, context) == {"storeCode": "STORE_WUSHAN", "orderType": 1, "beType": 1}
    assert adapter.build_get_meal_detail_arguments(detail, context) == {"storeCode": "STORE_WUSHAN", "orderType": 1, "beType": 1, "code": "MCP_MENU_CODE"}
    assert adapter.build_calculate_price_arguments(calculate, context) == {"storeCode": "STORE_WUSHAN", "orderType": 1, "beType": 1, "items": context.resolved_mcd_items}
    assert adapter.build_create_order_arguments(create, context) == {"storeCode": "STORE_WUSHAN", "orderType": 1, "beType": 1, "takeWayCode": "DINE_IN", "items": context.resolved_mcd_items}


def test_required_be_code_is_rejected_before_request_for_pickup_mode():
    definition = tool("query-meals", {"storeCode": {}, "beCode": {}}, ["storeCode", "beCode"])
    with pytest.raises(McpToolSchemaChangedError, match="requires beCode"):
        McpToolAdapter(FakeMcDonaldsMCPClient()).build_get_menu_arguments(definition, pickup_context())


def test_pickup_only_rejects_delivery_or_drive_through_context():
    definition = tool("query-meals", {"storeCode": {}, "orderType": {}, "beType": {}}, ["storeCode", "orderType", "beType"])
    with pytest.raises(McpToolSchemaChangedError, match="pickup only"):
        McpToolAdapter(FakeMcDonaldsMCPClient()).build_get_menu_arguments(definition, pickup_context().with_updates(be_type=2))


def test_schema_conditional_required_field_is_checked_before_request():
    definition = tool(
        "create-order", {"items": {}, "takeWayCode": {}}, ["items"],
        schema_extra={"dependentRequired": {"items": ["takeWayCode"]}},
    )
    with pytest.raises(McpToolSchemaChangedError, match="requires takeWayCode"):
        McpToolAdapter(FakeMcDonaldsMCPClient()).build_create_order_arguments(
            definition, McdOrderContext(resolved_mcd_items=[{"productCode": "MCP_MENU_CODE", "quantity": 1}]),
        )


def test_llm_fact_fields_cannot_supply_provider_codes():
    assert {"beCode", "storeCode", "takeWayCode", "productCode"}.issubset(FACT_KEYS)


def test_price_and_create_use_the_exact_same_frozen_items():
    calculate = tool("calculate-price", {"items": {}}, ["items"])
    create = tool("create-order", {"items": {}}, ["items"])
    context = pickup_context()
    adapter = McpToolAdapter(FakeMcDonaldsMCPClient())
    assert adapter.build_calculate_price_arguments(calculate, context)["items"] == adapter.build_create_order_arguments(create, context)["items"]


def test_adapter_rejects_response_only_customizations_before_calling_mcp():
    calculate = tool("calculate-price", {"items": {}}, ["items"])
    invalid = McdOrderContext(resolved_mcd_items=[{"productCode": "MCP_MENU_CODE", "quantity": 1, "customizations": []}])
    with pytest.raises(McpToolSchemaChangedError, match="customizations"):
        McpToolAdapter(FakeMcDonaldsMCPClient()).build_calculate_price_arguments(calculate, invalid)


def test_list_orders_capability_is_available_for_manual_unknown_result_recovery():
    fake = FakeMcDonaldsMCPClient()
    result = asyncio.run(McpToolAdapter(fake).call("list_orders", pickup_context()))
    assert result == {"orders": []}
    assert fake.calls[-1][0] == "order-list"
