"""Manual, opt-in smoke test for the official McDonald's MCP.

This script never pays and does not open or request a returned payH5Url.
It refuses to create an order unless the environment explicitly enables it and
an interactive operator types CREATE at the terminal.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.integrations.mcd_mcp.client import McDonaldsMCPClient
from app.integrations.mcd_mcp.errors import McpError
from app.integrations.mcd_mcp.tools import McpToolAdapter
from app.services.agent_orders import _candidate_id, _candidate_name, _cent_value, _records


def save_result(*, store: str, product: str, price_cents: int, order_id: str, status: str) -> Path:
    """Persist a redacted local audit result without ever recording a payment URL or token."""
    output_dir = Path(__file__).resolve().parents[2] / ".runtime"
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / "live-mcd-smoke-results.jsonl"
    record = {
        "at": datetime.now(UTC).isoformat(), "store": store, "product": product,
        "calculated_price_cents": price_cents, "order_id": order_id,
        "provider_status": status, "payment": "NOT_ATTEMPTED",
    }
    with output_path.open("a", encoding="utf-8") as output:
        output.write(json.dumps(record, ensure_ascii=False) + "\n")
    return output_path


async def main() -> int:
    parser = argparse.ArgumentParser(description="Manual McDonald's MCP smoke test (never pays).")
    parser.add_argument("--store-query", help="A precise store query for the read-only discovery phase.")
    parser.add_argument("--meal-query", help="A precise meal name for the read-only discovery phase.")
    parser.add_argument("--max-orders", type=int, default=1, help="Maximum create-order attempts in this run (hard capped by LIVE_TEST_MAX_ORDERS).")
    args = parser.parse_args()
    if not settings.mcd_mcp_token:
        print("LIVE TEST SKIPPED: MCD_MCP_TOKEN is empty.")
        return 0
    if args.max_orders < 1 or args.max_orders > settings.live_test_max_orders:
        print(f"LIVE TEST REFUSED: --max-orders must be between 1 and {settings.live_test_max_orders}.")
        return 2

    client = McDonaldsMCPClient(settings)
    adapter = McpToolAdapter(client)
    try:
        tools = await client.list_tools()
    except McpError as error:
        print(f"MCP: DISCONNECTED ({error.code})")
        return 1
    print("MCP: CONNECTED")
    print("Tools:", ", ".join(tool.name for tool in tools))
    if not args.store_query or not args.meal_query:
        print("READ-ONLY DISCOVERY SKIPPED: provide --store-query and --meal-query to continue.")
        return 0

    try:
        stores = _records(await adapter.call("search_stores", {"query": args.store_query}), ("stores", "restaurants", "items", "data"))
        if len(stores) != 1:
            print("STORE: NEEDS MANUAL SELECTION")
            return 2
        store = stores[0]
        store_id = _candidate_id(store)
        menu = _records(await adapter.call("get_menu", {"store_id": store_id}), ("products", "menu", "items", "data"))
        meals = [item for item in menu if args.meal_query.replace(" ", "") in _candidate_name(item).replace(" ", "")]
        if len(meals) != 1:
            print("PRODUCT: NEEDS MANUAL SELECTION")
            return 2
        meal = meals[0]
        product_code = _candidate_id(meal)
        detail = await adapter.call("get_meal_detail", {"store_id": store_id, "product_code": product_code})
        quote = await adapter.call("calculate_price", {"store_id": store_id, "product_code": product_code, "customizations": [], "takeaway_type": ""})
        price = _cent_value(quote)
    except McpError as error:
        print(f"READ-ONLY MCP CALL FAILED: {error.code}")
        return 1

    print("\nLIVE TEST PREVIEW")
    print("Store:", _candidate_name(store))
    print("Product:", _candidate_name(meal))
    print("Calculated Price:", f"¥{price / 100:.2f}")
    print("Detail received:", bool(detail))
    if not settings.allow_live_order_creation:
        print("CREATE-ORDER SKIPPED: ALLOW_LIVE_ORDER_CREATION=false. No real order was created.")
        return 0
    if not sys.stdin.isatty():
        print("CREATE-ORDER REFUSED: an interactive terminal is required.")
        return 2
    print("\n===================================")
    print("A real unpaid McDonald's test order is about to be created.")
    print(f"Store: {_candidate_name(store)}")
    print(f"Product: {_candidate_name(meal)}")
    print(f"Amount: ¥{price / 100:.2f}")
    print(f"Created test orders: 0 / {settings.live_test_max_orders}")
    print("This script will not pay or open the payment URL.")
    print("Type CREATE to continue:")
    if input().strip() != "CREATE":
        print("CREATE-ORDER CANCELLED by operator.")
        return 0
    try:
        created = await adapter.call("create_order", {"store_id": store_id, "product_code": product_code, "customizations": [], "takeaway_type": ""})
        order_id = str(created.get("orderId") or created.get("order_id") or "")
        if not order_id:
            print("CREATE-ORDER RESULT UNKNOWN: no order ID returned; do not retry automatically.")
            return 1
        queried = await adapter.call("query_order", {"order_id": order_id})
    except McpError as error:
        print(f"CREATE/QUERY FAILED: {error.code}. Do not retry create-order automatically.")
        return 1
    status = str(queried.get("status") or queried.get("orderStatus") or "UNKNOWN")
    saved_to = save_result(store=_candidate_name(store), product=_candidate_name(meal), price_cents=price, order_id=order_id, status=status)
    print("\nLIVE TEST #1")
    print("create-order: SUCCESS")
    print("orderId:", order_id)
    print("query-order: SUCCESS")
    print("status:", status)
    print("payment: NOT ATTEMPTED")
    print("saved result:", saved_to)
    print("RESULT: PASS")
    print("This is a real unpaid test order. Verify and handle it manually in the official McDonald's account; do not pay it for this test.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
