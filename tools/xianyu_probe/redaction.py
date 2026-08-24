from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit


SENSITIVE_KEY_RE = re.compile(
    r"(cookie|token|authorization|passwd|password|secret|session|credential|payh5url|payurl|payment|paylink|access[_-]?token|umid|utdid)",
    re.IGNORECASE,
)
HASH_KEY_RE = re.compile(
    r"(^id$|user[_-]?id|seller[_-]?id|buyer[_-]?id|sender[_-]?id|sender[_-]?user[_-]?id|receiver|cid|conversation|order[_-]?no|orderno|order[_-]?id|orderid|trade[_-]?id|tradeid|item[_-]?id|itemid|bizorderid|message[_-]?id|msg[_-]?id|task[_-]?id|material[_-]?id|source[_-]?id|biz[_-]?id|updatekey|correlationgroupid|client[_-]?ip|ip$)",
    re.IGNORECASE,
)
TEXT_SECRET_RE = re.compile(r"(?i)(cookie|token|authorization|session|credential)=([^;&\s]+)")
PAYMENT_LINK_RE = re.compile(r"https?://[^\s\"']*(?:pay|cashier|alipay|tradepay)[^\s\"']*", re.IGNORECASE)
PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
IPV4_RE = re.compile(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)")
GOOFISH_ID_RE = re.compile(r"^\d+@goofish$")
LONG_NUMERIC_ID_RE = re.compile(r"^\d{12,}$")
ADDRESS_KEY_RE = re.compile(r"(address|receiverAddress|shipping|shipTo|addr)", re.IGNORECASE)
URL_KEY_RE = re.compile(r"(url|uri|link|href|target)", re.IGNORECASE)
EMBEDDED_JSON_KEY_RE = re.compile(r"(extjson|extra|extension|biztag|args|params|payload|content)", re.IGNORECASE)


def stable_hash(value: Any, *, prefix: str = "hash") -> str:
    if isinstance(value, bytes):
        payload = value
    else:
        text = "" if value is None else str(value)
        payload = text.encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()[:16]
    return f"{prefix}_{digest}"


def sanitize_url(value: str) -> str:
    try:
        parts = urlsplit(value)
    except ValueError:
        return TEXT_SECRET_RE.sub(lambda match: f"{match.group(1)}=[REDACTED]", value)
    if not parts.scheme or not parts.netloc:
        return TEXT_SECRET_RE.sub(lambda match: f"{match.group(1)}=[REDACTED]", value)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def redact_scalar(value: Any, *, key: str | None = None) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if key and ADDRESS_KEY_RE.search(key) and value not in (None, ""):
        return "[REDACTED_ADDRESS]"
    if key and HASH_KEY_RE.search(key) and value not in (None, ""):
        return stable_hash(value)
    if isinstance(value, int) and value >= 10**11:
        return stable_hash(value)
    if isinstance(value, (int, float)):
        return value
    text = str(value)
    if key and SENSITIVE_KEY_RE.search(key):
        return "[REDACTED]"
    if key and re.search(r"(sha256|sha_256|hash)$", key, re.IGNORECASE):
        return text
    if key and EMBEDDED_JSON_KEY_RE.search(key):
        stripped = text.strip()
        if stripped.startswith(("{", "[")):
            try:
                parsed = json.loads(stripped)
            except ValueError:
                pass
            else:
                return json.dumps(redact(parsed), ensure_ascii=False, sort_keys=True, default=str)
    if GOOFISH_ID_RE.match(text) or LONG_NUMERIC_ID_RE.match(text):
        return stable_hash(text)
    if (key and URL_KEY_RE.search(key)) or text.startswith(("ws://", "wss://", "http://", "https://")):
        text = sanitize_url(text)
    text = PAYMENT_LINK_RE.sub("[REDACTED_PAYMENT_LINK]", text)
    text = TEXT_SECRET_RE.sub(lambda match: f"{match.group(1)}=[REDACTED]", text)
    text = PHONE_RE.sub("[REDACTED_PHONE]", text)
    text = IPV4_RE.sub("[REDACTED_IP]", text)
    if key and re.search(r"(nick|nickname|buyerName|sellerName|receiverName|receiverAddress|address)", key, re.IGNORECASE):
        return stable_hash(text) if text else text
    return text


def redact(value: Any, *, key: str | None = None) -> Any:
    if isinstance(value, dict):
        return {str(item_key): redact(item_value, key=str(item_key)) for item_key, item_value in value.items()}
    if isinstance(value, list):
        return [redact(item, key=key) for item in value]
    return redact_scalar(value, key=key)


def redact_headers(headers: dict[str, Any]) -> dict[str, Any]:
    safe: dict[str, Any] = {}
    for key, value in headers.items():
        lower = str(key).lower()
        if lower in {"cookie", "authorization"} or "token" in lower:
            safe[str(key)] = "[REDACTED]"
        else:
            safe[str(key)] = redact_scalar(value, key=str(key))
    return safe
