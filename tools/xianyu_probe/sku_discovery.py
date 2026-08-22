from __future__ import annotations

import argparse
import base64
import binascii
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from browser_event_parser import (
    SPEC_KEY_RE,
    normalize_selected_specs,
    parse_json_or_text,
    parse_price,
)
from event_summary import maybe_decode_embedded
from redaction import redact, sanitize_url, stable_hash


DISCOVERY_RE = re.compile(r"(trade|order|detail|item|sku|message)", re.IGNORECASE)
ORDER_ID_RE = re.compile(r"(orderId|orderNo|bizOrderId|tradeId|订单)", re.IGNORECASE)
ITEM_ID_RE = re.compile(r"(itemId|item_id|auctionId|goodsId|productId|商品|宝贝)", re.IGNORECASE)
SKU_ID_RE = re.compile(r"(^sku$|skuId|sku_id|selectedSku|selectedSkuId)", re.IGNORECASE)
ORDER_FIELD_RE = re.compile(r"(order|trade|bizOrder|orderNo|orderId|tradeId|订单)", re.IGNORECASE)
ITEM_FIELD_RE = re.compile(r"(item|auction|goods|product|宝贝|商品)", re.IGNORECASE)
SKU_FIELD_RE = re.compile(r"(^sku$|skuId|sku_id|skuInfo|skuText|skuName|selectedSku|selectedSkuId)", re.IGNORECASE)
PROPERTY_FIELD_RE = re.compile(
    r"(spec|specification|property|properties|prop|propId|propValue|propertyName|propertyValue|selected|attr|attrs|attribute|attributes|variation|variant|model|规格|款式|型号)",
    re.IGNORECASE,
)
TEXT_JSON_RE = re.compile(r"^\s*[\[{]")
BASE64ISH_RE = re.compile(r"^[A-Za-z0-9+/=_-]{32,}$")
MAX_DEPTH = 7
MAX_TEXT_DECODE = 300_000
SKU_FLAG_KEYS = {"issku", "is_sku"}


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    with path.open("r", encoding="utf-8") as file:
        for line in file:
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def safe_api_name(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    query = parse_qs(parts.query)
    for key in ("api", "method"):
        values = query.get(key)
        if values and values[0]:
            return str(values[0])[:160]
    return parts.path.rstrip("/").rsplit("/", 1)[-1][:160]


def looks_relevant(api_name: str, endpoint: str) -> bool:
    return bool(DISCOVERY_RE.search(f"{api_name} {endpoint}"))


def expand_embedded(value: Any, *, depth: int = 0) -> Any:
    if depth > MAX_DEPTH:
        return value
    if isinstance(value, dict):
        return {str(key): expand_embedded(item, depth=depth + 1) for key, item in value.items()}
    if isinstance(value, list):
        return [expand_embedded(item, depth=depth + 1) for item in value]
    if isinstance(value, str):
        text = value.strip()
        if not text or len(text) > MAX_TEXT_DECODE:
            return value
        if TEXT_JSON_RE.match(text):
            parsed = parse_json_or_text(text)
            if parsed is not text:
                return expand_embedded(parsed, depth=depth + 1)
        if BASE64ISH_RE.match(text):
            decoded = decode_base64_text(text)
            if decoded is not None:
                parsed = parse_json_or_text(decoded)
                return expand_embedded(parsed, depth=depth + 1)
    return value


def decode_base64_text(value: str) -> str | None:
    try:
        normalized = value.strip().replace("-", "+").replace("_", "/")
        normalized += "=" * (-len(normalized) % 4)
        raw = base64.b64decode(normalized, validate=False)
        return raw.decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None


def parse_payload_text(value: Any) -> Any:
    if not isinstance(value, str) or not value.strip():
        return {}
    parsed = parse_json_or_text(value)
    expanded = expand_embedded(parsed if parsed is not value else value)
    return maybe_decode_embedded(expanded)


def collect_paths(value: Any, pattern: re.Pattern[str]) -> list[str]:
    paths: list[str] = []

    def walk(node: Any, path: str = "") -> None:
        if isinstance(node, dict):
            for key, item in node.items():
                child = f"{path}.{key}" if path else str(key)
                if pattern.search(str(key)) and not is_sku_flag_key(str(key)):
                    paths.append(child)
                walk(item, child)
        elif isinstance(node, list):
            for index, item in enumerate(node[:80]):
                walk(item, f"{path}[{index}]")
        elif isinstance(node, str) and pattern.search(node):
            paths.append(path or "$")

    walk(value)
    return sorted(dict.fromkeys(paths))


def find_values(value: Any, pattern: re.Pattern[str]) -> list[Any]:
    results: list[Any] = []

    def add(item: Any) -> None:
        marker = json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
        if marker not in {json.dumps(existing, ensure_ascii=False, sort_keys=True, default=str) for existing in results}:
            results.append(item)

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, item in node.items():
                if pattern.search(str(key)) and not is_sku_flag_key(str(key)):
                    add(item)
                walk(item)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(value)
    return results


def has_matching_key(value: Any, pattern: re.Pattern[str]) -> bool:
    return bool(collect_paths(value, pattern))


def extract_named_specs(value: Any) -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []

    def add(name: Any, spec_value: Any, source: str) -> None:
        if spec_value in (None, "", [], {}):
            return
        record = {"name": str(name or source or "spec"), "value": spec_value}
        marker = json.dumps(record, ensure_ascii=False, sort_keys=True, default=str)
        if marker not in {json.dumps(item, ensure_ascii=False, sort_keys=True, default=str) for item in specs}:
            specs.append(record)

    def walk(node: Any, source: str = "") -> None:
        if isinstance(node, dict):
            name = (
                node.get("name")
                or node.get("propName")
                or node.get("propertyName")
                or node.get("attributeName")
                or node.get("title")
                or node.get("key")
            )
            spec_value = (
                node.get("value")
                or node.get("propValue")
                or node.get("propertyValue")
                or node.get("attributeValue")
                or node.get("text")
            )
            if spec_value is not None and (name or source):
                add(name, spec_value, source)
            for key, item in node.items():
                key_text = str(key)
                if is_sku_flag_key(key_text):
                    continue
                if PROPERTY_FIELD_RE.search(key_text) or SKU_FIELD_RE.search(key_text):
                    if isinstance(item, str) and key_text.lower() not in {"skuid", "sku_id", "selectedskuid"}:
                        add(key_text, item, key_text)
                    walk(item, key_text)
                else:
                    walk(item, source)
        elif isinstance(node, list):
            for item in node:
                walk(item, source)
        elif isinstance(node, str):
            parsed = parse_json_or_text(node)
            if parsed is not node:
                walk(parsed, source)

    walk(value)
    return specs[:40]


def is_sku_flag_key(key_text: str) -> bool:
    return key_text.lower() in SKU_FLAG_KEYS


def find_dicts_containing_value(value: Any, expected: Any) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    expected_text = str(expected)

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if any(str(item) == expected_text for item in node.values() if not isinstance(item, (dict, list))):
                matches.append(node)
            for item in node.values():
                walk(item)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(value)
    return matches


def resolve_selected_specs(order_data: Any, item_data: Any | None = None) -> dict[str, Any]:
    sku_ids = find_values(order_data, SKU_ID_RE)
    direct_specs = extract_named_specs(order_data)
    if direct_specs:
        return {
            "mode": "order_api_direct",
            "selected_sku_id": stable_hash(sku_ids[0]) if sku_ids else None,
            "selected_specs": redact(direct_specs),
            "evidence": {"order_sku_id": bool(sku_ids), "direct_spec_fields": True},
            "confidence": "HIGH",
        }
    if sku_ids and item_data is not None:
        for sku_id in sku_ids:
            for node in find_dicts_containing_value(item_data, sku_id):
                specs = extract_named_specs(node)
                if specs:
                    return {
                        "mode": "order_sku_id_plus_item_sku_map",
                        "selected_sku_id": stable_hash(sku_id),
                        "selected_specs": redact(specs),
                        "evidence": {"order_sku_id": True, "item_sku_mapping": True},
                        "confidence": "HIGH",
                    }
    return {
        "mode": None,
        "selected_sku_id": stable_hash(sku_ids[0]) if sku_ids else None,
        "selected_specs": [],
        "evidence": {"order_sku_id": bool(sku_ids), "direct_spec_fields": False, "item_sku_mapping": False},
        "confidence": "NONE",
    }


def response_data_from_record(record: dict[str, Any]) -> Any:
    raw = record.get("local_raw") if isinstance(record.get("local_raw"), dict) else {}
    if isinstance(raw.get("response_text"), str) and raw.get("response_text"):
        return parse_payload_text(raw["response_text"])
    parsed = record.get("parsed") if isinstance(record.get("parsed"), dict) else {}
    fields = parsed.get("business_fields") if isinstance(parsed.get("business_fields"), dict) else {}
    if fields:
        return fields
    return {}


def request_data_from_record(record: dict[str, Any]) -> Any:
    raw = record.get("local_raw") if isinstance(record.get("local_raw"), dict) else {}
    if isinstance(raw.get("request_post_data"), str) and raw.get("request_post_data"):
        return parse_payload_text(raw["request_post_data"])
    return {}


def timeline_entry(record: dict[str, Any]) -> dict[str, Any] | None:
    event = record.get("event") if isinstance(record.get("event"), dict) else {}
    if event.get("event_type") != "HTTP_RESPONSE":
        return None
    endpoint = str(event.get("endpoint") or "")
    api_name = str(event.get("api_name") or safe_api_name(endpoint))
    if not looks_relevant(api_name, endpoint):
        return None
    request_data = request_data_from_record(record)
    response_data = response_data_from_record(record)
    spec_paths = collect_paths(response_data, re.compile(
        r"(sku|skuId|skuInfo|skuText|skuName|spec|specification|property|properties|prop|selected|attr|attribute|variation|variant|model|规格|款式|型号)",
        re.IGNORECASE,
    ))
    resolved = resolve_selected_specs(response_data)
    price_cents = None
    for key in ("soldPrice", "price", "payAmount", "amountCent", "priceCent"):
        for value in find_values(response_data, re.compile(f"^{re.escape(key)}$", re.IGNORECASE)):
            price_cents = parse_price(value, source_api=api_name, field_path=key)
            if price_cents is not None:
                break
        if price_cents is not None:
            break
    return {
        "timestamp": record.get("timestamp"),
        "frame_index": record.get("frame_index"),
        "api_name": api_name,
        "endpoint": sanitize_url(endpoint),
        "method": event.get("method") or "GET",
        "resource_type": event.get("resource_type"),
        "status": event.get("status"),
        "request_contains": {
            "orderId": has_matching_key(request_data, ORDER_ID_RE),
            "itemId": has_matching_key(request_data, ITEM_ID_RE),
            "skuId": has_matching_key(request_data, SKU_ID_RE),
        },
        "response_contains": {
            "order_fields": bool(collect_paths(response_data, ORDER_FIELD_RE)),
            "item_fields": bool(collect_paths(response_data, ITEM_FIELD_RE)),
            "sku_fields": bool(collect_paths(response_data, SKU_FIELD_RE)),
            "property_fields": bool(collect_paths(response_data, PROPERTY_FIELD_RE)),
        },
        "response_paths": {
            "order": collect_paths(response_data, ORDER_FIELD_RE)[:30],
            "item": collect_paths(response_data, ITEM_FIELD_RE)[:30],
            "sku": collect_paths(response_data, SKU_FIELD_RE)[:30],
            "property": collect_paths(response_data, PROPERTY_FIELD_RE)[:30],
        },
        "selected_sku_id": resolved.get("selected_sku_id"),
        "selected_specs": resolved.get("selected_specs") or [],
        "spec_source": resolved.get("mode"),
        "confidence": resolved.get("confidence"),
        "sale_price_cents": price_cents,
        "spec_match_count": len(spec_paths),
        "spec_match_paths": spec_paths[:60],
    }


def analyze_raw(path: Path) -> dict[str, Any]:
    rows = load_jsonl(path)
    timeline = [entry for record in rows if (entry := timeline_entry(record))]
    api_counts = Counter(str(entry.get("api_name") or "") for entry in timeline)
    successful = [entry for entry in timeline if entry.get("selected_specs")]
    return {
        "input": str(path),
        "raw_records": len(rows),
        "timeline_count": len(timeline),
        "api_counts": dict(api_counts),
        "selected_sku_id": any(entry.get("selected_sku_id") for entry in timeline),
        "selected_specification_names": any(entry.get("selected_specs") for entry in timeline),
        "selected_specification_values": any(entry.get("selected_specs") for entry in timeline),
        "source_api": successful[0].get("api_name") if successful else None,
        "needs_second_item_query": False,
        "depends_on_dom": False,
        "timeline": timeline,
    }


def write_markdown(result: dict[str, Any], path: Path) -> None:
    lines = [
        "# XianYu SKU Discovery",
        "",
        f"- Raw records: {result['raw_records']}",
        f"- Timeline entries: {result['timeline_count']}",
        f"- selected SKU id: {'YES' if result['selected_sku_id'] else 'NO'}",
        f"- selected specification names: {'YES' if result['selected_specification_names'] else 'NO'}",
        f"- selected specification values: {'YES' if result['selected_specification_values'] else 'NO'}",
        f"- source API: `{result['source_api'] or 'none'}`",
        f"- needs second item query: {'YES' if result['needs_second_item_query'] else 'NO'}",
        f"- depends on DOM: {'YES' if result['depends_on_dom'] else 'NO'}",
        "",
        "## API Counts",
        "",
    ]
    for api_name, count in sorted((result.get("api_counts") or {}).items()):
        lines.append(f"- `{api_name}`: {count}")
    lines.extend(["", "## API Timeline", ""])
    for entry in result.get("timeline") or []:
        request_contains = entry.get("request_contains") or {}
        response_contains = entry.get("response_contains") or {}
        lines.extend([
            f"### {entry.get('timestamp')} frame={entry.get('frame_index')}",
            "",
            f"- api_name: `{entry.get('api_name')}`",
            f"- method: `{entry.get('method')}`",
            f"- resource_type: `{entry.get('resource_type')}`",
            f"- request orderId/itemId/skuId: "
            f"{'YES' if request_contains.get('orderId') else 'NO'} / "
            f"{'YES' if request_contains.get('itemId') else 'NO'} / "
            f"{'YES' if request_contains.get('skuId') else 'NO'}",
            f"- response order/item/sku/property: "
            f"{'YES' if response_contains.get('order_fields') else 'NO'} / "
            f"{'YES' if response_contains.get('item_fields') else 'NO'} / "
            f"{'YES' if response_contains.get('sku_fields') else 'NO'} / "
            f"{'YES' if response_contains.get('property_fields') else 'NO'}",
            f"- selected_specs: {'YES' if entry.get('selected_specs') else 'NO'}",
            f"- sale_price_cents: `{entry.get('sale_price_cents')}`",
            "",
        ])
        for group, paths in (entry.get("response_paths") or {}).items():
            if paths:
                lines.append(f"- {group} paths: `{', '.join(paths[:10])}`")
        if entry.get("spec_match_paths"):
            lines.append(f"- spec-like paths: `{', '.join(entry['spec_match_paths'][:12])}`")
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build a read-only XianYu SKU/spec API timeline from local raw probe logs.")
    parser.add_argument("--raw", default=".runtime/xianyu-probe-cdp/raw-local.jsonl")
    parser.add_argument("--output-dir", default=".runtime/xianyu-probe-cdp")
    args = parser.parse_args()
    result = analyze_raw(Path(args.raw))
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "api-timeline.json").write_text(json.dumps(redact(result), ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    write_markdown(redact(result), output_dir / "api-timeline.md")
    print("sku discovery written:")
    print(output_dir / "api-timeline.json")
    print(output_dir / "api-timeline.md")
    print(f"selected SKU id: {'YES' if result['selected_sku_id'] else 'NO'}")
    print(f"selected specification names: {'YES' if result['selected_specification_names'] else 'NO'}")
    print(f"selected specification values: {'YES' if result['selected_specification_values'] else 'NO'}")
    print(f"source API: {result['source_api'] or 'none'}")


if __name__ == "__main__":
    main()
