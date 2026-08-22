from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from analyze_events import analyze, write_markdown
from browser_event_parser import build_browser_summary
from event_summary import OptionalDecryptor, build_summary, maybe_decode_embedded
from redaction import redact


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


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    with path.open("r", encoding="utf-8") as file:
        for line in file:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def marker_rows(path: Path) -> list[dict[str, Any]]:
    return [row for row in load_jsonl(path) if row.get("type") == "TEST_MARKER"]


def reanalyze(args: argparse.Namespace) -> dict[str, Any]:
    raw_path = Path(args.raw)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    decryptor = OptionalDecryptor(args.decrypt_js)
    decryptor.run_compatibility_self_test()
    decryptor.print_diagnostics()

    sanitized_rows: list[dict[str, Any]] = []
    raw_rows = load_jsonl(raw_path)
    for index, row in enumerate(raw_rows, start=1):
        if row.get("type") == "BROWSER_EVENT_RAW":
            event = row.get("event") if isinstance(row.get("event"), dict) else {}
            parsed = row.get("parsed") if isinstance(row.get("parsed"), dict) else {}
            summary = build_browser_summary(event, parsed)
            summary["timestamp"] = str(row.get("timestamp") or summary.get("timestamp") or "")
            summary["frame_index"] = int(row.get("frame_index") or index)
            sanitized_rows.append(redact(summary))
            continue
        if row.get("type") != "WS_FRAME_RAW":
            continue
        frame = row.get("frame")
        timestamp = str(row.get("timestamp") or "")
        frame_index = int(row.get("frame_index") or index)
        enriched = maybe_decode_embedded(frame, decryptor=decryptor)
        sanitized_frame = redact(enriched)
        summary = build_summary(enriched, timestamp=timestamp, frame_index=frame_index)
        sanitized_rows.append({**summary, "frame": sanitized_frame})

    sanitized_rows.extend(marker_rows(Path(args.markers)))
    sanitized_rows.sort(key=lambda item: str(item.get("timestamp") or ""))

    sanitized_path = output_dir / "sanitized-v2.jsonl"
    with sanitized_path.open("w", encoding="utf-8") as file:
        for row in sanitized_rows:
            file.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")

    result = analyze(sanitized_rows, window_seconds=args.window_seconds)
    result["decrypt_diagnostics"] = decryptor.diagnostics()
    result["raw_input"] = str(raw_path)
    result["sanitized_output"] = str(sanitized_path)
    result["frames_reanalyzed"] = len([row for row in sanitized_rows if row.get("type") == "WS_FRAME"])
    result["browser_events_reanalyzed"] = len([row for row in sanitized_rows if row.get("type") == "BROWSER_EVENT"])
    result["payload_candidates"] = sum(int(row.get("payload_candidate_count") or 0) for row in sanitized_rows if row.get("type") == "WS_FRAME")
    result["likely_trade_events"] = sum(1 for row in sanitized_rows if row.get("type") == "WS_FRAME" and row.get("likely_trade_event"))
    result["likely_messages"] = sum(1 for row in sanitized_rows if row.get("type") == "WS_FRAME" and row.get("likely_message"))

    (output_dir / "analysis-v2.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    write_markdown(result, output_dir / "analysis-v2.md")
    print("reanalyzed frames:", result["frames_reanalyzed"])
    print("payload candidates:", result["payload_candidates"])
    print("decrypt attempts:", result["decrypt_diagnostics"]["attempts"])
    print("decrypt successes:", result["decrypt_diagnostics"]["successes"])
    print("outputs:")
    print(sanitized_path)
    print(output_dir / "analysis-v2.json")
    print(output_dir / "analysis-v2.md")
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Reanalyze old XianYu raw-local.jsonl with the latest parser/decryptor.")
    parser.add_argument("--raw", default=".runtime/xianyu-probe/raw-local.jsonl")
    parser.add_argument("--markers", default=".runtime/xianyu-probe/sanitized.jsonl")
    parser.add_argument("--output-dir", default=".runtime/xianyu-probe")
    parser.add_argument("--decrypt-js", default=os.environ.get("XIANYU_DECRYPT_JS"))
    parser.add_argument("--window-seconds", type=int, default=10)
    return parser


if __name__ == "__main__":
    load_local_env()
    reanalyze(build_parser().parse_args())
