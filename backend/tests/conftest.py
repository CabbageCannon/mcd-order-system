from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.models import (
    CustomizationGroup, CustomizationOption, ProductVariant, Restaurant, SaleProduct, StoreVariantAvailability,
)


@pytest.fixture()
def db() -> Session:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    session = factory()
    product = SaleProduct(code="P1", name="测试销售商品", sale_price=1300, expected_cost=1200, max_fulfillment_cost=1200, benefit_type="MCGOLD")
    session.add(product)
    session.flush()
    variant = ProductVariant(
        sale_product_id=product.id, variant_code="V1", display_name="麦辣鸡腿堡 + 中薯 + 中杯可乐",
        main_product_code="burger", main_product_name="麦辣鸡腿堡", side_product_code="fries", side_product_name="中薯",
        drink_product_code="coke", drink_product_name="中杯可乐", size_code="M", size_name="中杯",
        expected_cost=1200, max_fulfillment_cost=1200,
    )
    session.add(variant)
    session.add_all([
        Restaurant(store_code="A", name="测试店 A", address="A", latitude=23.13, longitude=113.35),
        Restaurant(store_code="B", name="测试店 B", address="B", latitude=23.14, longitude=113.36),
    ])
    session.flush()
    session.add_all([
        StoreVariantAvailability(store_code="A", variant_id=variant.id, is_available=True),
        StoreVariantAvailability(store_code="B", variant_id=variant.id, is_available=False, missing_items=["中杯可乐"]),
    ])
    group = CustomizationGroup(store_code="A", variant_id=variant.id, group_code="drink_ice", group_name="冰量", selection_type="single", required=True)
    session.add(group)
    session.flush()
    session.add_all([
        CustomizationOption(group_id=group.id, code="normal", name="正常冰"),
        CustomizationOption(group_id=group.id, code="less", name="少冰"),
        CustomizationOption(group_id=group.id, code="paid", name="加芝士", price_delta=500),
    ])
    session.commit()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)
