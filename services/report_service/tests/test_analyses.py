from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

from app.main import app
from app.schemas import AnalysisResponse, DuplicateGroup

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


def test_analyses_success_from_upstream() -> None:
    upstream = AnalysisResponse(
        method="exact",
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
    assert body["method"] == "exact"
    assert body["duplicate_groups"][0]["report_ids"] == ["r1", "r2"]
    assert body["unique_count"] == 2


def test_analyses_returns_502_when_upstream_unreachable() -> None:
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.post.side_effect = httpx.ConnectError("connection refused")

    with patch("app.clients.analysis.httpx.AsyncClient", return_value=mock_client):
        response = client.post("/api/v1/analyses", json=VALID_PAYLOAD)

    assert response.status_code == 502
    assert "unreachable" in response.json()["detail"].lower()


def test_analyses_returns_504_on_upstream_timeout() -> None:
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.post.side_effect = httpx.ReadTimeout("timed out")

    with patch("app.clients.analysis.httpx.AsyncClient", return_value=mock_client):
        response = client.post("/api/v1/analyses", json=VALID_PAYLOAD)

    assert response.status_code == 504
    assert "timed out" in response.json()["detail"].lower()


def test_analyses_returns_502_on_invalid_upstream_body() -> None:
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
