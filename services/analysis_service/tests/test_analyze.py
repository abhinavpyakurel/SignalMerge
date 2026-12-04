from __future__ import annotations

from unittest.mock import AsyncMock, patch

import numpy as np
from fastapi.testclient import TestClient

from app.exceptions import (
    EmbeddingQuotaError,
    EmbeddingTimeoutError,
    InvalidEmbeddingError,
)
from app.main import app
from app.schemas import AnalyzeResponse, DuplicateGroup

client = TestClient(app)

VALID_PAYLOAD = {
    "reports": [
        {"id": "r1", "text": "Server is down"},
        {"id": "r2", "text": "The server went down"},
        {"id": "r3", "text": "Login fails"},
    ]
}


def test_analyze_returns_embedding_duplicates() -> None:
    upstream = AnalyzeResponse(
        method="embedding",
        duplicate_groups=[
            DuplicateGroup(
                report_ids=["r1", "r2"],
                canonical_text="Server is down",
            )
        ],
        unique_count=2,
        duplicate_count=2,
    )
    with patch(
        "app.main.find_embedding_duplicates",
        new=AsyncMock(return_value=upstream),
    ):
        response = client.post("/internal/v1/analyze", json=VALID_PAYLOAD)

    assert response.status_code == 200
    body = response.json()
    assert body["method"] == "embedding"
    assert body["unique_count"] == 2
    assert body["duplicate_count"] == 2
    assert body["duplicate_groups"] == [
        {
            "report_ids": ["r1", "r2"],
            "canonical_text": "Server is down",
        }
    ]


def test_analyze_all_unique() -> None:
    upstream = AnalyzeResponse(
        method="embedding",
        duplicate_groups=[],
        unique_count=2,
        duplicate_count=0,
    )
    payload = {
        "reports": [
            {"id": "a", "text": "one"},
            {"id": "b", "text": "two"},
        ]
    }
    with patch(
        "app.main.find_embedding_duplicates",
        new=AsyncMock(return_value=upstream),
    ):
        response = client.post("/internal/v1/analyze", json=payload)

    assert response.status_code == 200
    body = response.json()
    assert body["method"] == "embedding"
    assert body["duplicate_groups"] == []
    assert body["unique_count"] == 2
    assert body["duplicate_count"] == 0


def test_analyze_rejects_too_few_reports() -> None:
    payload = {"reports": [{"id": "r1", "text": "only one"}]}
    response = client.post("/internal/v1/analyze", json=payload)
    assert response.status_code == 422


def test_analyze_rejects_empty_text() -> None:
    payload = {
        "reports": [
            {"id": "r1", "text": "valid"},
            {"id": "r2", "text": "   "},
        ]
    }
    response = client.post("/internal/v1/analyze", json=payload)
    assert response.status_code == 422


def test_analyze_rejects_text_over_500_chars() -> None:
    payload = {
        "reports": [
            {"id": "r1", "text": "ok"},
            {"id": "r2", "text": "x" * 501},
        ]
    }
    response = client.post("/internal/v1/analyze", json=payload)
    assert response.status_code == 422


def test_analyze_maps_timeout_to_504() -> None:
    with patch(
        "app.main.find_embedding_duplicates",
        new=AsyncMock(side_effect=EmbeddingTimeoutError("timed out")),
    ):
        response = client.post("/internal/v1/analyze", json=VALID_PAYLOAD)
    assert response.status_code == 504


def test_analyze_maps_quota_to_503() -> None:
    with patch(
        "app.main.find_embedding_duplicates",
        new=AsyncMock(side_effect=EmbeddingQuotaError("quota")),
    ):
        response = client.post("/internal/v1/analyze", json=VALID_PAYLOAD)
    assert response.status_code == 503


def test_analyze_maps_invalid_embedding_to_502() -> None:
    with patch(
        "app.main.find_embedding_duplicates",
        new=AsyncMock(side_effect=InvalidEmbeddingError("bad vector")),
    ):
        response = client.post("/internal/v1/analyze", json=VALID_PAYLOAD)
    assert response.status_code == 502


def test_analyze_uses_embeddings_without_exact_fallback(unit_vectors: np.ndarray) -> None:
    """End-to-end path with mocked provider still uses method=embedding."""
    mock_client = AsyncMock()
    mock_client.embed_texts = AsyncMock(return_value=unit_vectors)

    with patch("app.matching.get_embedding_client", return_value=mock_client):
        response = client.post("/internal/v1/analyze", json=VALID_PAYLOAD)

    assert response.status_code == 200
    body = response.json()
    assert body["method"] == "embedding"
    assert "exact" not in body["method"]
    mock_client.embed_texts.assert_awaited_once()
