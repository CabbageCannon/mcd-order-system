from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import admin
from app.core import security
from app.core.config import Settings
from app.core.errors import BusinessError
from app.db.base import Base
from app.db.session import get_db
from app.integrations.mcd_mcp.client import McpRegistry
from app.integrations.mcd_mcp.fake import FakeMcDonaldsMCPClient
from app.models import (
    AgentEvent, AgentRun, AgentRunStatus, AgentStatus, ConversationMessage, ConversationSession,
    ProductVariant,
)
from app.schemas import ConversationMessageCreate
from app.api import conversations as conversations_api
from app.services import agent_runtime as runtime_module
from app.services.agent_orders import AgentOrderService
from app.services.agent_runtime import AgentRunManager, PersistentAgentEventEmitter
from app.services.conversations import ConversationService
from app.services.order_intent import OrderIntentResolver
import app.main as main_module
from app.main import app


class MinimalIntentParser:
    async def parse(self, raw_request: str):
        return {
            "city": "广州市",
            "store_query": "五山",
            "meal_query": "四件套",
            "main": "麦辣鸡腿堡",
            "side": "中薯",
            "drink": "中杯可乐",
            "customizations": [],
            "takeaway_type": "店内取餐",
        }


def auth_settings() -> Settings:
    return Settings(
        _env_file=None,
        admin_username="owner",
        admin_password="password",
        admin_password_hash="",
        jwt_secret="conversation-test-secret",
        llm_provider="disabled",
    )


def test_conversation_message_without_business_info_asks_in_chat(db):
    service = ConversationService(db, FakeMcDonaldsMCPClient(), intent_resolver=OrderIntentResolver(parser=MinimalIntentParser()))
    conversation = service.create_session()
    response = asyncio.run(service.post_message(conversation.id, ConversationMessageCreate(content="帮我点广州五山四件套")))
    assert response["run"] is None
    latest = db.scalars(select(ConversationMessage).where(ConversationMessage.conversation_id == conversation.id).order_by(ConversationMessage.id)).all()[-1]
    assert latest.type == "CONFIRMATION"
    assert "xianyu_order_no" in latest.metadata_json["missing"]
    assert "xianyu_sale_price" in latest.metadata_json["missing"]


def test_conversation_message_creates_run_but_does_not_create_order_without_admin_confirm(db):
    fake = FakeMcDonaldsMCPClient()
    service = ConversationService(db, fake)
    conversation = service.create_session()
    variant = db.scalar(select(ProductVariant).where(ProductVariant.variant_code == "V1"))
    response = asyncio.run(service.post_message(
        conversation.id,
        ConversationMessageCreate(
            content="""闲鱼订单号: XYCHAT001
成交价: 13
城市: 广州市
门店: 五山
套餐: 麦金卡四件套
主食: 麦辣鸡腿堡
小食: 中薯
饮料: 中杯可乐
特调: 可乐少冰
取餐方式: 店内取餐""",
            product_variant_id=variant.id,
        ),
    ))
    assert response["run"]["status"] == AgentRunStatus.QUEUED
    saved = service.get_session(conversation.id)
    assert saved.active_order_id is not None
    assert saved.runs[0].business_order_id == saved.active_order_id
    assert fake.create_calls == 0


def test_duplicate_xianyu_order_is_409(db):
    fake = FakeMcDonaldsMCPClient()
    service = AgentOrderService(db, fake)
    variant = db.scalar(select(ProductVariant).where(ProductVariant.variant_code == "V1"))
    service.create_agent_order("DUPLICATE_CHAT", 1300, "广州五山 麦金卡四件套 麦辣鸡腿堡 中薯 中杯可乐", variant.id)
    with pytest.raises(BusinessError) as error:
        service.create_agent_order("DUPLICATE_CHAT", 1300, "广州五山 麦金卡四件套 麦辣鸡腿堡 中薯 中杯可乐", variant.id)
    assert error.value.status_code == 409
    assert error.value.detail["code"] == "DUPLICATE_XIANYU_ORDER"


def test_agent_event_persistence_and_restore_snapshots(db):
    conversation = ConversationSession(title="五山四件套")
    db.add(conversation)
    db.flush()
    run = AgentRun(conversation_id=conversation.id, status=AgentRunStatus.RUNNING.value)
    db.add(run)
    db.flush()
    emitter = PersistentAgentEventEmitter(db, run.id)
    started = emitter.emit_tool_started(order_id=None, capability="get_menu", provider_tool="query-meals")
    emitter.complete_tool(started, success=True, message="query-meals 调用完成。", metadata={"capability": "get_menu", "token": "secret"})
    db.refresh(run)
    events = run.events
    assert len(events) == 1
    assert events[0].event_type == "TOOL_COMPLETED"
    assert events[0].duration_ms is not None
    assert "token" not in events[0].metadata_json


def test_background_agent_task_exception_marks_run_failed(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(runtime_module, "SessionLocal", factory)

    session = factory()
    conversation = ConversationSession(title="异常测试")
    session.add(conversation)
    session.flush()
    run = AgentRun(conversation_id=conversation.id, status=AgentRunStatus.QUEUED.value)
    session.add(run)
    session.commit()
    run_id = run.id
    session.close()

    async def scenario():
        manager = AgentRunManager(McpRegistry(FakeMcDonaldsMCPClient()))
        manager.start(run_id, "unsupported_action", {})
        with pytest.raises(BusinessError) as repeated:
            manager.start(run_id, "unsupported_action", {})
        assert repeated.value.detail["code"] == "RUN_ALREADY_STARTED"
        await asyncio.sleep(0.05)
        await manager.shutdown()

    asyncio.run(scenario())
    verify = factory()
    saved_run = verify.get(AgentRun, run_id)
    assert saved_run.status == AgentRunStatus.FAILED
    assert verify.scalar(select(AgentEvent).where(AgentEvent.run_id == run_id, AgentEvent.event_type == "RUN_FAILED")) is not None
    verify.close()


def test_conversation_sse_history_replay(db, monkeypatch):
    config = auth_settings()
    monkeypatch.setattr(admin, "settings", config)
    monkeypatch.setattr(security, "settings", config)
    monkeypatch.setattr(main_module, "build_mcp_registry", lambda: McpRegistry(FakeMcDonaldsMCPClient()))
    monkeypatch.setattr(conversations_api, "SessionLocal", sessionmaker(bind=db.get_bind(), expire_on_commit=False))
    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app) as client:
            token = client.post("/api/admin/login", json={"username": "owner", "password": "password"}).json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}
            created = client.post("/api/admin/conversations", json={"title": "SSE 测试"}, headers=headers).json()
            run = AgentRun(conversation_id=created["id"], status=AgentRunStatus.RUNNING.value)
            db.add(run)
            db.flush()
            db.add(AgentEvent(run_id=run.id, event_type="TOOL_STARTED", message="正在读取当前菜单", provider_tool="query-meals"))
            db.commit()
            response = client.get(f"/api/admin/conversations/{created['id']}/events?once=true", headers=headers)
            assert response.status_code == 200
            assert "event: TOOL_STARTED" in response.text
            assert "query-meals" in response.text
    finally:
        app.dependency_overrides.clear()


def test_confirmation_states_survive_conversation_reload(db):
    fake = FakeMcDonaldsMCPClient(stores=[{"storeCode": "A", "name": "五山店"}, {"storeCode": "B", "name": "华师店"}])
    service = ConversationService(db, fake)
    conversation = service.create_session()
    variant = db.scalar(select(ProductVariant).where(ProductVariant.variant_code == "V1"))
    order = AgentOrderService(db, fake).create_agent_order("CONFIRM_RELOAD", 1300, "广州五山 麦金卡四件套 麦辣鸡腿堡 中薯 中杯可乐", variant.id)
    order.agent_status = AgentStatus.NEEDS_STORE_CONFIRMATION.value
    order.resolved_store = {"candidates": fake.stores}
    conversation.active_order_id = order.id
    db.commit()
    restored = service.payload(service.get_session(conversation.id))
    assert restored["active_order"]["agent_status"] == AgentStatus.NEEDS_STORE_CONFIRMATION
    assert len(restored["active_order"]["resolved_store"]["candidates"]) == 2
