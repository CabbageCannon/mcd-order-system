from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select

from app.core.errors import BusinessError
from app.integrations.llm import FACT_KEYS
from app.integrations.mcd_mcp.fake import FakeMcDonaldsMCPClient
from app.models import BusinessOrder, ConversationMessage, ProductVariant
from app.schemas import ConversationAction, ConversationMessageCreate
from app.services.conversations import ConversationService
from app.services.order_intent import OrderIntentResolver, StrictTemplateIntentParser


TEMPLATE = """闲鱼订单号: XY001
成交价: 35.00
城市: 广州市
门店: 五山
套餐: 人气超值四件套随心选
主食: 麦辣鸡腿堡
小食: 中薯
饮料: 中杯可乐
特调: 可乐少冰; 汉堡去酱
取餐方式: 店内取餐"""


def test_strict_template_parse_success_full_width_colon_and_customizations():
    parsed = StrictTemplateIntentParser().parse(TEMPLATE.replace("门店:", "门店："))
    assert parsed["xianyu_sale_price"] == 3500
    assert parsed["store_query"] == "五山"
    assert parsed["customizations"] == ["可乐少冰", "汉堡去酱"]


def test_strict_template_rejects_unknown_duplicate_and_invalid_price():
    parser = StrictTemplateIntentParser()
    with pytest.raises(BusinessError) as unknown:
        parser.parse(TEMPLATE + "\n未知字段: test")
    assert unknown.value.detail["code"] == "UNKNOWN_TEMPLATE_FIELD"
    with pytest.raises(BusinessError) as duplicate:
        parser.parse(TEMPLATE + "\n门店: 华师")
    assert duplicate.value.detail["code"] == "DUPLICATE_TEMPLATE_FIELD"
    with pytest.raises(BusinessError) as invalid_price:
        parser.parse(TEMPLATE.replace("35.00", "35.001"))
    assert invalid_price.value.detail["code"] == "STRICT_TEMPLATE_INVALID_PRICE"


def test_llm_success_and_fallback_modes():
    class SuccessParser:
        async def parse(self, raw_request: str):
            return {"city": "广州市", "store_query": "五山", "meal_query": "四件套", "main": "麦辣鸡腿堡", "side": "中薯", "drink": "中杯可乐", "customizations": [], "takeaway_type": "店内取餐"}

    class FailingParser:
        async def parse(self, raw_request: str):
            raise BusinessError("LLM_INTENT_PARSE_FAILED", "LLM failed", 502)

    class UnsafeParser:
        async def parse(self, raw_request: str):
            return {"city": "广州市", "storeCode": "NOT_ALLOWED"}

    ok = asyncio.run(OrderIntentResolver(parser=SuccessParser()).resolve_message("自然语言"))
    assert ok.mode == "NATURAL_LANGUAGE"
    assert ok.fields["store_query"] == "五山"
    fallback = asyncio.run(OrderIntentResolver(parser=FailingParser()).resolve_message("自然语言"))
    assert fallback.fallback_required is True
    unsafe = asyncio.run(OrderIntentResolver(parser=UnsafeParser()).resolve_message("自然语言"))
    assert unsafe.fallback_required is True
    assert "storeCode" in FACT_KEYS


def test_multiturn_draft_merge_creates_one_order_and_keeps_first_message_fields(db):
    service = ConversationService(db, FakeMcDonaldsMCPClient())
    conversation = service.create_session()
    first = asyncio.run(service.post_message(conversation.id, ConversationMessageCreate(content="""城市: 广州市
门店: 五山
套餐: 麦金卡四件套
主食: 麦辣鸡腿堡
小食: 中薯
饮料: 中杯可乐
特调: 可乐少冰
取餐方式: 店内取餐""")))
    assert first["run"] is None
    assert db.scalar(select(BusinessOrder)) is None
    second = asyncio.run(service.post_message(conversation.id, ConversationMessageCreate(content="闲鱼订单号: XYMERGE001\n成交价: 35")))
    assert second["run"]["status"] == "QUEUED"
    order = db.scalar(select(BusinessOrder).where(BusinessOrder.xianyu_order_no == "XYMERGE001"))
    assert order is not None
    assert order.parsed_customer_request["store_query"] == "五山"
    assert order.parsed_customer_request["main"] == "麦辣鸡腿堡"
    assert len(db.scalars(select(BusinessOrder)).all()) == 1


def test_later_explicit_field_overrides_previous_draft_value(db):
    service = ConversationService(db, FakeMcDonaldsMCPClient())
    conversation = service.create_session()
    asyncio.run(service.post_message(conversation.id, ConversationMessageCreate(content="""城市: 广州市
门店: 华师
套餐: 麦金卡四件套
主食: 麦辣鸡腿堡
小食: 中薯
饮料: 中杯可乐
取餐方式: 店内取餐""")))
    asyncio.run(service.post_message(conversation.id, ConversationMessageCreate(content="门店: 五山\n套餐: 麦金卡四件套\n城市: 广州市\n主食: 麦辣鸡腿堡\n小食: 中薯\n饮料: 中杯可乐\n取餐方式: 店内取餐")))
    restored = service.get_session(conversation.id)
    assert restored.draft_json["store_query"] == "五山"


def test_variant_ambiguous_waits_and_select_variant_resumes(db):
    first = db.scalar(select(ProductVariant).where(ProductVariant.variant_code == "V1"))
    duplicate = ProductVariant(
        sale_product_id=first.sale_product_id,
        variant_code="V2",
        display_name=first.display_name,
        main_product_code=first.main_product_code,
        main_product_name=first.main_product_name,
        side_product_code=first.side_product_code,
        side_product_name=first.side_product_name,
        drink_product_code=first.drink_product_code,
        drink_product_name=first.drink_product_name,
        size_code=first.size_code,
        size_name=first.size_name,
        expected_cost=first.expected_cost,
        max_fulfillment_cost=first.max_fulfillment_cost,
        match_hints=first.match_hints,
    )
    db.add(duplicate)
    db.commit()
    service = ConversationService(db, FakeMcDonaldsMCPClient())
    conversation = service.create_session()
    response = asyncio.run(service.post_message(conversation.id, ConversationMessageCreate(content=TEMPLATE.replace("XY001", "XYVARIANT001"))))
    assert response["run"] is None
    latest = db.scalars(select(ConversationMessage).where(ConversationMessage.conversation_id == conversation.id).order_by(ConversationMessage.id)).all()[-1]
    assert latest.metadata_json["code"] == "NEEDS_VARIANT_CONFIRMATION"
    candidate_id = str(latest.metadata_json["candidates"][0]["variant_id"])
    resumed = service.submit_action(conversation.id, ConversationAction(action="select_variant", candidate_id=candidate_id))
    assert resumed["run"]["status"] == "QUEUED"
    assert db.scalar(select(BusinessOrder).where(BusinessOrder.xianyu_order_no == "XYVARIANT001")) is not None
