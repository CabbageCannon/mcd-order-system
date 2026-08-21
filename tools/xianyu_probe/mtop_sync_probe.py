from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib import parse, request

from event_summary import maybe_decode_embedded
from main import APP_KEY_MTOP, USER_AGENT, cookie_header, generate_sign, load_local_env, parse_cookie_string, update_cookies
from redaction import redact, stable_hash


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


class MtopProbeClient:
    def __init__(self, cookies: dict[str, str]) -> None:
        self.cookies = cookies

    def call(self, api: str, data: dict[str, Any], *, version: str = "1.0") -> dict[str, Any]:
        data_value = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        response_json: dict[str, Any] = {}
        for _ in range(2):
            params = self._params(api, data_value, version=version)
            url = f"https://h5api.m.goofish.com/h5/{api}/{version}/?" + parse.urlencode(params)
            payload = parse.urlencode({"data": data_value}).encode("utf-8")
            response_json = self._post(url, payload)
            if not ("ret" in response_json and any("令牌过期" in str(item) for item in response_json.get("ret", []))):
                break
        return response_json

    def _params(self, api: str, data_value: str, *, version: str) -> dict[str, str]:
        mtop_token = self.cookies.get("_m_h5_tk", "").split("_")[0]
        if not mtop_token:
            raise RuntimeError("XIANYU_COOKIE must include _m_h5_tk.")
        timestamp = str(int(datetime.now(timezone.utc).timestamp() * 1000))
        return {
            "jsv": "2.7.2",
            "appKey": APP_KEY_MTOP,
            "t": timestamp,
            "sign": generate_sign(timestamp, mtop_token, data_value),
            "v": version,
            "type": "originaljson",
            "accountSite": "xianyu",
            "dataType": "json",
            "timeout": "20000",
            "api": api,
            "sessionOption": "AutoLoginOnly",
            "spm_cnt": "a21ybx.im.0.0",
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


class JsonlWriter:
    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.raw_path = self.output_dir / "raw-local-mtop.jsonl"
        self.sanitized_path = self.output_dir / "sanitized-mtop.jsonl"

    def write(self, record: dict[str, Any]) -> None:
        self._append(self.raw_path, record)
        self._append(self.sanitized_path, redact(record))

    @staticmethod
    def _append(path: Path, record: dict[str, Any]) -> None:
        with path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def session_sync(client: MtopProbeClient, *, fetch_num: int, session_types: list[int]) -> dict[str, Any]:
    return client.call(
        "mtop.taobao.idlemessage.pc.session.sync",
        {
            "sessionTypes": json.dumps(session_types, separators=(",", ":")),
            "fetchNum": fetch_num,
        },
        version="3.0",
    )


def message_sync(client: MtopProbeClient, session_id: str, *, fetch_num: int) -> dict[str, Any]:
    req = {
        "type": 1,
        "fetchs": fetch_num,
        "sessionId": session_id,
        "start": 0,
        "includeRequestMsg": True,
    }
    return client.call(
        "mtop.taobao.idlemessage.pc.message.sync",
        {"req": json.dumps(req, ensure_ascii=False, separators=(",", ":"))},
        version="1.0",
    )


def extract_sessions(response: dict[str, Any]) -> list[dict[str, Any]]:
    sessions = (((response.get("data") or {}).get("sessions")) if isinstance(response, dict) else None) or []
    result: list[dict[str, Any]] = []
    for item in sessions:
        if not isinstance(item, dict):
            continue
        session = item.get("session") if isinstance(item.get("session"), dict) else {}
        session_id = session.get("sessionId") or item.get("sessionId")
        if session_id is None:
            continue
        result.append({"session_id": str(session_id), "raw": item})
    return result


def contains_text(value: Any, needle: str) -> bool:
    return bool(needle and needle in json.dumps(value, ensure_ascii=False))


def summarize_session(item: dict[str, Any]) -> dict[str, Any]:
    raw = item.get("raw") or {}
    session = raw.get("session") if isinstance(raw.get("session"), dict) else {}
    extension = session.get("extension") if isinstance(session.get("extension"), dict) else {}
    last_message = raw.get("lastMessage") or session.get("lastMessage") or {}
    return {
        "session_hash": stable_hash(item.get("session_id")),
        "session_keys": list(session.keys())[:30],
        "extension_keys": list(extension.keys())[:30],
        "itemId": stable_hash(extension.get("itemId")) if extension.get("itemId") else None,
        "itemTitle": extension.get("itemTitle"),
        "last_message_keys": list(last_message.keys())[:30] if isinstance(last_message, dict) else [],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only XianYu MTOP session/message sync probe.")
    parser.add_argument("--output-dir", default=".runtime/xianyu-probe-mtop")
    parser.add_argument("--env-file", default=".env.xianyu.local")
    parser.add_argument("--fetch-sessions", type=int, default=30)
    parser.add_argument("--fetch-messages", type=int, default=20)
    parser.add_argument("--message-sessions", type=int, default=10, help="How many most recent sessions to query with message.sync. 0 disables.")
    parser.add_argument("--session-types", default="1", help="Comma-separated sessionTypes. Buyer chats observed in WS startup use 1; official PC all-list also contains 1,28,19,13,15,32,3.")
    parser.add_argument("--needle", default="")
    args = parser.parse_args()

    load_local_env(args.env_file)
    cookie_string = os.environ.get("XIANYU_COOKIE", "").strip()
    if not cookie_string:
        raise RuntimeError("XIANYU_COOKIE is required. Do not put it in code or commit it.")
    client = MtopProbeClient(parse_cookie_string(cookie_string))
    writer = JsonlWriter(Path(args.output_dir))

    session_types = [int(part.strip()) for part in args.session_types.split(",") if part.strip()]
    session_response = session_sync(client, fetch_num=args.fetch_sessions, session_types=session_types)
    session_record = {
        "type": "MTOP_SESSION_SYNC",
        "timestamp": utc_timestamp(),
        "response": maybe_decode_embedded(session_response),
    }
    writer.write(session_record)
    sessions = extract_sessions(session_response)
    print(f"SESSION SYNC sessions: {len(sessions)}")
    print(f"SESSION SYNC needle hit: {contains_text(session_response, args.needle)}")
    for index, session in enumerate(sessions[:10], 1):
        print(f"SESSION {index}: {json.dumps(redact(summarize_session(session)), ensure_ascii=False)[:1000]}")

    hits = 0
    for session in sessions[: max(args.message_sessions, 0)]:
        try:
            response = message_sync(client, session["session_id"], fetch_num=args.fetch_messages)
        except Exception as error:
            record = {
                "type": "MTOP_MESSAGE_SYNC_ERROR",
                "timestamp": utc_timestamp(),
                "session_hash": stable_hash(session["session_id"]),
                "error_type": type(error).__name__,
                "error_message": str(error)[:300],
            }
            writer.write(record)
            print(f"MESSAGE SYNC ERROR session={stable_hash(session['session_id'])} type={type(error).__name__}")
            time.sleep(0.3)
            continue
        record = {
            "type": "MTOP_MESSAGE_SYNC",
            "timestamp": utc_timestamp(),
            "session_hash": stable_hash(session["session_id"]),
            "response": maybe_decode_embedded(response),
        }
        writer.write(record)
        if contains_text(response, args.needle):
            hits += 1
            print(f"MESSAGE NEEDLE HIT session={stable_hash(session['session_id'])}")
        time.sleep(0.15)
    print(f"MESSAGE SYNC needle hits: {hits}")
    print(f"raw log: {writer.raw_path}")
    print(f"sanitized log: {writer.sanitized_path}")


if __name__ == "__main__":
    main()
