"""Structural MCP response parsing and unit-safe provider normalizers.

These helpers deliberately reject unknown price units and do not search a
stringified provider response. All IDs and payload fragments returned here are
copied from MCP response objects.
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


def record_name(record: dict[str, Any]) -> str | None:
    return string_value(record, "displayName", "display_name", "name", "title", "productName", "product_name", "itemName", "item_name")


def record_code(record: dict[str, Any]) -> str | None:
    return string_value(record, "productCode", "product_code", "comboCode", "combo_code", "itemCode", "item_code", "code", "skuCode", "sku_code")


def records_in_named_collections(payload: dict[str, Any], names: set[str]) -> list[dict[str, Any]]:
    normalized_names = {name.lower().replace("_", "") for name in names}
    result: list[dict[str, Any]] = []
    for record in walk_records(payload):
        for key, value in record.items():
            if key.lower().replace("_", "") not in normalized_names:
                continue
            if isinstance(value, list):
                result.extend(item for item in value if isinstance(item, dict))
    return result


@dataclass(frozen=True)
class ResolvedComboItem:
    code: str
    name: str
    role: str | None
    source: dict[str, Any]


@dataclass(frozen=True)
class ResolvedModification:
    code: str
    name: str
    key: str | None
    quantity: int | None
    source: dict[str, Any]


@dataclass(frozen=True)
class ResolvedRound:
    code: str | None
    name: str | None
    items: list[ResolvedComboItem]


@dataclass(frozen=True)
class ResolvedMeal:
    product_code: str
    rounds: list[ResolvedRound]
    modifications: list[ResolvedModification]

    def mcp_ready_items(self) -> list[dict[str, Any]]:
        """Freeze only MCP-provided selections for price/create parity."""
        return [{
            "productCode": self.product_code,
            "roundList": [
                {
                    "roundCode": round_item.code,
                    "roundName": round_item.name,
                    "comboItemList": [
                        {"productCode": item.code, "productName": item.name, "role": item.role}
                        for item in round_item.items
                    ],
                }
                for round_item in self.rounds
            ],
            "customizations": [
                {"code": item.code, "name": item.name, "key": item.key, "quantity": item.quantity}
                for item in self.modifications
            ],
        }]


def _item_records(detail: dict[str, Any]) -> list[dict[str, Any]]:
    collections = records_in_named_collections(detail, {"roundList", "rounds", "comboItemList", "comboItems", "items", "itemList", "components"})
    return [record for record in collections if record_name(record) and record_code(record)]


def _rounds(detail: dict[str, Any], selected_components: list[ResolvedComboItem]) -> list[ResolvedRound]:
    rounds = records_in_named_collections(detail, {"roundList", "rounds"})
    resolved: list[ResolvedRound] = []
    for round_record in rounds:
        children = [
            ResolvedComboItem(code=code, name=name, role=string_value(record, "role", "itemRole", "item_role"), source=record)
            for record in records_in_named_collections(round_record, {"comboItemList", "comboItems", "items", "itemList"})
            if (code := record_code(record)) and (name := record_name(record))
        ]
        children = [item for item in children if item.code in {component.code for component in selected_components}]
        if children:
            resolved.append(ResolvedRound(code=record_code(round_record), name=record_name(round_record), items=children))
    return resolved or [ResolvedRound(code=None, name=None, items=selected_components)]


def _modification_records(detail: dict[str, Any]) -> list[dict[str, Any]]:
    collections = records_in_named_collections(detail, {"customizations", "modifications", "modificationList", "optionList", "options"})
    return [record for record in collections if record_name(record)]


def resolve_meal(detail: dict[str, Any], *, product_code: str, intent: dict[str, Any]) -> ResolvedMeal:
    """Map textual component intent against structured MCP meal detail only."""
    component_records = _item_records(detail)
    selected_components: list[ResolvedComboItem] = []
    for field in ("main", "side", "drink"):
        requested = str(intent.get(field) or "")
        if not requested:
            continue
        desired = normalized_text(requested)
        matches = [record for record in component_records if normalized_text(record_name(record) or "") == desired]
        if len(matches) != 1:
            raise BusinessError("ORIGINAL_CONFIGURATION_UNAVAILABLE", f"当前门店套餐未找到客户要求的「{requested}」，系统不会自动替换。", 409)
        match = matches[0]
        selected_components.append(ResolvedComboItem(
            code=record_code(match) or "", name=record_name(match) or "", role=string_value(match, "role", "itemRole", "item_role"), source=match,
        ))

    modifications: list[ResolvedModification] = []
    provider_modifications = _modification_records(detail)
    for requested in intent.get("customizations", []):
        desired = normalized_text(str(requested))
        matches: list[dict[str, Any]] = []
        for record in provider_modifications:
            option_name = normalized_text(record_name(record) or "")
            target_name = normalized_text(string_value(record, "target", "targetName", "productName", "product_name") or "")
            labels = [record_name(record) or "", string_value(record, "target", "targetName", "productName", "product_name") or ""]
            joined = normalized_text("".join(labels))
            requested_target = desired.replace(option_name, "") if option_name else ""
            if (
                desired == option_name
                or desired in joined
                or (bool(option_name) and option_name in desired and bool(requested_target) and requested_target in target_name)
            ):
                matches.append(record)
        if len(matches) != 1:
            raise BusinessError("CONFIGURATION_INVALID", f"当前商品没有找到唯一且合法的「{requested}」配置。", 409)
        match = matches[0]
        code = string_value(match, "code", "modificationCode", "modification_code", "selectedKey", "selected_key", "key")
        if not code:
            raise BusinessError("MCP_SCHEMA_CHANGED", "MCP customization 未返回可用于请求的 code/key。", 502)
        quantity = match.get("quantity")
        modifications.append(ResolvedModification(
            code=code, name=record_name(match) or str(requested), key=string_value(match, "key", "selectedKey", "selected_key"),
            quantity=quantity if isinstance(quantity, int) else None, source=match,
        ))
    return ResolvedMeal(product_code=product_code, rounds=_rounds(detail, selected_components), modifications=modifications)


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
    """Accept only explicitly-cent-denominated provider fields; never infer units."""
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
    """Select a pickup code returned by ``calculate-price``.

    The agent never invents this provider code. A single returned choice is
    safe to use; otherwise an explicit pickup-labelled record is required.
    """
    choices = records_in_named_collections(payload, {"takeWayList", "takewayList", "take_way_list"})
    candidates: list[tuple[str, str]] = []
    for choice in choices:
        code = string_value(choice, "code", "takeWayCode", "take_way_code")
        if not code:
            continue
        label = string_value(choice, "name", "takeWayName", "take_way_name", "label", "description") or ""
        candidates.append((code, label))
    if len(candidates) == 1:
        return candidates[0][0]
    pickup_terms = ("店内", "自取", "堂食", "到店")
    matched = [code for code, label in candidates if any(term in label for term in pickup_terms)]
    if len(matched) == 1:
        return matched[0]
    raise BusinessError(
        "MCP_SCHEMA_CHANGED",
        "calculate-price 未返回可唯一确认的到店自取 takeWayList[].code。",
        502,
    )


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
    """Return true only when MCP explicitly marks a with-order selection active."""
    return any(record.get("withOrder") is True or record.get("with_order") is True for record in walk_records(payload))
