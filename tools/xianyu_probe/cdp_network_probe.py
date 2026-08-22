from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

try:
    import websockets
except ImportError:  # pragma: no cover
    websockets = None

from browser_event_parser import ACCS_HOST, MAX_LOCAL_PAYLOAD_BYTES, SCHEMA, sha256_hex
from event_recorder import EventRecorder
from redaction import redact, sanitize_url


DEFAULT_CDP_HOST = "127.0.0.1"
DEFAULT_CDP_PORT = 9222
GOOFISH_WS_HOST = "wss-goofish.dingtalk.com"
DISCOVERY_HOST_SUFFIXES = (
    "goofish.com",
    "taobao.com",
    "tmall.com",
    "mmstat.com",
)
BODY_HOSTS = {
    "www.goofish.com",
    "h5api.m.goofish.com",
    "mtop.taobao.com",
}
BODY_API_KEYWORDS = (
    "idlemessage",
    "message",
    "trade",
    "order",
    "detail",
    "item",
    "sku",
)
ANALYTICS_HOST = "gm.mmstat.com"
ANALYTICS_NAME = "xianyu.pc_im.chat_msgcard_exp"


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def fetch_json(url: str) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": "xianyu-cdp-network-probe"})
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def cdp_http_url(path: str, *, host: str, port: int) -> str:
    return f"http://{host}:{port}{path}"


def safe_api_name(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    query = parse_qs(parts.query)
    api = query.get("api") or query.get("method")
    if api and api[0]:
        return str(api[0])[:160]
    path_tail = parts.path.rsplit("/", 1)[-1]
    return path_tail[:160]


def host_matches(url: str, suffixes: tuple[str, ...] = DISCOVERY_HOST_SUFFIXES) -> bool:
    try:
        hostname = urlsplit(url).hostname or ""
    except ValueError:
        return False
    return any(hostname == suffix or hostname.endswith(f".{suffix}") for suffix in suffixes)


def is_target_websocket(url: str) -> bool:
    try:
        hostname = urlsplit(url).hostname or ""
    except ValueError:
        return False
    return hostname in {ACCS_HOST, GOOFISH_WS_HOST} or hostname.endswith(".goofish.com")


def is_accs_websocket(url: str) -> bool:
    try:
        return (urlsplit(url).hostname or "") == ACCS_HOST
    except ValueError:
        return False


def should_fetch_body(url: str, resource_type: str = "") -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    hostname = parts.hostname or ""
    if hostname not in BODY_HOSTS and not (hostname.endswith(".taobao.com") and "mtop" in hostname):
        return False
    haystack = f"{hostname} {parts.path} {safe_api_name(url)}".lower()
    if not any(keyword in haystack for keyword in BODY_API_KEYWORDS):
        return False
    if resource_type and resource_type.lower() not in {"xhr", "fetch", "script", "other"}:
        return False
    return True


def is_analytics_beacon(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return (parts.hostname or "") == ANALYTICS_HOST and ANALYTICS_NAME in parts.path


def payload_from_cdp_frame(response: dict[str, Any]) -> dict[str, Any]:
    opcode = response.get("opcode")
    payload_data = response.get("payloadData")
    if not isinstance(payload_data, str):
        return {"kind": "unsupported", "byte_length": 0}
    if opcode == 2:
        return {"kind": "base64", "base64": payload_data, "byte_length": len(payload_data)}
    byte_length = len(payload_data.encode("utf-8"))
    if byte_length > MAX_LOCAL_PAYLOAD_BYTES:
        return {"kind": "too_large", "byte_length": byte_length, "sha256": sha256_hex(payload_data)}
    return {"kind": "text", "text": payload_data, "byte_length": byte_length}


@dataclass
class TargetInfo:
    id: str
    type: str
    title: str
    url: str
    websocket_url: str


def discover_targets(host: str, port: int, target_filter: str) -> list[TargetInfo]:
    rows = fetch_json(cdp_http_url("/json/list", host=host, port=port))
    targets: list[TargetInfo] = []
    for row in rows:
        websocket_url = row.get("webSocketDebuggerUrl")
        url = str(row.get("url") or "")
        title = str(row.get("title") or "")
        target_type = str(row.get("type") or "")
        if not websocket_url:
            continue
        haystack = f"{url} {title}".lower()
        if target_filter.lower() not in haystack:
            continue
        if target_type not in {"page", "iframe", "worker", "shared_worker", "service_worker"}:
            continue
        targets.append(TargetInfo(str(row.get("id") or ""), target_type, title, url, str(websocket_url)))
    return targets


class CdpTargetProbe:
    def __init__(self, target: TargetInfo, recorder: EventRecorder, *, print_events: bool = True) -> None:
        self.target = target
        self.recorder = recorder
        self.print_events = print_events
        self.next_id = 0
        self.pending: dict[int, asyncio.Future[Any]] = {}
        self.ws_urls: dict[str, str] = {}
        self.http_requests: dict[str, dict[str, Any]] = {}
        self.http_responses: dict[str, dict[str, Any]] = {}
        self.running = True

    async def run(self, duration: int) -> None:
        if websockets is None:
            raise RuntimeError("Python package 'websockets' is required. Use backend\\.venv\\Scripts\\python.exe if needed.")
        async with websockets.connect(self.target.websocket_url, max_size=None) as ws:
            reader = asyncio.create_task(self._reader(ws))
            await self._send(ws, "Network.enable", {"maxPostDataSize": 65_536})
            await self._send(ws, "Runtime.enable")
            if self.print_events:
                print(f"[CDP] attached {self.target.type}: {self.target.title or self.target.url}")
            start = time.monotonic()
            try:
                while duration <= 0 or time.monotonic() - start < duration:
                    await asyncio.sleep(0.5)
            finally:
                self.running = False
                reader.cancel()

    async def _send(self, ws: Any, method: str, params: dict[str, Any] | None = None) -> Any:
        self.next_id += 1
        message_id = self.next_id
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        self.pending[message_id] = future
        await ws.send(json.dumps({"id": message_id, "method": method, "params": params or {}}))
        return await asyncio.wait_for(future, timeout=10)

    async def _send_nowait(self, ws: Any, method: str, params: dict[str, Any] | None = None) -> None:
        self.next_id += 1
        await ws.send(json.dumps({"id": self.next_id, "method": method, "params": params or {}}))

    async def _reader(self, ws: Any) -> None:
        async for raw in ws:
            message = json.loads(raw)
            if "id" in message:
                future = self.pending.pop(int(message["id"]), None)
                if future and not future.done():
                    future.set_result(message)
                continue
            method = message.get("method")
            params = message.get("params") or {}
            if method == "Network.webSocketCreated":
                self._handle_ws_created(params)
            elif method == "Network.webSocketFrameReceived":
                self._handle_ws_frame(params)
            elif method == "Network.requestWillBeSent":
                self._handle_request_will_be_sent(params)
            elif method == "Network.responseReceived":
                self._handle_response_received(params)
            elif method == "Network.loadingFinished":
                self._handle_loading_finished(ws, params)

    def _handle_ws_created(self, params: dict[str, Any]) -> None:
        request_id = str(params.get("requestId") or "")
        url = str(params.get("url") or "")
        self.ws_urls[request_id] = url
        if not is_target_websocket(url):
            return
        record = self.recorder.record_browser_event({
            "schema": SCHEMA,
            "event_type": "WS_OPEN",
            "timestamp": utc_timestamp(),
            "source": f"CDP_NETWORK:{self.target.type}",
            "page_url": self.target.url,
            "ws_id": request_id,
            "ws_url": sanitize_url(url),
            "is_accs": is_accs_websocket(url),
        })
        if self.print_events:
            print(f"[CDP WS OPEN] accs={record.get('is_accs')} {record.get('ws_url')}")

    def _handle_ws_frame(self, params: dict[str, Any]) -> None:
        request_id = str(params.get("requestId") or "")
        url = self.ws_urls.get(request_id, "")
        if not is_target_websocket(url):
            return
        response = params.get("response") if isinstance(params.get("response"), dict) else {}
        record = self.recorder.record_browser_event({
            "schema": SCHEMA,
            "event_type": "WS_MESSAGE",
            "timestamp": utc_timestamp(),
            "source": f"CDP_NETWORK:{self.target.type}",
            "page_url": self.target.url,
            "ws_id": request_id,
            "ws_url": sanitize_url(url),
            "is_accs": is_accs_websocket(url),
            "direction": "incoming",
            "payload": payload_from_cdp_frame(response),
        })
        if self.print_events:
            service = record.get("serviceId") or "-"
            message_text = record.get("message_text") or ""
            print(
                f"[CDP WS FRAME] accs={record.get('is_accs')} service={service} "
                f"likely_message={record.get('likely_message')} text_match={'XIANYU_TEST_007' in str(message_text)}"
            )

    def _handle_request_will_be_sent(self, params: dict[str, Any]) -> None:
        request_id = str(params.get("requestId") or "")
        request = params.get("request") if isinstance(params.get("request"), dict) else {}
        url = str(request.get("url") or "")
        if not request_id or not host_matches(url):
            return
        post_data = request.get("postData")
        self.http_requests[request_id] = {
            "url": url,
            "method": str(request.get("method") or "GET"),
            "resource_type": str(params.get("type") or ""),
            "api_name": safe_api_name(url),
            "post_data": post_data[:65_536] if isinstance(post_data, str) else "",
        }

    def _handle_response_received(self, params: dict[str, Any]) -> None:
        request_id = str(params.get("requestId") or "")
        response = params.get("response") if isinstance(params.get("response"), dict) else {}
        url = str(response.get("url") or "")
        resource_type = str(params.get("type") or "")
        if not host_matches(url):
            return
        request_info = self.http_requests.get(request_id, {})
        method = str(request_info.get("method") or "GET")
        post_data = request_info.get("post_data") if isinstance(request_info.get("post_data"), str) else ""
        self.http_responses[request_id] = {
            "url": url,
            "status": response.get("status"),
            "resource_type": resource_type,
            "api_name": safe_api_name(url),
            "body_allowed": should_fetch_body(url, resource_type),
            "analytics": is_analytics_beacon(url),
            "method": method,
            "post_data": post_data,
        }
        if is_analytics_beacon(url):
            self.recorder.record_browser_event({
                "schema": SCHEMA,
                "event_type": "ANALYTICS_BEACON",
                "timestamp": utc_timestamp(),
                "source": f"CDP_NETWORK:{self.target.type}",
                "page_url": self.target.url,
                "endpoint": sanitize_url(url),
                "beacon_name": ANALYTICS_NAME,
                "method": method,
                "status": response.get("status"),
            })
            return
        self.recorder.record_browser_event({
            "schema": SCHEMA,
            "event_type": "HTTP_RESPONSE",
            "timestamp": utc_timestamp(),
            "source": f"CDP_NETWORK:{self.target.type}",
            "page_url": self.target.url,
            "endpoint": sanitize_url(url),
            "api_name": safe_api_name(url),
            "resource_type": resource_type,
            "method": method,
            "status": response.get("status"),
            "request_post_data": post_data if should_fetch_body(url, resource_type) else "",
            "response_text": "",
        })

    def _handle_loading_finished(self, ws: Any, params: dict[str, Any]) -> None:
        request_id = str(params.get("requestId") or "")
        info = self.http_responses.get(request_id)
        if not info or not info.get("body_allowed"):
            return
        asyncio.create_task(self._fetch_and_record_body(ws, request_id, info))

    async def _fetch_and_record_body(self, ws: Any, request_id: str, info: dict[str, Any]) -> None:
        try:
            body_response = await self._cdp_get_body(ws, request_id)
        except Exception as error:
            if self.print_events:
                print(f"[CDP BODY SKIP] {sanitize_url(info['url'])} {type(error).__name__}")
            return
        result = body_response.get("result") if isinstance(body_response, dict) else {}
        body = result.get("body") if isinstance(result, dict) else ""
        if result.get("base64Encoded"):
            # Keep binary HTTP bodies out of logs; the endpoint metadata is already recorded.
            return
        if not isinstance(body, str):
            return
        self.recorder.record_browser_event({
            "schema": SCHEMA,
            "event_type": "HTTP_RESPONSE",
            "timestamp": utc_timestamp(),
            "source": f"CDP_NETWORK:{self.target.type}",
            "page_url": self.target.url,
            "endpoint": sanitize_url(str(info["url"])),
            "api_name": info.get("api_name"),
            "resource_type": info.get("resource_type"),
            "method": info.get("method") or "GET",
            "status": info.get("status"),
            "request_post_data": info.get("post_data") or "",
            "response_text": body[:MAX_LOCAL_PAYLOAD_BYTES],
        })

    async def _cdp_get_body(self, ws: Any, request_id: str) -> dict[str, Any]:
        self.next_id += 1
        message_id = self.next_id
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        self.pending[message_id] = future
        await ws.send(json.dumps({"id": message_id, "method": "Network.getResponseBody", "params": {"requestId": request_id}}))
        return await asyncio.wait_for(future, timeout=5)


async def run_probe(args: argparse.Namespace) -> None:
    output_dir = Path(args.output_dir)
    recorder = EventRecorder(output_dir, print_events=not args.quiet)
    print("XianYu CDP network probe READ ONLY")
    print(f"Target filter: {args.target_filter}")
    print("Logs:", output_dir.resolve())
    print("Do not paste Cookie, ACCS Token, or payment links into chat.")
    recorder.record_marker("CDP_SESSION_STARTED")
    tasks: dict[str, asyncio.Task[Any]] = {}
    start = time.monotonic()

    async def attach_new_targets() -> None:
        targets = discover_targets(args.host, args.port, args.target_filter)
        for target in targets:
            if target.id in tasks:
                continue
            if not args.quiet:
                print(f"[CDP] attaching {target.type}: {target.title or sanitize_url(target.url)}")
            recorder.record_browser_event({
                "schema": SCHEMA,
                "event_type": "CDP_TARGET_ATTACHED",
                "timestamp": utc_timestamp(),
                "source": f"CDP_NETWORK:{target.type}",
                "page_url": target.url,
                "endpoint": sanitize_url(target.url),
            })
            tasks[target.id] = asyncio.create_task(CdpTargetProbe(target, recorder, print_events=not args.quiet).run(0))

    await attach_new_targets()
    if not tasks:
        print("No matching Chrome DevTools targets found.")
        print("请先用 tools\\xianyu_probe\\start_cdp_chrome.ps1 启动调试 Chrome，并打开闲鱼消息页或订单详情页。")
        return
    try:
        while args.duration <= 0 or time.monotonic() - start < args.duration:
            await asyncio.sleep(2)
            await attach_new_targets()
            for target_id, task in list(tasks.items()):
                if task.done():
                    tasks.pop(target_id, None)
    except KeyboardInterrupt:
        for task in tasks.values():
            task.cancel()
    finally:
        for task in tasks.values():
            task.cancel()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Passively observe XianYu page Network events through Chrome DevTools Protocol.")
    parser.add_argument("--host", default=DEFAULT_CDP_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_CDP_PORT)
    parser.add_argument("--target-filter", default="goofish.com")
    parser.add_argument("--output-dir", default=".runtime/xianyu-probe-cdp")
    parser.add_argument("--duration", type=int, default=0, help="Seconds to run. 0 means until Ctrl+C.")
    parser.add_argument("--quiet", action="store_true")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    if args.host != DEFAULT_CDP_HOST:
        raise SystemExit("Refusing to connect to a non-local Chrome DevTools host.")
    try:
        asyncio.run(run_probe(args))
    except urllib.error.URLError:
        print("Cannot connect to Chrome DevTools at http://127.0.0.1:9222")
        print("通常原因：已有 Chrome 正在运行，新启动参数被旧进程吞掉了。")
        print("请运行：powershell -ExecutionPolicy Bypass -File tools\\xianyu_probe\\start_cdp_chrome.ps1")
        sys.exit(2)


if __name__ == "__main__":
    main()
