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
    ConversationRole, ConversationSession, ProductVariant, SaleProduct,
)
from app.schemas import ConversationAction, ConversationMessageCreate
from app.services.agent_orders import AgentOrderService
from app.services.agent_runtime import AgentRunManager, utcnow
from app.services.order_intent import (
    DRAFT_REQUIRED_FIELDS,
    STRICT_TEMPLATE_TEXT,
    OrderIntentResolver,
    draft_intent,
    draft_to_raw_request,
    missing_fields,
)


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
    def __init__(self, db: Session, client: McpClientProtocol, run_manager: AgentRunManager | None = None, intent_resolver: OrderIntentResolver | None = None) -> None:
        self.db = db
        self.client = client
        self.run_manager = run_manager
        self.intent_resolver = intent_resolver or OrderIntentResolver()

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

    async def post_message(self, conversation_id: int, body: ConversationMessageCreate) -> dict[str, Any]:
        session = self.get_session(conversation_id)
        self.db.add(ConversationMessage(
            conversation_id=session.id,
            role=ConversationRole.USER.value,
            type=ConversationMessageType.TEXT.value,
            content=body.content,
            metadata_json={},
        ))
        if session.active_order_id:
            self.db.add(ConversationMessage(
                conversation_id=session.id,
                role=ConversationRole.ASSISTANT.value,
                type=ConversationMessageType.STATUS.value,
                content="这条对话已经创建订单；后续请使用当前订单卡片继续确认或查询。",
                metadata_json={"active_order_id": session.active_order_id},
            ))
            self.db.commit()
            return {"conversation": self.payload(self.get_session(conversation_id)), "run": None}

        resolution = await self.intent_resolver.resolve_message(body.content)
        if resolution.fallback_required:
            draft = dict(session.draft_json or {})
            draft["parse_mode"] = "STRICT_TEMPLATE_REQUIRED"
            draft["pending_fields"] = missing_fields(text_fields=draft)
            draft["warnings"] = list(dict.fromkeys([*draft.get("warnings", []), *resolution.warnings]))
            session.draft_json = draft
            self._assistant(
                session.id,
                "自然语言解析服务暂时不可用。你可以按严格格式发送，我会使用本地规则继续处理，不依赖 LLM。",
                ConversationMessageType.CONFIRMATION.value,
                {"code": "STRICT_TEMPLATE_REQUIRED", "template": STRICT_TEMPLATE_TEXT, "missing": draft["pending_fields"]},
            )
            session.updated_at = utcnow()
            self.db.commit()
            return {"conversation": self.payload(self.get_session(conversation_id)), "run": None}

        business_fields: dict[str, Any] = {}
        if body.xianyu_order_no:
            business_fields["xianyu_order_no"] = body.xianyu_order_no.strip()
        elif detected := detect_xianyu_order_no(body.content):
            business_fields["xianyu_order_no"] = detected
        if body.xianyu_sale_price is not None:
            business_fields["xianyu_sale_price"] = body.xianyu_sale_price
        elif detected_price := detect_sale_price_cents(body.content):
            business_fields["xianyu_sale_price"] = detected_price
        fields = {**resolution.fields, **business_fields}
        draft = self.intent_resolver.merge_draft(session.draft_json or {}, fields, mode=resolution.mode, warnings=resolution.warnings)
        if body.product_variant_id:
            draft["product_variant_id"] = body.product_variant_id
        session.draft_json = draft
        session.title = self._title_from_message(session, body.content)
        session.updated_at = utcnow()

        missing = draft.get("pending_fields") or []
        if missing:
            self._assistant(
                session.id,
                "订单需求已经记录好了。还需要：" + "、".join(_field_label(item) for item in missing),
                ConversationMessageType.CONFIRMATION.value,
                {"missing": missing, "draft": _public_draft(draft)},
            )
            self.db.commit()
            return {"conversation": self.payload(self.get_session(conversation_id)), "run": None}

        variant = self._resolve_or_request_variant(session, draft)
        if not variant:
            self.db.commit()
            return {"conversation": self.payload(self.get_session(conversation_id)), "run": None}
        return self._create_order_from_draft(session, draft, variant)

    def submit_action(self, conversation_id: int, body: ConversationAction) -> dict[str, Any]:
        session = self.get_session(conversation_id)
        if body.action == "select_variant":
            draft = dict(session.draft_json or {})
            candidate_id = body.candidate_id
            if not candidate_id:
                raise BusinessError("CANDIDATE_REQUIRED", "请选择一个闲鱼 SKU。", 400)
            try:
                variant_id = int(candidate_id)
            except (TypeError, ValueError) as error:
                raise BusinessError("INVALID_VARIANT_SELECTION", "所选 SKU 不在当前对话候选范围内。", 400) from error
            variant = self.db.get(ProductVariant, variant_id)
            candidates = draft.get("variant_candidates")
            if not isinstance(candidates, list):
                confirmation = self.db.scalar(
                    select(ConversationMessage)
                    .where(
                        ConversationMessage.conversation_id == session.id,
                        ConversationMessage.role == ConversationRole.ASSISTANT.value,
                        ConversationMessage.type == ConversationMessageType.CONFIRMATION.value,
                    )
                    .order_by(ConversationMessage.id.desc())
                    .limit(1)
                )
                metadata = confirmation.metadata_json if confirmation else {}
                if isinstance(metadata, dict) and metadata.get("code") == "NEEDS_VARIANT_CONFIRMATION":
                    candidates = metadata.get("candidates")
            allowed = isinstance(candidates, list) and any(
                isinstance(item, dict) and _candidate_variant_id(item) == variant_id
                for item in candidates
            ) if variant else False
            if not variant or not variant.is_active or not allowed:
                raise BusinessError("INVALID_VARIANT_SELECTION", "所选 SKU 不在当前对话候选范围内。", 400)
            draft["product_variant_id"] = variant.id
            draft["variant_candidates"] = []
            session.draft_json = draft
            return self._create_order_from_draft(session, draft, variant)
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

    def _resolve_or_request_variant(self, session: ConversationSession, draft: dict[str, Any]) -> ProductVariant | None:
        requested_id = draft.get("product_variant_id")
        if requested_id:
            variant = self.db.get(ProductVariant, int(requested_id))
            if variant and variant.is_active:
                return variant
            raise BusinessError("VARIANT_NOT_FOUND", "指定的闲鱼 SKU 不存在或已停用。", 404)
        ranked = self._variant_candidates(draft)
        if len(ranked) == 1 and ranked[0]["score"] >= 2:
            variant = self.db.get(ProductVariant, int(ranked[0]["variant_id"]))
            draft["product_variant_id"] = variant.id
            session.draft_json = dict(draft)
            return variant
        draft["variant_candidates"] = ranked[:8]
        draft["pending_fields"] = ["product_variant_id"]
        session.draft_json = dict(draft)
        self._assistant(
            session.id,
            "我无法唯一确定这笔闲鱼订单对应哪个 SKU，请选择你售出的商品。",
            ConversationMessageType.CONFIRMATION.value,
            {"code": "NEEDS_VARIANT_CONFIRMATION", "candidates": draft["variant_candidates"], "draft": _public_draft(draft)},
        )
        return None

    def _variant_candidates(self, draft: dict[str, Any]) -> list[dict[str, Any]]:
        text = " ".join(str(draft.get(key) or "") for key in ("meal_query", "main", "side", "drink"))
        normalized = _normalize(text)
        ranked: list[dict[str, Any]] = []
        for variant in self.db.scalars(select(ProductVariant).where(ProductVariant.is_active.is_(True))).all():
            product = self.db.get(SaleProduct, variant.sale_product_id)
            hints = list(variant.match_hints or []) + [
                variant.display_name,
                variant.main_product_name,
                variant.side_product_name,
                variant.drink_product_name,
            ]
            score = sum(1 for hint in hints if hint and _normalize(hint) in normalized)
            if score:
                ranked.append({
                    "variant_id": variant.id,
                    "variant_code": variant.variant_code,
                    "display_name": variant.display_name,
                    "sale_product": product.name if product else "",
                    "score": score,
                })
        ranked.sort(key=lambda item: (-item["score"], item["variant_id"]))
        if ranked and (len(ranked) == 1 or ranked[0]["score"] > ranked[1]["score"]):
            return [ranked[0]]
        return ranked

    def _create_order_from_draft(self, session: ConversationSession, draft: dict[str, Any], variant: ProductVariant) -> dict[str, Any]:
        if missing := missing_fields(text_fields=draft):
            raise BusinessError("DRAFT_FIELD_MISSING", "对话草稿仍缺少必要字段。", 409)
        order_service = AgentOrderService(self.db, self.client)
        try:
            order = order_service.create_agent_order(
                str(draft["xianyu_order_no"]),
                int(draft["xianyu_sale_price"]),
                draft_to_raw_request(draft),
                variant.id,
                parsed_intent=draft_intent(draft),
            )
        except IntegrityError as error:
            self.db.rollback()
            raise BusinessError("DUPLICATE_XIANYU_ORDER", "该闲鱼订单号已经存在。", 409) from error
        session.active_order_id = order.id
        session.updated_at = utcnow()
        run = self._create_run(session.id, order.id)
        self._assistant(
            session.id,
            "信息已齐，正在继续处理这笔订单。",
            ConversationMessageType.STATUS.value,
            {"run_id": run.id, "order_id": order.id, "draft": _public_draft(draft)},
        )
        self.db.commit()
        if self.run_manager:
            self.run_manager.start(run.id, "run", {"order_id": order.id})
        return {"conversation": self.payload(self.get_session(session.id)), "run": run_payload(run)}

    def _assistant(self, conversation_id: int, content: str, message_type: str, metadata: dict[str, Any]) -> None:
        self.db.add(ConversationMessage(
            conversation_id=conversation_id,
            role=ConversationRole.ASSISTANT.value,
            type=message_type,
            content=content,
            metadata_json=metadata,
        ))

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
            "draft": session.draft_json or {},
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


def _normalize(value: str) -> str:
    return re.sub(r"[\s\-+，,。:：]", "", value).lower()


def _field_label(field: str) -> str:
    return {
        "xianyu_order_no": "闲鱼订单号",
        "xianyu_sale_price": "成交价",
        "city": "城市",
        "store_query": "门店",
        "meal_query": "套餐",
        "main": "主食",
        "side": "小食",
        "drink": "饮料",
        "takeaway_type": "取餐方式",
        "product_variant_id": "闲鱼 SKU",
    }.get(field, field)


def _public_draft(draft: dict[str, Any]) -> dict[str, Any]:
    allowed = set(DRAFT_REQUIRED_FIELDS) | {"customizations", "parse_mode", "pending_fields", "warnings", "product_variant_id", "variant_candidates"}
    return {key: value for key, value in draft.items() if key in allowed}


def _candidate_variant_id(candidate: dict[str, Any]) -> int | None:
    try:
        return int(candidate.get("variant_id"))
    except (TypeError, ValueError):
        return None


def json_ready(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    return value
