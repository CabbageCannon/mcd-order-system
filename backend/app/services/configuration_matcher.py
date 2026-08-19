"""Round-aware matching for a selected meal's official MCP detail.

This module intentionally receives only ``query-meal-detail`` facts.  It may
choose a code only when that exact code belongs to the matching round in the
same response.  It never creates an order, menu fact, or provider code.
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
from app.integrations.mcd_mcp.normalizers import (
    ResolvedComboItem,
    ResolvedMeal,
    ResolvedModification,
    ResolvedRound,
    provider_product_code,
    provider_record_name,
    records_in_named_collections,
    string_value,
)


def normalize_component_name(value: str) -> str:
    """Normalize display-only marks without erasing product semantics.

    A registered mark and a trailing ``(1个)`` are presentation details.
    Words such as ``双层`` deliberately remain: a double burger is not silently
    interchangeable with the standard burger.
    """
    result = value.strip().lower().replace("®", "").replace("™", "")
    result = re.sub(r"[（(]\s*\d+\s*(?:个|份|块|只|片|杯)?\s*[）)]$", "", result)
    result = re.sub(r"\d+\s*(?:个|份|块|只|片|杯)$", "", result)
    result = re.sub(r"[\s\-+－_，,。:：·（）()【】\[\]]", "", result)
    # These are stable Chinese display conventions, not product substitutions:
    # “汉堡”/“堡”, “中薯条”/“中薯”, and a trailing cup size.  Descriptive
    # terms such as 双层 intentionally stay untouched.
    result = result.replace("汉堡", "堡")
    result = re.sub(r"(小薯|中薯|大薯)条$", r"\1", result)
    size = re.fullmatch(r"(.+?)(小杯|中杯|大杯)", result)
    if size:
        result = f"{size.group(2)}{size.group(1)}"
    return result


def _presentation_base(value: str) -> str:
    """Permit a narrowly-scoped official presentation suffix for lexical use."""
    return re.sub(r"(?:经典)$", "", normalize_component_name(value))


def _bigrams(value: str) -> set[str]:
    return {value[index:index + 2] for index in range(max(0, len(value) - 1))} or ({value} if value else set())


def component_lexical_score(requested: str, choice_name: str) -> float:
    query, candidate = normalize_component_name(requested), normalize_component_name(choice_name)
    if not query or not candidate:
        return 0.0
    if query == candidate:
        return 1.0
    if _presentation_base(requested) == _presentation_base(choice_name):
        return 0.98
    # Contains is useful retrieval evidence only.  It remains below the auto
    # threshold so that "双层麦辣鸡腿堡" cannot silently become "麦辣鸡腿堡".
    containment = 0.86 if query in candidate or candidate in query else 0.0
    query_bigrams, candidate_bigrams = _bigrams(query), _bigrams(candidate)
    bigram_overlap = len(query_bigrams & candidate_bigrams) / max(1, len(query_bigrams | candidate_bigrams))
    char_overlap = len(set(query) & set(candidate)) / max(1, len(set(query)))
    sequence = SequenceMatcher(None, query, candidate).ratio()
    return round(max(containment, 0.45 * sequence + 0.35 * bigram_overlap + 0.20 * char_overlap), 4)


def _is_default(record: dict[str, Any]) -> bool:
    return record.get("isDefault") in (True, 1, "1") or record.get("is_default") in (True, 1, "1")


def _non_negative_int(record: dict[str, Any], *keys: str, default: int | None = None) -> int | None:
    for key in keys:
        if key not in record:
            continue
        value = record[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise BusinessError("MCP_SCHEMA_CHANGED", f"query-meal-detail 字段 {key} 必须是非负整数。", 502)
        return value
    return default


@dataclass(frozen=True)
class RoundChoice:
    round_id: str
    round_name: str | None
    min_quantity: int
    max_quantity: int
    code: str
    name: str
    quantity: int
    is_default: bool
    source: dict[str, Any]

    def as_candidate(self, *, score: float, method: str) -> dict[str, Any]:
        return {
            "round_id": self.round_id,
            "round_name": self.round_name,
            "product_code": self.code,
            "name": self.name,
            "quantity": self.quantity,
            "is_default": self.is_default,
            "score": score,
            "method": method,
        }


@dataclass(frozen=True)
class ComponentAssignment:
    request_key: str
    requested: str
    choice: RoundChoice
    method: str
    confidence: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "requested": self.requested,
            "round_id": self.choice.round_id,
            "product_code": self.choice.code,
            "name": self.choice.name,
            "method": self.method,
            "confidence": self.confidence,
        }


@dataclass(frozen=True)
class RankedConfigurationCandidate:
    round_id: str
    product_code: str
    confidence: float
    reason: str


class ConfigurationChoiceRankerProtocol(Protocol):
    async def rank(self, request_key: str, requested: str, candidates: list[dict[str, str]]) -> list[RankedConfigurationCandidate]: ...


class OpenAICompatibleConfigurationChoiceRanker:
    """Optional constrained ranker.  It can choose only supplied round/choice pairs."""

    def __init__(self, config: Settings = settings) -> None:
        self._base_url = config.llm_base_url.rstrip("/")
        self._api_key = config.llm_api_key
        self._model = config.llm_model

    async def rank(self, request_key: str, requested: str, candidates: list[dict[str, str]]) -> list[RankedConfigurationCandidate]:
        prompt = (
            "Match one customer configuration request against ONLY official McDonald's MCP round choices. "
            "Do not invent round IDs, product codes, product names, prices, or menu facts. "
            "Return JSON only: {\"ranked\":[{\"round_id\":\"...\",\"product_code\":\"...\",\"confidence\":0.0,\"reason\":\"...\"}]}.\n\n"
            f"Request key: {request_key}\nCustomer requested: {requested}\nOfficial choices:\n"
            + json.dumps(candidates, ensure_ascii=False)
        )
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                response = await client.post(
                    f"{self._base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json={"model": self._model, "messages": [{"role": "user", "content": prompt}], "temperature": 0, "response_format": {"type": "json_object"}},
                )
            response.raise_for_status()
            payload = json.loads(response.json()["choices"][0]["message"]["content"])
        except (httpx.HTTPError, KeyError, IndexError, TypeError, json.JSONDecodeError) as error:
            raise BusinessError("LLM_CONFIGURATION_RANK_FAILED", "LLM 无法安全排序当前套餐配置候选。", 502) from error
        rows = payload.get("ranked") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise BusinessError("LLM_INVALID_CANDIDATE", "LLM 配置排序输出格式无效。", 400)
        ranked: list[RankedConfigurationCandidate] = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("round_id"), (str, int)) or not isinstance(row.get("product_code"), (str, int)):
                raise BusinessError("LLM_INVALID_CANDIDATE", "LLM 配置排序未返回合法 round_id/product_code。", 400)
            confidence = row.get("confidence")
            if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= float(confidence) <= 1:
                raise BusinessError("LLM_INVALID_CANDIDATE", "LLM 配置排序置信度无效。", 400)
            ranked.append(RankedConfigurationCandidate(str(row["round_id"]), str(row["product_code"]), float(confidence), str(row.get("reason", "LLM ranked MCP choice"))))
        return ranked


@dataclass(frozen=True)
class ConfigurationMatchResult:
    decision: str  # AUTO | CONFIRM
    resolved_meal: ResolvedMeal | None
    configuration_match: dict[str, Any]
    confirmation_candidates: list[dict[str, Any]]


def _live_round_choices(detail: dict[str, Any]) -> list[RoundChoice]:
    rounds = records_in_named_collections(detail, {"rounds"})
    if not rounds:
        return []
    choices: list[RoundChoice] = []
    seen_rounds: set[str] = set()
    for record in rounds:
        round_id = string_value(record, "id")
        raw_choices = record.get("choices")
        if not round_id:
            raise BusinessError("MCP_SCHEMA_CHANGED", "query-meal-detail round 缺少 id。", 502)
        if not isinstance(raw_choices, list):
            raise BusinessError("MCP_SCHEMA_CHANGED", "query-meal-detail round.choices 必须是数组。", 502)
        if round_id in seen_rounds:
            raise BusinessError("MCP_SCHEMA_CHANGED", "query-meal-detail 返回了重复 round id。", 502)
        seen_rounds.add(round_id)
        min_quantity = _non_negative_int(record, "minQuantity", "min_quantity", default=0)
        max_quantity = _non_negative_int(record, "maxQuantity", "max_quantity", default=1)
        if min_quantity is None or max_quantity is None or min_quantity > max_quantity:
            raise BusinessError("MCP_SCHEMA_CHANGED", "query-meal-detail round 的 minQuantity/maxQuantity 不合法。", 502)
        round_name = provider_record_name(record)
        for choice in raw_choices:
            if not isinstance(choice, dict):
                raise BusinessError("MCP_SCHEMA_CHANGED", "query-meal-detail choice 必须是对象。", 502)
            code, name = provider_product_code(choice), provider_record_name(choice)
            if not code or not name:
                raise BusinessError("MCP_SCHEMA_CHANGED", "query-meal-detail choice 缺少 code 或 name。", 502)
            quantity = _non_negative_int(choice, "quantity", default=0)
            if quantity is None:
                raise BusinessError("MCP_SCHEMA_CHANGED", "query-meal-detail choice.quantity 不合法。", 502)
            choices.append(RoundChoice(round_id, round_name, min_quantity, max_quantity, code, name, quantity, _is_default(choice), choice))
    return choices


def meal_detail_summary(detail: dict[str, Any]) -> dict[str, Any]:
    """A deliberately small, safe diagnostic representation of meal detail."""
    rounds = _live_round_choices(detail)
    by_round: dict[str, list[RoundChoice]] = {}
    for choice in rounds:
        by_round.setdefault(choice.round_id, []).append(choice)
    return {
        "rounds": [
            {
                "id": round_id,
                "name": choices[0].round_name,
                "minQuantity": choices[0].min_quantity,
                "maxQuantity": choices[0].max_quantity,
                "choices": [
                    {
                        "name": choice.name,
                        "code": choice.code,
                        "quantity": choice.quantity,
                        "isDefault": choice.is_default,
                        "supportModify": bool(choice.source.get("supportModify") or choice.source.get("modification")),
                    }
                    for choice in choices
                ],
            }
            for round_id, choices in by_round.items()
        ],
    }


def _raise_component_not_found(request_key: str, requested: str, round_ids: list[str]) -> None:
    error = BusinessError("COMPONENT_NOT_FOUND", f"客户要求「{requested}」在当前套餐所有合法 choice 中均未找到。", 409)
    error.debug_metadata = {"request_key": request_key, "requested_name": requested, "match_count": 0, "candidate_round_ids": round_ids}
    raise error


def _choice_candidates(requested: str, choices: list[RoundChoice], *, recall_limit: int) -> tuple[list[tuple[RoundChoice, float, str]], bool]:
    """Return only per-round legal choices, with exact matches preferred."""
    exact = [(choice, 1.0, "EXACT") for choice in choices if normalize_component_name(requested) == normalize_component_name(choice.name)]
    if exact:
        return exact, True
    ranked = sorted(
        ((choice, component_lexical_score(requested, choice.name), "LEXICAL") for choice in choices),
        key=lambda item: (-item[1], item[0].round_id, item[0].code),
    )
    return [item for item in ranked if item[1] > 0][:recall_limit], False


def _round_usage(assignments: list[ComponentAssignment]) -> dict[str, int]:
    usage: dict[str, int] = {}
    for assignment in assignments:
        usage[assignment.choice.round_id] = usage.get(assignment.choice.round_id, 0) + 1
    return usage


def _safe_selection_map(selections: dict[str, dict[str, str]] | None) -> dict[str, tuple[str, str]]:
    result: dict[str, tuple[str, str]] = {}
    for request_key, selection in (selections or {}).items():
        if not isinstance(request_key, str) or not isinstance(selection, dict):
            raise BusinessError("INVALID_CONFIGURATION_SELECTION", "配置确认格式无效。", 400)
        round_id, product_code = selection.get("round_id"), selection.get("product_code")
        if not isinstance(round_id, str) or not isinstance(product_code, str):
            raise BusinessError("INVALID_CONFIGURATION_SELECTION", "配置确认必须包含 round_id 和 product_code。", 400)
        result[request_key] = (round_id, product_code)
    return result


class RoundChoiceMatcher:
    """Resolve requested components in their individual official rounds."""

    def __init__(self, config: Settings = settings, ranker: ConfigurationChoiceRankerProtocol | None = None) -> None:
        self.config = config
        self.ranker = ranker or (
            OpenAICompatibleConfigurationChoiceRanker(config)
            if config.llm_provider == "openai-compatible" and config.llm_base_url and config.llm_api_key and config.llm_model
            else None
        )

    @staticmethod
    def _requests(intent: dict[str, Any]) -> list[tuple[str, str]]:
        return [(key, str(intent.get(key) or "").strip()) for key in ("main", "side", "drink") if str(intent.get(key) or "").strip()]

    async def _rank_with_llm(self, request_key: str, requested: str, candidates: list[tuple[RoundChoice, float, str]]) -> tuple[RoundChoice, float, float] | None:
        if not self.ranker:
            return None
        source = [
            {"round_id": choice.round_id, "round_name": choice.round_name or "", "product_code": choice.code, "name": choice.name}
            for choice, _, _ in candidates
        ]
        try:
            ranked = await self.ranker.rank(request_key, requested, source)
        except BusinessError as error:
            if error.detail["code"] == "LLM_CONFIGURATION_RANK_FAILED":
                return None
            raise
        allowed = {(choice.round_id, choice.code): choice for choice, _, _ in candidates}
        if any((row.round_id, row.product_code) not in allowed for row in ranked):
            raise BusinessError("LLM_INVALID_CANDIDATE", "LLM 返回了不属于当前 MCP round/choice 的配置。", 400)
        unique: list[RankedConfigurationCandidate] = []
        seen: set[tuple[str, str]] = set()
        for row in sorted(ranked, key=lambda item: (-item.confidence, item.round_id, item.product_code)):
            key = (row.round_id, row.product_code)
            if key not in seen:
                unique.append(row)
                seen.add(key)
        if not unique:
            return None
        # Omitting an official runner-up cannot create an artificial margin.
        second = unique[1].confidence if len(unique) > 1 else (0.0 if len(candidates) == 1 else unique[0].confidence)
        margin = round(unique[0].confidence - second, 4)
        if unique[0].confidence < self.config.component_auto_match_min_score or margin < self.config.component_auto_match_min_margin:
            return None
        return allowed[(unique[0].round_id, unique[0].product_code)], unique[0].confidence, margin

    async def match(self, detail: dict[str, Any], *, product_code: str, intent: dict[str, Any], selections: dict[str, dict[str, str]] | None = None) -> ConfigurationMatchResult:
        choices = _live_round_choices(detail)
        if not choices:
            # Older fixture/provider shape.  The historical normalizer remains
            # only as a compatibility path; official live rounds use this class.
            from app.integrations.mcd_mcp.normalizers import resolve_meal

            resolved = resolve_meal(detail, product_code=product_code, intent=intent)
            return ConfigurationMatchResult("AUTO", resolved, {"requests": {}, "mode": "LEGACY"}, [])

        selected = _safe_selection_map(selections)
        assignments: list[ComponentAssignment] = []
        confirmations: list[dict[str, Any]] = []
        request_trace: dict[str, dict[str, Any]] = {}
        round_usage: dict[str, int] = {}

        for request_key, requested in self._requests(intent):
            legal = [choice for choice in choices if round_usage.get(choice.round_id, 0) < choice.max_quantity]
            candidates, is_exact = _choice_candidates(requested, legal, recall_limit=self.config.component_match_recall_limit)
            if not candidates:
                _raise_component_not_found(request_key, requested, sorted({choice.round_id for choice in choices}))
            manual = selected.get(request_key)
            if manual:
                allowed = {(choice.round_id, choice.code): (choice, score, method) for choice, score, method in candidates}
                chosen = allowed.get(manual)
                if not chosen:
                    raise BusinessError("INVALID_CONFIGURATION_SELECTION", "所选配置不在此前 MCP 返回的当前请求候选范围内。", 400)
                choice, score, _ = chosen
                assignment = ComponentAssignment(request_key, requested, choice, "MANUAL", 1.0)
            elif is_exact and len(candidates) == 1:
                choice, score, method = candidates[0]
                assignment = ComponentAssignment(request_key, requested, choice, method, score)
            elif is_exact:
                confirmations.append({
                    "code": "COMPONENT_AMBIGUOUS",
                    "request_key": request_key,
                    "requested_name": requested,
                    "match_count": len(candidates),
                    "candidate_round_ids": sorted({choice.round_id for choice, _, _ in candidates}),
                    "candidates": [choice.as_candidate(score=score, method=method) for choice, score, method in candidates],
                })
                continue
            else:
                top_choice, top_score, _ = candidates[0]
                second_score = candidates[1][1] if len(candidates) > 1 else 0.0
                lexical_margin = round(top_score - second_score, 4)
                if top_score >= self.config.component_auto_match_min_score and lexical_margin >= self.config.component_auto_match_min_margin:
                    assignment = ComponentAssignment(request_key, requested, top_choice, "LEXICAL", top_score)
                else:
                    ranked = await self._rank_with_llm(request_key, requested, candidates)
                    if ranked:
                        choice, confidence, _ = ranked
                        assignment = ComponentAssignment(request_key, requested, choice, "LLM", confidence)
                    else:
                        confirmations.append({
                            "code": "COMPONENT_AMBIGUOUS",
                            "request_key": request_key,
                            "requested_name": requested,
                            "match_count": len(candidates),
                            "candidate_round_ids": sorted({choice.round_id for choice, _, _ in candidates}),
                            "candidates": [choice.as_candidate(score=score, method=method) for choice, score, method in candidates],
                        })
                        continue
            assignments.append(assignment)
            round_usage[assignment.choice.round_id] = round_usage.get(assignment.choice.round_id, 0) + 1
            request_trace[request_key] = assignment.as_dict()

        if confirmations:
            request_trace.update({
                candidate["request_key"]: {
                    "requested": candidate["requested_name"], "method": "CONFIRM", "match_count": candidate["match_count"],
                    "candidate_round_ids": candidate["candidate_round_ids"], "code": candidate.get("code", "COMPONENT_AMBIGUOUS"),
                }
                for candidate in confirmations
            })
            return ConfigurationMatchResult("CONFIRM", None, {"requests": request_trace}, confirmations)

        by_round: dict[str, list[RoundChoice]] = {}
        for choice in choices:
            by_round.setdefault(choice.round_id, []).append(choice)
        round_items: dict[str, list[ResolvedComboItem]] = {}
        for assignment in assignments:
            round_items.setdefault(assignment.choice.round_id, []).append(
                ResolvedComboItem(assignment.choice.code, assignment.choice.name, 1, assignment.request_key, {**assignment.choice.source, "__mcp_round": assignment.choice.round_id})
            )

        default_confirmations: list[dict[str, Any]] = []
        for round_id, round_choices in by_round.items():
            min_quantity, max_quantity = round_choices[0].min_quantity, round_choices[0].max_quantity
            selected_quantity = sum(item.quantity for item in round_items.get(round_id, []))
            if selected_quantity > max_quantity:
                raise BusinessError("ROUND_CAPACITY_EXCEEDED", f"套餐 round {round_id} 超出 maxQuantity={max_quantity}。", 409)
            if selected_quantity >= min_quantity:
                continue
            defaults = [choice for choice in round_choices if choice.is_default and choice.quantity > 0]
            if not defaults and len([choice for choice in round_choices if choice.is_default]) == 1:
                defaults = [choice for choice in round_choices if choice.is_default]
            needed = min_quantity - selected_quantity
            if len(defaults) == 1 and needed <= max_quantity - selected_quantity:
                choice = defaults[0]
                round_items.setdefault(round_id, []).append(
                    ResolvedComboItem(choice.code, choice.name, needed, None, {**choice.source, "__mcp_round": round_id})
                )
                continue
            request_key = f"round:{round_id}"
            manual = selected.get(request_key)
            if manual:
                chosen = next((choice for choice in round_choices if (choice.round_id, choice.code) == manual), None)
                if not chosen:
                    raise BusinessError("INVALID_CONFIGURATION_SELECTION", "所选必选 round 配置不属于此前 MCP 快照。", 400)
                round_items.setdefault(round_id, []).append(
                    ResolvedComboItem(chosen.code, chosen.name, needed, None, {**chosen.source, "__mcp_round": round_id})
                )
                request_trace[request_key] = {"requested": "", "round_id": round_id, "product_code": chosen.code, "name": chosen.name, "method": "MANUAL", "confidence": 1.0}
                continue
            default_confirmations.append({
                "code": "REQUIRED_ROUND_SELECTION",
                "request_key": request_key,
                "requested_name": "",
                "round_id": round_id,
                "match_count": len(round_choices),
                "candidate_round_ids": [round_id],
                "candidates": [choice.as_candidate(score=1.0 if choice.is_default else 0.0, method="DEFAULT") for choice in round_choices],
            })

        if default_confirmations:
            request_trace.update({candidate["request_key"]: {"requested": "", "method": "CONFIRM", "match_count": candidate["match_count"], "candidate_round_ids": candidate["candidate_round_ids"], "code": candidate["code"]} for candidate in default_confirmations})
            return ConfigurationMatchResult("CONFIRM", None, {"requests": request_trace}, default_confirmations)

        resolved_rounds = [
            (round_id, items)
            for round_id, items in round_items.items()
            if items
        ]
        modifications = self._resolve_modifications(assignments, intent)
        resolved = ResolvedMeal(
            product_code,
            [
                ResolvedRound(round_id, items)
                for round_id, items in resolved_rounds
            ],
            modifications,
        )
        return ConfigurationMatchResult("AUTO", resolved, {"requests": request_trace}, [])

    @staticmethod
    def _matches_modification(value: dict[str, Any], requested: str, choice_name: str) -> bool:
        option = normalize_component_name(provider_record_name(value) or "")
        desired = normalize_component_name(requested)
        target = normalize_component_name(choice_name)
        if not option or not desired:
            return False
        if desired == option:
            return True
        if option not in desired:
            return False
        remainder = desired.replace(option, "", 1)
        return not remainder or remainder in target or target.endswith(remainder) or remainder.endswith(target)

    def _resolve_modifications(self, assignments: list[ComponentAssignment], intent: dict[str, Any]) -> list[ResolvedModification]:
        groups: list[tuple[ComponentAssignment, list[dict[str, Any]]]] = []
        for assignment in assignments:
            modification = assignment.choice.source.get("modification")
            if not isinstance(modification, dict) or not isinstance(modification.get("items"), list):
                continue
            for group in modification["items"]:
                values = group.get("values") if isinstance(group, dict) else None
                if isinstance(values, list) and values:
                    valid = [value for value in values if isinstance(value, dict) and provider_record_name(value)]
                    if valid:
                        groups.append((assignment, valid))

        overrides: dict[int, int] = {}
        for requested in intent.get("customizations", []):
            matches = [
                (group_index, value_index)
                for group_index, (assignment, values) in enumerate(groups)
                for value_index, value in enumerate(values)
                if self._matches_modification(value, str(requested), assignment.choice.name)
            ]
            if len(matches) != 1:
                raise BusinessError("CONFIGURATION_INVALID", f"当前已选商品没有找到唯一且合法的「{requested}」特调。", 409)
            group_index, value_index = matches[0]
            if group_index in overrides and overrides[group_index] != value_index:
                raise BusinessError("CONFIGURATION_INVALID", "同一特调组选中了互斥选项。", 409)
            overrides[group_index] = value_index

        resolved: list[ResolvedModification] = []
        for group_index, (_, values) in enumerate(groups):
            selected_indexes = {overrides[group_index]} if group_index in overrides else {
                index for index, value in enumerate(values) if (_non_negative_int(value, "selectedQuantity", "selected_quantity", default=0) or 0) > 0
            }
            if not selected_indexes:
                continue
            for index, value in enumerate(values):
                code = string_value(value, "code", "modificationCode", "modification_code")
                if not code:
                    raise BusinessError("MCP_SCHEMA_CHANGED", "query-meal-detail modification 缺少 code。", 502)
                if index in selected_indexes:
                    key = string_value(value, "selectedKey", "selected_key")
                    quantity = max(1, _non_negative_int(value, "selectedQuantity", "selected_quantity", default=0) or 0)
                else:
                    key = string_value(value, "unselectedKey", "unselected_key")
                    quantity = _non_negative_int(value, "unselectedQuantity", "unselected_quantity", default=0) or 0
                if key:
                    resolved.append(ResolvedModification(code, provider_record_name(value) or code, key, quantity, value))
        return resolved
