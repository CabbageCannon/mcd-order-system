from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import BusinessError
from app.db.session import SessionLocal
from app.integrations.mcd_mcp.client import McpRegistry
from app.models import (
    AgentEvent, AgentRun, AgentRunStatus, AgentStatus, BusinessOrder, ConversationMessage,
    ConversationMessageType, ConversationRole, ConversationSession,
)


def utcnow() -> datetime:
    return datetime.now(UTC)


def duration_ms(start: datetime | None, end: datetime | None = None) -> int | None:
    if not start:
        return None
    finished = end or utcnow()
    if start.tzinfo is None and finished.tzinfo is not None:
        start = start.replace(tzinfo=UTC)
    if finished.tzinfo is None and start.tzinfo is not None:
        finished = finished.replace(tzinfo=UTC)
    return max(0, int((finished - start).total_seconds() * 1000))


WAITING_STATUSES = {
    AgentStatus.NEEDS_STORE_CONFIRMATION.value,
    AgentStatus.NEEDS_MEAL_CONFIRMATION.value,
    AgentStatus.NEEDS_CONFIGURATION_CONFIRMATION.value,
    AgentStatus.PROFIT_GUARD_BLOCKED.value,
    AgentStatus.AWAITING_CONFIRMATION.value,
    AgentStatus.UNKNOWN_CREATE_RESULT.value,
    AgentStatus.PAYMENT_REVIEW_REQUIRED.value,
    AgentStatus.AWAITING_PAYMENT.value,
}

COMPLETE_STATUSES = {
    AgentStatus.PAID.value,
    AgentStatus.PREPARING.value,
    AgentStatus.FULFILLED.value,
}

STEP_LABELS = {
    "INTENT_PARSE_STARTED": "理解订单需求",
    "LLM_PARSE_STARTED": "自然语言解析",
    "LLM_PARSE_COMPLETED": "自然语言解析",
    "LLM_PARSE_FAILED": "自然语言解析",
    "LLM_FALLBACK_ACTIVATED": "切换严格格式",
    "STRICT_TEMPLATE_PARSED": "严格格式解析",
    "TOOL_STARTED": "调用 MCP",
    "MCP_TOOL_CALLED": "调用 MCP",
    "STORE_MATCH_COMPLETED": "门店匹配",
    "STORE_RESOLVED": "确认门店",
    "MEAL_RESOLVED": "确认套餐",
    "CONFIGURATION_RESOLVED": "解析套餐配置",
    "PRICE_CALCULATED": "计算价格",
    "BENEFIT_VALIDATED": "验证权益",
    "PROFIT_GUARD_BLOCKED": "利润保护",
    "ORDER_PREVIEW_READY": "订单预览",
    "MCD_ORDER_CREATED": "创建订单",
    "CREATED_PRICE_VALIDATED": "创建后金额校验",
    "ORDER_STATUS_QUERIED": "查询订单状态",
    "PICKUP_CODE_RECEIVED": "获取取餐码",
}


class PersistentAgentEventEmitter:
    def __init__(self, db: Session, run_id: int) -> None:
        self.db = db
        self.run_id = run_id

    def emit(
        self,
        event_type: str,
        message: str,
        *,
        order_id: int | None = None,
        capability: str | None = None,
        provider_tool: str | None = None,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
        duration: int | None = None,
        metadata: dict[str, Any] | None = None,
        commit: bool = False,
    ) -> AgentEvent:
        event = AgentEvent(
            run_id=self.run_id,
            order_id=order_id,
            event_type=event_type,
            message=message,
            capability=capability,
            provider_tool=provider_tool,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=duration,
            metadata_json=metadata or {},
        )
        self.db.add(event)
        self._update_run_current_step(event_type)
        self.db.flush()
        if commit:
            self.db.commit()
            self.db.refresh(event)
        return event

    def emit_state_change(self, order: BusinessOrder, event_type: str, message: str, metadata: dict[str, Any] | None = None) -> None:
        self.emit(
            event_type,
            message,
            order_id=order.id,
            capability=metadata.get("capability") if metadata else None,
            metadata=self._safe_metadata(metadata),
        )

    def emit_tool_started(self, order_id: int, capability: str, provider_tool: str) -> AgentEvent:
        return self.emit(
            "TOOL_STARTED",
            self._tool_message(capability, started=True),
            order_id=order_id,
            capability=capability,
            provider_tool=provider_tool,
            started_at=utcnow(),
            commit=True,
        )

    def complete_tool(self, event: AgentEvent, *, success: bool, message: str, metadata: dict[str, Any] | None = None) -> None:
        finished = utcnow()
        event.event_type = "TOOL_COMPLETED" if success else "TOOL_FAILED"
        event.message = message
        event.finished_at = finished
        event.duration_ms = duration_ms(event.started_at, finished)
        event.metadata_json = self._safe_metadata(metadata)
        self._update_run_current_step(event.event_type)
        self.db.commit()

    def complete_event(self, event: AgentEvent, event_type: str, message: str, metadata: dict[str, Any] | None = None) -> None:
        finished = utcnow()
        event.event_type = event_type
        event.message = message
        event.finished_at = finished
        event.duration_ms = duration_ms(event.started_at, finished)
        event.metadata_json = self._safe_metadata(metadata)
        self._update_run_current_step(event_type)
        self.db.commit()

    def emit_run_event(self, event_type: str, message: str, *, metadata: dict[str, Any] | None = None, commit: bool = True) -> None:
        self.emit(event_type, message, metadata=self._safe_metadata(metadata), commit=commit)

    def _update_run_current_step(self, event_type: str) -> None:
        run = self.db.get(AgentRun, self.run_id)
        if run:
            run.current_step = STEP_LABELS.get(event_type, run.current_step)
            run.updated_at = utcnow()

    @staticmethod
    def _tool_message(capability: str, *, started: bool) -> str:
        action = {
            "search_stores": "查询麦当劳门店",
            "get_menu": "读取当前菜单",
            "get_meal_detail": "读取套餐详情",
            "calculate_price": "计算真实价格",
            "create_order": "创建麦当劳订单",
            "query_order": "查询麦当劳订单状态",
            "list_orders": "读取最近麦当劳订单",
        }.get(capability, f"调用 {capability}")
        return f"正在{action}。" if started else f"已完成{action}。"

    @staticmethod
    def _safe_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
        if not metadata:
            return {}
        forbidden = {"authorization", "token", "mcd_mcp_token", "llm_api_key", "payH5Url", "mcd_pay_url"}
        return {key: value for key, value in metadata.items() if key not in forbidden}


class AgentRunManager:
    def __init__(self, registry: McpRegistry) -> None:
        self.registry = registry
        self._tasks: dict[int, asyncio.Task[None]] = {}

    def start(self, run_id: int, action: str, payload: dict[str, Any] | None = None) -> None:
        if run_id in self._tasks and not self._tasks[run_id].done():
            raise BusinessError("RUN_ALREADY_STARTED", "该 AgentRun 已经在执行。", 409)
        task = asyncio.create_task(self._execute(run_id, action, payload or {}))
        self._tasks[run_id] = task
        task.add_done_callback(lambda _: self._tasks.pop(run_id, None))

    async def shutdown(self) -> None:
        tasks = [task for task in self._tasks.values() if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _execute(self, run_id: int, action: str, payload: dict[str, Any]) -> None:
        from app.services.agent_orders import AgentOrderService

        db = SessionLocal()
        emitter = PersistentAgentEventEmitter(db, run_id)
        run = db.get(AgentRun, run_id)
        if not run:
            db.close()
            return
        started = utcnow()
        run.status = AgentRunStatus.RUNNING.value
        run.started_at = started
        run.current_step = "启动 Agent"
        run.updated_at = started
        db.commit()
        emitter.emit_run_event("RUN_STARTED", "Agent 已开始处理这条对话。")
        try:
            service = AgentOrderService(db, self.registry.client, event_sink=emitter)
            if action == "run":
                order = await service.run(int(payload["order_id"]))
            elif action == "select_store":
                order = await service.select_store(int(payload["order_id"]), str(payload["candidate_id"]))
            elif action == "select_meal":
                order = await service.select_meal(int(payload["order_id"]), str(payload["candidate_id"]))
            elif action == "select_configuration":
                order = await service.select_configuration(int(payload["order_id"]), list(payload["selections"]))
            elif action == "override_profit_guard":
                order = service.override_profit_guard(int(payload["order_id"]), bool(payload["confirm_profit_guard_override"]))
            elif action == "create_order":
                order = await service.create_order(int(payload["order_id"]), bool(payload["confirm_create_order"]))
            elif action == "query_order":
                order = await service.query_order(int(payload["order_id"]))
            else:
                raise BusinessError("UNKNOWN_CONVERSATION_ACTION", "未知的对话操作。", 400)
            self._finish_run(db, emitter, run_id, order)
        except BusinessError as error:
            self._fail_run(db, emitter, run_id, error.detail["message"], {"code": error.detail["code"]})
        except Exception as error:  # pragma: no cover - defensive guard for background tasks
            self._fail_run(db, emitter, run_id, "本次 Agent 执行失败。", {"error": type(error).__name__})
        finally:
            db.close()

    def _finish_run(self, db: Session, emitter: PersistentAgentEventEmitter, run_id: int, order: BusinessOrder) -> None:
        run = db.get(AgentRun, run_id)
        if not run:
            return
        finished = utcnow()
        run.business_order_id = order.id
        run.finished_at = finished
        run.duration_ms = duration_ms(run.started_at, finished)
        if order.agent_status in WAITING_STATUSES:
            run.status = AgentRunStatus.WAITING_USER.value
            emitter.emit_run_event("WAITING_USER_CONFIRMATION", self._waiting_message(order), commit=False)
            self._assistant_message(db, run.conversation_id, self._waiting_message(order), self._message_type(order), {"order_id": order.id, "agent_status": order.agent_status})
        elif order.agent_status in COMPLETE_STATUSES:
            run.status = AgentRunStatus.COMPLETED.value
            emitter.emit_run_event("RUN_COMPLETED", "本次 Agent 执行已完成。", commit=False)
            self._assistant_message(db, run.conversation_id, self._waiting_message(order), self._message_type(order), {"order_id": order.id, "agent_status": order.agent_status})
        else:
            run.status = AgentRunStatus.COMPLETED.value
            emitter.emit_run_event("RUN_COMPLETED", "本次 Agent 执行已结束。", commit=False)
        run.updated_at = finished
        conversation = db.get(ConversationSession, run.conversation_id)
        if conversation:
            conversation.active_order_id = order.id
            conversation.updated_at = finished
        db.commit()

    def _fail_run(self, db: Session, emitter: PersistentAgentEventEmitter, run_id: int, message: str, metadata: dict[str, Any]) -> None:
        run = db.get(AgentRun, run_id)
        if not run:
            return
        finished = utcnow()
        run.status = AgentRunStatus.FAILED.value
        run.finished_at = finished
        run.duration_ms = duration_ms(run.started_at, finished)
        run.current_step = "执行失败"
        run.updated_at = finished
        emitter.emit_run_event("RUN_FAILED", message, metadata=metadata, commit=False)
        self._assistant_message(db, run.conversation_id, message, ConversationMessageType.ERROR.value, metadata)
        db.commit()

    @staticmethod
    def _assistant_message(db: Session, conversation_id: int, content: str, message_type: str, metadata: dict[str, Any]) -> None:
        db.add(ConversationMessage(
            conversation_id=conversation_id,
            role=ConversationRole.ASSISTANT.value,
            type=message_type,
            content=content,
            metadata_json=metadata,
        ))

    @staticmethod
    def _waiting_message(order: BusinessOrder) -> str:
        return {
            AgentStatus.NEEDS_STORE_CONFIRMATION.value: "我找到了多个可能的门店，请在聊天里确认一个。",
            AgentStatus.NEEDS_MEAL_CONFIRMATION.value: "当前菜单里有多个可能套餐，请确认真实套餐。",
            AgentStatus.NEEDS_CONFIGURATION_CONFIRMATION.value: "套餐内部有几个合法选项需要你确认。",
            AgentStatus.PROFIT_GUARD_BLOCKED.value: "利润保护已阻止继续创建订单。",
            AgentStatus.AWAITING_CONFIRMATION.value: "订单预览已准备好，请确认后再创建麦当劳订单。",
            AgentStatus.UNKNOWN_CREATE_RESULT.value: "create-order 结果未知，系统没有重试，请人工核对最近订单。",
            AgentStatus.PAYMENT_REVIEW_REQUIRED.value: "订单已创建，但金额或支付链接需要人工复核。",
            AgentStatus.AWAITING_PAYMENT.value: "麦当劳订单已创建，等待你本人支付。",
            AgentStatus.PAID.value: "已确认支付，等待取餐码。",
            AgentStatus.PREPARING.value: "订单正在制作中。",
            AgentStatus.FULFILLED.value: "订单已经可以取餐。",
        }.get(order.agent_status, "Agent 已暂停，请查看当前订单状态。")

    @staticmethod
    def _message_type(order: BusinessOrder) -> str:
        if order.agent_status == AgentStatus.AWAITING_CONFIRMATION.value:
            return ConversationMessageType.ORDER_PREVIEW.value
        if order.agent_status == AgentStatus.AWAITING_PAYMENT.value:
            return ConversationMessageType.PAYMENT.value
        if order.agent_status in {AgentStatus.ERROR.value, AgentStatus.PROFIT_GUARD_BLOCKED.value, AgentStatus.UNKNOWN_CREATE_RESULT.value, AgentStatus.PAYMENT_REVIEW_REQUIRED.value}:
            return ConversationMessageType.ERROR.value
        if order.agent_status in {AgentStatus.NEEDS_STORE_CONFIRMATION.value, AgentStatus.NEEDS_MEAL_CONFIRMATION.value, AgentStatus.NEEDS_CONFIGURATION_CONFIRMATION.value}:
            return ConversationMessageType.CONFIRMATION.value
        return ConversationMessageType.STATUS.value


def latest_run_for_conversation(db: Session, conversation_id: int) -> AgentRun | None:
    return db.scalar(
        select(AgentRun)
        .where(AgentRun.conversation_id == conversation_id)
        .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
        .limit(1)
    )
