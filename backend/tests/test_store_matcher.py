from __future__ import annotations

import asyncio

from app.services.store_matcher import StoreCandidateMatcher


STORES = [
    {"storeCode": "A", "name": "麦当劳广州五山餐厅", "address": "岳洲路42号"},
    {"storeCode": "B", "name": "麦当劳天河北高科大厦餐厅", "address": "天河北"},
    {"storeCode": "C", "name": "麦当劳华师餐厅", "address": "五山路"},
]


def test_store_unique_lexical_match_auto_selects_official_candidate():
    result = asyncio.run(StoreCandidateMatcher().match("五山", STORES))
    assert result.decision == "AUTO"
    assert result.method == "LEXICAL"
    assert result.selected_store_code == "A"
    assert result.confidence >= 0.92


def test_store_ambiguous_match_requires_confirmation():
    stores = [
        {"storeCode": "A", "name": "麦当劳广州五山餐厅"},
        {"storeCode": "B", "name": "麦当劳五山地铁站餐厅"},
    ]
    result = asyncio.run(StoreCandidateMatcher().match("五山", stores))
    assert result.decision == "CONFIRM"
    assert result.selected_store_code is None


def test_store_exact_match_auto_selects():
    result = asyncio.run(StoreCandidateMatcher().match("广州五山", STORES))
    assert result.decision == "AUTO"
    assert result.selected_store_code == "A"


def test_store_matcher_without_llm_never_fails_when_not_clear():
    result = asyncio.run(StoreCandidateMatcher(ranker=None).match("天河", STORES))
    assert result.decision in {"AUTO", "CONFIRM"}
