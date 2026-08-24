from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginRequest(StrictModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


class SaleProductCreate(StrictModel):
    code: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    description: str = ""
    sale_price: int = Field(ge=0)
    expected_cost: int = Field(ge=0)
    max_fulfillment_cost: int = Field(ge=0)
    benefit_type: str = ""
    is_active: bool = True


class SaleProductUpdate(StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = None
    sale_price: int | None = Field(default=None, ge=0)
    expected_cost: int | None = Field(default=None, ge=0)
    max_fulfillment_cost: int | None = Field(default=None, ge=0)
    benefit_type: str | None = None
    is_active: bool | None = None


class VariantCreate(StrictModel):
    sale_product_id: int = Field(gt=0)
    variant_code: str = Field(min_length=1, max_length=128)
    display_name: str = Field(min_length=1, max_length=256)
    main_product_code: str = Field(min_length=1, max_length=64)
    main_product_name: str = Field(min_length=1, max_length=128)
    side_product_code: str = Field(min_length=1, max_length=64)
    side_product_name: str = Field(min_length=1, max_length=128)
    drink_product_code: str = Field(min_length=1, max_length=64)
    drink_product_name: str = Field(min_length=1, max_length=128)
    size_code: str = Field(min_length=1, max_length=64)
    size_name: str = Field(min_length=1, max_length=128)
    expected_cost: int = Field(ge=0)
    max_fulfillment_cost: int = Field(ge=0)
    is_active: bool = True
    provider_metadata: dict[str, Any] = Field(default_factory=dict)
    match_hints: list[str] = Field(default_factory=list)


class VariantUpdate(StrictModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=256)
    main_product_code: str | None = None
    main_product_name: str | None = None
    side_product_code: str | None = None
    side_product_name: str | None = None
    drink_product_code: str | None = None
    drink_product_name: str | None = None
    size_code: str | None = None
    size_name: str | None = None
    expected_cost: int | None = Field(default=None, ge=0)
    max_fulfillment_cost: int | None = Field(default=None, ge=0)
    is_active: bool | None = None
    provider_metadata: dict[str, Any] | None = None
    match_hints: list[str] | None = None


class AgentOrderCreate(StrictModel):
    xianyu_order_no: str = Field(min_length=1, max_length=128)
    xianyu_sale_price: int = Field(ge=0)
    raw_customer_request: str = Field(min_length=3, max_length=5000)
    product_variant_id: int | None = Field(default=None, gt=0)


class AgentCandidateSelection(StrictModel):
    candidate_id: str = Field(min_length=1, max_length=256)


class AgentConfigurationSelectionItem(StrictModel):
    request_key: str = Field(min_length=1, max_length=128)
    round_id: str = Field(min_length=1, max_length=128)
    product_code: str = Field(min_length=1, max_length=256)


class AgentConfigurationSelection(StrictModel):
    selections: list[AgentConfigurationSelectionItem] = Field(min_length=1, max_length=20)


class ProfitGuardOverride(StrictModel):
    confirm_profit_guard_override: bool = False


class AgentCreateConfirmation(StrictModel):
    confirm_create_order: bool = False


class ConversationCreate(StrictModel):
    title: str | None = Field(default=None, max_length=256)


class ConversationMessageCreate(StrictModel):
    content: str = Field(min_length=1, max_length=5000)
    xianyu_order_no: str | None = Field(default=None, max_length=128)
    xianyu_sale_price: int | None = Field(default=None, ge=0)
    product_variant_id: int | None = Field(default=None, gt=0)


class ConversationAction(StrictModel):
    action: str = Field(min_length=1, max_length=64)
    candidate_id: str | None = Field(default=None, max_length=256)
    selections: list[AgentConfigurationSelectionItem] | None = Field(default=None, max_length=20)
    confirm_create_order: bool = False
    confirm_profit_guard_override: bool = False


class AdminOrderCreate(StrictModel):
    xianyu_order_no: str = Field(min_length=1, max_length=128)
    product_variant_id: int = Field(gt=0)
    customer_note: str = Field(default="", max_length=1000)


class CustomerSubmit(StrictModel):
    store_code: str = Field(min_length=1, max_length=64)
    customizations: dict[str, Any] = Field(default_factory=dict)
    customer_note: str = Field(default="", max_length=1000)


class FulfillRequest(StrictModel):
    mcd_order_no: str = Field(min_length=1, max_length=128)
    pickup_code: str = Field(min_length=1, max_length=64)
    actual_cost: int = Field(ge=0)
    admin_note: str = Field(default="", max_length=2000)
    confirm_cost_exceeded: bool = False


class RefundRequest(StrictModel):
    reason: str = Field(default="", max_length=1000)
    confirm_fulfilled_refund: bool = False


class RefundCompleteRequest(StrictModel):
    admin_note: str = Field(default="", max_length=2000)
    manual_confirm: bool = False


class RestaurantCreate(StrictModel):
    store_code: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    address: str = Field(min_length=1, max_length=256)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    is_open: bool = True
    business_hours: str = "00:00-24:00"


class RestaurantUpdate(StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    address: str | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    is_open: bool | None = None
    business_hours: str | None = None


class AvailabilityUpsert(StrictModel):
    variant_id: int = Field(gt=0)
    is_available: bool = True
    unavailable_reason: str = Field(default="", max_length=256)
    missing_items: list[str] = Field(default_factory=list)


class CustomizationGroupCreate(StrictModel):
    store_code: str = Field(min_length=1, max_length=64)
    variant_id: int = Field(gt=0)
    group_code: str = Field(min_length=1, max_length=64)
    group_name: str = Field(min_length=1, max_length=128)
    selection_type: str
    required: bool = False
    is_active: bool = True

    @field_validator("selection_type")
    @classmethod
    def valid_selection_type(cls, value: str) -> str:
        if value not in {"single", "multiple"}:
            raise ValueError("selection_type must be single or multiple")
        return value


class CustomizationGroupUpdate(StrictModel):
    group_name: str | None = Field(default=None, min_length=1, max_length=128)
    selection_type: str | None = None
    required: bool | None = None
    is_active: bool | None = None

    @field_validator("selection_type")
    @classmethod
    def valid_selection_type(cls, value: str | None) -> str | None:
        if value is not None and value not in {"single", "multiple"}:
            raise ValueError("selection_type must be single or multiple")
        return value


class CustomizationOptionCreate(StrictModel):
    code: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    price_delta: int = Field(default=0, ge=0)
    is_active: bool = True


class CustomizationOptionUpdate(StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    price_delta: int | None = Field(default=None, ge=0)
    is_active: bool | None = None
