"""Manual official-MCP smoke test. Payment is never requested or opened."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.core.errors import BusinessError
from app.integrations.mcd_mcp.client import McDonaldsMCPClient
from app.integrations.mcd_mcp.errors import McpError
from app.integrations.mcd_mcp.normalizers import items_snapshot_hash, normalize_price_quote, pickup_take_way_code, resolve_meal, string_value
from app.integrations.mcd_mcp.schemas import McdOrderContext
from app.integrations.mcd_mcp.tools import McpToolAdapter
from app.services.agent_orders import _candidate_id, _candidate_name, _records


def save_result(*, store: dict, meal: dict, quote: dict, order_id: str | None, provider_status: str | None) -> Path:
    """Persist the requested safe audit fields only—never credentials or payH5Url."""
    output_dir = Path(__file__).resolve().parents[2] / ".runtime"
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / "live-mcd-smoke-results.jsonl"
    record = {
        "timestamp": datetime.now(UTC).isoformat(),
        "storeCode": string_value(store, "storeCode", "store_code", "storeId", "store_id"),
        "storeName": _candidate_name(store),
        "productCode": string_value(meal, "productCode", "product_code", "code"),
        "productName": _candidate_name(meal),
        "calculatedPrice": quote.get("final_price_cents"),
        "discountType": quote.get("provider_discount_type"),
        "orderId": order_id,
        "providerStatus": provider_status,
        "payment": "NOT_ATTEMPTED",
    }
    with output_path.open("a", encoding="utf-8") as output:
        output.write(json.dumps(record, ensure_ascii=False) + "\n")
    return output_path


def store_context(city: str, store_query: str, meal_query: str, store: dict) -> McdOrderContext:
    store_code = string_value(store, "storeCode", "store_code", "storeId", "store_id")
    if not store_code:
        raise BusinessError("MCP_SCHEMA_CHANGED", "门店响应未返回 storeCode/storeId。", 502)
    return McdOrderContext(
        city=city or None, store_query=store_query, meal_query=meal_query, store_code=store_code,
        store_name=_candidate_name(store), order_type=1, be_type=1, search_type=2,
        reservation_date=string_value(store, "reservationDate", "reservation_date"),
    )


async def main() -> int:
    parser = argparse.ArgumentParser(description="Official McDonald's MCP smoke test (payment is never attempted).")
    parser.add_argument("--city", default="", help="Textual city intent, for example 广州市.")
    parser.add_argument("--store-query", required=True, help="Precise store keyword, for example 五山.")
    parser.add_argument("--meal-query", required=True, help="Exact meal name to find in the live menu.")
    parser.add_argument("--read-only", action="store_true", help="Always stop after calculate-price, even if live creation is enabled.")
    parser.add_argument("--max-orders", type=int, default=1, help="Maximum create attempts; capped by LIVE_TEST_MAX_ORDERS.")
    args = parser.parse_args()
    if not settings.mcd_mcp_token:
        print("MCP DISCONNECTED: MCD_MCP_TOKEN is empty in backend/.env.")
        return 0
    if args.max_orders < 1 or args.max_orders > settings.live_test_max_orders:
        print(f"LIVE TEST REFUSED: --max-orders must be between 1 and {settings.live_test_max_orders}.")
        return 2

    client = McDonaldsMCPClient(settings)
    adapter = McpToolAdapter(client)
    current_capability = "tools/list"
    try:
        tools = await adapter.refresh_tools()
        print("MCP CONNECTED")
        print("TOOLS LIST PASS:", ", ".join(tool.name for tool in tools))
        search = McdOrderContext(city=args.city or None, store_query=args.store_query, meal_query=args.meal_query, order_type=1, be_type=1, search_type=2)
        current_capability = "search_stores"
        print(f"CALL {adapter.expected_tool_name(current_capability)}")
        stores = _records(await adapter.call("search_stores", search), ("stores", "restaurants", "items", "data"))
        if len(stores) != 1:
            print("STORE SEARCH FAIL: manual selection required")
            return 2
        store = stores[0]
        context = store_context(args.city, args.store_query, args.meal_query, store)
        print("STORE SEARCH PASS")
        current_capability = "get_menu"
        print(f"CALL {adapter.expected_tool_name(current_capability)}")
        menu = _records(await adapter.call("get_menu", context), ("products", "menu", "items", "data"))
        meals = [item for item in menu if args.meal_query.replace(" ", "") in _candidate_name(item).replace(" ", "")]
        if len(meals) != 1:
            print("MENU FAIL: manual meal selection required")
            return 2
        meal = meals[0]
        product_code = _candidate_id(meal)
        print("MENU PASS")
        detail_context = context.with_updates(product_code=product_code)
        current_capability = "get_meal_detail"
        print(f"CALL {adapter.expected_tool_name(current_capability)}")
        detail = await adapter.call("get_meal_detail", detail_context)
        resolved = resolve_meal(detail, product_code=product_code, intent={"main": "", "side": "", "drink": "", "customizations": []})
        frozen_items = resolved.mcp_ready_items()
        price_context = detail_context.with_updates(resolved_mcd_items=frozen_items, customizations=[])
        print("MEAL DETAIL PASS")
        current_capability = "calculate_price"
        print(f"CALL {adapter.expected_tool_name(current_capability)}")
        price_result = await adapter.call("calculate_price", price_context)
        normalized_quote = normalize_price_quote(price_result)
        price_context = price_context.with_updates(take_way_code=pickup_take_way_code(price_result))
        quote = {**normalized_quote.as_dict(), "items_snapshot_hash": items_snapshot_hash(frozen_items)}
        print("CALCULATE PRICE PASS")
        print(f"Calculated price: ¥{normalized_quote.final_price_cents / 100:.2f}")
    except (McpError, BusinessError) as error:
        detail = getattr(error, "detail", {})
        code = getattr(error, "code", detail.get("code", "MCP_ERROR"))
        message = getattr(error, "message", detail.get("message", str(error)))
        expected = adapter.expected_tool_name(current_capability) if current_capability in {"search_stores", "get_menu", "get_meal_detail", "calculate_price", "create_order", "query_order", "list_orders"} else "n/a"
        print("READ-ONLY MCP CALL FAILED")
        print(f"Capability: {current_capability}")
        print(f"Expected Tool: {expected}")
        print(f"Code: {code}")
        print(f"Message: {message}")
        return 1

    if args.read_only or not settings.allow_live_order_creation:
        reason = "--read-only" if args.read_only else "ALLOW_LIVE_ORDER_CREATION=false"
        print("READ-ONLY MODE" if args.read_only else "LIVE ORDER CREATION DISABLED")
        print(f"CREATE ORDER SKIPPED: {reason}")
        print("PAYMENT: NOT ATTEMPTED")
        return 0
    if not sys.stdin.isatty():
        print("CREATE ORDER REFUSED: an interactive terminal is required.")
        return 2
    print("\n===================================")
    print("A real unpaid McDonald's order is about to be created.")
    print(f"Store: {_candidate_name(store)}")
    print(f"Product: {_candidate_name(meal)}")
    print(f"Amount: ¥{normalized_quote.final_price_cents / 100:.2f}")
    print(f"Created test orders: 0 / {settings.live_test_max_orders}")
    print("This script will not pay or open the payment URL.")
    print("Type CREATE to continue:")
    if input().strip() != "CREATE":
        print("CREATE ORDER CANCELLED by operator.")
        return 0
    try:
        current_capability = "create_order"
        print(f"CALL {adapter.expected_tool_name(current_capability)}")
        created = await adapter.call("create_order", price_context)
        order_id = string_value(created, "orderId", "order_id")
        if not order_id:
            print("CREATE ORDER RESULT UNKNOWN: no order ID returned; do not retry automatically.")
            return 1
        print("Payment link received: YES") if string_value(created, "payH5Url", "pay_h5_url") else print("Payment link received: NO")
        current_capability = "query_order"
        print(f"CALL {adapter.expected_tool_name(current_capability)}")
        provider = await adapter.call("query_order", context.with_updates(order_id=order_id))
    except McpError as error:
        print(f"CREATE/QUERY FAILED: {error.code}. Do not retry create-order automatically.")
        return 1
    status = string_value(provider, "status", "orderStatus", "order_status") or "UNKNOWN"
    saved_to = save_result(store=store, meal=meal, quote=quote, order_id=order_id, provider_status=status)
    print("LIVE TEST #1 PASS")
    print("query-order status:", status)
    print("PAYMENT: NOT ATTEMPTED")
    print("saved result:", saved_to)
    print("This is a real unpaid test order. Check it manually in the official McDonald's account; do not pay it for this test.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
