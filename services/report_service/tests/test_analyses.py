from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

from app.main import app
from app.models import AnalysisStatus
from app.schemas import AnalysisResult, DuplicateGroup

client = TestClient(app)

VALID_PAYLOAD = {
    "reports": [
        {"id": "r1", "text": "Server is down"},
        {"id": "r2", "text": "Server is down"},
        {"id": "r3", "text": "Login fails"},
    ]
}


def test_analyses_rejects_too_few_reports() -> None:
    response = client.post(
        "/api/v1/analyses",
        json={"reports": [{"id": "r1", "text": "only one"}]},
    )
    assert response.status_code == 422


def test_analyses_rejects_empty_text() -> None:
    response = client.post(
        "/api/v1/analyses",
        json={
            "reports": [
                {"id": "r1", "text": "valid"},
                {"id": "r2", "text": "   "},
            ]
        },
    )
    assert response.status_code == 422


def test_analyses_rejects_text_over_500_chars() -> None:
    response = client.post(
        "/api/v1/analyses",
        json={
            "reports": [
                {"id": "r1", "text": "ok"},
                {"id": "r2", "text": "x" * 501},
            ]
        },
    )
    assert response.status_code == 422


def test_analyses_success_from_upstream(mock_repository) -> None:
    upstream = AnalysisResult(
        method="embedding",
        duplicate_groups=[
            DuplicateGroup(report_ids=["r1", "r2"], canonical_text="Server is down")
        ],
        unique_count=2,
        duplicate_count=2,
    )
    with patch(
        "app.main.analysis_client.analyze",
        new=AsyncMock(return_value=upstream),
    ):
        response = client.post("/api/v1/analyses", json=VALID_PAYLOAD)

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(mock_repository["pending"].id)
    assert body["status"] == AnalysisStatus.COMPLETED.value
    assert body["report_count"] == 3
    assert body["result"]["method"] == "embedding"
    assert body["result"]["duplicate_groups"][0]["report_ids"] == ["r1", "r2"]
    assert body["result"]["unique_count"] == 2
    mock_repository["create"].assert_called_once_with(report_count=3)
    mock_repository["complete"].assert_called_once()
    mock_repository["fail"].assert_not_called()


def test_analyses_returns_502_when_upstream_unreachable(mock_repository) -> None:
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.post.side_effect = httpx.ConnectError("connection refused")

    with patch("app.clients.analysis.httpx.AsyncClient", return_value=mock_client):
        response = client.post("/api/v1/analyses", json=VALID_PAYLOAD)

    assert response.status_code == 502
    assert "unreachable" in response.json()["detail"].lower()
    mock_repository["fail"].assert_called_once_with(mock_repository["pending"].id)


def test_analyses_returns_504_on_upstream_timeout(mock_repository) -> None:
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.post.side_effect = httpx.ReadTimeout("timed out")

    with patch("app.clients.analysis.httpx.AsyncClient", return_value=mock_client):
        response = client.post("/api/v1/analyses", json=VALID_PAYLOAD)

    assert response.status_code == 504
    assert "timed out" in response.json()["detail"].lower()
    mock_repository["fail"].assert_called_once_with(mock_repository["pending"].id)


def test_analyses_returns_502_on_invalid_upstream_body(mock_repository) -> None:
    upstream_response = httpx.Response(
        status_code=200,
        json={"unexpected": True},
        request=httpx.Request("POST", "http://127.0.0.1:8002/internal/v1/analyze"),
    )
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.post.return_value = upstream_response

    with patch("app.clients.analysis.httpx.AsyncClient", return_value=mock_client):
        response = client.post("/api/v1/analyses", json=VALID_PAYLOAD)

    assert response.status_code == 502
    assert "invalid" in response.json()["detail"].lower()
    mock_repository["fail"].assert_called_once_with(mock_repository["pending"].id)


def test_get_analysis_returns_record(mock_repository, sample_result) -> None:
    pending = mock_repository["pending"]
    pending.status = AnalysisStatus.COMPLETED.value
    pending.result = sample_result.model_dump()
    mock_repository["get"].return_value = pending

    response = client.get(f"/api/v1/analyses/{pending.id}")

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(pending.id)
    assert body["status"] == AnalysisStatus.COMPLETED.value
    assert body["result"]["method"] == "embedding"
    assert "reports" not in body


def test_analyses_preserves_upstream_503_quota(mock_repository) -> None:
    upstream_response = httpx.Response(
        status_code=503,
        json={"detail": "Cloudflare Workers AI quota or rate limit exhausted"},
        request=httpx.Request("POST", "http://127.0.0.1:8002/internal/v1/analyze"),
    )
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.post.return_value = upstream_response

    with patch("app.clients.analysis.httpx.AsyncClient", return_value=mock_client):
        response = client.post("/api/v1/analyses", json=VALID_PAYLOAD)

    assert response.status_code == 503
    mock_repository["fail"].assert_called_once_with(mock_repository["pending"].id)


def test_analyses_preserves_upstream_504(mock_repository) -> None:
    upstream_response = httpx.Response(
        status_code=504,
        json={"detail": "Cloudflare Workers AI embedding request timed out"},
        request=httpx.Request("POST", "http://127.0.0.1:8002/internal/v1/analyze"),
    )
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.post.return_value = upstream_response

    with patch("app.clients.analysis.httpx.AsyncClient", return_value=mock_client):
        response = client.post("/api/v1/analyses", json=VALID_PAYLOAD)

    assert response.status_code == 504
    mock_repository["fail"].assert_called_once_with(mock_repository["pending"].id)


def test_get_analysis_returns_404_when_missing(mock_repository) -> None:
    mock_repository["get"].return_value = None
    response = client.get("/api/v1/analyses/00000000-0000-4000-8000-000000000001")
    assert response.status_code == 404
