from __future__ import annotations

import argparse
import asyncio
import base64
import gzip
import json
import os
import random
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import websockets

from event_summary import maybe_decode_embedded
from main import USER_AGENT, load_local_env, parse_cookie_string
from mtop_sync_probe import MtopProbeClient
from redaction import redact, stable_hash


ACCS_APP_KEY = "H5_3tbt17i2kce4N1"
ACCS_HOST = "msgacs.m.taobao.com"
ACCS_SERVICE_ID = "idlefish.xmsg"


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def generate_data_id() -> str:
    return f"{int(time.time() * 1000) % 100000000}_{random.randint(0, 10000)}"


def b64_decode_text(value: str) -> bytes:
    text = value.strip().replace("-", "+").replace("_", "/")
    text += "=" * (-len(text) % 4)
    return base64.b64decode(text)


def b64_encode_text(value: str) -> str:
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def decode_accs_data(frame: dict[str, Any]) -> Any:
    data = frame.get("data")
    if not data:
        return None
    try:
        payload = b64_decode_text(str(data))
        if str(frame.get("compressType") or "").upper() == "GZIP":
            payload = gzip.decompress(payload)
        text = payload.decode("utf-8", errors="replace")
    except Exception as error:
        return {
            "_decode_error": type(error).__name__,
            "_data_length": len(str(data)),
            "_data_hash": stable_hash(data),
        }
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def decode_ext_headers(frame: dict[str, Any]) -> dict[str, Any]:
    decoded: dict[str, Any] = {}
    ext = frame.get("extHeader")
    if not isinstance(ext, dict):
        return decoded
    for key, value in ext.items():
        if not isinstance(value, str):
            decoded[str(key)] = value
            continue
        try:
            text = b64_decode_text(value).decode("utf-8", errors="replace")
            try:
                decoded[str(key)] = json.loads(text)
            except json.JSONDecodeError:
                decoded[str(key)] = text
        except Exception:
            decoded[str(key)] = {"_decode_error": True, "_hash": stable_hash(value)}
    return decoded


def summarize_push(decoded: Any) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "likely_message": False,
        "likely_trade_event": False,
        "push_count": 0,
        "increment_count": 0,
        "interesting_fields": {},
    }
    interesting: dict[str, set[str]] = {}

    def add(key: str, value: Any) -> None:
        if value in (None, ""):
            return
        rendered = json.dumps(redact(value, key=key), ensure_ascii=False, default=str)
        interesting.setdefault(key, set()).add(rendered[:300])

    if not isinstance(decoded, dict):
        summary["interesting_fields"] = {}
        return summary
    pushs = decoded.get("pushs")
    if isinstance(pushs, list):
        summary["push_count"] = len(pushs)
        for push in pushs:
            increments = push.get("increments") if isinstance(push, dict) else None
            if not isinstance(increments, list):
                continue
            summary["increment_count"] += len(increments)
            for increment in increments:
                if not isinstance(increment, dict):
                    continue
                push_message = increment.get("pushMessage") if isinstance(increment.get("pushMessage"), dict) else {}
                message = push_message.get("message") if isinstance(push_message.get("message"), dict) else {}
                session = message.get("sessionInfo") if isinstance(message.get("sessionInfo"), dict) else {}
                content = message.get("content") if isinstance(message.get("content"), dict) else {}
                sender = message.get("senderInfo") if isinstance(message.get("senderInfo"), dict) else {}
                for key, source in (
                    ("incrementType", increment),
                    ("sessionType", session),
                    ("sessionId", session),
                    ("itemId", session.get("extensions") if isinstance(session.get("extensions"), dict) else {}),
                    ("orderId", session.get("extensions") if isinstance(session.get("extensions"), dict) else {}),
                    ("contentType", content),
                    ("senderUserId", sender),
                    ("messageUuid", message),
                    ("version", message),
                ):
                    if isinstance(source, dict) and key in source:
                        add(key, source.get(key))
                if content:
                    summary["likely_message"] = True
                if any(k in json.dumps(message, ensure_ascii=False) for k in ("order", "trade", "pay", "refund", "订单", "付款")):
                    summary["likely_trade_event"] = True
    summary["interesting_fields"] = {key: sorted(values) for key, values in sorted(interesting.items())}
    return summary


class AccsRecorder:
    def __init__(self, output_dir: Path, *, print_events: bool = True) -> None:
        self.output_dir = output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.raw_path = self.output_dir / "raw-local.jsonl"
        self.sanitized_path = self.output_dir / "sanitized.jsonl"
        self.print_events = print_events
        self.frame_index = 0

    def record(self, raw: str | bytes) -> dict[str, Any]:
        self.frame_index += 1
        timestamp = utc_timestamp()
        frame = parse_accs_frame(raw)
        if isinstance(frame, dict):
            frame["decodedExtHeader"] = decode_ext_headers(frame)
            frame["decodedData"] = maybe_decode_embedded(decode_accs_data(frame))
        summary = {
            "type": "ACCS_FRAME",
            "timestamp": timestamp,
            "frame_index": self.frame_index,
            "protocol": frame.get("protocol") if isinstance(frame, dict) else None,
            "frame_type": frame.get("type") if isinstance(frame, dict) else None,
            "serviceId": frame.get("serviceId") if isinstance(frame, dict) else None,
            "dataId": stable_hash(frame.get("dataId")) if isinstance(frame, dict) and frame.get("dataId") else None,
            **summarize_push(frame.get("decodedData") if isinstance(frame, dict) else None),
        }
        raw_record = {**summary, "frame": frame}
        sanitized_record = redact(raw_record)
        append_jsonl(self.raw_path, raw_record)
        append_jsonl(self.sanitized_path, sanitized_record)
        if self.print_events:
            print_console_summary(summary)
        return raw_record


def parse_accs_frame(raw: str | bytes) -> Any:
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return {"binary_length": len(raw), "binary_sha256": stable_hash(raw.hex())}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"text": raw, "text_sha256": stable_hash(raw)}


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def print_console_summary(summary: dict[str, Any]) -> None:
    print(f"\n[ACCS EVENT #{summary.get('frame_index')}]")
    print(f"protocol: {summary.get('protocol')}")
    print(f"type: {summary.get('frame_type')}")
    print(f"serviceId: {summary.get('serviceId')}")
    print(f"likely_message: {summary.get('likely_message')}")
    print(f"likely_trade_event: {summary.get('likely_trade_event')}")
    print(f"push_count: {summary.get('push_count')} increment_count: {summary.get('increment_count')}")
    fields = summary.get("interesting_fields") or {}
    if fields:
        print("interesting fields:")
        for key, value in fields.items():
            print(f"  - {key}: {value}")
    else:
        print("interesting fields: none")


def get_accs_token(cookies: dict[str, str]) -> str:
    client = MtopProbeClient(cookies)
    response = client.call("mtop.taobao.idlemessage.pc.accs.token", {}, version="1.0")
    token = ((response.get("data") or {}).get("token")) if isinstance(response, dict) else None
    if not token:
        ret = response.get("ret") if isinstance(response, dict) else None
        raise RuntimeError(f"Failed to obtain XianYu ACCS token. ret={ret}")
    return str(token)


def configured_accs_url(value: str | None) -> str | None:
    if not value:
        return None
    if not value.startswith(f"wss://{ACCS_HOST}/accs/auth?token="):
        raise RuntimeError(f"XIANYU_ACCS_WS_URL must start with wss://{ACCS_HOST}/accs/auth?token=")
    return value


def build_ack(frame: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "ACK",
        "protocol": "ACCS_H5",
        "dataId": frame.get("dataId"),
        "serviceId": frame.get("serviceId"),
        "target": frame.get("source") or "",
        "source": frame.get("target") or "",
        "ip": frame.get("ip") or "",
        "data": "",
        "extHeader": frame.get("extHeader") or {},
    }


async def heartbeat(ws) -> None:
    while True:
        await asyncio.sleep(25)
        await ws.send(json.dumps({"type": "ACK", "protocol": "HEARTBEAT_ACCS_H5", "data": ""}, ensure_ascii=False))


async def run_probe(args: argparse.Namespace) -> None:
    load_local_env(args.env_file)
    cookie_string = os.environ.get("XIANYU_COOKIE", "").strip()
    if not cookie_string:
        raise RuntimeError("XIANYU_COOKIE is required. Do not put it in code or commit it.")
    cookies = parse_cookie_string(cookie_string)
    provided_url = configured_accs_url(args.accs_url or os.environ.get("XIANYU_ACCS_WS_URL"))
    if provided_url:
        url = provided_url
        token_source = "XIANYU_ACCS_WS_URL"
    else:
        token = get_accs_token(cookies)
        url = f"wss://{ACCS_HOST}/accs/auth?token={token}"
        token_source = "mtop.taobao.idlemessage.pc.accs.token"
    recorder = AccsRecorder(Path(args.output_dir), print_events=not args.quiet)
    print("XianYu ACCS probe connecting. Logs stay under:", Path(args.output_dir).resolve())
    print("ACCS token: OBTAINED")
    print("ACCS token source:", token_source)
    print("ACCS host:", ACCS_HOST)
    headers = {
        "Host": ACCS_HOST,
        "Origin": "https://www.goofish.com",
        "User-Agent": USER_AGENT,
        "Accept-Encoding": "gzip, deflate, br, zstd",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }
    async with websockets.connect(
        url,
        additional_headers=headers,
        origin="https://www.goofish.com",
        ping_interval=20,
        max_size=None,
    ) as ws:
        heartbeat_task = asyncio.create_task(heartbeat(ws))
        try:
            async for raw in ws:
                record = recorder.record(raw)
                frame = record.get("frame")
                if isinstance(frame, dict) and frame.get("type") == "DATA" and frame.get("protocol") in {"ACCS_H5", "ACCS_WV"}:
                    await ws.send(json.dumps(build_ack(frame), ensure_ascii=False))
        finally:
            heartbeat_task.cancel()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Observe XianYu browser ACCS WebSocket events without replying or mutating orders.")
    parser.add_argument("--output-dir", default=".runtime/xianyu-probe-accs", help="Ignored local output directory.")
    parser.add_argument("--env-file", default=".env.xianyu.local")
    parser.add_argument("--accs-url", default=None, help="Optional local browser WebSocket URL. Prefer XIANYU_ACCS_WS_URL in .env.xianyu.local; never commit it.")
    parser.add_argument("--quiet", action="store_true")
    return parser


if __name__ == "__main__":
    asyncio.run(run_probe(build_parser().parse_args()))
