from __future__ import annotations

from scripts.live_mcd_smoke_test import _redact_snapshot


def test_debug_snapshot_redacts_credentials_and_payment_links():
    snapshot = _redact_snapshot({
        "MCD_MCP_TOKEN": "must-not-save",
        "Authorization": "Bearer must-not-save",
        "payH5Url": "https://payment.example",
        "nested": {"LLM_API_KEY": "must-not-save"},
        "storeName": "麦当劳五山店",
    })
    assert snapshot["MCD_MCP_TOKEN"] == "[REDACTED]"
    assert snapshot["Authorization"] == "[REDACTED]"
    assert snapshot["payH5Url"] == "[REDACTED]"
    assert snapshot["nested"]["LLM_API_KEY"] == "[REDACTED]"
    assert snapshot["storeName"] == "麦当劳五山店"
