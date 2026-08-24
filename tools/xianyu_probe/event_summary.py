from __future__ import annotations

import base64
import binascii
import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from redaction import redact, stable_hash


INTERESTING_KEY_RE = re.compile(
    r"(cid|conversation|senderUserId|senderId|peerUserId|receiver|itemId|item_id|orderNo|order_no|orderId|order_id|bizOrderId|tradeId|trade_id|sku|skuId|properties|selectedProperties|amount|price|status|orderStatus|tradeStatus|payStatus|reminderTitle|reminderContent|reminderNotice|messageId|messageType|contentType|bizType|objectType|dxCard|targetUrl|updateKey|msgArgs|extJson|type)",
    re.IGNORECASE,
)
TRADE_KEY_RE = re.compile(
    r"(order|trade|pay|paid|cancel|close|refund|item|sku|price|amount|dxCard|targetUrl|updateKey|status)",
    re.IGNORECASE,
)
PAYLOAD_KEY_RE = re.compile(r"(data|payload|content|custom|body|message|sync|package)", re.IGNORECASE)
BASE64ISH_RE = re.compile(r"^[A-Za-z0-9+/=_-]{48,}$")
MAX_CANDIDATES = 80
MAX_PAYLOAD_LENGTH = 250_000
MAX_RECURSION_DEPTH = 5


@dataclass
class PayloadCandidate:
    path: str
    value: str
    encoding_guess: str

    def metadata(self) -> dict[str, Any]:
        return {
            "json_path": self.path,
            "length": len(self.value),
            "sha256": stable_hash(self.value),
            "encoding_guess": self.encoding_guess,
        }


class OptionalDecryptor:
    def __init__(self, js_path: str | None = None) -> None:
        self.js_path = Path(js_path).resolve() if js_path else None
        self.configured = bool(js_path)
        self.file_exists = bool(self.js_path and self.js_path.exists())
        self.node_path = shutil.which("node")
        self.node_available = bool(self.node_path)
        self.function_available: bool | None = None
        self.compatibility_self_test: bool | None = None
        self.attempts = 0
        self.successes = 0
        self.failures = 0
        self.last_error_type: str | None = None
        if self.file_exists and self.node_available:
            self.function_available = self._check_function_available()

    def diagnostics(self) -> dict[str, Any]:
        return {
            "configured": self.configured,
            "file_exists": self.file_exists,
            "node_available": self.node_available,
            "function_available": self.function_available,
            "compatibility_self_test": self.compatibility_self_test,
            "attempts": self.attempts,
            "successes": self.successes,
            "failures": self.failures,
            "last_error_type": self.last_error_type,
        }

    def print_diagnostics(self) -> None:
        print("XianYu decrypt diagnostics")
        print(f"Decrypt JS: {'FOUND' if self.file_exists else 'NOT FOUND'}")
        print(f"Node: {'FOUND' if self.node_available else 'NOT FOUND'}")
        print(f"decrypt export: {'FOUND' if self.function_available else 'NOT FOUND'}")
        status = "PASS" if self.compatibility_self_test else ("FAIL" if self.compatibility_self_test is False else "NOT RUN")
        print(f"compatibility self-test: {status}")

    def run_compatibility_self_test(self) -> bool:
        fixture = "const decrypt = value => 'decoded:' + value;"
        result = self._run_node_decrypt("abc", source_text=fixture)
        self.compatibility_self_test = result == "decoded:abc"
        if not self.compatibility_self_test:
            self.last_error_type = self.last_error_type or "COMPATIBILITY_SELF_TEST_FAILED"
        return self.compatibility_self_test

    def decrypt(self, payload: str) -> Any | None:
        self.attempts += 1
        if not self.file_exists or not self.node_available:
            self.failures += 1
            self.last_error_type = "DECRYPTOR_NOT_READY"
            return None
        output = self._run_node_decrypt(payload)
        if output is None:
            self.failures += 1
            return None
        self.successes += 1
        return parse_recursive(output, decryptor=self, allow_decrypt=False)

    def _check_function_available(self) -> bool:
        output = self._run_node(
            "const fs=require('fs');"
            f"const source=fs.readFileSync({json.dumps(str(self.js_path))}, 'utf8');"
            "try { eval(source + '\\n;globalThis.__xianyu_decrypt = decrypt;');"
            " console.log(typeof globalThis.__xianyu_decrypt); }"
            "catch(e) { console.error(String(e && e.message || e)); process.exit(2); }",
            "",
        )
        return output.strip() == "function" if output is not None else False

    def _run_node_decrypt(self, payload: str, *, source_text: str | None = None) -> str | None:
        if source_text is None:
            if not self.js_path:
                self.last_error_type = "JS_PATH_MISSING"
                return None
            source_loader = f"const source=fs.readFileSync({json.dumps(str(self.js_path))}, 'utf8');"
        else:
            source_loader = f"const source={json.dumps(source_text)};"
        runner = (
            "const fs=require('fs');"
            f"{source_loader}"
            "try { eval(source + '\\n;globalThis.__xianyu_decrypt = decrypt;'); }"
            "catch(e) { console.log(JSON.stringify({ok:false,errorType:'EXPORT_FAILED',message:String(e && e.message || e)})); process.exit(0); }"
            "const chunks=[];"
            "process.stdin.on('data', d => chunks.push(d));"
            "process.stdin.on('end', () => {"
            " try { const input=Buffer.concat(chunks).toString('utf8');"
            " if (typeof globalThis.__xianyu_decrypt !== 'function') throw new Error('decrypt export missing');"
            " const out=globalThis.__xianyu_decrypt(input); console.log(JSON.stringify({ok:true,out})); }"
            " catch(e) { console.log(JSON.stringify({ok:false,errorType:e && e.name || 'DECRYPT_FAILED',message:String(e && e.message || e)})); }"
            "});"
        )
        output = self._run_node(runner, payload)
        if output is None:
            return None
        try:
            result = json.loads(output)
        except json.JSONDecodeError:
            self.last_error_type = "NODE_OUTPUT_INVALID_JSON"
            return None
        if not result.get("ok"):
            self.last_error_type = str(result.get("errorType") or "DECRYPT_FAILED")
            return None
        return result.get("out") if isinstance(result.get("out"), str) else json.dumps(result.get("out"), ensure_ascii=False)

    def _run_node(self, script: str, stdin: str) -> str | None:
        if not self.node_available:
            self.last_error_type = "NODE_NOT_FOUND"
            return None
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as file:
            file.write(script)
            runner_path = file.name
        try:
            completed = subprocess.run(
                [self.node_path or "node", runner_path],
                input=stdin,
                text=True,
                capture_output=True,
                timeout=15,
                check=False,
            )
        except subprocess.TimeoutExpired:
            self.last_error_type = "NODE_TIMEOUT"
            return None
        finally:
            Path(runner_path).unlink(missing_ok=True)
        if completed.returncode != 0:
            self.last_error_type = f"NODE_EXIT_{completed.returncode}"
            return None
        return completed.stdout.strip()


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
    parsed = parse_recursive(value, decryptor=decryptor)
    candidates = discover_payload_candidates(value)
    if isinstance(parsed, dict) and candidates:
        parsed["_payload_candidates"] = [candidate.metadata() for candidate in candidates]
    return parsed


def parse_recursive(value: Any, *, decryptor: OptionalDecryptor | None = None, depth: int = 0, allow_decrypt: bool = True) -> Any:
    if depth > MAX_RECURSION_DEPTH:
        return value
    if isinstance(value, dict):
        result = {key: parse_recursive(item, decryptor=decryptor, depth=depth + 1, allow_decrypt=allow_decrypt) for key, item in value.items()}
        decoded_payloads: list[dict[str, Any]] = []
        for candidate in discover_payload_candidates(value):
            decoded = decode_candidate(candidate, decryptor=decryptor if allow_decrypt else None, depth=depth + 1)
            if decoded is not None:
                decoded_payloads.append({"candidate": candidate.metadata(), "decoded": decoded})
        if decoded_payloads:
            result["_decoded_payloads"] = decoded_payloads
        return result
    if isinstance(value, list):
        return [parse_recursive(item, decryptor=decryptor, depth=depth + 1, allow_decrypt=allow_decrypt) for item in value]
    if isinstance(value, str):
        parsed = _parse_json(value)
        if parsed is not None:
            return parse_recursive(parsed, decryptor=decryptor, depth=depth + 1, allow_decrypt=allow_decrypt)
    return value


def discover_payload_candidates(value: Any, *, max_depth: int = MAX_RECURSION_DEPTH) -> list[PayloadCandidate]:
    candidates: list[PayloadCandidate] = []

    def walk(node: Any, path: str, depth: int) -> None:
        if len(candidates) >= MAX_CANDIDATES or depth > max_depth:
            return
        if isinstance(node, dict):
            for key, item in node.items():
                key_text = str(key)
                child_path = f"{path}.{key_text}" if path else key_text
                if isinstance(item, str):
                    guess = encoding_guess(item, key=key_text)
                    if guess and len(item) <= MAX_PAYLOAD_LENGTH:
                        candidates.append(PayloadCandidate(child_path, item, guess))
                walk(item, child_path, depth + 1)
        elif isinstance(node, list):
            for index, item in enumerate(node):
                walk(item, f"{path}[{index}]", depth + 1)

    walk(value, "", 0)
    deduped: list[PayloadCandidate] = []
    seen: set[str] = set()
    for candidate in candidates:
        marker = f"{candidate.path}:{stable_hash(candidate.value)}"
        if marker in seen:
            continue
        seen.add(marker)
        deduped.append(candidate)
    return deduped


def encoding_guess(value: str, *, key: str = "") -> str | None:
    stripped = value.strip()
    if len(stripped) < 16:
        return None
    if stripped.startswith("{") or stripped.startswith("["):
        return "json_string"
    key_hint = bool(PAYLOAD_KEY_RE.search(key))
    if BASE64ISH_RE.match(stripped):
        return "base64_or_xianyu_cipher" if key_hint or len(stripped) > 120 else "base64"
    if key_hint and len(stripped) > 80:
        return "long_payload_string"
    return None


def decode_candidate(candidate: PayloadCandidate, *, decryptor: OptionalDecryptor | None, depth: int) -> Any | None:
    value = candidate.value.strip()
    decoded = _parse_json(value)
    if decoded is not None:
        return parse_recursive(decoded, decryptor=decryptor, depth=depth + 1)
    base64_text = _decode_base64_text(value)
    if base64_text is not None:
        parsed_base64 = _parse_json(base64_text)
        return parse_recursive(parsed_base64 if parsed_base64 is not None else base64_text, decryptor=decryptor, depth=depth + 1)
    if decryptor and candidate.encoding_guess in {"base64_or_xianyu_cipher", "long_payload_string"}:
        decrypted = decryptor.decrypt(value)
        if decrypted is not None:
            return parse_recursive(decrypted, decryptor=decryptor, depth=depth + 1, allow_decrypt=False)
    return None


def _parse_json(value: str) -> Any | None:
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


def _decode_base64_text(value: str) -> str | None:
    try:
        padded = value + "=" * (-len(value) % 4)
        decoded = base64.b64decode(padded, validate=False)
        return decoded.decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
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
            "likely_trade_event": False,
        }

    headers = frame.get("headers") if isinstance(frame.get("headers"), dict) else {}
    body = frame.get("body")
    interesting = extract_interesting_fields(frame)
    cid = first_interesting(interesting, ("cid", "conversation", "conversationId"))
    sender = first_interesting(interesting, ("senderUserId", "sender_id", "senderId", "peerUserId"))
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
        "likely_trade_event": likely_trade_event(frame, interesting),
        "interesting_fields": redact(interesting),
        "payload_candidate_count": len(discover_payload_candidates(frame)),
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
    return any(key.lower() in {"remindertitle", "remindercontent", "remindernotice", "messagetype", "contenttype"} for key in interesting)


def likely_trade_event(frame: dict[str, Any], interesting: dict[str, list[Any]]) -> bool:
    if any(TRADE_KEY_RE.search(key) for key in interesting):
        return True
    text = json.dumps(interesting, ensure_ascii=False, default=str).lower()
    return any(word in text for word in ("待付款", "已付款", "取消", "交易", "订单", "order", "paid", "cancel"))


def print_console_summary(summary: dict[str, Any]) -> None:
    print(f"\n[EVENT #{summary['frame_index']}]")
    print(f"lwp: {summary.get('lwp')}")
    print(f"cid: {summary.get('cid')}")
    print(f"likely_message: {str(summary.get('likely_message')).lower()}")
    print(f"likely_trade_event: {str(summary.get('likely_trade_event')).lower()}")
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
