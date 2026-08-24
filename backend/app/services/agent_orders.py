from __future__ import annotations

import re
import secrets
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings, settings
from app.core.errors import BusinessError
from app.integrations.llm import FACT_KEYS, IntentParserProtocol, build_intent_parser
from app.integrations.mcd_mcp.errors import McpCreateUnknownResultError, McpError
from app.integrations.mcd_mcp.normalizers import (
    BenefitEvidence, build_benefit_evidence, items_snapshot_hash, menu_product_candidates, normalize_created_order,
    normalize_price_quote, normalize_provider_order, pickup_take_way_code, walk_records,
    provider_product_code, provider_record_code, provider_record_name, provider_store_code, selected_with_order,
)
from app.integrations.mcd_mcp.schemas import McdOrderContext, McpClientProtocol
from app.integrations.mcd_mcp.tools import McpToolAdapter
from app.models import AgentStatus, BusinessOrder, OrderEvent, ProductVariant, SaleProduct
from app.services.meal_matcher import MealCandidateMatcher, MealMatchResult
from app.services.configuration_matcher import ConfigurationMatchResult, RoundChoiceMatcher, meal_detail_summary
from app.services.orders import product_snapshot
from app.services.store_matcher import StoreCandidateMatcher


def utcnow() -> datetime:
    return datetime.now(UTC)


def _normalized(value: str) -> str:
    return re.sub(r"[\s\-+，,。:：]", "", value).lower()


def _candidate_id(candidate: dict[str, Any]) -> str:
    if value := provider_record_code(candidate):
        return value
    raise BusinessError("MCP_SCHEMA_CHANGED", "MCP 候选结果未返回稳定标识。", 502)


def _candidate_name(candidate: dict[str, Any]) -> str:
    return provider_record_name(candidate) or _candidate_id(candidate)


def _records(payload: dict[str, Any], keys: tuple[str, ...]) -> list[dict[str, Any]]:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        if isinstance(value, dict):
            nested = _records(value, keys)
            if nested:
                return nested
    return []


def _cent_value(payload: dict[str, Any]) -> int:
    return normalize_price_quote(payload).final_price_cents


def _value(payload: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = payload.get(key)
        if value is not None:
            return str(value)
    return None


class AgentOrderService:
    def __init__(
        self,
        db: Session,
        client: McpClientProtocol,
        parser: IntentParserProtocol | None = None,
        config: Settings = settings,
        meal_matcher: MealCandidateMatcher | None = None,
        configuration_matcher: RoundChoiceMatcher | None = None,
        store_matcher: StoreCandidateMatcher | None = None,
        event_sink: Any | None = None,
    ) -> None:
        self.db = db
        self.client = client
        self.tools = McpToolAdapter(client)
        self.parser = parser or build_intent_parser(config)
        self.config = config
        self.meal_matcher = meal_matcher or MealCandidateMatcher(config)
        self.configuration_matcher = configuration_matcher or RoundChoiceMatcher(config)
        self.store_matcher = store_matcher or StoreCandidateMatcher(config)
        self.event_sink = event_sink

    def _order(self, order_id: int) -> BusinessOrder:
        order = self.db.get(BusinessOrder, order_id)
        if not order:
            raise BusinessError("ORDER_NOT_FOUND", "订单不存在。", 404)
        return order

    def _event(self, order: BusinessOrder, event_type: str, old: str | None, new: str | None, message: str, metadata: dict[str, Any] | None = None) -> None:
        self.db.add(OrderEvent(order_id=order.id, event_type=event_type, old_status=old, new_status=new, operator_type="admin", operator_id="admin", message=message, metadata_json=metadata or {}))

    def _set(self, order: BusinessOrder, status: AgentStatus, event_type: str, message: str, *, fields: dict[str, Any] | None = None, metadata: dict[str, Any] | None = None) -> BusinessOrder:
        old = order.agent_status
        for field, value in (fields or {}).items():
            setattr(order, field, value)
        order.agent_status = status.value
        trace = list(order.agent_trace or [])
        trace_item: dict[str, Any] = {"at": utcnow().isoformat(), "event": event_type, "message": message}
        if metadata and isinstance(metadata.get("capability"), str):
            trace_item["capability"] = metadata["capability"]
        trace.append(trace_item)
        order.agent_trace = trace
        self._event(order, event_type, old, status.value, message, metadata)
        if self.event_sink:
            self.event_sink.emit_state_change(order, event_type, message, metadata)
        self.db.commit()
        self.db.refresh(order)
        return order

    def _error(self, order: BusinessOrder, code: str, message: str, *, metadata: dict[str, Any] | None = None) -> None:
        if order.agent_status != AgentStatus.ERROR.value:
            self._set(order, AgentStatus.ERROR, "AGENT_ERROR", message, metadata={"code": code, **(metadata or {})})

    async def _call_tool(self, order: BusinessOrder, capability: str, context: McdOrderContext) -> dict[str, Any]:
        """Make an auditable MCP call with separate pre-create/query limits."""
        resolution_capabilities = {"search_stores", "get_menu", "get_meal_detail", "calculate_price", "create_order"}
        if capability in resolution_capabilities:
            steps = sum(
                1 for item in (order.agent_trace or [])
                if item.get("event") == "MCP_TOOL_CALLED" and item.get("capability") in resolution_capabilities
            )
            if steps >= self.config.max_agent_steps:
                raise BusinessError("AGENT_STEP_LIMIT", f"单笔订单最多允许 {self.config.max_agent_steps} 次解析/建单 MCP 调用。", 409)
        elif capability == "query_order":
            attempts = sum(
                1 for item in (order.agent_trace or [])
                if item.get("event") == "MCP_TOOL_CALLED" and item.get("capability") == "query_order"
            )
            if attempts >= self.config.max_order_status_query_attempts:
                raise BusinessError("ORDER_STATUS_QUERY_LIMIT", f"单笔订单最多允许 {self.config.max_order_status_query_attempts} 次状态查询。", 429)
        current_status = AgentStatus(order.agent_status)
        step = sum(1 for item in (order.agent_trace or []) if item.get("event") == "MCP_TOOL_CALLED") + 1
        self._set(order, current_status, "MCP_TOOL_CALLED", f"调用 MCP 能力：{capability}。", metadata={"capability": capability, "step": step})
        provider_tool = self.tools.expected_tool_name(capability)
        event = self.event_sink.emit_tool_started(order.id, capability, provider_tool) if self.event_sink else None
        try:
            result = await self.tools.call(capability, context)
        except Exception as error:
            if self.event_sink and event is not None:
                self.event_sink.complete_tool(event, success=False, message=f"{provider_tool} 调用失败。", metadata={"error": type(error).__name__})
            raise
        if self.event_sink and event is not None:
            self.event_sink.complete_tool(event, success=True, message=f"{provider_tool} 调用完成。", metadata={"capability": capability})
        return result

    @staticmethod
    def _store_context(intent: dict[str, Any], store: dict[str, Any]) -> McdOrderContext:
        store_code = provider_store_code(store)
        if not store_code:
            raise BusinessError("MCP_SCHEMA_CHANGED", "MCP 门店结果未返回 storeCode/storeId。", 502)
        return McdOrderContext(
            city=str(intent.get("city") or "") or None,
            store_query=str(intent.get("store_query") or "") or None,
            meal_query=str(intent.get("meal_query") or "") or None,
            store_code=store_code,
            store_name=_candidate_name(store),
            order_type=1,
            be_type=1,
            search_type=2,
            reservation_date=_value(store, "reservationDate", "reservation_date"),
        )

    def _expected_benefit(self, order: BusinessOrder) -> str:
        product = self.db.get(SaleProduct, order.sale_product_id)
        return (product.benefit_type if product else "").strip().upper()

    def _benefit_guard(self, order: BusinessOrder, evidence: BenefitEvidence) -> None:
        """Block only after distinguishing incompatible evidence from no evidence."""
        if evidence.expected not in {"MCGOLD", "BREAKFAST_CARD"} or evidence.status in {"CONFIRMED", "NOT_REQUIRED"}:
            return
        if evidence.status == "UNKNOWN":
            raise BusinessError(
                "BENEFIT_UNCONFIRMED",
                f"当前 MCP 菜单和报价未提供足够字段确认 {evidence.expected} 权益是否已应用，系统已暂停创建订单。",
                409,
            )
        raise BusinessError(
            "BENEFIT_NOT_APPLIED",
            f"本地 SKU 要求的 {evidence.expected} 权益未在当前 MCP 菜单/报价中确认，已阻止创建订单。",
            409,
        )

    def _match_variant(self, raw_request: str, requested_variant_id: int | None) -> ProductVariant:
        if requested_variant_id:
            variant = self.db.get(ProductVariant, requested_variant_id)
            if variant and variant.is_active:
                return variant
            raise BusinessError("VARIANT_NOT_FOUND", "指定的闲鱼 SKU 不存在或已停用。", 404)
        text = _normalized(raw_request)
        ranked: list[tuple[int, ProductVariant]] = []
        for variant in self.db.scalars(select(ProductVariant).where(ProductVariant.is_active.is_(True))).all():
            hints = list(variant.match_hints or []) + [variant.main_product_name, variant.side_product_name, variant.drink_product_name]
            score = sum(1 for hint in hints if hint and _normalized(hint) in text)
            ranked.append((score, variant))
        ranked.sort(key=lambda item: item[0], reverse=True)
        if not ranked or ranked[0][0] < 2 or (len(ranked) > 1 and ranked[0][0] == ranked[1][0]):
            raise BusinessError("VARIANT_NEEDS_CONFIRMATION", "无法唯一匹配闲鱼 SKU，请在后台选择精确套餐后重试。", 409)
        return ranked[0][1]

    def create_agent_order(self, xianyu_order_no: str, xianyu_sale_price: int, raw_request: str, product_variant_id: int | None, parsed_intent: dict[str, Any] | None = None) -> BusinessOrder:
        variant = self._match_variant(raw_request, product_variant_id)
        product = self.db.get(SaleProduct, variant.sale_product_id)
        if not product or not product.is_active:
            raise BusinessError("PRODUCT_NOT_ACTIVE", "关联的销售商品不存在或已停用。", 409)
        order = BusinessOrder(
            public_token=secrets.token_urlsafe(32), xianyu_order_no=xianyu_order_no, sale_product_id=product.id, product_variant_id=variant.id,
            sale_price_snapshot=xianyu_sale_price, expected_cost_snapshot=variant.expected_cost, max_fulfillment_cost_snapshot=variant.max_fulfillment_cost,
            product_snapshot=product_snapshot(product, variant), raw_customer_request=raw_request, xianyu_sale_price=xianyu_sale_price,
            parsed_customer_request=parsed_intent,
            agent_status=AgentStatus.RECEIVED.value, agent_trace=[],
        )
        self.db.add(order)
        try:
            self.db.flush()
            self._event(order, "ORDER_CREATED", None, AgentStatus.RECEIVED.value, "创建卖家侧 Agent 订单。")
            self.db.commit()
        except IntegrityError as error:
            self.db.rollback()
            raise BusinessError("DUPLICATE_XIANYU_ORDER", "该闲鱼订单号已经存在。", 409) from error
        self.db.refresh(order)
        return order

    async def run(self, order_id: int) -> BusinessOrder:
        order = self._order(order_id)
        if order.agent_status not in {AgentStatus.RECEIVED.value, AgentStatus.RESOLVING_STORE.value, AgentStatus.RESOLVING_MEAL.value, AgentStatus.RESOLVING_CONFIGURATION.value, AgentStatus.CALCULATING_PRICE.value}:
            raise BusinessError("INVALID_AGENT_STATE", f"订单当前为 {order.agent_status}，不能继续处理。", 409)
        try:
            parse_event = None
            if self.event_sink and not order.parsed_customer_request:
                parse_event = self.event_sink.emit(
                    "LLM_PARSE_STARTED",
                    "正在理解订单需求。",
                    order_id=order.id,
                    started_at=utcnow(),
                    commit=True,
                )
            intent = order.parsed_customer_request or await self.parser.parse(order.raw_customer_request)
            if self.event_sink and parse_event is not None:
                self.event_sink.complete_event(parse_event, "LLM_PARSE_COMPLETED", "已解析订单需求。")
            if FACT_KEYS.intersection(intent):
                raise BusinessError("LLM_FACT_INJECTION", "意图解析包含 ProductCode、价格或门店 ID 等 MCP 事实字段。", 400)
            if not intent.get("store_query"):
                raise BusinessError("STORE_QUERY_REQUIRED", "客户需求中缺少可查询的门店信息。")
            if not intent.get("meal_query"):
                raise BusinessError("MEAL_QUERY_REQUIRED", "客户需求中缺少可查询的套餐信息。")
            if not order.parsed_customer_request:
                order = self._set(order, AgentStatus.RESOLVING_STORE, "AGENT_STARTED", "已解析客户自然语言需求。", fields={"parsed_customer_request": intent})
            search_context = McdOrderContext(
                city=str(intent.get("city") or "") or None,
                store_query=str(intent.get("store_query") or "") or None,
                meal_query=str(intent.get("meal_query") or "") or None,
                order_type=1,
                be_type=1,
                search_type=2,
            )
            if not order.resolved_store or not isinstance(order.resolved_store.get("selected"), dict):
                store_result = await self._call_tool(order, "search_stores", search_context)
                stores = _records(store_result, ("stores", "restaurants", "items", "data"))
                if len(stores) == 1:
                    match = None
                    selected_store = stores[0]
                    match_data = {"decision": "AUTO", "method": "SINGLE", "confidence": 1.0, "margin": 1.0, "query": intent.get("store_query", "")}
                else:
                    match = await self.store_matcher.match(str(intent.get("store_query") or ""), stores)
                    match_data = match.as_dict()
                    selected_store = next((item for item in match.candidate_records if provider_store_code(item) == match.selected_store_code), None) if match.decision == "AUTO" else None
                if self.event_sink:
                    self.event_sink.emit(
                        "STORE_MATCH_COMPLETED",
                        "门店候选匹配已完成。",
                        order_id=order.id,
                        metadata=match_data,
                    )
                if not isinstance(selected_store, dict):
                    return self._set(
                        order,
                        AgentStatus.NEEDS_STORE_CONFIRMATION,
                        "STORE_NEEDS_CONFIRMATION",
                        "门店候选不唯一，请管理员选择。",
                        fields={"resolved_store": {"candidates": stores, "store_match": match_data}},
                    )
                order = self._set(
                    order,
                    AgentStatus.RESOLVING_MEAL,
                    "STORE_RESOLVED",
                    f"已自动确认门店：{_candidate_name(selected_store)}。",
                    fields={"resolved_store": {"selected": selected_store, "candidates": stores, "store_match": match_data}},
                    metadata=match_data,
                )
            store = order.resolved_store["selected"]
            store_context = self._store_context(intent, store)
            if not order.resolved_items or not isinstance(order.resolved_items.get("selected_meal"), dict):
                menu_result = await self._call_tool(order, "get_menu", store_context)
                menu = menu_product_candidates(menu_result)
                match = await self._match_meal_candidates(menu, intent)
                if match.decision == "NONE":
                    raise BusinessError("MEAL_NOT_FOUND", "当前门店菜单没有可确认的套餐候选。", 409)
                fields = {"meal_candidates": match.candidate_records, "meal_match": match.as_dict()}
                if match.decision != "AUTO" or not match.selected_product_code:
                    return self._set(order, AgentStatus.NEEDS_MEAL_CONFIRMATION, "MEAL_NEEDS_CONFIRMATION", "套餐匹配置信度不足，请管理员确认。", fields={"resolved_items": fields})
                selected = next((item for item in match.candidate_records if provider_product_code(item) == match.selected_product_code), None)
                if not selected:
                    raise BusinessError("MCP_SCHEMA_CHANGED", "套餐匹配结果不属于当前 MCP 菜单候选。", 502)
                fields["selected_meal"] = selected
                order = self._set(order, AgentStatus.RESOLVING_CONFIGURATION, "MEAL_RESOLVED", f"已自动确认套餐：{_candidate_name(selected)}。", fields={"resolved_items": fields}, metadata={"method": match.method, "confidence": match.confidence, "margin": match.margin})
            meal = order.resolved_items["selected_meal"]
            return await self._resolve_selected_meal(order, intent, store_context, meal)
        except BusinessError as error:
            current = self._order(order.id)
            self._error(current, error.detail["code"], error.detail["message"], metadata=getattr(error, "debug_metadata", None))
            raise
        except McpError as error:
            self._error(self._order(order.id), error.code, error.message)
            raise BusinessError(error.code, error.message, 502) from error

    async def _match_meal_candidates(self, menu: list[dict[str, Any]], intent: dict[str, Any]) -> MealMatchResult:
        return await self.meal_matcher.match(str(intent.get("meal_query", "")), menu)

    async def _resolve_selected_meal(self, order: BusinessOrder, intent: dict[str, Any], store_context: McdOrderContext, meal: dict[str, Any]) -> BusinessOrder:
        """Resolve one already-confirmed menu meal without revisiting query-meals."""
        product_code = provider_product_code(meal)
        if not product_code:
            raise BusinessError("MCP_SCHEMA_CHANGED", "MCP 菜单候选未返回 productCode。", 502)
        detail_context = store_context.with_updates(product_code=product_code)
        existing_items = order.resolved_items or {}
        detail = existing_items.get("meal_detail")
        if not isinstance(detail, dict):
            detail = await self._call_tool(order, "get_meal_detail", detail_context)
            existing_items = {
                **existing_items,
                "selected_meal": meal,
                "product_code": product_code,
                "meal_detail": detail,
                "meal_detail_summary": meal_detail_summary(detail),
                "takeaway_intent": intent.get("takeaway_type", ""),
            }
            order = self._set(order, AgentStatus.RESOLVING_CONFIGURATION, "MEAL_DETAIL_RECEIVED", "已接收 MCP 套餐详情，开始按 round 校验内部配置。", fields={"resolved_items": existing_items})
        if selected_with_order(detail) and not self.config.allow_with_order_card_purchase:
            raise BusinessError("WITH_ORDER_CARD_PURCHASE_DISABLED", "MCP 返回了随单购权益，但 ALLOW_WITH_ORDER_CARD_PURCHASE=false，系统不会自动购买。", 409)

        matched: ConfigurationMatchResult = await self.configuration_matcher.match(
            detail,
            product_code=product_code,
            intent=intent,
            selections=existing_items.get("configuration_selections") if isinstance(existing_items.get("configuration_selections"), dict) else None,
        )
        if matched.decision == "CONFIRM":
            pending_items = {
                **existing_items,
                "selected_meal": meal,
                "product_code": product_code,
                "meal_detail": detail,
                "meal_detail_summary": meal_detail_summary(detail),
                "configuration_match": matched.configuration_match,
                "configuration_candidates": matched.confirmation_candidates,
            }
            return self._set(
                order,
                AgentStatus.NEEDS_CONFIGURATION_CONFIRMATION,
                "CONFIGURATION_NEEDS_CONFIRMATION",
                "套餐已经确认，但内部 round 选择存在歧义，请管理员确认真实 MCP 选项。",
                fields={"resolved_items": pending_items},
            )

        if not matched.resolved_meal:
            raise BusinessError("MCP_SCHEMA_CHANGED", "套餐配置匹配未返回 MCP-ready items。", 502)
        resolved_meal = matched.resolved_meal
        customizations = [
            {"code": item.code, "name": item.name, "key": item.key, "quantity": item.quantity}
            for item in resolved_meal.modifications
        ]
        mcp_ready_items = resolved_meal.mcp_ready_items()
        snapshot_hash = items_snapshot_hash(mcp_ready_items)
        resolved_items = {
            **existing_items,
            "selected_meal": meal,
            "meal_detail": detail,
            "meal_detail_summary": meal_detail_summary(detail),
            "product_code": product_code,
            "configuration_match": matched.configuration_match,
            "configuration_candidates": [],
            "customizations": customizations,
            "resolved_mcd_items": mcp_ready_items,
            "items_snapshot_hash": snapshot_hash,
            "takeaway_intent": intent.get("takeaway_type", ""),
        }
        order = self._set(order, AgentStatus.CALCULATING_PRICE, "CONFIGURATION_RESOLVED", "套餐组成和个性化要求均已由 MCP round/choice 验证。", fields={"resolved_items": resolved_items})
        price_context = detail_context.with_updates(resolved_mcd_items=mcp_ready_items, customizations=customizations)
        quote = await self._call_tool(order, "calculate_price", price_context)
        normalized_quote = normalize_price_quote(quote)
        take_way_code = pickup_take_way_code(quote, str(intent.get("takeaway_type", "")))
        benefit_evidence = build_benefit_evidence(
            expected=self._expected_benefit(order), selected_meal=meal, quote=normalized_quote,
        )
        price = normalized_quote.final_price_cents
        profit = (order.xianyu_sale_price or 0) - price
        resolved_items["take_way_code"] = take_way_code
        resolved_items["benefit_evidence"] = benefit_evidence.as_dict()
        fields = {
            "price_quote": {
                **normalized_quote.as_dict(),
                "items_snapshot_hash": snapshot_hash,
                "benefit_evidence": benefit_evidence.as_dict(),
            },
            "mcd_calculated_price": price,
            "expected_profit": profit,
            "resolved_items": resolved_items,
        }
        order = self._set(order, AgentStatus.CALCULATING_PRICE, "PRICE_CALCULATED", "MCP calculate-price 已返回真实订单价格。", fields=fields)
        try:
            self._benefit_guard(order, benefit_evidence)
        except BusinessError as error:
            self._set(
                order,
                AgentStatus.CALCULATING_PRICE,
                error.code,
                error.detail["message"],
                metadata=benefit_evidence.as_dict(),
            )
            raise
        benefit_message = (
            f"已通过 MCP {benefit_evidence.source} 确认 {benefit_evidence.expected} 权益。"
            if benefit_evidence.status == "CONFIRMED"
            else "本地 SKU 未要求麦金卡或早餐卡权益。"
        )
        order = self._set(
            order,
            AgentStatus.CALCULATING_PRICE,
            "BENEFIT_VALIDATED",
            benefit_message,
            metadata=benefit_evidence.as_dict(),
        )
        if profit < self.config.min_profit_cents:
            return self._set(order, AgentStatus.PROFIT_GUARD_BLOCKED, "PROFIT_GUARD_BLOCKED", "利润保护触发，已阻止创建订单。", metadata={"min_profit_cents": self.config.min_profit_cents, "expected_profit": profit})
        return self._set(order, AgentStatus.AWAITING_CONFIRMATION, "ORDER_PREVIEW_READY", "价格与权益均已确认，等待管理员确认创建订单。")

    async def select_store(self, order_id: int, candidate_id: str) -> BusinessOrder:
        order = self._order(order_id)
        if order.agent_status != AgentStatus.NEEDS_STORE_CONFIRMATION.value:
            raise BusinessError("INVALID_AGENT_STATE", "当前订单不需要选择门店。", 409)
        candidates = (order.resolved_store or {}).get("candidates", [])
        selected = next((item for item in candidates if isinstance(item, dict) and provider_store_code(item) == candidate_id), None)
        if not selected:
            raise BusinessError("INVALID_STORE_SELECTION", "所选门店不在 MCP 返回的候选范围内。", 400)
        self._set(order, AgentStatus.RESOLVING_MEAL, "STORE_RESOLVED", f"管理员确认门店：{_candidate_name(selected)}。", fields={"resolved_store": {"selected": selected, "candidates": candidates}})
        return await self.run(order_id)

    async def select_meal(self, order_id: int, candidate_id: str) -> BusinessOrder:
        order = self._order(order_id)
        if order.agent_status != AgentStatus.NEEDS_MEAL_CONFIRMATION.value:
            raise BusinessError("INVALID_AGENT_STATE", "当前订单不需要选择套餐。", 409)
        candidates = (order.resolved_items or {}).get("meal_candidates", [])
        selected = next((item for item in candidates if isinstance(item, dict) and provider_product_code(item) == candidate_id), None)
        if not selected:
            raise BusinessError("INVALID_MEAL_SELECTION", "所选套餐不在 MCP 返回的候选范围内。", 400)
        self._set(order, AgentStatus.RESOLVING_CONFIGURATION, "MEAL_RESOLVED", f"管理员确认套餐：{_candidate_name(selected)}。", fields={"resolved_items": {**(order.resolved_items or {}), "selected_meal": selected, "meal_candidates": candidates}})
        return await self.run(order_id)

    async def select_configuration(self, order_id: int, selections: list[dict[str, str]]) -> BusinessOrder:
        """Accept only a round/choice pair frozen from this order's MCP detail."""
        order = self._order(order_id)
        if order.agent_status != AgentStatus.NEEDS_CONFIGURATION_CONFIRMATION.value:
            raise BusinessError("INVALID_AGENT_STATE", "当前订单不需要确认套餐内部配置。", 409)
        resolved_items = order.resolved_items or {}
        pending = resolved_items.get("configuration_candidates")
        if not isinstance(pending, list) or not pending:
            raise BusinessError("MCP_SCHEMA_CHANGED", "订单缺少待确认的套餐 round 候选快照。", 502)
        accepted: dict[str, dict[str, str]] = {}
        for selection in selections:
            if not isinstance(selection, dict):
                raise BusinessError("INVALID_CONFIGURATION_SELECTION", "配置确认必须是对象列表。", 400)
            request_key = selection.get("request_key")
            round_id = selection.get("round_id")
            product_code = selection.get("product_code")
            if not all(isinstance(value, str) and value for value in (request_key, round_id, product_code)):
                raise BusinessError("INVALID_CONFIGURATION_SELECTION", "配置确认缺少 request_key、round_id 或 product_code。", 400)
            if request_key in accepted:
                raise BusinessError("INVALID_CONFIGURATION_SELECTION", "同一个配置请求不能重复选择。", 400)
            snapshot = next((item for item in pending if isinstance(item, dict) and item.get("request_key") == request_key), None)
            candidates = snapshot.get("candidates") if isinstance(snapshot, dict) else None
            is_valid = isinstance(candidates, list) and any(
                isinstance(candidate, dict)
                and str(candidate.get("round_id")) == round_id
                and str(candidate.get("product_code")) == product_code
                for candidate in candidates
            )
            if not is_valid:
                raise BusinessError("INVALID_CONFIGURATION_SELECTION", "所选 round/productCode 不属于此前 query-meal-detail 的合法候选。", 400)
            accepted[request_key] = {"round_id": round_id, "product_code": product_code}
        if not accepted:
            raise BusinessError("INVALID_CONFIGURATION_SELECTION", "至少选择一项套餐内部配置。", 400)
        existing = resolved_items.get("configuration_selections")
        persisted = dict(existing) if isinstance(existing, dict) else {}
        persisted.update(accepted)
        self._set(
            order,
            AgentStatus.RESOLVING_CONFIGURATION,
            "CONFIGURATION_SELECTION_RESOLVED",
            "管理员确认了套餐内部 round 选项；将复用当前 meal-detail 快照继续处理。",
            fields={"resolved_items": {**resolved_items, "configuration_selections": persisted}},
            metadata={"request_keys": sorted(accepted)},
        )
        # This continues from the persisted detail.  It never calls
        # query-meals or MealCandidateMatcher again.
        return await self.run(order_id)

    def override_profit_guard(self, order_id: int, confirmed: bool) -> BusinessOrder:
        order = self._order(order_id)
        if order.agent_status != AgentStatus.PROFIT_GUARD_BLOCKED.value:
            raise BusinessError("INVALID_AGENT_STATE", "当前订单未触发利润保护。", 409)
        if not confirmed:
            raise BusinessError("PROFIT_GUARD_CONFIRMATION_REQUIRED", "请明确确认强制继续。", 409)
        return self._set(order, AgentStatus.AWAITING_CONFIRMATION, "PROFIT_GUARD_OVERRIDDEN", "管理员明确覆盖利润保护，仍需确认创建订单。")

    async def create_order(self, order_id: int, confirmed: bool) -> BusinessOrder:
        order = self._order(order_id)
        if not confirmed:
            raise BusinessError("CREATE_CONFIRMATION_REQUIRED", "必须由管理员确认后才允许创建麦当劳订单。", 409)
        if order.agent_status != AgentStatus.AWAITING_CONFIRMATION.value:
            raise BusinessError("INVALID_AGENT_STATE", "订单未处于人工确认阶段，不能创建。", 409)
        if self.client.is_live and not self.config.allow_live_order_creation:
            raise BusinessError("LIVE_ORDER_CREATION_DISABLED", "ALLOW_LIVE_ORDER_CREATION=false，系统已阻止真实建单。", 403)
        attempt_id = secrets.token_urlsafe(18)
        now = utcnow()
        locked = self.db.execute(update(BusinessOrder).where(BusinessOrder.id == order.id, BusinessOrder.agent_status == AgentStatus.AWAITING_CONFIRMATION.value, BusinessOrder.create_order_requested_at.is_(None)).values(agent_status=AgentStatus.CREATING_ORDER.value, create_order_requested_at=now, creation_attempt_id=attempt_id, updated_at=now))
        if locked.rowcount != 1:
            self.db.rollback()
            raise BusinessError("CREATE_ALREADY_REQUESTED", "该订单已经发起过 create-order，禁止重复创建。", 409)
        self._event(order, "ORDER_CREATE_CONFIRMED", AgentStatus.AWAITING_CONFIRMATION.value, AgentStatus.CREATING_ORDER.value, "管理员确认创建麦当劳订单。")
        self.db.commit()
        self.db.refresh(order)
        resolved = order.resolved_items or {}
        selected_store = (order.resolved_store or {}).get("selected")
        mcp_ready_items = resolved.get("resolved_mcd_items")
        expected_hash = resolved.get("items_snapshot_hash")
        quoted_hash = (order.price_quote or {}).get("items_snapshot_hash")
        if not isinstance(selected_store, dict) or not resolved.get("product_code") or not isinstance(mcp_ready_items, list):
            self._error(order, "ORDER_PREVIEW_MISSING", "订单预览数据缺失。")
            raise BusinessError("ORDER_PREVIEW_MISSING", "订单预览数据缺失，不能创建。", 409)
        if not isinstance(expected_hash, str) or expected_hash != quoted_hash or expected_hash != items_snapshot_hash(mcp_ready_items):
            self._error(order, "ITEMS_SNAPSHOT_MISMATCH", "价格计算与创建订单的 MCP items 快照不一致。")
            raise BusinessError("ITEMS_SNAPSHOT_MISMATCH", "订单 items 已变化，禁止创建。", 409)
        context = self._store_context(order.parsed_customer_request or {}, selected_store).with_updates(
            product_code=str(resolved["product_code"]), resolved_mcd_items=mcp_ready_items,
            customizations=list(resolved.get("customizations", [])), take_way_code=str(resolved.get("take_way_code") or "") or None,
        )
        try:
            created = await self._call_tool(order, "create_order", context)
        except McpCreateUnknownResultError as error:
            self._set(order, AgentStatus.UNKNOWN_CREATE_RESULT, "UNKNOWN_CREATE_RESULT", "create-order 结果未知，系统没有重试。请人工查询历史订单。")
            raise BusinessError(error.code, "create-order 结果未知，禁止自动重试。", 502) from error
        except McpError as error:
            self._error(order, error.code, error.message)
            raise BusinessError(error.code, error.message, 502) from error
        normalized_created = normalize_created_order(created)
        if not normalized_created.order_id:
            self._set(order, AgentStatus.UNKNOWN_CREATE_RESULT, "UNKNOWN_CREATE_RESULT", "create-order 已返回响应但缺少 orderId，禁止重试，请人工查看最近订单。")
            raise BusinessError("CREATE_RESPONSE_MALFORMED", "create-order 响应缺少 orderId，禁止重试。", 502)

        quoted_price = (order.price_quote or {}).get("final_price_cents")
        created_evidence = {
            "total_amount_cents": normalized_created.total_amount_cents,
            "real_total_amount_cents": normalized_created.real_total_amount_cents,
            "discount_amount_cents": normalized_created.discount_amount_cents,
            "product_price_cents": normalized_created.product_price_cents,
            "coupon_names": normalized_created.coupon_names,
        }
        price_quote = {**(order.price_quote or {}), "created_order_evidence": created_evidence}
        fields = {
            "mcd_order_id": normalized_created.order_id,
            "mcd_order_no": normalized_created.order_id,
            "mcd_pay_id": normalized_created.pay_id,
            "mcd_pay_url": normalized_created.pay_h5_url,
            "price_quote": price_quote,
        }
        created_order = self._set(
            order,
            AgentStatus.CREATING_ORDER,
            "MCD_ORDER_CREATED",
            "麦当劳订单已创建，正在校验创建后金额。",
            fields=fields,
            metadata={"mcd_order_id": normalized_created.order_id},
        )
        if not isinstance(quoted_price, int) or normalized_created.real_total_amount_cents is None:
            return self._set(
                created_order,
                AgentStatus.PAYMENT_REVIEW_REQUIRED,
                "CREATED_PRICE_UNCONFIRMED",
                "订单已创建，但无法确认创建后应付金额；请人工检查后再决定是否支付。",
                metadata={"quoted_price_cents": quoted_price, "created_real_total_cents": normalized_created.real_total_amount_cents},
            )
        difference = normalized_created.real_total_amount_cents - quoted_price
        if difference != 0:
            return self._set(
                created_order,
                AgentStatus.PAYMENT_REVIEW_REQUIRED,
                "CREATED_PRICE_MISMATCH",
                "订单已创建，但创建后金额与预报价不一致；系统不建议支付。",
                metadata={"quoted_price_cents": quoted_price, "created_real_total_cents": normalized_created.real_total_amount_cents, "difference_cents": difference},
            )
        if not normalized_created.pay_h5_url:
            return self._set(
                created_order,
                AgentStatus.PAYMENT_REVIEW_REQUIRED,
                "PAYMENT_LINK_RECOVERY_REQUIRED",
                "订单已明确创建且金额一致，但 MCP 未返回支付链接；禁止重复创建，请人工恢复支付链接。",
                metadata={"mcd_order_id": normalized_created.order_id},
            )
        awaiting = self._set(
            created_order,
            AgentStatus.AWAITING_PAYMENT,
            "CREATED_PRICE_VALIDATED",
            "创建后金额与 MCP 预报价一致，等待管理员本人支付。",
            metadata={"quoted_price_cents": quoted_price, "created_real_total_cents": normalized_created.real_total_amount_cents, "difference_cents": 0},
        )
        self._event(awaiting, "PAYMENT_LINK_GENERATED", AgentStatus.AWAITING_PAYMENT.value, AgentStatus.AWAITING_PAYMENT.value, "已生成仅管理员可见的支付链接。")
        self.db.commit()
        return awaiting

    async def query_order(self, order_id: int) -> BusinessOrder:
        order = self._order(order_id)
        if not order.mcd_order_id:
            raise BusinessError("MCD_ORDER_NOT_CREATED", "尚未创建麦当劳订单，不能查询。", 409)
        try:
            selected_store = (order.resolved_store or {}).get("selected")
            if not isinstance(selected_store, dict):
                raise BusinessError("ORDER_PREVIEW_MISSING", "订单缺少 MCP 门店上下文，不能查询。", 409)
            context = self._store_context(order.parsed_customer_request or {}, selected_store).with_updates(order_id=order.mcd_order_id)
            provider = await self._call_tool(order, "query_order", context)
        except McpError as error:
            raise BusinessError(error.code, error.message, 502) from error
        normalized = normalize_provider_order(provider)
        status = self._provider_agent_status(normalized.provider_status_code, normalized.provider_status_label, normalized.pickup_code)
        current_status = AgentStatus(order.agent_status) if order.agent_status in AgentStatus._value2member_map_ else AgentStatus.AWAITING_PAYMENT
        if status is None:
            status = current_status if current_status in {AgentStatus.PAYMENT_REVIEW_REQUIRED, AgentStatus.AWAITING_PAYMENT, AgentStatus.PAID, AgentStatus.PREPARING, AgentStatus.FULFILLED} else AgentStatus.AWAITING_PAYMENT
            provider_status = "UNKNOWN"
        else:
            provider_status = normalized.provider_status_label or normalized.provider_status_code or "UNKNOWN"
        event = "PICKUP_CODE_RECEIVED" if normalized.pickup_code else "ORDER_STATUS_QUERIED"
        return self._set(
            order,
            status,
            event,
            "已从 MCP 查询订单状态。",
            fields={"provider_order_status": provider_status, "provider_raw_status": normalized.as_dict(), "pickup_code": normalized.pickup_code or order.pickup_code},
            metadata={"provider_order_status": provider_status, "provider_status_code": normalized.provider_status_code, "pickup_code_received": bool(normalized.pickup_code)},
        )

    @staticmethod
    def _provider_agent_status(status_code: str | None, status_label: str | None, pickup_code: str | None) -> AgentStatus | None:
        if pickup_code:
            return AgentStatus.FULFILLED
        # Exact observed/provider labels only. Unknown values intentionally do
        # not advance a payment state based on broad substring heuristics.
        if status_code == "10" or status_label == "待支付":
            return AgentStatus.AWAITING_PAYMENT
        if status_label in {"已支付", "支付成功"}:
            return AgentStatus.PAID
        if status_label in {"制作中", "备餐中", "待取餐"}:
            return AgentStatus.PREPARING
        return None

    async def list_recent_provider_orders(self, order_id: int) -> dict[str, Any]:
        """Expose provider history for manual recovery only; it never matches or retries an order."""
        order = self._order(order_id)
        if order.agent_status != AgentStatus.UNKNOWN_CREATE_RESULT.value:
            raise BusinessError("INVALID_AGENT_STATE", "仅 create-order 结果未知的订单可以查看 MCP 最近订单。", 409)
        selected_store = (order.resolved_store or {}).get("selected")
        if not isinstance(selected_store, dict):
            raise BusinessError("ORDER_PREVIEW_MISSING", "订单缺少 MCP 门店上下文。", 409)
        try:
            context = self._store_context(order.parsed_customer_request or {}, selected_store)
            provider_payload = await self._call_tool(order, "list_orders", context)
        except McpError as error:
            raise BusinessError(error.code, error.message, 502) from error
        # Manual recovery only: expose a compact, non-sensitive candidate list
        # and never bind any candidate to this order automatically.
        candidates: list[dict[str, Any]] = []
        seen: set[str] = set()
        for record in walk_records(provider_payload):
            candidate_id = _value(record, "orderId", "order_id")
            if not candidate_id or candidate_id in seen:
                continue
            seen.add(candidate_id)
            try:
                normalized = normalize_provider_order(record)
            except BusinessError:
                continue
            candidates.append({
                "order_id": candidate_id,
                "provider_status": normalized.provider_status_label or normalized.provider_status_code or "UNKNOWN",
                "real_total_amount_cents": normalized.real_total_amount_cents,
                "store": _value(record, "storeName", "store_name"),
                "created_at": _value(record, "createTime", "createdAt", "created_at"),
            })
        return {"orders": candidates}

    def admin_payload(self, order: BusinessOrder, *, include_pay_url: bool = True) -> dict[str, Any]:
        return {
            "id": order.id, "xianyu_order_no": order.xianyu_order_no, "agent_status": order.agent_status,
            "raw_customer_request": order.raw_customer_request, "parsed_customer_request": order.parsed_customer_request,
            "product_snapshot": order.product_snapshot, "resolved_store": order.resolved_store, "resolved_items": order.resolved_items,
            "price_quote": order.price_quote, "xianyu_sale_price": order.xianyu_sale_price,
            "mcd_calculated_price": order.mcd_calculated_price, "expected_profit": order.expected_profit,
            "mcd_order_id": order.mcd_order_id, "mcd_pay_id": order.mcd_pay_id,
            "mcd_pay_url": order.mcd_pay_url if include_pay_url else None, "provider_order_status": order.provider_order_status,
            "provider_raw_status": order.provider_raw_status if include_pay_url else None,
            "pickup_code": order.pickup_code, "agent_trace": order.agent_trace, "creation_attempt_id": order.creation_attempt_id,
            "create_order_requested_at": order.create_order_requested_at, "created_at": order.created_at,
        }
