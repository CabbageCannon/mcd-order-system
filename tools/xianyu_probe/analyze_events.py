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
    observed_events = collect_observed_events(events)
    phase_a = build_phase_a_assessment(observed_events)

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
        "observed_event_counts": dict(Counter(event.get("event_kind", "UNKNOWN") for event in observed_events)),
        "observed_events": observed_events[:200],
        "correlation_report": build_correlation_report(observed_events),
        "phase_a_assessment": phase_a,
        "marker_sections": marker_sections,
    }


def collect_observed_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    observed: list[dict[str, Any]] = []
    for event in events:
        for item in event.get("observed_events") or []:
            if isinstance(item, dict):
                observed.append(item)
        if event.get("type") == "BROWSER_EVENT" and not event.get("observed_events"):
            derived = derive_observed_from_sanitized(event)
            if derived:
                observed.append(derived)
    return observed


def derive_observed_from_sanitized(event: dict[str, Any]) -> dict[str, Any] | None:
    fields = event.get("business_fields") if isinstance(event.get("business_fields"), dict) else {}
    if not fields and not event.get("message_text"):
        return None
    text_blob = json.dumps(event, ensure_ascii=False, default=str)
    if "已付款" in text_blob or "已支付" in text_blob or "付款成功" in text_blob:
        kind = "ORDER_PAID_CANDIDATE"
    elif "待付款" in text_blob or "待支付" in text_blob or "拍下" in text_blob:
        kind = "ORDER_CREATED_CANDIDATE"
    elif "交易关闭" in text_blob or "已取消" in text_blob or "取消" in text_blob:
        kind = "ORDER_CANCELLED_CANDIDATE"
    elif event.get("message_text") or fields.get("reminderContent"):
        kind = "MESSAGE"
    elif fields.get("orderNo") or fields.get("itemId"):
        kind = "TRADE_CARD"
    else:
        kind = "UNKNOWN"
    return {
        "event_kind": kind,
        "timestamp": event.get("timestamp"),
        "cid": event.get("cid") or first_field(fields, "cid"),
        "sender_id": event.get("sender_id") or first_field(fields, "sender_id"),
        "buyer_id": first_field(fields, "buyer_id") or event.get("sender_id") or first_field(fields, "sender_id"),
        "item_id": event.get("itemId") or first_field(fields, "itemId"),
        "item_title": first_field(fields, "item_title"),
        "order_no": event.get("orderNo") or first_field(fields, "orderNo"),
        "order_id": event.get("orderNo") or first_field(fields, "orderNo"),
        "trade_id": event.get("tradeId") or first_field(fields, "tradeId"),
        "selected_specs": fields.get("selected_properties") or fields.get("sku") or [],
        "sale_price_cents": first_field(fields, "sale_price_cents"),
        "raw_status": first_field(fields, "raw_status") or first_field(fields, "status"),
        "message_type": event.get("message_type") or first_field(fields, "message_type"),
        "content_type": first_field(fields, "content_type"),
        "message_text": event.get("message_text") or first_field(fields, "message_text") or first_field(fields, "reminderContent"),
        "source": "WS_GOOFISH" if "wss-goofish.dingtalk.com" in str(event.get("ws_url") or "") else ("MTOP" if event.get("event_type") == "HTTP_RESPONSE" else "UNKNOWN"),
        "evidence": {
            "event_type": event.get("event_type"),
            "ws_url": event.get("ws_url"),
            "endpoint": event.get("endpoint"),
            "api_name": event.get("api_name"),
            "payload_sha256": event.get("payload_sha256"),
            "field_keys": sorted(fields.keys()),
        },
    }


def first_field(fields: dict[str, Any], key: str) -> Any | None:
    value = fields.get(key)
    if isinstance(value, list) and value:
        return value[0]
    return value


def build_phase_a_assessment(observed_events: list[dict[str, Any]]) -> dict[str, Any]:
    def has(predicate) -> bool:
        return any(predicate(event) for event in observed_events)

    return {
        "MESSAGE_RECEIVED": has(lambda event: bool(event.get("message_text")) and event.get("source") in {"WS_GOOFISH", "MTOP"}),
        "cid": has(lambda event: bool(event.get("cid"))),
        "buyer": has(lambda event: bool(event.get("buyer_id") or event.get("sender_id"))),
        "itemId": has(lambda event: bool(event.get("item_id"))),
        "orderNo": has(lambda event: bool(event.get("order_no") or event.get("order_id"))),
        "selected_specs": has(lambda event: bool(event.get("selected_specs"))),
        "sale_price": has(lambda event: event.get("sale_price_cents") is not None),
        "ORDER_CREATED": has(lambda event: event.get("event_kind") == "ORDER_CREATED_CANDIDATE"),
        "ORDER_PAID": has(lambda event: event.get("event_kind") == "ORDER_PAID_CANDIDATE"),
        "ORDER_CANCELLED": has(lambda event: event.get("event_kind") == "ORDER_CANCELLED_CANDIDATE"),
        "depends_on_mtop_read": has(lambda event: event.get("source") == "MTOP" and event.get("event_kind") in {"ORDER_CREATED_CANDIDATE", "ORDER_PAID_CANDIDATE", "ORDER_CANCELLED_CANDIDATE"}),
    }


def build_correlation_report(observed_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, dict[str, Any]] = {}
    for event in observed_events:
        key = event.get("order_no") or event.get("order_id") or event.get("cid")
        if not key:
            continue
        bucket = buckets.setdefault(str(key), {
            "key": key,
            "event_kinds": set(),
            "order_no": set(),
            "cid": set(),
            "item_id": set(),
            "sources": set(),
            "has_selected_specs": False,
            "has_sale_price": False,
            "timestamps": [],
        })
        bucket["event_kinds"].add(str(event.get("event_kind")))
        for field_name, bucket_name in (("order_no", "order_no"), ("order_id", "order_no"), ("cid", "cid"), ("item_id", "item_id")):
            if event.get(field_name):
                bucket[bucket_name].add(str(event.get(field_name)))
        if event.get("source"):
            bucket["sources"].add(str(event.get("source")))
        bucket["has_selected_specs"] = bucket["has_selected_specs"] or bool(event.get("selected_specs"))
        bucket["has_sale_price"] = bucket["has_sale_price"] or event.get("sale_price_cents") is not None
        if event.get("timestamp"):
            bucket["timestamps"].append(event.get("timestamp"))
    report = []
    for bucket in buckets.values():
        report.append({
            "key": bucket["key"],
            "event_kinds": sorted(bucket["event_kinds"]),
            "order_no": sorted(bucket["order_no"]),
            "cid": sorted(bucket["cid"]),
            "item_id": sorted(bucket["item_id"]),
            "sources": sorted(bucket["sources"]),
            "has_selected_specs": bucket["has_selected_specs"],
            "has_sale_price": bucket["has_sale_price"],
            "first_timestamp": min(bucket["timestamps"]) if bucket["timestamps"] else None,
            "last_timestamp": max(bucket["timestamps"]) if bucket["timestamps"] else None,
        })
    return sorted(report, key=lambda item: str(item.get("first_timestamp") or ""))[:100]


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
    lines.extend(["", "## Observed event counts", ""])
    for key, count in sorted((analysis.get("observed_event_counts") or {}).items()):
        lines.append(f"- `{key}`: {count}")
    lines.extend(["", "## Phase A assessment", ""])
    for key, value in (analysis.get("phase_a_assessment") or {}).items():
        lines.append(f"- `{key}`: {'YES' if value else 'NO'}")
    lines.extend(["", "## Correlation candidates", ""])
    for item in analysis.get("correlation_report") or []:
        lines.append(
            f"- key={item.get('key')} kinds={','.join(item.get('event_kinds') or [])} "
            f"cid={','.join(item.get('cid') or []) or 'none'} "
            f"item={','.join(item.get('item_id') or []) or 'none'} "
            f"specs={'YES' if item.get('has_selected_specs') else 'NO'} "
            f"price={'YES' if item.get('has_sale_price') else 'NO'}"
        )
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
