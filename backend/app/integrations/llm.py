from __future__ import annotations

import json
from typing import Any, Protocol

import httpx

from app.core.config import Settings, settings
from app.core.errors import BusinessError


FACT_KEYS = {
    "product_code", "productCode", "combo_code", "comboCode", "price", "price_cents",
    "store_id", "storeId", "store_code", "storeCode", "be_code", "beCode",
    "order_type", "orderType", "be_type", "beType", "take_way_code", "takeWayCode",
    "discount_type", "discountType", "with_order", "withOrder",
}


class IntentParserProtocol(Protocol):
    async def parse(self, raw_request: str) -> dict[str, Any]: ...


class RuleBasedIntentParser:
    """Extracts intent only. It intentionally never creates product/store facts."""

    async def parse(self, raw_request: str) -> dict[str, Any]:
        lines = [line.strip() for line in raw_request.splitlines() if line.strip()]
        store_line = next((line for line in lines if "店" in line or "麦当劳" in line), "")
        city = "广州市" if "广州" in store_line else ""
        store_query = store_line.replace("麦当劳", "").replace("广州", "").strip().removesuffix("店")
        meal_query = next((line for line in lines if "套餐" in line or "四件套" in line), "")
        main = next((line for line in lines if "堡" in line or "卷" in line), "")
        side = next((line for line in lines if "薯" in line or "鸡块" in line), "")
        drink = next((line for line in lines if any(word in line for word in ("可乐", "雪碧", "咖啡", "奶茶", "果汁"))), "")
        customizations = [line for line in lines if any(word in line for word in ("少冰", "去冰", "不加", "少", "加冰")) and line != drink]
        takeaway_type = next((line for line in lines if any(word in line for word in ("店内", "外带", "外卖", "配送", "自取"))), "")
        return {
            "city": city,
            "store_query": store_query,
            "meal_query": meal_query,
            "main": main,
            "side": side,
            "drink": drink,
            "customizations": customizations,
            "takeaway_type": takeaway_type,
        }


class OpenAICompatibleIntentParser:
    """Optional natural-language helper; MCP remains the only source of order facts."""

    def __init__(self, config: Settings = settings) -> None:
        self._base_url = config.llm_base_url.rstrip("/")
        self._api_key = config.llm_api_key
        self._model = config.llm_model

    async def parse(self, raw_request: str) -> dict[str, Any]:
        if not (self._base_url and self._api_key and self._model):
            return await RuleBasedIntentParser().parse(raw_request)
        prompt = (
            "Extract only customer intent from the request into JSON with exactly these keys: "
            "city, store_query, meal_query, main, side, drink, customizations, takeaway_type. "
            "Never emit IDs, product codes, prices, store IDs, menu facts, or explanations.\n\nRequest:\n" + raw_request
        )
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                response = await client.post(
                    f"{self._base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json={"model": self._model, "messages": [{"role": "user", "content": prompt}], "temperature": 0, "response_format": {"type": "json_object"}},
                )
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            parsed = json.loads(content)
        except (httpx.HTTPError, KeyError, IndexError, TypeError, json.JSONDecodeError) as error:
            raise BusinessError("LLM_INTENT_PARSE_FAILED", "LLM 无法安全解析客户需求。", 502) from error
        if not isinstance(parsed, dict) or FACT_KEYS.intersection(parsed):
            raise BusinessError("LLM_FACT_INJECTION", "LLM 输出包含不允许的麦当劳事实字段。", 400)
        return {
            "city": str(parsed.get("city", "")), "store_query": str(parsed.get("store_query", "")), "meal_query": str(parsed.get("meal_query", "")),
            "main": str(parsed.get("main", "")), "side": str(parsed.get("side", "")), "drink": str(parsed.get("drink", "")),
            "customizations": [str(item) for item in parsed.get("customizations", []) if isinstance(item, str)],
            "takeaway_type": str(parsed.get("takeaway_type", "")),
        }


def build_intent_parser(config: Settings = settings) -> IntentParserProtocol:
    return OpenAICompatibleIntentParser(config) if config.llm_provider == "openai-compatible" and config.llm_api_key else RuleBasedIntentParser()
