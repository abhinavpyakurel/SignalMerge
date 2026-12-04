"""PostgreSQL integration tests for analysis persistence.

Requires a reachable DATABASE_URL (default local SignalMerge Postgres).
Skip automatically when the database is unavailable.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from app import repository
from app.config import DATABASE_URL
from app.models import AnalysisStatus
from app.schemas import AnalysisResult, DuplicateGroup

pytestmark = pytest.mark.integration

VALID_PAYLOAD = {
    "reports": [
        {"id": "r1", "text": "Server is down"},
        {"id": "r2", "text": "Server is down"},
        {"id": "r3", "text": "Login fails"},
    ]
}


def _database_available() -> bool:
    try:
        engine = create_engine(
            DATABASE_URL,
            pool_pre_ping=True,
            connect_args={"connect_timeout": 2},
        )
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        engine.dispose()
        return True
    except (SQLAlchemyError, OSError, TimeoutError):
        return False


requires_postgres = pytest.mark.skipif(
    not _database_available(),
    reason="PostgreSQL is not available at DATABASE_URL",
)


@pytest.fixture
def client() -> TestClient:
    from app.main import app

    return TestClient(app)


@requires_postgres
def test_create_persists_completed_and_get_returns_non_sensitive(client: TestClient) -> None:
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
        create_response = client.post("/api/v1/analyses", json=VALID_PAYLOAD)

    assert create_response.status_code == 200
    created = create_response.json()
    analysis_id = uuid.UUID(created["id"])
    assert created["status"] == AnalysisStatus.COMPLETED.value
    assert created["report_count"] == 3
    assert created["result"]["method"] == "embedding"
    assert "reports" not in created

    stored = repository.get_analysis(analysis_id)
    assert stored is not None
    assert stored.status == AnalysisStatus.COMPLETED.value
    assert stored.result == created["result"]

    get_response = client.get(f"/api/v1/analyses/{analysis_id}")
    assert get_response.status_code == 200
    fetched = get_response.json()
    assert fetched["id"] == str(analysis_id)
    assert fetched["status"] == AnalysisStatus.COMPLETED.value
    assert fetched["result"] == created["result"]
    assert "reports" not in fetched


@requires_postgres
def test_create_persists_failed_on_upstream_error(client: TestClient) -> None:
    pending_ids: list[uuid.UUID] = []
    original_create = repository.create_pending_analysis

    def tracking_create(report_count: int):
        row = original_create(report_count=report_count)
        pending_ids.append(row.id)
        return row

    mock_http = AsyncMock()
    mock_http.__aenter__.return_value = mock_http
    mock_http.__aexit__.return_value = None
    mock_http.post.side_effect = httpx.ConnectError("connection refused")

    with (
        patch("app.repository.create_pending_analysis", side_effect=tracking_create),
        patch("app.clients.analysis.httpx.AsyncClient", return_value=mock_http),
    ):
        response = client.post("/api/v1/analyses", json=VALID_PAYLOAD)

    assert response.status_code == 502
    assert pending_ids
    analysis_id = pending_ids[0]

    stored = repository.get_analysis(analysis_id)
    assert stored is not None
    assert stored.status == AnalysisStatus.FAILED.value
    assert stored.result is None
    assert stored.report_count == 3

    get_response = client.get(f"/api/v1/analyses/{analysis_id}")
    assert get_response.status_code == 200
    body = get_response.json()
    assert body["status"] == AnalysisStatus.FAILED.value
    assert body["result"] is None


@requires_postgres
def test_get_unknown_analysis_returns_404(client: TestClient) -> None:
    response = client.get("/api/v1/analyses/00000000-0000-4000-8000-000000000099")
    assert response.status_code == 404


def test_database_url_uses_psycopg_driver() -> None:
    assert "postgresql" in DATABASE_URL
    assert "psycopg" in DATABASE_URL
