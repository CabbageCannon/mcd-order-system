from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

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

    @staticmethod
    def _append(path: Path, record: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
