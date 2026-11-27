# SignalMerge

AI-powered duplicate report detection (learning project). This foundation has two independently running FastAPI microservices under `services/`.

| Service | Port | Role |
|---|---|---|
| Report Service | 8001 | Accept report collections, orchestrate analysis over HTTP |
| Analysis Service | 8002 | Exact-text duplicate matching (temporary non-AI method) |

Matching method is explicitly `exact` — not AI embeddings yet.

## Prerequisites

- Python 3.11+ recommended
- Windows PowerShell

## Local startup (PowerShell)

### 1. Start Analysis Service (port 8002)

```powershell
cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge\services\analysis_service"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8002
```

### 2. Start Report Service (port 8001)

In a second terminal:

```powershell
cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge\services\report_service"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:ANALYSIS_SERVICE_URL = "http://127.0.0.1:8002"
uvicorn app.main:app --host 127.0.0.1 --port 8001
```

`ANALYSIS_SERVICE_URL` defaults to `http://127.0.0.1:8002` if unset.

## Manual verification

```powershell
# Health checks
Invoke-RestMethod http://127.0.0.1:8001/health
Invoke-RestMethod http://127.0.0.1:8002/health

# Successful analysis (identical texts grouped)
Invoke-RestMethod -Method POST http://127.0.0.1:8001/api/v1/analyses `
  -ContentType "application/json" `
  -Body '{"reports":[{"id":"1","text":"same"},{"id":"2","text":"same"},{"id":"3","text":"other"}]}'

# Invalid input (expect 422)
try {
  Invoke-RestMethod -Method POST http://127.0.0.1:8001/api/v1/analyses `
    -ContentType "application/json" `
    -Body '{"reports":[{"id":"1","text":"only-one"}]}'
} catch {
  $_.Exception.Response.StatusCode.value__
}

# Stop Analysis Service, then retry (expect 502)
Invoke-RestMethod -Method POST http://127.0.0.1:8001/api/v1/analyses `
  -ContentType "application/json" `
  -Body '{"reports":[{"id":"1","text":"a"},{"id":"2","text":"b"}]}'
```

## Automated tests

```powershell
cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge\services\analysis_service"
.\.venv\Scripts\Activate.ps1
pytest

cd "C:\Users\ACER\Documents\Changing 2026\SignalMerge\services\report_service"
.\.venv\Scripts\Activate.ps1
pytest
```

## API summary

- `GET /health` — both services
- `POST /api/v1/analyses` — Report Service (public orchestration)
- `POST /internal/v1/analyze` — Analysis Service (internal)

Reports: 2–50 items; each `text` nonempty after trim, max 500 characters.
