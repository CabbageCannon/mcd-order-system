from __future__ import annotations

import base64
import json
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from redaction import redact, stable_hash


INTERESTING_KEY_RE = re.compile(
    r"(cid|conversation|senderUserId|receiver|itemId|item_id|orderNo|order_no|bizOrderId|tradeId|trade_id|sku|skuId|properties|amount|price|status|reminderTitle|reminderContent|messageType|contentType|type)",
    re.IGNORECASE,
)


class OptionalDecryptor:
    def __init__(self, js_path: str | None = None) -> None:
        self.js_path = Path(js_path).resolve() if js_path else None

    def decrypt(self, payload: str) -> Any | None:
        if not self.js_path or not self.js_path.exists():
            return None
        runner = (
            "const fs=require('fs');"
            f"eval(fs.readFileSync({json.dumps(str(self.js_path))}, 'utf8'));"
            "const chunks=[];"
            "process.stdin.on('data', d => chunks.push(d));"
            "process.stdin.on('end', () => {"
            " try { const input=Buffer.concat(chunks).toString('utf8');"
            " const out=decrypt(input); console.log(JSON.stringify({ok:true,out})); }"
            " catch(e) { console.log(JSON.stringify({ok:false,error:String(e && e.message || e)})); }"
            "});"
        )
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as file:
            file.write(runner)
            runner_path = file.name
        try:
            completed = subprocess.run(
                ["node", runner_path],
                input=payload,
                text=True,
                capture_output=True,
                timeout=10,
                check=False,
            )
        finally:
            Path(runner_path).unlink(missing_ok=True)
        if completed.returncode != 0 or not completed.stdout.strip():
            return None
        try:
            result = json.loads(completed.stdout)
        except json.JSONDecodeError:
            return None
        if not result.get("ok"):
            return None
        output = result.get("out")
        if isinstance(output, str):
            try:
                return json.loads(output)
            except json.JSONDecodeError:
                return output
        return output


def parse_frame(raw: str | bytes) -> Any:
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return {"binary_length": len(raw), "binary_sha256": stable_hash(raw.hex())}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"text": raw}


def maybe_decode_embedded(value: Any, *, decryptor: OptionalDecryptor | None = None) -> Any:
    if isinstance(value, dict):
        result = {key: maybe_decode_embedded(item, decryptor=decryptor) for key, item in value.items()}
        sync_data = _extract_sync_data(result)
        if isinstance(sync_data, str):
            decoded = _parse_json(sync_data)
            if decoded is not None:
                result["_decoded_sync_data"] = maybe_decode_embedded(decoded, decryptor=decryptor)
            elif decryptor:
                decrypted = decryptor.decrypt(sync_data)
                if decrypted is not None:
                    result["_decrypted_sync_data"] = maybe_decode_embedded(decrypted, decryptor=decryptor)
                else:
                    result["_encrypted_sync_data"] = {"length": len(sync_data), "hash": stable_hash(sync_data)}
            else:
                result["_encrypted_sync_data"] = {"length": len(sync_data), "hash": stable_hash(sync_data)}
        custom_data = _extract_custom_data(result)
        if isinstance(custom_data, str):
            decoded_custom = _decode_base64_json(custom_data)
            if decoded_custom is not None:
                result["_decoded_custom_data"] = maybe_decode_embedded(decoded_custom, decryptor=decryptor)
        return result
    if isinstance(value, list):
        return [maybe_decode_embedded(item, decryptor=decryptor) for item in value]
    return value


def _extract_sync_data(frame: dict[str, Any]) -> str | None:
    try:
        value = frame["body"]["syncPushPackage"]["data"][0]["data"]
    except (KeyError, IndexError, TypeError):
        return None
    return value if isinstance(value, str) else None


def _extract_custom_data(frame: dict[str, Any]) -> str | None:
    try:
        value = frame["content"]["custom"]["data"]
    except (KeyError, TypeError):
        value = None
    if isinstance(value, str):
        return value
    try:
        value = frame["message"]["content"]["custom"]["data"]
    except (KeyError, TypeError):
        return None
    return value if isinstance(value, str) else None


def _parse_json(value: str) -> Any | None:
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


def _decode_base64_json(value: str) -> Any | None:
    try:
        decoded = base64.b64decode(value).decode("utf-8")
        return json.loads(decoded)
    except Exception:
        return None


def build_summary(frame: Any, *, timestamp: str, frame_index: int) -> dict[str, Any]:
    if not isinstance(frame, dict):
        return {
            "type": "WS_FRAME",
            "timestamp": timestamp,
            "frame_index": frame_index,
            "body_type": type(frame).__name__,
            "header_keys": [],
            "interesting_fields": {},
            "likely_message": False,
        }

    headers = frame.get("headers") if isinstance(frame.get("headers"), dict) else {}
    body = frame.get("body")
    interesting = extract_interesting_fields(frame)
    cid = first_interesting(interesting, ("cid", "conversation", "conversationId"))
    sender = first_interesting(interesting, ("senderUserId", "sender_id", "senderId"))
    return {
        "type": "WS_FRAME",
        "timestamp": timestamp,
        "frame_index": frame_index,
        "lwp": frame.get("lwp"),
        "header_keys": sorted(str(key) for key in headers.keys()),
        "body_type": type(body).__name__,
        "cid": stable_hash(cid) if cid else None,
        "sender_id": stable_hash(sender) if sender else None,
        "likely_message": likely_message(frame, interesting),
        "interesting_fields": redact(interesting),
    }


def extract_interesting_fields(value: Any) -> dict[str, list[Any]]:
    found: dict[str, list[Any]] = {}

    def walk(node: Any, path: str = "") -> None:
        if isinstance(node, dict):
            for key, item in node.items():
                key_text = str(key)
                child_path = f"{path}.{key_text}" if path else key_text
                if INTERESTING_KEY_RE.search(key_text):
                    found.setdefault(key_text, []).append(item)
                walk(item, child_path)
        elif isinstance(node, list):
            for index, item in enumerate(node):
                walk(item, f"{path}[{index}]")

    walk(value)
    compact: dict[str, list[Any]] = {}
    for key, values in found.items():
        seen: set[str] = set()
        for item in values:
            marker = json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
            if marker in seen:
                continue
            seen.add(marker)
            compact.setdefault(key, []).append(item)
    return compact


def first_interesting(fields: dict[str, list[Any]], keys: tuple[str, ...]) -> Any | None:
    lowered = {key.lower(): values for key, values in fields.items()}
    for key in keys:
        values = lowered.get(key.lower())
        if values:
            first = values[0]
            if isinstance(first, list) and first:
                return first[0]
            return first
    return None


def likely_message(frame: dict[str, Any], interesting: dict[str, list[Any]]) -> bool:
    lwp = str(frame.get("lwp") or "").lower()
    if "message" in lwp or "conversation" in lwp:
        return True
    return any(key.lower() in {"remindertitle", "remindercontent", "messagetype", "contenttype"} for key in interesting)


def print_console_summary(summary: dict[str, Any]) -> None:
    print(f"\n[EVENT #{summary['frame_index']}]")
    print(f"lwp: {summary.get('lwp')}")
    print(f"cid: {summary.get('cid')}")
    print(f"likely_message: {str(summary.get('likely_message')).lower()}")
    print("keys:")
    for key in summary.get("header_keys") or []:
        print(f"  - {key}")
    interesting = summary.get("interesting_fields") or {}
    if interesting:
        print("interesting fields:")
        for key in sorted(interesting.keys()):
            print(f"  - {key}: {json.dumps(interesting[key], ensure_ascii=False)[:500]}")
    else:
        print("interesting fields: none")
