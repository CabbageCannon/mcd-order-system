from __future__ import annotations

import pytest

from app.core.errors import BusinessError
from app.integrations.mcd_mcp.normalizers import (
    ResolvedMeal, items_snapshot_hash, normalize_price_quote, pickup_take_way_code, provider_product_code,
    provider_record_name, provider_store_code, resolve_meal, validate_mcp_ready_items,
)


def test_provider_candidate_normalizers_keep_names_separate_from_codes():
    store = {"storeName": "麦当劳五山店", "storeCode": "S1"}
    meal = {"productName": "麦金卡四件套", "productCode": "P1"}
    assert provider_record_name(store) == "麦当劳五山店"
    assert provider_store_code(store) == "S1"
    assert provider_record_name(meal) == "麦金卡四件套"
    assert provider_product_code(meal) == "P1"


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


def test_default_meal_generates_the_confirmed_mcp_request_shape():
    detail = {
        "roundList": [{"round": "R1", "comboItemList": [
            {"code": "BURGER", "name": "麦辣鸡腿堡", "role": "main", "quantity": 1, "isDefault": 1},
            {"code": "FRIES", "name": "中薯", "role": "side", "quantity": 1, "isDefault": 1},
        ]}],
        "modificationList": [{
            "code": "ICE", "name": "少冰", "targetName": "中杯可乐", "isDefault": 1,
            "selectedKey": "LESS_ICE", "unselectedKey": "NORMAL_ICE",
            "selectedQuantity": 1, "unselectedQuantity": 0,
        }],
    }
    meal = resolve_meal(detail, product_code="COMBO", intent={"main": "", "side": "", "drink": "", "customizations": []})
    items = meal.mcp_ready_items()
    assert items == [{
        "productCode": "COMBO", "quantity": 1,
        "modification": {"values": [
            {"code": "ICE", "key": "LESS_ICE", "quantity": 1},
            {"code": "ICE", "key": "NORMAL_ICE", "quantity": 0},
        ]},
        "roundList": [{"round": "R1", "comboItemList": [
            {"code": "BURGER", "quantity": 1}, {"code": "FRIES", "quantity": 1},
        ]}],
    }]
    validate_mcp_ready_items(items)
    assert items_snapshot_hash(items) == items_snapshot_hash(items)


def test_request_items_reject_response_only_customizations_and_missing_quantity():
    with pytest.raises(ValueError, match="customizations"):
        validate_mcp_ready_items([{"productCode": "COMBO", "quantity": 1, "customizations": []}])
    with pytest.raises(ValueError, match="quantity"):
        validate_mcp_ready_items([{"productCode": "COMBO"}])


def test_default_single_product_uses_product_code_and_quantity_only():
    items = ResolvedMeal("ABC", [], []).mcp_ready_items()
    assert items == [{"productCode": "ABC", "quantity": 1}]
    validate_mcp_ready_items(items)


def test_default_options_without_is_default_are_rejected_instead_of_guessing():
    detail = {"roundList": [{"round": "R1", "comboItemList": [{"code": "BURGER", "name": "麦辣鸡腿堡", "quantity": 1}]}]}
    with pytest.raises(BusinessError) as invalid:
        resolve_meal(detail, product_code="COMBO", intent={"main": "", "side": "", "drink": "", "customizations": []})
    assert invalid.value.detail["code"] == "MCP_SCHEMA_CHANGED"


def test_customization_uses_selected_and_unselected_provider_keys():
    detail = {
        "modificationList": [{
            "code": "ICE", "name": "少冰", "target": "中杯可乐",
            "selectedKey": "LESS", "unselectedKey": "NORMAL",
            "selectedQuantity": 1, "unselectedQuantity": 0,
        }],
    }
    meal = resolve_meal(detail, product_code="DRINK", intent={"main": "", "side": "", "drink": "", "customizations": ["可乐少冰"]})
    assert meal.mcp_ready_items()[0]["modification"]["values"] == [
        {"code": "ICE", "key": "LESS", "quantity": 1},
        {"code": "ICE", "key": "NORMAL", "quantity": 0},
    ]
