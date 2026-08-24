from __future__ import annotations

import pytest

from app.integrations.mcd_mcp.normalizers import CandidateSelectionError, provider_product_code, provider_store_code, select_provider_candidate


STORES = [
    {"storeCode": "S1", "storeName": "一店"},
    {"storeCode": "S2", "storeName": "二店"},
    {"storeCode": "S3", "storeName": "三店"},
]
MEALS = [
    {"productCode": "P1", "productName": "套餐一"},
    {"productCode": "P2", "productName": "套餐二"},
]


def test_store_selection_handles_zero_one_and_interactive_multiple_candidates():
    with pytest.raises(CandidateSelectionError, match="no candidates"):
        select_provider_candidate([], code_getter=provider_store_code)
    assert select_provider_candidate(STORES[:1], code_getter=provider_store_code) == STORES[0]
    assert select_provider_candidate(STORES, code_getter=provider_store_code, selection_text="2") == STORES[1]


def test_store_selection_rejects_invalid_index_and_validates_store_code_against_candidates():
    with pytest.raises(CandidateSelectionError) as invalid_index:
        select_provider_candidate(STORES, code_getter=provider_store_code, selection_text="4")
    assert invalid_index.value.code == "INVALID_SELECTION"
    assert select_provider_candidate(STORES, code_getter=provider_store_code, specified_code="S2") == STORES[1]
    with pytest.raises(CandidateSelectionError) as missing_code:
        select_provider_candidate(STORES, code_getter=provider_store_code, specified_code="S9")
    assert missing_code.value.code == "SPECIFIED_CODE_NOT_FOUND"


def test_meal_selection_uses_the_same_candidate_validation_rules():
    with pytest.raises(CandidateSelectionError) as no_meals:
        select_provider_candidate([], code_getter=provider_product_code)
    assert no_meals.value.code == "NO_CANDIDATES"
    assert select_provider_candidate(MEALS[:1], code_getter=provider_product_code) == MEALS[0]
    assert select_provider_candidate(MEALS, code_getter=provider_product_code, selection_text="2") == MEALS[1]
    assert select_provider_candidate(MEALS, code_getter=provider_product_code, specified_code="P1") == MEALS[0]
    with pytest.raises(CandidateSelectionError) as invalid:
        select_provider_candidate(MEALS, code_getter=provider_product_code, selection_text="not-a-number")
    assert invalid.value.code == "INVALID_SELECTION"
