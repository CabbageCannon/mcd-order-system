"""Manual official-MCP smoke test. It never creates or pays by default."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")

from app.core.config import settings
from app.core.errors import BusinessError
from app.integrations.mcd_mcp.client import McDonaldsMCPClient
from app.integrations.mcd_mcp.errors import McpError
from app.integrations.mcd_mcp.normalizers import (
    CandidateSelectionError, build_benefit_evidence, items_snapshot_hash, menu_product_candidates, normalize_price_quote, pickup_take_way_code,
    provider_address, provider_distance, provider_product_code, provider_record_name, provider_store_code,
    select_provider_candidate, string_value,
)
from app.integrations.mcd_mcp.schemas import McdOrderContext
from app.integrations.mcd_mcp.tools import McpToolAdapter
from app.services.agent_orders import _records
from app.services.meal_matcher import MealCandidateMatcher
from app.services.configuration_matcher import RoundChoiceMatcher, meal_detail_summary


SENSITIVE_SNAPSHOT_KEY_PARTS = ("authorization", "token", "api_key", "apikey", "password", "secret", "payh5url", "pay_h5_url")


def _redact_snapshot(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if any(part in key.lower() for part in SENSITIVE_SNAPSHOT_KEY_PARTS) else _redact_snapshot(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_snapshot(item) for item in value]
    return value


def save_debug_snapshot(stage: str, payload: dict[str, Any], enabled: bool) -> None:
    if not enabled:
        return
    directory = Path(__file__).resolve().parents[2] / ".runtime" / "mcd-readonly-debug"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{stage}.json").write_text(json.dumps(_redact_snapshot(payload), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"DEBUG SNAPSHOT SAVED: {directory / f'{stage}.json'}")


def save_result(*, store: dict, meal: dict, quote: dict, order_id: str | None, provider_status: str | None) -> Path:
    output_dir = Path(__file__).resolve().parents[2] / ".runtime"
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / "live-mcd-smoke-results.jsonl"
    record = {
        "timestamp": datetime.now(UTC).isoformat(),
        "storeCode": provider_store_code(store), "storeName": provider_record_name(store),
        "productCode": provider_product_code(meal), "productName": provider_record_name(meal),
        "calculatedPrice": quote.get("final_price_cents"), "discountType": quote.get("provider_discount_type"),
        "orderId": order_id, "providerStatus": provider_status, "payment": "NOT_ATTEMPTED",
    }
    with output_path.open("a", encoding="utf-8") as output:
        output.write(json.dumps(record, ensure_ascii=False) + "\n")
    return output_path


def store_context(city: str, store_query: str, meal_query: str, store: dict) -> McdOrderContext:
    store_code = provider_store_code(store)
    if not store_code:
        raise BusinessError("MCP_SCHEMA_CHANGED", "门店响应未返回 storeCode。", 502)
    return McdOrderContext(
        city=city or None, store_query=store_query, meal_query=meal_query, store_code=store_code,
        store_name=provider_record_name(store), order_type=1, be_type=1, search_type=2,
        reservation_date=string_value(store, "reservationDate", "reservation_date"),
    )


def print_store_candidates(stores: list[dict[str, Any]]) -> None:
    for index, store in enumerate(stores, start=1):
        print(f"\n[{index}]")
        print(f"Name: {provider_record_name(store) or '(unavailable)'}")
        print(f"Address: {provider_address(store) or '(unavailable)'}")
        print(f"Distance: {provider_distance(store) or '(unavailable)'}")
        print(f"StoreCode: {provider_store_code(store) or '(unavailable)'}")


def print_meal_candidates(meals: list[dict[str, Any]]) -> None:
    for index, meal in enumerate(meals, start=1):
        print(f"\n[{index}]")
        print(f"Name: {provider_record_name(meal) or '(unavailable)'}")
        print(f"ProductCode: {provider_product_code(meal) or '(unavailable)'}")
        print(f"CurrentPrice: {string_value(meal, 'currentPrice', 'current_price') or '(unavailable)'}")
        print(f"OriginalPrice: {string_value(meal, 'originalPrice', 'original_price') or '(unavailable)'}")
        print(f"DiscountType: {string_value(meal, 'discountType', 'discount_type') or '(unavailable)'}")


def print_take_way_options(payload: dict[str, Any]) -> None:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    options = data.get("takeWayList") if isinstance(data, dict) else None
    if not isinstance(options, list):
        return
    rendered = []
    for item in options:
        if not isinstance(item, dict):
            continue
        code = string_value(item, "code", "takeWayCode", "take_way_code")
        label = string_value(item, "name", "title", "subtitle")
        if code:
            rendered.append(f"{code}{f' ({label})' if label else ''}")
    if rendered:
        print("TAKEWAY OPTIONS FROM MCP: " + ", ".join(rendered))


def print_benefit_evidence(meal: dict[str, Any], evidence: dict[str, Any]) -> None:
    """Print only MCP menu/quote benefit facts; no account or credential data."""
    print("BENEFIT EVIDENCE")
    print(f"Expected: {evidence.get('expected') or '(not required)'}")
    print("Selected meal:")
    print(f"  name: {provider_record_name(meal) or '(unavailable)'}")
    print(f"  productCode: {provider_product_code(meal) or '(unavailable)'}")
    print(f"  discountType: {evidence.get('menu_discount_type') or '(unavailable)'}")
    print(f"  currentPrice: {evidence.get('menu_current_price') if evidence.get('menu_current_price') is not None else '(unavailable)'}")
    print(f"  originalPrice: {evidence.get('menu_original_price') if evidence.get('menu_original_price') is not None else '(unavailable)'}")
    print("calculate-price:")
    print(f"  price (cents): {evidence.get('quote_final_price_cents')}")
    print(f"  productPrice (cents): {evidence.get('quote_product_price_cents')}")
    print(f"  originalPrice (cents): {evidence.get('quote_original_price_cents')}")
    print(f"  discount (cents): {evidence.get('quote_discount_cents')}")
    print(f"  discountType: {evidence.get('quote_discount_type') or '(unavailable)'}")
    print(f"  benefitType: {evidence.get('quote_benefit_type') or '(unavailable)'}")
    print(f"Status: {evidence.get('status')}")
    print(f"Source: {evidence.get('source')}")


def print_meal_detail_summary(summary: dict[str, Any]) -> None:
    print("MEAL DETAIL SUMMARY")
    for index, round_record in enumerate(summary.get("rounds", []), start=1):
        if not isinstance(round_record, dict):
            continue
        print(
            f"Round {index}: id={round_record.get('id')} · name={round_record.get('name') or '(unnamed)'} "
            f"· minQuantity={round_record.get('minQuantity')} · maxQuantity={round_record.get('maxQuantity')}"
        )
        for choice_index, choice in enumerate(round_record.get("choices", []), start=1):
            if not isinstance(choice, dict):
                continue
            print(
                f"  [{choice_index}] Name: {choice.get('name') or '(unavailable)'} · Code: {choice.get('code') or '(unavailable)'} "
                f"· Quantity: {choice.get('quantity')} · isDefault: {choice.get('isDefault')} "
                f"· modification: {'YES' if choice.get('supportModify') else 'NO'}"
            )


def parse_configuration_selections(rows: list[str]) -> dict[str, dict[str, str]]:
    selections: dict[str, dict[str, str]] = {}
    for row in rows:
        request_key, separator, target = row.partition("=")
        round_id, colon, product_code = target.partition(":")
        if not separator or not colon or not request_key or not round_id or not product_code:
            raise BusinessError("INVALID_CONFIGURATION_SELECTION", "--configuration-selection 必须是 request_key=round_id:product_code。", 400)
        if request_key in selections:
            raise BusinessError("INVALID_CONFIGURATION_SELECTION", "同一个 request_key 不能重复传入。", 400)
        selections[request_key] = {"round_id": round_id, "product_code": product_code}
    return selections


def choose_candidate(
    candidates: list[dict[str, Any]], *, label: str, code_label: str, code_getter: Callable[[dict[str, Any]], str | None],
    specified_code: str | None, input_fn: Callable[[str], str] = input,
) -> dict[str, Any] | None:
    if not candidates:
        print(f"{label} SEARCH FAIL: no {'stores' if label == 'STORE' else 'matching meals'} found")
        return None
    try:
        if len(candidates) > 1 and not specified_code:
            if not sys.stdin.isatty():
                raise CandidateSelectionError("MANUAL_SELECTION_REQUIRED", "interactive input is required; supply the verified code option instead")
            selection = input_fn(f"\nSelect {'store' if label == 'STORE' else 'meal'} [1-{len(candidates)}]: ")
            return select_provider_candidate(candidates, code_getter=code_getter, selection_text=selection)
        return select_provider_candidate(candidates, code_getter=code_getter, specified_code=specified_code)
    except CandidateSelectionError as error:
        print(f"{label} SELECTION FAIL:")
        if error.code == "SPECIFIED_CODE_NOT_FOUND":
            print(f"specified {code_label} is not present in the current MCP candidates.")
        else:
            print(error.message)
        return None


def stopped_after(requested: str | None, stage: str) -> bool:
    if requested != stage:
        return False
    print(f"STOP AFTER: {stage}")
    print("PAYMENT: NOT ATTEMPTED")
    return True


async def main() -> int:
    parser = argparse.ArgumentParser(description="Official McDonald's MCP smoke test (payment is never attempted).")
    parser.add_argument("--city", default="", help="Textual city intent, for example 广州市.")
    parser.add_argument("--store-query", required=True, help="Precise store keyword, for example 五山.")
    parser.add_argument("--store-code", help="Exact storeCode, validated against this query-nearby-stores response.")
    parser.add_argument("--meal-query", required=True, help="Exact meal name to find in the live menu.")
    parser.add_argument("--product-code", help="Exact productCode, validated against this query-meals response.")
    parser.add_argument("--main", default="", help="Requested main component, matched only in official meal-detail rounds.")
    parser.add_argument("--side", default="", help="Requested side component, matched only in official meal-detail rounds.")
    parser.add_argument("--drink", default="", help="Requested drink component, matched only in official meal-detail rounds.")
    parser.add_argument("--customization", action="append", default=[], help="Requested customization, for example 可乐少冰. May be repeated.")
    parser.add_argument("--expected-benefit", choices=("MCGOLD", "BREAKFAST_CARD"), default="", help="Optional local SKU benefit requirement, used only to print MCP evidence.")
    parser.add_argument("--configuration-selection", action="append", default=[], help="Manual official choice in request_key=round_id:product_code form. May be repeated.")
    parser.add_argument("--read-only", action="store_true", help="Always stop after calculate-price.")
    parser.add_argument("--debug-snapshot", action="store_true", help="Save redacted read-only MCP responses under .runtime/mcd-readonly-debug.")
    parser.add_argument("--stop-after", choices=("stores", "menu", "detail", "price"), help="Stop safely after a completed read-only stage.")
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
    meal_matcher = MealCandidateMatcher(settings)
    configuration_matcher = RoundChoiceMatcher(settings)
    current_capability = "tools/list"
    try:
        tools = await adapter.refresh_tools()
        print("MCP CONNECTED")
        print("TOOLS LIST PASS:", ", ".join(tool.name for tool in tools))

        search = McdOrderContext(city=args.city or None, store_query=args.store_query, meal_query=args.meal_query, order_type=1, be_type=1, search_type=2)
        current_capability = "search_stores"
        print(f"CALL {adapter.expected_tool_name(current_capability)}")
        store_result = await adapter.call("search_stores", search)
        save_debug_snapshot("stores", store_result, args.debug_snapshot)
        stores = _records(store_result, ("stores", "restaurants", "items", "data"))
        if not stores:
            print("STORE SEARCH FAIL: no stores found")
            return 2
        print("STORE SEARCH PASS" if len(stores) == 1 else f"STORE SEARCH PASS: {len(stores)} candidates")
        if len(stores) > 1:
            print_store_candidates(stores)
        if stopped_after(args.stop_after, "stores"):
            return 0
        store = choose_candidate(stores, label="STORE", code_label="storeCode", code_getter=provider_store_code, specified_code=args.store_code)
        if not store:
            return 2
        print("SELECTED STORE")
        print(f"Name: {provider_record_name(store) or '(unavailable)'}")
        print(f"StoreCode: {provider_store_code(store) or '(unavailable)'}")

        context = store_context(args.city, args.store_query, args.meal_query, store)
        current_capability = "get_menu"
        print(f"CALL {adapter.expected_tool_name(current_capability)}")
        menu_result = await adapter.call("get_menu", context)
        save_debug_snapshot("menu", menu_result, args.debug_snapshot)
        menu = menu_product_candidates(menu_result)
        match = await meal_matcher.match(args.meal_query, menu)
        meals = match.candidate_records
        if match.decision == "NONE" or not meals:
            print("MENU FAIL: no matching meals found")
            return 2
        print(f"MENU PASS: {len(menu)} meals")
        confidence = f"{match.confidence:.0%}"
        margin = "n/a" if match.margin is None else f"{match.margin:.0%}"
        top = next((item for item in meals if match.ranked_candidates and provider_product_code(item) == match.ranked_candidates[0].product_code), None)
        print("MEAL MATCH")
        print(f"Query: {args.meal_query}")
        print(f"Method: {match.method}")
        print(f"Confidence: {confidence}")
        print(f"Margin: {margin}")
        if top:
            print(f"Top1: {provider_record_name(top) or '(unavailable)'} · ProductCode: {provider_product_code(top) or '(unavailable)'}")
        if match.decision != "AUTO":
            print("MEAL MATCH REQUIRES CONFIRMATION")
        if match.decision != "AUTO" or len(meals) > 1:
            print_meal_candidates(meals)
        if stopped_after(args.stop_after, "menu"):
            return 0
        if args.product_code:
            # A manual override is legal only when it is one of the actual
            # current query-meals records, not just the short recall list.
            meal = choose_candidate(menu, label="MENU", code_label="productCode", code_getter=provider_product_code, specified_code=args.product_code)
        elif match.decision == "AUTO" and match.selected_product_code:
            meal = next((item for item in meals if provider_product_code(item) == match.selected_product_code), None)
        else:
            meal = choose_candidate(meals, label="MENU", code_label="productCode", code_getter=provider_product_code, specified_code=None)
        if not meal:
            return 2
        product_code = provider_product_code(meal)
        if not product_code:
            raise BusinessError("MCP_SCHEMA_CHANGED", "query-meals 候选未返回 productCode。", 502)
        print("SELECTED MEAL")
        print(f"Name: {provider_record_name(meal) or '(unavailable)'}")
        print(f"ProductCode: {product_code}")

        detail_context = context.with_updates(product_code=product_code)
        current_capability = "get_meal_detail"
        print(f"CALL {adapter.expected_tool_name(current_capability)}")
        detail = await adapter.call("get_meal_detail", detail_context)
        save_debug_snapshot("meal-detail", detail, args.debug_snapshot)
        print("MEAL DETAIL PASS")
        summary = meal_detail_summary(detail)
        save_debug_snapshot("meal-detail-summary", summary, args.debug_snapshot)
        print_meal_detail_summary(summary)
        if stopped_after(args.stop_after, "detail"):
            return 0
        configuration = await configuration_matcher.match(
            detail,
            product_code=product_code,
            intent={"main": args.main, "side": args.side, "drink": args.drink, "customizations": args.customization},
            selections=parse_configuration_selections(args.configuration_selection),
        )
        if configuration.decision != "AUTO" or not configuration.resolved_meal:
            print("NEEDS_CONFIGURATION_CONFIRMATION")
            for group in configuration.confirmation_candidates:
                if not isinstance(group, dict):
                    continue
                print(f"Request: {group.get('requested_name') or group.get('request_key')}")
                for choice in group.get("candidates", []):
                    if isinstance(choice, dict):
                        print(f"  Round {choice.get('round_id')} · {choice.get('name')} · ProductCode {choice.get('product_code')}")
            print("READ-ONLY MODE")
            print("CREATE ORDER SKIPPED: configuration requires an administrator selection")
            print("PAYMENT: NOT ATTEMPTED")
            return 0
        resolved = configuration.resolved_meal
        print("CONFIGURATION MATCH")
        for request_key, match_record in configuration.configuration_match.get("requests", {}).items():
            if isinstance(match_record, dict) and match_record.get("round_id"):
                print(f"{request_key}: {match_record.get('requested')} → Round {match_record.get('round_id')} → Choice {match_record.get('name')} ({match_record.get('product_code')}) · {match_record.get('method')}")
        for modification in resolved.modifications:
            if modification.quantity > 0:
                print(f"MODIFICATION: {modification.name} → code {modification.code}, key {modification.key}")
        print("CONFIGURATION RESOLVED")
        frozen_items = resolved.mcp_ready_items()
        price_context = detail_context.with_updates(resolved_mcd_items=frozen_items)

        current_capability = "calculate_price"
        print(f"CALL {adapter.expected_tool_name(current_capability)}")
        price_result = await adapter.call("calculate_price", price_context)
        save_debug_snapshot("calculate-price", price_result, args.debug_snapshot)
        print("CALCULATE PRICE PASS")
        if stopped_after(args.stop_after, "price"):
            return 0
        normalized_quote = normalize_price_quote(price_result)
        quote = {**normalized_quote.as_dict(), "items_snapshot_hash": items_snapshot_hash(frozen_items)}
        print(f"Calculated price: ¥{normalized_quote.final_price_cents / 100:.2f}")
        print_take_way_options(price_result)
        evidence = build_benefit_evidence(expected=args.expected_benefit, selected_meal=meal, quote=normalized_quote)
        print_benefit_evidence(meal, evidence.as_dict())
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
    price_context = price_context.with_updates(take_way_code=pickup_take_way_code(price_result))
    # This path remains opt-in and is intentionally unreachable for the
    # requested read-only workflow. It keeps the existing exact CREATE gate.
    if not sys.stdin.isatty():
        print("CREATE ORDER REFUSED: an interactive terminal is required.")
        return 2
    print("Type CREATE to create one real unpaid order (payment will not be opened):")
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
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
