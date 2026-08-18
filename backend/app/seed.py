from __future__ import annotations

from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import (
    CustomizationGroup, CustomizationOption, ProductVariant, Restaurant, SaleProduct, StoreVariantAvailability,
)


def seed() -> None:
    db = SessionLocal()
    try:
        product = db.scalar(select(SaleProduct).where(SaleProduct.code == "XY_MCGOLD_A"))
        if product:
            variant = db.scalar(select(ProductVariant).where(ProductVariant.variant_code == "MCGOLD_A_CHICKEN_FRIES_COKE_M"))
            if variant and not variant.match_hints:
                variant.match_hints = ["麦金卡四件套", "麦辣鸡腿堡", "中薯", "中杯可乐"]
                db.commit()
                print("Seed data already exists; Agent match hints added.")
            else:
                print("Seed data already exists; no changes made.")
            return
        product = SaleProduct(
            code="XY_MCGOLD_A", name="麦金卡四件套A", description="闲鱼固定套餐，客户只能选择门店和免费定制。",
            sale_price=1300, expected_cost=1200, max_fulfillment_cost=1200, benefit_type="MCGOLD", is_active=True,
        )
        db.add(product)
        db.flush()
        variant = ProductVariant(
            sale_product_id=product.id, variant_code="MCGOLD_A_CHICKEN_FRIES_COKE_M",
            display_name="麦辣鸡腿堡 + 中薯 + 中杯可乐", main_product_code="SPICY_CHICKEN_BURGER",
            main_product_name="麦辣鸡腿堡", side_product_code="FRIES_M", side_product_name="中薯",
            drink_product_code="COKE_M", drink_product_name="中杯可乐", size_code="M", size_name="中杯",
            expected_cost=1200, max_fulfillment_cost=1200, provider_metadata={"source": "manual-seed"},
            match_hints=["麦金卡四件套", "麦辣鸡腿堡", "中薯", "中杯可乐"], is_active=True,
        )
        db.add(variant)
        db.flush()
        stores = [
            Restaurant(store_code="MCD_TEST_A", name="麦当劳测试店 A", address="广州市天河区测试路 1 号", latitude=23.1300, longitude=113.3500),
            Restaurant(store_code="MCD_TEST_B", name="麦当劳测试店 B", address="广州市天河区测试路 2 号", latitude=23.1320, longitude=113.3530),
            Restaurant(store_code="MCD_TEST_C", name="麦当劳测试店 C", address="广州市天河区测试路 3 号", latitude=23.1350, longitude=113.3550),
        ]
        db.add_all(stores)
        db.flush()
        db.add_all([
            StoreVariantAvailability(store_code="MCD_TEST_A", variant_id=variant.id, is_available=True),
            StoreVariantAvailability(store_code="MCD_TEST_B", variant_id=variant.id, is_available=False, unavailable_reason="当前门店缺少中杯可乐。", missing_items=["中杯可乐"]),
            StoreVariantAvailability(store_code="MCD_TEST_C", variant_id=variant.id, is_available=True),
        ])
        group_a = CustomizationGroup(store_code="MCD_TEST_A", variant_id=variant.id, group_code="drink_ice", group_name="饮料冰量", selection_type="single", required=True)
        group_c = CustomizationGroup(store_code="MCD_TEST_C", variant_id=variant.id, group_code="drink_ice", group_name="饮料冰量", selection_type="single", required=True)
        db.add_all([group_a, group_c])
        db.flush()
        db.add_all([
            CustomizationOption(group_id=group_a.id, code="normal", name="正常冰"),
            CustomizationOption(group_id=group_a.id, code="less", name="少冰"),
            CustomizationOption(group_id=group_a.id, code="none", name="去冰"),
            CustomizationOption(group_id=group_a.id, code="extra_cheese", name="加芝士（付费示例，不会展示给客户）", price_delta=500),
            CustomizationOption(group_id=group_c.id, code="normal", name="正常冰"),
            CustomizationOption(group_id=group_c.id, code="none", name="去冰"),
        ])
        db.commit()
        print("Seed data created: XY_MCGOLD_A / MCGOLD_A_CHICKEN_FRIES_COKE_M / MCD_TEST_A,B,C")
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    seed()
