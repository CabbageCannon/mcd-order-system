from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROBE_DIR = ROOT / "tools" / "xianyu_probe"
sys.path.insert(0, str(PROBE_DIR))

from event_summary import OptionalDecryptor, build_summary, discover_payload_candidates, maybe_decode_embedded
from redaction import redact


def test_optional_decryptor_exports_lexical_const_decrypt():
    decryptor = OptionalDecryptor()
    assert decryptor.run_compatibility_self_test() is True


def test_optional_decryptor_decodes_upstream_public_sample_when_available():
    js_path = ROOT / ".runtime" / "XianYuApis" / "static" / "goofish_js_version_2.js"
    utils_path = ROOT / ".runtime" / "XianYuApis" / "utils" / "goofish_utils.py"
    if not js_path.exists() or not utils_path.exists():
        pytest.skip("local XianYuApis reference checkout is not available")
    import re

    samples = re.findall(r'msg\s*=\s*"([^"]{200,})"', utils_path.read_text(encoding="utf-8"))
    assert samples
    decryptor = OptionalDecryptor(str(js_path))
    assert decryptor.run_compatibility_self_test() is True
    decoded = decryptor.decrypt(samples[-1])
    summary = build_summary(decoded, timestamp="2026-01-01T00:00:00+00:00", frame_index=1)
    fields = summary["interesting_fields"]
    assert "reminderContent" in fields
    assert "senderUserId" in fields
    assert "dxCard" in fields


def test_payload_discovery_finds_nested_sync_data_without_raw_leakage():
    frame = {
        "lwp": "/s/para",
        "body": {
            "syncPushPackage": {
                "data": [{"data": "eyJjaWQiOiIxMjNAZ29vZmlzaCIsInJlbWluZGVyQ29udGVudCI6ImhpIn0="}]
            }
        },
    }
    candidates = discover_payload_candidates(frame)
    assert candidates
    assert candidates[0].path == "body.syncPushPackage.data[0].data"
    decoded = maybe_decode_embedded(frame)
    assert decoded["_decoded_payloads"][0]["decoded"]["cid"] == "123@goofish"


def test_redaction_hashes_ids_and_removes_phone_and_tokens():
    safe = redact({
        "headers": {"token": "secret"},
        "cid": "123@goofish",
        "senderUserId": "buyer-1",
        "orderId": 3297345675308031288,
        "numericKeyPayload": {"1": "65571455838@goofish", "2": "3297345675308031288"},
        "reminderContent": "电话 13800138000",
    })
    assert safe["headers"]["token"] == "[REDACTED]"
    assert safe["cid"].startswith("hash_")
    assert safe["senderUserId"].startswith("hash_")
    assert safe["orderId"].startswith("hash_")
    assert safe["numericKeyPayload"]["1"].startswith("hash_")
    assert safe["numericKeyPayload"]["2"].startswith("hash_")
    assert "13800138000" not in json.dumps(safe, ensure_ascii=False)
