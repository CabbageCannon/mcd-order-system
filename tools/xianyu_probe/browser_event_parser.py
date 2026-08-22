from __future__ import annotations

import base64
import binascii
import gzip
import hashlib
import json
import re
from typing import Any

from event_summary import extract_interesting_fields, maybe_decode_embedded
from redaction import redact, sanitize_url, stable_hash


SCHEMA = "xianyu-browser-probe/v1"
ACCS_HOST = "msgacs.m.taobao.com"
ACCS_SERVICE_ID = "idlefish.xmsg"
MAX_LOCAL_PAYLOAD_BYTES = 1_000_000
MAX_RAW_PAYLOAD_CHARS = 350_000
ALLOWED_EVENT_TYPES = {
    "PAGE_HOOK_ACTIVE",
    "WS_OPEN",
    "WS_MESSAGE",
    "HTTP_RESPONSE",
    "ANALYTICS_BEACON",
    "CDP_TARGET_ATTACHED",
}
TARGET_HTTP_HOSTS = {
    "www.goofish.com",
    "mtop.taobao.com",
}
TARGET_HTTP_KEY_RE = re.compile(r"(idlemessage|message|order|item)", re.IGNORECASE)
MESSAGE_TEXT_KEY_RE = re.compile(r"(text|messageText|reminderContent|detailNotice|summary|contentText)", re.IGNORECASE)
CID_KEY_RE = re.compile(r"^(cid|conversationId|conversation|sessionId)$", re.IGNORECASE)
SENDER_KEY_RE = re.compile(r"(senderUserId|senderId|buyerId|buyerUserId|peerUserId)", re.IGNORECASE)


class BrowserEventError(ValueError):
    pass


def sha256_hex(value: str | bytes) -> str:
    payload = value if isinstance(value, bytes) else value.encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def validate_browser_event(event: Any) -> dict[str, Any]:
    if not isinstance(event, dict):
        raise BrowserEventError("event must be an object")
    if event.get("schema") != SCHEMA:
        raise BrowserEventError("unsupported event schema")
    event_type = event.get("event_type")
    if event_type not in ALLOWED_EVENT_TYPES:
        raise BrowserEventError("unsupported event type")
    if contains_control_field(event):
        raise BrowserEventError("control fields are not accepted")
    return event


def contains_control_field(value: Any) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in {"command", "script", "code", "action"}:
                return True
            if contains_control_field(item):
                return True
    elif isinstance(value, list):
        return any(contains_control_field(item) for item in value)
    return False


def normalize_browser_event(event: dict[str, Any]) -> dict[str, Any]:
    validate_browser_event(event)
    event_type = str(event["event_type"])
    base = sanitize_container({
        "schema": SCHEMA,
        "event_type": event_type,
        "timestamp": event.get("timestamp"),
        "source": event.get("source"),
        "page_url": event.get("page_url"),
        "ws_id": event.get("ws_id"),
        "ws_url": event.get("ws_url"),
        "is_accs": event.get("is_accs"),
        "direction": event.get("direction"),
        "endpoint": event.get("endpoint"),
        "api_name": event.get("api_name"),
        "status": event.get("status"),
        "beacon_name": event.get("beacon_name"),
        "method": event.get("method"),
    })

    parsed: dict[str, Any] = {}
    if event_type == "WS_MESSAGE":
        parsed = parse_ws_message_event(event)
    elif event_type == "HTTP_RESPONSE":
        parsed = parse_http_response_event(event)
    elif event_type == "ANALYTICS_BEACON":
        parsed = {"analytics_beacon": event.get("beacon_name") == "xianyu.pc_im.chat_msgcard_exp"}

    return {
        "event": {key: value for key, value in base.items() if value is not None},
        "parsed": parsed,
        "summary": build_browser_summary(base, parsed),
    }


def sanitize_container(value: Any, *, key: str | None = None) -> Any:
    if isinstance(value, dict):
        safe: dict[str, Any] = {}
        for item_key, item_value in value.items():
            lower = str(item_key).lower()
            if lower in {"headers", "requestheaders", "responseheaders", "cookie", "authorization"}:
                continue
            safe[str(item_key)] = sanitize_container(item_value, key=str(item_key))
        return safe
    if isinstance(value, list):
        return [sanitize_container(item, key=key) for item in value]
    if isinstance(value, str) and key and key.lower().endswith("url"):
        return sanitize_url(value)
    return redact(value, key=key)


def parse_ws_message_event(event: dict[str, Any]) -> dict[str, Any]:
    payload = event.get("payload")
    decoded_payload = decode_payload(payload)
    if decoded_payload.get("error"):
        return decoded_payload

    raw_bytes = decoded_payload.get("bytes")
    raw_text = decoded_payload.get("text")
    frame = parse_accs_frame(raw_text if isinstance(raw_text, str) else raw_bytes)
    if isinstance(frame, dict):
        frame["decodedData"] = maybe_decode_embedded(decode_accs_data(frame))
        frame["decodedExtHeader"] = decode_ext_headers(frame)
    summary = summarize_accs_frame(frame)
    return {
        "payload_kind": decoded_payload.get("kind"),
        "payload_length": decoded_payload.get("byte_length"),
        "payload_sha256": decoded_payload.get("sha256"),
        "frame": frame,
        "summary": summary,
    }


def parse_http_response_event(event: dict[str, Any]) -> dict[str, Any]:
    text = event.get("response_text")
    raw_text = text if isinstance(text, str) else ""
    if len(raw_text.encode("utf-8")) > MAX_LOCAL_PAYLOAD_BYTES:
        return {
            "response_rejected": "payload_too_large",
            "response_length": len(raw_text),
            "response_sha256": sha256_hex(raw_text),
        }
    parsed = parse_json_or_text(raw_text)
    parsed = maybe_decode_embedded(parsed)
    return {
        "endpoint": sanitize_url(str(event.get("endpoint") or "")) if event.get("endpoint") else None,
        "api_name": event.get("api_name"),
        "status": event.get("status"),
        "response_length": len(raw_text),
        "response_sha256": sha256_hex(raw_text) if raw_text else None,
        "business_fields": redact(extract_interesting_fields(parsed)),
    }


def decode_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"error": "payload_missing"}
    kind = payload.get("kind")
    if kind == "text":
        text = str(payload.get("text") or "")
        if len(text.encode("utf-8")) > MAX_LOCAL_PAYLOAD_BYTES:
            return {"error": "payload_too_large", "byte_length": len(text.encode("utf-8")), "sha256": sha256_hex(text)}
        return {"kind": "text", "text": text, "bytes": text.encode("utf-8"), "byte_length": len(text.encode("utf-8")), "sha256": sha256_hex(text)}
    if kind in {"arraybuffer", "blob", "base64"}:
        encoded = str(payload.get("base64") or "")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            return {"error": "invalid_base64", "byte_length": len(encoded)}
        if len(raw) > MAX_LOCAL_PAYLOAD_BYTES:
            return {"error": "payload_too_large", "byte_length": len(raw), "sha256": sha256_hex(raw)}
        text = decode_bytes_to_text(raw)
        return {"kind": kind, "text": text, "bytes": raw, "byte_length": len(raw), "sha256": sha256_hex(raw)}
    return {"error": "unsupported_payload_kind", "payload_kind": kind}


def decode_bytes_to_text(raw: bytes) -> str | None:
    candidate = raw
    if raw.startswith(b"\x1f\x8b"):
        try:
            candidate = gzip.decompress(raw)
        except gzip.BadGzipFile:
            return None
    try:
        return candidate.decode("utf-8")
    except UnicodeDecodeError:
        return None


def parse_accs_frame(raw: str | bytes | None) -> Any:
    if raw is None:
        return {"binary_length": 0, "binary_sha256": sha256_hex(b"")}
    if isinstance(raw, bytes):
        text = decode_bytes_to_text(raw)
        if text is None:
            return {
                "binary_length": len(raw),
                "binary_sha256": sha256_hex(raw),
                "binary_prefix_hex": raw[:16].hex(),
            }
        raw = text
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {
            "text_length": len(raw),
            "text_sha256": sha256_hex(raw),
            "text_prefix": raw[:80],
        }


def b64_decode_bytes(value: str) -> bytes:
    text = value.strip().replace("-", "+").replace("_", "/")
    text += "=" * (-len(text) % 4)
    return base64.b64decode(text)


def decode_accs_data(frame: dict[str, Any]) -> Any:
    data = frame.get("data")
    if not data:
        return None
    try:
        payload = b64_decode_bytes(str(data))
        if str(frame.get("compressType") or "").upper() == "GZIP":
            payload = gzip.decompress(payload)
        text = payload.decode("utf-8", errors="replace")
    except Exception as error:
        return {
            "_decode_error": type(error).__name__,
            "_data_length": len(str(data)),
            "_data_sha256": sha256_hex(str(data)),
        }
    return parse_json_or_text(text)


def decode_ext_headers(frame: dict[str, Any]) -> dict[str, Any]:
    ext = frame.get("extHeader")
    if not isinstance(ext, dict):
        return {}
    decoded: dict[str, Any] = {}
    for key, value in ext.items():
        if not isinstance(value, str):
            decoded[str(key)] = redact(value, key=str(key))
            continue
        try:
            text = b64_decode_bytes(value).decode("utf-8", errors="replace")
            decoded[str(key)] = parse_json_or_text(text)
        except Exception:
            decoded[str(key)] = {"_decode_error": True, "_hash": stable_hash(value)}
    return decoded


def parse_json_or_text(value: str) -> Any:
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def summarize_accs_frame(frame: Any) -> dict[str, Any]:
    if not isinstance(frame, dict):
        return {"frame_type": type(frame).__name__, "likely_message": False, "likely_trade_event": False}
    decoded_data = frame.get("decodedData")
    interesting = extract_interesting_fields(decoded_data if decoded_data is not None else frame)
    extracted = extract_business_fields(decoded_data if decoded_data is not None else frame)
    service_id = frame.get("serviceId")
    frame_type = frame.get("type")
    return {
        "protocol": frame.get("protocol"),
        "frame_type": frame_type,
        "serviceId": service_id,
        "message_type": first_value(extracted, "message_type"),
        "cid": first_value(extracted, "cid"),
        "sender_id": first_value(extracted, "sender_id"),
        "itemId": first_value(extracted, "itemId"),
        "orderNo": first_value(extracted, "orderNo"),
        "tradeId": first_value(extracted, "tradeId"),
        "message_text": first_value(extracted, "message_text") or first_value(extracted, "reminderContent"),
        "likely_message": bool(
            first_value(extracted, "message_text")
            or first_value(extracted, "reminderContent")
            or "reminderContent" in interesting
            or "contentType" in interesting
            or "messageType" in interesting
        ),
        "likely_trade_event": any(key.lower() in {"orderno", "orderid", "bizorderid", "tradeid", "status", "orderstatus", "tradestatus"} for key in interesting),
        "interesting_fields": redact(interesting),
        "business_fields": redact(extracted),
    }


def extract_business_fields(value: Any) -> dict[str, list[Any]]:
    found: dict[str, list[Any]] = {}

    def add(name: str, item: Any) -> None:
        if item in (None, ""):
            return
        found.setdefault(name, [])
        marker = json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
        if marker not in {json.dumps(existing, ensure_ascii=False, sort_keys=True, default=str) for existing in found[name]}:
            found[name].append(item)

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, item in node.items():
                key_text = str(key)
                if CID_KEY_RE.search(key_text):
                    add("cid", item)
                elif SENDER_KEY_RE.search(key_text):
                    add("sender_id", item)
                elif key_text in {"sellerId", "sellerUserId"}:
                    add("seller_id", item)
                elif key_text in {"itemId", "item_id"}:
                    add("itemId", item)
                elif key_text in {"title", "itemTitle", "item_title"}:
                    add("item_title", item)
                elif key_text in {"orderNo", "order_no", "orderId", "order_id", "bizOrderId"}:
                    add("orderNo", item)
                elif key_text in {"tradeId", "trade_id"}:
                    add("tradeId", item)
                elif key_text in {"sku", "skuId", "skuText"}:
                    add("sku", item)
                elif key_text in {"selectedProperties", "properties", "propertyValues"}:
                    add("selected_properties", item)
                elif key_text in {"amount", "price", "payAmount"}:
                    add("amount", item)
                elif key_text in {"status", "orderStatus", "tradeStatus", "payStatus"}:
                    add("status", item)
                elif key_text in {"reminderTitle"}:
                    add("reminderTitle", item)
                elif key_text in {"reminderContent", "reminderNotice"}:
                    add("reminderContent", item)
                elif key_text in {"messageType", "contentType", "type"}:
                    add("message_type", item)
                elif MESSAGE_TEXT_KEY_RE.search(key_text) and isinstance(item, str):
                    add("message_text", item)
                walk(item)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(value)
    return found


def first_value(fields: dict[str, list[Any]], key: str) -> Any | None:
    values = fields.get(key) or []
    if not values:
        return None
    first = redact(values[0], key=key)
    return first


def build_browser_summary(base: dict[str, Any], parsed: dict[str, Any]) -> dict[str, Any]:
    event_type = base.get("event_type")
    summary = {
        "type": "BROWSER_EVENT",
        "event_type": event_type,
        "timestamp": base.get("timestamp"),
        "source": base.get("source"),
        "endpoint": base.get("endpoint"),
        "api_name": base.get("api_name"),
        "status": base.get("status"),
        "beacon_name": base.get("beacon_name"),
        "ws_url": base.get("ws_url"),
        "is_accs": base.get("is_accs"),
        "likely_message": False,
        "likely_trade_event": False,
    }
    if event_type == "WS_MESSAGE":
        frame_summary = ((parsed.get("summary") or {}) if isinstance(parsed, dict) else {})
        summary.update({
            "protocol": frame_summary.get("protocol"),
            "frame_type": frame_summary.get("frame_type"),
            "serviceId": frame_summary.get("serviceId"),
            "message_type": frame_summary.get("message_type"),
            "cid": frame_summary.get("cid"),
            "sender_id": frame_summary.get("sender_id"),
            "itemId": frame_summary.get("itemId"),
            "orderNo": frame_summary.get("orderNo"),
            "tradeId": frame_summary.get("tradeId"),
            "message_text": frame_summary.get("message_text"),
            "likely_message": frame_summary.get("likely_message", False),
            "likely_trade_event": frame_summary.get("likely_trade_event", False),
            "interesting_fields": frame_summary.get("interesting_fields") or {},
            "business_fields": frame_summary.get("business_fields") or {},
            "payload_length": parsed.get("payload_length"),
            "payload_sha256": parsed.get("payload_sha256"),
        })
    elif event_type == "HTTP_RESPONSE":
        summary.update({
            "business_fields": parsed.get("business_fields") or {},
            "response_length": parsed.get("response_length"),
            "response_sha256": parsed.get("response_sha256"),
        })
    elif event_type == "ANALYTICS_BEACON":
        summary["analytics_beacon"] = parsed.get("analytics_beacon")
    return redact(summary)
