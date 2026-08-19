from __future__ import annotations

import pytest

from app.core.errors import BusinessError
from app.integrations.mcd_mcp.normalizers import (
    ResolvedMeal, build_benefit_evidence, items_snapshot_hash, menu_product_candidates, normalize_price_quote,
    normalize_created_order, normalize_provider_order, normalized_discount_type, pickup_take_way_code, provider_product_code,
    provider_record_name, provider_store_code, resolve_meal, validate_mcp_ready_items,
)


def test_provider_candidate_normalizers_keep_names_separate_from_codes():
    store = {"storeName": "麦当劳五山店", "storeCode": "S1"}
    meal = {"productName": "麦金卡四件套", "productCode": "P1"}
    assert provider_record_name(store) == "麦当劳五山店"
    assert provider_store_code(store) == "S1"
    assert provider_record_name(meal) == "麦金卡四件套"
    assert provider_product_code(meal) == "P1"


def test_menu_candidates_support_live_code_keyed_meals_map_without_inventing_codes():
    payload = {
        "data": {
            "categories": [{"name": "精选", "meals": [{"code": "9900", "tags": ["麦金卡"]}]}],
            "meals": {"9900": {"name": "麦辣鸡腿堡四件套", "currentPrice": "28"}},
        }
    }
    assert menu_product_candidates(payload) == [{"name": "麦辣鸡腿堡四件套", "currentPrice": "28", "productCode": "9900"}]


def test_price_normalizer_uses_only_explicit_cent_fields():
    quote = normalize_price_quote({"totalCents": 1600, "itemCents": 1700, "discountCents": 100, "discountType": "MCGOLD"})
    assert quote.final_price_cents == 1600
    assert quote.discount_cents == 100
    with pytest.raises(BusinessError) as unit_unknown:
        normalize_price_quote({"finalPrice": 16})
    assert unit_unknown.value.detail["code"] == "MCP_PRICE_SCHEMA_CHANGED"


def test_price_normalizer_supports_live_documented_cent_field_names():
    quote = normalize_price_quote({"data": {"price": 5200, "originalPrice": 5200, "productPrice": 5200, "discount": 0}})
    assert quote.final_price_cents == 5200
    assert quote.original_price_cents == 5200
    assert quote.product_price_cents == 5200
    assert quote.discount_cents == 0


def test_benefit_evidence_confirms_menu_mcgold_when_quote_has_no_type():
    quote = normalize_price_quote({"data": {"price": 1200, "productPrice": 1200, "originalPrice": 1200, "discount": 0}})
    evidence = build_benefit_evidence(
        expected="MCGOLD",
        selected_meal={"discountType": "麦金卡优惠", "currentPrice": "12", "originalPrice": "16"},
        quote=quote,
    )
    assert evidence.status == "CONFIRMED"
    assert evidence.source == "MENU"
    assert evidence.normalized_menu_discount_type == "MCGOLD"
    assert evidence.normalized_quote_discount_type == "UNKNOWN"


def test_benefit_evidence_confirms_quote_when_menu_has_no_type():
    quote = normalize_price_quote({"data": {"price": 1200, "productPrice": 1200, "originalPrice": 1200, "discount": 0, "discountType": "麦金卡优惠"}})
    evidence = build_benefit_evidence(expected="MCGOLD", selected_meal={}, quote=quote)
    assert evidence.status == "CONFIRMED"
    assert evidence.source == "QUOTE"


def test_discount_type_distinguishes_existing_and_with_order_benefits():
    assert normalized_discount_type("麦金卡优惠") == "MCGOLD"
    assert normalized_discount_type("早餐卡优惠") == "BREAKFAST_CARD"
    assert normalized_discount_type("促销优惠") == "PROMOTION"
    assert normalized_discount_type("随单购麦金卡优惠") == "WITH_ORDER_MCGOLD"
    assert normalized_discount_type("随单购早餐卡优惠") == "WITH_ORDER_BREAKFAST_CARD"


def test_created_order_normalizer_uses_nested_data_and_converts_yuan_to_cents():
    created = normalize_created_order({"data": {
        "orderId": "OID", "payId": "PID", "payH5Url": "https://payment.example.test/private",
        "orderDetail": {"orderId": "OID", "orderStatus": "待支付", "status": "10", "totalAmount": "52", "realTotalAmount": "28", "totalDiscountAmount": "24", "productPrice": "52", "couponList": [{"couponName": "超值4件套", "discountAmount": "24"}]},
    }})
    assert created.order_id == "OID"
    assert created.pay_id == "PID"
    assert created.real_total_amount_cents == 2800
    assert created.total_amount_cents == 5200
    assert created.discount_amount_cents == 2400
    assert created.coupon_names == ["超值4件套"]


def test_provider_order_normalizer_uses_nested_data_and_converts_yuan_to_cents():
    provider = normalize_provider_order({"data": {"orderId": "OID", "orderStatus": "待支付", "status": "10", "totalAmount": "52", "realTotalAmount": "28", "totalDiscountAmount": "24", "productPrice": "52", "pickupCode": "A123", "couponList": [{"couponName": "超值4件套"}]}})
    assert provider.order_id == "OID"
    assert provider.provider_status_code == "10"
    assert provider.provider_status_label == "待支付"
    assert provider.real_total_amount_cents == 2800
    assert provider.pickup_code == "A123"


def test_pickup_take_way_code_is_taken_from_calculate_price_response():
    quote = {"data": {"takeWayList": [{"code": "PROVIDER_DINE_IN", "name": "店内取餐"}]}}
    assert pickup_take_way_code(quote) == "PROVIDER_DINE_IN"


def test_pickup_take_way_code_supports_live_title_and_subtitle_labels():
    quote = {"data": {"takeWayList": [{"code": "eat-in", "title": "堂食", "subtitle": "店内用餐"}, {"code": "take-in-store", "title": "外带", "subtitle": "店内自提"}]}}
    assert pickup_take_way_code(quote, "店内取餐") == "eat-in"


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


def test_live_rounds_choices_and_nested_modification_are_converted_to_confirmed_request_fields():
    detail = {"data": {"rounds": [
        {"id": 1, "minQuantity": 1, "choices": [{"code": "BURGER", "name": "麦辣鸡腿汉堡", "quantity": 1, "isDefault": 1}]},
        {"id": 2, "minQuantity": 1, "choices": [{
            "code": "COKE", "name": "可乐中杯", "quantity": 1, "isDefault": 1, "supportModify": True,
            "modification": {"items": [{"minValues": 1, "maxValues": 1, "values": [
                {"code": "ICE", "name": "标准", "selectedQuantity": 1, "selectedKey": "0-1"},
                {"code": "ICE", "name": "少冰", "selectedQuantity": 0, "selectedKey": "1-1"},
            ]}]},
        }]},
    ]}}
    meal = resolve_meal(detail, product_code="COMBO", intent={"main": "", "side": "", "drink": "", "customizations": ["可乐少冰"]})
    assert meal.mcp_ready_items() == [{
        "productCode": "COMBO", "quantity": 1,
        "modification": {"values": [{"code": "ICE", "key": "1-1", "quantity": 1}]},
        "roundList": [
            {"round": "1", "comboItemList": [{"code": "BURGER", "quantity": 1}]},
            {"round": "2", "comboItemList": [{"code": "COKE", "quantity": 1}]},
        ],
    }]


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
