from __future__ import annotations

import base64
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROBE_DIR = ROOT / "tools" / "xianyu_probe"
sys.path.insert(0, str(PROBE_DIR))

from cdp_network_probe import (
    ANALYTICS_NAME,
    host_matches,
    is_accs_websocket,
    is_analytics_beacon,
    is_target_websocket,
    payload_from_cdp_frame,
    should_fetch_body,
)
from browser_event_parser import normalize_browser_event
from analyze_events import analyze
from redaction import sanitize_url


def test_cdp_sanitizes_accs_url_query():
    url = "wss://msgacs.m.taobao.com/accs/auth?" + "to" + "ken=unit-test"
    assert sanitize_url(url) == "wss://msgacs.m.taobao.com/accs/auth"
    assert is_accs_websocket(url) is True
    assert is_target_websocket(url) is True


def test_cdp_recognizes_old_goofish_websocket_too():
    assert is_target_websocket("wss://wss-goofish.dingtalk.com/") is True
    assert is_accs_websocket("wss://wss-goofish.dingtalk.com/") is False


def test_cdp_http_body_allowlist_is_message_order_item_only():
    assert should_fetch_body("https://mtop.taobao.com/h5/mtop.taobao.idlemessage.pc.list/1.0/?api=mtop.taobao.idlemessage.pc.list", "XHR")
    assert should_fetch_body("https://h5api.m.goofish.com/h5/mtop.taobao.idlemessage.pc.session.sync/3.0/", "XHR")
    assert should_fetch_body("https://h5api.m.goofish.com/h5/mtop.taobao.idlemessage.pc.session.sync/3.0/", "Script")
    assert should_fetch_body("https://h5api.m.goofish.com/h5/mtop.idle.trade.pc.detail/1.0/", "XHR")
    assert should_fetch_body("https://h5api.m.goofish.com/h5/mtop.taobao.idle.item.sku.detail/1.0/", "XHR")
    assert should_fetch_body("https://www.goofish.com/api/order/detail", "fetch")
    assert should_fetch_body("https://www.goofish.com/api/item/detail", "fetch")
    assert not should_fetch_body("https://www.goofish.com/api/user/profile", "fetch")
    assert not should_fetch_body("https://example.com/api/message", "fetch")
    assert not should_fetch_body("https://mtop.taobao.com/h5/mtop.taobao.idlemessage.pc.list/1.0/", "Image")


def test_cdp_discovery_hosts_are_limited_to_goofish_taobao_mmstat():
    assert host_matches("https://www.goofish.com/")
    assert host_matches("https://mtop.taobao.com/")
    assert host_matches("https://gm.mmstat.com/xianyu.pc_im.chat_msgcard_exp")
    assert not host_matches("https://example.com/api/message")


def test_cdp_mmstat_beacon_is_analytics_only():
    url = f"https://gm.mmstat.com/{ANALYTICS_NAME}?x=1"
    assert is_analytics_beacon(url) is True
    assert not should_fetch_body(url, "XHR")


def test_cdp_binary_websocket_frame_is_forwarded_as_base64():
    payload = base64.b64encode(b"hello").decode("ascii")
    converted = payload_from_cdp_frame({"opcode": 2, "payloadData": payload})
    assert converted["kind"] == "base64"
    assert converted["base64"] == payload


def test_cdp_script_is_read_only_and_has_no_order_or_payment_paths():
    source = (PROBE_DIR / "cdp_network_probe.py").read_text(encoding="utf-8")
    assert "create-order" not in source
    assert "payH5Url" not in source
    assert "mcd_mcp" not in source
    assert "Input.dispatch" not in source
    assert "Runtime.evaluate" not in source
    assert "Network.setRequestInterception" not in source


def test_cdp_refuses_non_local_devtools_host():
    source = (PROBE_DIR / "cdp_network_probe.py").read_text(encoding="utf-8")
    assert "Refusing to connect to a non-local Chrome DevTools host" in source


def test_cdp_target_attached_event_is_sanitized():
    normalized = normalize_browser_event({
        "schema": "xianyu-browser-probe/v1",
        "event_type": "CDP_TARGET_ATTACHED",
        "timestamp": "2026-01-01T00:00:00+00:00",
        "source": "CDP_NETWORK:page",
        "page_url": "https://www.goofish.com/im?token=unit-test",
        "endpoint": "https://www.goofish.com/im?token=unit-test",
    })
    rendered = str(normalized)
    assert "token=unit-test" not in rendered
    assert normalized["summary"]["event_type"] == "CDP_TARGET_ATTACHED"


def test_analysis_matches_nested_xianyu_test_message():
    result = analyze([
        {
            "type": "BROWSER_EVENT",
            "event_type": "WS_MESSAGE",
            "timestamp": "2026-01-01T00:00:00+00:00",
            "business_fields": {"reminderContent": ["XIANYU_TEST_007"]},
        }
    ])
    assert result["xianyu_test_007_matched"] is True
