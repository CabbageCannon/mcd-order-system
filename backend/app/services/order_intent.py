from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from app.core.config import Settings, settings
from app.core.errors import BusinessError
from app.integrations.llm import FACT_KEYS, IntentParserProtocol, build_intent_parser


STRICT_TEMPLATE_TEXT = """闲鱼订单号: XY123456
成交价: 35

城市: 广州市
门店: 五山
套餐: 人气超值四件套随心选

主食: 麦辣鸡腿堡
小食: 中薯
饮料: 中杯可乐

特调: 可乐少冰; 汉堡去酱
取餐方式: 店内取餐"""

INTENT_FIELDS = {"city", "store_query", "meal_query", "main", "side", "drink", "customizations", "takeaway_type"}
DRAFT_REQUIRED_FIELDS = [
    "xianyu_order_no",
    "xianyu_sale_price",
    "city",
    "store_query",
    "meal_query",
    "main",
    "side",
    "drink",
    "takeaway_type",
]

TEMPLATE_KEYS = {
    "闲鱼订单号": "xianyu_order_no",
    "成交价": "xianyu_sale_price",
    "城市": "city",
    "门店": "store_query",
    "套餐": "meal_query",
    "主食": "main",
    "小食": "side",
    "饮料": "drink",
    "特调": "customizations",
    "取餐方式": "takeaway_type",
}


@dataclass(frozen=True)
class IntentResolutionResult:
    mode: str
    fields: dict[str, Any]
    missing_fields: list[str]
    warnings: list[str]
    fallback_required: bool = False


def yuan_to_cents(value: str) -> int:
    text = value.strip().removesuffix("元").strip()
    try:
        amount = Decimal(text)
    except (InvalidOperation, AttributeError) as error:
        raise BusinessError("STRICT_TEMPLATE_INVALID_PRICE", "成交价必须是合法金额，例如 35 或 35.00。", 400) from error
    if amount < 0:
        raise BusinessError("STRICT_TEMPLATE_INVALID_PRICE", "成交价不能为负数。", 400)
    cents = amount * 100
    if cents != cents.quantize(Decimal("1")):
        raise BusinessError("STRICT_TEMPLATE_INVALID_PRICE", "成交价最多支持两位小数。", 400)
    return int(cents)


def looks_like_template(text: str) -> bool:
    parsed_lines = [line for line in text.splitlines() if line.strip()]
    if not parsed_lines:
        return False
    matches = sum(1 for line in parsed_lines if re.match(r"^\s*[^:：]+[:：]", line))
    return matches >= 2


class StrictTemplateIntentParser:
    def parse(self, text: str, *, require_all: bool = True) -> dict[str, Any]:
        fields: dict[str, Any] = {}
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            match = re.match(r"^([^:：]+)[:：](.*)$", line)
            if not match:
                raise BusinessError("STRICT_TEMPLATE_INVALID", "严格格式每一行都必须是 字段: 内容。", 400)
            label, raw_value = match.group(1).strip(), match.group(2).strip()
            if label not in TEMPLATE_KEYS:
                raise BusinessError("UNKNOWN_TEMPLATE_FIELD", f"未知严格格式字段：{label}。", 400)
            key = TEMPLATE_KEYS[label]
            if key in fields:
                raise BusinessError("DUPLICATE_TEMPLATE_FIELD", f"严格格式字段重复：{label}。", 400)
            if key == "xianyu_sale_price":
                fields[key] = yuan_to_cents(raw_value)
            elif key == "customizations":
                fields[key] = [item.strip() for item in re.split(r"[;；]", raw_value) if item.strip()]
            else:
                fields[key] = raw_value
        missing = [
            TEMPLATE_KEYS[label]
            for label in ("闲鱼订单号", "成交价", "城市", "门店", "套餐", "主食", "小食", "饮料", "取餐方式")
            if TEMPLATE_KEYS[label] not in fields or fields[TEMPLATE_KEYS[label]] in ("", None)
        ]
        if require_all and missing:
            raise BusinessError("STRICT_TEMPLATE_FIELD_MISSING", "严格格式缺少必填字段。", 400)
        fields.setdefault("customizations", [])
        return fields


class OrderIntentResolver:
    def __init__(self, config: Settings = settings, parser: IntentParserProtocol | None = None) -> None:
        self.config = config
        self.parser = parser or build_intent_parser(config)
        self.template_parser = StrictTemplateIntentParser()

    async def resolve_message(self, text: str) -> IntentResolutionResult:
        if looks_like_template(text):
            fields = self._safe_fields(self.template_parser.parse(text, require_all=False))
            return IntentResolutionResult("STRICT_TEMPLATE", fields, missing_fields(text_fields=fields), ["STRICT_TEMPLATE_PARSED"])
        try:
            parsed = await self.parser.parse(text)
            fields = self._safe_fields(parsed)
            return IntentResolutionResult("NATURAL_LANGUAGE", fields, missing_fields(text_fields=fields), [])
        except BusinessError as error:
            code = error.detail["code"]
            if code in {
                "LLM_INTENT_PARSE_FAILED",
                "LLM_FACT_INJECTION",
            }:
                return IntentResolutionResult(
                    "FALLBACK_REQUIRED",
                    {},
                    DRAFT_REQUIRED_FIELDS.copy(),
                    [code, "LLM_FALLBACK_ACTIVATED"],
                    fallback_required=True,
                )
            raise

    @staticmethod
    def merge_draft(draft: dict[str, Any] | None, fields: dict[str, Any], *, mode: str, warnings: list[str]) -> dict[str, Any]:
        result = dict(draft or {})
        for key, value in fields.items():
            if key == "customizations":
                existing = [str(item) for item in result.get("customizations", []) if str(item).strip()]
                for item in value if isinstance(value, list) else []:
                    text = str(item).strip()
                    if text and text not in existing:
                        existing.append(text)
                result["customizations"] = existing
            elif value not in ("", None, []):
                result[key] = value
        result["parse_mode"] = mode
        result["warnings"] = list(dict.fromkeys([*result.get("warnings", []), *warnings]))
        result["pending_fields"] = missing_fields(text_fields=result)
        return result

    @staticmethod
    def _safe_fields(fields: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(fields, dict) or FACT_KEYS.intersection(fields):
            raise BusinessError("LLM_FACT_INJECTION", "解析结果包含不允许的麦当劳事实字段。", 400)
        clean: dict[str, Any] = {}
        for key in INTENT_FIELDS | {"xianyu_order_no", "xianyu_sale_price"}:
            if key not in fields:
                continue
            value = fields[key]
            if key == "customizations":
                clean[key] = [str(item).strip() for item in value if isinstance(item, str) and item.strip()] if isinstance(value, list) else []
            elif key == "xianyu_sale_price":
                clean[key] = value if isinstance(value, int) else yuan_to_cents(str(value))
            else:
                clean[key] = str(value).strip()
        return clean


def missing_fields(*, text_fields: dict[str, Any]) -> list[str]:
    missing: list[str] = []
    for key in DRAFT_REQUIRED_FIELDS:
        value = text_fields.get(key)
        if value in (None, "", []):
            missing.append(key)
    return missing


def draft_to_raw_request(draft: dict[str, Any]) -> str:
    lines = [
        f"城市: {draft.get('city', '')}",
        f"门店: {draft.get('store_query', '')}",
        f"套餐: {draft.get('meal_query', '')}",
        f"主食: {draft.get('main', '')}",
        f"小食: {draft.get('side', '')}",
        f"饮料: {draft.get('drink', '')}",
    ]
    customizations = draft.get("customizations")
    if isinstance(customizations, list) and customizations:
        lines.append("特调: " + "; ".join(str(item) for item in customizations))
    lines.append(f"取餐方式: {draft.get('takeaway_type', '')}")
    return "\n".join(lines)


def draft_intent(draft: dict[str, Any]) -> dict[str, Any]:
    return {
        "city": str(draft.get("city") or ""),
        "store_query": str(draft.get("store_query") or ""),
        "meal_query": str(draft.get("meal_query") or ""),
        "main": str(draft.get("main") or ""),
        "side": str(draft.get("side") or ""),
        "drink": str(draft.get("drink") or ""),
        "customizations": [str(item) for item in draft.get("customizations", []) if isinstance(item, str)],
        "takeaway_type": str(draft.get("takeaway_type") or ""),
        "parse_mode": str(draft.get("parse_mode") or ""),
    }
