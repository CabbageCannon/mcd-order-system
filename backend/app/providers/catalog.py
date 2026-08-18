from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import CustomizationGroup, ProductVariant, Restaurant, StoreVariantAvailability


@dataclass(frozen=True)
class AvailabilityResult:
    status: str
    message: str
    missing_items: list[str]

    @property
    def fulfillable(self) -> bool:
        return self.status == "FULFILLABLE"


class CatalogProvider(ABC):
    @abstractmethod
    async def get_store_catalog(self, store_code: str) -> list[dict]: ...

    @abstractmethod
    async def check_variant_availability(self, store_code: str, variant: ProductVariant) -> AvailabilityResult: ...

    @abstractmethod
    async def get_customizations(self, store_code: str, variant: ProductVariant) -> list[dict]: ...

    @abstractmethod
    async def validate_customizations(self, store_code: str, variant: ProductVariant, selections: dict[str, Any]) -> dict[str, Any]: ...


class ManualCatalogProvider(CatalogProvider):
    def __init__(self, db: Session) -> None:
        self.db = db

    async def get_store_catalog(self, store_code: str) -> list[dict]:
        entries = self.db.scalars(select(StoreVariantAvailability).where(StoreVariantAvailability.store_code == store_code)).all()
        return [{"variant_id": item.variant_id, "is_available": item.is_available, "missing_items": item.missing_items} for item in entries]

    async def check_variant_availability(self, store_code: str, variant: ProductVariant) -> AvailabilityResult:
        restaurant = self.db.scalar(select(Restaurant).where(Restaurant.store_code == store_code))
        if restaurant is None:
            return AvailabilityResult("STORE_NOT_FOUND", "门店不存在。", [])
        if not restaurant.is_open:
            return AvailabilityResult("STORE_CLOSED", "当前门店已经暂停营业。", [])
        if not variant.is_active:
            return AvailabilityResult("PRODUCT_UNAVAILABLE", "该商品已停止销售。", [])
        entry = self.db.scalar(
            select(StoreVariantAvailability).where(
                StoreVariantAvailability.store_code == store_code, StoreVariantAvailability.variant_id == variant.id
            )
        )
        if entry is None:
            return AvailabilityResult("VARIANT_INCOMPLETE", "当前门店未配置该完整套餐。", [])
        if not entry.is_available:
            return AvailabilityResult(
                "VARIANT_INCOMPLETE", entry.unavailable_reason or "当前门店无法完整提供该套餐。", entry.missing_items or []
            )
        return AvailabilityResult("FULFILLABLE", "当前门店可以完整提供您购买的套餐。", [])

    async def get_customizations(self, store_code: str, variant: ProductVariant) -> list[dict]:
        groups = self.db.scalars(
            select(CustomizationGroup)
            .options(selectinload(CustomizationGroup.options))
            .where(CustomizationGroup.store_code == store_code, CustomizationGroup.variant_id == variant.id, CustomizationGroup.is_active.is_(True))
        ).all()
        return [
            {
                "group_code": group.group_code, "group_name": group.group_name,
                "selection_type": group.selection_type, "required": group.required,
                "options": [
                    {"code": option.code, "name": option.name, "price_delta": option.price_delta}
                    for option in group.options if option.is_active and option.price_delta == 0
                ],
            }
            for group in groups
        ]

    async def validate_customizations(self, store_code: str, variant: ProductVariant, selections: dict[str, Any]) -> dict[str, Any]:
        groups = self.db.scalars(
            select(CustomizationGroup)
            .options(selectinload(CustomizationGroup.options))
            .where(CustomizationGroup.store_code == store_code, CustomizationGroup.variant_id == variant.id, CustomizationGroup.is_active.is_(True))
        ).all()
        groups_by_code = {group.group_code: group for group in groups}
        if set(selections) - set(groups_by_code):
            from app.core.errors import BusinessError
            raise BusinessError("INVALID_CUSTOMIZATION", "包含当前门店未提供的个性化选项。")

        snapshot: dict[str, Any] = {}
        for group in groups:
            raw = selections.get(group.group_code)
            if raw is None:
                if group.required and any(option.is_active and option.price_delta == 0 for option in group.options):
                    from app.core.errors import BusinessError
                    raise BusinessError("INVALID_CUSTOMIZATION", f"请完成「{group.group_name}」的选择。")
                continue
            codes = raw if isinstance(raw, list) else [raw]
            if not all(isinstance(code, str) and code for code in codes) or (group.selection_type == "single" and len(codes) != 1):
                from app.core.errors import BusinessError
                raise BusinessError("INVALID_CUSTOMIZATION", f"「{group.group_name}」的选择格式无效。")
            if len(codes) != len(set(codes)):
                from app.core.errors import BusinessError
                raise BusinessError("INVALID_CUSTOMIZATION", f"「{group.group_name}」包含重复选项。")
            options = {option.code: option for option in group.options if option.is_active}
            selected = []
            for code in codes:
                option = options.get(code)
                if option is None:
                    from app.core.errors import BusinessError
                    raise BusinessError("INVALID_CUSTOMIZATION", f"个性化选项「{code}」不存在。")
                if option.price_delta != 0:
                    from app.core.errors import BusinessError
                    raise BusinessError("PAID_CUSTOMIZATION_NOT_ALLOWED", "当前版本不支持付费个性化选项。")
                selected.append({"code": option.code, "name": option.name, "price_delta": 0})
            snapshot[group.group_code] = {"group_name": group.group_name, "selection_type": group.selection_type, "options": selected}
        return snapshot

