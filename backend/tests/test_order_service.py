from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.models import BusinessOrder, OrderEvent, OrderStatus, ProductVariant
from app.providers.catalog import ManualCatalogProvider
from app.providers.restaurant import ManualRestaurantProvider
from app.services.orders import OrderService


def run(awaitable):
    return asyncio.run(awaitable)


def service(db):
    return OrderService(db, ManualRestaurantProvider(db), ManualCatalogProvider(db))


def new_order(db, number: str = "XY001"):
    variant = db.scalar(select(ProductVariant).where(ProductVariant.variant_code == "V1"))
    return service(db).create_order(number, variant.id, "", "admin")


def assert_code(error: HTTPException, code: str):
    assert error.detail["code"] == code


def test_order_state_machine_and_events(db):
    order = new_order(db)
    submitted = run(service(db).submit_order(order.public_token, "A", {"drink_ice": "less"}, "请快点"))
    assert submitted.status == OrderStatus.SUBMITTED
    processing = service(db).start_processing(order.id, "admin")
    assert processing.status == OrderStatus.PROCESSING
    fulfilled = service(db).fulfill_order(order.id, "MCD123", "A037", 1200, "", False, "admin")
    assert fulfilled.status == OrderStatus.FULFILLED
    assert fulfilled.profit == 100
    events = db.scalars(select(OrderEvent).where(OrderEvent.order_id == order.id)).all()
    assert [event.event_type for event in events] == ["ORDER_CREATED", "CUSTOMER_SUBMITTED", "ADMIN_STARTED_PROCESSING", "ORDER_FULFILLED"]


def test_customer_cannot_change_variant_and_duplicate_submit(db):
    order = new_order(db)
    # The submit service intentionally has no variant parameter: the DB-bound product_variant_id is its only source.
    saved_variant_id = order.product_variant_id
    run(service(db).submit_order(order.public_token, "A", {"drink_ice": "normal"}, ""))
    assert db.get(BusinessOrder, order.id).product_variant_id == saved_variant_id
    with pytest.raises(HTTPException) as error:
        run(service(db).submit_order(order.public_token, "A", {"drink_ice": "normal"}, ""))
    assert_code(error.value, "ORDER_ALREADY_SUBMITTED")


def test_store_must_fulfill_full_variant(db):
    order = new_order(db)
    result = run(service(db).availability(order.public_token, "B"))
    assert result["fulfillable"] is False
    assert result["missing_items"] == ["中杯可乐"]
    with pytest.raises(HTTPException) as error:
        run(service(db).submit_order(order.public_token, "B", {"drink_ice": "normal"}, ""))
    assert_code(error.value, "VARIANT_NO_LONGER_AVAILABLE")


def test_customization_validation_blocks_unknown_and_paid(db):
    first = new_order(db, "XY002")
    with pytest.raises(HTTPException) as unknown:
        run(service(db).submit_order(first.public_token, "A", {"drink_ice": "coffee_upgrade"}, ""))
    assert_code(unknown.value, "INVALID_CUSTOMIZATION")
    second = new_order(db, "XY003")
    with pytest.raises(HTTPException) as paid:
        run(service(db).submit_order(second.public_token, "A", {"drink_ice": "paid"}, ""))
    assert_code(paid.value, "PAID_CUSTOMIZATION_NOT_ALLOWED")


def test_cost_and_refund_guards(db):
    order = new_order(db, "XY004")
    run(service(db).submit_order(order.public_token, "A", {"drink_ice": "less"}, ""))
    service(db).start_processing(order.id, "admin")
    with pytest.raises(HTTPException) as cost:
        service(db).fulfill_order(order.id, "MCD123", "A037", 1201, "", False, "admin")
    assert_code(cost.value, "FULFILLMENT_COST_EXCEEDED")
    service(db).fulfill_order(order.id, "MCD123", "A037", 1201, "", True, "admin")
    with pytest.raises(HTTPException) as repeated_fulfill:
        service(db).fulfill_order(order.id, "MCD123", "A037", 1200, "", False, "admin")
    assert_code(repeated_fulfill.value, "INVALID_STATE_TRANSITION")
    with pytest.raises(HTTPException) as refund:
        service(db).request_refund(order.id, "", False, "admin")
    assert_code(refund.value, "FULFILLED_REFUND_REQUIRES_CONFIRMATION")

