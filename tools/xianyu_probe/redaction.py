from __future__ import annotations

import hashlib
import re
from typing import Any


SENSITIVE_KEY_RE = re.compile(
    r"(cookie|token|authorization|passwd|password|secret|session|credential|payh5url|payurl|access[_-]?token)",
    re.IGNORECASE,
)
HASH_KEY_RE = re.compile(
    r"(^id$|user[_-]?id|seller[_-]?id|buyer[_-]?id|sender[_-]?user[_-]?id|receiver|cid|conversation|order[_-]?no|orderno|order[_-]?id|orderid|trade[_-]?id|tradeid|item[_-]?id|itemid|bizorderid)",
    re.IGNORECASE,
)
TEXT_SECRET_RE = re.compile(r"(?i)(cookie|token|authorization|session|credential)=([^;&\s]+)")
PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
GOOFISH_ID_RE = re.compile(r"^\d+@goofish$")
LONG_NUMERIC_ID_RE = re.compile(r"^\d{12,}$")


def stable_hash(value: Any, *, prefix: str = "hash") -> str:
    text = "" if value is None else str(value)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}"


def redact_scalar(value: Any, *, key: str | None = None) -> Any:
    if key and HASH_KEY_RE.search(key) and value not in (None, ""):
        return stable_hash(value)
    if isinstance(value, int) and value >= 10**11:
        return stable_hash(value)
    if value is None or isinstance(value, bool) or isinstance(value, (int, float)):
        return value
    text = str(value)
    if key and SENSITIVE_KEY_RE.search(key):
        return "[REDACTED]"
    if GOOFISH_ID_RE.match(text) or LONG_NUMERIC_ID_RE.match(text):
        return stable_hash(text)
    text = TEXT_SECRET_RE.sub(lambda match: f"{match.group(1)}=[REDACTED]", text)
    text = PHONE_RE.sub("[REDACTED_PHONE]", text)
    if key and re.search(r"(nick|nickname|name|address|receiverName|receiverAddress)", key, re.IGNORECASE):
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
