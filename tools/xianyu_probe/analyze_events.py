from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    with path.open("r", encoding="utf-8") as file:
        for line in file:
            if not line.strip():
                continue
            rows.append(json.loads(line))
    return rows


def analyze(rows: list[dict[str, Any]], *, window_seconds: int = 10) -> dict[str, Any]:
    markers = [row for row in rows if row.get("type") == "TEST_MARKER"]
    events = [row for row in rows if row.get("type") in {"WS_FRAME", "BROWSER_EVENT"}]
    browser_events = [row for row in rows if row.get("type") == "BROWSER_EVENT"]
    all_keys = Counter()
    all_lwps = Counter()
    for event in events:
        service_or_lwp = event.get("serviceId") or event.get("lwp")
        all_lwps[str(service_or_lwp)] += 1
        for key in (event.get("interesting_fields") or {}).keys():
            all_keys[key] += 1
        for key in (event.get("business_fields") or {}).keys():
            all_keys[key] += 1

    marker_sections = []
    for marker in markers:
        marker_time = parse_time(marker["timestamp"])
        near = [
            event for event in events
            if abs((parse_time(event["timestamp"]) - marker_time).total_seconds()) <= window_seconds
        ]
        before = [
            event for event in events
            if 0 <= (marker_time - parse_time(event["timestamp"])).total_seconds() <= window_seconds
        ]
        after = [
            event for event in events
            if 0 <= (parse_time(event["timestamp"]) - marker_time).total_seconds() <= window_seconds
        ]
        before_keys = set().union(*(set((event.get("interesting_fields") or {}).keys()) for event in before)) if before else set()
        after_keys = set().union(*(set((event.get("interesting_fields") or {}).keys()) for event in after)) if after else set()
        marker_sections.append({
            "marker": marker["name"],
            "timestamp": marker["timestamp"],
            "window_seconds": window_seconds,
            "event_count": len(near),
            "lwp_counts": dict(Counter(str(event.get("lwp")) for event in near)),
            "new_fields_after_marker": sorted(after_keys - before_keys),
            "events": [compact_event(event) for event in near],
        })

    relationships = defaultdict(set)
    for event in events:
        fields = {**(event.get("interesting_fields") or {}), **(event.get("business_fields") or {})}
        for key in ("itemId", "item_id", "orderNo", "order_no", "bizOrderId", "tradeId", "trade_id", "sku", "skuId", "status", "amount", "price", "cid"):
            if key in fields:
                relationships[key].add(json.dumps(fields[key], ensure_ascii=False, sort_keys=True, default=str))
    message_texts = [
        json.dumps(event, ensure_ascii=False, sort_keys=True, default=str)
        for event in browser_events
        if event.get("event_type") in {"WS_MESSAGE", "HTTP_RESPONSE"}
    ]

    return {
        "total_events": len(events),
        "total_markers": len(markers),
        "browser_event_count": len(browser_events),
        "browser_hook_active": any(event.get("event_type") == "PAGE_HOOK_ACTIVE" for event in browser_events),
        "cdp_target_attached": any(event.get("event_type") == "CDP_TARGET_ATTACHED" for event in browser_events),
        "accs_socket_observed": any(event.get("event_type") in {"WS_OPEN", "WS_MESSAGE"} and event.get("is_accs") for event in browser_events),
        "incoming_frame_received": any(event.get("event_type") == "WS_MESSAGE" for event in browser_events),
        "xianyu_test_007_matched": any("XIANYU_TEST_007" in text for text in message_texts),
        "lwp_counts": dict(all_lwps),
        "interesting_field_counts": dict(all_keys),
        "stable_relationship_candidates": {key: sorted(values)[:20] for key, values in relationships.items()},
        "marker_sections": marker_sections,
    }


def compact_event(event: dict[str, Any]) -> dict[str, Any]:
    return {
        "timestamp": event.get("timestamp"),
        "frame_index": event.get("frame_index"),
        "lwp": event.get("lwp") or event.get("serviceId"),
        "event_type": event.get("event_type"),
        "cid": event.get("cid"),
        "sender_id": event.get("sender_id"),
        "message_type": event.get("message_type"),
        "likely_message": event.get("likely_message"),
        "likely_trade_event": event.get("likely_trade_event"),
        "interesting_fields": event.get("interesting_fields") or event.get("business_fields") or {},
    }


def write_markdown(analysis: dict[str, Any], path: Path) -> None:
    lines = [
        "# XianYu Probe Analysis",
        "",
        f"- Total events: {analysis['total_events']}",
        f"- Total markers: {analysis['total_markers']}",
        f"- Browser hook active: {analysis['browser_hook_active']}",
        f"- CDP target attached: {analysis.get('cdp_target_attached', False)}",
        f"- ACCS socket observed: {analysis['accs_socket_observed']}",
        f"- Incoming frame received: {analysis['incoming_frame_received']}",
        f"- XIANYU_TEST_007 matched: {analysis['xianyu_test_007_matched']}",
        "",
        "## LWP counts",
        "",
    ]
    for key, count in sorted(analysis["lwp_counts"].items()):
        lines.append(f"- `{key}`: {count}")
    lines.extend(["", "## Interesting field counts", ""])
    for key, count in sorted(analysis["interesting_field_counts"].items()):
        lines.append(f"- `{key}`: {count}")
    lines.extend(["", "## Marker windows", ""])
    for section in analysis["marker_sections"]:
        lines.append(f"### {section['marker']}")
        lines.append("")
        lines.append(f"- Timestamp: `{section['timestamp']}`")
        lines.append(f"- Events within ±{section['window_seconds']}s: {section['event_count']}")
        lines.append(f"- New fields after marker: {', '.join(section['new_fields_after_marker']) or 'none'}")
        lines.append("")
        for event in section["events"]:
            lines.append(
                f"- Event #{event.get('frame_index')} `{event.get('lwp')}` "
                f"likely_message={event.get('likely_message')} "
                f"likely_trade_event={event.get('likely_trade_event')} cid={event.get('cid')}"
            )
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyze sanitized XianYu probe events by marker.")
    parser.add_argument("--input", default=".runtime/xianyu-probe/sanitized.jsonl")
    parser.add_argument("--output-dir", default=".runtime/xianyu-probe")
    parser.add_argument("--window-seconds", type=int, default=10)
    args = parser.parse_args()
    rows = load_jsonl(Path(args.input))
    result = analyze(rows, window_seconds=args.window_seconds)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "analysis.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    write_markdown(result, output_dir / "analysis.md")
    print("analysis written:")
    print(output_dir / "analysis.json")
    print(output_dir / "analysis.md")


if __name__ == "__main__":
    main()
