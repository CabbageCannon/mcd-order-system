from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.core.config import Settings
from app.api.customer import public_order_payload
from app.integrations.llm import RuleBasedIntentParser
from app.integrations.mcd_mcp.fake import FakeMcDonaldsMCPClient
from app.integrations.mcd_mcp.client import McpRegistry
from app.integrations.mcd_mcp.errors import McpConnectionError
from app.models import AgentStatus, ProductVariant, SaleProduct
from app.services.agent_orders import AgentOrderService


REQUEST = """广州五山店
麦金卡四件套
麦辣鸡腿堡
中薯
中杯可乐
可乐少冰
店内取餐"""


def run(awaitable):
    return asyncio.run(awaitable)


def make_service(db, fake: FakeMcDonaldsMCPClient | None = None, **config_values):
    config = Settings(min_profit_cents=100, llm_provider="disabled", llm_base_url="", llm_api_key="", llm_model="", **config_values)
    return AgentOrderService(db, fake or FakeMcDonaldsMCPClient(), RuleBasedIntentParser(), config)


def agent_order(db, service, number: str = "AGENT001"):
    variant = db.scalar(select(ProductVariant).where(ProductVariant.variant_code == "V1"))
    return service.create_agent_order(number, 1300, REQUEST, variant.id)


def code(error: HTTPException) -> str:
    return error.detail["code"]


def test_rule_parser_extracts_intent_only():
    intent = run(RuleBasedIntentParser().parse(REQUEST))
    assert intent["city"] == "广州市"
    assert intent["store_query"] == "五山"
    assert intent["meal_query"] == "麦金卡四件套"
    assert intent["customizations"] == ["可乐少冰"]
    assert "product_code" not in intent


def test_agent_full_mock_preview_and_profit(db):
    service = make_service(db)
    order = run(service.run(agent_order(db, service).id))
    assert order.agent_status == AgentStatus.AWAITING_CONFIRMATION
    assert order.mcd_calculated_price == 1200
    assert order.expected_profit == 100
    assert order.resolved_items["product_code"] == "COMBO_GOLD_A"
    assert order.resolved_items["meal_match"]["method"] == "EXACT"
    assert order.resolved_items["meal_match"]["selected_product_code"] == "COMBO_GOLD_A"
    assert order.resolved_items["customizations"][0]["code"] == "LESS_ICE"
    assert order.resolved_items["customizations"][0]["name"] == "少冰"


def test_multiple_store_and_meal_candidates_require_confirmation(db):
    stores = [{"storeId": "A", "name": "五山店"}, {"storeId": "B", "name": "五山地铁站店"}]
    service = make_service(db, FakeMcDonaldsMCPClient(stores=stores))
    order = run(service.run(agent_order(db, service, "AGENT002").id))
    assert order.agent_status == AgentStatus.NEEDS_STORE_CONFIRMATION
    assert len(order.resolved_store["candidates"]) == 2

    menu = [{"productCode": "A", "name": "麦金卡四件套"}, {"productCode": "B", "name": "麦金卡四件套组合"}]
    service = make_service(db, FakeMcDonaldsMCPClient(menu=menu))
    order = run(service.run(agent_order(db, service, "AGENT003").id))
    assert order.agent_status == AgentStatus.NEEDS_MEAL_CONFIRMATION
    assert len(order.resolved_items["meal_candidates"]) == 2
    assert order.resolved_items["meal_match"]["decision"] == "CONFIRM"


def test_llm_fact_injection_and_invalid_customization_are_rejected(db):
    class UnsafeParser:
        async def parse(self, raw_request: str):
            return {"store_query": "广州五山店", "meal_query": "麦金卡四件套", "product_code": "NOT_FROM_MCP"}

    fake = FakeMcDonaldsMCPClient()
    service = AgentOrderService(db, fake, UnsafeParser(), Settings(min_profit_cents=100))
    with pytest.raises(HTTPException) as injection:
        run(service.run(agent_order(db, service, "AGENT004").id))
    assert code(injection.value) == "LLM_FACT_INJECTION"

    invalid_detail = FakeMcDonaldsMCPClient().detail
    invalid_detail["modificationList"] = []
    service = make_service(db, FakeMcDonaldsMCPClient(detail=invalid_detail))
    with pytest.raises(HTTPException) as customization:
        run(service.run(agent_order(db, service, "AGENT005").id))
    assert code(customization.value) == "CONFIGURATION_INVALID"


def test_profit_guard_blocks_and_can_require_explicit_override(db):
    service = make_service(db, FakeMcDonaldsMCPClient(price_cents=1301))
    order = run(service.run(agent_order(db, service, "AGENT006").id))
    assert order.agent_status == AgentStatus.PROFIT_GUARD_BLOCKED
    with pytest.raises(HTTPException) as confirmation:
        service.override_profit_guard(order.id, False)
    assert code(confirmation.value) == "PROFIT_GUARD_CONFIRMATION_REQUIRED"
    assert service.override_profit_guard(order.id, True).agent_status == AgentStatus.AWAITING_CONFIRMATION


def test_create_requires_preview_confirmation_is_idempotent_and_keeps_payment_admin_only(db):
    fake = FakeMcDonaldsMCPClient()
    service = make_service(db, fake)
    order = agent_order(db, service, "AGENT007")
    with pytest.raises(HTTPException) as direct:
        run(service.create_order(order.id, True))
    assert code(direct.value) == "INVALID_AGENT_STATE"

    order = run(service.run(order.id))
    with pytest.raises(HTTPException) as unconfirmed:
        run(service.create_order(order.id, False))
    assert code(unconfirmed.value) == "CREATE_CONFIRMATION_REQUIRED"
    created = run(service.create_order(order.id, True))
    assert created.agent_status == AgentStatus.AWAITING_PAYMENT
    assert fake.create_calls == 1
    with pytest.raises(HTTPException) as repeated:
        run(service.create_order(order.id, True))
    assert code(repeated.value) == "INVALID_AGENT_STATE"
    assert fake.create_calls == 1
    assert service.admin_payload(created, include_pay_url=False)["mcd_pay_url"] is None


def test_create_timeout_is_unknown_and_is_never_retried(db):
    fake = FakeMcDonaldsMCPClient(create_timeout=True)
    service = make_service(db, fake)
    order = run(service.run(agent_order(db, service, "AGENT008").id))
    with pytest.raises(HTTPException) as timeout:
        run(service.create_order(order.id, True))
    assert code(timeout.value) == "UNKNOWN_CREATE_RESULT"
    assert fake.create_calls == 1
    assert service._order(order.id).agent_status == AgentStatus.UNKNOWN_CREATE_RESULT


def test_query_order_updates_provider_status_and_pickup_code(db):
    service = make_service(db)
    order = run(service.run(agent_order(db, service, "AGENT009").id))
    created = run(service.create_order(order.id, True))
    queried = run(service.query_order(created.id))
    assert queried.provider_order_status == "待支付"
    assert queried.pickup_code == "A037"
    assert queried.agent_status == AgentStatus.FULFILLED


def test_live_creation_switch_blocks_a_live_client_and_public_payload_has_no_payment_url(db):
    fake = FakeMcDonaldsMCPClient()
    fake.is_live = True
    service = make_service(db, fake, allow_live_order_creation=False)
    order = run(service.run(agent_order(db, service, "AGENT010").id))
    with pytest.raises(HTTPException) as blocked:
        run(service.create_order(order.id, True))
    assert code(blocked.value) == "LIVE_ORDER_CREATION_DISABLED"

    fake.is_live = False
    created = run(service.create_order(order.id, True))
    public = public_order_payload(created)
    assert "mcd_pay_url" not in public
    assert "payH5Url" not in str(public)


def test_mcp_token_is_redacted_from_health_errors():
    class FailingClient(FakeMcDonaldsMCPClient):
        async def list_tools(self):
            raise McpConnectionError("upstream rejected Bearer secret-do-not-leak")

    health = run(McpRegistry(FailingClient(), "secret-do-not-leak").refresh_health())
    assert health.connected is False
    assert "secret-do-not-leak" not in (health.error or "")
    assert "[REDACTED]" in (health.error or "")


def test_agent_enforces_persisted_mcp_step_limit(db):
    service = make_service(db, max_agent_steps=1)
    order = agent_order(db, service, "AGENT011")
    with pytest.raises(HTTPException) as limited:
        run(service.run(order.id))
    assert code(limited.value) == "AGENT_STEP_LIMIT"
    saved = service._order(order.id)
    assert saved.agent_status == AgentStatus.ERROR
    assert len([item for item in saved.agent_trace if item["event"] == "MCP_TOOL_CALLED"]) == 1


def test_with_order_card_is_never_auto_purchased(db):
    fake = FakeMcDonaldsMCPClient()
    fake.detail["withOrder"] = True
    service = make_service(db, fake, allow_with_order_card_purchase=False)
    with pytest.raises(HTTPException) as blocked:
        run(service.run(agent_order(db, service, "AGENT012").id))
    assert code(blocked.value) == "WITH_ORDER_CARD_PURCHASE_DISABLED"
    assert fake.create_calls == 0


def test_menu_mcgold_evidence_allows_preview_when_quote_omits_discount_type(db):
    fake = FakeMcDonaldsMCPClient(
        menu=[{"productCode": "COMBO_GOLD_A", "name": "麦金卡四件套", "discountType": "麦金卡优惠", "currentPrice": "12", "originalPrice": "16"}],
        price_response={"data": {"price": 1200, "productPrice": 1200, "originalPrice": 1200, "discount": 0, "takeWayList": [{"code": "DINE_IN", "name": "店内取餐"}]}},
    )
    service = make_service(db, fake)
    order = run(service.run(agent_order(db, service, "AGENT_BENEFIT_MENU").id))
    assert order.agent_status == AgentStatus.AWAITING_CONFIRMATION
    evidence = order.price_quote["benefit_evidence"]
    assert evidence["status"] == "CONFIRMED"
    assert evidence["source"] == "MENU"
    assert evidence["quote_discount_type"] is None
    assert fake.create_calls == 0


def test_unknown_benefit_is_not_reported_as_not_applied_and_blocks_preview(db):
    fake = FakeMcDonaldsMCPClient(
        menu=[{"productCode": "COMBO_GOLD_A", "name": "麦金卡四件套"}],
        price_response={"data": {"price": 1200, "productPrice": 1200, "originalPrice": 1200, "discount": 0, "takeWayList": [{"code": "DINE_IN", "name": "店内取餐"}]}},
    )
    service = make_service(db, fake)
    created = agent_order(db, service, "AGENT_BENEFIT_UNKNOWN")
    with pytest.raises(HTTPException) as blocked:
        run(service.run(created.id))
    assert code(blocked.value) == "BENEFIT_UNCONFIRMED"
    saved = service._order(created.id)
    assert saved.agent_status == AgentStatus.ERROR
    assert saved.price_quote["benefit_evidence"]["status"] == "UNKNOWN"
    assert any(item["event"] == "PRICE_CALCULATED" for item in saved.agent_trace)
    assert any(item["event"] == "BENEFIT_UNCONFIRMED" for item in saved.agent_trace)
    assert fake.create_calls == 0


def test_with_order_mcgold_is_not_treated_as_existing_mcgold(db):
    fake = FakeMcDonaldsMCPClient(
        menu=[{"productCode": "COMBO_GOLD_A", "name": "麦金卡四件套", "discountType": "随单购麦金卡优惠", "currentPrice": "28", "originalPrice": "52"}],
        price_response={"data": {"price": 5200, "productPrice": 5200, "originalPrice": 5200, "discount": 0, "takeWayList": [{"code": "DINE_IN", "name": "店内取餐"}]}},
    )
    service = make_service(db, fake)
    created = agent_order(db, service, "AGENT_BENEFIT_WITH_ORDER")
    with pytest.raises(HTTPException) as blocked:
        run(service.run(created.id))
    assert code(blocked.value) == "BENEFIT_NOT_APPLIED"
    evidence = service._order(created.id).price_quote["benefit_evidence"]
    assert evidence["normalized_menu_discount_type"] == "WITH_ORDER_MCGOLD"
    assert evidence["status"] == "NOT_APPLIED"
    assert fake.create_calls == 0


def test_sku_without_benefit_requirement_skips_benefit_guard(db):
    product = db.get(SaleProduct, 1)
    assert product
    product.benefit_type = ""
    db.commit()
    fake = FakeMcDonaldsMCPClient(
        price_response={"data": {"price": 1200, "productPrice": 1200, "originalPrice": 1200, "discount": 0, "takeWayList": [{"code": "DINE_IN", "name": "店内取餐"}]}},
    )
    service = make_service(db, fake)
    order = run(service.run(agent_order(db, service, "AGENT_NO_BENEFIT").id))
    assert order.agent_status == AgentStatus.AWAITING_CONFIRMATION
    assert order.price_quote["benefit_evidence"]["status"] == "NOT_REQUIRED"
    assert fake.create_calls == 0


def test_created_order_nested_amount_matches_quote_and_enters_payment(db):
    fake = FakeMcDonaldsMCPClient()
    service = make_service(db, fake)
    preview = run(service.run(agent_order(db, service, "AGENT_CREATED_MATCH").id))
    created = run(service.create_order(preview.id, True))
    assert created.agent_status == AgentStatus.AWAITING_PAYMENT
    assert created.mcd_order_id == "TEST123"
    assert created.mcd_pay_id == "PAY123"
    assert created.price_quote["created_order_evidence"]["real_total_amount_cents"] == 1200
    assert any(item["event"] == "CREATED_PRICE_VALIDATED" for item in created.agent_trace)
    assert fake.create_calls == 1


def test_created_price_mismatch_requires_manual_payment_review(db):
    fake = FakeMcDonaldsMCPClient(create_response={"data": {
        "orderId": "TEST123", "payId": "PAY123", "payH5Url": "https://example.test/private",
        "orderDetail": {"totalAmount": "30", "realTotalAmount": "30", "totalDiscountAmount": "0", "productPrice": "30"},
    }})
    service = make_service(db, fake)
    preview = run(service.run(agent_order(db, service, "AGENT_CREATED_MISMATCH").id))
    created = run(service.create_order(preview.id, True))
    assert created.agent_status == AgentStatus.PAYMENT_REVIEW_REQUIRED
    assert created.mcd_order_id == "TEST123"
    assert created.price_quote["created_order_evidence"]["real_total_amount_cents"] == 3000
    assert fake.create_calls == 1


def test_known_order_without_payment_link_is_not_unknown_or_retried(db):
    fake = FakeMcDonaldsMCPClient(create_response={"data": {
        "orderId": "TEST123", "payId": "PAY123",
        "orderDetail": {"totalAmount": "12", "realTotalAmount": "12", "totalDiscountAmount": "0", "productPrice": "12"},
    }})
    service = make_service(db, fake)
    preview = run(service.run(agent_order(db, service, "AGENT_CREATED_NO_LINK").id))
    created = run(service.create_order(preview.id, True))
    assert created.agent_status == AgentStatus.PAYMENT_REVIEW_REQUIRED
    assert created.mcd_order_id == "TEST123"
    assert created.agent_status != AgentStatus.UNKNOWN_CREATE_RESULT
    assert fake.create_calls == 1


def test_nested_query_status_mapping_and_post_create_queries_ignore_resolution_limit(db):
    fake = FakeMcDonaldsMCPClient()
    service = make_service(db, fake, max_agent_steps=5)
    preview = run(service.run(agent_order(db, service, "AGENT_QUERY_NESTED").id))
    created = run(service.create_order(preview.id, True))
    fake.query_response = {"data": {"orderId": "TEST123", "orderStatus": "待支付", "status": "10", "realTotalAmount": "12", "totalDiscountAmount": "0", "productPrice": "12", "pickupCode": ""}}
    waiting = run(service.query_order(created.id))
    assert waiting.agent_status == AgentStatus.AWAITING_PAYMENT
    fake.query_response = {"data": {"orderId": "TEST123", "orderStatus": "已支付", "status": "20", "realTotalAmount": "12", "totalDiscountAmount": "0", "productPrice": "12", "pickupCode": ""}}
    paid = run(service.query_order(created.id))
    assert paid.agent_status == AgentStatus.PAID
    fake.query_response = {"data": {"orderId": "TEST123", "orderStatus": "待取餐", "status": "30", "realTotalAmount": "12", "totalDiscountAmount": "0", "productPrice": "12", "pickupCode": "A037"}}
    fulfilled = run(service.query_order(created.id))
    assert fulfilled.agent_status == AgentStatus.FULFILLED
    assert fulfilled.pickup_code == "A037"
    assert fake.create_calls == 1


def test_unknown_create_result_can_only_use_provider_order_list_for_manual_recovery(db):
    fake = FakeMcDonaldsMCPClient(create_timeout=True)
    service = make_service(db, fake)
    preview = run(service.run(agent_order(db, service, "AGENT013").id))
    with pytest.raises(HTTPException):
        run(service.create_order(preview.id, True))
    assert run(service.list_recent_provider_orders(preview.id)) == {"orders": []}


def test_configuration_confirmation_reuses_the_frozen_detail_without_rerunning_meal_matching(db):
    detail = {"data": {"rounds": [
        {"id": "R1", "minQuantity": 1, "maxQuantity": 1, "choices": [{"code": "A1", "name": "麦辣鸡腿堡", "quantity": 1, "isDefault": 1}]},
        {"id": "R2", "minQuantity": 1, "maxQuantity": 1, "choices": [{"code": "A123", "name": "麦辣鸡腿堡", "quantity": 0, "isDefault": 0}]},
        {"id": "R3", "minQuantity": 1, "maxQuantity": 1, "choices": [{"code": "FRIES", "name": "中薯", "quantity": 0, "isDefault": 0}]},
        {"id": "R4", "minQuantity": 1, "maxQuantity": 1, "choices": [{"code": "COKE", "name": "中杯可乐", "quantity": 0, "isDefault": 0, "modification": {"items": [{"values": [
            {"code": "ICE", "name": "标准冰", "selectedQuantity": 1, "selectedKey": "0-1", "unselectedKey": "0-0", "unselectedQuantity": 0},
            {"code": "ICE", "name": "少冰", "selectedQuantity": 0, "selectedKey": "1-1", "unselectedKey": "1-0", "unselectedQuantity": 0},
        ]}]}}]},
    ]}}
    fake = FakeMcDonaldsMCPClient(detail=detail)
    service = make_service(db, fake)
    order = run(service.run(agent_order(db, service, "AGENT014").id))
    assert order.agent_status == AgentStatus.NEEDS_CONFIGURATION_CONFIRMATION
    assert order.resolved_items["configuration_candidates"][0]["request_key"] == "main"
    assert [tool for tool, _ in fake.calls].count("query-meals") == 1
    assert [tool for tool, _ in fake.calls].count("query-meal-detail") == 1

    with pytest.raises(HTTPException) as forged:
        run(service.select_configuration(order.id, [{"request_key": "main", "round_id": "R2", "product_code": "FORGED"}]))
    assert code(forged.value) == "INVALID_CONFIGURATION_SELECTION"

    completed = run(service.select_configuration(order.id, [{"request_key": "main", "round_id": "R2", "product_code": "A123"}]))
    assert completed.agent_status == AgentStatus.AWAITING_CONFIRMATION
    assert completed.resolved_items["configuration_match"]["requests"]["main"]["round_id"] == "R2"
    assert [tool for tool, _ in fake.calls].count("query-meals") == 1
    assert [tool for tool, _ in fake.calls].count("query-meal-detail") == 1
    assert [tool for tool, _ in fake.calls].count("calculate-price") == 1
    assert fake.create_calls == 0

    with pytest.raises(HTTPException) as wrong_state:
        run(service.select_configuration(order.id, [{"request_key": "main", "round_id": "R1", "product_code": "A1"}]))
    assert code(wrong_state.value) == "INVALID_AGENT_STATE"
