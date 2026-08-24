from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Any

import websockets

from event_recorder import EventRecorder
from event_summary import OptionalDecryptor, parse_frame
from main import (
    IM_USER_AGENT,
    USER_AGENT,
    WS_URL,
    XianyuTokenClient,
    ack_frame,
    cookie_header,
    generate_device_id,
    generate_mid,
    heartbeat,
    load_local_env,
    parse_cookie_string,
    send_init,
)
from redaction import stable_hash


MAX_CURSOR = 9007199254740991


def iter_decoded_payloads(value: Any) -> list[Any]:
    found: list[Any] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            decoded_payloads = node.get("_decoded_payloads")
            if isinstance(decoded_payloads, list):
                for item in decoded_payloads:
                    if isinstance(item, dict) and "decoded" in item:
                        found.append(item["decoded"])
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(value)
    return found


def extract_session_ids_from_raw(raw_path: Path) -> list[str]:
    session_ids: list[str] = []
    seen: set[str] = set()
    if not raw_path.exists():
        return session_ids
    for line in raw_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        for decoded in iter_decoded_payloads(record.get("frame")):
            session_info = ((decoded or {}).get("operation") or {}).get("sessionInfo") if isinstance(decoded, dict) else None
            if not isinstance(session_info, dict):
                continue
            session_id = session_info.get("sessionId") or session_info.get("id") or session_info.get("cid")
            if session_id is None:
                continue
            text = str(session_id)
            if text.endswith("@goofish"):
                text = text.removesuffix("@goofish")
            if not text or text in seen:
                continue
            seen.add(text)
            session_ids.append(text)
    return session_ids


def contains_text(value: Any, needle: str) -> bool:
    if not needle:
        return False
    return needle in json.dumps(value, ensure_ascii=False)


async def run_history_probe(args: argparse.Namespace) -> None:
    load_local_env(args.env_file)
    cookie_string = os.environ.get("XIANYU_COOKIE", "").strip()
    if not cookie_string:
        raise RuntimeError("XIANYU_COOKIE is required. Do not put it in code or commit it.")
    cookies = parse_cookie_string(cookie_string)
    user_id = cookies.get("unb") or cookies.get("tracknick") or "unknown"
    device_id = os.environ.get("XIANYU_DEVICE_ID") or generate_device_id(user_id)
    client = XianyuTokenClient(cookies, device_id)
    decryptor = OptionalDecryptor(args.decrypt_js)
    decryptor.run_compatibility_self_test()
    recorder = EventRecorder(Path(args.output_dir), decryptor=decryptor, print_events=not args.quiet)
    session_ids = extract_session_ids_from_raw(Path(args.source_raw))
    if args.limit_sessions:
        session_ids = session_ids[: args.limit_sessions]
    if not session_ids:
        raise RuntimeError("No sessionId values found in source raw log. Start main probe first and capture /s/vulcan.")

    headers = {
        "Cookie": cookie_header(cookies),
        "Host": "wss-goofish.dingtalk.com",
        "Connection": "Upgrade",
        "Pragma": "no-cache",
        "Cache-Control": "no-cache",
        "User-Agent": USER_AGENT,
        "Origin": "https://www.goofish.com",
        "Accept-Encoding": "gzip, deflate, br, zstd",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    print(f"History probe sessions: {len(session_ids)}")
    print(f"History probe output: {Path(args.output_dir).resolve()}")
    pending: dict[str, str] = {}
    hits: list[dict[str, str]] = []

    async with websockets.connect(
        WS_URL,
        additional_headers=headers,
        origin="https://www.goofish.com",
        ping_interval=20,
        max_size=None,
    ) as ws:
        await send_init(ws, client, device_id)
        heartbeat_task = asyncio.create_task(heartbeat(ws))
        try:
            for session_id in session_ids:
                mid = generate_mid()
                pending[mid] = session_id
                await ws.send(json.dumps({
                    "lwp": "/r/MessageManager/listUserMessages",
                    "headers": {
                        "mid": mid,
                        "ua": IM_USER_AGENT,
                    },
                    "body": [
                        f"{session_id}@goofish",
                        False,
                        MAX_CURSOR,
                        args.page_size,
                        False,
                    ],
                }, ensure_ascii=False))
                await asyncio.sleep(args.request_interval)

            deadline = asyncio.get_running_loop().time() + args.timeout
            while pending and asyncio.get_running_loop().time() < deadline:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=2)
                except asyncio.TimeoutError:
                    continue
                parsed = parse_frame(raw)
                sanitized = recorder.record_frame(raw)
                if isinstance(parsed, dict):
                    await ack_frame(ws, parsed)
                headers_in = parsed.get("headers") if isinstance(parsed, dict) else None
                mid = headers_in.get("mid") if isinstance(headers_in, dict) else None
                if mid in pending:
                    session_id = pending.pop(str(mid))
                    if args.needle and contains_text(parsed, args.needle):
                        hit = {"session_hash": stable_hash(session_id), "mid_hash": stable_hash(mid)}
                        hits.append(hit)
                        print(f"NEEDLE HIT session={hit['session_hash']} mid={hit['mid_hash']}")
                    elif not args.quiet:
                        print(f"HISTORY RESPONSE session={stable_hash(session_id)} remaining={len(pending)}")
                elif args.needle and contains_text(parsed, args.needle):
                    hit = {"session_hash": "unknown", "mid_hash": stable_hash(mid)}
                    hits.append(hit)
                    print(f"NEEDLE HIT session=unknown mid={hit['mid_hash']}")
        finally:
            heartbeat_task.cancel()
    print(f"history responses missing: {len(pending)}")
    print(f"needle hits: {len(hits)}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Read-only XianYu IM history probe for sessionIds discovered by the WebSocket probe.")
    parser.add_argument("--source-raw", default=".runtime/xianyu-probe/raw-local.jsonl", help="Existing local raw probe log containing /s/vulcan sessionInfo.")
    parser.add_argument("--output-dir", default=".runtime/xianyu-probe-history", help="Ignored local output directory.")
    parser.add_argument("--env-file", default=".env.xianyu.local")
    parser.add_argument("--decrypt-js", default=os.environ.get("XIANYU_DECRYPT_JS"), help="Optional local XianYuApis goofish_js_version_2.js path.")
    parser.add_argument("--limit-sessions", type=int, default=50)
    parser.add_argument("--page-size", type=int, default=20)
    parser.add_argument("--request-interval", type=float, default=0.05)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--needle", default="", help="Optional text to search in raw local responses without printing full payloads.")
    parser.add_argument("--quiet", action="store_true")
    return parser


if __name__ == "__main__":
    asyncio.run(run_history_probe(build_parser().parse_args()))
