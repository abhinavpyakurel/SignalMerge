"""Opt-in real Cloudflare Workers AI inference smoke test.

Skipped unless both are true:
  1. RUN_EMBEDDING_SMOKE=1
  2. CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN are set

Run explicitly:
  $env:RUN_EMBEDDING_SMOKE=1
  pytest -m smoke
"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

_OPT_IN = os.getenv("RUN_EMBEDDING_SMOKE", "").strip() == "1"
_HAS_CREDENTIALS = bool(
    os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    and os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
)

pytestmark = [
    pytest.mark.smoke,
    pytest.mark.skipif(
        not _OPT_IN,
        reason="Set RUN_EMBEDDING_SMOKE=1 to opt in to real Cloudflare inference",
    ),
    pytest.mark.skipif(
        not _HAS_CREDENTIALS,
        reason="CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN are required",
    ),
]


def test_real_inference_detects_semantic_duplicates() -> None:
    payload = {
        "reports": [
            {"id": "1", "text": "The payment server is down"},
            {"id": "2", "text": "Payment server outage right now"},
            {"id": "3", "text": "I cannot reset my password"},
        ]
    }
    response = client.post("/internal/v1/analyze", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["method"] == "embedding"
    assert body["unique_count"] >= 2
    # Semantic near-duplicates should group under the default threshold.
    grouped_ids = {
        tuple(sorted(group["report_ids"])) for group in body["duplicate_groups"]
    }
    assert ("1", "2") in grouped_ids or any(
        "1" in group["report_ids"] and "2" in group["report_ids"]
        for group in body["duplicate_groups"]
    )
