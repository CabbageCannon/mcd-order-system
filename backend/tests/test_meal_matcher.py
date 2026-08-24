from __future__ import annotations

import asyncio

import pytest

from app.core.config import Settings
from app.core.errors import BusinessError
from app.services.meal_matcher import MealCandidateMatcher, RankedMealCandidate, normalize_meal_name


def run(awaitable):
    return asyncio.run(awaitable)


def config(**values) -> Settings:
    return Settings(
        _env_file=None,
        llm_provider="disabled",
        meal_auto_match_min_confidence=0.92,
        meal_auto_match_min_margin=0.15,
        meal_match_recall_limit=10,
        **values,
    )


MENU = [
    {"productCode": "P_GOLD", "productName": "麦金卡四件套"},
    {"productCode": "P_GOLD_LARGE", "productName": "麦金卡四件套（大份）"},
    {"productCode": "P_BREAKFAST", "productName": "早餐三件套"},
]


class StubRanker:
    def __init__(self, result: list[RankedMealCandidate]) -> None:
        self.result = result
        self.calls: list[tuple[str, list[dict[str, str]]]] = []

    async def rank(self, meal_query: str, candidates: list[dict[str, str]]) -> list[RankedMealCandidate]:
        self.calls.append((meal_query, candidates))
        return self.result


def test_normalizer_only_removes_presentation_differences():
    assert normalize_meal_name(" 麦金卡-四件套（套餐） ") == "麦金卡四件套"


def test_unique_exact_name_auto_matches_without_llm():
    ranker = StubRanker([])
    result = run(MealCandidateMatcher(config(), ranker).match("麦金卡四件套", MENU))
    assert result.decision == "AUTO"
    assert result.method == "EXACT"
    assert result.selected_product_code == "P_GOLD"
    assert result.confidence == 1.0
    assert ranker.calls == []


def test_non_exact_uses_only_current_menu_candidates_for_llm_ranking():
    ranker = StubRanker([
        RankedMealCandidate("P_GOLD", 0.96, "same membership benefit and item count"),
        RankedMealCandidate("P_GOLD_LARGE", 0.60, "larger size variant"),
    ])
    result = run(MealCandidateMatcher(config(), ranker).match("麦金卡四件组合", MENU))
    assert result.decision == "AUTO"
    assert result.method == "LLM"
    assert result.selected_product_code == "P_GOLD"
    assert {candidate["product_code"] for candidate in ranker.calls[0][1]} <= {"P_GOLD", "P_GOLD_LARGE", "P_BREAKFAST"}
    assert {candidate.product_code for candidate in result.ranked_candidates} <= {"P_GOLD", "P_GOLD_LARGE", "P_BREAKFAST"}


@pytest.mark.parametrize("ranked", [
    [RankedMealCandidate("P_GOLD", 0.91, "below confidence threshold"), RankedMealCandidate("P_GOLD_LARGE", 0.50, "alternative")],
    [RankedMealCandidate("P_GOLD", 0.96, "high but close"), RankedMealCandidate("P_GOLD_LARGE", 0.90, "too close")],
])
def test_low_confidence_or_small_margin_requires_human_confirmation(ranked):
    result = run(MealCandidateMatcher(config(), StubRanker(ranked)).match("麦金卡四件组合", MENU))
    assert result.decision == "CONFIRM"
    assert result.selected_product_code is None
    assert result.candidate_records


def test_llm_product_code_outside_menu_is_rejected():
    ranker = StubRanker([RankedMealCandidate("INVENTED_CODE", 0.99, "invented")])
    with pytest.raises(BusinessError) as error:
        run(MealCandidateMatcher(config(), ranker).match("麦金卡四件组合", MENU))
    assert error.value.detail["code"] == "LLM_INVALID_CANDIDATE"


def test_unavailable_llm_leaves_lexical_candidates_for_confirmation():
    class UnavailableRanker:
        async def rank(self, meal_query, candidates):
            raise BusinessError("LLM_MEAL_RANK_FAILED", "unavailable", 502)

    result = run(MealCandidateMatcher(config(), UnavailableRanker()).match("麦金卡四件组合", MENU))
    assert result.decision == "CONFIRM"
    assert result.method == "LEXICAL"
    assert result.selected_product_code is None
