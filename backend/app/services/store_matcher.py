from __future__ import annotations

import json
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Protocol

import httpx

from app.core.config import Settings, settings
from app.core.errors import BusinessError
from app.integrations.mcd_mcp.normalizers import provider_record_name, provider_store_code


STORE_AUTO_MATCH_MIN_CONFIDENCE = 0.92
STORE_AUTO_MATCH_MIN_MARGIN = 0.15


def normalize_store_name(value: str) -> str:
    result = value.strip().lower()
    result = re.sub(r"[\s\-+－_（）()【】\[\]，,。:：·]", "", result)
    return result.replace("麦当劳", "").replace("餐厅", "").replace("店", "")


def _bigrams(value: str) -> set[str]:
    return {value[index:index + 2] for index in range(max(0, len(value) - 1))} or ({value} if value else set())


def lexical_score(query: str, candidate: str) -> float:
    if not query or not candidate:
        return 0.0
    if query == candidate:
        return 1.0
    containment = 0.94 if query in candidate or candidate in query else 0.0
    query_bigrams, candidate_bigrams = _bigrams(query), _bigrams(candidate)
    bigram_overlap = len(query_bigrams & candidate_bigrams) / max(1, len(query_bigrams | candidate_bigrams))
    char_overlap = len(set(query) & set(candidate)) / max(1, len(set(query)))
    sequence = SequenceMatcher(None, query, candidate).ratio()
    return round(max(containment, 0.45 * sequence + 0.35 * bigram_overlap + 0.20 * char_overlap), 4)


@dataclass(frozen=True)
class RankedStoreCandidate:
    store_code: str
    score: float
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {"store_code": self.store_code, "score": self.score, "reason": self.reason}


@dataclass(frozen=True)
class StoreMatchResult:
    decision: str  # AUTO | CONFIRM | NONE
    method: str  # EXACT | LEXICAL | LLM
    selected_store_code: str | None
    confidence: float
    margin: float | None
    query: str
    ranked_candidates: list[RankedStoreCandidate]
    candidate_records: list[dict[str, Any]]

    def as_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "method": self.method,
            "selected_store_code": self.selected_store_code,
            "confidence": self.confidence,
            "margin": self.margin,
            "query": self.query,
            "ranked_candidates": [candidate.as_dict() for candidate in self.ranked_candidates],
        }


class StoreCandidateRankerProtocol(Protocol):
    async def rank(self, store_query: str, candidates: list[dict[str, str]]) -> list[RankedStoreCandidate]: ...


class OpenAICompatibleStoreCandidateRanker:
    def __init__(self, config: Settings = settings) -> None:
        self._base_url = config.llm_base_url.rstrip("/")
        self._api_key = config.llm_api_key
        self._model = config.llm_model

    async def rank(self, store_query: str, candidates: list[dict[str, str]]) -> list[RankedStoreCandidate]:
        prompt = (
            "Rank the user-requested store against ONLY the official McDonald's MCP store candidates below. "
            "Do not invent store codes, addresses, coordinates, menu facts, or explanations. "
            "Return JSON only: {\"ranked\":[{\"store_code\":\"...\",\"confidence\":0.0,\"reason\":\"...\"}]}.\n\n"
            f"User requested store:\n{store_query}\n\nCandidates:\n" + json.dumps(candidates, ensure_ascii=False)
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
            raise BusinessError("LLM_STORE_RANK_FAILED", "LLM 无法安全排序当前 MCP 门店候选。", 502) from error
        rows = data.get("ranked") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise BusinessError("LLM_INVALID_CANDIDATE", "LLM 门店排序输出格式无效。", 400)
        ranked: list[RankedStoreCandidate] = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("store_code"), str):
                raise BusinessError("LLM_INVALID_CANDIDATE", "LLM 门店排序未返回合法 store_code。", 400)
            confidence = row.get("confidence")
            if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= float(confidence) <= 1:
                raise BusinessError("LLM_INVALID_CANDIDATE", "LLM 门店排序置信度无效。", 400)
            ranked.append(RankedStoreCandidate(row["store_code"], float(confidence), str(row.get("reason", "LLM ranked MCP store"))))
        return ranked


class StoreCandidateMatcher:
    def __init__(self, config: Settings = settings, ranker: StoreCandidateRankerProtocol | None = None) -> None:
        self.ranker = ranker or (
            OpenAICompatibleStoreCandidateRanker(config)
            if config.llm_provider == "openai-compatible" and config.llm_base_url and config.llm_api_key and config.llm_model
            else None
        )

    @staticmethod
    def _records(stores: list[dict[str, Any]]) -> list[tuple[dict[str, Any], str, str]]:
        records: list[tuple[dict[str, Any], str, str]] = []
        seen: set[str] = set()
        for record in stores:
            code, name = provider_store_code(record), provider_record_name(record)
            if code and name and code not in seen:
                records.append((record, code, name))
                seen.add(code)
        return records

    async def match(self, store_query: str, stores: list[dict[str, Any]]) -> StoreMatchResult:
        query = normalize_store_name(store_query)
        records = self._records(stores)
        if not query or not records:
            return StoreMatchResult("NONE", "LEXICAL", None, 0.0, None, store_query, [], stores)
        exact = [(record, code, name) for record, code, name in records if normalize_store_name(name) == query]
        if len(exact) == 1:
            near_exact = [
                (record, code, name)
                for record, code, name in records
                if query in normalize_store_name(name) or normalize_store_name(name) in query
            ]
            if len(near_exact) > 1:
                ranked = [
                    RankedStoreCandidate(code, lexical_score(query, normalize_store_name(name)), f"near exact lexical score for {name}")
                    for record, code, name in near_exact
                ]
                ranked.sort(key=lambda item: (-item.score, item.store_code))
                margin = round(ranked[0].score - (ranked[1].score if len(ranked) > 1 else 0.0), 4)
                return StoreMatchResult("CONFIRM", "LEXICAL", None, ranked[0].score, margin, store_query, ranked, [record for record, _, _ in near_exact])
            record, code, _ = exact[0]
            return StoreMatchResult("AUTO", "EXACT", code, 1.0, 1.0, store_query, [RankedStoreCandidate(code, 1.0, "normalized name exact match")], [record])

        recalled = sorted(
            ((lexical_score(query, normalize_store_name(name)), record, code, name) for record, code, name in records),
            key=lambda item: (-item[0], item[2]),
        )[:10]
        recalled = [item for item in recalled if item[0] > 0]
        if not recalled:
            return StoreMatchResult("NONE", "LEXICAL", None, 0.0, None, store_query, [], stores)
        ranked = [RankedStoreCandidate(code, score, f"lexical score for {name}") for score, _, code, name in recalled]
        records_by_code = {code: record for _, record, code, _ in recalled}
        top_score = ranked[0].score
        margin = round(top_score - (ranked[1].score if len(ranked) > 1 else 0.0), 4)
        if top_score >= STORE_AUTO_MATCH_MIN_CONFIDENCE and margin >= STORE_AUTO_MATCH_MIN_MARGIN:
            return StoreMatchResult("AUTO", "LEXICAL", ranked[0].store_code, top_score, margin, store_query, ranked, [records_by_code[item.store_code] for item in ranked])

        if self.ranker:
            try:
                llm_ranked = await self.ranker.rank(store_query, [{"store_code": code, "name": name} for _, _, code, name in recalled])
            except BusinessError as error:
                if error.detail["code"] != "LLM_STORE_RANK_FAILED":
                    raise
                return StoreMatchResult("CONFIRM", "LEXICAL", None, top_score, margin, store_query, ranked, [records_by_code[item.store_code] for item in ranked])
            allowed = set(records_by_code)
            if any(item.store_code not in allowed for item in llm_ranked):
                raise BusinessError("LLM_INVALID_CANDIDATE", "LLM 返回了不属于当前 MCP 门店候选的 storeCode。", 400)
            llm_ranked = sorted(llm_ranked, key=lambda item: (-item.score, item.store_code))
            if llm_ranked:
                second = llm_ranked[1].score if len(llm_ranked) > 1 else (0.0 if len(recalled) == 1 else llm_ranked[0].score)
                llm_margin = round(llm_ranked[0].score - second, 4)
                if llm_ranked[0].score >= STORE_AUTO_MATCH_MIN_CONFIDENCE and llm_margin >= STORE_AUTO_MATCH_MIN_MARGIN:
                    ordered = [item.store_code for item in llm_ranked]
                    ordered.extend(item.store_code for item in ranked if item.store_code not in set(ordered))
                    return StoreMatchResult("AUTO", "LLM", llm_ranked[0].store_code, llm_ranked[0].score, llm_margin, store_query, llm_ranked, [records_by_code[code] for code in ordered])
        return StoreMatchResult("CONFIRM", "LEXICAL", None, top_score, margin, store_query, ranked, [records_by_code[item.store_code] for item in ranked])
