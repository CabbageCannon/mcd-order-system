from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.errors import BusinessError
from app.models import AgentStatus, BusinessOrder, OrderEvent, OrderStatus, ProductVariant, SaleProduct
from app.providers.catalog import CatalogProvider
from app.providers.restaurant import RestaurantProvider


def utcnow() -> datetime:
    return datetime.now(UTC)


def product_snapshot(product: SaleProduct, variant: ProductVariant) -> dict[str, Any]:
    return {
        "sale_product_code": product.code,
        "sale_product_name": product.name,
        "variant_code": variant.variant_code,
        "display_name": variant.display_name,
        "main_product": {"code": variant.main_product_code, "name": variant.main_product_name},
        "side_product": {"code": variant.side_product_code, "name": variant.side_product_name},
        "drink_product": {"code": variant.drink_product_code, "name": variant.drink_product_name},
        "size": {"code": variant.size_code, "name": variant.size_name},
    }


class OrderService:
    def __init__(self, db: Session, restaurants: RestaurantProvider, catalog: CatalogProvider) -> None:
        self.db, self.restaurants, self.catalog = db, restaurants, catalog

    def _get_order(self, order_id: int) -> BusinessOrder:
        order = self.db.scalar(select(BusinessOrder).where(BusinessOrder.id == order_id))
        if not order:
            raise BusinessError("ORDER_NOT_FOUND", "订单不存在。", 404)
        return order

    def get_public_order(self, token: str) -> BusinessOrder:
        order = self.db.scalar(select(BusinessOrder).where(BusinessOrder.public_token == token))
        if not order:
            raise BusinessError("ORDER_NOT_FOUND", "订单不存在或链接无效。", 404)
        return order

    def get_admin_order(self, order_id: int) -> BusinessOrder:
        return self._get_order(order_id)

    def _get_variant(self, order: BusinessOrder) -> ProductVariant:
        variant = self.db.scalar(select(ProductVariant).where(ProductVariant.id == order.product_variant_id))
        if not variant:
            raise BusinessError("VARIANT_NOT_FOUND", "订单绑定的商品不存在。", 409)
        return variant

    @staticmethod
    def _event(
        order_id: int, event_type: str, operator_type: str, old_status: str | None = None,
        new_status: str | None = None, operator_id: str | None = None, message: str = "", metadata: dict[str, Any] | None = None,
    ) -> OrderEvent:
        return OrderEvent(
            order_id=order_id, event_type=event_type, old_status=old_status, new_status=new_status,
            operator_type=operator_type, operator_id=operator_id, message=message, metadata_json=metadata or {},
        )

    def create_order(self, xianyu_order_no: str, product_variant_id: int, customer_note: str, operator_id: str) -> BusinessOrder:
        variant = self.db.scalar(select(ProductVariant).where(ProductVariant.id == product_variant_id))
        if not variant or not variant.is_active:
            raise BusinessError("VARIANT_NOT_FOUND", "商品套餐不存在或已停用。", 404)
        product = self.db.scalar(select(SaleProduct).where(SaleProduct.id == variant.sale_product_id))
        if not product or not product.is_active:
            raise BusinessError("PRODUCT_NOT_ACTIVE", "所属销售商品已停用。", 409)
        order = BusinessOrder(
            public_token=secrets.token_urlsafe(32), xianyu_order_no=xianyu_order_no,
            sale_product_id=product.id, product_variant_id=variant.id,
            sale_price_snapshot=product.sale_price, expected_cost_snapshot=variant.expected_cost,
            max_fulfillment_cost_snapshot=variant.max_fulfillment_cost,
            product_snapshot=product_snapshot(product, variant), customer_note=customer_note,
        )
        self.db.add(order)
        self.db.flush()
        self.db.add(self._event(order.id, "ORDER_CREATED", "admin", None, OrderStatus.CREATED.value, operator_id, "管理员创建业务订单。"))
        try:
            self.db.commit()
        except IntegrityError as error:
            self.db.rollback()
            raise BusinessError("DUPLICATE_XIANYU_ORDER", "该闲鱼订单号已经创建过业务订单。", 409) from error
        self.db.refresh(order)
        return order

    async def availability(self, token: str, store_code: str) -> dict[str, Any]:
        order = self.get_public_order(token)
        variant = self._get_variant(order)
        result = await self.catalog.check_variant_availability(store_code, variant)
        return {"store_code": store_code, "status": result.status, "fulfillable": result.fulfillable, "message": result.message, "missing_items": result.missing_items}

    async def customizations(self, token: str, store_code: str) -> list[dict]:
        order = self.get_public_order(token)
        variant = self._get_variant(order)
        result = await self.catalog.check_variant_availability(store_code, variant)
        if not result.fulfillable:
            raise BusinessError(result.status, result.message, 409)
        return await self.catalog.get_customizations(store_code, variant)

    async def submit_order(self, token: str, store_code: str, selections: dict[str, Any], customer_note: str) -> BusinessOrder:
        order = self.get_public_order(token)
        if order.status != OrderStatus.CREATED.value:
            raise BusinessError("ORDER_ALREADY_SUBMITTED", "订单已经提交，不能重复提交。", 409)
        variant = self._get_variant(order)
        result = await self.catalog.check_variant_availability(store_code, variant)
        if not result.fulfillable:
            code = "VARIANT_NO_LONGER_AVAILABLE" if result.status != "STORE_NOT_FOUND" else "STORE_NOT_FOUND"
            raise BusinessError(code, "当前餐厅的商品状态已经发生变化，请重新选择餐厅。", 409)
        customization_snapshot = await self.catalog.validate_customizations(store_code, variant, selections)
        restaurant = await self.restaurants.get_restaurant(store_code)
        if restaurant is None:
            raise BusinessError("STORE_NOT_FOUND", "门店不存在。", 404)
        now = utcnow()
        guarded_update = self.db.execute(
            update(BusinessOrder)
            .where(BusinessOrder.id == order.id, BusinessOrder.status == OrderStatus.CREATED.value)
            .values(
                status=OrderStatus.SUBMITTED.value, store_code=store_code, store_snapshot=restaurant,
                customization_snapshot=customization_snapshot, customer_note=customer_note, submitted_at=now, updated_at=now,
            )
        )
        if guarded_update.rowcount != 1:
            self.db.rollback()
            raise BusinessError("ORDER_ALREADY_SUBMITTED", "订单已经提交，不能重复提交。", 409)
        self.db.add(self._event(
            order.id, "CUSTOMER_SUBMITTED", "customer", OrderStatus.CREATED.value, OrderStatus.SUBMITTED.value,
            message="客户提交门店与个性化要求。", metadata={"store_code": store_code, "customizations": customization_snapshot},
        ))
        try:
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return self._get_order(order.id)

    def _transition(self, order: BusinessOrder, expected: set[str], new_status: OrderStatus, event_type: str, operator_id: str, message: str, values: dict[str, Any] | None = None) -> BusinessOrder:
        if order.status not in expected:
            raise BusinessError("INVALID_STATE_TRANSITION", f"订单当前为 {order.status}，不能执行该操作。", 409)
        old = order.status
        payload: dict[str, Any] = {"status": new_status.value, "updated_at": utcnow()}
        payload.update(values or {})
        result = self.db.execute(update(BusinessOrder).where(BusinessOrder.id == order.id, BusinessOrder.status == old).values(**payload))
        if result.rowcount != 1:
            self.db.rollback()
            raise BusinessError("INVALID_STATE_TRANSITION", "订单状态已变更，请刷新后重试。", 409)
        event_metadata = {
            key: value.isoformat() if isinstance(value, datetime) else value
            for key, value in (values or {}).items()
        }
        self.db.add(self._event(order.id, event_type, "admin", old, new_status.value, operator_id, message, event_metadata))
        try:
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return self._get_order(order.id)

    def start_processing(self, order_id: int, operator_id: str) -> BusinessOrder:
        order = self._get_order(order_id)
        return self._transition(order, {OrderStatus.SUBMITTED.value}, OrderStatus.PROCESSING, "ADMIN_STARTED_PROCESSING", operator_id, "管理员开始人工履约。", {"processing_at": utcnow()})

    def fulfill_order(self, order_id: int, mcd_order_no: str, pickup_code: str, actual_cost: int, admin_note: str, confirmed: bool, operator_id: str) -> BusinessOrder:
        order = self._get_order(order_id)
        if actual_cost > order.max_fulfillment_cost_snapshot and not confirmed:
            raise BusinessError("FULFILLMENT_COST_EXCEEDED", "实际成本超过最大履约成本，请明确确认后继续。", 409)
        return self._transition(
            order, {OrderStatus.PROCESSING.value}, OrderStatus.FULFILLED, "ORDER_FULFILLED", operator_id, "管理员已填写取餐信息并完成订单。",
            {"mcd_order_no": mcd_order_no, "pickup_code": pickup_code, "actual_cost": actual_cost, "profit": order.sale_price_snapshot - actual_cost, "admin_note": admin_note, "fulfilled_at": utcnow()},
        )

    def cancel_order(self, order_id: int, operator_id: str) -> BusinessOrder:
        order = self._get_order(order_id)
        return self._transition(order, {OrderStatus.CREATED.value, OrderStatus.SUBMITTED.value}, OrderStatus.CANCELLED, "ORDER_CANCELLED", operator_id, "管理员取消订单。", {"cancelled_at": utcnow()})

    def request_refund(self, order_id: int, reason: str, confirm_fulfilled_refund: bool, operator_id: str) -> BusinessOrder:
        order = self._get_order(order_id)
        if order.status == OrderStatus.FULFILLED.value and not confirm_fulfilled_refund:
            raise BusinessError("FULFILLED_REFUND_REQUIRES_CONFIRMATION", "已完成订单退款需管理员额外确认。", 409)
        return self._transition(
            order, {OrderStatus.CREATED.value, OrderStatus.SUBMITTED.value, OrderStatus.FULFILLED.value},
            OrderStatus.REFUND_REQUESTED, "REFUND_REQUESTED", operator_id, reason or "管理员发起退款请求。",
        )

    def complete_refund(self, order_id: int, admin_note: str, manual_confirm: bool, operator_id: str) -> BusinessOrder:
        if not manual_confirm:
            raise BusinessError("REFUND_REQUIRES_CONFIRMATION", "请勾选人工确认后才能完成退款。", 409)
        order = self._get_order(order_id)
        return self._transition(order, {OrderStatus.REFUND_REQUESTED.value}, OrderStatus.REFUNDED, "ORDER_REFUNDED", operator_id, "管理员人工确认退款完成。", {"admin_note": admin_note})

    def dashboard(self) -> dict[str, int]:
        today = datetime.now(UTC).date()
        orders = self.db.scalars(select(BusinessOrder)).all()
        today_orders = [item for item in orders if item.created_at.date() == today]
        fulfilled_today = [item for item in today_orders if item.status == OrderStatus.FULFILLED.value]
        fulfilled_all = [item for item in orders if item.status == OrderStatus.FULFILLED.value]
        agent_orders = [item for item in orders if item.agent_status != AgentStatus.LEGACY.value]
        agent_today = [item for item in agent_orders if item.created_at.date() == today]
        agent_created = [item for item in agent_orders if item.mcd_order_id]
        agent_paid_or_done = [item for item in agent_orders if item.agent_status in {AgentStatus.PAID.value, AgentStatus.FULFILLED.value}]
        agent_waiting_payment = [item for item in agent_orders if item.agent_status == AgentStatus.AWAITING_PAYMENT.value]
        return {
            "today_orders": len(today_orders), "today_fulfilled": len(fulfilled_today),
            "pending_customer": sum(item.status == OrderStatus.CREATED.value for item in orders),
            "pending_fulfillment": sum(item.status == OrderStatus.SUBMITTED.value for item in orders),
            "processing": sum(item.status == OrderStatus.PROCESSING.value for item in orders),
            "refund_related": sum(item.status in {OrderStatus.REFUND_REQUESTED.value, OrderStatus.REFUNDED.value} for item in orders),
            "today_sales": sum(item.sale_price_snapshot for item in today_orders),
            "today_cost": sum(item.actual_cost or 0 for item in fulfilled_today),
            "today_profit": sum(item.profit or 0 for item in fulfilled_today),
            "total_profit": sum(item.profit or 0 for item in fulfilled_all),
            "today_agent_orders": len(agent_today),
            "mcd_orders_created": len(agent_created),
            "agent_paid_or_fulfilled": len(agent_paid_or_done),
            "agent_awaiting_payment": len(agent_waiting_payment),
            "today_xianyu_sales": sum(item.xianyu_sale_price or 0 for item in agent_today),
            "today_mcd_cost": sum(item.mcd_calculated_price or 0 for item in agent_today),
            "today_agent_profit": sum(item.expected_profit or 0 for item in agent_today),
        }
