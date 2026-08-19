from __future__ import annotations

import pytest

from app.core.errors import BusinessError
from app.integrations.mcd_mcp.normalizers import items_snapshot_hash, normalize_price_quote, pickup_take_way_code, resolve_meal


def test_price_normalizer_uses_only_explicit_cent_fields():
    quote = normalize_price_quote({"totalCents": 1600, "itemCents": 1700, "discountCents": 100, "discountType": "MCGOLD"})
    assert quote.final_price_cents == 1600
    assert quote.discount_cents == 100
    with pytest.raises(BusinessError) as unit_unknown:
        normalize_price_quote({"finalPrice": 16})
    assert unit_unknown.value.detail["code"] == "MCP_PRICE_SCHEMA_CHANGED"


def test_pickup_take_way_code_is_taken_from_calculate_price_response():
    quote = {"data": {"takeWayList": [{"code": "PROVIDER_DINE_IN", "name": "店内取餐"}]}}
    assert pickup_take_way_code(quote) == "PROVIDER_DINE_IN"


def test_structural_meal_parser_keeps_mcp_codes_and_customization_keys():
    detail = {
        "roundList": [{"roundCode": "R1", "comboItemList": [
            {"productCode": "BURGER", "name": "麦辣鸡腿堡", "role": "main"},
            {"productCode": "FRIES", "name": "中薯", "role": "side"},
            {"productCode": "COKE", "name": "中杯可乐", "role": "drink"},
        ]}],
        "modificationList": [{"modificationCode": "LESS_ICE", "name": "少冰", "targetName": "中杯可乐", "selectedKey": "ICE", "quantity": 1}],
    }
    meal = resolve_meal(detail, product_code="COMBO", intent={"main": "麦辣鸡腿堡", "side": "中薯", "drink": "中杯可乐", "customizations": ["可乐少冰"]})
    assert [item.code for item in meal.rounds[0].items] == ["BURGER", "FRIES", "COKE"]
    assert meal.modifications[0].code == "LESS_ICE"
    assert meal.modifications[0].key == "ICE"
    assert items_snapshot_hash(meal.mcp_ready_items()) == items_snapshot_hash(meal.mcp_ready_items())


def test_structural_meal_parser_rejects_missing_original_item_without_replacement():
    detail = {"components": [{"productCode": "SPRITE", "name": "中杯雪碧"}]}
    with pytest.raises(BusinessError) as unavailable:
        resolve_meal(detail, product_code="COMBO", intent={"main": "", "side": "", "drink": "中杯可乐", "customizations": []})
    assert unavailable.value.detail["code"] == "ORIGINAL_CONFIGURATION_UNAVAILABLE"
