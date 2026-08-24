from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.config import AdminPasswordHashFormatError, settings
from app.core.errors import BusinessError
from app.core.security import create_access_token, require_admin, verify_admin_password
from app.db.session import get_db
from app.models import (
    BusinessOrder, CustomizationGroup, CustomizationOption, ProductVariant, Restaurant, SaleProduct,
    StoreVariantAvailability,
)
from app.providers.catalog import ManualCatalogProvider
from app.providers.restaurant import ManualRestaurantProvider
from app.schemas import (
    AdminOrderCreate, AvailabilityUpsert, CustomizationGroupCreate, CustomizationGroupUpdate,
    CustomizationOptionCreate, CustomizationOptionUpdate, FulfillRequest, LoginRequest, RefundCompleteRequest,
    RefundRequest, RestaurantCreate, RestaurantUpdate, SaleProductCreate, SaleProductUpdate, VariantCreate, VariantUpdate,
)
from app.services.orders import OrderService

router = APIRouter(prefix="/api/admin", tags=["admin"])


def service(db: Session) -> OrderService:
    return OrderService(db, ManualRestaurantProvider(db), ManualCatalogProvider(db))


def product_payload(product: SaleProduct) -> dict[str, Any]:
    return {
        "id": product.id, "code": product.code, "name": product.name, "description": product.description,
        "sale_price": product.sale_price, "expected_cost": product.expected_cost,
        "max_fulfillment_cost": product.max_fulfillment_cost, "benefit_type": product.benefit_type,
        "is_active": product.is_active, "created_at": product.created_at, "updated_at": product.updated_at,
    }


def variant_payload(variant: ProductVariant) -> dict[str, Any]:
    return {
        "id": variant.id, "sale_product_id": variant.sale_product_id, "variant_code": variant.variant_code,
        "display_name": variant.display_name, "main_product_code": variant.main_product_code,
        "main_product_name": variant.main_product_name, "side_product_code": variant.side_product_code,
        "side_product_name": variant.side_product_name, "drink_product_code": variant.drink_product_code,
        "drink_product_name": variant.drink_product_name, "size_code": variant.size_code, "size_name": variant.size_name,
        "expected_cost": variant.expected_cost, "max_fulfillment_cost": variant.max_fulfillment_cost,
        "is_active": variant.is_active, "provider_metadata": variant.provider_metadata,
        "match_hints": variant.match_hints,
        "created_at": variant.created_at, "updated_at": variant.updated_at,
    }


def restaurant_payload(restaurant: Restaurant) -> dict[str, Any]:
    return {
        "store_code": restaurant.store_code, "name": restaurant.name, "address": restaurant.address,
        "latitude": restaurant.latitude, "longitude": restaurant.longitude, "is_open": restaurant.is_open,
        "business_hours": restaurant.business_hours, "provider": restaurant.provider,
    }


def option_payload(option: CustomizationOption) -> dict[str, Any]:
    return {"id": option.id, "code": option.code, "name": option.name, "price_delta": option.price_delta, "is_active": option.is_active}


def group_payload(group: CustomizationGroup) -> dict[str, Any]:
    return {
        "id": group.id, "store_code": group.store_code, "variant_id": group.variant_id, "group_code": group.group_code,
        "group_name": group.group_name, "selection_type": group.selection_type, "required": group.required,
        "is_active": group.is_active, "options": [option_payload(option) for option in group.options],
    }


def order_payload(order: BusinessOrder, include_events: bool = False) -> dict[str, Any]:
    result = {
        "id": order.id, "public_token": order.public_token, "public_url": f"{settings.frontend_url}/order/{order.public_token}",
        "xianyu_order_no": order.xianyu_order_no, "sale_product_id": order.sale_product_id,
        "product_variant_id": order.product_variant_id, "sale_price_snapshot": order.sale_price_snapshot,
        "expected_cost_snapshot": order.expected_cost_snapshot, "max_fulfillment_cost_snapshot": order.max_fulfillment_cost_snapshot,
        "product_snapshot": order.product_snapshot, "status": order.status, "store_code": order.store_code,
        "store_snapshot": order.store_snapshot, "customization_snapshot": order.customization_snapshot,
        "mcd_order_no": order.mcd_order_no, "pickup_code": order.pickup_code, "actual_cost": order.actual_cost,
        "profit": order.profit, "customer_note": order.customer_note, "admin_note": order.admin_note,
        "submitted_at": order.submitted_at, "processing_at": order.processing_at, "fulfilled_at": order.fulfilled_at,
        "cancelled_at": order.cancelled_at, "created_at": order.created_at, "updated_at": order.updated_at,
    }
    if include_events:
        result["events"] = [
            {
                "id": event.id, "event_type": event.event_type, "old_status": event.old_status, "new_status": event.new_status,
                "operator_type": event.operator_type, "operator_id": event.operator_id, "message": event.message,
                "metadata": event.metadata_json, "created_at": event.created_at,
            }
            for event in order.events
        ]
    return result


def commit_or_conflict(db: Session, duplicate_message: str) -> None:
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise BusinessError("DUPLICATE_RECORD", duplicate_message, 409) from error


@router.post("/login")
def login(body: LoginRequest):
    try:
        password_is_valid = verify_admin_password(body.password)
    except AdminPasswordHashFormatError as error:
        raise BusinessError("ADMIN_PASSWORD_HASH_FORMAT_INVALID", "服务器认证配置错误。", 500) from error
    if body.username != settings.admin_username or not password_is_valid:
        raise BusinessError("INVALID_CREDENTIALS", "用户名或密码错误。", 401)
    return {"access_token": create_access_token(body.username), "token_type": "bearer"}


@router.get("/dashboard")
def dashboard(db: Session = Depends(get_db), _: str = Depends(require_admin)):
    return service(db).dashboard()


@router.get("/settings/summary")
def settings_summary(_: str = Depends(require_admin)):
    summary = settings.safe_summary()
    return {
        "mcd_mcp_token_configured": summary["mcd_mcp_token_configured"],
        "llm_provider": settings.llm_provider,
        "llm_model": settings.llm_model if settings.llm_api_key else "",
        "llm_api_key_configured": bool(settings.llm_api_key),
        "jwt_secret_configured": not summary["jwt_secret_using_default"],
        "min_profit_cents": settings.min_profit_cents,
        "allow_live_order_creation": settings.allow_live_order_creation,
        "allow_with_order_card_purchase": settings.allow_with_order_card_purchase,
        "max_agent_steps": settings.max_agent_steps,
        "max_order_status_query_attempts": settings.max_order_status_query_attempts,
    }


@router.get("/orders")
def list_orders(status: str | None = None, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    statement = select(BusinessOrder).order_by(BusinessOrder.created_at.desc())
    if status:
        statement = statement.where(BusinessOrder.status == status)
    return [order_payload(order) for order in db.scalars(statement).all()]


@router.post("/orders")
def create_order(body: AdminOrderCreate, db: Session = Depends(get_db), admin: str = Depends(require_admin)):
    return order_payload(service(db).create_order(body.xianyu_order_no, body.product_variant_id, body.customer_note, admin))


@router.get("/orders/{order_id}")
def get_order(order_id: int, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    order = db.scalar(select(BusinessOrder).options(selectinload(BusinessOrder.events)).where(BusinessOrder.id == order_id))
    if not order:
        raise BusinessError("ORDER_NOT_FOUND", "订单不存在。", 404)
    return order_payload(order, include_events=True)


@router.post("/orders/{order_id}/start")
def start_order(order_id: int, db: Session = Depends(get_db), admin: str = Depends(require_admin)):
    return order_payload(service(db).start_processing(order_id, admin))


@router.post("/orders/{order_id}/fulfill")
def fulfill_order(order_id: int, body: FulfillRequest, db: Session = Depends(get_db), admin: str = Depends(require_admin)):
    return order_payload(service(db).fulfill_order(order_id, body.mcd_order_no, body.pickup_code, body.actual_cost, body.admin_note, body.confirm_cost_exceeded, admin))


@router.post("/orders/{order_id}/cancel")
def cancel_order(order_id: int, db: Session = Depends(get_db), admin: str = Depends(require_admin)):
    return order_payload(service(db).cancel_order(order_id, admin))


@router.post("/orders/{order_id}/refund-request")
def request_refund(order_id: int, body: RefundRequest, db: Session = Depends(get_db), admin: str = Depends(require_admin)):
    return order_payload(service(db).request_refund(order_id, body.reason, body.confirm_fulfilled_refund, admin))


@router.post("/orders/{order_id}/refund-complete")
def complete_refund(order_id: int, body: RefundCompleteRequest, db: Session = Depends(get_db), admin: str = Depends(require_admin)):
    return order_payload(service(db).complete_refund(order_id, body.admin_note, body.manual_confirm, admin))


@router.get("/products")
def list_products(db: Session = Depends(get_db), _: str = Depends(require_admin)):
    return [product_payload(product) for product in db.scalars(select(SaleProduct).order_by(SaleProduct.id)).all()]


@router.post("/products")
def create_product(body: SaleProductCreate, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    product = SaleProduct(**body.model_dump())
    db.add(product)
    commit_or_conflict(db, "商品编码已存在。")
    db.refresh(product)
    return product_payload(product)


@router.patch("/products/{product_id}")
def update_product(product_id: int, body: SaleProductUpdate, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    product = db.get(SaleProduct, product_id)
    if not product:
        raise BusinessError("PRODUCT_NOT_FOUND", "商品不存在。", 404)
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(product, field, value)
    db.commit()
    db.refresh(product)
    return product_payload(product)


@router.get("/variants")
def list_variants(sale_product_id: int | None = None, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    statement = select(ProductVariant).order_by(ProductVariant.id)
    if sale_product_id:
        statement = statement.where(ProductVariant.sale_product_id == sale_product_id)
    return [variant_payload(variant) for variant in db.scalars(statement).all()]


@router.post("/variants")
def create_variant(body: VariantCreate, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    if not db.get(SaleProduct, body.sale_product_id):
        raise BusinessError("PRODUCT_NOT_FOUND", "关联的销售商品不存在。", 404)
    variant = ProductVariant(**body.model_dump())
    db.add(variant)
    commit_or_conflict(db, "套餐编码已存在。")
    db.refresh(variant)
    return variant_payload(variant)


@router.patch("/variants/{variant_id}")
def update_variant(variant_id: int, body: VariantUpdate, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    variant = db.get(ProductVariant, variant_id)
    if not variant:
        raise BusinessError("VARIANT_NOT_FOUND", "套餐不存在。", 404)
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(variant, field, value)
    db.commit()
    db.refresh(variant)
    return variant_payload(variant)


@router.get("/catalog/restaurants")
def list_restaurants(db: Session = Depends(get_db), _: str = Depends(require_admin)):
    return [restaurant_payload(restaurant) for restaurant in db.scalars(select(Restaurant).order_by(Restaurant.store_code)).all()]


@router.post("/catalog/restaurants")
def create_restaurant(body: RestaurantCreate, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    restaurant = Restaurant(**body.model_dump())
    db.add(restaurant)
    commit_or_conflict(db, "门店编码已存在。")
    db.refresh(restaurant)
    return restaurant_payload(restaurant)


@router.patch("/catalog/restaurants/{store_code}")
def update_restaurant(store_code: str, body: RestaurantUpdate, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    restaurant = db.scalar(select(Restaurant).where(Restaurant.store_code == store_code))
    if not restaurant:
        raise BusinessError("STORE_NOT_FOUND", "门店不存在。", 404)
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(restaurant, field, value)
    db.commit()
    db.refresh(restaurant)
    return restaurant_payload(restaurant)


@router.get("/catalog/restaurants/{store_code}/availability")
def list_availability(store_code: str, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    return [
        {"variant_id": entry.variant_id, "is_available": entry.is_available, "unavailable_reason": entry.unavailable_reason, "missing_items": entry.missing_items}
        for entry in db.scalars(select(StoreVariantAvailability).where(StoreVariantAvailability.store_code == store_code)).all()
    ]


@router.put("/catalog/restaurants/{store_code}/availability")
def upsert_availability(store_code: str, body: AvailabilityUpsert, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    if not db.scalar(select(Restaurant).where(Restaurant.store_code == store_code)):
        raise BusinessError("STORE_NOT_FOUND", "门店不存在。", 404)
    if not db.get(ProductVariant, body.variant_id):
        raise BusinessError("VARIANT_NOT_FOUND", "套餐不存在。", 404)
    entry = db.scalar(select(StoreVariantAvailability).where(StoreVariantAvailability.store_code == store_code, StoreVariantAvailability.variant_id == body.variant_id))
    if not entry:
        entry = StoreVariantAvailability(store_code=store_code, **body.model_dump())
        db.add(entry)
    else:
        for field, value in body.model_dump().items():
            setattr(entry, field, value)
    db.commit()
    return {"variant_id": entry.variant_id, "is_available": entry.is_available, "unavailable_reason": entry.unavailable_reason, "missing_items": entry.missing_items}


@router.get("/catalog/customization-groups")
def list_customization_groups(store_code: str | None = None, variant_id: int | None = None, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    statement = select(CustomizationGroup).options(selectinload(CustomizationGroup.options)).order_by(CustomizationGroup.id)
    if store_code:
        statement = statement.where(CustomizationGroup.store_code == store_code)
    if variant_id:
        statement = statement.where(CustomizationGroup.variant_id == variant_id)
    return [group_payload(group) for group in db.scalars(statement).all()]


@router.post("/catalog/customization-groups")
def create_customization_group(body: CustomizationGroupCreate, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    if not db.scalar(select(Restaurant).where(Restaurant.store_code == body.store_code)):
        raise BusinessError("STORE_NOT_FOUND", "门店不存在。", 404)
    if not db.get(ProductVariant, body.variant_id):
        raise BusinessError("VARIANT_NOT_FOUND", "套餐不存在。", 404)
    group = CustomizationGroup(**body.model_dump())
    db.add(group)
    commit_or_conflict(db, "该门店套餐的定制分组编码已存在。")
    db.refresh(group)
    return group_payload(group)


@router.patch("/catalog/customization-groups/{group_id}")
def update_customization_group(group_id: int, body: CustomizationGroupUpdate, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    group = db.scalar(select(CustomizationGroup).options(selectinload(CustomizationGroup.options)).where(CustomizationGroup.id == group_id))
    if not group:
        raise BusinessError("CUSTOMIZATION_GROUP_NOT_FOUND", "定制分组不存在。", 404)
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(group, field, value)
    db.commit()
    db.refresh(group)
    return group_payload(group)


@router.post("/catalog/customization-groups/{group_id}/options")
def create_customization_option(group_id: int, body: CustomizationOptionCreate, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    group = db.get(CustomizationGroup, group_id)
    if not group:
        raise BusinessError("CUSTOMIZATION_GROUP_NOT_FOUND", "定制分组不存在。", 404)
    option = CustomizationOption(group_id=group.id, **body.model_dump())
    db.add(option)
    commit_or_conflict(db, "该选项编码已存在。")
    db.refresh(option)
    return option_payload(option)


@router.patch("/catalog/customization-options/{option_id}")
def update_customization_option(option_id: int, body: CustomizationOptionUpdate, db: Session = Depends(get_db), _: str = Depends(require_admin)):
    option = db.get(CustomizationOption, option_id)
    if not option:
        raise BusinessError("CUSTOMIZATION_OPTION_NOT_FOUND", "定制选项不存在。", 404)
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(option, field, value)
    db.commit()
    db.refresh(option)
    return option_payload(option)
