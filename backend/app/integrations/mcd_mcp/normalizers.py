"""Structural MCP response parsing and request DTO normalizers.

All provider codes in this module come from MCP responses.  In particular,
the request DTO does not reuse response-only labels such as ``roundCode`` or
``productName``: it follows the nested ``calculate-price``/``create-order``
schema discovered from the official MCP.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Iterable

from app.core.errors import BusinessError


def normalized_text(value: str) -> str:
    return re.sub(r"[\s\-+，,。:：]", "", value).lower()


def walk_records(value: Any) -> Iterable[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for nested in value.values():
            yield from walk_records(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from walk_records(nested)


def string_value(record: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = record.get(key)
        if isinstance(value, (str, int)) and str(value):
            return str(value)
    return None


def provider_record_name(record: dict[str, Any]) -> str | None:
    """Read a provider display name without falling back to an opaque code."""
    return string_value(
        record,
        "storeName", "store_name", "displayName", "display_name", "name", "title",
        "productName", "product_name", "itemName", "item_name",
    )


def provider_store_code(record: dict[str, Any]) -> str | None:
    return string_value(record, "storeCode", "store_code", "storeId", "store_id", "restaurantId")


def provider_product_code(record: dict[str, Any]) -> str | None:
    return string_value(record, "productCode", "product_code", "comboCode", "combo_code", "itemCode", "item_code", "code", "skuCode", "sku_code")


def provider_record_code(record: dict[str, Any]) -> str | None:
    return provider_store_code(record) or provider_product_code(record) or string_value(record, "id")


def provider_address(record: dict[str, Any]) -> str | None:
    return string_value(record, "address", "storeAddress", "store_address")


def provider_distance(record: dict[str, Any]) -> str | None:
    return string_value(record, "distance", "distanceText", "distance_text")


def records_in_named_collections(payload: dict[str, Any], names: set[str]) -> list[dict[str, Any]]:
    normalized_names = {name.lower().replace("_", "") for name in names}
    result: list[dict[str, Any]] = []
    for record in walk_records(payload):
        for key, value in record.items():
            if key.lower().replace("_", "") in normalized_names and isinstance(value, list):
                result.extend(item for item in value if isinstance(item, dict))
    return result


def menu_product_candidates(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract menu candidates from both list and code-keyed MCP responses.

    The live ``query-meals`` response currently supplies its category list as
    lightweight ``{code, tags}`` rows and its full product facts as
    ``data.meals = {productCode: {name, currentPrice, ...}}``.  The map key is
    an official MCP product code, so copying it into ``productCode`` preserves
    the source without inventing any menu fact.
    """
    candidates: list[dict[str, Any]] = []
    seen_codes: set[str] = set()

    def add(candidate: dict[str, Any]) -> None:
        code, name = provider_product_code(candidate), provider_record_name(candidate)
        if code and name and code not in seen_codes:
            candidates.append(candidate)
            seen_codes.add(code)

    for record in walk_records(payload):
        for key in ("products", "menu", "items"):
            collection = record.get(key)
            if isinstance(collection, list):
                for item in collection:
                    if isinstance(item, dict):
                        add(item)
        meals = record.get("meals")
        if isinstance(meals, list):
            for item in meals:
                if isinstance(item, dict):
                    add(item)
        elif isinstance(meals, dict):
            for map_code, item in meals.items():
                if isinstance(item, dict):
                    candidate = dict(item)
                    candidate.setdefault("productCode", str(map_code))
                    add(candidate)
    return candidates


class CandidateSelectionError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def select_provider_candidate(
    candidates: list[dict[str, Any]],
    *,
    code_getter: callable,
    specified_code: str | None = None,
    selection_text: str | None = None,
) -> dict[str, Any]:
    """Select only a candidate returned in this response; never trust an ID alone."""
    if not candidates:
        raise CandidateSelectionError("NO_CANDIDATES", "no candidates found")
    if specified_code:
        selected = [item for item in candidates if code_getter(item) == specified_code]
        if len(selected) == 1:
            return selected[0]
        raise CandidateSelectionError("SPECIFIED_CODE_NOT_FOUND", "specified code is not present in the current MCP candidates")
    if len(candidates) == 1:
        return candidates[0]
    if selection_text is None:
        raise CandidateSelectionError("MANUAL_SELECTION_REQUIRED", "manual selection required")
    try:
        index = int(selection_text)
    except (TypeError, ValueError) as error:
        raise CandidateSelectionError("INVALID_SELECTION", "selection must be a number") from error
    if not 1 <= index <= len(candidates):
        raise CandidateSelectionError("INVALID_SELECTION", "selection is outside the displayed candidate range")
    return candidates[index - 1]


def _is_default(record: dict[str, Any]) -> bool:
    return record.get("isDefault") in (True, 1, "1") or record.get("is_default") in (True, 1, "1")


def _positive_quantity(record: dict[str, Any], *keys: str) -> int | None:
    for key in keys:
        value = record.get(key)
        if isinstance(value, int) and value >= 0:
            return value
    return None


@dataclass(frozen=True)
class ResolvedComboItem:
    code: str
    name: str
    quantity: int
    role: str | None
    source: dict[str, Any]


@dataclass(frozen=True)
class ResolvedModification:
    code: str
    name: str
    key: str
    quantity: int
    source: dict[str, Any]


@dataclass(frozen=True)
class ResolvedRound:
    round: str
    items: list[ResolvedComboItem]


@dataclass(frozen=True)
class ResolvedMeal:
    product_code: str
    rounds: list[ResolvedRound]
    modifications: list[ResolvedModification]

    def mcp_ready_items(self) -> list[dict[str, Any]]:
        """Return the official calculate-price/create-order request shape."""
        item: dict[str, Any] = {"productCode": self.product_code, "quantity": 1}
        if self.modifications:
            item["modification"] = {"values": [
                {"code": value.code, "key": value.key, "quantity": value.quantity}
                for value in self.modifications
            ]}
        if self.rounds:
            item["roundList"] = [{
                "round": round_item.round,
                "comboItemList": [
                    {"code": combo.code, "quantity": combo.quantity}
                    for combo in round_item.items
                ],
            } for round_item in self.rounds]
        return [item]


def _item_records(detail: dict[str, Any]) -> list[dict[str, Any]]:
    collections = records_in_named_collections(
        detail, {"roundList", "rounds", "comboItemList", "comboItems", "items", "itemList", "components"},
    )
    return [record for record in collections if provider_record_name(record) and provider_product_code(record)]


def _matching_component(record: dict[str, Any], requested: str) -> bool:
    desired = normalized_text(requested)
    return desired == normalized_text(provider_record_name(record) or "")


def _live_round_choices(detail: dict[str, Any]) -> list[dict[str, Any]]:
    """Read the actual ``rounds[].id/choices[]`` meal-detail shape."""
    return [
        round_record
        for round_record in records_in_named_collections(detail, {"rounds"})
        if isinstance(round_record.get("id"), (str, int)) and isinstance(round_record.get("choices"), list)
    ]


def _resolved_components(detail: dict[str, Any], intent: dict[str, Any]) -> list[ResolvedComboItem]:
    live_rounds = _live_round_choices(detail)
    if live_rounds:
        requested = [str(intent.get(field) or "") for field in ("main", "side", "drink") if intent.get(field)]
        all_choices = [
            choice for round_record in live_rounds for choice in round_record["choices"]
            if isinstance(choice, dict) and provider_product_code(choice) and provider_record_name(choice)
        ]
        for requested_name in requested:
            if len([choice for choice in all_choices if _matching_component(choice, requested_name)]) != 1:
                raise BusinessError("ORIGINAL_CONFIGURATION_UNAVAILABLE", f"当前门店套餐未找到唯一的客户要求「{requested_name}」，系统不会自动替换。", 409)
        resolved: list[ResolvedComboItem] = []
        for round_record in live_rounds:
            round_value = str(round_record["id"])
            choices = [choice for choice in round_record["choices"] if isinstance(choice, dict) and provider_product_code(choice) and provider_record_name(choice)]
            requested_matches = [choice for choice in choices if any(_matching_component(choice, item) for item in requested)]
            if len(requested_matches) > 1:
                raise BusinessError("ORIGINAL_CONFIGURATION_UNAVAILABLE", "客户要求在同一套餐轮次中匹配到多个商品，系统不会猜测替换项。", 409)
            selected = requested_matches or [choice for choice in choices if _is_default(choice) and (_positive_quantity(choice, "quantity") or 0) >= 1]
            if not selected:
                # A round with no default selection can only be completed by
                # a conscious administrator choice; never synthesize one.
                if int(round_record.get("minQuantity", 0) or 0) > 0:
                    raise BusinessError("MCP_SCHEMA_CHANGED", "query-meal-detail 轮次没有可确认的默认 choice。", 502)
                continue
            for choice in selected:
                code, name = provider_product_code(choice), provider_record_name(choice)
                quantity = _positive_quantity(choice, "quantity")
                if not code or not name or quantity is None or quantity < 1:
                    raise BusinessError("MCP_SCHEMA_CHANGED", "query-meal-detail 默认 choice 缺少 product code 或 quantity。", 502)
                source = {**choice, "__mcp_round": round_value}
                resolved.append(ResolvedComboItem(code, name, quantity, None, source))
        return resolved

    records = _item_records(detail)
    requested_by_role = {field: str(intent.get(field) or "") for field in ("main", "side", "drink")}
    selected: list[dict[str, Any]] = []
    for field, requested in requested_by_role.items():
        if not requested:
            continue
        matches = [record for record in records if _matching_component(record, requested)]
        if len(matches) != 1:
            raise BusinessError("ORIGINAL_CONFIGURATION_UNAVAILABLE", f"当前门店套餐未找到客户要求的「{requested}」，系统不会自动替换。", 409)
        selected.append(matches[0])
    selected_codes = {provider_product_code(record) for record in selected}
    for record in records:
        role = string_value(record, "role", "itemRole", "item_role")
        if _is_default(record) and (not role or not requested_by_role.get(role)) and provider_product_code(record) not in selected_codes:
            selected.append(record)
            selected_codes.add(provider_product_code(record))
    if records and not selected:
        raise BusinessError("MCP_SCHEMA_CHANGED", "query-meal-detail 返回了套餐选项，但未提供 isDefault=1 的默认选择。", 502)
    resolved: list[ResolvedComboItem] = []
    for record in selected:
        code = provider_product_code(record)
        name = provider_record_name(record)
        if not code or not name:
            continue
        quantity = _positive_quantity(record, "quantity")
        if quantity is None or quantity < 1:
            raise BusinessError("MCP_SCHEMA_CHANGED", "query-meal-detail 默认套餐项未返回 quantity>=1。", 502)
        resolved.append(ResolvedComboItem(code, name, quantity, string_value(record, "role", "itemRole", "item_role"), record))
    return resolved


def _rounds(detail: dict[str, Any], components: list[ResolvedComboItem]) -> list[ResolvedRound]:
    if components and all(isinstance(item.source.get("__mcp_round"), str) for item in components):
        grouped: dict[str, list[ResolvedComboItem]] = {}
        for item in components:
            grouped.setdefault(str(item.source["__mcp_round"]), []).append(item)
        return [ResolvedRound(round_value, items) for round_value, items in grouped.items()]

    selected_codes = {item.code for item in components}
    resolved: list[ResolvedRound] = []
    for round_record in records_in_named_collections(detail, {"roundList", "rounds"}):
        round_value = string_value(round_record, "round")
        children = [
            item for item in records_in_named_collections(round_record, {"comboItemList", "comboItems", "items", "itemList"})
            if provider_product_code(item) in selected_codes
        ]
        if not children:
            continue
        if not round_value:
            raise BusinessError("MCP_SCHEMA_CHANGED", "query-meal-detail roundList 未返回可用于请求的 round。", 502)
        resolved.append(ResolvedRound(
            round=round_value,
            items=[item for item in components if item.code in {provider_product_code(child) for child in children}],
        ))
    return resolved


def _modification_records(detail: dict[str, Any]) -> list[dict[str, Any]]:
    collections = records_in_named_collections(detail, {"customizations", "modifications", "modificationList", "optionList", "options"})
    return [record for record in collections if provider_record_name(record)]


def _matches_modification_request(record: dict[str, Any], requested: str) -> bool:
    desired = normalized_text(requested)
    option_name = normalized_text(provider_record_name(record) or "")
    target_name = normalized_text(string_value(record, "target", "targetName", "productName", "product_name") or "")
    requested_target = desired.replace(option_name, "") if option_name else ""
    return (
        desired == option_name
        or desired in normalized_text(f"{option_name}{target_name}")
        or (bool(option_name) and option_name in desired and bool(requested_target) and requested_target in target_name)
    )


def _modification_values(detail: dict[str, Any], intent: dict[str, Any]) -> list[ResolvedModification]:
    # Live query-meal-detail nests modification groups below the selected
    # ``rounds[].choices[]`` record.  Preserve selectedKey/unselectedKey from
    # that response verbatim; only the user can choose a non-default value.
    live_groups: list[list[dict[str, Any]]] = []
    for component in _resolved_components(detail, intent):
        modification = component.source.get("modification")
        if not isinstance(modification, dict) or not isinstance(modification.get("items"), list):
            continue
        for group in modification["items"]:
            values = group.get("values") if isinstance(group, dict) else None
            if isinstance(values, list) and values:
                live_groups.append([
                    {**value, "targetName": component.name}
                    for value in values if isinstance(value, dict) and provider_record_name(value)
                ])
    live_groups = [group for group in live_groups if group]
    if live_groups:
        overrides: dict[int, int] = {}
        for requested in intent.get("customizations", []):
            matches = [
                (group_index, value_index)
                for group_index, group in enumerate(live_groups)
                for value_index, value in enumerate(group)
                if _matches_modification_request(value, str(requested))
            ]
            if len(matches) != 1:
                raise BusinessError("CONFIGURATION_INVALID", f"当前商品没有找到唯一且合法的「{requested}」配置。", 409)
            group_index, value_index = matches[0]
            if group_index in overrides and overrides[group_index] != value_index:
                raise BusinessError("CONFIGURATION_INVALID", "同一特调组选中了互斥选项。", 409)
            overrides[group_index] = value_index

        resolved: list[ResolvedModification] = []
        for group_index, group in enumerate(live_groups):
            selected_indexes = {overrides[group_index]} if group_index in overrides else {
                index for index, value in enumerate(group) if (_positive_quantity(value, "selectedQuantity", "selected_quantity") or 0) > 0
            }
            if not selected_indexes:
                raise BusinessError("MCP_SCHEMA_CHANGED", "query-meal-detail 特调组没有可确认的默认选择。", 502)
            for index, value in enumerate(group):
                code = string_value(value, "code", "modificationCode", "modification_code")
                name = provider_record_name(value) or code
                if not code or not name:
                    raise BusinessError("MCP_SCHEMA_CHANGED", "query-meal-detail modification 缺少 code。", 502)
                if index in selected_indexes:
                    key = string_value(value, "selectedKey", "selected_key")
                    quantity = max(1, _positive_quantity(value, "selectedQuantity", "selected_quantity") or 0)
                else:
                    key = string_value(value, "unselectedKey", "unselected_key")
                    quantity = _positive_quantity(value, "unselectedQuantity", "unselected_quantity") or 0
                if key:
                    resolved.append(ResolvedModification(code, name, key, quantity, value))
        return resolved

    records = _modification_records(detail)
    selected_records = [record for record in records if _is_default(record)]
    for requested in intent.get("customizations", []):
        matches = [record for record in records if _matches_modification_request(record, str(requested))]
        if len(matches) != 1:
            raise BusinessError("CONFIGURATION_INVALID", f"当前商品没有找到唯一且合法的「{requested}」配置。", 409)
        if matches[0] not in selected_records:
            selected_records.append(matches[0])

    resolved: list[ResolvedModification] = []
    for record in selected_records:
        code = string_value(record, "code", "modificationCode", "modification_code")
        selected_key = string_value(record, "selectedKey", "selected_key")
        selected_quantity = _positive_quantity(record, "selectedQuantity", "selected_quantity", "quantity")
        if not code or not selected_key or selected_quantity is None:
            raise BusinessError("MCP_SCHEMA_CHANGED", "query-meal-detail modification 缺少 code、selectedKey 或 selectedQuantity。", 502)
        name = provider_record_name(record) or code
        resolved.append(ResolvedModification(code, name, selected_key, selected_quantity, record))
        unselected_key = string_value(record, "unselectedKey", "unselected_key")
        if unselected_key:
            unselected_quantity = _positive_quantity(record, "unselectedQuantity", "unselected_quantity")
            if unselected_quantity is None:
                raise BusinessError("MCP_SCHEMA_CHANGED", "query-meal-detail modification 的 unselectedKey 未提供 unselectedQuantity。", 502)
            resolved.append(ResolvedModification(code, name, unselected_key, unselected_quantity, record))
    return resolved


def resolve_meal(detail: dict[str, Any], *, product_code: str, intent: dict[str, Any]) -> ResolvedMeal:
    """Resolve default/detail facts into the MCP request DTO, never response labels."""
    components = _resolved_components(detail, intent)
    return ResolvedMeal(product_code, _rounds(detail, components), _modification_values(detail, intent))


def _validate_modification(value: Any, *, location: str) -> None:
    if not isinstance(value, dict) or not isinstance(value.get("values"), list) or not value["values"]:
        raise ValueError(f"{location}.modification.values must be a non-empty list")
    for option in value["values"]:
        if not isinstance(option, dict) or not isinstance(option.get("code"), str) or not isinstance(option.get("key"), str):
            raise ValueError(f"{location}.modification.values requires provider code and key")
        if not isinstance(option.get("quantity"), int) or option["quantity"] < 0:
            raise ValueError(f"{location}.modification.values quantity must be >= 0")


def validate_mcp_ready_items(items: Any) -> None:
    """Reject the old response-shaped payload before it reaches MCP."""
    if not isinstance(items, list) or not items:
        raise ValueError("items must be a non-empty list")
    for index, item in enumerate(items):
        location = f"items[{index}]"
        if not isinstance(item, dict) or "customizations" in item:
            raise ValueError(f"{location} must not contain response-only customizations")
        if not isinstance(item.get("productCode"), str) or not isinstance(item.get("quantity"), int) or item["quantity"] < 1:
            raise ValueError(f"{location} requires productCode and quantity >= 1")
        if "modification" in item:
            _validate_modification(item["modification"], location=location)
        if "roundList" not in item:
            continue
        if not isinstance(item["roundList"], list) or not item["roundList"]:
            raise ValueError(f"{location}.roundList must be a non-empty list when present")
        for round_index, round_item in enumerate(item["roundList"]):
            round_location = f"{location}.roundList[{round_index}]"
            if not isinstance(round_item, dict) or not isinstance(round_item.get("round"), str):
                raise ValueError(f"{round_location} requires the provider round value")
            combos = round_item.get("comboItemList")
            if not isinstance(combos, list) or not combos:
                raise ValueError(f"{round_location}.comboItemList must be a non-empty list")
            for combo_index, combo in enumerate(combos):
                combo_location = f"{round_location}.comboItemList[{combo_index}]"
                if not isinstance(combo, dict) or not isinstance(combo.get("code"), str):
                    raise ValueError(f"{combo_location} requires provider code")
                if not isinstance(combo.get("quantity"), int) or combo["quantity"] < 1:
                    raise ValueError(f"{combo_location} quantity must be >= 1")
                if "modification" in combo:
                    _validate_modification(combo["modification"], location=combo_location)


def items_snapshot_hash(items: list[dict[str, Any]]) -> str:
    encoded = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class NormalizedPriceQuote:
    original_price_cents: int | None
    product_price_cents: int | None
    delivery_price_cents: int | None
    discount_cents: int
    final_price_cents: int
    provider_discount_type: str | None
    provider_benefit_type: str | None
    raw: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def yuan_to_cents(value: Any, *, field_name: str) -> int | None:
    """Convert real provider order amounts, documented by live snapshots as yuan.

    calculate-price is intentionally *not* routed through this helper: its
    official fields are already cents.  Decimal prevents a floating-point
    amount such as 28.00 from becoming 2799 or 2801 cents.
    """
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (str, int, float, Decimal)):
        raise BusinessError("MCP_ORDER_SCHEMA_CHANGED", f"{field_name} 必须是以元表示的金额。", 502)
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError) as error:
        raise BusinessError("MCP_ORDER_SCHEMA_CHANGED", f"{field_name} 不是合法金额。", 502) from error
    if not amount.is_finite() or amount < 0:
        raise BusinessError("MCP_ORDER_SCHEMA_CHANGED", f"{field_name} 必须是非负金额。", 502)
    cents = (amount * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    if cents != amount * Decimal("100"):
        raise BusinessError("MCP_ORDER_SCHEMA_CHANGED", f"{field_name} 的精度超过分。", 502)
    return int(cents)


def _response_data(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    return data if isinstance(data, dict) else payload


def _coupon_names(record: dict[str, Any]) -> list[str]:
    coupons = record.get("couponList") or record.get("coupon_list")
    if not isinstance(coupons, list):
        return []
    return [name for item in coupons if isinstance(item, dict) and (name := string_value(item, "couponName", "coupon_name", "name"))]


@dataclass(frozen=True)
class NormalizedCreatedOrder:
    """Strictly normalized create-order response from the live `data` shape."""

    order_id: str | None
    pay_id: str | None
    pay_h5_url: str | None
    total_amount_cents: int | None
    real_total_amount_cents: int | None
    discount_amount_cents: int | None
    product_price_cents: int | None
    coupon_names: list[str]
    provider_status: str | None
    pickup_code: str | None
    raw: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class NormalizedProviderOrder:
    """Strictly normalized query-order response from the live `data` shape."""

    order_id: str | None
    provider_status_code: str | None
    provider_status_label: str | None
    total_amount_cents: int | None
    real_total_amount_cents: int | None
    discount_amount_cents: int | None
    product_price_cents: int | None
    coupon_names: list[str]
    pickup_code: str | None
    raw: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _normalize_order_amounts(record: dict[str, Any]) -> tuple[int | None, int | None, int | None, int | None]:
    return (
        yuan_to_cents(record.get("totalAmount"), field_name="totalAmount"),
        yuan_to_cents(record.get("realTotalAmount"), field_name="realTotalAmount"),
        yuan_to_cents(record.get("totalDiscountAmount"), field_name="totalDiscountAmount"),
        yuan_to_cents(record.get("productPrice"), field_name="productPrice"),
    )


def normalize_created_order(payload: dict[str, Any]) -> NormalizedCreatedOrder:
    """Read only documented paths: data plus data.orderDetail from live MCP."""
    data = _response_data(payload)
    detail = data.get("orderDetail") if isinstance(data.get("orderDetail"), dict) else data
    total, real_total, discount, product = _normalize_order_amounts(detail)
    return NormalizedCreatedOrder(
        order_id=string_value(data, "orderId", "order_id") or string_value(detail, "orderId", "order_id"),
        pay_id=string_value(data, "payId", "pay_id") or string_value(detail, "payId", "pay_id"),
        pay_h5_url=string_value(data, "payH5Url", "pay_h5_url"),
        total_amount_cents=total,
        real_total_amount_cents=real_total,
        discount_amount_cents=discount,
        product_price_cents=product,
        coupon_names=_coupon_names(detail),
        provider_status=string_value(detail, "orderStatus", "order_status") or string_value(detail, "status"),
        pickup_code=string_value(detail, "pickupCode", "pickup_code"),
        raw=payload,
    )


def normalize_provider_order(payload: dict[str, Any]) -> NormalizedProviderOrder:
    """Read query-order fields from the observed data object, never by global search."""
    data = _response_data(payload)
    total, real_total, discount, product = _normalize_order_amounts(data)
    return NormalizedProviderOrder(
        order_id=string_value(data, "orderId", "order_id"),
        provider_status_code=string_value(data, "status", "statusCode", "status_code"),
        provider_status_label=string_value(data, "orderStatus", "order_status"),
        total_amount_cents=total,
        real_total_amount_cents=real_total,
        discount_amount_cents=discount,
        product_price_cents=product,
        coupon_names=_coupon_names(data),
        pickup_code=string_value(data, "pickupCode", "pickup_code"),
        raw=payload,
    )


def _integer(payload: dict[str, Any], keys: tuple[str, ...]) -> int | None:
    for record in walk_records(payload):
        for key in keys:
            value = record.get(key)
            if isinstance(value, int) and value >= 0:
                return value
    return None


def _provider_type(payload: dict[str, Any], *keys: str) -> str | None:
    for record in walk_records(payload):
        value = string_value(record, *keys)
        if value:
            return value
    return None


def normalize_price_quote(payload: dict[str, Any]) -> NormalizedPriceQuote:
    """Normalize only fields documented by the live MCP as values in cents."""
    # The official calculate-price Tool description explicitly states every
    # returned price field is in cents.  The live response uses the concise
    # ``price/originalPrice/productPrice/discount`` names, while older
    # environments returned the explicit *Cents variants.
    final_price = _integer(payload, ("totalCents", "total_cents", "payCents", "pay_cents", "finalPriceCents", "final_price_cents", "price"))
    if final_price is None:
        raise BusinessError("MCP_PRICE_SCHEMA_CHANGED", "calculate-price 未返回明确以 cents 表示的最终金额字段。", 502)
    return NormalizedPriceQuote(
        original_price_cents=_integer(payload, ("originalPriceCents", "original_price_cents", "originalCents", "original_cents", "originalPrice", "productOriginalPrice")),
        product_price_cents=_integer(payload, ("itemCents", "item_cents", "productPriceCents", "product_price_cents", "productPrice")),
        delivery_price_cents=_integer(payload, ("deliveryCents", "delivery_cents", "deliveryPriceCents", "delivery_price_cents", "deliveryPrice")),
        discount_cents=_integer(payload, ("discountCents", "discount_cents", "discount")) or 0,
        final_price_cents=final_price,
        provider_discount_type=_provider_type(payload, "discountType", "discount_type"),
        provider_benefit_type=_provider_type(payload, "benefitType", "benefit_type"),
        raw=payload,
    )


def pickup_take_way_code(payload: dict[str, Any], requested_takeaway: str = "") -> str:
    choices = records_in_named_collections(payload, {"takeWayList", "takewayList", "take_way_list"})
    candidates: list[tuple[str, str]] = []
    for choice in choices:
        code = string_value(choice, "code", "takeWayCode", "take_way_code")
        if code:
            candidates.append((code, string_value(choice, "name", "takeWayName", "take_way_name", "label", "description", "title", "subtitle") or ""))
    if len(candidates) == 1:
        return candidates[0][0]
    request = normalized_text(requested_takeaway)
    if any(term in request for term in ("堂食", "店内", "店内用餐")):
        matched = [code for code, label in candidates if any(term in label for term in ("堂食", "店内", "用餐"))]
    elif any(term in request for term in ("外带", "自取", "带走")):
        matched = [code for code, label in candidates if any(term in label for term in ("外带", "自取", "带走"))]
    else:
        pickup_terms = ("店内", "自取", "堂食", "到店")
        matched = [code for code, label in candidates if any(term in label for term in pickup_terms)]
    if len(matched) == 1:
        return matched[0]
    raise BusinessError("MCP_SCHEMA_CHANGED", "calculate-price 未返回与客户取餐方式唯一对应的 takeWayList[].code。", 502)


def normalized_discount_type(value: str | None) -> str:
    text = normalized_text(value or "")
    # These are distinct provider facts: a card bought together with the
    # order is not evidence that the account already applied that card.
    if ("withorder" in text or "随单购" in text or "随单" in text) and ("mcgold" in text or "麦金卡" in text):
        return "WITH_ORDER_MCGOLD"
    if ("withorder" in text or "随单购" in text or "随单" in text) and ("breakfast" in text or "早餐卡" in text):
        return "WITH_ORDER_BREAKFAST_CARD"
    if "mcgold" in text or "麦金卡" in text:
        return "MCGOLD"
    if "breakfast" in text or "早餐卡" in text:
        return "BREAKFAST_CARD"
    if "promotion" in text or "优惠" in text:
        return "PROMOTION"
    if "withorder" in text or "随单" in text:
        return "WITH_ORDER"
    return "UNKNOWN"


def _raw_value(record: dict[str, Any], *keys: str) -> str | int | float | None:
    for key in keys:
        value = record.get(key)
        if isinstance(value, (str, int, float)):
            return value
    return None


@dataclass(frozen=True)
class BenefitEvidence:
    """Safe, MCP-derived evidence used to validate a SKU-specific benefit.

    Menu amounts deliberately retain their provider representation: unlike
    calculate-price, query-meals does not currently document them as cents.
    They are useful diagnostics but are never compared across units here.
    """

    expected: str
    menu_discount_type: str | None
    quote_discount_type: str | None
    quote_benefit_type: str | None
    normalized_menu_discount_type: str
    normalized_quote_discount_type: str
    menu_current_price: str | int | float | None
    menu_original_price: str | int | float | None
    quote_product_price_cents: int | None
    quote_original_price_cents: int | None
    quote_discount_cents: int
    quote_final_price_cents: int
    status: str
    source: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_benefit_evidence(
    *, expected: str, selected_meal: dict[str, Any], quote: NormalizedPriceQuote,
) -> BenefitEvidence:
    """Classify only explicit menu/quote evidence; never infer from account state."""
    expected = expected.strip().upper()
    menu_discount_type = string_value(selected_meal, "discountType", "discount_type", "benefitType", "benefit_type")
    quote_discount_type = quote.provider_discount_type
    quote_benefit_type = quote.provider_benefit_type
    menu_normalized = normalized_discount_type(menu_discount_type)
    quote_normalized_candidates = tuple(
        normalized_discount_type(value)
        for value in (quote_discount_type, quote_benefit_type)
        if value
    )
    quote_normalized = next((value for value in quote_normalized_candidates if value != "UNKNOWN"), "UNKNOWN")

    menu_matches = menu_normalized == expected
    quote_matches = expected in quote_normalized_candidates
    if expected not in {"MCGOLD", "BREAKFAST_CARD"}:
        status, source = "NOT_REQUIRED", "UNKNOWN"
    elif menu_matches and quote_matches:
        status, source = "CONFIRMED", "MENU_AND_QUOTE"
    elif menu_matches:
        status, source = "CONFIRMED", "MENU"
    elif quote_matches:
        status, source = "CONFIRMED", "QUOTE"
    elif menu_normalized != "UNKNOWN" and quote_normalized != "UNKNOWN":
        status, source = "NOT_APPLIED", "MENU_AND_QUOTE"
    elif menu_normalized != "UNKNOWN":
        status, source = "NOT_APPLIED", "MENU"
    elif quote_normalized != "UNKNOWN":
        status, source = "NOT_APPLIED", "QUOTE"
    else:
        status, source = "UNKNOWN", "UNKNOWN"

    return BenefitEvidence(
        expected=expected,
        menu_discount_type=menu_discount_type,
        quote_discount_type=quote_discount_type,
        quote_benefit_type=quote_benefit_type,
        normalized_menu_discount_type=menu_normalized,
        normalized_quote_discount_type=quote_normalized,
        menu_current_price=_raw_value(selected_meal, "currentPrice", "current_price"),
        menu_original_price=_raw_value(selected_meal, "originalPrice", "original_price"),
        quote_product_price_cents=quote.product_price_cents,
        quote_original_price_cents=quote.original_price_cents,
        quote_discount_cents=quote.discount_cents,
        quote_final_price_cents=quote.final_price_cents,
        status=status,
        source=source,
    )


def selected_with_order(payload: dict[str, Any]) -> bool:
    return any(record.get("withOrder") is True or record.get("with_order") is True for record in walk_records(payload))
