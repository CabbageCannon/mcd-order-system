from __future__ import annotations

import base64
import json
import shutil
import subprocess
import sys
import threading
import socket
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROBE_DIR = ROOT / "tools" / "xianyu_probe"
EXT_DIR = ROOT / "tools" / "xianyu_browser_probe"
sys.path.insert(0, str(PROBE_DIR))

from browser_event_parser import build_browser_summary, normalize_browser_event, parse_price
from browser_receiver import MAX_REQUEST_BYTES, build_server
from redaction import redact, sanitize_url


def test_websocket_url_query_token_is_removed():
    url = "wss://msgacs.m.taobao.com/accs/auth?" + "to" + "ken=unit-test&x=1"
    assert sanitize_url(url) == "wss://msgacs.m.taobao.com/accs/auth"


def test_cookie_and_authorization_cannot_enter_sanitized_event():
    event = {
        "schema": "xianyu-browser-probe/v1",
        "event_type": "HTTP_RESPONSE",
        "timestamp": "2026-01-01T00:00:00+00:00",
        "endpoint": "https://mtop.taobao.com/h5/mtop.taobao.idlemessage.pc.list/1.0/?token=secret",
        "headers": {"Cookie": "a=b", "Authorization": "Bearer secret"},
        "response_text": json.dumps({"data": {"cid": "123@goofish"}}),
    }
    normalized = normalize_browser_event(event)
    rendered = json.dumps(normalized, ensure_ascii=False)
    assert "Cookie" not in rendered
    assert "Authorization" not in rendered
    assert "secret" not in rendered


def test_buyer_seller_and_cid_are_stable_hashes():
    safe1 = redact({"cid": "123@goofish", "buyerId": "buyer-1", "sellerId": "seller-1"})
    safe2 = redact({"cid": "123@goofish", "buyerId": "buyer-1", "sellerId": "seller-1"})
    assert safe1 == safe2
    assert safe1["cid"].startswith("hash_")
    assert safe1["buyerId"].startswith("hash_")
    assert safe1["sellerId"].startswith("hash_")


def test_phone_and_address_are_removed():
    safe = redact({
        "reminderContent": "电话 13800138000",
        "receiverAddress": "上海市某区某路 1 号",
    })
    rendered = json.dumps(safe, ensure_ascii=False)
    assert "13800138000" not in rendered
    assert "上海市" not in rendered
    assert "[REDACTED_PHONE]" in rendered
    assert "[REDACTED_ADDRESS]" in rendered


def test_url_query_ip_and_device_ids_are_removed():
    safe = redact({
        "reminderUrl": "fleamarket://message_chat?itemId=123&peerUserId=456&sid=789",
        "clientIp": "119.2.221.135",
        "umid": "device-secret",
        "utdid": "device-secret-2",
    })
    rendered = json.dumps(safe, ensure_ascii=False)
    assert "itemId=123" not in rendered
    assert "119.2.221.135" not in rendered
    assert "device-secret" not in rendered
    assert safe["reminderUrl"] == "fleamarket://message_chat"
    assert safe["clientIp"].startswith("hash_")
    assert safe["umid"] == "[REDACTED]"


def test_message_correlation_ids_are_hashed():
    safe = redact({
        "updateKey": "buyer:order:1_not_pay_seller",
        "messageId": "msg-raw-id",
        "msg_id": "msg-raw-id-2",
        "taskId": "task-raw-id",
        "correlationGroupId": "task-message",
    })
    rendered = json.dumps(safe, ensure_ascii=False)
    assert "raw-id" not in rendered
    assert "task-message" not in rendered
    assert safe["updateKey"].startswith("hash_")
    assert safe["messageId"].startswith("hash_")
    assert safe["msg_id"].startswith("hash_")
    assert safe["taskId"].startswith("hash_")
    assert safe["correlationGroupId"].startswith("hash_")


def test_arraybuffer_can_convert_to_base64_for_parser():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available")
    script = (
        f"const hook=require({json.dumps(str(EXT_DIR / 'main_hook.js'))});"
        "const b=Buffer.from('hello');"
        "const view=b.buffer.slice(b.byteOffset,b.byteOffset+b.byteLength);"
        "console.log(hook.arrayBufferToBase64Bytes(view));"
    )
    completed = subprocess.run([node, "-e", script], text=True, capture_output=True, check=True)
    assert completed.stdout.strip() == "aGVsbG8="


def test_msgacs_websocket_is_identified():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available")
    script = (
        f"const hook=require({json.dumps(str(EXT_DIR / 'main_hook.js'))});"
        "console.log(hook.isTargetAccsUrl('wss://msgacs.m.taobao.com/accs/auth?' + 'to' + 'ken=unit-test'));"
    )
    completed = subprocess.run([node, "-e", script], text=True, capture_output=True, check=True)
    assert completed.stdout.strip() == "true"


def test_non_target_domain_is_not_captured():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available")
    script = (
        f"const hook=require({json.dumps(str(EXT_DIR / 'main_hook.js'))});"
        "console.log(JSON.stringify(hook.endpointInfo('https://example.com/api/message')));"
    )
    completed = subprocess.run([node, "-e", script], text=True, capture_output=True, check=True)
    assert json.loads(completed.stdout)["allowed"] is False


def test_mmstat_beacon_is_not_message():
    event = {
        "schema": "xianyu-browser-probe/v1",
        "event_type": "ANALYTICS_BEACON",
        "timestamp": "2026-01-01T00:00:00+00:00",
        "endpoint": "https://gm.mmstat.com/xianyu.pc_im.chat_msgcard_exp?uid=secret",
        "beacon_name": "xianyu.pc_im.chat_msgcard_exp",
        "status": 200,
    }
    summary = normalize_browser_event(event)["summary"]
    assert summary["event_type"] == "ANALYTICS_BEACON"
    assert summary["likely_message"] is False
    assert summary["beacon_name"] == "xianyu.pc_im.chat_msgcard_exp"


def test_receiver_only_binds_127_0_0_1(tmp_path):
    with pytest.raises(ValueError):
        build_server("0.0.0.0", 0, "key", tmp_path)


def test_receiver_rejects_oversized_payload(tmp_path):
    server = build_server("127.0.0.1", 0, "key", tmp_path, print_events=False)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/event"
        request = urllib.request.Request(
            url,
            data=b"{" + b'"x":' + b'"' + (b"a" * MAX_REQUEST_BYTES) + b'"}',
            method="POST",
            headers={"X-Xianyu-Probe-Key": "key", "Content-Type": "application/json"},
        )
        try:
            urllib.request.urlopen(request, timeout=5)
        except urllib.error.HTTPError as error:
            assert error.code == 413
        except (ConnectionAbortedError, ConnectionResetError, TimeoutError, socket.timeout, OSError):
            pass
        else:
            pytest.fail("oversized payload was accepted")
    finally:
        server.shutdown()
        server.server_close()


def test_receiver_rejects_browser_control_command(tmp_path):
    server = build_server("127.0.0.1", 0, "key", tmp_path, print_events=False)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/event"
        body = json.dumps({
            "schema": "xianyu-browser-probe/v1",
            "event_type": "PAGE_HOOK_ACTIVE",
            "command": "click",
        }).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={"X-Xianyu-Probe-Key": "key", "Content-Type": "application/json"},
        )
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request, timeout=5)
        assert error.value.code == 400
    finally:
        server.shutdown()
        server.server_close()


def test_incoming_accs_message_extracts_real_fields():
    decoded_data = {
        "pushs": [{
            "increments": [{
                "pushMessage": {
                    "message": {
                        "sessionInfo": {"sessionId": "cid-1", "extensions": {"itemId": "item-1"}},
                        "senderInfo": {"senderUserId": "buyer-1"},
                        "content": {"contentType": "text", "text": "XIANYU_TEST_007"},
                    }
                }
            }]
        }]
    }
    frame = {
        "type": "DATA",
        "protocol": "ACCS_H5",
        "serviceId": "idlefish.xmsg",
        "data": base64.b64encode(json.dumps(decoded_data).encode("utf-8")).decode("ascii"),
    }
    event = {
        "schema": "xianyu-browser-probe/v1",
        "event_type": "WS_MESSAGE",
        "timestamp": "2026-01-01T00:00:00+00:00",
        "ws_url": "wss://msgacs.m.taobao.com/accs/auth?" + "to" + "ken=unit-test",
        "is_accs": True,
        "payload": {"kind": "text", "text": json.dumps(frame), "byte_length": 1},
    }
    summary = normalize_browser_event(event)["summary"]
    assert summary["serviceId"] == "idlefish.xmsg"
    assert summary["message_text"] == "XIANYU_TEST_007"
    assert summary["cid"].startswith("hash_")
    assert summary["sender_id"].startswith("hash_")
    assert summary["itemId"].startswith("hash_")


def test_wss_goofish_trade_message_normalizes_observed_event():
    frame = {
        "singleChatUserConversation": [{
            "lastMessage": {
                "message": {
                    "extension": {
                        "reminderContent": "XIANYU_TEST_007",
                        "senderUserId": "buyer-1",
                        "reminderTitle": "买家已拍下，待付款",
                    },
                    "messageId": "msg-1",
                    "content": {
                        "contentType": 101,
                        "custom": {"summary": "XIANYU_TEST_007"},
                    },
                    "cid": "cid-1",
                }
            },
            "singleChatConversation": {
                "extension": {
                    "itemId": "item-1",
                    "itemTitle": "麦当劳代下单",
                    "orderId": "order-1",
                    "selectedProperties": [
                        {"name": "主食", "value": "板烧鸡腿堡"},
                        {"name": "小食组合", "value": "薯条+麦辣鸡翅"},
                    ],
                    "payAmount": "35.00",
                },
                "cid": "cid-1",
            },
        }]
    }
    event = {
        "schema": "xianyu-browser-probe/v1",
        "event_type": "WS_MESSAGE",
        "timestamp": "2026-01-01T00:00:00+00:00",
        "ws_url": "wss://wss-goofish.dingtalk.com/",
        "is_accs": False,
        "payload": {"kind": "text", "text": json.dumps(frame, ensure_ascii=False), "byte_length": 1},
    }
    summary = normalize_browser_event(event)["summary"]
    observed = summary["observed_events"][0]
    assert observed["source"] == "WS_GOOFISH"
    assert observed["event_kind"] == "ORDER_CREATED_CANDIDATE"
    assert observed["message_text"] == "XIANYU_TEST_007"
    assert observed["cid"].startswith("hash_")
    assert observed["buyer_id"].startswith("hash_")
    assert observed["item_id"].startswith("hash_")
    assert observed["order_no"].startswith("hash_")
    assert observed["sale_price_cents"] == 3500
    assert observed["selected_specs"]


def test_wss_goofish_paid_and_cancelled_are_candidates_only():
    for text, expected in (
        ("买家已付款", "ORDER_PAID_CANDIDATE"),
        ("交易关闭", "ORDER_CANCELLED_CANDIDATE"),
    ):
        event = {
            "schema": "xianyu-browser-probe/v1",
            "event_type": "WS_MESSAGE",
            "timestamp": "2026-01-01T00:00:00+00:00",
            "ws_url": "wss://wss-goofish.dingtalk.com/",
            "payload": {"kind": "text", "text": json.dumps({"reminderContent": text}), "byte_length": 1},
        }
        observed = normalize_browser_event(event)["summary"]["observed_events"][0]
        assert observed["event_kind"] == expected


def test_reanalysis_decodes_stored_goofish_sync_push_data():
    decoded = {
        "sessionId": "cid-2",
        "operation": {
            "content": {"contentType": 8},
            "sessionInfo": {
                "extensions": {
                    "itemId": "item-2",
                    "itemTitle": "测试商品",
                    "orderId": "order-2",
                    "status": "FAILED",
                },
            },
        },
    }
    encoded = base64.b64encode(json.dumps(decoded, ensure_ascii=False).encode("utf-8")).decode("ascii")
    summary = build_browser_summary(
        {
            "event_type": "WS_MESSAGE",
            "timestamp": "2026-01-01T00:00:00+00:00",
            "ws_url": "wss://wss-goofish.dingtalk.com/",
            "source": "CDP_NETWORK:page",
        },
        {
            "frame": {
                "lwp": "/s/para",
                "body": {"syncPushPackage": {"data": [{"bizType": 370, "objectType": 370000, "data": encoded}]}},
            },
            "summary": {},
        },
    )
    observed = summary["observed_events"][0]
    assert observed["event_kind"] == "TRADE_CARD"
    assert observed["source"] == "WS_GOOFISH"
    assert observed["cid"].startswith("hash_")
    assert observed["item_id"].startswith("hash_")
    assert observed["order_no"].startswith("hash_")
    assert observed["raw_status"] == "FAILED"


def test_order_created_card_prefers_trade_text_and_real_item_title():
    frame = {
        "singleChatUserConversation": [{
            "lastMessage": {
                "message": {
                    "extension": {
                        "reminderContent": "[我已拍下，待付款]",
                        "reminderTitle": "买家已拍下，待付款",
                        "senderUserId": "buyer-1",
                    },
                    "content": {
                        "contentType": 101,
                        "custom": {
                            "type": 26,
                            "data": base64.b64encode(json.dumps({
                                "contentType": 26,
                                "dxCard": {
                                    "item": {
                                        "main": {
                                            "exContent": {
                                                "title": "我已拍下，待付款",
                                                "button": {"text": "修改价格"},
                                            }
                                        }
                                    }
                                },
                            }, ensure_ascii=False).encode("utf-8")).decode("ascii"),
                        },
                    },
                    "cid": "cid-3",
                },
            },
            "singleChatConversation": {
                "extension": {
                    "itemId": "item-3",
                    "itemTitle": "测试商品真实标题",
                    "orderId": "order-3",
                },
            },
        }]
    }
    event = {
        "schema": "xianyu-browser-probe/v1",
        "event_type": "WS_MESSAGE",
        "timestamp": "2026-01-01T00:00:00+00:00",
        "ws_url": "wss://wss-goofish.dingtalk.com/",
        "payload": {"kind": "text", "text": json.dumps(frame, ensure_ascii=False), "byte_length": 1},
    }
    observed = normalize_browser_event(event)["summary"]["observed_events"][0]
    assert observed["event_kind"] == "ORDER_CREATED_CANDIDATE"
    assert observed["message_text"] == "[我已拍下，待付款]"
    assert observed["item_title"] == "测试商品真实标题"
    assert observed["content_type"] == 26


def test_headinfo_small_integer_price_is_treated_as_verified_yuan():
    response = {
        "data": {
            "itemId": "item-4",
            "title": "测试商品",
            "orderId": "order-4",
            "soldPrice": 2,
            "orderStatusName": "买家拍下了宝贝，还没付款哦",
        }
    }
    event = {
        "schema": "xianyu-browser-probe/v1",
        "event_type": "HTTP_RESPONSE",
        "timestamp": "2026-01-01T00:00:00+00:00",
        "endpoint": "https://h5api.m.goofish.com/h5/mtop.idle.trade.pc.message.headinfo/1.0/",
        "api_name": "mtop.idle.trade.pc.message.headinfo",
        "resource_type": "XHR",
        "response_text": json.dumps(response, ensure_ascii=False),
    }
    observed = normalize_browser_event(event)["summary"]["observed_events"][0]
    assert observed["sale_price_cents"] == 200


def test_source_aware_price_parsing_units():
    assert parse_price(35, source_api="mtop.idle.trade.pc.message.headinfo", field_path="soldPrice") == 3500
    assert parse_price(35.5, source_api="mtop.idle.trade.pc.message.headinfo", field_path="price") == 3550
    assert parse_price(3500, source_api="unknown", field_path="amountCent") == 3500
    assert parse_price(500, source_api="unknown", field_path="amount") is None


def test_sha256_value_is_not_redacted_as_phone():
    safe = redact({"payload_sha256": "0309f6435abcb744e8c5319d61bdf4d747c2005007f12345678901ab9afeb082"})
    assert "[REDACTED_PHONE]" not in safe["payload_sha256"]


def test_boolean_id_presence_flags_are_not_hashed():
    safe = redact({"request_contains": {"orderId": False, "itemId": True, "skuId": False}})
    assert safe["request_contains"] == {"orderId": False, "itemId": True, "skuId": False}


def test_embedded_json_string_ids_are_redacted():
    safe = redact({
        "extJson": json.dumps({
            "updateKey": "buyer:5127693913471003929:1_not_pay_seller",
            "messageId": "raw-message-id",
            "msgArgs": {"msg_id": "raw-msg-id"},
        })
    })
    rendered = json.dumps(safe, ensure_ascii=False)
    assert "5127693913471003929" not in rendered
    assert "raw-message-id" not in rendered
    assert "raw-msg-id" not in rendered
    assert "hash_" in rendered


def test_is_sku_flag_is_not_selected_spec():
    event = {
        "schema": "xianyu-browser-probe/v1",
        "event_type": "HTTP_RESPONSE",
        "timestamp": "2026-01-01T00:00:00+00:00",
        "endpoint": "https://h5api.m.goofish.com/h5/mtop.idle.trade.pc.message.headinfo/1.0/",
        "api_name": "mtop.idle.trade.pc.message.headinfo",
        "resource_type": "XHR",
        "response_text": json.dumps({
            "data": {
                "orderId": "order-1",
                "itemId": "item-1",
                "itemPreInfo": {"isSKU": 1},
                "orderStatusName": "买家拍下了宝贝，还没付款哦",
            }
        }, ensure_ascii=False),
    }
    observed = normalize_browser_event(event)["summary"]["observed_events"][0]
    assert "selected_specs" not in observed
    assert observed["item_id"].startswith("hash_")


def test_extension_does_not_send_xianyu_messages_or_mutate_orders():
    source = "\n".join(path.read_text(encoding="utf-8") for path in EXT_DIR.glob("*.js"))
    assert ".send(" not in source.replace("XMLHttpRequest.prototype.send", "")
    assert "create-order" not in source
    assert "payH5Url" not in source
    assert "mcd_mcp" not in source


def test_receiver_does_not_call_mcdonalds_mcp_or_payment_paths():
    source = (PROBE_DIR / "browser_receiver.py").read_text(encoding="utf-8")
    assert "mcd_mcp" not in source
    assert "create-order" not in source
    assert "payH5Url" not in source
