from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.errors import BusinessError
from app.integrations.mcd_mcp.schemas import McpClientProtocol
from app.models import (
    AgentEvent, AgentRun, AgentRunStatus, BusinessOrder, ConversationMessage, ConversationMessageType,
    ConversationRole, ConversationSession,
)
from app.schemas import ConversationAction, ConversationMessageCreate
from app.services.agent_orders import AgentOrderService
from app.services.agent_runtime import AgentRunManager, utcnow


def cents_from_yuan(value: str) -> int | None:
    try:
        decimal = Decimal(value.strip())
    except (InvalidOperation, AttributeError):
        return None
    if decimal < 0:
        return None
    return int((decimal * 100).quantize(Decimal("1")))


def detect_xianyu_order_no(text: str) -> str | None:
    patterns = [
        r"闲鱼订单(?:号)?[:：\s]*([A-Za-z0-9_-]{3,128})",
        r"\b(XY[A-Za-z0-9_-]{3,126})\b",
        r"\b([0-9]{12,32})\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return match.group(1)
    return None


def detect_sale_price_cents(text: str) -> int | None:
    patterns = [
        r"(?:卖|售价|成交价|闲鱼售价)[:：\s]*([0-9]+(?:\.[0-9]{1,2})?)\s*元?",
        r"([0-9]+(?:\.[0-9]{1,2})?)\s*元",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return cents_from_yuan(match.group(1))
    return None


class ConversationService:
    def __init__(self, db: Session, client: McpClientProtocol, run_manager: AgentRunManager | None = None) -> None:
        self.db = db
        self.client = client
        self.run_manager = run_manager

    def create_session(self, title: str | None = None) -> ConversationSession:
        session = ConversationSession(title=(title or "新对话").strip() or "新对话")
        self.db.add(session)
        self.db.commit()
        self.db.refresh(session)
        return session

    def list_sessions(self) -> list[ConversationSession]:
        return self.db.scalars(
            select(ConversationSession)
            .options(selectinload(ConversationSession.active_order))
            .order_by(ConversationSession.updated_at.desc(), ConversationSession.id.desc())
        ).all()

    def get_session(self, conversation_id: int) -> ConversationSession:
        session = self.db.scalar(
            select(ConversationSession)
            .options(
                selectinload(ConversationSession.messages),
                selectinload(ConversationSession.runs).selectinload(AgentRun.events),
                selectinload(ConversationSession.active_order),
            )
            .where(ConversationSession.id == conversation_id)
            .execution_options(populate_existing=True)
        )
        if not session:
            raise BusinessError("CONVERSATION_NOT_FOUND", "对话不存在。", 404)
        return session

    def post_message(self, conversation_id: int, body: ConversationMessageCreate) -> dict[str, Any]:
        session = self.get_session(conversation_id)
        self.db.add(ConversationMessage(
            conversation_id=session.id,
            role=ConversationRole.USER.value,
            type=ConversationMessageType.TEXT.value,
            content=body.content,
            metadata_json={},
        ))
        xianyu_order_no = (body.xianyu_order_no or detect_xianyu_order_no(body.content) or "").strip()
        xianyu_sale_price = body.xianyu_sale_price if body.xianyu_sale_price is not None else detect_sale_price_cents(body.content)
        missing = []
        if not xianyu_order_no:
            missing.append("xianyu_order_no")
        if xianyu_sale_price is None:
            missing.append("xianyu_sale_price")
        if missing:
            self.db.add(ConversationMessage(
                conversation_id=session.id,
                role=ConversationRole.ASSISTANT.value,
                type=ConversationMessageType.CONFIRMATION.value,
                content="还需要闲鱼订单号和成交价才能计算利润并继续下单。" if len(missing) == 2 else "还需要补充必要的闲鱼业务信息才能继续。",
                metadata_json={"missing": missing},
            ))
            session.updated_at = utcnow()
            self.db.commit()
            return {"conversation": self.payload(self.get_session(conversation_id)), "run": None}

        order_service = AgentOrderService(self.db, self.client)
        try:
            order = order_service.create_agent_order(xianyu_order_no, int(xianyu_sale_price), body.content, body.product_variant_id)
        except IntegrityError as error:
            self.db.rollback()
            raise BusinessError("DUPLICATE_XIANYU_ORDER", "该闲鱼订单号已经存在。", 409) from error
        session.active_order_id = order.id
        session.title = self._title_from_message(session, body.content)
        session.updated_at = utcnow()
        run = self._create_run(session.id, order.id)
        self.db.add(ConversationMessage(
            conversation_id=session.id,
            role=ConversationRole.ASSISTANT.value,
            type=ConversationMessageType.STATUS.value,
            content="收到，正在理解并处理这条订单。",
            metadata_json={"run_id": run.id, "order_id": order.id},
        ))
        self.db.commit()
        if self.run_manager:
            self.run_manager.start(run.id, "run", {"order_id": order.id})
        return {"conversation": self.payload(self.get_session(conversation_id)), "run": run_payload(run)}

    def submit_action(self, conversation_id: int, body: ConversationAction) -> dict[str, Any]:
        session = self.get_session(conversation_id)
        if not session.active_order_id:
            raise BusinessError("ACTIVE_ORDER_REQUIRED", "当前对话没有可继续的订单。", 409)
        action, payload = self._action_payload(body, session.active_order_id)
        run = self._create_run(session.id, session.active_order_id)
        session.updated_at = utcnow()
        self.db.commit()
        if self.run_manager:
            self.run_manager.start(run.id, action, payload)
        return {"conversation": self.payload(self.get_session(conversation_id)), "run": run_payload(run)}

    def _create_run(self, conversation_id: int, order_id: int | None) -> AgentRun:
        running = self.db.scalar(
            select(AgentRun)
            .where(AgentRun.conversation_id == conversation_id, AgentRun.status.in_([AgentRunStatus.QUEUED.value, AgentRunStatus.RUNNING.value]))
            .limit(1)
        )
        if running:
            raise BusinessError("RUN_ALREADY_STARTED", "当前对话已有 AgentRun 在执行。", 409)
        run = AgentRun(conversation_id=conversation_id, business_order_id=order_id, status=AgentRunStatus.QUEUED.value)
        self.db.add(run)
        self.db.flush()
        return run

    @staticmethod
    def _action_payload(body: ConversationAction, order_id: int) -> tuple[str, dict[str, Any]]:
        if body.action == "select_store":
            if not body.candidate_id:
                raise BusinessError("CANDIDATE_REQUIRED", "请选择一个门店。", 400)
            return "select_store", {"order_id": order_id, "candidate_id": body.candidate_id}
        if body.action == "select_meal":
            if not body.candidate_id:
                raise BusinessError("CANDIDATE_REQUIRED", "请选择一个套餐。", 400)
            return "select_meal", {"order_id": order_id, "candidate_id": body.candidate_id}
        if body.action == "select_configuration":
            if not body.selections:
                raise BusinessError("CONFIGURATION_SELECTION_REQUIRED", "请选择套餐内部配置。", 400)
            return "select_configuration", {"order_id": order_id, "selections": [item.model_dump() for item in body.selections]}
        if body.action == "override_profit_guard":
            return "override_profit_guard", {"order_id": order_id, "confirm_profit_guard_override": body.confirm_profit_guard_override}
        if body.action == "create_order":
            return "create_order", {"order_id": order_id, "confirm_create_order": body.confirm_create_order}
        if body.action == "query_order":
            return "query_order", {"order_id": order_id}
        raise BusinessError("UNKNOWN_CONVERSATION_ACTION", "未知的对话操作。", 400)

    @staticmethod
    def _title_from_message(session: ConversationSession, content: str) -> str:
        if session.title and session.title != "新对话":
            return session.title
        text = re.sub(r"\s+", " ", content).strip()
        return text[:28] if text else "新对话"

    def payload(self, session: ConversationSession) -> dict[str, Any]:
        active_order = None
        if session.active_order:
            active_order = AgentOrderService(self.db, self.client).admin_payload(session.active_order)
        return {
            "id": session.id,
            "title": session.title,
            "active_order_id": session.active_order_id,
            "created_at": session.created_at,
            "updated_at": session.updated_at,
            "active_order": active_order,
            "messages": [message_payload(item) for item in session.messages],
            "runs": [run_payload(run, include_events=True) for run in session.runs],
        }


def message_payload(message: ConversationMessage) -> dict[str, Any]:
    return {
        "id": message.id,
        "conversation_id": message.conversation_id,
        "role": message.role,
        "type": message.type,
        "content": message.content,
        "metadata": message.metadata_json,
        "created_at": message.created_at,
    }


def run_payload(run: AgentRun, *, include_events: bool = False) -> dict[str, Any]:
    result = {
        "id": run.id,
        "conversation_id": run.conversation_id,
        "business_order_id": run.business_order_id,
        "status": run.status,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "duration_ms": run.duration_ms,
        "current_step": run.current_step,
        "created_at": run.created_at,
    }
    if include_events:
        result["events"] = [event_payload(event) for event in run.events]
    return result


def event_payload(event: AgentEvent) -> dict[str, Any]:
    return {
        "id": event.id,
        "run_id": event.run_id,
        "order_id": event.order_id,
        "event_type": event.event_type,
        "message": event.message,
        "capability": event.capability,
        "provider_tool": event.provider_tool,
        "started_at": event.started_at,
        "finished_at": event.finished_at,
        "duration_ms": event.duration_ms,
        "metadata": event.metadata_json,
        "created_at": event.created_at,
    }


def conversation_summary(session: ConversationSession) -> dict[str, Any]:
    active = session.active_order
    return {
        "id": session.id,
        "title": session.title,
        "active_order_id": session.active_order_id,
        "agent_status": active.agent_status if active else None,
        "updated_at": session.updated_at,
        "created_at": session.created_at,
    }


def json_ready(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    return value
