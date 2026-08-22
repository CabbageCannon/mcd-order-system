from __future__ import annotations

import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PROBE_DIR = ROOT / "tools" / "xianyu_probe"
sys.path.insert(0, str(PROBE_DIR))

from sku_discovery import analyze_raw, resolve_selected_specs


def test_resolve_selected_specs_from_order_api_direct():
    order = {
        "orderId": "order-1",
        "itemId": "item-1",
        "skuId": "sku-1",
        "selectedProperties": [
            {"name": "主食", "value": "板烧鸡腿堡"},
            {"name": "小食组合", "value": "中薯+麦辣鸡翅"},
        ],
    }
    result = resolve_selected_specs(order)
    assert result["mode"] == "order_api_direct"
    assert result["selected_sku_id"].startswith("hash_")
    assert {"name": "主食", "value": "板烧鸡腿堡"} in result["selected_specs"]
    assert {"name": "小食组合", "value": "中薯+麦辣鸡翅"} in result["selected_specs"]


def test_resolve_selected_specs_from_order_sku_id_and_item_map():
    order = {"orderId": "order-1", "skuId": "sku-selected"}
    item = {
        "itemId": "item-1",
        "skuMap": {
            "sku-selected": {
                "skuId": "sku-selected",
                "properties": [
                    {"propertyName": "饮料", "propertyValue": "可乐"},
                    {"propertyName": "小食", "propertyValue": "薯条"},
                ],
            }
        },
    }
    result = resolve_selected_specs(order, item)
    assert result["mode"] == "order_sku_id_plus_item_sku_map"
    assert result["selected_sku_id"].startswith("hash_")
    assert {"name": "饮料", "value": "可乐"} in result["selected_specs"]
    assert {"name": "小食", "value": "薯条"} in result["selected_specs"]


def test_sku_discovery_timeline_is_redacted_and_reports_specs(tmp_path):
    raw = tmp_path / "raw-local.jsonl"
    response = {
        "data": {
            "orderId": "order-secret",
            "itemId": "item-secret",
            "skuId": "sku-secret",
            "selectedProperties": [{"name": "主食", "value": "板烧鸡腿堡"}],
            "soldPrice": 35,
        }
    }
    raw.write_text(
        json.dumps({
            "type": "BROWSER_EVENT_RAW",
            "timestamp": "2026-01-01T00:00:00+00:00",
            "frame_index": 1,
            "event": {
                "event_type": "HTTP_RESPONSE",
                "endpoint": "https://h5api.m.goofish.com/h5/mtop.idle.trade.pc.order.detail/1.0/",
                "api_name": "mtop.idle.trade.pc.order.detail",
                "method": "POST",
                "resource_type": "XHR",
                "status": 200,
            },
            "local_raw": {
                "request_post_data": json.dumps({"orderId": "order-secret"}),
                "response_text": json.dumps(response, ensure_ascii=False),
            },
        }, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    result = analyze_raw(raw)
    rendered = json.dumps(result, ensure_ascii=False, default=str)
    assert result["selected_sku_id"] is True
    assert result["selected_specification_names"] is True
    assert result["selected_specification_values"] is True
    assert result["timeline"][0]["request_contains"]["orderId"] is True
    assert result["timeline"][0]["selected_sku_id"].startswith("hash_")
    assert "order-secret" not in rendered
    assert "sku-secret" not in rendered


def test_sku_discovery_does_not_treat_is_sku_as_selected_spec(tmp_path):
    raw = tmp_path / "raw-local.jsonl"
    response = {
        "data": {
            "orderId": "order-secret",
            "itemId": "item-secret",
            "itemPreInfo": {"isSKU": 1},
            "soldPrice": 6,
        }
    }
    raw.write_text(
        json.dumps({
            "type": "BROWSER_EVENT_RAW",
            "timestamp": "2026-01-01T00:00:00+00:00",
            "frame_index": 1,
            "event": {
                "event_type": "HTTP_RESPONSE",
                "endpoint": "https://h5api.m.goofish.com/h5/mtop.idle.trade.pc.message.headinfo/1.0/",
                "api_name": "mtop.idle.trade.pc.message.headinfo",
                "method": "POST",
                "resource_type": "XHR",
                "status": 200,
            },
            "local_raw": {
                "request_post_data": json.dumps({"orderId": "order-secret"}),
                "response_text": json.dumps(response, ensure_ascii=False),
            },
        }, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    result = analyze_raw(raw)
    assert result["selected_sku_id"] is False
    assert result["selected_specification_names"] is False
    assert result["selected_specification_values"] is False
    assert result["timeline"][0]["selected_specs"] == []
