from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from browser_event_parser import normalize_browser_event
from event_summary import OptionalDecryptor, build_summary, maybe_decode_embedded, parse_frame, print_console_summary
from redaction import redact


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


class EventRecorder:
    def __init__(self, output_dir: Path, *, decryptor: OptionalDecryptor | None = None, print_events: bool = True) -> None:
        self.output_dir = output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.raw_path = self.output_dir / "raw-local.jsonl"
        self.sanitized_path = self.output_dir / "sanitized.jsonl"
        self.decryptor = decryptor
        self.print_events = print_events
        self.frame_index = 0

    def record_frame(self, raw: str | bytes) -> dict[str, Any]:
        self.frame_index += 1
        timestamp = utc_timestamp()
        parsed = parse_frame(raw)
        enriched = maybe_decode_embedded(parsed, decryptor=self.decryptor)
        raw_record = {
            "type": "WS_FRAME_RAW",
            "timestamp": timestamp,
            "frame_index": self.frame_index,
            "frame": enriched,
        }
        self._append(self.raw_path, raw_record)
        sanitized_frame = redact(enriched)
        summary = build_summary(enriched, timestamp=timestamp, frame_index=self.frame_index)
        sanitized_record = {
            **summary,
            "frame": sanitized_frame,
        }
        self._append(self.sanitized_path, sanitized_record)
        if self.print_events:
            print_console_summary(summary)
        return sanitized_record

    def record_marker(self, name: str) -> dict[str, Any]:
        record = {
            "type": "TEST_MARKER",
            "name": name,
            "timestamp": utc_timestamp(),
        }
        self._append(self.sanitized_path, record)
        return record

    def record_browser_event(self, event: dict[str, Any]) -> dict[str, Any]:
        self.frame_index += 1
        normalized = normalize_browser_event(event)
        timestamp = normalized["event"].get("timestamp") or utc_timestamp()
        local_raw: dict[str, Any] = {}
        for key in ("request_post_data", "response_text", "payload"):
            if key in event:
                local_raw[key] = event.get(key)
        raw_record = {
            "type": "BROWSER_EVENT_RAW",
            "timestamp": timestamp,
            "frame_index": self.frame_index,
            "event": normalized["event"],
            "parsed": normalized["parsed"],
        }
        if local_raw:
            raw_record["local_raw"] = local_raw
        sanitized_record = {
            **normalized["summary"],
            "timestamp": timestamp,
            "frame_index": self.frame_index,
        }
        self._append(self.raw_path, raw_record)
        self._append(self.sanitized_path, redact(sanitized_record))
        if self.print_events:
            self._print_browser_summary(sanitized_record)
        return sanitized_record

    @staticmethod
    def _print_browser_summary(summary: dict[str, Any]) -> None:
        print(f"\n[BROWSER EVENT #{summary.get('frame_index')}]")
        print(f"event_type: {summary.get('event_type')}")
        print(f"serviceId: {summary.get('serviceId')}")
        print(f"frame_type: {summary.get('frame_type')}")
        print(f"cid: {summary.get('cid')}")
        print(f"sender_id: {summary.get('sender_id')}")
        print(f"likely_message: {summary.get('likely_message')}")
        print(f"likely_trade_event: {summary.get('likely_trade_event')}")
        if summary.get("message_text"):
            print(f"message_text: {summary.get('message_text')}")

    @staticmethod
    def _append(path: Path, record: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
