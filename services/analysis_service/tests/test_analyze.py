from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_analyze_finds_exact_duplicates() -> None:
    payload = {
        "reports": [
            {"id": "r1", "text": "Server is down"},
            {"id": "r2", "text": "Server is down"},
            {"id": "r3", "text": "Login fails"},
        ]
    }
    response = client.post("/internal/v1/analyze", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["method"] == "exact"
    assert body["unique_count"] == 2
    assert body["duplicate_count"] == 2
    assert body["duplicate_groups"] == [
        {
            "report_ids": ["r1", "r2"],
            "canonical_text": "Server is down",
        }
    ]


def test_analyze_all_unique() -> None:
    payload = {
        "reports": [
            {"id": "a", "text": "one"},
            {"id": "b", "text": "two"},
        ]
    }
    response = client.post("/internal/v1/analyze", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["method"] == "exact"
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


def test_analyze_trims_and_matches_exact_text() -> None:
    payload = {
        "reports": [
            {"id": "r1", "text": "  same  "},
            {"id": "r2", "text": "same"},
        ]
    }
    response = client.post("/internal/v1/analyze", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["duplicate_groups"][0]["canonical_text"] == "same"
    assert body["duplicate_groups"][0]["report_ids"] == ["r1", "r2"]
