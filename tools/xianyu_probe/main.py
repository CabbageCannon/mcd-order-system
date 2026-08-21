from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import random
import string
import threading
import time
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib import parse, request

import websockets

from event_recorder import EventRecorder
from event_summary import OptionalDecryptor


APP_KEY_MTOP = "34839810"
APP_KEY_IM = "444e9908a51d1cb236a27862abc769c9"
WS_URL = "wss://wss-goofish.dingtalk.com/"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
)
IM_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36 DingTalk(2.1.5) "
    "OS(Windows/10) Browser(Chrome/146.0.0.0) DingWeb/2.1.5 IMPaaS DingWeb/2.1.5"
)


def load_local_env(path: str = ".env.xianyu.local") -> None:
    env_path = Path(path)
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def parse_cookie_string(cookie_string: str) -> dict[str, str]:
    cookie = SimpleCookie()
    cookie.load(cookie_string)
    return {key: morsel.value for key, morsel in cookie.items()}


def cookie_header(cookies: dict[str, str]) -> str:
    return "; ".join(f"{key}={value}" for key, value in cookies.items() if value)


def update_cookies(cookies: dict[str, str], response) -> None:
    for header in response.headers.get_all("Set-Cookie", []):
        parsed = SimpleCookie()
        parsed.load(header)
        for key, morsel in parsed.items():
            cookies[key] = morsel.value


def generate_mid() -> str:
    return f"{random.randint(0, 999)}{int(time.time() * 1000)} 0"


def generate_device_id(user_id: str) -> str:
    chars = string.digits + string.ascii_uppercase + string.ascii_lowercase
    parts = []
    for index in range(36):
        if index in {8, 13, 18, 23}:
            parts.append("-")
        elif index == 14:
            parts.append("4")
        elif index == 19:
            parts.append(chars[random.randint(8, 11)])
        else:
            parts.append(random.choice(chars[:16]))
    return "".join(parts) + "-" + user_id


def generate_sign(t: str, token: str, data: str) -> str:
    payload = f"{token}&{t}&{APP_KEY_MTOP}&{data}"
    return hashlib.md5(payload.encode("utf-8")).hexdigest()


class XianyuTokenClient:
    def __init__(self, cookies: dict[str, str], device_id: str) -> None:
        self.cookies = cookies
        self.device_id = device_id

    def get_access_token(self) -> str:
        data_value = json.dumps({"appKey": APP_KEY_IM, "deviceId": self.device_id}, separators=(",", ":"))
        payload = parse.urlencode({"data": data_value}).encode("utf-8")
        response_json: dict[str, Any] = {}
        for _ in range(2):
            params = self._mtop_params("mtop.taobao.idlemessage.pc.login.token", data_value, spm_cnt="a21ybx.im.0.0")
            url = "https://h5api.m.goofish.com/h5/mtop.taobao.idlemessage.pc.login.token/1.0/?" + parse.urlencode(params)
            response_json = self._post(url, payload)
            if not ("ret" in response_json and any("令牌过期" in str(item) for item in response_json.get("ret", []))):
                break
        token = ((response_json.get("data") or {}).get("accessToken")) if isinstance(response_json, dict) else None
        if not token:
            raise RuntimeError("Failed to obtain XianYu IM accessToken. Check XIANYU_COOKIE freshness.")
        return str(token)

    def refresh_login_user(self) -> None:
        data_value = "{}"
        payload = parse.urlencode({"data": data_value}).encode("utf-8")
        params = self._mtop_params("mtop.taobao.idlemessage.pc.loginuser.get", data_value, spm_cnt="a21ybx.im.0.0")
        url = "https://h5api.m.goofish.com/h5/mtop.taobao.idlemessage.pc.loginuser.get/1.0/?" + parse.urlencode(params)
        self._post(url, payload)

    def _mtop_params(self, api: str, data_value: str, *, spm_cnt: str) -> dict[str, str]:
        mtop_token = self.cookies.get("_m_h5_tk", "").split("_")[0]
        if not mtop_token:
            raise RuntimeError("XIANYU_COOKIE must include _m_h5_tk.")
        t = str(int(time.time() * 1000))
        return {
            "jsv": "2.7.2",
            "appKey": APP_KEY_MTOP,
            "t": t,
            "sign": generate_sign(t, mtop_token, data_value),
            "v": "1.0",
            "type": "originaljson",
            "accountSite": "xianyu",
            "dataType": "json",
            "timeout": "20000",
            "api": api,
            "sessionOption": "AutoLoginOnly",
            "spm_cnt": spm_cnt,
        }

    def _post(self, url: str, payload: bytes) -> dict[str, Any]:
        req = request.Request(
            url,
            data=payload,
            headers={
                "Host": "h5api.m.goofish.com",
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": "https://www.goofish.com",
                "Referer": "https://www.goofish.com/",
                "Cookie": cookie_header(self.cookies),
            },
            method="POST",
        )
        with request.urlopen(req, timeout=20) as response:
            update_cookies(self.cookies, response)
            body = response.read().decode("utf-8")
        return json.loads(body)


async def send_init(ws, client: XianyuTokenClient, device_id: str) -> None:
    token = client.get_access_token()
    await ws.send(json.dumps({
        "lwp": "/reg",
        "headers": {
            "cache-header": "app-key token ua wv",
            "app-key": APP_KEY_IM,
            "token": token,
            "ua": IM_USER_AGENT,
            "dt": "j",
            "wv": "im:3,au:3,sy:6",
            "sync": "0,0;0;0;",
            "did": device_id,
            "mid": generate_mid(),
        },
    }, ensure_ascii=False))
    current_time = int(time.time() * 1000)
    await ws.send(json.dumps({
        "lwp": "/r/SyncStatus/ackDiff",
        "headers": {"mid": generate_mid()},
        "body": [{
            "pipeline": "sync",
            "tooLong2Tag": "PNM,1",
            "channel": "sync",
            "topic": "sync",
            "highPts": 0,
            "pts": current_time * 1000,
            "seq": 0,
            "timestamp": current_time,
        }],
    }, ensure_ascii=False))


async def heartbeat(ws) -> None:
    while True:
        await ws.send(json.dumps({"lwp": "/!", "headers": {"mid": generate_mid()}}, ensure_ascii=False))
        await asyncio.sleep(15)


async def ack_frame(ws, frame: Any) -> None:
    if not isinstance(frame, dict):
        return
    headers = frame.get("headers")
    if not isinstance(headers, dict):
        return
    ack = {
        "code": 200,
        "headers": {
            "mid": headers.get("mid") or generate_mid(),
            "sid": headers.get("sid") or "",
        },
    }
    for key in ("app-key", "ua", "dt"):
        if key in headers:
            ack["headers"][key] = headers[key]
    await ws.send(json.dumps(ack, ensure_ascii=False))


def refresh_loop(client: XianyuTokenClient, stop_event: threading.Event) -> None:
    while not stop_event.wait(600):
        try:
            client.refresh_login_user()
        except Exception as error:
            print(f"[WARN] token refresh failed: {error}")


async def run_probe(args: argparse.Namespace) -> None:
    cookie_string = os.environ.get("XIANYU_COOKIE", "").strip()
    if not cookie_string:
        raise RuntimeError("XIANYU_COOKIE is required. Do not put it in code or commit it.")
    cookies = parse_cookie_string(cookie_string)
    user_id = cookies.get("unb") or cookies.get("tracknick") or "unknown"
    device_id = os.environ.get("XIANYU_DEVICE_ID") or generate_device_id(user_id)
    client = XianyuTokenClient(cookies, device_id)
    decryptor = OptionalDecryptor(args.decrypt_js)
    decryptor.run_compatibility_self_test()
    decryptor.print_diagnostics()
    recorder = EventRecorder(Path(args.output_dir), decryptor=decryptor, print_events=not args.quiet)
    headers = {
        "Cookie": cookie_header(cookies),
        "Host": "wss-goofish.dingtalk.com",
        "Pragma": "no-cache",
        "Cache-Control": "no-cache",
        "User-Agent": USER_AGENT,
        "Origin": "https://www.goofish.com",
        "Accept-Encoding": "gzip, deflate, br, zstd",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    stop_event = threading.Event()
    refresher = threading.Thread(target=refresh_loop, args=(client, stop_event), daemon=True)
    refresher.start()
    print("XianYu probe connecting. Logs stay under:", Path(args.output_dir).resolve())
    try:
        async with websockets.connect(
            WS_URL,
            additional_headers=headers,
            origin="https://www.goofish.com",
            ping_interval=20,
            max_size=None,
        ) as ws:
            await send_init(ws, client, device_id)
            asyncio.create_task(heartbeat(ws))
            async for raw in ws:
                sanitized = recorder.record_frame(raw)
                parsed = sanitized.get("frame") if isinstance(sanitized, dict) else None
                await ack_frame(ws, parsed)
    finally:
        stop_event.set()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Observe XianYu WebSocket events without replying or mutating orders.")
    parser.add_argument("--output-dir", default=".runtime/xianyu-probe", help="Ignored local output directory.")
    parser.add_argument("--decrypt-js", default=os.environ.get("XIANYU_DECRYPT_JS"), help="Optional local XianYuApis goofish_js_version_2.js path.")
    parser.add_argument("--quiet", action="store_true", help="Do not print per-event console summaries.")
    return parser


if __name__ == "__main__":
    load_local_env()
    asyncio.run(run_probe(build_parser().parse_args()))
