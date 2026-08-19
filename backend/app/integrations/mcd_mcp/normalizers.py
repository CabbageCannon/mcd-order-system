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


def _resolved_components(detail: dict[str, Any], intent: dict[str, Any]) -> list[ResolvedComboItem]:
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
    raw: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _integer(payload: dict[str, Any], keys: tuple[str, ...]) -> int | None:
    for record in walk_records(payload):
        for key in keys:
            value = record.get(key)
            if isinstance(value, int) and value >= 0:
                return value
    return None


def _discount_type(payload: dict[str, Any]) -> str | None:
    for record in walk_records(payload):
        value = string_value(record, "discountType", "discount_type", "benefitType", "benefit_type")
        if value:
            return value
    return None


def normalize_price_quote(payload: dict[str, Any]) -> NormalizedPriceQuote:
    """Accept only explicitly confirmed cents fields; never infer an amount unit."""
    final_price = _integer(payload, ("totalCents", "total_cents", "payCents", "pay_cents", "finalPriceCents", "final_price_cents"))
    if final_price is None:
        raise BusinessError("MCP_PRICE_SCHEMA_CHANGED", "calculate-price 未返回明确以 cents 表示的最终金额字段。", 502)
    return NormalizedPriceQuote(
        original_price_cents=_integer(payload, ("originalPriceCents", "original_price_cents", "originalCents", "original_cents")),
        product_price_cents=_integer(payload, ("itemCents", "item_cents", "productPriceCents", "product_price_cents")),
        delivery_price_cents=_integer(payload, ("deliveryCents", "delivery_cents", "deliveryPriceCents", "delivery_price_cents")),
        discount_cents=_integer(payload, ("discountCents", "discount_cents")) or 0,
        final_price_cents=final_price,
        provider_discount_type=_discount_type(payload),
        raw=payload,
    )


def pickup_take_way_code(payload: dict[str, Any]) -> str:
    choices = records_in_named_collections(payload, {"takeWayList", "takewayList", "take_way_list"})
    candidates: list[tuple[str, str]] = []
    for choice in choices:
        code = string_value(choice, "code", "takeWayCode", "take_way_code")
        if code:
            candidates.append((code, string_value(choice, "name", "takeWayName", "take_way_name", "label", "description") or ""))
    if len(candidates) == 1:
        return candidates[0][0]
    pickup_terms = ("店内", "自取", "堂食", "到店")
    matched = [code for code, label in candidates if any(term in label for term in pickup_terms)]
    if len(matched) == 1:
        return matched[0]
    raise BusinessError("MCP_SCHEMA_CHANGED", "calculate-price 未返回可唯一确认的到店自取 takeWayList[].code。", 502)


def normalized_discount_type(value: str | None) -> str:
    text = normalized_text(value or "")
    if "mcgold" in text or "麦金卡" in text:
        return "MCGOLD"
    if "breakfast" in text or "早餐卡" in text:
        return "BREAKFAST_CARD"
    if "promotion" in text or "优惠" in text:
        return "PROMOTION"
    if "withorder" in text or "随单" in text:
        return "WITH_ORDER"
    return "UNKNOWN"


def selected_with_order(payload: dict[str, Any]) -> bool:
    return any(record.get("withOrder") is True or record.get("with_order") is True for record in walk_records(payload))
