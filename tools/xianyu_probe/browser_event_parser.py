from __future__ import annotations

import base64
import binascii
import gzip
import hashlib
import json
import re
from typing import Any, TypedDict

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
    "h5api.m.goofish.com",
    "mtop.taobao.com",
}
TARGET_HTTP_KEY_RE = re.compile(r"(idlemessage|message|trade|order|detail|item|sku)", re.IGNORECASE)
MESSAGE_TEXT_KEY_RE = re.compile(r"(text|messageText|reminderContent|detailNotice|summary|contentText)", re.IGNORECASE)
CID_KEY_RE = re.compile(r"^(cid|conversationId|conversation|sessionId)$", re.IGNORECASE)
SENDER_KEY_RE = re.compile(r"(senderUserId|senderId|buyerId|buyerUserId|peerUserId)", re.IGNORECASE)
SPEC_KEY_RE = re.compile(
    r"(sku|skuId|skuInfo|skuText|skuName|spec|specs|specification|property|properties|prop|propId|propValue|propertyName|propertyValue|selected|selectedSku|selectedProperties|attr|attrs|attribute|attributes|variation|variant|model|规格|款式|型号)",
    re.IGNORECASE,
)
PRICE_KEY_RE = re.compile(r"(salePrice|payAmount|paidAmount|actualAmount|actualPaid|orderAmount|totalAmount|price|amount|fee)", re.IGNORECASE)
STATUS_KEY_RE = re.compile(r"(status|orderStatus|tradeStatus|payStatus|rawStatus|redReminder|reminderTitle|reminderContent|detailNotice|summary)", re.IGNORECASE)
ORDER_CREATED_RE = re.compile(r"(拍下|待付款|待支付|未付款|等待买家付款|买家已拍下)", re.IGNORECASE)
ORDER_PAID_RE = re.compile(r"(已付款|已支付|付款成功|买家已付款|待发货|待履约)", re.IGNORECASE)
ORDER_CANCELLED_RE = re.compile(r"(取消|已取消|交易关闭|已关闭|关闭交易)", re.IGNORECASE)
ORDER_FIELD_RE = re.compile(r"(order|trade|bizOrder|orderNo|orderId|tradeId|订单)", re.IGNORECASE)
ITEM_FIELD_RE = re.compile(r"(item|auction|goods|product|宝贝|商品)", re.IGNORECASE)
SKU_FIELD_RE = re.compile(r"(sku|skuId|skuInfo|skuText|skuName)", re.IGNORECASE)
PROPERTY_FIELD_RE = re.compile(r"(spec|property|properties|prop|selected|attr|attribute|variation|variant|model|规格|款式|型号)", re.IGNORECASE)
KNOWN_YUAN_PRICE_FIELDS = {
    ("mtop.idle.trade.pc.message.headinfo", "soldprice"),
    ("mtop.idle.trade.pc.message.headinfo", "price"),
    ("ws_goofish", "payamount"),
}
SKU_FLAG_KEYS = {"issku", "is_sku"}


class BrowserEventError(ValueError):
    pass


class ObservedXianyuEvent(TypedDict, total=False):
    event_kind: str
    timestamp: str
    message_id: str
    cid: str
    sender_id: str
    buyer_id: str
    item_id: str
    item_title: str
    order_no: str
    order_id: str
    trade_id: str
    selected_specs: list[dict[str, Any]]
    sale_price_cents: int
    raw_status: Any
    message_type: Any
    content_type: Any
    message_text: str
    source: str
    evidence: dict[str, Any]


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
        "resource_type": event.get("resource_type"),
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
        if "wss-goofish.dingtalk.com" in str(event.get("ws_url") or ""):
            frame = maybe_decode_embedded(frame)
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
    request_summary = summarize_request_payload(event.get("request_post_data"))
    if len(raw_text.encode("utf-8")) > MAX_LOCAL_PAYLOAD_BYTES:
        return {
            "response_rejected": "payload_too_large",
            "response_length": len(raw_text),
            "response_sha256": sha256_hex(raw_text),
            "request_contains": request_summary,
        }
    parsed = parse_json_or_text(raw_text)
    parsed = maybe_decode_embedded(parsed)
    return {
        "endpoint": sanitize_url(str(event.get("endpoint") or "")) if event.get("endpoint") else None,
        "api_name": event.get("api_name"),
        "status": event.get("status"),
        "request_contains": request_summary,
        "response_contains": summarize_field_presence(parsed),
        "response_length": len(raw_text),
        "response_sha256": sha256_hex(raw_text) if raw_text else None,
        "business_fields": redact({**extract_interesting_fields(parsed), **extract_business_fields(parsed)}),
    }


def summarize_request_payload(value: Any) -> dict[str, bool]:
    parsed = parse_possible_payload(value)
    return {
        "orderId": contains_matching_key(parsed, ORDER_FIELD_RE),
        "itemId": contains_matching_key(parsed, ITEM_FIELD_RE),
        "skuId": contains_matching_key(parsed, SKU_FIELD_RE),
    }


def parse_possible_payload(value: Any) -> Any:
    if not isinstance(value, str) or not value.strip():
        return {}
    parsed = parse_json_or_text(value)
    if parsed is value:
        return value
    return maybe_decode_embedded(parsed)


def contains_matching_key(value: Any, pattern: re.Pattern[str]) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if pattern.search(str(key)):
                return True
            if contains_matching_key(item, pattern):
                return True
    elif isinstance(value, list):
        return any(contains_matching_key(item, pattern) for item in value)
    return False


def summarize_field_presence(value: Any) -> dict[str, Any]:
    paths = collect_field_paths(value)
    return {
        "order_fields": [path for path in paths if ORDER_FIELD_RE.search(path)][:40],
        "item_fields": [path for path in paths if ITEM_FIELD_RE.search(path)][:40],
        "sku_fields": [path for path in paths if SKU_FIELD_RE.search(path)][:40],
        "property_fields": [path for path in paths if PROPERTY_FIELD_RE.search(path)][:40],
    }


def collect_field_paths(value: Any) -> list[str]:
    paths: list[str] = []

    def walk(node: Any, path: str = "") -> None:
        if isinstance(node, dict):
            for key, item in node.items():
                child_path = f"{path}.{key}" if path else str(key)
                paths.append(child_path)
                walk(item, child_path)
        elif isinstance(node, list):
            for index, item in enumerate(node[:50]):
                walk(item, f"{path}[{index}]")

    walk(value)
    return paths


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
        "message_text": first_value(extracted, "reminderContent") or first_value(extracted, "message_text"),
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
                elif key_text in {"messageId", "message_id", "messageUuid", "msgId"}:
                    add("message_id", item)
                elif key_text in {"buyerId", "buyerUserId", "peerUserId"}:
                    add("buyer_id", item)
                elif key_text.lower() in SKU_FLAG_KEYS:
                    add("isSKU", item)
                elif key_text in {"sku", "skuText", "skuName", "skuInfo"}:
                    add("sku", item)
                elif key_text in {"skuId", "sku_id", "selectedSku", "selectedSkuId"}:
                    add("skuId", item)
                elif key_text in {"contentType"}:
                    add("content_type", item)
                    add("message_type", item)
                elif is_selected_spec_key(key_text):
                    add("selected_properties", item)
                elif key_text in {"amount", "price", "payAmount"} or PRICE_KEY_RE.search(key_text):
                    add("amount", item)
                elif key_text in {"status", "orderStatus", "tradeStatus", "payStatus"} or STATUS_KEY_RE.search(key_text):
                    add("status", item)
                    add("raw_status", item)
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


def is_selected_spec_key(key_text: str) -> bool:
    lower = key_text.lower()
    if lower in SKU_FLAG_KEYS:
        return False
    if lower in {"skuid", "sku_id", "selectedskuid"}:
        return False
    return key_text in {"selectedProperties", "properties", "propertyValues"} or bool(SPEC_KEY_RE.search(key_text))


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
        if "wss-goofish.dingtalk.com" in str(base.get("ws_url") or "") and isinstance(parsed.get("frame"), dict):
            frame_summary = summarize_accs_frame(maybe_decode_embedded(parsed["frame"]))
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
            "request_contains": parsed.get("request_contains") or {},
            "response_contains": parsed.get("response_contains") or {},
            "response_length": parsed.get("response_length"),
            "response_sha256": parsed.get("response_sha256"),
        })
    elif event_type == "ANALYTICS_BEACON":
        summary["analytics_beacon"] = parsed.get("analytics_beacon")
    summary["observed_events"] = build_observed_xianyu_events(summary)
    return redact(summary)


def build_observed_xianyu_events(summary: dict[str, Any]) -> list[ObservedXianyuEvent]:
    event_type = summary.get("event_type")
    if event_type not in {"WS_MESSAGE", "HTTP_RESPONSE"}:
        return []
    fields = summary.get("business_fields") if isinstance(summary.get("business_fields"), dict) else {}
    interesting = summary.get("interesting_fields") if isinstance(summary.get("interesting_fields"), dict) else {}
    combined = {**interesting, **fields}
    event_kind = classify_observed_event(summary, combined)
    if event_kind == "UNKNOWN" and not combined:
        return []
    source = classify_source(summary)
    observed: ObservedXianyuEvent = {
        "event_kind": event_kind,
        "timestamp": summary.get("timestamp"),
        "message_id": first_from_fields(combined, "message_id"),
        "cid": summary.get("cid") or first_from_fields(combined, "cid"),
        "sender_id": summary.get("sender_id") or first_from_fields(combined, "sender_id"),
        "buyer_id": first_from_fields(combined, "buyer_id") or summary.get("sender_id") or first_from_fields(combined, "sender_id"),
        "item_id": summary.get("itemId") or first_from_fields(combined, "itemId"),
        "item_title": preferred_item_title(values_from_fields(combined, "item_title")),
        "order_no": summary.get("orderNo") or first_from_fields(combined, "orderNo"),
        "order_id": summary.get("orderNo") or first_from_fields(combined, "orderNo"),
        "trade_id": summary.get("tradeId") or first_from_fields(combined, "tradeId"),
        "selected_specs": normalize_selected_specs(values_from_fields(combined, "selected_properties") + values_from_fields(combined, "sku")),
        "sale_price_cents": infer_sale_price_cents(summary, combined),
        "raw_status": first_from_fields(combined, "raw_status") or first_from_fields(combined, "status"),
        "message_type": summary.get("message_type") or first_from_fields(combined, "message_type"),
        "content_type": preferred_content_type(values_from_fields(combined, "content_type")),
        "message_text": preferred_message_text(summary, combined),
        "source": source,
        "evidence": build_evidence(summary, combined),
    }
    return [drop_empty(observed)]


def classify_source(summary: dict[str, Any]) -> str:
    ws_url = str(summary.get("ws_url") or "")
    if "wss-goofish.dingtalk.com" in ws_url:
        return "WS_GOOFISH"
    if summary.get("event_type") == "HTTP_RESPONSE":
        return "MTOP"
    if summary.get("is_accs"):
        return "WS_ACCS"
    return "UNKNOWN"


def classify_observed_event(summary: dict[str, Any], fields: dict[str, Any]) -> str:
    haystack = json.dumps({
        "message_text": summary.get("message_text"),
        "fields": fields,
    }, ensure_ascii=False, default=str)
    if ORDER_PAID_RE.search(haystack):
        return "ORDER_PAID_CANDIDATE"
    if ORDER_CREATED_RE.search(haystack):
        return "ORDER_CREATED_CANDIDATE"
    if ORDER_CANCELLED_RE.search(haystack):
        return "ORDER_CANCELLED_CANDIDATE"
    if any(key in fields for key in ("orderNo", "tradeId", "amount", "status")):
        return "TRADE_CARD"
    if summary.get("message_text") or "reminderContent" in fields or "message_text" in fields:
        return "MESSAGE"
    return "UNKNOWN"


def values_from_fields(fields: dict[str, Any], key: str) -> list[Any]:
    value = fields.get(key)
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def first_from_fields(fields: dict[str, Any], key: str) -> Any | None:
    values = values_from_fields(fields, key)
    return values[0] if values else None


def preferred_message_text(summary: dict[str, Any], fields: dict[str, Any]) -> Any | None:
    return first_from_fields(fields, "reminderContent") or summary.get("message_text") or first_from_fields(fields, "message_text")


def preferred_item_title(values: list[Any]) -> Any | None:
    fallback = values[0] if values else None
    for value in values:
        if not isinstance(value, str):
            continue
        if ORDER_CREATED_RE.search(value) or ORDER_PAID_RE.search(value) or ORDER_CANCELLED_RE.search(value):
            continue
        return value
    return fallback


def preferred_content_type(values: list[Any]) -> Any | None:
    for value in values:
        if str(value) != "101":
            return value
    return values[0] if values else None


def normalize_selected_specs(values: list[Any]) -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []

    def add(name: Any, value: Any, *, source_key: str = "") -> None:
        if value in (None, "", [], {}):
            return
        record = {"name": str(name or source_key or "spec"), "value": value}
        marker = json.dumps(record, ensure_ascii=False, sort_keys=True, default=str)
        if marker not in {json.dumps(item, ensure_ascii=False, sort_keys=True, default=str) for item in specs}:
            specs.append(record)

    def walk(node: Any, source_key: str = "") -> None:
        if isinstance(node, dict):
            name = node.get("name") or node.get("propName") or node.get("propertyName") or node.get("title") or node.get("key")
            value = node.get("value") or node.get("propValue") or node.get("propertyValue") or node.get("text")
            if value is not None and (name or source_key):
                add(name or source_key, value, source_key=source_key)
            for key, item in node.items():
                if is_selected_spec_key(str(key)):
                    walk(item, str(key))
        elif isinstance(node, list):
            for item in node:
                walk(item, source_key)
        elif isinstance(node, str):
            parsed = parse_json_or_text(node)
            if parsed is not node:
                walk(parsed, source_key)
            elif node.strip():
                add(source_key or "spec", node.strip(), source_key=source_key)

    for value in values:
        walk(value)
    return specs[:20]


def infer_sale_price_cents(summary: dict[str, Any], fields: dict[str, Any]) -> int | None:
    source_api = str(summary.get("api_name") or classify_source(summary) or "")
    for field_name in (
        "soldPrice",
        "salePrice",
        "payAmount",
        "paidAmount",
        "actualAmount",
        "actualPaid",
        "orderAmount",
        "totalAmount",
        "price",
        "amount",
    ):
        for value in values_from_fields(fields, field_name):
            cents = parse_price(value, source_api=source_api, field_path=field_name)
            if cents is not None:
                return cents
    for value in values_from_fields(fields, "amount"):
        cents = parse_price(value, source_api=source_api, field_path="amount")
        if cents is not None:
            return cents
    return None


def parse_price_cents(value: Any) -> int | None:
    return parse_price(value, source_api="", field_path="")


def parse_price(value: Any, *, source_api: str = "", field_path: str = "") -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    source_key = source_api.lower()
    field_key = field_path.lower()
    is_known_yuan = (source_key, field_key) in KNOWN_YUAN_PRICE_FIELDS
    is_known_cents = any(token in field_key for token in ("cent", "cents", "amountcent", "amount_cent", "pricecent", "price_cent"))
    if isinstance(value, int):
        if not 0 < value < 10_000_000:
            return None
        if is_known_yuan:
            return value * 100
        if is_known_cents:
            return value
        return None
    if isinstance(value, float):
        if not 0 < value < 100_000:
            return None
        return int(round(value * 100)) if is_known_yuan else None
    if isinstance(value, dict):
        for key in ("cent", "cents", "amountCent", "amount_cents", "value", "amount", "price"):
            if key in value:
                next_path = f"{field_path}.{key}" if field_path else key
                cents = parse_price(value.get(key), source_api=source_api, field_path=next_path)
                if cents is not None:
                    return cents
        return None
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        match = re.search(r"￥?\s*(\d+(?:\.\d{1,2})?)\s*元?", text)
        if match:
            return int(round(float(match.group(1)) * 100))
        if "." in text and re.fullmatch(r"\d+(?:\.\d{1,2})?", text):
            return int(round(float(text) * 100))
        if text.isdigit():
            number = int(text)
            if is_known_yuan:
                return number * 100
            if is_known_cents:
                return number if 0 < number < 10_000_000 else None
    return None


def build_evidence(summary: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    keys = sorted(fields.keys())
    return {
        "event_type": summary.get("event_type"),
        "ws_url": summary.get("ws_url"),
        "endpoint": summary.get("endpoint"),
        "api_name": summary.get("api_name"),
        "payload_sha256": summary.get("payload_sha256"),
        "payload_length": summary.get("payload_length"),
        "field_keys": keys,
    }


def drop_empty(value: ObservedXianyuEvent) -> ObservedXianyuEvent:
    return ObservedXianyuEvent({key: item for key, item in value.items() if item not in (None, "", [], {})})
