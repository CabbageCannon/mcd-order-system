r"""DIAGNOSTIC ONLY — standalone real McDonald's MCP create-order probe.

This script DOES NOT read or create a local AgentOrder/BusinessOrder.
It independently builds one order from official MCP data:

query-nearby-stores
→ query-meals
→ query-meal-detail
→ round/choice configuration matching
→ calculate-price
→ explicit human confirmation
→ create-order ONCE
→ query-order ONCE

Purpose:
Verify whether create-order applies an existing McGold benefit even when
calculate-price returns the regular price.

Safety:
- No database dependency.
- All store/product/round/choice codes come from current MCP responses.
- Does NOT intentionally pass withOrder, so it does not intentionally buy a McGold card.
- Requires typing exactly CREATE before create-order.
- create-order is called at most once.
- create-order is never automatically retried.
- Payment URL is never printed or opened.
- No payment is performed.

Run from backend/, for example:

    .\.venv\Scripts\python.exe scripts\standalone_mcd_create_probe.py

Or override defaults:

    .\.venv\Scripts\python.exe scripts\standalone_mcd_create_probe.py ^
      --city "广州市" ^
      --store-query "五山" ^
      --meal-query "人气超值四件套随心选" ^
      --main "麦辣鸡腿堡" ^
      --side "中薯" ^
      --drink "中杯可乐" ^
      --customization "可乐少冰"

NOTE:
This diagnostic intentionally bypasses the app's Benefit Guard and
ALLOW_LIVE_ORDER_CREATION gate. It is ONLY for creating one unpaid probe order.
"""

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
from app.integrations.mcd_mcp.errors import (
    McpCreateUnknownResultError,
    McpError,
)
from app.integrations.mcd_mcp.normalizers import (
    menu_product_candidates,
    normalize_created_order,
    normalize_provider_order,
    normalize_price_quote,
    pickup_take_way_code,
    provider_address,
    provider_distance,
    provider_product_code,
    provider_record_name,
    provider_store_code,
    string_value,
    validate_mcp_ready_items,
)
from app.integrations.mcd_mcp.schemas import McdOrderContext
from app.integrations.mcd_mcp.tools import McpToolAdapter
from app.services.configuration_matcher import (
    RoundChoiceMatcher,
    meal_detail_summary,
)
from app.services.meal_matcher import MealCandidateMatcher


SENSITIVE_KEY_PARTS = (
    "authorization",
    "token",
    "secret",
    "password",
    "apikey",
    "api_key",
    "payh5url",
    "pay_h5_url",
    "paymenturl",
    "payment_url",
    "phone",
    "mobile",
)

INTERESTING_KEY_PARTS = (
    "price",
    "amount",
    "discount",
    "coupon",
    "card",
    "benefit",
)

PREFERRED_CREATE_AMOUNT_KEYS = (
    "realTotalAmount",
    "payAmount",
    "payableAmount",
    "actualAmount",
    "totalAmount",
    "price",
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Standalone official-MCP create-order benefit probe."
    )
    parser.add_argument("--city", default="广州市")
    parser.add_argument("--store-query", default="五山")
    parser.add_argument("--store-code", help="Optional exact storeCode; must exist in the current store search result.")
    parser.add_argument("--meal-query", default="人气超值四件套随心选")
    parser.add_argument("--product-code", help="Optional exact productCode; must exist in the current query-meals result.")
    parser.add_argument("--main", default="麦辣鸡腿堡")
    parser.add_argument("--side", default="中薯")
    parser.add_argument("--drink", default="中杯可乐")
    parser.add_argument(
        "--customization",
        action="append",
        default=None,
        help="Customization such as 可乐少冰. Repeat for multiple. Default: 可乐少冰",
    )
    parser.add_argument("--takeaway-type", default="店内取餐")
    parser.add_argument(
        "--debug-snapshot",
        action="store_true",
        help="Save redacted MCP responses under .runtime/standalone-create-probe/",
    )
    return parser.parse_args()


def records(payload: Any, keys: tuple[str, ...]) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
            if isinstance(value, dict):
                nested = records(value, keys)
                if nested:
                    return nested
        for value in payload.values():
            nested = records(value, keys)
            if nested:
                return nested
    return []


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if any(part in key.lower() for part in SENSITIVE_KEY_PARTS):
                result[key] = "[REDACTED]"
            else:
                result[key] = redact(item)
        return result
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def save_snapshot(stage: str, payload: dict[str, Any], enabled: bool) -> None:
    if not enabled:
        return
    directory = Path(__file__).resolve().parents[2] / ".runtime" / "standalone-create-probe"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{stage}.json"
    path.write_text(
        json.dumps(redact(payload), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"DEBUG SNAPSHOT SAVED: {path}")


def save_final_result(payload: dict[str, Any]) -> Path:
    directory = Path(__file__).resolve().parents[2] / ".runtime" / "standalone-create-probe"
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = directory / f"created-order-{stamp}.json"
    path.write_text(
        json.dumps(redact(payload), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return path


def deep_find_first(value: Any, key_name: str) -> Any | None:
    if isinstance(value, dict):
        if key_name in value:
            return value[key_name]
        for item in value.values():
            found = deep_find_first(item, key_name)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = deep_find_first(item, key_name)
            if found is not None:
                return found
    return None


def collect_interesting(value: Any, path: str = "") -> list[tuple[str, Any]]:
    found: list[tuple[str, Any]] = []
    if isinstance(value, dict):
        for key, item in value.items():
            current = f"{path}.{key}" if path else key
            lowered = key.lower()
            if any(part in lowered for part in SENSITIVE_KEY_PARTS):
                continue
            if (
                any(part in lowered for part in INTERESTING_KEY_PARTS)
                and not isinstance(item, (dict, list))
            ):
                found.append((current, item))
            found.extend(collect_interesting(item, current))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(collect_interesting(item, f"{path}[{index}]"))
    return found


def print_interesting(title: str, payload: dict[str, Any]) -> None:
    print()
    print(title)
    print("-" * len(title))
    items = collect_interesting(payload)
    if not items:
        print("(No price/amount/discount/coupon/card/benefit fields found.)")
        return
    for path, value in items:
        if isinstance(value, int) and not isinstance(value, bool):
            print(f"{path}: {value} (if cents: ¥{value / 100:.2f})")
        else:
            print(f"{path}: {value}")


def display_money(label: str, value: Any) -> None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        print(f"{label}: {value} (¥{value / 100:.2f} if cents)")
    else:
        print(f"{label}: {value}")


def choose_index(count: int, prompt: str) -> int:
    if not sys.stdin.isatty():
        raise SystemExit("Interactive terminal required for manual selection.")
    while True:
        raw = input(prompt).strip()
        try:
            value = int(raw)
        except ValueError:
            print("请输入数字序号。")
            continue
        if 1 <= value <= count:
            return value - 1
        print(f"请输入 1-{count}。")


def select_by_code_or_index(
    candidates: list[dict[str, Any]],
    *,
    specified_code: str | None,
    code_getter: Callable[[dict[str, Any]], str | None],
    render: Callable[[dict[str, Any], int], None],
    prompt_name: str,
) -> dict[str, Any]:
    if not candidates:
        raise SystemExit(f"No {prompt_name} candidates returned by MCP.")

    if specified_code:
        selected = [
            item
            for item in candidates
            if code_getter(item) == specified_code
        ]
        if len(selected) != 1:
            raise SystemExit(
                f"Specified {prompt_name} code is not present exactly once in the current MCP candidates."
            )
        return selected[0]

    if len(candidates) == 1:
        return candidates[0]

    for index, candidate in enumerate(candidates, start=1):
        render(candidate, index)

    chosen = choose_index(
        len(candidates),
        f"\nSelect {prompt_name} [1-{len(candidates)}]: ",
    )
    return candidates[chosen]


def render_store(store: dict[str, Any], index: int) -> None:
    print(f"\n[{index}]")
    print(f"Name: {provider_record_name(store) or '(unavailable)'}")
    print(f"Address: {provider_address(store) or '(unavailable)'}")
    print(f"Distance: {provider_distance(store) or '(unavailable)'}")
    print(f"StoreCode: {provider_store_code(store) or '(unavailable)'}")


def render_meal(meal: dict[str, Any], index: int) -> None:
    print(f"\n[{index}]")
    print(f"Name: {provider_record_name(meal) or '(unavailable)'}")
    print(f"ProductCode: {provider_product_code(meal) or '(unavailable)'}")
    print(f"CurrentPrice(raw): {string_value(meal, 'currentPrice', 'current_price') or '(unavailable)'}")
    print(f"OriginalPrice(raw): {string_value(meal, 'originalPrice', 'original_price') or '(unavailable)'}")
    print(f"DiscountType: {string_value(meal, 'discountType', 'discount_type') or '(unavailable)'}")


def print_detail_summary(summary: dict[str, Any]) -> None:
    print()
    print("MEAL DETAIL SUMMARY")
    print("-------------------")
    for round_index, round_record in enumerate(summary.get("rounds", []), start=1):
        if not isinstance(round_record, dict):
            continue
        print(
            f"Round {round_index}: id={round_record.get('id')} "
            f"name={round_record.get('name') or '(unnamed)'} "
            f"min={round_record.get('minQuantity')} "
            f"max={round_record.get('maxQuantity')}"
        )
        for choice_index, choice in enumerate(round_record.get("choices", []), start=1):
            if not isinstance(choice, dict):
                continue
            print(
                f"  [{choice_index}] {choice.get('name')} "
                f"· code={choice.get('code')} "
                f"· qty={choice.get('quantity')} "
                f"· default={choice.get('isDefault')} "
                f"· modify={'YES' if choice.get('supportModify') else 'NO'}"
            )


def interactively_resolve_configuration(
    matcher: RoundChoiceMatcher,
    detail: dict[str, Any],
    *,
    product_code: str,
    intent: dict[str, Any],
):
    async def _resolve():
        selections: dict[str, dict[str, str]] = {}

        for _ in range(10):
            result = await matcher.match(
                detail,
                product_code=product_code,
                intent=intent,
                selections=selections,
            )

            if result.decision == "AUTO" and result.resolved_meal:
                return result

            if not result.confirmation_candidates:
                raise BusinessError(
                    "CONFIGURATION_UNRESOLVED",
                    "套餐内部配置未能生成可人工确认的 MCP 候选。",
                    409,
                )

            print()
            print("NEEDS CONFIGURATION CONFIRMATION")
            print("--------------------------------")

            changed = False
            for group in result.confirmation_candidates:
                if not isinstance(group, dict):
                    continue
                request_key = str(group.get("request_key") or "")
                requested_name = str(group.get("requested_name") or "")
                candidates = [
                    item for item in group.get("candidates", [])
                    if isinstance(item, dict)
                ]
                if not request_key or not candidates:
                    continue

                print()
                print(
                    f"Request: {requested_name or request_key} "
                    f"(request_key={request_key})"
                )
                for index, item in enumerate(candidates, start=1):
                    print(
                        f"[{index}] "
                        f"{item.get('name') or '(unnamed)'} "
                        f"· Round {item.get('round_id')} "
                        f"· ProductCode {item.get('product_code')} "
                        f"· score={item.get('score')}"
                    )

                chosen_index = choose_index(
                    len(candidates),
                    f"Select configuration for {requested_name or request_key} [1-{len(candidates)}]: ",
                )
                chosen = candidates[chosen_index]
                round_id = chosen.get("round_id")
                product_code_value = chosen.get("product_code")
                if not isinstance(round_id, str) or not isinstance(product_code_value, str):
                    raise BusinessError(
                        "MCP_SCHEMA_CHANGED",
                        "配置候选缺少 round_id/product_code。",
                        502,
                    )
                selections[request_key] = {
                    "round_id": round_id,
                    "product_code": product_code_value,
                }
                changed = True

            if not changed:
                raise BusinessError(
                    "CONFIGURATION_UNRESOLVED",
                    "没有可选择的套餐内部配置候选。",
                    409,
                )

        raise BusinessError(
            "CONFIGURATION_LOOP_LIMIT",
            "套餐内部配置确认次数过多，已停止。",
            409,
        )

    return _resolve()


async def main() -> int:
    args = parse_args()
    customizations = (
        args.customization
        if args.customization is not None
        else ["可乐少冰"]
    )

    if not settings.mcd_mcp_token:
        print("MCD_MCP_TOKEN is empty in backend/.env.")
        return 2

    client = McDonaldsMCPClient(settings)
    adapter = McpToolAdapter(client)
    meal_matcher = MealCandidateMatcher(settings)
    configuration_matcher = RoundChoiceMatcher(settings)

    try:
        tools = await adapter.refresh_tools()
        print("MCP CONNECTED")
        print(f"TOOLS LIST PASS: {len(tools)} tools")

        # 1. Store search
        search_context = McdOrderContext(
            city=args.city or None,
            store_query=args.store_query,
            meal_query=args.meal_query,
            order_type=1,
            be_type=1,
            search_type=2,
        )

        print()
        print("CALL query-nearby-stores")
        store_result = await adapter.call("search_stores", search_context)
        save_snapshot("stores", store_result, args.debug_snapshot)
        stores = records(
            store_result,
            ("stores", "restaurants", "items", "data"),
        )
        print(f"STORE SEARCH PASS: {len(stores)} candidate(s)")

        store = select_by_code_or_index(
            stores,
            specified_code=args.store_code,
            code_getter=provider_store_code,
            render=render_store,
            prompt_name="store",
        )
        store_code = provider_store_code(store)
        if not store_code:
            raise BusinessError(
                "MCP_SCHEMA_CHANGED",
                "Selected store has no storeCode.",
                502,
            )

        print()
        print("SELECTED STORE")
        print(f"Name: {provider_record_name(store)}")
        print(f"StoreCode: {store_code}")
        print(f"Address: {provider_address(store) or '(unavailable)'}")

        context = McdOrderContext(
            city=args.city or None,
            store_query=args.store_query,
            meal_query=args.meal_query,
            store_code=store_code,
            store_name=provider_record_name(store),
            order_type=1,
            be_type=1,
            search_type=2,
            reservation_date=string_value(
                store,
                "reservationDate",
                "reservation_date",
            ),
        )

        # 2. Menu
        print()
        print("CALL query-meals")
        menu_result = await adapter.call("get_menu", context)
        save_snapshot("menu", menu_result, args.debug_snapshot)
        menu = menu_product_candidates(menu_result)
        print(f"MENU PASS: {len(menu)} meals")

        if args.product_code:
            meal = select_by_code_or_index(
                menu,
                specified_code=args.product_code,
                code_getter=provider_product_code,
                render=render_meal,
                prompt_name="meal",
            )
        else:
            match = await meal_matcher.match(args.meal_query, menu)
            if match.decision == "NONE" or not match.candidate_records:
                raise BusinessError(
                    "MEAL_NOT_FOUND",
                    "No meal candidates matched the requested meal.",
                    409,
                )

            print()
            print("MEAL MATCH")
            print(f"Query: {args.meal_query}")
            print(f"Method: {match.method}")
            print(f"Confidence: {match.confidence:.0%}")
            print(
                "Margin: "
                + ("n/a" if match.margin is None else f"{match.margin:.0%}")
            )

            if match.decision == "AUTO" and match.selected_product_code:
                meal = next(
                    (
                        item
                        for item in match.candidate_records
                        if provider_product_code(item)
                        == match.selected_product_code
                    ),
                    None,
                )
                if not meal:
                    raise BusinessError(
                        "MCP_SCHEMA_CHANGED",
                        "Auto meal match is not present in MCP candidates.",
                        502,
                    )
            else:
                print("MEAL MATCH REQUIRES CONFIRMATION")
                meal = select_by_code_or_index(
                    match.candidate_records,
                    specified_code=None,
                    code_getter=provider_product_code,
                    render=render_meal,
                    prompt_name="meal",
                )

        product_code = provider_product_code(meal)
        if not product_code:
            raise BusinessError(
                "MCP_SCHEMA_CHANGED",
                "Selected meal has no productCode.",
                502,
            )

        print()
        print("SELECTED MEAL")
        print(f"Name: {provider_record_name(meal)}")
        print(f"ProductCode: {product_code}")
        print(
            "Menu discountType: "
            f"{string_value(meal, 'discountType', 'discount_type') or '(none)'}"
        )
        print(
            "Menu currentPrice(raw): "
            f"{string_value(meal, 'currentPrice', 'current_price') or '(none)'}"
        )
        print(
            "Menu originalPrice(raw): "
            f"{string_value(meal, 'originalPrice', 'original_price') or '(none)'}"
        )

        # 3. Meal detail
        detail_context = context.with_updates(product_code=product_code)

        print()
        print("CALL query-meal-detail")
        detail = await adapter.call("get_meal_detail", detail_context)
        save_snapshot("meal-detail", detail, args.debug_snapshot)
        print("MEAL DETAIL PASS")

        summary = meal_detail_summary(detail)
        save_snapshot(
            "meal-detail-summary",
            summary,
            args.debug_snapshot,
        )
        print_detail_summary(summary)

        # 4. Configuration resolution
        intent = {
            "main": args.main,
            "side": args.side,
            "drink": args.drink,
            "customizations": customizations,
        }

        configuration = await interactively_resolve_configuration(
            configuration_matcher,
            detail,
            product_code=product_code,
            intent=intent,
        )

        resolved = configuration.resolved_meal
        if not resolved:
            raise BusinessError(
                "CONFIGURATION_UNRESOLVED",
                "No resolved MCP configuration was produced.",
                409,
            )

        print()
        print("CONFIGURATION RESOLVED")
        for request_key, row in configuration.configuration_match.get(
            "requests", {}
        ).items():
            if isinstance(row, dict) and row.get("round_id"):
                print(
                    f"{request_key}: "
                    f"{row.get('requested')} "
                    f"→ Round {row.get('round_id')} "
                    f"→ {row.get('name')} "
                    f"({row.get('product_code')}) "
                    f"· {row.get('method')}"
                )

        for modification in resolved.modifications:
            if modification.quantity > 0:
                print(
                    f"MODIFICATION: {modification.name} "
                    f"· code={modification.code} "
                    f"· key={modification.key} "
                    f"· quantity={modification.quantity}"
                )

        mcp_items = resolved.mcp_ready_items()
        validate_mcp_ready_items(mcp_items)

        print()
        print("MCP-READY ITEMS")
        print(json.dumps(mcp_items, ensure_ascii=False, indent=2))

        # 5. Calculate price
        price_context = detail_context.with_updates(
            resolved_mcd_items=mcp_items,
        )

        print()
        print("CALL calculate-price")
        price_result = await adapter.call(
            "calculate_price",
            price_context,
        )
        save_snapshot(
            "calculate-price",
            price_result,
            args.debug_snapshot,
        )
        print("CALCULATE PRICE PASS")

        quote = normalize_price_quote(price_result)
        take_way_code = pickup_take_way_code(
            price_result,
            args.takeaway_type,
        )

        display_money(
            "Calculated final price",
            quote.final_price_cents,
        )
        display_money(
            "Calculated discount",
            quote.discount_cents,
        )
        print(f"Quote discountType: {quote.provider_discount_type!r}")
        print(f"takeWayCode: {take_way_code}")
        print_interesting(
            "CALCULATE-PRICE EVIDENCE",
            price_result,
        )

        # 6. Real create order
        print()
        print("=" * 72)
        print("WARNING: REAL ORDER CREATION")
        print("=" * 72)
        print("The next step creates ONE REAL UNPAID McDonald's order.")
        print("No payment will be performed.")
        print("The payment URL will NOT be printed or opened.")
        print("withOrder is NOT intentionally sent, so this probe does not intentionally buy a McGold card.")
        print("create-order will NOT be automatically retried.")
        print()
        print(f"Store: {provider_record_name(store)}")
        print(f"Meal: {provider_record_name(meal)}")
        print(f"calculate-price: ¥{quote.final_price_cents / 100:.2f}")
        print()
        print("If create-order times out or its result is unknown:")
        print("DO NOT RUN THE SCRIPT AGAIN blindly.")
        print("Check the official McDonald's order history first.")
        print()

        if not sys.stdin.isatty():
            print("CREATE REFUSED: interactive terminal required.")
            return 2

        confirmation = input(
            "Type exactly CREATE to create this real unpaid order: "
        ).strip()

        if confirmation != "CREATE":
            print("Cancelled. No order created.")
            return 0

        create_context = price_context.with_updates(
            take_way_code=take_way_code,
        )

        print()
        print("CALL create-order (ONE ATTEMPT ONLY)")

        try:
            created = await adapter.call(
                "create_order",
                create_context,
            )
        except McpCreateUnknownResultError as error:
            print("CREATE RESULT UNKNOWN")
            print(str(error))
            print("NO RETRY WAS PERFORMED.")
            print("Check official McDonald's order history before doing anything else.")
            return 5

        save_snapshot(
            "create-order",
            created,
            args.debug_snapshot,
        )

        normalized_created = normalize_created_order(created)
        order_id = normalized_created.order_id

        print("CREATE ORDER RETURNED SUCCESSFULLY")
        print(f"OrderId: {order_id or '(not found)'}")
        print("Payment: NOT ATTEMPTED")
        print("Payment URL: [NOT DISPLAYED]")

        print_interesting(
            "CREATE-ORDER BENEFIT / PRICE EVIDENCE",
            created,
        )

        # 7. Read-only query of created order
        query_result: dict[str, Any] | None = None
        if order_id:
            print()
            print("CALL query-order (READ-ONLY, ONCE)")
            try:
                query_result = await adapter.call(
                    "query_order",
                    create_context.with_updates(
                        order_id=str(order_id),
                    ),
                )
                save_snapshot(
                    "query-order",
                    query_result,
                    args.debug_snapshot,
                )
                print("QUERY ORDER PASS")
                print_interesting(
                    "QUERY-ORDER BENEFIT / PRICE EVIDENCE",
                    query_result,
                )
            except McpError as error:
                print(
                    f"QUERY ORDER FAILED: "
                    f"{getattr(error, 'code', 'MCP_ERROR')}: "
                    f"{getattr(error, 'message', str(error))}"
                )
                print("The order already exists. create-order will NOT be retried.")

        # 8. Compare normalized cents.  calculate-price is already cents;
        # create/query amounts are documented by live snapshots as yuan.
        print()
        print("COMPARISON")
        print("----------")
        print(f"calculate-price: ¥{quote.final_price_cents / 100:.2f}")
        if normalized_created.real_total_amount_cents is None:
            print("create-order:    unavailable")
        else:
            print(f"create-order:    ¥{normalized_created.real_total_amount_cents / 100:.2f}")
        normalized_query = normalize_provider_order(query_result) if query_result else None
        if normalized_query and normalized_query.real_total_amount_cents is not None:
            print(f"query-order:     ¥{normalized_query.real_total_amount_cents / 100:.2f}")
        if normalized_created.real_total_amount_cents == quote.final_price_cents:
            print("MATCH ✅")
        else:
            print("MISMATCH — do not infer a benefit or retry create-order.")

        final_result = {
            "timestamp": datetime.now(UTC).isoformat(),
            "store": {
                "name": provider_record_name(store),
                "storeCode": store_code,
            },
            "meal": {
                "name": provider_record_name(meal),
                "productCode": product_code,
                "discountType": string_value(
                    meal,
                    "discountType",
                    "discount_type",
                ),
                "currentPriceRaw": string_value(
                    meal,
                    "currentPrice",
                    "current_price",
                ),
                "originalPriceRaw": string_value(
                    meal,
                    "originalPrice",
                    "original_price",
                ),
            },
            "mcpReadyItems": mcp_items,
            "calculatePrice": {
                "finalPriceCents": quote.final_price_cents,
                "discountCents": quote.discount_cents,
                "providerDiscountType": quote.provider_discount_type,
                "response": redact(price_result),
            },
            "createOrder": {
                "orderId": str(order_id) if order_id else None,
                "response": redact(created),
            },
            "queryOrder": redact(query_result) if query_result else None,
            "payment": "NOT_ATTEMPTED",
        }

        result_file = save_final_result(final_result)
        print()
        print(f"Sanitized result saved to: {result_file}")
        print("PAYMENT: NOT ATTEMPTED")
        print("Do not pay this diagnostic order unless you independently choose to.")
        return 0

    except BusinessError as error:
        detail = getattr(error, "detail", {})
        print()
        print("BUSINESS ERROR")
        print(f"Code: {detail.get('code', 'BUSINESS_ERROR')}")
        print(f"Message: {detail.get('message', str(error))}")
        return 10

    except McpError as error:
        print()
        print("MCP ERROR")
        print(f"Code: {getattr(error, 'code', 'MCP_ERROR')}")
        print(f"Message: {getattr(error, 'message', str(error))}")
        return 11


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
