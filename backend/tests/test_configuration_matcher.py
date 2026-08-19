from __future__ import annotations

import asyncio

import pytest

from app.core.config import Settings
from app.core.errors import BusinessError
from app.services.configuration_matcher import RankedConfigurationCandidate, RoundChoiceMatcher, component_lexical_score, meal_detail_summary


def run(awaitable):
    return asyncio.run(awaitable)


def config(**values):
    return Settings(
        llm_provider="disabled", llm_base_url="", llm_api_key="", llm_model="",
        component_auto_match_min_score=0.92, component_auto_match_min_margin=0.15,
        **values,
    )


def choice(code: str, name: str, *, quantity: int = 0, default: int = 0, modification: dict | None = None):
    result = {"code": code, "name": name, "quantity": quantity, "isDefault": default}
    if modification:
        result["modification"] = modification
    return result


def detail(*rounds: dict):
    return {"data": {"rounds": list(rounds)}}


def round_(round_id: str, choices: list[dict], *, min_quantity: int = 1, max_quantity: int = 1, name: str = ""):
    return {"id": round_id, "name": name, "minQuantity": min_quantity, "maxQuantity": max_quantity, "choices": choices}


def requested(**overrides):
    return {"main": "", "side": "", "drink": "", "customizations": [], **overrides}


def test_registered_mark_and_trailing_quantity_are_safe_component_presentation_variants():
    assert component_lexical_score("麦辣鸡腿堡", "麦辣鸡腿堡®") == 1.0
    assert component_lexical_score("麦辣鸡腿堡", "麦辣鸡腿堡（1个）") == 1.0
    assert component_lexical_score("麦辣鸡腿堡", "麦辣鸡腿汉堡") == 1.0
    assert component_lexical_score("中薯", "中薯条") == 1.0
    assert component_lexical_score("中杯可乐", "可乐中杯") == 1.0
    assert component_lexical_score("麦辣鸡腿堡", "双层麦辣鸡腿堡") < 0.92


def test_round_aware_unique_matches_generate_mcp_ready_items():
    payload = detail(
        round_("R1", [choice("A1", "麦辣鸡腿堡®")], name="主食"),
        round_("R2", [choice("B1", "中薯")], name="小食"),
        round_("R3", [choice("C1", "中杯可乐")], name="饮料"),
    )
    result = run(RoundChoiceMatcher(config()).match(payload, product_code="COMBO", intent=requested(main="麦辣鸡腿堡", side="中薯", drink="中杯可乐")))
    assert result.decision == "AUTO"
    assert result.configuration_match["requests"]["main"]["round_id"] == "R1"
    assert result.configuration_match["requests"]["main"]["product_code"] == "A1"
    assert result.resolved_meal and result.resolved_meal.mcp_ready_items()[0]["roundList"] == [
        {"round": "R1", "comboItemList": [{"code": "A1", "quantity": 1}]},
        {"round": "R2", "comboItemList": [{"code": "B1", "quantity": 1}]},
        {"round": "R3", "comboItemList": [{"code": "C1", "quantity": 1}]},
    ]


def test_duplicate_name_in_two_rounds_requires_configuration_confirmation_not_error():
    payload = detail(
        round_("R1", [choice("A1", "麦辣鸡腿堡")]),
        round_("R2", [choice("A2", "麦辣鸡腿堡")]),
    )
    result = run(RoundChoiceMatcher(config()).match(payload, product_code="COMBO", intent=requested(main="麦辣鸡腿堡")))
    assert result.decision == "CONFIRM"
    assert result.confirmation_candidates[0]["request_key"] == "main"
    assert result.confirmation_candidates[0]["candidate_round_ids"] == ["R1", "R2"]


def test_manual_configuration_selection_must_be_a_real_round_choice_pair():
    payload = detail(round_("R1", [choice("A1", "麦辣鸡腿堡", quantity=1, default=1)]), round_("R2", [choice("A2", "麦辣鸡腿堡")]))
    matcher = RoundChoiceMatcher(config())
    selected = run(matcher.match(payload, product_code="COMBO", intent=requested(main="麦辣鸡腿堡"), selections={"main": {"round_id": "R2", "product_code": "A2"}}))
    assert selected.decision == "AUTO"
    assert selected.configuration_match["requests"]["main"]["round_id"] == "R2"
    with pytest.raises(BusinessError) as invalid:
        run(matcher.match(payload, product_code="COMBO", intent=requested(main="麦辣鸡腿堡"), selections={"main": {"round_id": "R2", "product_code": "FORGED"}}))
    assert invalid.value.detail["code"] == "INVALID_CONFIGURATION_SELECTION"


def test_required_round_uses_one_real_default_or_requests_confirmation_when_none_exists():
    with_default = detail(round_("R1", [choice("A1", "默认主食", quantity=1, default=1)]))
    resolved = run(RoundChoiceMatcher(config()).match(with_default, product_code="COMBO", intent=requested()))
    assert resolved.decision == "AUTO"
    assert resolved.resolved_meal and resolved.resolved_meal.mcp_ready_items()[0]["roundList"][0]["comboItemList"][0]["code"] == "A1"

    no_default = detail(round_("R1", [choice("A1", "任选主食")]))
    confirmation = run(RoundChoiceMatcher(config()).match(no_default, product_code="COMBO", intent=requested()))
    assert confirmation.decision == "CONFIRM"
    assert confirmation.confirmation_candidates[0]["request_key"] == "round:R1"


def test_a_round_with_maximum_one_cannot_be_consumed_by_two_customer_requests():
    payload = detail(round_("R1", [choice("A1", "麦辣鸡腿堡"), choice("B1", "中薯")], max_quantity=1))
    with pytest.raises(BusinessError) as exceeded:
        run(RoundChoiceMatcher(config()).match(payload, product_code="COMBO", intent=requested(main="麦辣鸡腿堡", side="中薯")))
    assert exceeded.value.detail["code"] == "COMPONENT_NOT_FOUND"


def test_customization_is_resolved_only_from_the_selected_drink_choice():
    ice = {"items": [{"values": [
        {"code": "ICE", "name": "标准冰", "selectedQuantity": 1, "selectedKey": "0-1", "unselectedKey": "0-0", "unselectedQuantity": 0},
        {"code": "ICE", "name": "少冰", "selectedQuantity": 0, "selectedKey": "1-1", "unselectedKey": "1-0", "unselectedQuantity": 0},
    ]}]}
    spice = {"items": [{"values": [{"code": "SPICE", "name": "标准辣", "selectedQuantity": 1, "selectedKey": "0-1", "unselectedKey": "0-0", "unselectedQuantity": 0}]}]}
    payload = detail(
        round_("R1", [choice("A1", "麦辣鸡腿堡", modification=spice)]),
        round_("R2", [choice("C1", "中杯可乐", modification=ice)]),
    )
    result = run(RoundChoiceMatcher(config()).match(payload, product_code="COMBO", intent=requested(main="麦辣鸡腿堡", drink="中杯可乐", customizations=["可乐少冰"])))
    assert result.decision == "AUTO"
    assert result.resolved_meal
    values = result.resolved_meal.mcp_ready_items()[0]["modification"]["values"]
    ice_values = [value for value in values if value["code"] == "ICE"]
    assert {value["key"] for value in ice_values} == {"0-0", "1-1"}
    assert not any(value["code"] == "ICE" and value["key"] == "0-1" for value in values)


class StaticRanker:
    def __init__(self, rows):
        self.rows = rows

    async def rank(self, request_key, requested, candidates):
        return self.rows


def test_llm_round_and_product_codes_are_checked_and_confidence_gate_remains_enforced():
    payload = detail(round_("R1", [choice("A1", "麦辣鸡腿堡")]))
    low = RoundChoiceMatcher(config(), StaticRanker([RankedConfigurationCandidate("R1", "A1", 0.8, "too low")]))
    confirmation = run(low.match(payload, product_code="COMBO", intent=requested(main="麦辣鸡腿")))
    assert confirmation.decision == "CONFIRM"

    high = RoundChoiceMatcher(config(), StaticRanker([RankedConfigurationCandidate("R1", "A1", 0.96, "official choice")]))
    resolved = run(high.match(payload, product_code="COMBO", intent=requested(main="麦辣鸡腿")))
    assert resolved.decision == "AUTO"
    assert resolved.configuration_match["requests"]["main"]["method"] == "LLM"

    invalid_round = RoundChoiceMatcher(config(), StaticRanker([RankedConfigurationCandidate("R9", "A1", 0.99, "invented")]))
    with pytest.raises(BusinessError) as bad_round:
        run(invalid_round.match(payload, product_code="COMBO", intent=requested(main="麦辣鸡腿")))
    assert bad_round.value.detail["code"] == "LLM_INVALID_CANDIDATE"

    invalid_code = RoundChoiceMatcher(config(), StaticRanker([RankedConfigurationCandidate("R1", "FORGED", 0.99, "invented")]))
    with pytest.raises(BusinessError) as bad_code:
        run(invalid_code.match(payload, product_code="COMBO", intent=requested(main="麦辣鸡腿")))
    assert bad_code.value.detail["code"] == "LLM_INVALID_CANDIDATE"


def test_meal_detail_summary_contains_only_operational_round_choice_facts():
    summary = meal_detail_summary(detail(round_("R1", [choice("A1", "麦辣鸡腿堡", quantity=1, default=1)])))
    assert summary == {"rounds": [{"id": "R1", "name": None, "minQuantity": 1, "maxQuantity": 1, "choices": [{"name": "麦辣鸡腿堡", "code": "A1", "quantity": 1, "isDefault": True, "supportModify": False}]}]}
