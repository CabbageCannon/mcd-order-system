from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class OrderStatus(StrEnum):
    CREATED = "CREATED"
    SUBMITTED = "SUBMITTED"
    PROCESSING = "PROCESSING"
    FULFILLED = "FULFILLED"
    CANCELLED = "CANCELLED"
    REFUND_REQUESTED = "REFUND_REQUESTED"
    REFUNDED = "REFUNDED"


class AgentStatus(StrEnum):
    LEGACY = "LEGACY"
    RECEIVED = "RECEIVED"
    RESOLVING_STORE = "RESOLVING_STORE"
    NEEDS_STORE_CONFIRMATION = "NEEDS_STORE_CONFIRMATION"
    RESOLVING_MEAL = "RESOLVING_MEAL"
    NEEDS_MEAL_CONFIRMATION = "NEEDS_MEAL_CONFIRMATION"
    RESOLVING_CONFIGURATION = "RESOLVING_CONFIGURATION"
    NEEDS_CONFIGURATION_CONFIRMATION = "NEEDS_CONFIGURATION_CONFIRMATION"
    CALCULATING_PRICE = "CALCULATING_PRICE"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    PROFIT_GUARD_BLOCKED = "PROFIT_GUARD_BLOCKED"
    CREATING_ORDER = "CREATING_ORDER"
    UNKNOWN_CREATE_RESULT = "UNKNOWN_CREATE_RESULT"
    PAYMENT_REVIEW_REQUIRED = "PAYMENT_REVIEW_REQUIRED"
    AWAITING_PAYMENT = "AWAITING_PAYMENT"
    PAID = "PAID"
    PREPARING = "PREPARING"
    FULFILLED = "FULFILLED"
    ERROR = "ERROR"


class SaleProduct(Base):
    __tablename__ = "sale_products"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text, default="")
    sale_price: Mapped[int] = mapped_column(Integer)
    expected_cost: Mapped[int] = mapped_column(Integer)
    max_fulfillment_cost: Mapped[int] = mapped_column(Integer)
    benefit_type: Mapped[str] = mapped_column(String(64), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    variants: Mapped[list[ProductVariant]] = relationship(back_populates="sale_product")


class ProductVariant(Base):
    __tablename__ = "product_variants"

    id: Mapped[int] = mapped_column(primary_key=True)
    sale_product_id: Mapped[int] = mapped_column(ForeignKey("sale_products.id"), index=True)
    variant_code: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(256))
    main_product_code: Mapped[str] = mapped_column(String(64))
    main_product_name: Mapped[str] = mapped_column(String(128))
    side_product_code: Mapped[str] = mapped_column(String(64))
    side_product_name: Mapped[str] = mapped_column(String(128))
    drink_product_code: Mapped[str] = mapped_column(String(64))
    drink_product_name: Mapped[str] = mapped_column(String(128))
    size_code: Mapped[str] = mapped_column(String(64))
    size_name: Mapped[str] = mapped_column(String(128))
    expected_cost: Mapped[int] = mapped_column(Integer)
    max_fulfillment_cost: Mapped[int] = mapped_column(Integer)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    provider_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    match_hints: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    sale_product: Mapped[SaleProduct] = relationship(back_populates="variants")


class Restaurant(Base):
    __tablename__ = "restaurants"

    id: Mapped[int] = mapped_column(primary_key=True)
    store_code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(128))
    address: Mapped[str] = mapped_column(String(256))
    latitude: Mapped[float] = mapped_column()
    longitude: Mapped[float] = mapped_column()
    is_open: Mapped[bool] = mapped_column(Boolean, default=True)
    business_hours: Mapped[str] = mapped_column(String(128), default="00:00-24:00")
    provider: Mapped[str] = mapped_column(String(32), default="manual")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class StoreVariantAvailability(Base):
    __tablename__ = "store_variant_availability"
    __table_args__ = (UniqueConstraint("store_code", "variant_id", name="uq_store_variant"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    store_code: Mapped[str] = mapped_column(ForeignKey("restaurants.store_code"), index=True)
    variant_id: Mapped[int] = mapped_column(ForeignKey("product_variants.id"), index=True)
    is_available: Mapped[bool] = mapped_column(Boolean, default=True)
    unavailable_reason: Mapped[str] = mapped_column(String(256), default="")
    missing_items: Mapped[list[str]] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class CustomizationGroup(Base):
    __tablename__ = "customization_groups"
    __table_args__ = (UniqueConstraint("store_code", "variant_id", "group_code", name="uq_customization_group"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    store_code: Mapped[str] = mapped_column(ForeignKey("restaurants.store_code"), index=True)
    variant_id: Mapped[int] = mapped_column(ForeignKey("product_variants.id"), index=True)
    group_code: Mapped[str] = mapped_column(String(64))
    group_name: Mapped[str] = mapped_column(String(128))
    selection_type: Mapped[str] = mapped_column(String(16))  # single | multiple
    required: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    options: Mapped[list[CustomizationOption]] = relationship(
        back_populates="group", cascade="all, delete-orphan", order_by="CustomizationOption.id"
    )


class CustomizationOption(Base):
    __tablename__ = "customization_options"
    __table_args__ = (UniqueConstraint("group_id", "code", name="uq_customization_option"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("customization_groups.id"), index=True)
    code: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(128))
    price_delta: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    group: Mapped[CustomizationGroup] = relationship(back_populates="options")


class BusinessOrder(Base):
    __tablename__ = "business_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    public_token: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    xianyu_order_no: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    sale_product_id: Mapped[int] = mapped_column(ForeignKey("sale_products.id"))
    product_variant_id: Mapped[int] = mapped_column(ForeignKey("product_variants.id"))
    sale_price_snapshot: Mapped[int] = mapped_column(Integer)
    expected_cost_snapshot: Mapped[int] = mapped_column(Integer)
    max_fulfillment_cost_snapshot: Mapped[int] = mapped_column(Integer)
    product_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(32), default=OrderStatus.CREATED.value, index=True)
    store_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    store_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    customization_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    mcd_order_no: Mapped[str | None] = mapped_column(String(128), nullable=True)
    pickup_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actual_cost: Mapped[int | None] = mapped_column(Integer, nullable=True)
    profit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    customer_note: Mapped[str] = mapped_column(Text, default="")
    admin_note: Mapped[str] = mapped_column(Text, default="")
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    processing_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    fulfilled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    raw_customer_request: Mapped[str] = mapped_column(Text, default="")
    parsed_customer_request: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    resolved_store: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    resolved_items: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    price_quote: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    xianyu_sale_price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mcd_calculated_price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expected_profit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mcd_order_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    mcd_pay_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    mcd_pay_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider_order_status: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_raw_status: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    agent_status: Mapped[str] = mapped_column(String(64), default=AgentStatus.LEGACY.value, index=True)
    agent_trace: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    create_order_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    creation_attempt_id: Mapped[str | None] = mapped_column(String(128), nullable=True, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    events: Mapped[list[OrderEvent]] = relationship(back_populates="order", cascade="all, delete-orphan")


class OrderEvent(Base):
    __tablename__ = "order_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("business_orders.id"), index=True)
    event_type: Mapped[str] = mapped_column(String(64))
    old_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    new_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    operator_type: Mapped[str] = mapped_column(String(32))
    operator_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    message: Mapped[str] = mapped_column(Text, default="")
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    order: Mapped[BusinessOrder] = relationship(back_populates="events")
