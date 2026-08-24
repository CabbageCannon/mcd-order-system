from __future__ import annotations

import argparse
import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from browser_event_parser import BrowserEventError, validate_browser_event
from event_recorder import EventRecorder


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_REQUEST_BYTES = 1_000_000


class BrowserReceiverServer(ThreadingHTTPServer):
    def __init__(self, server_address: tuple[str, int], receiver_key: str, recorder: EventRecorder) -> None:
        if server_address[0] != DEFAULT_HOST:
            raise ValueError("browser receiver must bind only to 127.0.0.1")
        super().__init__(server_address, BrowserReceiverHandler)
        self.receiver_key = receiver_key
        self.recorder = recorder
        self.accepted_events = 0


class BrowserReceiverHandler(BaseHTTPRequestHandler):
    server: BrowserReceiverServer

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._send_cors_headers()
        self.end_headers()

    def do_GET(self) -> None:
        if self.path.split("?", 1)[0] != "/health":
            self._write_json(404, {"ok": False, "error": "not_found"})
            return
        if not self._authorized():
            self._write_json(401, {"ok": False, "error": "unauthorized"})
            return
        self._write_json(200, {
            "ok": True,
            "read_only": True,
            "accepted_events": self.server.accepted_events,
        })

    def do_POST(self) -> None:
        if self.path.split("?", 1)[0] != "/event":
            self._write_json(404, {"ok": False, "error": "not_found"})
            return
        if not self._authorized():
            self._write_json(401, {"ok": False, "error": "unauthorized"})
            return
        length = self._content_length()
        if length is None:
            self._write_json(411, {"ok": False, "error": "content_length_required"})
            return
        if length > MAX_REQUEST_BYTES:
            self._write_json(413, {"ok": False, "error": "payload_too_large"})
            return
        try:
            body = self.rfile.read(length)
            event = json.loads(body.decode("utf-8"))
            validate_browser_event(event)
            summary = self.server.recorder.record_browser_event(event)
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._write_json(400, {"ok": False, "error": "invalid_json"})
            return
        except BrowserEventError as error:
            self._write_json(400, {"ok": False, "error": str(error)})
            return
        self.server.accepted_events += 1
        self._write_json(200, {
            "ok": True,
            "read_only": True,
            "accepted_events": self.server.accepted_events,
            "event_type": summary.get("event_type"),
            "likely_message": summary.get("likely_message", False),
            "serviceId": summary.get("serviceId"),
        })

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _authorized(self) -> bool:
        return secrets.compare_digest(self.headers.get("X-Xianyu-Probe-Key", ""), self.server.receiver_key)

    def _content_length(self) -> int | None:
        value = self.headers.get("Content-Length")
        if not value:
            return None
        try:
            return int(value)
        except ValueError:
            return None

    def _send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Xianyu-Probe-Key")
        self.send_header("Access-Control-Max-Age", "600")

    def _write_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def build_server(host: str, port: int, receiver_key: str, output_dir: Path, *, print_events: bool = True) -> BrowserReceiverServer:
    recorder = EventRecorder(output_dir, print_events=print_events)
    return BrowserReceiverServer((host, port), receiver_key, recorder)


def write_receiver_info(output_dir: Path, port: int, receiver_key: str) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "receiver-info.local.json").write_text(
        json.dumps({
            "host": DEFAULT_HOST,
            "port": port,
            "receiver_key": receiver_key,
            "read_only": True,
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Receive read-only XianYu browser probe events on 127.0.0.1.")
    parser.add_argument("--host", default=DEFAULT_HOST, help="Must remain 127.0.0.1.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--output-dir", default=".runtime/xianyu-probe")
    parser.add_argument("--quiet", action="store_true")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    if args.host != DEFAULT_HOST:
        raise SystemExit("Refusing to bind outside 127.0.0.1")
    output_dir = Path(args.output_dir)
    receiver_key = secrets.token_urlsafe(24)
    write_receiver_info(output_dir, args.port, receiver_key)
    server = build_server(args.host, args.port, receiver_key, output_dir, print_events=not args.quiet)
    print("XianYu browser receiver READ ONLY")
    print(f"Listening: http://{DEFAULT_HOST}:{args.port}")
    print(f"Receiver key: {receiver_key}")
    print(f"Logs: {output_dir.resolve()}")
    print("Do not paste Cookie, ACCS Token, or payment links into chat.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nreceiver stopped")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
