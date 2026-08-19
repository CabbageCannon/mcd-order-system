"""Safe meal selection from the current MCP menu only.

The matcher is an intent-to-candidate ranker, not a menu-fact generator.  It
may select only product codes already returned by ``query-meals``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Protocol

import httpx

from app.core.config import Settings, settings
from app.core.errors import BusinessError
from app.integrations.mcd_mcp.normalizers import provider_product_code, provider_record_name


def normalize_meal_name(value: str) -> str:
    """Normalize presentation differences without changing product semantics."""
    result = value.strip().lower()
    result = re.sub(r"[\s\-+－_（）()【】\[\]，,。:：·]", "", result)
    return result.replace("套餐", "").replace("组合", "")


def _bigrams(value: str) -> set[str]:
    return {value[index:index + 2] for index in range(max(0, len(value) - 1))} or ({value} if value else set())


def lexical_score(query: str, candidate: str) -> float:
    """A small deterministic recall score; it is not an auto-order decision."""
    if not query or not candidate:
        return 0.0
    if query == candidate:
        return 1.0
    containment = 0.86 if query in candidate or candidate in query else 0.0
    query_bigrams, candidate_bigrams = _bigrams(query), _bigrams(candidate)
    bigram_overlap = len(query_bigrams & candidate_bigrams) / max(1, len(query_bigrams | candidate_bigrams))
    char_overlap = len(set(query) & set(candidate)) / max(1, len(set(query)))
    sequence = SequenceMatcher(None, query, candidate).ratio()
    return round(max(containment, 0.45 * sequence + 0.35 * bigram_overlap + 0.20 * char_overlap), 4)


@dataclass(frozen=True)
class RankedMealCandidate:
    product_code: str
    score: float
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {"product_code": self.product_code, "score": self.score, "reason": self.reason}


@dataclass(frozen=True)
class MealMatchResult:
    decision: str  # AUTO | CONFIRM | NONE
    method: str  # EXACT | LEXICAL | LLM
    selected_product_code: str | None
    confidence: float
    margin: float | None
    query: str
    ranked_candidates: list[RankedMealCandidate]
    candidate_records: list[dict[str, Any]]

    def as_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "method": self.method,
            "selected_product_code": self.selected_product_code,
            "confidence": self.confidence,
            "margin": self.margin,
            "query": self.query,
            "ranked_candidates": [candidate.as_dict() for candidate in self.ranked_candidates],
        }


class MealCandidateRankerProtocol(Protocol):
    async def rank(self, meal_query: str, candidates: list[dict[str, str]]) -> list[RankedMealCandidate]: ...


class OpenAICompatibleMealCandidateRanker:
    """A second, constrained LLM call that can only rank supplied candidates."""

    def __init__(self, config: Settings = settings) -> None:
        self._base_url = config.llm_base_url.rstrip("/")
        self._api_key = config.llm_api_key
        self._model = config.llm_model

    async def rank(self, meal_query: str, candidates: list[dict[str, str]]) -> list[RankedMealCandidate]:
        prompt = (
            "Rank the user-requested meal against ONLY the official MCP candidates below. "
            "Do not invent product codes, meals, prices, discounts, or menu facts. "
            "Return JSON only: {\"ranked\":[{\"product_code\":\"...\",\"confidence\":0.0,\"reason\":\"...\"}]}.\n\n"
            f"User requested meal:\n{meal_query}\n\nCandidates:\n" + json.dumps(candidates, ensure_ascii=False)
        )
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                response = await client.post(
                    f"{self._base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json={"model": self._model, "messages": [{"role": "user", "content": prompt}], "temperature": 0, "response_format": {"type": "json_object"}},
                )
            response.raise_for_status()
            data = json.loads(response.json()["choices"][0]["message"]["content"])
        except (httpx.HTTPError, KeyError, IndexError, TypeError, json.JSONDecodeError) as error:
            raise BusinessError("LLM_MEAL_RANK_FAILED", "LLM 无法安全排序当前 MCP 菜单候选。", 502) from error
        rows = data.get("ranked") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise BusinessError("LLM_INVALID_CANDIDATE", "LLM 套餐排序输出格式无效。", 400)
        ranked: list[RankedMealCandidate] = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("product_code"), str):
                raise BusinessError("LLM_INVALID_CANDIDATE", "LLM 套餐排序未返回合法 product_code。", 400)
            confidence = row.get("confidence")
            if not isinstance(confidence, (int, float)) or not 0 <= float(confidence) <= 1:
                raise BusinessError("LLM_INVALID_CANDIDATE", "LLM 套餐排序置信度无效。", 400)
            ranked.append(RankedMealCandidate(row["product_code"], float(confidence), str(row.get("reason", "LLM ranked MCP candidate"))))
        return ranked


class MealCandidateMatcher:
    def __init__(self, config: Settings = settings, ranker: MealCandidateRankerProtocol | None = None) -> None:
        self.config = config
        self.ranker = ranker or (
            OpenAICompatibleMealCandidateRanker(config)
            if config.llm_provider == "openai-compatible" and config.llm_base_url and config.llm_api_key and config.llm_model
            else None
        )

    @staticmethod
    def _menu_records(menu_candidates: list[dict[str, Any]]) -> list[tuple[dict[str, Any], str, str]]:
        records: list[tuple[dict[str, Any], str, str]] = []
        seen: set[str] = set()
        for record in menu_candidates:
            code, name = provider_product_code(record), provider_record_name(record)
            if code and name and code not in seen:
                records.append((record, code, name))
                seen.add(code)
        return records

    async def match(self, meal_query: str, menu_candidates: list[dict[str, Any]]) -> MealMatchResult:
        query = normalize_meal_name(meal_query)
        menu = self._menu_records(menu_candidates)
        if not query or not menu:
            return MealMatchResult("NONE", "LEXICAL", None, 0.0, None, meal_query, [], [])

        exact = [(record, code, name) for record, code, name in menu if normalize_meal_name(name) == query]
        if len(exact) == 1:
            record, code, _ = exact[0]
            return MealMatchResult("AUTO", "EXACT", code, 1.0, 1.0, meal_query, [RankedMealCandidate(code, 1.0, "normalized name is an exact match")], [record])

        recalled = sorted(
            ((lexical_score(query, normalize_meal_name(name)), record, code, name) for record, code, name in menu),
            key=lambda item: (-item[0], item[2]),
        )[: self.config.meal_match_recall_limit]
        recalled = [item for item in recalled if item[0] > 0]
        if not recalled:
            return MealMatchResult("NONE", "LEXICAL", None, 0.0, None, meal_query, [], [])

        lexical_ranked = [RankedMealCandidate(code, score, f"lexical recall score for {name}") for score, _, code, name in recalled]
        records_by_code = {code: record for _, record, code, _ in recalled}
        if not self.ranker:
            # Lexical retrieval helps the human, but is never sufficient to
            # auto-select a non-exact restaurant product without an LLM gate.
            return MealMatchResult("CONFIRM", "LEXICAL", None, lexical_ranked[0].score, None, meal_query, lexical_ranked, list(records_by_code.values()))

        try:
            ranked = await self.ranker.rank(meal_query, [{"product_code": code, "name": name} for _, _, code, name in recalled])
        except BusinessError as error:
            # An unavailable ranker must never turn a menu lookup into an
            # implicit selection.  Keep the official candidates visible for
            # a human to choose instead.
            if error.detail["code"] == "LLM_MEAL_RANK_FAILED":
                return MealMatchResult("CONFIRM", "LEXICAL", None, lexical_ranked[0].score, None, meal_query, lexical_ranked, list(records_by_code.values()))
            raise
        allowed_codes = set(records_by_code)
        if any(candidate.product_code not in allowed_codes for candidate in ranked):
            raise BusinessError("LLM_INVALID_CANDIDATE", "LLM 返回了不属于当前 MCP 菜单候选的 productCode。", 400)
        deduplicated: list[RankedMealCandidate] = []
        seen_codes: set[str] = set()
        for candidate in ranked:
            if candidate.product_code not in seen_codes:
                deduplicated.append(candidate)
                seen_codes.add(candidate.product_code)
        ranked = sorted(deduplicated, key=lambda item: (-item.score, item.product_code))
        if not ranked:
            return MealMatchResult("NONE", "LLM", None, 0.0, None, meal_query, [], [])
        # If there were several candidates but the LLM omitted the runner-up,
        # it has not supplied enough evidence for a safe confidence margin.
        second_score = ranked[1].score if len(ranked) > 1 else (0.0 if len(recalled) == 1 else ranked[0].score)
        margin = ranked[0].score - second_score
        auto = ranked[0].score >= self.config.meal_auto_match_min_confidence and margin >= self.config.meal_auto_match_min_margin
        ordered_codes = [candidate.product_code for candidate in ranked]
        ordered_codes.extend(code for _, _, code, _ in recalled if code not in set(ordered_codes))
        return MealMatchResult(
            "AUTO" if auto else "CONFIRM", "LLM", ranked[0].product_code if auto else None,
            ranked[0].score, round(margin, 4), meal_query, ranked,
            [records_by_code[code] for code in ordered_codes],
        )
